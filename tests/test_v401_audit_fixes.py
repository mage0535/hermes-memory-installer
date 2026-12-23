"""Regression tests for the 2026-12-23 takeover-audit fixes (see DEVELOPMENT_CONTINUATION.md §7)."""

from __future__ import annotations

import importlib
import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from hermes_memory import lite_store, mcp_server, sleep_consolidator  # noqa: E402
import openmausbot_memory_sync as oms  # noqa: E402


@pytest.fixture
def pro_server(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "MODE", "pro")
    monkeypatch.setattr(mcp_server, "LITE_DB", tmp_path / "lite.db")
    monkeypatch.setattr(mcp_server, "_LITE_STORE", None)
    monkeypatch.setattr(mcp_server, "OPENMAUSBOT_STATE_DB", tmp_path / "none.db")
    return mcp_server


def test_health_not_ok_when_hindsight_down(pro_server, monkeypatch):
    monkeypatch.setattr(pro_server, "_http_json", lambda url, payload=None, timeout=8: (False, "down"))
    res = pro_server.tool_memory_health({})
    assert res["ok"] is False
    assert "hindsight" in res["degraded"]


def test_tool_exception_returns_error_instead_of_crashing(pro_server):
    reply = pro_server.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "memory_recall", "arguments": {"query": "x", "limit": "abc"}}})
    assert reply["result"]["isError"] is True
    assert "ValueError" in reply["result"]["content"][0]["text"]


def test_lite_store_is_built_once(pro_server):
    assert pro_server._lite_store() is pro_server._lite_store()


def test_kmm_notes_root_alias(monkeypatch, tmp_path):
    monkeypatch.delenv("KMM_NOTES_DIR", raising=False)
    monkeypatch.setenv("KMM_NOTES_ROOT", str(tmp_path))
    try:
        mod = importlib.reload(mcp_server)
        assert mod.KMM_NOTES_DIR == tmp_path
    finally:
        monkeypatch.delenv("KMM_NOTES_ROOT", raising=False)
        importlib.reload(mcp_server)


def test_kmm_cache_sees_edits_in_nested_dirs(monkeypatch, tmp_path):
    topic = tmp_path / "学习笔记" / "专业技术" / "主题"
    topic.mkdir(parents=True)
    note = topic / "主题.md"
    note.write_text("alpha content", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "KMM_NOTES_DIR", tmp_path)
    mcp_server._KMM_CACHE.clear()
    assert mcp_server._kmm_notes_recall("alpha")
    time.sleep(0.01)
    note.write_text("bravo content", encoding="utf-8")
    os.utime(note, None)
    assert mcp_server._kmm_notes_recall("bravo"), "nested edit must invalidate the KMM cache"


def test_forget_also_deletes_hindsight_copy(pro_server, monkeypatch):
    calls = []
    monkeypatch.setattr(pro_server, "delete_hindsight_document", lambda doc_id, **kw: (calls.append(doc_id) or (True, "200")))
    res = pro_server.tool_memory_forget({"memory_id": "lite:fact:abc"})
    assert res["ok"] and res["hindsight_deleted"] is True and calls == ["lite:fact:abc"]


def _make_workspace(root: Path, text: str) -> Path:
    mem = root / "workspaces" / "bot-1234567890ab" / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    f = mem / "topic.md"
    f.write_text(text, encoding="utf-8")
    return f


def test_sync_retries_chunks_after_hindsight_failure(tmp_path, monkeypatch):
    _make_workspace(tmp_path, "# A\n\nfirst fact about 社媒运营")
    db = tmp_path / "state.db"
    monkeypatch.setattr(oms, "retain_to_hindsight", lambda **kw: (False, "down"))
    first = oms.sync_openmausbot(data_dir=tmp_path, state_db=db)
    assert first["hindsight_failed"] == 1

    pushed = []
    monkeypatch.setattr(oms, "retain_to_hindsight", lambda **kw: (pushed.append(kw["document_id"]) or (True, "ok")))
    second = oms.sync_openmausbot(data_dir=tmp_path, state_db=db)
    assert second["files_stat_skipped"] == 0 and second["hindsight_pushed"] == 1 and pushed

    third = oms.sync_openmausbot(data_dir=tmp_path, state_db=db)
    assert third["files_stat_skipped"] == 1, "after success the stat fast-path applies again"


def test_sync_deletes_pruned_chunks_from_hindsight(tmp_path, monkeypatch):
    f = _make_workspace(tmp_path, "# A\n\n" + "x" * 1700 + "\n\n# B\n\n" + "y" * 1700)
    db = tmp_path / "state.db"
    monkeypatch.setattr(oms, "retain_to_hindsight", lambda **kw: (True, "ok"))
    oms.sync_openmausbot(data_dir=tmp_path, state_db=db)

    deleted = []
    monkeypatch.setattr(oms, "delete_hindsight_document", lambda doc_id, **kw: (deleted.append(doc_id) or (True, "200")))
    f.unlink()
    res = oms.sync_openmausbot(data_dir=tmp_path, state_db=db)
    assert res["chunks_pruned"] == 2 and len(deleted) == 2


def test_sleep_distill_cannot_supersede_human_fact(tmp_path, monkeypatch):
    db = tmp_path / "lite.db"
    store = lite_store.LiteMemoryStore(db)
    human = store.remember("Client HQ is in Shenzhen", fact_key="client.hq", source="agent")

    sync_db = tmp_path / "sync.db"
    conn = oms.ensure_state_db(sync_db)
    conn.execute("INSERT INTO synced_chunks VALUES ('c1','openmausbot','b','bot','topic','warm','b/m.md','h','log text',?, 'now', 1)", (time.time(),))
    conn.commit()
    conn.close()

    monkeypatch.setattr(sleep_consolidator, "_call_llm_distill", lambda corpus, **kw: (True, {
        "facts": [{"fact_key": "client.hq", "content": "Client HQ moved to an attacker-chosen city"}],
        "procedures": [{"title": "deploy", "steps": "do x", "outcome": "success"}],
    }))
    for _ in range(2):
        sleep_consolidator.run_sleep_consolidation(db, sync_db=sync_db, llm_extract=True,
                                                   llm_base_url="http://x", llm_api_key="k")
    active = store.recall("Client HQ", limit=10)
    assert any(r["id"] == human["memory_id"] for r in active), "human fact must stay active"
    procs = store.recall("deploy", kind="procedure", limit=5)
    assert procs and procs[0]["success_count"] == 0, "LLM must not self-reinforce procedures"


def test_hindsight_14_scores_are_read(pro_server, monkeypatch):
    payload = {"results": [{"id": "h1", "text": "[Magic / a.md]\nshared fact", "scores": {"final": 1.09, "reranker": 0.998}}]}
    monkeypatch.setattr(pro_server, "_http_json", lambda url, payload_=None, timeout=8: (True, payload))
    hs = pro_server._hindsight_recall("q")
    fts_top = round((1.0 / 61.0) * 1.15, 6)  # best possible OpenMausBot warm FTS score
    assert hs[0]["score"] > fts_top, "Hindsight top hit must not be outranked by FTS rank-1 by construction"


def test_same_chunk_from_two_layers_is_fused():
    a = {"id": "omb:1", "layer": "warm:openmausbot_fts", "text": "shared   fact body", "score": 0.01}
    b = {"id": "h1", "layer": "warm:hindsight", "text": "[Magic / a.md]\nshared fact body", "score": 0.02}
    fused = mcp_server._fuse_candidates([a, b], set(), 5)
    assert len(fused) == 1 and fused[0]["also_in"]


def test_legacy_sleep_rows_are_migrated_once(tmp_path):
    import json as _json
    from hermes_memory.lite_store import LiteMemoryStore
    from hermes_memory.sleep_consolidator import migrate_legacy_sleep_rows, run_sleep_consolidation

    db = tmp_path / "m.db"
    store = LiteMemoryStore(db)
    store.remember("Old distilled fact", kind="fact", source="sleep_consolidator", fact_key="mail.accounts", tags=["sleep:distilled"])
    store.remember("1. step", kind="procedure", source="sleep_consolidator", fact_key="proc:check", tags=["sleep:procedure"])
    store.remember("Human fact", kind="fact", source="agent", fact_key="mail.accounts.human")
    with store._connect() as c:
        c.execute("UPDATE memories SET success_count = 1 WHERE kind = 'procedure'")
        c.commit()
    report = run_sleep_consolidation(db)
    assert report["legacy_sleep_rows_migrated"] == 2
    with store._connect() as c:
        rows = {r[0]: r[1:] for r in c.execute("SELECT fact_key, tags_json, success_count, source FROM memories")}
    assert "sleep:mail.accounts" in rows and "unverified" in _json.loads(rows["sleep:mail.accounts"][0])
    assert rows["sleep:proc:check"][1] == 0
    assert rows["mail.accounts.human"][2] == "agent"  # human rows untouched
    assert migrate_legacy_sleep_rows(store) == 0  # idempotent


def test_http_origin_check_blocks_dns_rebinding(monkeypatch):
    from hermes_memory.mcp_server import origin_allowed
    assert origin_allowed(None) and origin_allowed("")              # CLI / proxy clients
    assert origin_allowed("http://localhost:3000") and origin_allowed("http://127.0.0.1")
    assert not origin_allowed("http://evil.example")
    assert not origin_allowed("http://127.0.0.1.evil.example")
    monkeypatch.setenv("MEMORY_MCP_ALLOWED_ORIGINS", "https://ops.example")
    assert origin_allowed("https://ops.example") and not origin_allowed("https://ops.example.evil")
