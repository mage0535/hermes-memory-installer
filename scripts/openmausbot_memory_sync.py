#!/usr/bin/env python3
"""Read-only incremental memory sync from OpenMausBot workspaces to Memory Sidecar.

Features:
  - O(1) stat (mtime_ns, size) fast-path to skip unchanged files without disk reads
  - Automatic orphan chunk garbage collection when files shrink or are deleted
  - 3-layer safety gate: sensitive filename denylist, paragraph-level secret scanner,
    and <!-- memory-sidecar-recall --> echo-loop stripping + SHA-256 dedup
  - Single-file SQLite DELETE journal mode for safe multi-user read-only access
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cjk_fts import FTS_TOKENIZER_VERSION, expand_cjk_bigrams  # noqa: E402

AGENT_HOME = Path(os.environ.get("AGENT_HOME") or os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
DEFAULT_DATA_DIR = Path(os.environ.get("OPENMAUSBOT_DATA_DIR", "/srv/magic-office/data"))
DEFAULT_STATE_DB = Path(os.environ.get("OPENMAUSBOT_SYNC_STATE_DB", AGENT_HOME / "memory" / "openmausbot_sync_state.db")).expanduser()
HINDSIGHT_BASE_URL = (os.environ.get("HINDSIGHT_URL") or os.environ.get("HINDSIGHT_BASE_URL") or "http://127.0.0.1:8890").strip().rstrip("/")
HINDSIGHT_BANK = (os.environ.get("HINDSIGHT_BANK") or "hermes").strip() or "hermes"
HINDSIGHT_AUTH_TOKEN = (os.environ.get("MEMORY_HINDSIGHT_TOKEN") or os.environ.get("HINDSIGHT_AUTH_TOKEN") or "").strip()
COLD_AGE_DAYS = int(os.environ.get("OPENMAUSBOT_COLD_AGE_DAYS", "3"))

SENSITIVE_EXACT = {"账号安全.md", "机器人权限.md", "credentials.md", "secrets.md", "auth.json", ".env"}
SENSITIVE_TOKENS = ("secret", "token", "password", "passwd", "credential", "cookie", "private_key", "apikey", "api_key", "账号安全", "密码", "密钥", "凭据")
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{24,}\b"),
    re.compile(r"postgresql(?:ql)?://[^:\s]+:[^@\s]{8,}@"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\b(?:api_key|access_token|refresh_token|client_secret|sessionid|kuaishou\.web\.cp\.api_st)\s*[:=]\s*['\"]?[A-Za-z0-9._-]{16,}"),
)
RECALL_ECHO_RE = re.compile(r"<!--\s*memory-sidecar-recall:start\s*-->.*?<!--\s*memory-sidecar-recall:end\s*-->", re.DOTALL | re.IGNORECASE)
DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")


def is_sensitive_filename(path: Path) -> bool:
    name, low = path.name, path.name.lower()
    return (
        name in SENSITIVE_EXACT
        or low in SENSITIVE_EXACT
        or low.endswith((".pem", ".key", ".p12", ".pfx", ".pgpass"))
        or any(t in low or t in name for t in SENSITIVE_TOKENS)
    )


def contains_secret(text: str) -> str | None:
    for i, pat in enumerate(SECRET_PATTERNS):
        if pat.search(text or ""):
            return f"secret_pattern_{i}"
    return None


def chunk_markdown(text: str, max_chars: int = 1800) -> tuple[list[str], list[str]]:
    cleaned = RECALL_ECHO_RE.sub("", text or "").strip()
    if not cleaned:
        return [], []
    chunks, blocked, buf = [], [], ""
    for block in re.split(r"\n(?=#{1,3}\s)|\n{2,}", cleaned):
        piece = block.strip()
        if not piece:
            continue
        if hit := contains_secret(piece):
            blocked.append(hit)
            continue
        if len(piece) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.extend(s for i in range(0, len(piece), max_chars) if (s := piece[i : i + max_chars].strip()))
        elif buf and len(buf) + len(piece) + 2 > max_chars:
            chunks.append(buf)
            buf = piece
        else:
            buf = f"{buf}\n\n{piece}" if buf else piece
    if buf:
        chunks.append(buf)
    return chunks, blocked


def ensure_state_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sync_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS synced_files (
            rel_path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            chunk_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS synced_chunks (
            chunk_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            bot_id TEXT NOT NULL,
            bot_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            tier TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            content TEXT NOT NULL,
            file_mtime REAL NOT NULL,
            synced_at TEXT NOT NULL,
            hindsight_synced INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS sync_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            event TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            detail TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS openmausbot_fts USING fts5(
            chunk_id UNINDEXED, bot_id UNINDEXED, bot_name, kind UNINDEXED,
            tier UNINDEXED, rel_path UNINDEXED, content, search_text, tokenize='unicode61'
        );
        """
    )
    conn.execute("INSERT OR REPLACE INTO sync_meta VALUES ('fts_tokenizer_version', ?)", (FTS_TOKENIZER_VERSION,))
    conn.commit()
    return conn


def load_bot_names(data_dir: Path) -> dict[str, str]:
    bots_file = data_dir / "bots.json"
    if not bots_file.is_file():
        return {}
    try:
        raw = json.loads(bots_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    items = raw if isinstance(raw, list) else raw.get("bots", []) if isinstance(raw, dict) else []
    mapping: dict[str, str] = {}
    if isinstance(raw, dict) and not items:
        for k, v in raw.items():
            if isinstance(v, dict):
                mapping[str(k)] = str(v.get("name") or v.get("label") or v.get("displayName") or k)
    for item in items:
        if isinstance(item, dict) and (bid := str(item.get("id") or item.get("botId") or item.get("workspaceId") or "")):
            mapping[bid] = str(item.get("name") or item.get("label") or item.get("displayName") or bid)
    return mapping


def retain_to_hindsight(
    *,
    content: str,
    context: str,
    document_id: str,
    tags: list[str],
    hindsight_url: str = HINDSIGHT_BASE_URL,
    bank: str = HINDSIGHT_BANK,
    timeout: int = 20,
) -> tuple[bool, str]:
    url = f"{hindsight_url.rstrip('/')}/v1/default/banks/{bank}/memories"
    headers = {"Content-Type": "application/json"}
    if HINDSIGHT_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {HINDSIGHT_AUTH_TOKEN}"
    payload = {"items": [{"content": content, "context": context, "document_id": document_id, "tags": tags}], "async": True}
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300, resp.read().decode("utf-8", errors="replace")[:200]
    except (URLError, OSError) as exc:
        return False, str(exc)


def delete_hindsight_document(document_id: str, *, hindsight_url: str = HINDSIGHT_BASE_URL, bank: str = HINDSIGHT_BANK, timeout: int = 20) -> tuple[bool, str]:
    """Remove a pruned chunk from shared Hindsight memory. 404 counts as already gone."""
    url = f"{hindsight_url.rstrip('/')}/v1/default/banks/{quote(bank, safe='')}/documents/{quote(document_id, safe='')}"
    headers = {"Accept": "application/json"}
    if HINDSIGHT_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {HINDSIGHT_AUTH_TOKEN}"
    try:
        with urlopen(Request(url, headers=headers, method="DELETE"), timeout=timeout) as resp:
            return 200 <= resp.status < 300, str(resp.status)
    except HTTPError as exc:
        return exc.code == 404, f"http_{exc.code}"
    except (URLError, OSError) as exc:
        return False, str(exc)


def _classify_tier(path: Path, now_ts: float, cold_age_days: int) -> tuple[str, str]:
    if path.parent.name != "log":
        return "topic", "warm"
    if m := DATE_FILE_RE.match(path.name):
        try:
            age = (now_ts - datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) / 86400.0
            return "daily_log", ("cold" if age > cold_age_days else "warm")
        except ValueError:
            pass
    return "daily_log", "warm"


def _delete_chunks(conn: sqlite3.Connection, chunk_ids: list[str], *, hindsight: dict[str, Any] | None = None, stats: dict[str, Any] | None = None) -> int:
    """Drop chunks locally; if ``hindsight`` is given, also delete chunks that were pushed there.

    A chunk whose Hindsight delete fails is kept (local row retained) so the next run retries,
    instead of silently leaving deleted content in shared memory.
    """
    removed = 0
    for cid in chunk_ids:
        if hindsight is not None:
            row = conn.execute("SELECT hindsight_synced FROM synced_chunks WHERE chunk_id = ?", (cid,)).fetchone()
            if row and row[0] == 1:
                ok, _ = delete_hindsight_document(cid, **hindsight)
                if stats is not None:
                    stats["hindsight_deleted" if ok else "hindsight_delete_failed"] = stats.get("hindsight_deleted" if ok else "hindsight_delete_failed", 0) + 1
                if not ok:
                    continue
        conn.execute("DELETE FROM synced_chunks WHERE chunk_id = ?", (cid,))
        conn.execute("DELETE FROM openmausbot_fts WHERE chunk_id = ?", (cid,))
        removed += 1
    return removed


def sync_openmausbot(
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    state_db: Path = DEFAULT_STATE_DB,
    dry_run: bool = False,
    push_hindsight: bool = True,
    hindsight_url: str = HINDSIGHT_BASE_URL,
    bank: str = HINDSIGHT_BANK,
    cold_age_days: int = COLD_AGE_DAYS,
) -> dict[str, Any]:
    now_ts, now_iso = time.time(), datetime.now(timezone.utc).isoformat()
    workspaces_dir = data_dir / "workspaces"
    stats: dict[str, Any] = {
        "captured_at": now_iso, "data_dir": str(data_dir), "state_db": str(state_db), "dry_run": dry_run,
        "bots_scanned": 0, "files_scanned": 0, "files_stat_skipped": 0, "files_skipped_sensitive": 0,
        "chunks_blocked_secret": 0, "chunks_unchanged": 0, "chunks_indexed": 0, "chunks_pruned": 0,
        "hindsight_pushed": 0, "hindsight_failed": 0, "hindsight_deleted": 0, "hindsight_delete_failed": 0,
        "cold_chunks": 0, "warm_chunks": 0,
    }
    hs_target = {"hindsight_url": hindsight_url, "bank": bank} if push_hindsight else None
    if not workspaces_dir.is_dir():
        stats["status"] = "missing_workspaces_dir"
        return stats

    bot_names = load_bot_names(data_dir)
    with closing(ensure_state_db(state_db)) as conn:
        cached_files = {r[0]: (r[1], r[2], r[3]) for r in conn.execute("SELECT rel_path, mtime_ns, size, chunk_count FROM synced_files")}
        seen_rel_paths: set[str] = set()

        for bot_dir in sorted(p for p in workspaces_dir.iterdir() if p.is_dir()):
            mem_dir = bot_dir / "memory"
            if not mem_dir.is_dir():
                continue
            stats["bots_scanned"] += 1
            bot_id, bot_name = bot_dir.name, bot_names.get(bot_dir.name, bot_dir.name[:12])

            for md_path in sorted([*mem_dir.glob("*.md"), *(mem_dir / "log").glob("*.md")]):
                if not md_path.is_file():
                    continue
                stats["files_scanned"] += 1
                rel_path = f"{bot_id}/{md_path.relative_to(bot_dir).as_posix()}"

                if is_sensitive_filename(md_path):
                    stats["files_skipped_sensitive"] += 1
                    if not dry_run:
                        conn.execute("INSERT INTO sync_audit (captured_at, event, rel_path, detail) VALUES (?, ?, ?, ?)", (now_iso, "skipped_sensitive_filename", rel_path, md_path.name))
                    continue

                seen_rel_paths.add(rel_path)
                try:
                    st = md_path.stat()
                except OSError:
                    continue

                # O(1) stat fast-path: skip disk read/chunk/hash when unchanged
                prev = cached_files.get(rel_path)
                if prev and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
                    stats["files_stat_skipped"] += 1
                    stats["chunks_unchanged"] += prev[2]
                    continue

                try:
                    raw_text = md_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue

                kind, tier = _classify_tier(md_path, now_ts, cold_age_days)
                chunks, blocked = chunk_markdown(raw_text)
                for b_idx, rule in enumerate(blocked):
                    stats["chunks_blocked_secret"] += 1
                    if not dry_run:
                        conn.execute("INSERT INTO sync_audit (captured_at, event, rel_path, detail) VALUES (?, ?, ?, ?)", (now_iso, "blocked_secret_content", rel_path, f"block={b_idx} rule={rule}"))

                file_chunk_ids: set[str] = set()
                file_hs_failed = False
                for idx, chunk in enumerate(chunks):
                    csha = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
                    cid = f"omb:{bot_id[:12]}:{hashlib.sha256(f'{rel_path}:{idx}'.encode()).hexdigest()[:16]}"
                    file_chunk_ids.add(cid)
                    row = conn.execute("SELECT content_sha256, hindsight_synced FROM synced_chunks WHERE chunk_id = ?", (cid,)).fetchone()
                    if row and row[0] == csha and (not push_hindsight or row[1] == 1 or tier == "cold"):
                        stats["chunks_unchanged"] += 1
                        continue
                    stats["cold_chunks" if tier == "cold" else "warm_chunks"] += 1
                    if dry_run:
                        stats["chunks_indexed"] += 1
                        continue

                    hs_ok = 0
                    if push_hindsight and tier == "warm":
                        ok, _ = retain_to_hindsight(
                            content=f"[{bot_name} / {md_path.name}]\n{chunk}",
                            context=f"OpenMausBot {bot_name} ({kind}) from {md_path.name}",
                            document_id=cid,
                            tags=["source:openmausbot", f"bot_id:{bot_id[:12]}", f"bot:{bot_name}", f"kind:{kind}"],
                            hindsight_url=hindsight_url,
                            bank=bank,
                        )
                        hs_ok = 1 if ok else 0
                        file_hs_failed = file_hs_failed or not ok
                        stats["hindsight_pushed" if ok else "hindsight_failed"] += 1

                    conn.execute(
                        "INSERT OR REPLACE INTO synced_chunks VALUES (?, 'openmausbot', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (cid, bot_id, bot_name, kind, tier, rel_path, csha, chunk, st.st_mtime, now_iso, hs_ok),
                    )
                    conn.execute("DELETE FROM openmausbot_fts WHERE chunk_id = ?", (cid,))
                    conn.execute(
                        "INSERT INTO openmausbot_fts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (cid, bot_id, bot_name, kind, tier, rel_path, chunk, expand_cjk_bigrams(f"{bot_name} {md_path.stem} {chunk}")),
                    )
                    stats["chunks_indexed"] += 1

                if not dry_run:
                    stale_ids = [r[0] for r in conn.execute("SELECT chunk_id FROM synced_chunks WHERE rel_path = ?", (rel_path,)) if r[0] not in file_chunk_ids]
                    stats["chunks_pruned"] += _delete_chunks(conn, stale_ids, hindsight=hs_target, stats=stats)
                    # On any Hindsight push failure, store mtime_ns=-1 so the stat fast-path does not
                    # skip this file next run; already-synced chunks are still skipped per chunk.
                    conn.execute("INSERT OR REPLACE INTO synced_files VALUES (?, ?, ?, ?)", (rel_path, -1 if file_hs_failed else st.st_mtime_ns, st.st_size, len(chunks)))

        if not dry_run:
            # Prune chunks for deleted files
            deleted_paths = [rp for rp in cached_files if rp not in seen_rel_paths]
            for rp in deleted_paths:
                stale_ids = [r[0] for r in conn.execute("SELECT chunk_id FROM synced_chunks WHERE rel_path = ?", (rp,))]
                removed = _delete_chunks(conn, stale_ids, hindsight=hs_target, stats=stats)
                stats["chunks_pruned"] += removed
                if removed == len(stale_ids):  # keep the file row while Hindsight deletes still pending
                    conn.execute("DELETE FROM synced_files WHERE rel_path = ?", (rp,))
            conn.execute("INSERT OR REPLACE INTO sync_meta VALUES ('last_sync_at', ?)", (now_iso,))
            conn.execute("INSERT OR REPLACE INTO sync_meta VALUES ('last_sync_stats', ?)", (json.dumps(stats, ensure_ascii=False),))
            conn.commit()

    stats["status"] = "ok"
    return stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Incremental memory sync from OpenMausBot workspaces")
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p.add_argument("--state-db", type=Path, default=DEFAULT_STATE_DB)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-hindsight", action="store_true")
    p.add_argument("--cold-age-days", type=int, default=COLD_AGE_DAYS)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    res = sync_openmausbot(data_dir=a.data_dir, state_db=a.state_db, dry_run=a.dry_run, push_hindsight=not a.no_hindsight, cold_age_days=a.cold_age_days)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
