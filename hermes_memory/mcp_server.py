"""Dual-mode (Lite SQLite + Pro PG/Hindsight/GBrain) MCP Server v4.0 (stdio + HTTP).

Tools exposed (6):
  - memory_recall    : fused recall across LiteStore, Hindsight 1.4+, OpenMausBot FTS5, and KMM notes
  - memory_remember  : secret-gated fact retention (bi-temporal fact_key supersession in Lite + Hindsight in Pro)
  - memory_procedure : store/recall verified operational procedures & playbooks with outcome counts
  - memory_entity    : structured entity lookup across gbrain 0.60+, LiteStore, and Hindsight
  - memory_forget    : auditable soft-invalidation via tombstone table
  - memory_health    : concurrent health probe of active layers
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from . import __version__
from .cjk import build_cjk_fts_match, expand_cjk_query_terms, separate_cjk_ascii
from .connectors import contains_secret, delete_hindsight_document, retain_to_hindsight
from .lite_store import LiteMemoryStore

SERVER_NAME = "memory-sidecar-mcp"
SERVER_VERSION = __version__

MODE = (os.environ.get("MEMORY_SIDECAR_MODE") or "auto").strip().lower()  # lite | pro | auto
AGENT_HOME = Path(os.environ.get("AGENT_HOME") or os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
LITE_DB = Path(os.environ.get("MEMORY_LITE_DB", AGENT_HOME / "memory" / "memory_lite.db")).expanduser()
HINDSIGHT_URL = (os.environ.get("HINDSIGHT_URL") or os.environ.get("HINDSIGHT_BASE_URL") or "http://127.0.0.1:8890").strip().rstrip("/")
HINDSIGHT_BANK = (os.environ.get("HINDSIGHT_BANK") or "hermes").strip() or "hermes"
HINDSIGHT_TOKEN = (os.environ.get("MEMORY_HINDSIGHT_TOKEN") or os.environ.get("HINDSIGHT_AUTH_TOKEN") or "").strip()
GBRAIN_URL = (os.environ.get("GBRAIN_URL") or os.environ.get("GBRAIN_BASE_URL") or "http://127.0.0.1:8878").strip().rstrip("/")
EMBED_URL = (os.environ.get("EMBEDDING_API_URL") or "http://127.0.0.1:8766/health").strip()
OPENMAUSBOT_STATE_DB = Path(os.environ.get("OPENMAUSBOT_SYNC_STATE_DB", AGENT_HOME / "memory" / "openmausbot_sync_state.db")).expanduser()
# Accept both names: OLD Hermes config.yaml historically sets KMM_NOTES_ROOT.
KMM_NOTES_DIR = Path(os.environ.get("KMM_NOTES_DIR") or os.environ.get("KMM_NOTES_ROOT") or "/srv/knowledge/notes").expanduser()

_POOL = ThreadPoolExecutor(max_workers=4)
_CACHE_LOCK = threading.Lock()
_KMM_CACHE: dict[Path, tuple[int, dict[str, list[tuple[str, str]]], dict[str, tuple[str, str]]]] = {}
_RO_DB_CACHE: dict[Path, tuple[tuple[int, int], sqlite3.Connection]] = {}


_LITE_STORE: LiteMemoryStore | None = None


def _lite_store() -> LiteMemoryStore:
    # Build once: LiteMemoryStore.__init__ runs a schema write transaction, which must
    # not happen on every read-only recall (write-lock contention + RO cache churn).
    global _LITE_STORE
    with _CACHE_LOCK:
        if _LITE_STORE is None or _LITE_STORE.db_path != LITE_DB.expanduser():
            _LITE_STORE = LiteMemoryStore(LITE_DB)
        return _LITE_STORE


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


def _hindsight_recall(query: str, budget: str = "low", max_tokens: int = 1024) -> list[dict[str, Any]]:
    if MODE == "lite":
        return []
    ok, data = _http_json(
        f"{HINDSIGHT_URL}/v1/default/banks/{HINDSIGHT_BANK}/memories/recall",
        {"query": query, "budget": budget, "max_tokens": max_tokens},
        timeout=8,
    )
    if not ok or not isinstance(data, dict):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(data.get("results") or []):
        if not isinstance(item, dict) or not (text := str(item.get("text") or "").strip()):
            continue
        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        # Hindsight >=1.4 reports {"final", "reranker"}; <=0.9 used {"combined", "rerank", "score"}.
        # Prefer the 0..1 reranker score so the boost stays bounded.
        raw = float(scores.get("reranker") or scores.get("rerank") or scores.get("combined") or scores.get("score") or 0.0)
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


def _openmausbot_fts_recall(query: str, *, bot_id: str = "", limit: int = 8) -> list[dict[str, Any]]:
    conn = _get_ro_conn(OPENMAUSBOT_STATE_DB)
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


def _kmm_notes_recall(query: str, *, limit: int = 4) -> list[dict[str, Any]]:
    if not KMM_NOTES_DIR.is_dir():
        return []
    # Notes live in nested <category>/<topic>/ dirs, so the top-level dir mtime does not
    # change on edits. Use a signature over all note files (count + newest mtime).
    try:
        md_files = sorted(KMM_NOTES_DIR.rglob("*.md"))[:500]
        dir_mtime = hash((len(md_files), max((p.stat().st_mtime_ns for p in md_files), default=0)))
    except OSError:
        return []
    with _CACHE_LOCK:
        cached = _KMM_CACHE.get(KMM_NOTES_DIR)
    if cached and cached[0] == dir_mtime:
        inv, docs = cached[1], cached[2]
    else:
        inv, docs = {}, {}
        for md in md_files:
            try:
                text = md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            nid = f"kmm:{md.stem}"
            docs[nid] = (md.stem, text[:500])
            for tok in set(expand_cjk_query_terms([separate_cjk_ascii(md.stem + " " + text[:4000]).lower()], max_terms=128)):
                inv.setdefault(tok, []).append((nid, md.stem))
        with _CACHE_LOCK:
            _KMM_CACHE[KMM_NOTES_DIR] = (dir_mtime, inv, docs)

    counts: dict[str, int] = {}
    for tok in expand_cjk_query_terms([separate_cjk_ascii(query).lower()], max_terms=16):
        for nid, _ in inv.get(tok, ()):
            counts[nid] = counts.get(nid, 0) + 1
    ranked = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:limit]
    return [
        {"id": nid, "layer": "knowledge:kmm", "source": "kmm", "title": docs[nid][0], "text": docs[nid][1], "score": round(1.0 / (60.0 + i + 1), 6), "date": ""}
        for i, (nid, _) in enumerate(ranked)
    ]


_SOURCE_HEADER_RE = re.compile(r"^\[[^\]\n]{1,120}\]\n")


def _fingerprint(text: str) -> str:
    # The sync pushes "[bot / file]\n<chunk>" to Hindsight while FTS stores "<chunk>";
    # strip that header so the same chunk from both layers is fused, not shown twice.
    body = _SOURCE_HEADER_RE.sub("", text or "", count=1)
    return hashlib.sha256(" ".join(body.split())[:240].encode("utf-8")).hexdigest()[:16]


def _fuse_candidates(candidates: list[dict[str, Any]], tombstones: set[str], limit: int) -> list[dict[str, Any]]:
    fused: dict[str, dict[str, Any]] = {}
    for item in candidates:
        if item.get("id") in tombstones:
            continue
        fp = _fingerprint(item.get("text", ""))
        if fp in fused:
            fused[fp]["score"] = round(float(fused[fp]["score"]) + float(item.get("score") or 0.0), 6)
            fused[fp].setdefault("also_in", []).append(item.get("layer", ""))
        else:
            fused[fp] = dict(item)
    return sorted(fused.values(), key=lambda x: float(x.get("score") or 0.0), reverse=True)[:limit]


def tool_memory_recall(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    scope = str(args.get("scope") or "all").strip().lower()
    bot_id = str(args.get("bot_id") or "").strip()
    budget = str(args.get("budget") or "low").strip().lower()
    limit = max(1, min(20, int(args.get("limit") or 8)))
    include_hist = bool(args.get("include_historical", False))

    store = _lite_store()
    futs = []
    if scope in {"all", "lite", "procedure"}:
        futs.append(_POOL.submit(store.recall, query, kind=("procedure" if scope == "procedure" else ""), include_historical=include_hist, limit=limit))
    if scope in {"all", "hermes", "warm"} and MODE != "lite":
        futs.append(_POOL.submit(_hindsight_recall, query, budget))
    if scope in {"all", "openmausbot", "cold"} and MODE != "lite":
        futs.append(_POOL.submit(_openmausbot_fts_recall, query, bot_id=bot_id, limit=limit))
    if scope in {"all", "knowledge", "kmm"}:
        futs.append(_POOL.submit(_kmm_notes_recall, query, limit=max(2, limit // 2)))

    candidates: list[dict[str, Any]] = []
    for f in futs:
        candidates.extend(f.result())

    # Load tombstones from LiteStore
    tombstones: set[str] = set()
    if conn := _get_ro_conn(LITE_DB):
        try:
            tombstones = {str(r[0]) for r in conn.execute("SELECT memory_id FROM memory_tombstones").fetchall()}
        except sqlite3.Error:
            pass

    top = _fuse_candidates(candidates, tombstones, limit)
    return {"ok": True, "mode": MODE, "query": query, "scope": scope, "count": len(top), "abstained": len(top) == 0, "results": top}


def tool_memory_remember(args: dict[str, Any]) -> dict[str, Any]:
    fact = str(args.get("fact") or "").strip()
    if not fact:
        return {"ok": False, "error": "fact is required"}
    if hit := contains_secret(fact):
        return {"ok": False, "blocked": True, "error": f"blocked by secret guardrail ({hit})"}
    source = str(args.get("source") or "agent").strip()
    fact_key = str(args.get("fact_key") or "").strip()
    tags = [str(t) for t in (args.get("tags") or []) if str(t).strip()] + [f"source:{source}"]

    # Always persist in local LiteStore (instant bi-temporal & offline availability)
    lite_res = _lite_store().remember(fact, kind="fact", source=source, fact_key=fact_key, tags=list(dict.fromkeys(tags)))

    hs_ok, hs_detail = False, "lite_mode"
    if MODE != "lite":
        hs_ok, hs_detail = retain_to_hindsight(
            content=fact,
            context=f"Explicit remember via MCP ({source})",
            document_id=lite_res["memory_id"],
            tags=list(dict.fromkeys(tags)),
            hindsight_url=HINDSIGHT_URL,
            bank=HINDSIGHT_BANK,
            token=HINDSIGHT_TOKEN,
        )
    return {"ok": True, "memory_id": lite_res["memory_id"], "superseded": lite_res["superseded"], "hindsight_synced": hs_ok, "detail": hs_detail}


def tool_memory_procedure(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "recall").strip().lower()
    store = _lite_store()
    if action == "save":
        title = str(args.get("title") or "").strip()
        steps = str(args.get("steps") or "").strip()
        if not title or not steps:
            return {"ok": False, "error": "title and steps are required for save"}
        if hit := contains_secret(steps):
            return {"ok": False, "blocked": True, "error": f"blocked by secret guardrail ({hit})"}
        outcome = str(args.get("outcome") or "success").strip().lower()
        res = store.remember(
            steps,
            kind="procedure",
            source=str(args.get("source") or "agent"),
            fact_key=f"proc:{title.lower()}",
            title=title,
            tags=list(args.get("tags") or []),
            success_delta=1 if outcome == "success" else 0,
            failure_delta=1 if outcome == "failure" else 0,
        )
        return res
    query = str(args.get("query") or args.get("title") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required for recall"}
    hits = store.recall(query, kind="procedure", limit=max(1, min(10, int(args.get("limit") or 5))))
    return {"ok": True, "count": len(hits), "procedures": hits}


def tool_memory_entity(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "name is required"}
    f_rec = _POOL.submit(tool_memory_recall, {"query": name, "scope": "all", "budget": "low", "limit": 6})
    gbrain_hits = ""
    if MODE != "lite":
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
    res = _lite_store().forget(mid, reason=str(args.get("reason") or "user_requested").strip())
    if MODE != "lite" and mid.startswith("lite:"):
        # memory_remember retains to Hindsight with document_id == memory_id; remove that copy too,
        # otherwise the "forgotten" fact keeps coming back via shared recall.
        hs_ok, hs_detail = delete_hindsight_document(mid, hindsight_url=HINDSIGHT_URL, bank=HINDSIGHT_BANK, token=HINDSIGHT_TOKEN)
        res.update(hindsight_deleted=hs_ok, hindsight_detail=hs_detail)
    return res


def tool_memory_health(_args: dict[str, Any]) -> dict[str, Any]:
    lite_stats = _lite_store().stats()
    if MODE == "lite":
        return {"ok": True, "mode": "lite", "server": SERVER_NAME, "version": SERVER_VERSION, "lite_store": lite_stats}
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
    degraded = [name for name, ok in (("hindsight", hs_ok), ("gbrain", gb_ok), ("embedder", em_ok)) if not ok]
    return {
        # Pro mode's shared layer is Hindsight; without it recall silently loses cross-agent memory.
        "ok": hs_ok,
        "degraded": degraded,
        "mode": "pro" if (hs_ok and gb_ok) else "lite-fallback",
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "lite_store": lite_stats,
        "hindsight": {"ok": hs_ok, "detail": hs},
        "gbrain": {"ok": gb_ok, "detail": gb},
        "embedder": {"ok": em_ok, "detail": em},
        "openmausbot_sync": sync_meta,
    }


TOOLS = [
    {"name": "memory_recall", "description": "Fused recall across LiteStore (bi-temporal/procedural), Hindsight 1.4+, OpenMausBot CJK FTS5, and KMM notes.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "scope": {"type": "string", "enum": ["all", "lite", "procedure", "hermes", "openmausbot", "knowledge"], "default": "all"}, "bot_id": {"type": "string"}, "budget": {"type": "string", "enum": ["low", "mid", "high"], "default": "low"}, "include_historical": {"type": "boolean", "default": False}, "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20}}, "required": ["query"]}},
    {"name": "memory_remember", "description": "Save a durable fact with optional bi-temporal fact_key supersession after secret checks.", "inputSchema": {"type": "object", "properties": {"fact": {"type": "string"}, "fact_key": {"type": "string", "default": ""}, "source": {"type": "string", "default": "agent"}, "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["fact"]}},
    {"name": "memory_procedure", "description": "Save or recall verified operational workflows/playbooks (procedural memory) with outcome reinforcement.", "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["save", "recall"], "default": "recall"}, "title": {"type": "string"}, "steps": {"type": "string"}, "query": {"type": "string"}, "outcome": {"type": "string", "enum": ["success", "failure"], "default": "success"}, "limit": {"type": "integer", "default": 5}}, "required": ["action"]}},
    {"name": "memory_entity", "description": "Structured entity lookup across gbrain 0.60+, LiteStore, and Hindsight.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "memory_forget", "description": "Auditable soft-invalidation of a memory ID from future recalls.", "inputSchema": {"type": "object", "properties": {"memory_id": {"type": "string"}, "reason": {"type": "string", "default": "user_requested"}}, "required": ["memory_id"]}},
    {"name": "memory_health", "description": "Live health probe of LiteStore, Hindsight, gbrain, embedder, and OpenMausBot sync.", "inputSchema": {"type": "object", "properties": {}}},
]
TOOL_HANDLERS = {
    "memory_recall": tool_memory_recall,
    "memory_remember": tool_memory_remember,
    "memory_procedure": tool_memory_procedure,
    "memory_entity": tool_memory_entity,
    "memory_forget": tool_memory_forget,
    "memory_health": tool_memory_health,
}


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
        try:
            res = handler(params.get("arguments") or {})
        except Exception as exc:  # one bad argument must not kill the stdio session
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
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


_LOCAL_ORIGIN_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def origin_allowed(origin: str | None) -> bool:
    """MCP Streamable HTTP: reject browser requests from foreign origins (DNS rebinding).

    Non-browser clients send no Origin header and are allowed. Extra origins can be
    listed in MEMORY_MCP_ALLOWED_ORIGINS (comma separated, exact scheme://host[:port]).
    """
    if not origin:
        return True
    extra = {o.strip().rstrip("/") for o in os.environ.get("MEMORY_MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()}
    if origin.rstrip("/") in extra:
        return True
    from urllib.parse import urlsplit

    try:
        return (urlsplit(origin).hostname or "") in _LOCAL_ORIGIN_HOSTS
    except ValueError:
        return False


def serve_http(host: str = "127.0.0.1", port: int = 8795, token: str = "") -> int:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("MCP-Protocol-Version", "2024-11-05")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if not origin_allowed(self.headers.get("Origin")):
                self._send(403, {"error": "origin_not_allowed"})
                return
            if self.path == "/health":
                self._send(200, tool_memory_health({}))
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path not in {"/", "/mcp"}:
                self._send(404, {"error": "not_found"})
                return
            if not origin_allowed(self.headers.get("Origin")):
                self._send(403, {"error": "origin_not_allowed"})
                return
            auth = self.headers.get("Authorization") or ""
            if token and not hmac.compare_digest(auth, f"Bearer {token}"):
                self._send(401, {"error": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send(400, {"error": "invalid_content_length"})
                return
            if length < 0 or length > 2 * 1024 * 1024:
                self._send(413, {"error": "payload_too_large"})
                return
            if length <= 0 or length > 1_048_576:
                self._send(400, {"error": "invalid_content_length"})
                return
            try:
                msg = json.loads(self.rfile.read(length).decode("utf-8"))
            except json.JSONDecodeError:
                self._send(400, {"error": "invalid_json"})
                return
            reply = handle_rpc(msg)
            if reply is None:  # JSON-RPC notification: MCP Streamable HTTP requires 202, no body
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send(200, reply)

    server = ThreadingHTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    global MODE
    p = argparse.ArgumentParser(description="Memory Sidecar v4.0 Dual-Mode MCP Server")
    p.add_argument("--mode", choices=["auto", "lite", "pro"], default=MODE)
    p.add_argument("--http", action="store_true", help="Serve Streamable HTTP JSON-RPC instead of stdio")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8795)
    p.add_argument("--token", default=os.environ.get("MEMORY_MCP_HTTP_TOKEN", ""))
    a = p.parse_args(argv)
    MODE = a.mode
    return serve_http(a.host, a.port, a.token) if a.http else serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
