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
