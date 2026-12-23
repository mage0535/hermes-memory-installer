"""Unified read-only Markdown workspace connectors (OpenMausBot / OpenClaw / Claude Code / Hermes)."""

from __future__ import annotations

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
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .cjk import FTS_TOKENIZER_VERSION, expand_cjk_bigrams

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


def discover_markdown_sources(data_dir: Path, adapter: str = "auto") -> list[tuple[str, str, Path]]:
    """Return ``(agent_id, agent_name, md_path)`` across OpenMausBot, OpenClaw, Claude Code, or Hermes."""
    found: list[tuple[str, str, Path]] = []
    # 1. OpenMausBot layout: <data_dir>/workspaces/<uuid>/memory/*.md & log/*.md
    ws_dir = data_dir / "workspaces"
    if adapter in {"auto", "openmausbot"} and ws_dir.is_dir():
        names = _load_openmausbot_names(data_dir)
        for bot_dir in sorted(p for p in ws_dir.iterdir() if p.is_dir()):
            mem = bot_dir / "memory"
            if not mem.is_dir():
                continue
            bname = names.get(bot_dir.name, bot_dir.name[:12])
            for md in sorted([*mem.glob("*.md"), *(mem / "log").glob("*.md")]):
                if md.is_file():
                    found.append((bot_dir.name, bname, md))
        if found or adapter == "openmausbot":
            return found

    # 2. OpenClaw / Hermes / Claude Code generic workspace layout
    for name in ("MEMORY.md", "USER.md", "CLAUDE.md"):
        p = data_dir / name
        if p.is_file():
            found.append((data_dir.name, data_dir.name, p))
    for sub in ("memory", "memories"):
        d = data_dir / sub
        if d.is_dir():
            for md in sorted(d.rglob("*.md")):
                if md.is_file():
                    found.append((data_dir.name, data_dir.name, md))
    return found


def _load_openmausbot_names(data_dir: Path) -> dict[str, str]:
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
    hindsight_url: str,
    bank: str = "hermes",
    token: str = "",
    timeout: int = 20,
) -> tuple[bool, str]:
    url = f"{hindsight_url.rstrip('/')}/v1/default/banks/{bank}/memories"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"items": [{"content": content, "context": context, "document_id": document_id, "tags": tags}], "async": True}
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300, resp.read().decode("utf-8", errors="replace")[:200]
    except (URLError, OSError) as exc:
        return False, str(exc)


def delete_hindsight_document(
    document_id: str,
    *,
    hindsight_url: str,
    bank: str = "hermes",
    token: str = "",
    timeout: int = 20,
) -> tuple[bool, str]:
    """Delete one document (and its derived memories) from Hindsight. 404 counts as already gone."""
    url = f"{hindsight_url.rstrip('/')}/v1/default/banks/{quote(bank, safe='')}/documents/{quote(document_id, safe='')}"
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, headers=headers, method="DELETE")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300, resp.read().decode("utf-8", errors="replace")[:200]
    except HTTPError as exc:
        return (exc.code == 404), f"http_{exc.code}"
    except (URLError, OSError) as exc:
        return False, str(exc)
