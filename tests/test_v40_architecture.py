"""Comprehensive unit & integration tests for Memory Sidecar v4.0 architecture."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from hermes_memory import __version__, connectors, eval_bench, lite_store, mcp_server, sleep_consolidator  # noqa: E402


def test_v40_lite_bitemporal_update_and_procedural_memory():
    with tempfile.TemporaryDirectory() as td:
        store = lite_store.LiteMemoryStore(Path(td) / "lite.db")
        r1 = store.remember("Old model was gpt-4o", fact_key="model.default")
        r2 = store.remember("New model is deepseek-chat", fact_key="model.default")
        assert r1["memory_id"] in r2["superseded"]

        # Default recall returns ONLY active (new) fact
        active = store.recall("model", limit=5)
        assert len(active) == 1 and "deepseek-chat" in active[0]["text"]

        # Historical recall includes superseded version
        hist = store.recall("model", include_historical=True, limit=5)
        assert len(hist) == 2

        # Procedural memory reinforcement
        store.remember("Run pg_dump before upgrade", kind="procedure", fact_key="proc:pg", title="PG Safe Upgrade", success_delta=5)
        procs = store.recall("pg_dump upgrade", kind="procedure", limit=3)
        assert len(procs) == 1 and procs[0]["success_count"] == 5


def test_v40_sleep_time_consolidation_dedups_active_memories():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "sleep.db"
        store = lite_store.LiteMemoryStore(db)
        store.remember("Shared policy: keep secrets out of git.", source="hermes")
        store.remember("Shared policy: keep secrets out of git.", source="openmausbot")
        rep = sleep_consolidator.run_sleep_consolidation(db)
        assert rep["scanned"] == 2
        assert rep["duplicates_superseded"] == 1
        assert store.stats()["active"] == 1


def test_v40_unified_connector_discovers_openclaw_claude_and_openmausbot():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # Generic Claude Code / OpenClaw layout
        (root / "CLAUDE.md").write_text("Rule: run pytest", encoding="utf-8")
        (root / "memory").mkdir()
        (root / "memory" / "notes.md").write_text("Architecture notes", encoding="utf-8")
        found = connectors.discover_markdown_sources(root, adapter="auto")
        assert len(found) == 2


def test_v40_mcp_server_lite_mode_and_procedure_tool():
    with tempfile.TemporaryDirectory() as td:
        orig_db, orig_mode = mcp_server.LITE_DB, mcp_server.MODE
        try:
            mcp_server.LITE_DB = Path(td) / "mcp_lite.db"
            mcp_server.MODE = "lite"
            init = mcp_server.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert init["result"]["serverInfo"]["version"] == __version__

            listed = mcp_server.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            names = {t["name"] for t in listed["result"]["tools"]}
            assert "memory_procedure" in names and len(names) == 6

            saved = mcp_server.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_procedure",
                        "arguments": {"action": "save", "title": "双机发布", "steps": "先跑单测再通过bundle推送GitHub", "outcome": "success"},
                    },
                }
            )
            assert json.loads(saved["result"]["content"][0]["text"])["ok"] is True

            recalled = mcp_server.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "memory_procedure", "arguments": {"action": "recall", "query": "bundle推送"}},
                }
            )
            body = json.loads(recalled["result"]["content"][0]["text"])
            assert body["count"] == 1 and "双机发布" in body["procedures"][0]["title"]
        finally:
            mcp_server.LITE_DB, mcp_server.MODE = orig_db, orig_mode


def test_v40_longmemeval_lite_benchmark_passes_100pct():
    res = eval_bench.run_longmemeval_lite()
    assert res["episodic_recall_at_3"] == 1.0
    assert res["knowledge_update_accuracy"] == 1.0
    assert res["procedural_recall_at_3"] == 1.0
    assert res["abstention_accuracy"] == 1.0
    assert res["overall_score"] == 1.0


def test_v41_llm_sleep_distillation_and_secret_blocking():
    import sqlite3
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class MockLLM(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            payload = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "facts": [
                                        {"fact_key": "ops.mesh", "content": "OLD connects to NEW memory MCP via NetBird."},
                                        {"fact_key": "bad.secret", "content": "leak sk-1234567890abcdefghijklmnop"},
                                    ],
                                    "procedures": [
                                        {"title": "跨机MCP联调", "steps": "先验证/health再通过Bearer Token调用/mcp", "outcome": "success"}
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = HTTPServer(("127.0.0.1", 0), MockLLM)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sync_db = root / "sync.db"
            conn = sqlite3.connect(str(sync_db))
            conn.execute("CREATE TABLE synced_chunks (bot_name TEXT, rel_path TEXT, content TEXT, file_mtime REAL)")
            conn.execute("INSERT INTO synced_chunks VALUES ('Magic', 'a/2026-12-22.md', 'Completed NetBird MCP setup.', ?)", (time.time(),))
            conn.commit()
            conn.close()

            lite_db = root / "lite.db"
            rep = sleep_consolidator.run_sleep_consolidation(
                lite_db,
                sync_db=sync_db,
                llm_extract=True,
                llm_base_url=f"http://127.0.0.1:{port}/v1",
                llm_api_key="test-key",
                llm_model="mock-model",
            )
            assert rep["llm_status"] == "ok"
            assert rep["llm_facts_extracted"] == 1
            assert rep["llm_procedures_extracted"] == 1
            assert rep["llm_blocked_secret"] == 1
            store = lite_store.LiteMemoryStore(lite_db)
            assert len(store.recall("NetBird", limit=3)) == 1
            assert len(store.recall("跨机MCP联调", kind="procedure", limit=3)) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_v41_streamable_http_mcp_bearer_auth():
    import threading
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    with tempfile.TemporaryDirectory() as td:
        orig_db, orig_mode = mcp_server.LITE_DB, mcp_server.MODE
        mcp_server.LITE_DB = Path(td) / "http_lite.db"
        mcp_server.MODE = "lite"
        token = "unit-test-secret-token-xyz"
        # Start HTTP MCP server on an ephemeral port
        from http.server import ThreadingHTTPServer
        import socket

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        t = threading.Thread(target=mcp_server.serve_http, args=("127.0.0.1", port, token), daemon=True)
        t.start()
        import time
        for _ in range(100):  # wait until the server accepts connections
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        try:
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}).encode("utf-8")
            # Missing token -> 401
            try:
                urlopen(Request(f"http://127.0.0.1:{port}/mcp", data=body, headers={"Content-Type": "application/json"}, method="POST"), timeout=3)
                assert False, "expected 401"
            except HTTPError as err:
                assert err.code == 401
            # Valid token -> 200
            req = Request(
                f"http://127.0.0.1:{port}/mcp",
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urlopen(req, timeout=3) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
                assert data["id"] == 1 and data["result"] == {}
        finally:
            mcp_server.LITE_DB, mcp_server.MODE = orig_db, orig_mode
