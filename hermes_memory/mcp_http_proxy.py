"""Lightweight stdio-to-Streamable-HTTP MCP bridge for remote agents (zero deps).

Allows any stdio-only MCP client (e.g. OLD Hermes, Claude Code, Cursor) to connect
to a remote ``hermes_memory.mcp_server --http`` instance over a private network.
"""

from __future__ import annotations

import json
import os
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen


def serve_proxy() -> int:
    endpoint = (os.environ.get("MEMORY_MCP_HTTP_URL") or "http://127.0.0.1:8795/mcp").strip()
    token = (os.environ.get("MEMORY_MCP_HTTP_TOKEN") or "").strip()
    token_file = (os.environ.get("MEMORY_MCP_HTTP_TOKEN_FILE") or "").strip()
    if not token and token_file and os.path.isfile(token_file):
        with open(token_file, "r", encoding="utf-8") as fh:
            token = fh.read().strip()

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("method") == "notifications/initialized":
            continue
        req = Request(endpoint, data=line.encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(req, timeout=25) as resp:
                reply = resp.read().decode("utf-8", errors="replace").strip()
        except (URLError, OSError) as exc:
            reply = json.dumps(
                {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32000, "message": str(exc)}},
                ensure_ascii=False,
            )
        if reply:
            try:
                sys.stdout.write(reply + "\n")
                sys.stdout.flush()
            except BrokenPipeError:
                return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_proxy())
