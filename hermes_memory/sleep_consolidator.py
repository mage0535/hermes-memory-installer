"""Sleep-Time Compute: offline nightly memory consolidation, dedup, decay & LLM distillation.

Runs asynchronously during off-peak hours (e.g., systemd timer at 03:30 UTC):
  1. Deduplicates exact/near-duplicate active memories in LiteMemoryStore
  2. Flags stale low-hit entries older than STALE_DAYS for review/archival
  3. Optional LLM distillation (--llm-extract): reads recent OpenMausBot/workspace
     chunks from sync DB, extracts structured durable facts & verified procedures via
     an OpenAI-compatible chat endpoint, filters secrets, and stores bi-temporally.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from .connectors import contains_secret
from .lite_store import LiteMemoryStore

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _call_llm_distill(
    corpus: str,
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: int = 45,
) -> tuple[bool, dict[str, Any] | str]:
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions" if url.endswith("/v1") else f"{url}/v1/chat/completions"
    prompt = (
        "You are an offline memory consolidation engine. From the recent agent logs below, extract ONLY "
        "high-value durable facts and reusable operational procedures. Never include secrets, tokens, or "
        "ephemeral noise. Return strict JSON with keys:\n"
        '{"facts": [{"fact_key": "domain.topic", "content": "concise fact"}], '
        '"procedures": [{"title": "short title", "steps": "verified steps", "outcome": "success"}]}\n\n'
        f"Logs:\n{corpus[:16000]}"
    )
    payload = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": "Output valid JSON only. No markdown commentary."},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        m = _JSON_BLOCK_RE.search(content)
        if not m:
            return False, "no_json_in_llm_response"
        parsed = json.loads(m.group(0))
        return isinstance(parsed, dict), parsed if isinstance(parsed, dict) else "json_not_object"
    except (URLError, OSError, json.JSONDecodeError, KeyError, IndexError) as exc:
        return False, str(exc)


def _load_recent_sync_corpus(sync_db: Path, since_hours: int = 24, max_chars: int = 16000) -> str:
    if not sync_db.is_file():
        return ""
    cutoff = time.time() - since_hours * 3600
    parts: list[str] = []
    total = 0
    with closing(sqlite3.connect(f"file:{sync_db}?mode=ro", uri=True)) as conn:
        try:
            rows = conn.execute(
                "SELECT bot_name, rel_path, content FROM synced_chunks WHERE file_mtime >= ? ORDER BY file_mtime DESC LIMIT 60",
                (cutoff,),
            ).fetchall()
        except sqlite3.Error:
            return ""
    for bot_name, rel_path, content in rows:
        entry = f"[{bot_name} | {Path(rel_path).name}]\n{content[:800]}\n"
        if total + len(entry) > max_chars:
            break
        parts.append(entry)
        total += len(entry)
    return "\n".join(parts)


def migrate_legacy_sleep_rows(store: LiteMemoryStore, *, dry_run: bool = False) -> int:
    """Bring rows distilled before the namespace fix (v4.0 takeover audit) under the same rules.

    Older consolidator runs wrote LLM facts with bare fact_keys (so they could supersede a
    human fact with the same key), without the ``unverified`` tag, and gave procedures a
    self-awarded success. Idempotent: only rows whose fact_key lacks the ``sleep:`` prefix move.
    """
    with closing(store._connect()) as conn:
        rows = conn.execute(
            "SELECT memory_id, kind, fact_key, tags_json FROM memories "
            "WHERE source = 'sleep_consolidator' AND fact_key != '' AND fact_key NOT LIKE 'sleep:%'"
        ).fetchall()
        if dry_run or not rows:
            return len(rows)
        for mid, kind, fkey, tags_json in rows:
            try:
                tags = list(json.loads(tags_json or "[]"))
            except (ValueError, TypeError):
                tags = []
            if "unverified" not in tags:
                tags.append("unverified")
            params = [f"sleep:{fkey}", json.dumps(tags, ensure_ascii=False), time.time(), mid]
            extra = ", success_count = 0, failure_count = 0" if kind == "procedure" else ""
            conn.execute(f"UPDATE memories SET fact_key = ?, tags_json = ?, updated_ts = ?{extra} WHERE memory_id = ?", params)
        conn.commit()
    return len(rows)


def run_sleep_consolidation(
    db_path: Path,
    *,
    stale_days: int = 90,
    dry_run: bool = False,
    sync_db: Path | None = None,
    llm_extract: bool = False,
    llm_base_url: str = "",
    llm_api_key: str = "",
    llm_model: str = "",
    since_hours: int = 24,
) -> dict[str, Any]:
    now_ts = time.time()
    now_iso = datetime.now(timezone.utc).isoformat()
    store = LiteMemoryStore(db_path)
    report: dict[str, Any] = {
        "captured_at": now_iso,
        "db_path": str(db_path),
        "dry_run": dry_run,
        "scanned": 0,
        "duplicates_superseded": 0,
        "stale_candidates": 0,
        "active_procedures": 0,
        "llm_status": "disabled",
        "llm_facts_extracted": 0,
        "llm_procedures_extracted": 0,
        "llm_blocked_secret": 0,
    }
    report["legacy_sleep_rows_migrated"] = migrate_legacy_sleep_rows(store, dry_run=dry_run)

    # Optional LLM nightly distillation from recent workspace logs
    if llm_extract:
        base_url = (llm_base_url or os.environ.get("SLEEP_LLM_BASE_URL") or os.environ.get("KMM_LLM_BASE_URL") or "").strip()
        api_key = (llm_api_key or os.environ.get("SLEEP_LLM_API_KEY") or os.environ.get("KMM_LLM_API_KEY") or "").strip()
        model = (llm_model or os.environ.get("SLEEP_LLM_MODEL") or os.environ.get("KMM_LLM_MODEL") or "deepseek-chat").strip()
        corpus = _load_recent_sync_corpus(sync_db, since_hours=since_hours) if sync_db else ""
        if not base_url or not api_key:
            report["llm_status"] = "skipped_unconfigured"
        elif not corpus:
            report["llm_status"] = "skipped_no_recent_logs"
        else:
            ok, parsed = _call_llm_distill(corpus, base_url=base_url, api_key=api_key, model=model)
            if not ok or not isinstance(parsed, dict):
                report["llm_status"] = f"error:{parsed}"
            else:
                report["llm_status"] = "ok"
                for item in (parsed.get("facts") or [])[:25]:
                    if not isinstance(item, dict):
                        continue
                    content = str(item.get("content") or "").strip()
                    fkey = str(item.get("fact_key") or "").strip()
                    if not content:
                        continue
                    if contains_secret(content):
                        report["llm_blocked_secret"] += 1
                        continue
                    if not dry_run:
                        # Namespace LLM-chosen keys so a distilled fact can never supersede a fact
                        # written by a person/agent under the same key (memory-poisoning guard).
                        store.remember(content, kind="fact", source="sleep_consolidator",
                                       fact_key=f"sleep:{fkey}" if fkey else "", tags=["sleep:distilled", "unverified"])
                    report["llm_facts_extracted"] += 1
                for proc in (parsed.get("procedures") or [])[:15]:
                    if not isinstance(proc, dict):
                        continue
                    title = str(proc.get("title") or "").strip()
                    steps = str(proc.get("steps") or "").strip()
                    if not title or not steps:
                        continue
                    if contains_secret(steps):
                        report["llm_blocked_secret"] += 1
                        continue
                    if not dry_run:
                        # No success/failure credit from the LLM's own claim: re-extracting the same
                        # procedure nightly must not inflate its ranking. Outcomes come from agents
                        # via memory_procedure(save, outcome=...).
                        store.remember(
                            steps,
                            kind="procedure",
                            source="sleep_consolidator",
                            fact_key=f"sleep:proc:{title.lower()}",
                            title=title,
                            tags=["sleep:procedure", "unverified"],
                        )
                    report["llm_procedures_extracted"] += 1

    # Deterministic dedup & staleness sweep
    with closing(store._connect()) as conn:
        rows = conn.execute(
            """
            SELECT memory_id, kind, fact_key, content, success_count, failure_count, updated_ts
            FROM memories
            WHERE valid_to IS NULL
              AND memory_id NOT IN (SELECT memory_id FROM memory_tombstones)
            ORDER BY updated_ts DESC
            """
        ).fetchall()
        report["scanned"] = len(rows)

        seen_fp: dict[str, str] = {}
        for mid, kind, _fkey, content, succ, _fail, upd_ts in rows:
            if kind == "procedure":
                report["active_procedures"] += 1
            fp = hashlib.sha256(" ".join(content.lower().split())[:240].encode("utf-8")).hexdigest()[:16]
            if fp in seen_fp:
                report["duplicates_superseded"] += 1
                if not dry_run:
                    conn.execute(
                        "UPDATE memories SET valid_to = ?, superseded_by = ?, updated_ts = ? WHERE memory_id = ?",
                        (now_iso, seen_fp[fp], now_ts, mid),
                    )
                continue
            seen_fp[fp] = mid
            age_days = (now_ts - float(upd_ts)) / 86400.0
            if age_days > stale_days and int(succ) == 0:
                report["stale_candidates"] += 1

        if not dry_run:
            conn.execute("INSERT OR REPLACE INTO store_meta VALUES ('last_sleep_consolidation_at', ?)", (now_iso,))
            conn.commit()
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run offline Sleep-Time memory consolidation")
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--sync-db", type=Path, default=None)
    p.add_argument("--stale-days", type=int, default=90)
    p.add_argument("--since-hours", type=int, default=24)
    p.add_argument("--llm-extract", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    res = run_sleep_consolidation(
        a.db,
        stale_days=a.stale_days,
        dry_run=a.dry_run,
        sync_db=a.sync_db,
        llm_extract=a.llm_extract,
        since_hours=a.since_hours,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
