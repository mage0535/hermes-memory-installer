"""Lite-mode zero-infrastructure SQLite memory engine (CJK FTS5 + bi-temporal + procedural).

Provides a complete, single-file local memory backend with zero external services:
  - Declarative facts, episodic snippets, and Procedural/Skill workflows (kind='procedure')
  - Bi-temporal validity windows (valid_from, valid_to, superseded_by) for knowledge updates
  - Outcome-based reinforcement (success_count / failure_count) and temporal decay scoring
  - Auditable soft-forgetting (memory_tombstones) and strict abstention thresholds
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cjk import FTS_TOKENIZER_VERSION, build_cjk_fts_match, expand_cjk_bigrams


class LiteMemoryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        if readonly and self.db_path.is_file():
            return sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("PRAGMA journal_mode=DELETE")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS store_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS memories (
                    memory_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL DEFAULT 'fact',
                    source TEXT NOT NULL DEFAULT 'agent',
                    scope TEXT NOT NULL DEFAULT 'shared',
                    fact_key TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    valid_from TEXT NOT NULL,
                    valid_to TEXT,
                    superseded_by TEXT,
                    success_count INTEGER NOT NULL DEFAULT 0,
                    failure_count INTEGER NOT NULL DEFAULT 0,
                    created_ts REAL NOT NULL,
                    updated_ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_fact_key ON memories(fact_key) WHERE fact_key != '';
                CREATE INDEX IF NOT EXISTS idx_memories_kind ON memories(kind);
                CREATE TABLE IF NOT EXISTS memory_tombstones (
                    memory_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    forgotten_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    memory_id UNINDEXED,
                    kind UNINDEXED,
                    source UNINDEXED,
                    scope UNINDEXED,
                    title,
                    content,
                    search_text,
                    tokenize='unicode61'
                );
                """
            )
            conn.execute("INSERT OR REPLACE INTO store_meta VALUES ('fts_tokenizer_version', ?)", (FTS_TOKENIZER_VERSION,))
            conn.commit()

    def remember(
        self,
        content: str,
        *,
        kind: str = "fact",
        source: str = "agent",
        scope: str = "shared",
        fact_key: str = "",
        title: str = "",
        tags: list[str] | None = None,
        success_delta: int = 0,
        failure_delta: int = 0,
    ) -> dict[str, Any]:
        now_ts = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        norm_key = fact_key.strip().lower()
        digest = hashlib.sha256(f"{kind}:{source}:{norm_key}:{content.strip()}".encode("utf-8")).hexdigest()[:16]
        mid = f"lite:{kind}:{digest}"
        superseded: list[str] = []

        with closing(self._connect()) as conn:
            # Bi-temporal knowledge update: supersede active rows with the same fact_key
            if norm_key:
                old_rows = conn.execute(
                    "SELECT memory_id FROM memories WHERE fact_key = ? AND valid_to IS NULL AND memory_id != ?",
                    (norm_key, mid),
                ).fetchall()
                for (old_id,) in old_rows:
                    conn.execute(
                        "UPDATE memories SET valid_to = ?, superseded_by = ?, updated_ts = ? WHERE memory_id = ?",
                        (now_iso, mid, now_ts, old_id),
                    )
                    superseded.append(old_id)

            existing = conn.execute(
                "SELECT success_count, failure_count, created_ts FROM memories WHERE memory_id = ?",
                (mid,),
            ).fetchone()
            succ = (existing[0] if existing else 0) + success_delta
            fail = (existing[1] if existing else 0) + failure_delta
            created_ts = existing[2] if existing else now_ts

            conn.execute(
                """
                INSERT OR REPLACE INTO memories
                (memory_id, kind, source, scope, fact_key, title, content, tags_json,
                 valid_from, valid_to, superseded_by, success_count, failure_count, created_ts, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    mid, kind, source, scope, norm_key, title or norm_key or kind, content.strip(),
                    json.dumps(tags or [], ensure_ascii=False), now_iso, succ, fail, created_ts, now_ts,
                ),
            )
            conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (mid,))
            conn.execute(
                "INSERT INTO memories_fts VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, kind, source, scope, title or norm_key, content.strip(), expand_cjk_bigrams(f"{title} {norm_key} {' '.join(tags or [])} {content}")),
            )
            conn.commit()
        return {"ok": True, "memory_id": mid, "superseded": superseded, "valid_from": now_iso}

    def recall(
        self,
        query: str,
        *,
        kind: str = "",
        include_historical: bool = False,
        limit: int = 8,
        min_bm25_abs: float = 0.0,
    ) -> list[dict[str, Any]]:
        match_expr = build_cjk_fts_match(query)
        if not match_expr or not self.db_path.is_file():
            return []
        now_ts = time.time()
        sql = """
            SELECT m.memory_id, m.kind, m.source, m.scope, m.fact_key, m.title, m.content,
                   m.valid_from, m.valid_to, m.superseded_by, m.success_count, m.failure_count,
                   m.updated_ts, bm25(memories_fts) AS rank
            FROM memories_fts f
            JOIN memories m ON m.memory_id = f.memory_id
            WHERE memories_fts MATCH ?
              AND m.memory_id NOT IN (SELECT memory_id FROM memory_tombstones)
        """
        params: list[Any] = [match_expr]
        if not include_historical:
            sql += " AND m.valid_to IS NULL"
        if kind:
            sql += " AND m.kind = ?"
            params.append(kind)
        sql += " ORDER BY rank LIMIT ?"
        params.append(max(limit * 3, 20))

        with closing(self._connect(readonly=True)) as conn:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.Error:
                return []

        results: list[dict[str, Any]] = []
        for idx, r in enumerate(rows):
            mid, rkind, src, scope, fkey, title, content, vfrom, vto, sup, succ, fail, upd_ts, bm25_rank = r
            if min_bm25_abs > 0 and abs(float(bm25_rank or 0.0)) < min_bm25_abs:
                continue
            age_days = max(0.0, (now_ts - float(upd_ts)) / 86400.0)
            decay = math.exp(-age_days / 45.0)
            outcome_boost = 1.0 + min(0.4, math.log1p(max(0, succ)) * 0.15) - min(0.35, fail * 0.12)
            base_rrf = 1.0 / (60.0 + idx + 1)
            score = round(base_rrf * (0.7 + 0.3 * decay) * max(0.3, outcome_boost), 6)
            results.append(
                {
                    "id": mid,
                    "layer": f"lite:{rkind}",
                    "kind": rkind,
                    "source": src,
                    "scope": scope,
                    "fact_key": fkey,
                    "title": title,
                    "text": content[:600],
                    "score": score,
                    "valid_from": vfrom[:10],
                    "valid_to": (vto or "")[:10],
                    "superseded_by": sup or "",
                    "success_count": succ,
                    "failure_count": fail,
                }
            )
        results.sort(key=lambda x: float(x["score"]), reverse=True)
        return results[:limit]

    def forget(self, memory_id: str, reason: str = "user_requested") -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO memory_tombstones VALUES (?, ?, ?)",
                (memory_id, reason, now_iso),
            )
            conn.commit()
        return {"ok": True, "memory_id": memory_id, "forgotten_at": now_iso}

    def stats(self) -> dict[str, Any]:
        if not self.db_path.is_file():
            return {"active": 0, "historical": 0, "procedures": 0, "tombstones": 0}
        with closing(self._connect(readonly=True)) as conn:
            active = conn.execute("SELECT count(*) FROM memories WHERE valid_to IS NULL").fetchone()[0]
            hist = conn.execute("SELECT count(*) FROM memories WHERE valid_to IS NOT NULL").fetchone()[0]
            procs = conn.execute("SELECT count(*) FROM memories WHERE kind = 'procedure' AND valid_to IS NULL").fetchone()[0]
            tombs = conn.execute("SELECT count(*) FROM memory_tombstones").fetchone()[0]
        return {"active": active, "historical": hist, "procedures": procs, "tombstones": tombs}
