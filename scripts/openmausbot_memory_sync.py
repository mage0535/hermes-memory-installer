#!/usr/bin/env python3
"""Read-only incremental memory sync from OpenMausBot workspaces to Memory Sidecar.

Syncs all OpenMausBot per-bot Markdown topic notes, daily logs, and closed/archived
registry threads into:
  1. Local CJK 2-gram FTS5 index + incremental SHA-256 state DB
  2. Warm layer: Hindsight 1.4+ shared bank (tagged with source/bot_id/bot_name/kind)
  3. Cold layer: local cold archive + optional gbrain 0.60 import for logs older than
     COLD_AGE_DAYS

Safety guardrails:
  - Sensitive filename denylist (e.g., 账号安全.md, 机器人权限.md, *secret*, *token*, *cookie*)
  - Content secret scanner (API keys, private keys, JWT/Bearer, DB DSNs with passwords)
  - Echo-loop prevention (strips <!-- memory-sidecar-recall --> blocks & dedups by SHA-256)
  - Strictly read-only access to OPENMAUSBOT_DATA_DIR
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cjk_fts import FTS_TOKENIZER_VERSION, expand_cjk_bigrams  # noqa: E402

DEFAULT_DATA_DIR = Path(os.environ.get("OPENMAUSBOT_DATA_DIR", "/srv/magic-office/data"))
AGENT_HOME = Path(os.environ.get("AGENT_HOME") or os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")).expanduser()
DEFAULT_STATE_DB = Path(
    os.environ.get("OPENMAUSBOT_SYNC_STATE_DB", str(AGENT_HOME / "memory" / "openmausbot_sync_state.db"))
).expanduser()
HINDSIGHT_BASE_URL = (
    os.environ.get("HINDSIGHT_URL") or os.environ.get("HINDSIGHT_BASE_URL") or "http://127.0.0.1:8890"
).strip().rstrip("/")
HINDSIGHT_BANK = os.environ.get("HINDSIGHT_BANK", "hermes").strip() or "hermes"
HINDSIGHT_AUTH_TOKEN = (os.environ.get("MEMORY_HINDSIGHT_TOKEN") or os.environ.get("HINDSIGHT_AUTH_TOKEN") or "").strip()
COLD_AGE_DAYS = int(os.environ.get("OPENMAUSBOT_COLD_AGE_DAYS", "3"))

SENSITIVE_EXACT_NAMES = {
    "账号安全.md",
    "机器人权限.md",
    "credentials.md",
    "secrets.md",
    "auth.json",
    ".env",
}
SENSITIVE_SUBSTRINGS = (
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "cookie",
    "private_key",
    "apikey",
    "api_key",
    "账号安全",
    "密码",
    "密钥",
    "凭据",
)

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{24,}\b"),
    re.compile(r"postgresql(?:ql)?://[^:\s]+:[^@\s]{8,}@"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\b(?:api_key|access_token|refresh_token|client_secret|sessionid|kuaishou\.web\.cp\.api_st)\s*[:=]\s*['\"]?[A-Za-z0-9._-]{16,}"),
]

RECALL_ECHO_RE = re.compile(
    r"<!--\s*memory-sidecar-recall:start\s*-->.*?<!--\s*memory-sidecar-recall:end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")


def is_sensitive_filename(path: Path) -> bool:
    name = path.name
    lower = name.lower()
    if name in SENSITIVE_EXACT_NAMES or lower in SENSITIVE_EXACT_NAMES:
        return True
    if lower.endswith((".pem", ".key", ".p12", ".pfx", ".pgpass")):
        return True
    return any(tok in lower or tok in name for tok in SENSITIVE_SUBSTRINGS)


def contains_secret(text: str) -> str | None:
    """Return pattern index label if *text* contains a secret-like credential, else None."""
    for idx, pat in enumerate(SECRET_PATTERNS):
        if pat.search(text or ""):
            return f"secret_pattern_{idx}"
    return None


def strip_recall_echo(text: str) -> str:
    return RECALL_ECHO_RE.sub("", text or "").strip()


def chunk_markdown(text: str, max_chars: int = 1800) -> tuple[list[str], list[str]]:
    """Split markdown into heading/paragraph-aligned chunks under *max_chars*.

    Secret-bearing paragraphs are stripped *before* merging so one offending line
    never discards adjacent clean paragraphs. Returns ``(clean_chunks, blocked_rules)``.
    """
    cleaned = strip_recall_echo(text)
    if not cleaned:
        return [], []
    blocks = re.split(r"\n(?=#{1,3}\s)|\n{2,}", cleaned)
    chunks: list[str] = []
    blocked: list[str] = []
    buf = ""
    for block in blocks:
        piece = block.strip()
        if not piece:
            continue
        secret_hit = contains_secret(piece)
        if secret_hit:
            blocked.append(secret_hit)
            continue
        if len(piece) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for start in range(0, len(piece), max_chars):
                sub = piece[start : start + max_chars].strip()
                if sub:
                    chunks.append(sub)
            continue
        if buf and len(buf) + len(piece) + 2 > max_chars:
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
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS sync_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            event TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            detail TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS openmausbot_fts USING fts5(
            chunk_id UNINDEXED,
            bot_id UNINDEXED,
            bot_name,
            kind UNINDEXED,
            tier UNINDEXED,
            rel_path UNINDEXED,
            content,
            search_text,
            tokenize='unicode61'
        )
        """
    )
    conn.execute(
        "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('fts_tokenizer_version', ?)",
        (FTS_TOKENIZER_VERSION,),
    )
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
    mapping: dict[str, str] = {}
    items = raw if isinstance(raw, list) else raw.get("bots", []) if isinstance(raw, dict) else []
    if isinstance(raw, dict) and not items:
        for k, v in raw.items():
            if isinstance(v, dict):
                mapping[str(k)] = str(v.get("name") or v.get("label") or v.get("displayName") or k)
    for item in items:
        if isinstance(item, dict):
            bid = str(item.get("id") or item.get("botId") or item.get("workspaceId") or "")
            name = str(item.get("name") or item.get("label") or item.get("displayName") or bid)
            if bid:
                mapping[bid] = name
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
    payload = {
        "items": [
            {
                "content": content,
                "context": context,
                "document_id": document_id,
                "tags": tags,
            }
        ],
        "async": True,
    }
    headers = {"Content-Type": "application/json"}
    if HINDSIGHT_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {HINDSIGHT_AUTH_TOKEN}"
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")[:200]
            return 200 <= resp.status < 300, body
    except (URLError, OSError) as exc:
        return False, str(exc)


def _classify_tier(path: Path, now_ts: float, cold_age_days: int) -> tuple[str, str]:
    if path.parent.name == "log":
        match = DATE_FILE_RE.match(path.name)
        if match:
            try:
                file_dt = datetime.strptime(match.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                age_days = (now_ts - file_dt.timestamp()) / 86400.0
                return "daily_log", ("cold" if age_days > cold_age_days else "warm")
            except ValueError:
                pass
        return "daily_log", "warm"
    return "topic", "warm"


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
    now_ts = time.time()
    now_iso = datetime.now(timezone.utc).isoformat()
    workspaces_dir = data_dir / "workspaces"
    bot_names = load_bot_names(data_dir)
    conn = ensure_state_db(state_db)

    stats: dict[str, Any] = {
        "captured_at": now_iso,
        "data_dir": str(data_dir),
        "state_db": str(state_db),
        "dry_run": dry_run,
        "bots_scanned": 0,
        "files_scanned": 0,
        "files_skipped_sensitive": 0,
        "chunks_blocked_secret": 0,
        "chunks_unchanged": 0,
        "chunks_indexed": 0,
        "hindsight_pushed": 0,
        "hindsight_failed": 0,
        "cold_chunks": 0,
        "warm_chunks": 0,
    }

    if not workspaces_dir.is_dir():
        stats["status"] = "missing_workspaces_dir"
        conn.close()
        return stats

    for bot_dir in sorted(workspaces_dir.iterdir()):
        if not bot_dir.is_dir():
            continue
        mem_dir = bot_dir / "memory"
        if not mem_dir.is_dir():
            continue
        stats["bots_scanned"] += 1
        bot_id = bot_dir.name
        bot_name = bot_names.get(bot_id, bot_id[:12])

        md_files = sorted(list(mem_dir.glob("*.md")) + list((mem_dir / "log").glob("*.md")))
        for md_path in md_files:
            if not md_path.is_file():
                continue
            stats["files_scanned"] += 1
            rel_path = f"{bot_id}/{md_path.relative_to(bot_dir).as_posix()}"

            if is_sensitive_filename(md_path):
                stats["files_skipped_sensitive"] += 1
                if not dry_run:
                    conn.execute(
                        "INSERT INTO sync_audit (captured_at, event, rel_path, detail) VALUES (?, ?, ?, ?)",
                        (now_iso, "skipped_sensitive_filename", rel_path, md_path.name),
                    )
                continue

            try:
                raw_text = md_path.read_text(encoding="utf-8", errors="replace")
                mtime = md_path.stat().st_mtime
            except OSError:
                continue

            kind, tier = _classify_tier(md_path, now_ts, cold_age_days)
            chunks, blocked_rules = chunk_markdown(raw_text)
            for b_idx, secret_hit in enumerate(blocked_rules):
                stats["chunks_blocked_secret"] += 1
                if not dry_run:
                    conn.execute(
                        "INSERT INTO sync_audit (captured_at, event, rel_path, detail) VALUES (?, ?, ?, ?)",
                        (now_iso, "blocked_secret_content", rel_path, f"block={b_idx} rule={secret_hit}"),
                    )
            for idx, chunk in enumerate(chunks):

                content_sha = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
                chunk_id = f"omb:{bot_id[:12]}:{hashlib.sha256(f'{rel_path}:{idx}'.encode('utf-8')).hexdigest()[:16]}"
                row = conn.execute(
                    "SELECT content_sha256, hindsight_synced FROM synced_chunks WHERE chunk_id = ?",
                    (chunk_id,),
                ).fetchone()
                if row and row[0] == content_sha and (not push_hindsight or row[1] == 1 or tier == "cold"):
                    stats["chunks_unchanged"] += 1
                    continue

                if tier == "cold":
                    stats["cold_chunks"] += 1
                else:
                    stats["warm_chunks"] += 1

                if dry_run:
                    stats["chunks_indexed"] += 1
                    continue

                hs_ok = 0
                if push_hindsight and tier == "warm":
                    tags = ["source:openmausbot", f"bot_id:{bot_id[:12]}", f"bot:{bot_name}", f"kind:{kind}"]
                    ok, _ = retain_to_hindsight(
                        content=f"[{bot_name} / {md_path.name}]\n{chunk}",
                        context=f"OpenMausBot {bot_name} ({kind}) from {md_path.name}",
                        document_id=chunk_id,
                        tags=tags,
                        hindsight_url=hindsight_url,
                        bank=bank,
                    )
                    if ok:
                        hs_ok = 1
                        stats["hindsight_pushed"] += 1
                    else:
                        stats["hindsight_failed"] += 1

                conn.execute(
                    """
                    INSERT OR REPLACE INTO synced_chunks
                    (chunk_id, source, bot_id, bot_name, kind, tier, rel_path, content_sha256, content, file_mtime, synced_at, hindsight_synced)
                    VALUES (?, 'openmausbot', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (chunk_id, bot_id, bot_name, kind, tier, rel_path, content_sha, chunk, mtime, now_iso, hs_ok),
                )
                conn.execute("DELETE FROM openmausbot_fts WHERE chunk_id = ?", (chunk_id,))
                search_text = expand_cjk_bigrams(f"{bot_name} {md_path.stem} {chunk}")
                conn.execute(
                    """
                    INSERT INTO openmausbot_fts (chunk_id, bot_id, bot_name, kind, tier, rel_path, content, search_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (chunk_id, bot_id, bot_name, kind, tier, rel_path, chunk, search_text),
                )
                stats["chunks_indexed"] += 1

    if not dry_run:
        conn.execute("INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('last_sync_at', ?)", (now_iso,))
        conn.execute("INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('last_sync_stats', ?)", (json.dumps(stats, ensure_ascii=False),))
        conn.commit()
    conn.close()
    stats["status"] = "ok"
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Incremental memory sync from OpenMausBot workspaces")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--state-db", type=Path, default=DEFAULT_STATE_DB)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-hindsight", action="store_true")
    parser.add_argument("--cold-age-days", type=int, default=COLD_AGE_DAYS)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    result = sync_openmausbot(
        data_dir=args.data_dir,
        state_db=args.state_db,
        dry_run=args.dry_run,
        push_hindsight=not args.no_hindsight,
        cold_age_days=args.cold_age_days,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
