import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "memory_healthcheck", Path(__file__).resolve().parents[1] / "scripts" / "memory_healthcheck.py")
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)


def _run(monkeypatch, replies):
    calls = []
    monkeypatch.setattr(hc.time, "sleep", lambda s: None)
    monkeypatch.setattr(hc, "probe_sidecar", lambda *a: calls.append(a) or replies[len(calls) - 1])
    return hc.probe_sidecar_confirmed("x", set()), len(calls)


def test_healthy_is_probed_once(monkeypatch):
    assert _run(monkeypatch, [([], {"ok": True})]) == (([], {"ok": True}), 1)


def test_blip_recovers_but_is_recorded(monkeypatch):
    (problems, info), n = _run(monkeypatch, [(["sidecar_degraded:embedder"], {}), ([], {"ok": True})])
    assert problems == [] and n == 2 and info["first_attempt"] == ["sidecar_degraded:embedder"]


def test_lasting_fault_still_reported(monkeypatch):
    (problems, _), n = _run(monkeypatch, [(["sidecar_not_ok"], {}), (["sidecar_not_ok"], {})])
    assert problems == ["sidecar_not_ok"] and n == 2


def test_check_units_skips_named_transient_unit(monkeypatch):
    class _Res:
        def __init__(self, stdout):
            self.stdout = stdout

    def _fake_run(cmd, **kwargs):
        if "--failed" in cmd:
            return _Res("bg-deploy-stop-guard-123.service loaded failed failed\nreal-worker.service loaded failed failed\n")
        if "Transient" in cmd:
            return _Res("yes\n" if cmd[-1].startswith("bg-deploy-stop-guard-") else "no\n")
        return _Res("")

    monkeypatch.setattr(hc.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(hc.subprocess, "run", _fake_run)
    problems, info = hc.check_units(set())
    assert problems == ["unit_failed:real-worker.service"]
    assert info["transient_ignored"] == ["bg-deploy-stop-guard-123.service"]
