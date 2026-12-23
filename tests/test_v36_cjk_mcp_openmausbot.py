"""Unit tests for v3.6 CJK 2-gram FTS5, OpenMausBot sync, and native MCP server."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import cjk_fts  # noqa: E402
import memory_sidecar_mcp as mcp  # noqa: E402
import openmausbot_memory_sync as omb  # noqa: E402


def test_cjk_bigrams_enable_chinese_substring_fts5_recall():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE docs USING fts5(doc_id UNINDEXED, search_text, tokenize='unicode61')")
    raw = "外挂记忆体架构升级方案与Hindsight同步"
    conn.execute("INSERT INTO docs VALUES (?, ?)", ("d1", cjk_fts.expand_cjk_bigrams(raw)))

    for query in ("记忆体", "架构升级", "同步", "Hindsight"):
        expr = cjk_fts.build_cjk_fts_match(query)
        rows = conn.execute("SELECT doc_id FROM docs WHERE docs MATCH ?", (expr,)).fetchall()
        assert rows == [("d1",)], f"expected hit for {query!r} via {expr!r}"
    conn.close()


def test_openmausbot_sync_blocks_sensitive_files_and_secrets_and_echo():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        bot_id = "f8a95b99-9ad5-40fe-8958-12256903084f"
        mem = root / "workspaces" / bot_id / "memory"
        log_dir = mem / "log"
        log_dir.mkdir(parents=True)
        (root / "bots.json").write_text(json.dumps([{"id": bot_id, "name": "MagicLead"}]), encoding="utf-8")

        # Sensitive files must be skipped
        (mem / "账号安全.md").write_text("admin account details", encoding="utf-8")
        (mem / "机器人权限.md").write_text("bot privilege matrix", encoding="utf-8")

        # Normal topic with an echo block that must be stripped
        (mem / "社媒运营.md").write_text(
            "# 社媒运营策略\n\n重点推进知乎与公众号长文联动。\n\n"
            "<!-- memory-sidecar-recall:start -->\n重复召回内容不应再次入库\n<!-- memory-sidecar-recall:end -->\n",
            encoding="utf-8",
        )

        # Daily log containing a secret chunk that must be blocked
        (log_dir / "2026-12-22.md").write_text(
            "今天完成了外挂记忆体双机升级。\n\n"
            "错误泄露测试：sk-abcdefghijklmnopqrstuvwxyz123456\n",
            encoding="utf-8",
        )

        state_db = root / "state.db"
        res1 = omb.sync_openmausbot(data_dir=root, state_db=state_db, push_hindsight=False)
        assert res1["status"] == "ok"
        assert res1["bots_scanned"] == 1
        assert res1["files_skipped_sensitive"] == 2
        assert res1["chunks_blocked_secret"] == 1
        assert res1["chunks_indexed"] == 2

        # Second run must hit O(1) stat fast-path (0 disk reads, 0 new chunks)
        res2 = omb.sync_openmausbot(data_dir=root, state_db=state_db, push_hindsight=False)
        assert res2["chunks_indexed"] == 0
        assert res2["files_stat_skipped"] == 2
        assert res2["chunks_unchanged"] == 2

        # Deleting a file must prune its orphaned chunks from DB and FTS5
        (mem / "社媒运营.md").unlink()
        res3 = omb.sync_openmausbot(data_dir=root, state_db=state_db, push_hindsight=False)
        assert res3["chunks_pruned"] == 1

        # Echo block must NOT be present in FTS5
        conn = sqlite3.connect(str(state_db))
        echo_hits = conn.execute(
            "SELECT chunk_id FROM openmausbot_fts WHERE openmausbot_fts MATCH ?",
            (cjk_fts.build_cjk_fts_match("重复召回内容"),),
        ).fetchall()
        assert echo_hits == []
        conn.close()


def test_cross_layer_rrf_dedup_and_control_char_safety():
    # Control chars / FTS operators must not crash FTS5 MATCH
    safe = cjk_fts.build_cjk_fts_match('AND OR\x00 "记忆体"')
    assert "\x00" not in safe and "记忆" in safe

    # Duplicate text across layers fuses RRF scores into one deduplicated entry
    fused = mcp._fuse_candidates(
        [
            {"id": "hs:1", "layer": "warm:hindsight", "text": "外挂记忆体已升级至v3.7", "score": 0.016},
            {"id": "omb:1", "layer": "warm:openmausbot_fts", "text": "外挂记忆体已升级至v3.7", "score": 0.018},
        ],
        tombstones=set(),
        limit=5,
    )
    assert len(fused) == 1
    assert fused[0]["score"] == 0.034
    assert fused[0]["also_in"] == ["warm:openmausbot_fts"]


def test_mcp_stdio_rpc_recall_remember_and_forget():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        bot_id = "bot-1234567890ab"
        mem = root / "workspaces" / bot_id / "memory"
        mem.mkdir(parents=True)
        (root / "bots.json").write_text(json.dumps([{"id": bot_id, "name": "OpsBot"}]), encoding="utf-8")
        (mem / "服务器部署.md").write_text("NEW服务器运行PostgreSQL 18与Hindsight 1.4.1记忆核心。", encoding="utf-8")

        state_db = root / "omb.db"
        tomb_db = root / "tomb.db"
        omb.sync_openmausbot(data_dir=root, state_db=state_db, push_hindsight=False)

        orig_state, orig_tomb = mcp.OPENMAUSBOT_STATE_DB, mcp.TOMBSTONE_DB
        try:
            mcp.OPENMAUSBOT_STATE_DB = state_db
            mcp.TOMBSTONE_DB = tomb_db

            init = mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert init and init["result"]["serverInfo"]["name"] == "memory-sidecar-mcp"

            listed = mcp.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            tool_names = {t["name"] for t in listed["result"]["tools"]}
            assert {"memory_recall", "memory_remember", "memory_entity", "memory_forget", "memory_health"} == tool_names

            # Secret remember must be blocked
            blocked = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "memory_remember", "arguments": {"fact": "token sk-1234567890abcdefghijklmnop"}},
                }
            )
            assert blocked["result"]["isError"] is True
            assert "blocked" in blocked["result"]["content"][0]["text"]

            # Recall Chinese query from OpenMausBot FTS5
            recalled = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "memory_recall", "arguments": {"query": "记忆核心", "scope": "openmausbot"}},
                }
            )
            payload = json.loads(recalled["result"]["content"][0]["text"])
            assert payload["ok"] is True
            assert payload["count"] == 1
            hit_id = payload["results"][0]["id"]

            # Forget that ID and confirm it is filtered out on subsequent recall
            forgot = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "memory_forget", "arguments": {"memory_id": hit_id, "reason": "test"}},
                }
            )
            assert json.loads(forgot["result"]["content"][0]["text"])["ok"] is True

            recalled2 = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "memory_recall", "arguments": {"query": "记忆核心", "scope": "openmausbot"}},
                }
            )
            assert json.loads(recalled2["result"]["content"][0]["text"])["count"] == 0
        finally:
            mcp.OPENMAUSBOT_STATE_DB = orig_state
            mcp.TOMBSTONE_DB = orig_tomb
