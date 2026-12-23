"""Combined Hermes + OpenMausBot deployment (hermes_memory.deploy)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from hermes_memory import deploy  # noqa: E402

HERMES_CFG = """# Hermes main config (user comments must survive)
model:
  provider: openai-codex
mcp_servers:
  kmm:
    command: /usr/local/bin/kmm-mcp
    args: []
    enabled: true
memory:
  provider: hindsight
  base_url: http://127.0.0.1:8890
"""

OMB_UNIT = """[Service]
User={user}
Group={group}
Environment=HOME=/x OMB_DATA_DIR={data}
ExecStart=/usr/bin/node /app/node_modules/openmausbot/cli.js serve --port 8799 --data-dir {data} --label Magic
"""


@pytest.fixture
def env(tmp_path):
    import grp
    import os
    import pwd

    user = pwd.getpwuid(os.getuid()).pw_name
    group = grp.getgrgid(os.getgid()).gr_name
    data = tmp_path / "omb" / "data"
    (data / "workspaces" / "bot-1" / "memory").mkdir(parents=True)
    (data / "config.json").write_text(json.dumps({"instances": [], "mcpServers": {
        "kmm": {"command": "/srv/omb/bin/kmm-mcp", "args": [], "env": {}, "enabled": True}}}), encoding="utf-8")
    units = tmp_path / "systemd"
    units.mkdir()
    (units / "magic-office.service").write_text(OMB_UNIT.format(user=user, group=group, data=data), encoding="utf-8")
    hermes = tmp_path / "hermes" / "config.yaml"
    hermes.parent.mkdir()
    hermes.write_text(HERMES_CFG, encoding="utf-8")
    base = ["--prefix", str(tmp_path / "prefix"), "--hermes-config", str(hermes), "--systemd-dir", str(units),
            "--no-systemctl", "--python", sys.executable]
    return {"data": data, "units": units, "hermes": hermes, "base": base, "user": user, "group": group,
            "prefix": tmp_path / "prefix"}


def test_parse_openmausbot_unit():
    info = deploy.parse_openmausbot_unit(OMB_UNIT.format(user="omb-office", group="omb-office", data="/srv/m/data"))
    assert info == {"user": "omb-office", "group": "omb-office", "data_dir": "/srv/m/data"}


def test_detect_finds_both_and_notes_native_hindsight(env, monkeypatch):
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    det = deploy.detect(deploy.parse_args(env["base"]))
    assert det.hermes and det.hermes.native_provider == "hindsight"
    assert det.openmausbot and det.openmausbot.data_dir == env["data"] and det.openmausbot.user == env["user"]
    assert any("--hindsight-url" in n for n in det.notes)


def test_dry_run_changes_nothing(env, capsys):
    before = env["hermes"].read_text(), (env["data"] / "config.json").read_text()
    assert deploy.main(env["base"] + ["--dry-run"]) == 0
    assert "register in OMB" in capsys.readouterr().out
    assert (env["hermes"].read_text(), (env["data"] / "config.json").read_text()) == before
    assert not env["prefix"].exists()


def test_apply_registers_both_shares_launcher_and_rolls_back(env, monkeypatch):
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    original_hermes = env["hermes"].read_text()
    original_omb = (env["data"] / "config.json").read_text()

    assert deploy.main(env["base"] + ["--yes"]) == 0
    launcher = env["prefix"] / "bin" / "hermes-memory-mcp"

    omb = json.loads((env["data"] / "config.json").read_text())["mcpServers"]
    assert omb["memory-sidecar"]["command"] == str(launcher) and "kmm" in omb  # other servers kept
    hcfg_text = env["hermes"].read_text()
    hcfg = yaml.safe_load(hcfg_text)
    assert hcfg["mcp_servers"]["memory-sidecar"]["command"] == str(launcher)  # same launcher for both
    assert "kmm" in hcfg["mcp_servers"] and "# Hermes main config" in hcfg_text  # comments kept

    # shared data dir is setgid + group-writable; launcher actually serves MCP
    assert oct((env["prefix"] / "data").stat().st_mode & 0o7777) == "0o2775"
    assert oct((env["prefix"] / "data" / "memory_lite.db").stat().st_mode & 0o777) == "0o664"
    ok, detail = deploy._mcp_probe([str(launcher)])
    assert ok, detail
    assert "MEMORY_SIDECAR_MODE=\"lite\"" in launcher.read_text()
    assert (env["units"] / "hermes-memory-omb-sync.timer").is_file()
    assert "--no-hindsight" in (env["units"] / "hermes-memory-omb-sync.service").read_text()

    # idempotent: second run does not duplicate the managed block
    assert deploy.main(env["base"] + ["--yes"]) == 0
    assert env["hermes"].read_text().count(deploy.MARK_BEGIN) == 1

    # rollback restores both configs byte-for-byte (latest = state before 2nd run, then 1st)
    res = deploy.rollback(env["prefix"], "latest", env["units"], no_systemctl=True)
    assert res["ok"]
    stamps = sorted(p.name for p in (env["prefix"] / "deploy-backups").iterdir())
    deploy.rollback(env["prefix"], stamps[0], env["units"], no_systemctl=True)
    assert env["hermes"].read_text() == original_hermes
    assert json.loads((env["data"] / "config.json").read_text()) == json.loads(original_omb)
    assert not (env["units"] / "hermes-memory-omb-sync.timer").exists()
    assert (env["prefix"] / "data" / "memory_lite.db").exists(), "rollback keeps memory data"


def test_pro_mode_shares_hindsight_bank(env, monkeypatch):
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    args = deploy.parse_args(env["base"] + ["--hindsight-url", "http://127.0.0.1:8890/", "--bank", "acme"])
    plan = deploy.make_plan(args, deploy.detect(args))
    assert plan.mode == "pro" and plan.env["HINDSIGHT_URL"] == "http://127.0.0.1:8890" and plan.env["HINDSIGHT_BANK"] == "acme"
    assert "--no-hindsight" not in plan.units["hermes-memory-omb-sync.service"]


def test_hermes_unmanaged_entry_is_never_overwritten():
    cfg = "mcp_servers:\n  memory-sidecar:\n    command: /custom\n"
    with pytest.raises(ValueError):
        deploy.hermes_register(cfg, Path("/opt/x/bin/hermes-memory-mcp"))


def test_hermes_register_without_mcp_servers_key():
    out = deploy.hermes_register("model:\n  provider: x\n", Path("/opt/x/bin/l"))
    assert yaml.safe_load(out)["mcp_servers"]["memory-sidecar"]["command"] == "/opt/x/bin/l"
    assert deploy.hermes_unregister(out) == "model:\n  provider: x\n"


def test_existing_unmanaged_entry_blocks_apply(env, monkeypatch, capsys):
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    cfg = json.loads((env["data"] / "config.json").read_text())
    cfg["mcpServers"]["memory-sidecar"] = {"command": "/legacy/launcher", "args": [], "enabled": True}
    (env["data"] / "config.json").write_text(json.dumps(cfg))
    before = (env["data"] / "config.json").read_text()
    assert deploy.main(env["base"] + ["--yes"]) == 3
    assert "CONFLICT" in capsys.readouterr().out
    assert (env["data"] / "config.json").read_text() == before and not env["prefix"].exists()


def test_healthcheck_reports_sync_failures_and_pin_drift(tmp_path, monkeypatch):
    import sqlite3, importlib.util
    spec = importlib.util.spec_from_file_location("hc", REPO / "scripts" / "memory_healthcheck.py")
    hc = importlib.util.module_from_spec(spec); spec.loader.exec_module(hc)
    db = tmp_path / "s.db"
    c = sqlite3.connect(db); c.execute("CREATE TABLE sync_meta (key TEXT PRIMARY KEY, value TEXT)")
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    c.execute("INSERT INTO sync_meta VALUES ('last_sync_at', ?)", (now.isoformat(),))
    c.execute("INSERT INTO sync_meta VALUES ('last_sync_stats', ?)", (json.dumps({"hindsight_failed": 2, "hindsight_delete_failed": 0}),))
    c.commit(); c.close()
    probs, _ = hc.check_sync(db, now)
    assert probs == ["sync_hindsight_failed:2"]
    monkeypatch.setattr(hc.shutil, "which", lambda n: None)
    assert hc.check_pins("519/2/0")[0] == [] and hc.check_units(set())[0] == []


def test_healthcheck_against_real_launcher(env, monkeypatch):
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    assert deploy.main(env["base"] + ["--yes"]) == 0
    assert (env["units"] / "hermes-memory-health.timer").is_file()
    import importlib.util
    spec = importlib.util.spec_from_file_location("hc2", env["prefix"] / "scripts" / "memory_healthcheck.py")
    hc = importlib.util.module_from_spec(spec); spec.loader.exec_module(hc)
    probs, info = hc.probe_sidecar(str(env["prefix"] / "bin" / "hermes-memory-mcp"))
    assert probs == [] and info["ok"] is True
