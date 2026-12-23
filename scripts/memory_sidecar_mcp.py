#!/usr/bin/env python3
"""High-performance native stdio MCP Server for Memory Sidecar v3.7 (zero deps).

Optimizations:
  - Parallel ThreadPoolExecutor fan-out for multi-layer recall & health probes
  - In-memory CJK-indexed KMM notes cache (invalidated by directory mtime_ns)
  - Cached read-only SQLite connection (reopened only on DB mtime_ns/size change)
  - True cross-layer RRF score fusion + content-fingerprint deduplication
  - Deterministic content-hashed document_id in memory_remember (collision-free)
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cjk_fts import build_cjk_fts_match, expand_cjk_query_terms, separate_cjk_ascii  # noqa: E402
from openmausbot_memory_sync import contains_secret, retain_to_hindsight  # noqa: E402

SERVER_NAME, SERVER_VERSION = "memory-sidecar-mcp", "3.7.0"
AGENT_HOME = Path(os.environ.get("AGENT_HOME") or os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
HINDSIGHT_URL = (os.environ.get("HINDSIGHT_URL") or os.environ.get("HINDSIGHT_BASE_URL") or "http://127.0.0.1:8890").strip().rstrip("/")
HINDSIGHT_BANK = (os.environ.get("HINDSIGHT_BANK") or "hermes").strip() or "hermes"
HINDSIGHT_TOKEN = (os.environ.get("MEMORY_HINDSIGHT_TOKEN") or os.environ.get("HINDSIGHT_AUTH_TOKEN") or "").strip()
GBRAIN_URL = (os.environ.get("GBRAIN_URL") or os.environ.get("GBRAIN_BASE_URL") or "http://127.0.0.1:8878").strip().rstrip("/")
EMBED_URL = (os.environ.get("EMBEDDING_API_URL") or "http://127.0.0.1:8766/health").strip()
OPENMAUSBOT_STATE_DB = Path(os.environ.get("OPENMAUSBOT_SYNC_STATE_DB", AGENT_HOME / "memory" / "openmausbot_sync_state.db")).expanduser()
TOMBSTONE_DB = Path(os.environ.get("MEMORY_TOMBSTONE_DB", AGENT_HOME / "memory" / "memory_tombstones.db")).expanduser()
KMM_NOTES_DIR = Path(os.environ.get("KMM_NOTES_DIR", "/srv/knowledge/notes")).expanduser()

_POOL = ThreadPoolExecutor(max_workers=4)
_CACHE_LOCK = threading.Lock()
_KMM_CACHE: dict[Path, tuple[int, dict[str, list[tuple[str, str]]], dict[str, tuple[str, str]]]] = {}
_RO_DB_CACHE: dict[Path, tuple[tuple[int, int], sqlite3.Connection]] = {}


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 8) -> tuple[bool, Any]:
    headers = {"Accept": "application/json"}
    if HINDSIGHT_TOKEN and url.startswith(HINDSIGHT_URL):
        headers["Authorization"] = f"Bearer {HINDSIGHT_TOKEN}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return True, json.loads(resp.read().decode("utf-8", errors="replace"))
    except (URLError, OSError, json.JSONDecodeError) as exc:
        return False, str(exc)


def _get_ro_conn(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        st = db_path.stat()
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        cached = _RO_DB_CACHE.get(db_path)
        if cached and cached[0] == sig:
            return cached[1]
        if cached:
            try:
                cached[1].close()
            except sqlite3.Error:
                pass
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
        _RO_DB_CACHE[db_path] = (sig, conn)
        return conn


def _load_tombstone_ids(db_path: Path | None = None) -> set[str]:
    conn = _get_ro_conn(db_path or TOMBSTONE_DB)
    if conn is None:
        return set()
    try:
        return {str(r[0]) for r in conn.execute("SELECT memory_id FROM memory_tombstones").fetchall()}
    except sqlite3.Error:
        return set()


def _hindsight_recall(query: str, budget: str = "low", max_tokens: int = 1024) -> list[dict[str, Any]]:
    ok, data = _http_json(
        f"{HINDSIGHT_URL}/v1/default/banks/{HINDSIGHT_BANK}/memories/recall",
        {"query": query, "budget": budget, "max_tokens": max_tokens},
        timeout=10,
    )
    if not ok or not isinstance(data, dict):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(data.get("results") or []):
        if not isinstance(item, dict) or not (text := str(item.get("text") or "").strip()):
            continue
        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        raw = float(scores.get("combined") or scores.get("rerank") or scores.get("score") or 0.0)
        proofs = int(item.get("proof_count") or 0)
        boost = 1.0 + min(0.35, raw * 0.25) + min(0.25, math.log1p(max(0, proofs)) * 0.1)
        out.append({
            "id": str(item.get("id") or f"hs:{idx}"),
            "layer": "warm:hindsight",
            "source": "hindsight",
            "title": str(item.get("context") or item.get("type") or "fact")[:80],
            "text": text[:600],
            "score": round((1.0 / (60.0 + idx + 1)) * boost, 6),
            "proof_count": proofs,
            "date": str(item.get("mentioned_at") or item.get("occurred_start") or "")[:10],
        })
    return out


def _openmausbot_fts_recall(query: str, *, db_path: Path | None = None, bot_id: str = "", limit: int = 8) -> list[dict[str, Any]]:
    conn = _get_ro_conn(db_path or OPENMAUSBOT_STATE_DB)
    match_expr = build_cjk_fts_match(query)
    if conn is None or not match_expr:
        return []
    sql = "SELECT chunk_id, bot_id, bot_name, kind, tier, rel_path, content FROM openmausbot_fts WHERE openmausbot_fts MATCH ?"
    params: list[Any] = [match_expr]
    if bot_id:
        sql += " AND bot_id = ?"
        params.append(bot_id)
    sql += " ORDER BY bm25(openmausbot_fts) LIMIT ?"
    params.append(limit)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []
    return [
        {
            "id": str(cid),
            "layer": f"{tier}:openmausbot_fts",
            "source": f"openmausbot:{bname}",
            "bot_id": str(bid),
            "title": f"{bname} ({kind}: {Path(rel_path).name})",
            "text": str(content)[:600],
            "score": round((1.0 / (60.0 + idx + 1)) * (1.15 if tier == "warm" else 1.0), 6),
            "date": "",
        }
        for idx, (cid, bid, bname, kind, tier, rel_path, content) in enumerate(rows)
    ]


def _get_kmm_index(notes_dir: Path) -> tuple[dict[str, list[tuple[str, str]]], dict[str, tuple[str, str]]] | None:
    if not notes_dir.is_dir():
        return None
    try:
        dir_mtime = notes_dir.stat().st_mtime_ns
    except OSError:
        return None
    with _CACHE_LOCK:
        cached = _KMM_CACHE.get(notes_dir)
        if cached and cached[0] == dir_mtime:
            return cached[1], cached[2]
    inv: dict[str, list[tuple[str, str]]] = {}
    docs: dict[str, tuple[str, str]] = {}
    for md in sorted(notes_dir.rglob("*.md"))[:500]:
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        nid = f"kmm:{md.stem}"
        docs[nid] = (md.stem, text[:500])
        tokens = set(expand_cjk_query_terms([separate_cjk_ascii(md.stem + " " + text[:4000]).lower()], max_terms=128))
        for tok in tokens:
            inv.setdefault(tok, []).append((nid, md.stem))
    with _CACHE_LOCK:
        _KMM_CACHE[notes_dir] = (dir_mtime, inv, docs)
    return inv, docs


def _kmm_notes_recall(query: str, *, notes_dir: Path | None = None, limit: int = 4) -> list[dict[str, Any]]:
    idx_data = _get_kmm_index(notes_dir or KMM_NOTES_DIR)
    if idx_data is None:
        return []
    inv, docs = idx_data
    q_terms = expand_cjk_query_terms([separate_cjk_ascii(query).lower()], max_terms=16)
    counts: dict[str, int] = {}
    for tok in q_terms:
        for nid, _stem in inv.get(tok, ()):
            counts[nid] = counts.get(nid, 0) + 1
    ranked = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:limit]
    return [
        {
            "id": nid,
            "layer": "knowledge:kmm",
            "source": "kmm",
            "title": docs[nid][0],
            "text": docs[nid][1],
            "score": round(1.0 / (60.0 + i + 1), 6),
            "date": "",
        }
        for i, (nid, _c) in enumerate(ranked)
    ]


def _fuse_candidates(candidates: list[dict[str, Any]], tombstones: set[str], limit: int) -> list[dict[str, Any]]:
    fused: dict[str, dict[str, Any]] = {}
    for item in candidates:
        if item.get("id") in tombstones:
            continue
        fp = hashlib.sha256(item.get("text", "")[:240].strip().encode("utf-8")).hexdigest()[:16]
        if fp in fused:
            fused[fp]["score"] = round(float(fused[fp]["score"]) + float(item.get("score") or 0.0), 6)
            fused[fp].setdefault("also_in", []).append(item.get("layer", ""))
        else:
            fused[fp] = dict(item)
    ranked = sorted(fused.values(), key=lambda x: float(x.get("score") or 0.0), reverse=True)
    return ranked[:limit]


def tool_memory_recall(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    scope = str(args.get("scope") or "all").strip().lower()
    bot_id = str(args.get("bot_id") or "").strip()
    budget = str(args.get("budget") or "low").strip().lower()
    limit = max(1, min(20, int(args.get("limit") or 8)))

    futs = []
    if scope in {"all", "hermes", "warm"}:
        futs.append(_POOL.submit(_hindsight_recall, query, budget))
    if scope in {"all", "openmausbot", "cold"}:
        futs.append(_POOL.submit(_openmausbot_fts_recall, query, bot_id=bot_id, limit=limit))
    if scope in {"all", "knowledge", "kmm"}:
        futs.append(_POOL.submit(_kmm_notes_recall, query, limit=max(2, limit // 2)))

    candidates: list[dict[str, Any]] = []
    for f in futs:
        candidates.extend(f.result())
    top = _fuse_candidates(candidates, _load_tombstone_ids(), limit)
    return {"ok": True, "query": query, "scope": scope, "count": len(top), "results": top}


def tool_memory_remember(args: dict[str, Any]) -> dict[str, Any]:
    fact = str(args.get("fact") or "").strip()
    if not fact:
        return {"ok": False, "error": "fact is required"}
    if hit := contains_secret(fact):
        return {"ok": False, "blocked": True, "error": f"blocked by secret guardrail ({hit})"}
    source = str(args.get("source") or "agent").strip()
    bot_id = str(args.get("bot_id") or "").strip()
    tags = [str(t) for t in (args.get("tags") or []) if str(t).strip()] + [f"source:{source}"]
    if bot_id:
        tags.append(f"bot_id:{bot_id[:12]}")
    doc_id = f"mcp:{source}:{hashlib.sha256(fact.encode('utf-8')).hexdigest()[:16]}"
    ok, detail = retain_to_hindsight(content=fact, context=f"Explicit remember via MCP ({source})", document_id=doc_id, tags=list(dict.fromkeys(tags)), hindsight_url=HINDSIGHT_URL, bank=HINDSIGHT_BANK)
    return {"ok": ok, "document_id": doc_id, "detail": detail}


def tool_memory_entity(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "name is required"}
    f_rec = _POOL.submit(tool_memory_recall, {"query": name, "scope": "all", "budget": "low", "limit": 6})
    gbrain_hits = ""
    try:
        proc = subprocess.run(["gbrain", "search", name, "--limit", "3"], capture_output=True, text=True, timeout=6)
        if proc.returncode == 0:
            gbrain_hits = proc.stdout.strip()[:1200]
    except (OSError, subprocess.SubprocessError):
        pass
    return {"ok": True, "entity": name, "memories": f_rec.result().get("results", []), "gbrain_excerpt": gbrain_hits}


def tool_memory_forget(args: dict[str, Any]) -> dict[str, Any]:
    mid = str(args.get("memory_id") or "").strip()
    if not mid:
        return {"ok": False, "error": "memory_id is required"}
    reason = str(args.get("reason") or "user_requested").strip()
    now_iso = datetime.now(timezone.utc).isoformat()
    TOMBSTONE_DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(TOMBSTONE_DB))) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS memory_tombstones (memory_id TEXT PRIMARY KEY, reason TEXT NOT NULL, forgotten_at TEXT NOT NULL)")
        conn.execute("INSERT OR REPLACE INTO memory_tombstones VALUES (?, ?, ?)", (mid, reason, now_iso))
        conn.commit()
    return {"ok": True, "memory_id": mid, "forgotten_at": now_iso}


def tool_memory_health(_args: dict[str, Any]) -> dict[str, Any]:
    f_hs = _POOL.submit(_http_json, f"{HINDSIGHT_URL}/health", None, 4)
    f_gb = _POOL.submit(_http_json, f"{GBRAIN_URL}/health", None, 4)
    f_em = _POOL.submit(_http_json, EMBED_URL, None, 4)
    hs_ok, hs = f_hs.result()
    gb_ok, gb = f_gb.result()
    em_ok, em = f_em.result()
    sync_meta: dict[str, Any] = {}
    if conn := _get_ro_conn(OPENMAUSBOT_STATE_DB):
        try:
            sync_meta = {k: v for k, v in conn.execute("SELECT key, value FROM sync_meta").fetchall()}
            sync_meta["chunks_total"] = conn.execute("SELECT count(*) FROM synced_chunks").fetchone()[0]
        except sqlite3.Error:
            pass
    return {"ok": hs_ok and gb_ok, "server": SERVER_NAME, "version": SERVER_VERSION, "hindsight": {"ok": hs_ok, "detail": hs}, "gbrain": {"ok": gb_ok, "detail": gb}, "embedder": {"ok": em_ok, "detail": em}, "openmausbot_sync": sync_meta}


TOOLS = [
    {"name": "memory_recall", "description": "Fused recall across Hindsight 1.4+, OpenMausBot CJK FTS5, and KMM notes.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "scope": {"type": "string", "enum": ["all", "hermes", "openmausbot", "knowledge"], "default": "all"}, "bot_id": {"type": "string"}, "budget": {"type": "string", "enum": ["low", "mid", "high"], "default": "low"}, "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20}}, "required": ["query"]}},
    {"name": "memory_remember", "description": "Save a durable fact to shared warm memory after secret checks.", "inputSchema": {"type": "object", "properties": {"fact": {"type": "string"}, "source": {"type": "string", "default": "agent"}, "bot_id": {"type": "string", "default": ""}, "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["fact"]}},
    {"name": "memory_entity", "description": "Structured entity lookup across gbrain, Hindsight, and OpenMausBot.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "memory_forget", "description": "Soft-invalidate a memory ID from future recalls.", "inputSchema": {"type": "object", "properties": {"memory_id": {"type": "string"}, "reason": {"type": "string", "default": "user_requested"}}, "required": ["memory_id"]}},
    {"name": "memory_health", "description": "Live health probe of Hindsight, gbrain, embedder, and OpenMausBot sync.", "inputSchema": {"type": "object", "properties": {}}},
]
TOOL_HANDLERS = {"memory_recall": tool_memory_recall, "memory_remember": tool_memory_remember, "memory_entity": tool_memory_entity, "memory_forget": tool_memory_forget, "memory_health": tool_memory_health}


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": str(params.get("protocolVersion") or "2024-11-05"), "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        handler = TOOL_HANDLERS.get(str(params.get("name") or ""))
        if not handler:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown tool: {params.get('name')}"}}
        res = handler(params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}], "isError": not bool(res.get("ok", True))}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_stdio() -> int:
    for line in sys.stdin:
        if s := line.strip():
            try:
                reply = handle_rpc(json.loads(s))
            except json.JSONDecodeError:
                continue
            if reply is not None:
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
