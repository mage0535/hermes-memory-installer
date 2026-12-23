"""Sleep-Time Compute: offline nightly memory consolidation, dedup & decay.

Runs asynchronously during off-peak hours (e.g., systemd timer at 03:30 UTC) so
foreground chat turns stay fast while background memory quality continuously improves:
  1. Deduplicates exact/near-duplicate active memories in LiteMemoryStore
  2. Flags stale low-hit entries older than STALE_DAYS for review/archival
  3. Reports consolidation metrics as machine-readable JSON
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .lite_store import LiteMemoryStore


def run_sleep_consolidation(
    db_path: Path,
    *,
    stale_days: int = 90,
    dry_run: bool = False,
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
    }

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
    p.add_argument("--stale-days", type=int, default=90)
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    print(json.dumps(run_sleep_consolidation(a.db, stale_days=a.stale_days, dry_run=a.dry_run), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
