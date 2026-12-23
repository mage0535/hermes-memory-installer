import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.fixture
def check(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("acceptance_isolation", SCRIPTS / "sidecar_acceptance_check.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "build_queries", lambda mode: ["good", "bad"])
    return module


def _runner(failures):
    def run(query, mode):
        if query in failures:
            raise failures[query]
        return {"query": query, "l2_count": 1, "l3_count": 1, "top_titles": ["t"], "top_sources": []}

    return run


def test_one_failed_query_keeps_the_others_and_still_fails(check, monkeypatch):
    monkeypatch.setattr(check, "_run_recall_check", _runner({"bad": RuntimeError("request_not_completed")}))
    rows = check.run_recall_checks("fast")
    assert [row["query"] for row in rows] == ["good", "bad"]
    ok, errors = check.evaluate_payload({"guardian": {"level": "ok"}, "recalls": rows}, "fast")
    assert ok is False
    assert errors == ["bad: recall check failed (request_not_completed)"]


def test_failed_optional_query_is_not_hidden_and_free_text_is_dropped(check, monkeypatch):
    monkeypatch.setattr(check, "OPTIONAL_SAMPLE_QUERIES", {"bad"})
    monkeypatch.setattr(check, "_run_recall_check", _runner({"bad": RuntimeError("Private text here")}))
    rows = check.run_recall_checks("fast")
    ok, errors = check.evaluate_payload({"guardian": {"level": "ok"}, "recalls": rows}, "fast")
    assert ok is False and errors == ["bad: recall check failed (RuntimeError)"]


def test_total_failure_and_lock_busy_still_raise(check, monkeypatch):
    monkeypatch.setattr(check, "_run_recall_check", _runner({"good": RuntimeError("x"), "bad": RuntimeError("x")}))
    with pytest.raises(RuntimeError):
        check.run_recall_checks("fast")
    busy = RuntimeError("governance_readonly_current_writer_blocked")
    monkeypatch.setattr(check, "_run_recall_check", _runner({"bad": busy}))
    with pytest.raises(RuntimeError):
        check.run_recall_checks("fast")


def test_recent_failures_without_in_process_guardian_client(check, monkeypatch):
    monkeypatch.setattr(check, "guardian", SimpleNamespace())
    monkeypatch.setattr(check, "_hindsight_get", lambda path: {"operations": [{"updated_at": "2020-01-01T00:00:00Z"}]})
    assert check._recent_failed_operations() == 0

    def fail(path):
        raise OSError("down")

    monkeypatch.setattr(check, "_hindsight_get", fail)
    assert check._recent_failed_operations() is None
