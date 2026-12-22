#!/usr/bin/env python3
"""Native stdio MCP Server for Memory Sidecar v3.6 (zero external dependencies).

Exposes 5 unified tools to Hermes, OpenMausBot, Claude Code, Cursor, and Codex:
  - memory_recall   : fused recall across Hindsight 1.4+ (with scores/proof_count),
                      OpenMausBot CJK 2-gram FTS5, governance DB, gbrain, and KMM notes
  - memory_remember : pre-write secret-gated fact retention to Hindsight
  - memory_entity   : fast structured entity lookup across gbrain + FTS5 + Hindsight
  - memory_forget   : auditable soft-invalidation via local tombstone table
  - memory_health   : live health probe of Hindsight, gbrain, embedder, and sync DB
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import subprocess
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

from cjk_fts import build_cjk_fts_match  # noqa: E402
from openmausbot_memory_sync import contains_secret, retain_to_hindsight  # noqa: E402

SERVER_NAME = "memory-sidecar-mcp"
SERVER_VERSION = "3.6.0"

AGENT_HOME = Path(os.environ.get("AGENT_HOME") or os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")).expanduser()
HINDSIGHT_URL = (os.environ.get("HINDSIGHT_URL") or os.environ.get("HINDSIGHT_BASE_URL") or "http://127.0.0.1:8890").strip().rstrip("/")
HINDSIGHT_BANK = (os.environ.get("HINDSIGHT_BANK") or "hermes").strip() or "hermes"
HINDSIGHT_TOKEN = (os.environ.get("MEMORY_HINDSIGHT_TOKEN") or os.environ.get("HINDSIGHT_AUTH_TOKEN") or "").strip()
GBRAIN_URL = (os.environ.get("GBRAIN_URL") or os.environ.get("GBRAIN_BASE_URL") or "http://127.0.0.1:8878").strip().rstrip("/")
EMBED_URL = (os.environ.get("EMBEDDING_API_URL") or "http://127.0.0.1:8766/health").strip()
OPENMAUSBOT_STATE_DB = Path(
    os.environ.get("OPENMAUSBOT_SYNC_STATE_DB", str(AGENT_HOME / "memory" / "openmausbot_sync_state.db"))
).expanduser()
GOVERNANCE_DB = Path(
    os.environ.get("MEMORY_GOVERNANCE_DB", str(AGENT_HOME / "memory" / "governance.db"))
).expanduser()
TOMBSTONE_DB = Path(
    os.environ.get("MEMORY_TOMBSTONE_DB", str(AGENT_HOME / "memory" / "memory_tombstones.db"))
).expanduser()
KMM_NOTES_DIR = Path(os.environ.get("KMM_NOTES_DIR", "/srv/knowledge/notes")).expanduser()


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 8) -> tuple[bool, Any]:
    headers = {"Accept": "application/json"}
    if HINDSIGHT_TOKEN and url.startswith(HINDSIGHT_URL):
        headers["Authorization"] = f"Bearer {HINDSIGHT_TOKEN}"
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, json.loads(raw)
    except (URLError, OSError, json.JSONDecodeError) as exc:
        return False, str(exc)


def _ensure_tombstones(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or TOMBSTONE_DB
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_tombstones (
            memory_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            forgotten_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _load_tombstone_ids(db_path: Path | None = None) -> set[str]:
    target = db_path or TOMBSTONE_DB
    if not target.is_file():
        return set()
    try:
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        rows = conn.execute("SELECT memory_id FROM memory_tombstones").fetchall()
        conn.close()
        return {str(r[0]) for r in rows}
    except sqlite3.Error:
        return set()


def _hindsight_recall(query: str, budget: str = "low", max_tokens: int = 1024) -> list[dict[str, Any]]:
    url = f"{HINDSIGHT_URL}/v1/default/banks/{HINDSIGHT_BANK}/memories/recall"
    ok, data = _http_json(url, {"query": query, "budget": budget, "max_tokens": max_tokens}, timeout=10)
    if not ok or not isinstance(data, dict):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(data.get("results") or []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        raw_score = float(scores.get("combined") or scores.get("rerank") or scores.get("score") or 0.0)
        proof_count = int(item.get("proof_count") or 0)
        rrf = 1.0 / (60.0 + idx + 1)
        boost = 1.0 + min(0.35, raw_score * 0.25) + min(0.25, math.log1p(max(0, proof_count)) * 0.1)
        out.append(
            {
                "id": str(item.get("id") or f"hs:{idx}"),
                "layer": "warm:hindsight",
                "source": "hindsight",
                "title": str(item.get("context") or item.get("type") or "fact")[:80],
                "text": text[:600],
                "score": round(rrf * boost, 6),
                "proof_count": proof_count,
                "date": str(item.get("mentioned_at") or item.get("occurred_start") or "")[:10],
            }
        )
    return out


def _openmausbot_fts_recall(
    query: str,
    *,
    db_path: Path | None = None,
    bot_id: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    target = db_path or OPENMAUSBOT_STATE_DB
    if not target.is_file():
        return []
    match_expr = build_cjk_fts_match(query)
    if not match_expr:
        return []
    try:
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        sql = (
            "SELECT chunk_id, bot_id, bot_name, kind, tier, rel_path, content, bm25(openmausbot_fts) AS rank "
            "FROM openmausbot_fts WHERE openmausbot_fts MATCH ?"
        )
        params: list[Any] = [match_expr]
        if bot_id:
            sql += " AND bot_id = ?"
            params.append(bot_id)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        conn.close()
    except sqlite3.Error:
        return []

    out: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        chunk_id, bid, bname, kind, tier, rel_path, content, _rank = row
        out.append(
            {
                "id": str(chunk_id),
                "layer": f"{tier}:openmausbot_fts",
                "source": f"openmausbot:{bname}",
                "bot_id": str(bid),
                "title": f"{bname} ({kind}: {Path(rel_path).name})",
                "text": str(content)[:600],
                "score": round((1.0 / (60.0 + idx + 1)) * (1.15 if tier == "warm" else 1.0), 6),
                "date": "",
            }
        )
    return out


def _kmm_notes_recall(query: str, *, notes_dir: Path | None = None, limit: int = 4) -> list[dict[str, Any]]:
    target = notes_dir or KMM_NOTES_DIR
    if not target.is_dir():
        return []
    terms = [t.lower() for t in query.split() if len(t) >= 2]
    if not terms:
        terms = [query.lower().strip()]
    hits: list[tuple[int, Path, str]] = []
    for md in sorted(target.rglob("*.md"))[:200]:
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        low = text.lower()
        score = sum(low.count(t) for t in terms if t)
        if score > 0:
            hits.append((score, md, text[:500]))
    hits.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "id": f"kmm:{md.stem}",
            "layer": "knowledge:kmm",
            "source": "kmm",
            "title": md.stem,
            "text": snippet,
            "score": round(1.0 / (60.0 + idx + 1), 6),
            "date": "",
        }
        for idx, (_s, md, snippet) in enumerate(hits[:limit])
    ]


def tool_memory_recall(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    scope = str(args.get("scope") or "all").strip().lower()
    bot_id = str(args.get("bot_id") or "").strip()
    budget = str(args.get("budget") or "low").strip().lower()
    limit = max(1, min(20, int(args.get("limit") or 8)))

    tombstones = _load_tombstone_ids()
    candidates: list[dict[str, Any]] = []
    if scope in {"all", "hermes", "warm"}:
        candidates.extend(_hindsight_recall(query, budget=budget))
    if scope in {"all", "openmausbot", "cold"}:
        candidates.extend(_openmausbot_fts_recall(query, bot_id=bot_id, limit=limit))
    if scope in {"all", "knowledge", "kmm"}:
        candidates.extend(_kmm_notes_recall(query, limit=max(2, limit // 2)))

    filtered = [c for c in candidates if c.get("id") not in tombstones]
    filtered.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
    top = filtered[:limit]
    return {
        "ok": True,
        "query": query,
        "scope": scope,
        "count": len(top),
        "results": top,
    }


def tool_memory_remember(args: dict[str, Any]) -> dict[str, Any]:
    fact = str(args.get("fact") or "").strip()
    if not fact:
        return {"ok": False, "error": "fact is required"}
    secret_hit = contains_secret(fact)
    if secret_hit:
        return {"ok": False, "blocked": True, "error": f"blocked by secret guardrail ({secret_hit})"}
    source = str(args.get("source") or "agent").strip()
    bot_id = str(args.get("bot_id") or "").strip()
    raw_tags = args.get("tags") or []
    tags = [str(t) for t in raw_tags if str(t).strip()]
    tags.append(f"source:{source}")
    if bot_id:
        tags.append(f"bot_id:{bot_id[:12]}")
    doc_id = f"mcp:{source}:{int(time.time())}"
    ok, detail = retain_to_hindsight(
        content=fact,
        context=f"Explicit remember via MCP ({source})",
        document_id=doc_id,
        tags=list(dict.fromkeys(tags)),
        hindsight_url=HINDSIGHT_URL,
        bank=HINDSIGHT_BANK,
    )
    return {"ok": ok, "document_id": doc_id, "detail": detail}


def tool_memory_entity(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "name is required"}
    recalled = tool_memory_recall({"query": name, "scope": "all", "budget": "low", "limit": 6})
    gbrain_hits = ""
    try:
        proc = subprocess.run(
            ["gbrain", "search", name, "--limit", "3"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        if proc.returncode == 0:
            gbrain_hits = proc.stdout.strip()[:1200]
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "ok": True,
        "entity": name,
        "memories": recalled.get("results", []),
        "gbrain_excerpt": gbrain_hits,
    }


def tool_memory_forget(args: dict[str, Any]) -> dict[str, Any]:
    memory_id = str(args.get("memory_id") or "").strip()
    if not memory_id:
        return {"ok": False, "error": "memory_id is required"}
    reason = str(args.get("reason") or "user_requested").strip()
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = _ensure_tombstones()
    conn.execute(
        "INSERT OR REPLACE INTO memory_tombstones (memory_id, reason, forgotten_at) VALUES (?, ?, ?)",
        (memory_id, reason, now_iso),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "memory_id": memory_id, "forgotten_at": now_iso}


def tool_memory_health(_args: dict[str, Any]) -> dict[str, Any]:
    hs_ok, hs_data = _http_json(f"{HINDSIGHT_URL}/health", timeout=4)
    gb_ok, gb_data = _http_json(f"{GBRAIN_URL}/health", timeout=4)
    emb_ok, emb_data = _http_json(EMBED_URL, timeout=4)
    sync_meta: dict[str, Any] = {}
    if OPENMAUSBOT_STATE_DB.is_file():
        try:
            conn = sqlite3.connect(f"file:{OPENMAUSBOT_STATE_DB}?mode=ro", uri=True)
            for k, v in conn.execute("SELECT key, value FROM sync_meta").fetchall():
                sync_meta[k] = v
            sync_meta["chunks_total"] = conn.execute("SELECT count(*) FROM synced_chunks").fetchone()[0]
            conn.close()
        except sqlite3.Error:
            pass
    return {
        "ok": hs_ok and gb_ok,
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "hindsight": {"ok": hs_ok, "detail": hs_data},
        "gbrain": {"ok": gb_ok, "detail": gb_data},
        "embedder": {"ok": emb_ok, "detail": emb_data},
        "openmausbot_sync": sync_meta,
    }


TOOLS = [
    {
        "name": "memory_recall",
        "description": "Fused hot/warm/cold/knowledge recall across Hermes Hindsight 1.4+, OpenMausBot CJK FTS5, and KMM notes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query (Chinese or English)."},
                "scope": {"type": "string", "enum": ["all", "hermes", "openmausbot", "knowledge"], "default": "all"},
                "bot_id": {"type": "string", "description": "Optional OpenMausBot workspace UUID filter."},
                "budget": {"type": "string", "enum": ["low", "mid", "high"], "default": "low"},
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_remember",
        "description": "Save a durable fact to shared warm memory (Hindsight) after secret/redaction checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fact": {"type": "string", "description": "Concise factual statement to remember."},
                "source": {"type": "string", "default": "agent"},
                "bot_id": {"type": "string", "default": ""},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "memory_entity",
        "description": "Retrieve a structured entity card across gbrain, Hindsight, and OpenMausBot memories.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Person, project, or system name."}},
            "required": ["name"],
        },
    },
    {
        "name": "memory_forget",
        "description": "Soft-invalidate a memory ID so it is excluded from future recalls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"},
                "reason": {"type": "string", "default": "user_requested"},
            },
            "required": ["memory_id"],
        },
    },
    {
        "name": "memory_health",
        "description": "Check live health of Hindsight, gbrain, embedder, and OpenMausBot memory sync.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

TOOL_HANDLERS = {
    "memory_recall": tool_memory_recall,
    "memory_remember": tool_memory_remember,
    "memory_entity": tool_memory_entity,
    "memory_forget": tool_memory_forget,
    "memory_health": tool_memory_health,
}


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2024-11-05")
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        handler = TOOL_HANDLERS.get(name)
        if not handler:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        result = handler(params.get("arguments") or {})
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
                "isError": not bool(result.get("ok", True)),
            },
        }
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle_rpc(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
