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
import os
import sqlite3
import struct
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from .cjk import FTS_TOKENIZER_VERSION, build_cjk_fts_match, expand_cjk_bigrams

try:
    import sqlite_vec as _sqlite_vec  # type: ignore[import-not-found]
except ImportError:
    _sqlite_vec = None


def _pack_f32(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _fetch_embedding(text: str, endpoint: str, model: str = "", timeout: int = 6) -> list[float] | None:
    if not endpoint or not text.strip():
        return None
    url = endpoint.rstrip("/")
    if url.endswith("/health"):
        url = url[:-7] + "/v1/embeddings"
    elif not url.endswith("/embeddings"):
        url = f"{url}/v1/embeddings"
    payload: dict[str, Any] = {"input": text[:2000]}
    if model:
        payload["model"] = model
    req = Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        items = data.get("data") or []
        if items and isinstance(items[0].get("embedding"), list):
            return [float(x) for x in items[0]["embedding"]]
    except (URLError, OSError, json.JSONDecodeError, ValueError, TypeError):
        return None
    return None


class LiteMemoryStore:
    def __init__(self, db_path: Path, *, embedding_url: str | None = None, embedding_dim: int = 384) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedding_url = (embedding_url if embedding_url is not None else os.environ.get("MEMORY_LITE_EMBEDDING_URL", "")).strip()
        self.embedding_dim = embedding_dim
        self.vector_enabled = False
        self._init_schema()

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        if readonly and self.db_path.is_file():
            conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        else:
            conn = sqlite3.connect(str(self.db_path))
            conn.execute("PRAGMA journal_mode=DELETE")
        if _sqlite_vec is not None:
            try:
                conn.enable_load_extension(True)
                _sqlite_vec.load(conn)
                conn.enable_load_extension(False)
            except (sqlite3.Error, AttributeError):
                pass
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
            if _sqlite_vec is not None:
                try:
                    conn.execute(
                        f"CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec USING vec0(memory_id TEXT PRIMARY KEY, embedding float[{self.embedding_dim}])"
                    )
                    self.vector_enabled = True
                except sqlite3.Error:
                    self.vector_enabled = False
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
            if self.vector_enabled and self.embedding_url:
                vec = _fetch_embedding(f"{title} {content}", self.embedding_url)
                if vec and len(vec) == self.embedding_dim:
                    try:
                        conn.execute("DELETE FROM memories_vec WHERE memory_id = ?", (mid,))
                        conn.execute("INSERT INTO memories_vec (memory_id, embedding) VALUES (?, ?)", (mid, _pack_f32(vec)))
                    except sqlite3.Error:
                        pass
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
        # Optional sqlite-vec semantic boost (fused via RRF when available)
        if self.vector_enabled and self.embedding_url:
            q_vec = _fetch_embedding(query, self.embedding_url)
            if q_vec and len(q_vec) == self.embedding_dim:
                with closing(self._connect(readonly=True)) as conn:
                    try:
                        vec_rows = conn.execute(
                            "SELECT memory_id, distance FROM memories_vec WHERE embedding MATCH ? ORDER BY distance LIMIT ?",
                            (_pack_f32(q_vec), max(limit * 2, 10)),
                        ).fetchall()
                    except sqlite3.Error:
                        vec_rows = []
                    by_id = {r["id"]: r for r in results}
                    for v_idx, (vmid, _dist) in enumerate(vec_rows):
                        v_rrf = round(1.0 / (60.0 + v_idx + 1), 6)
                        if vmid in by_id:
                            by_id[vmid]["score"] = round(float(by_id[vmid]["score"]) + v_rrf, 6)
                        else:
                            mrow = conn.execute(
                                "SELECT memory_id, kind, source, scope, fact_key, title, content, valid_from, valid_to, superseded_by, success_count, failure_count "
                                "FROM memories WHERE memory_id = ? AND memory_id NOT IN (SELECT memory_id FROM memory_tombstones)",
                                (vmid,),
                            ).fetchone()
                            if mrow and (include_historical or mrow[8] is None) and (not kind or mrow[1] == kind):
                                results.append({
                                    "id": mrow[0], "layer": f"lite_vec:{mrow[1]}", "kind": mrow[1], "source": mrow[2],
                                    "scope": mrow[3], "fact_key": mrow[4], "title": mrow[5], "text": mrow[6][:600],
                                    "score": v_rrf, "valid_from": mrow[7][:10], "valid_to": (mrow[8] or "")[:10],
                                    "superseded_by": mrow[9] or "", "success_count": mrow[10], "failure_count": mrow[11],
                                })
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
        return {"active": active, "historical": hist, "procedures": procs, "tombstones": tombs, "vector_enabled": self.vector_enabled}
