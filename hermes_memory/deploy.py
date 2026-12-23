"""One-shot combined deployment of the memory sidecar for Hermes + OpenMausBot.

Both agents share ONE launcher, ONE Lite DB (and, in Pro mode, ONE Hindsight bank), so
facts remembered by a Hermes session are recalled by OpenMausBot bots and vice versa.

Flow: detect -> preview plan -> confirm (or --yes) -> apply with backups -> verify -> manifest.
Rollback: ``hermes-memory-deploy --rollback latest``.

Verified integration points (2026-12):
  * OpenMausBot 0.1.x: ``<data_dir>/config.json`` top-level ``mcpServers``
    ``{name: {command, args, env, enabled}}``; runs as the systemd ``User=`` of its unit.
  * Hermes: ``config.yaml`` top-level ``mcp_servers:`` ``{name: {command, args, enabled, ...}}``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import grp
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SERVER_NAME = "memory-sidecar"
MARK_BEGIN = "# >>> hermes-memory-deploy (managed block, do not edit) >>>"
MARK_END = "# <<< hermes-memory-deploy <<<"
UNIT_PREFIX = "hermes-memory"
REPO_ROOT = Path(__file__).resolve().parent.parent
# The OpenMausBot *server* command, e.g. ".../openmausbot/cli.js serve" or "openmausbot start".
_OMB_SERVER_RE = re.compile(r"openmausbot(?:/cli\.js)?\s+(?:serve|start)\b")


# --------------------------------------------------------------------------- detection
@dataclass
class OpenMausBot:
    data_dir: Path
    user: str
    group: str
    unit: str = ""


@dataclass
class Hermes:
    config: Path
    native_provider: str = ""
    native_base_url: str = ""


@dataclass
class Detection:
    hermes: Hermes | None = None
    openmausbot: OpenMausBot | None = None
    systemd: bool = False
    notes: list[str] = field(default_factory=list)


def _owner(path: Path) -> tuple[str, str]:
    st = path.stat()
    try:
        user = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        user = str(st.st_uid)
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    return user, group


def parse_openmausbot_unit(text: str) -> dict[str, str]:
    """Extract data dir / user / group from an OpenMausBot systemd unit body."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("ExecStart=") and _OMB_SERVER_RE.search(line):
            if m := re.search(r"--data-dir[= ](\S+)", line):
                out["data_dir"] = m.group(1)
        elif line.startswith("User="):
            out["user"] = line.split("=", 1)[1].strip()
        elif line.startswith("Group="):
            out["group"] = line.split("=", 1)[1].strip()
        elif line.startswith("Environment=") and "OMB_DATA_DIR=" in line and "data_dir" not in out:
            if m := re.search(r"OMB_DATA_DIR=(\S+)", line):
                out["data_dir"] = m.group(1).strip('"')
    return out


def detect_openmausbot(data_dir: Path | None, unit_dir: Path) -> tuple[OpenMausBot | None, list[str]]:
    notes: list[str] = []
    unit_info: dict[str, str] = {}
    unit_name = ""
    if unit_dir.is_dir():
        for unit in sorted(unit_dir.glob("*.service")):
            if unit.name.startswith(UNIT_PREFIX):  # our own sync/consolidate units mention openmausbot paths
                continue
            try:
                body = unit.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if any(l.startswith("ExecStart=") and _OMB_SERVER_RE.search(l) for l in body.splitlines()):
                unit_info, unit_name = parse_openmausbot_unit(body), unit.name
                break
    if data_dir is None and unit_info.get("data_dir"):
        data_dir = Path(unit_info["data_dir"])
    if data_dir is None or not (data_dir / "config.json").is_file():
        if data_dir is not None:
            notes.append(f"OpenMausBot data dir {data_dir} has no config.json; skipped")
        return None, notes
    owner_user, owner_group = _owner(data_dir)
    user = unit_info.get("user") or owner_user
    group = unit_info.get("group") or owner_group
    return OpenMausBot(data_dir=data_dir, user=user, group=group, unit=unit_name), notes


def _hermes_native_memory(config_text: str) -> tuple[str, str]:
    try:
        import yaml  # PyYAML is a declared dependency

        mem = (yaml.safe_load(config_text) or {}).get("memory") or {}
    except Exception:
        return "", ""
    if not isinstance(mem, dict):
        return "", ""
    return str(mem.get("provider") or ""), str(mem.get("base_url") or "")


def detect_hermes(config: Path | None) -> Hermes | None:
    candidates = [config] if config else []
    if not config:
        for env in ("HERMES_HOME", "AGENT_HOME"):
            if os.environ.get(env):
                candidates.append(Path(os.environ[env]).expanduser() / "config.yaml")
        candidates.append(Path.home() / ".hermes" / "config.yaml")
    for path in candidates:
        if path and path.is_file():
            provider, base_url = _hermes_native_memory(path.read_text(encoding="utf-8", errors="replace"))
            return Hermes(config=path, native_provider=provider, native_base_url=base_url)
    return None


def detect(args: argparse.Namespace) -> Detection:
    det = Detection(systemd=Path(args.systemd_dir).is_dir() and shutil.which("systemctl") is not None)
    det.hermes = None if args.no_hermes else detect_hermes(args.hermes_config)
    if not args.no_openmausbot:
        det.openmausbot, notes = detect_openmausbot(args.omb_data_dir, Path(args.systemd_dir))
        det.notes.extend(notes)
    h = det.hermes
    if h and h.native_provider == "hindsight" and not args.hindsight_url:
        det.notes.append(
            f"Hermes already uses native Hindsight memory ({h.native_base_url or 'default URL'}). "
            "Pass --hindsight-url with the same URL so OpenMausBot shares that memory (Pro mode)."
        )
    return det


# --------------------------------------------------------------------------- plan
@dataclass
class Plan:
    prefix: Path
    mode: str
    group: str
    launcher: Path
    lite_db: Path
    sync_state_db: Path
    env: dict[str, str]
    hermes_config: Path | None
    omb_config: Path | None
    omb_data_dir: Path | None
    omb_user: str
    units: dict[str, str]
    llm_env_file: Path | None


def build_env(args: argparse.Namespace, prefix: Path, omb: OpenMausBot | None) -> dict[str, str]:
    env = {
        "PYTHONPATH": str(prefix),
        "MEMORY_SIDECAR_MODE": "pro" if args.hindsight_url else "lite",
        "MEMORY_LITE_DB": str(prefix / "data" / "memory_lite.db"),
        "OPENMAUSBOT_SYNC_STATE_DB": str(prefix / "data" / "openmausbot_sync_state.db"),
    }
    if args.hindsight_url:
        env["HINDSIGHT_URL"] = args.hindsight_url.rstrip("/")
        env["HINDSIGHT_BANK"] = args.bank
    if args.kmm_notes_dir:
        env["KMM_NOTES_DIR"] = str(args.kmm_notes_dir)
    if omb:
        env["OPENMAUSBOT_DATA_DIR"] = str(omb.data_dir)
    return env


def render_units(plan_env: dict[str, str], prefix: Path, python: str, llm_env_file: Path | None) -> dict[str, str]:
    env_lines = "\n".join(f'Environment="{k}={v}"' for k, v in plan_env.items())
    push = "" if plan_env.get("MEMORY_SIDECAR_MODE") == "pro" else " --no-hindsight"
    units = {
        f"{UNIT_PREFIX}-omb-sync.service": f"""[Unit]
Description=Hermes memory sidecar: incremental OpenMausBot workspace sync
After=network-online.target

[Service]
Type=oneshot
UMask=0002
{env_lines}
ExecStart={python} {prefix}/scripts/openmausbot_memory_sync.py --data-dir {plan_env.get('OPENMAUSBOT_DATA_DIR', '')} --state-db {plan_env['OPENMAUSBOT_SYNC_STATE_DB']} --json{push}
""",
        f"{UNIT_PREFIX}-omb-sync.timer": f"""[Unit]
Description=Run OpenMausBot memory sync every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
RandomizedDelaySec=30s
Persistent=true

[Install]
WantedBy=timers.target
""",
        f"{UNIT_PREFIX}-consolidate.service": f"""[Unit]
Description=Hermes memory sidecar: nightly sleep-time consolidation

[Service]
Type=oneshot
UMask=0002
WorkingDirectory={prefix}
{env_lines}
{f'EnvironmentFile=-{llm_env_file}' if llm_env_file else ''}
ExecStart={python} -m hermes_memory.sleep_consolidator --db {plan_env['MEMORY_LITE_DB']} --sync-db {plan_env['OPENMAUSBOT_SYNC_STATE_DB']}{' --llm-extract' if llm_env_file else ''}
""",
        f"{UNIT_PREFIX}-consolidate.timer": """[Unit]
Description=Run memory sidecar consolidation nightly

[Timer]
OnCalendar=*-*-* 03:30:00
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target
""",
    }
    units[f"{UNIT_PREFIX}-health.service"] = f"""[Unit]
Description=Hermes memory sidecar: read-only hourly health check

[Service]
Type=oneshot
{env_lines}
ExecStart={python} {prefix}/scripts/memory_healthcheck.py --launcher {prefix}/bin/hermes-memory-mcp{' --sync-db ' + plan_env['OPENMAUSBOT_SYNC_STATE_DB'] if 'OPENMAUSBOT_DATA_DIR' in plan_env else ''} --report {prefix}/data/health-latest.json
"""
    units[f"{UNIT_PREFIX}-health.timer"] = """[Unit]
Description=Run the memory sidecar health check hourly

[Timer]
OnBootSec=10min
OnUnitActiveSec=1h
Persistent=true

[Install]
WantedBy=timers.target
"""
    if "OPENMAUSBOT_DATA_DIR" not in plan_env:  # no OpenMausBot -> no sync units
        units = {k: v for k, v in units.items() if "omb-sync" not in k}
    return units


def make_plan(args: argparse.Namespace, det: Detection) -> Plan:
    prefix = Path(args.prefix)
    omb = det.openmausbot
    env = build_env(args, prefix, omb)
    python = args.python or sys.executable
    llm = Path(args.llm_env_file) if args.llm_env_file else None
    return Plan(
        prefix=prefix,
        mode=env["MEMORY_SIDECAR_MODE"],
        group=omb.group if omb else grp.getgrgid(os.getegid()).gr_name,
        launcher=prefix / "bin" / "hermes-memory-mcp",
        lite_db=Path(env["MEMORY_LITE_DB"]),
        sync_state_db=Path(env["OPENMAUSBOT_SYNC_STATE_DB"]),
        env=env,
        hermes_config=det.hermes.config if det.hermes else None,
        omb_config=(omb.data_dir / "config.json") if omb else None,
        omb_data_dir=omb.data_dir if omb else None,
        omb_user=omb.user if omb else "",
        units=render_units(env, prefix, python, llm) if (det.systemd and not args.no_systemd) else {},
        llm_env_file=llm,
    )


def find_conflicts(plan: Plan) -> list[str]:
    """Pre-existing, unmanaged ``memory-sidecar`` entries we must not overwrite silently."""
    out: list[str] = []
    if plan.omb_config:
        entry = (json.loads(plan.omb_config.read_text(encoding="utf-8")).get("mcpServers") or {}).get(SERVER_NAME)
        if entry and entry.get("command") != str(plan.launcher):
            out.append(f"{plan.omb_config}: mcpServers.{SERVER_NAME} already points to {entry.get('command')}")
    if plan.hermes_config:
        import yaml

        text = _strip_managed(plan.hermes_config.read_text(encoding="utf-8"))
        entry = ((yaml.safe_load(text) or {}).get("mcp_servers") or {}).get(SERVER_NAME)
        if entry:
            out.append(f"{plan.hermes_config}: mcp_servers.{SERVER_NAME} already defined (command {entry.get('command')})")
    return out


def render_launcher(plan: Plan, python: str) -> str:
    exports = "\n".join(f'export {k}="{v}"' for k, v in plan.env.items())
    return f"""#!/bin/sh
# Shared memory-sidecar launcher for Hermes + OpenMausBot (generated by hermes-memory-deploy).
# umask 002 keeps the shared Lite DB journal group-writable for both service users.
umask 002
{exports}
exec {python} -m hermes_memory.mcp_server "$@"
"""


# --------------------------------------------------------------------------- config writers
def omb_register(config_text: str, launcher: Path) -> str:
    data = json.loads(config_text)
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("OpenMausBot config.json: mcpServers is not an object")
    servers[SERVER_NAME] = {"command": str(launcher), "args": [], "env": {}, "enabled": True}
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def omb_unregister(config_text: str) -> str:
    data = json.loads(config_text)
    (data.get("mcpServers") or {}).pop(SERVER_NAME, None)
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _strip_managed(text: str) -> str:
    return re.sub(rf"[ \t]*{re.escape(MARK_BEGIN)}.*?{re.escape(MARK_END)}\n?", "", text, flags=re.S)


def hermes_register(config_text: str, launcher: Path) -> str:
    """Insert a managed entry under top-level ``mcp_servers:`` without rewriting the file.

    Text insertion keeps the user's comments and key order; the result is validated by
    parsing it back with PyYAML. A pre-existing unmanaged ``memory-sidecar`` entry is an
    error (we never silently overwrite someone else's server definition).
    """
    import yaml

    text = _strip_managed(config_text)
    parsed = yaml.safe_load(text) or {}
    existing = (parsed.get("mcp_servers") or {}) if isinstance(parsed, dict) else {}
    if SERVER_NAME in existing:
        raise ValueError(f"Hermes config already defines an unmanaged '{SERVER_NAME}' MCP server; remove it or rename it first")
    lines = text.splitlines(keepends=True)
    top = next((i for i, l in enumerate(lines) if re.match(r"^mcp_servers:\s*(#.*)?$", l)), None)
    if top is None:
        block = f"{MARK_BEGIN}\nmcp_servers:\n  {SERVER_NAME}:\n    command: {launcher}\n    args: []\n    enabled: true\n{MARK_END}\n"
        new = text + ("" if text.endswith("\n") or not text else "\n") + block
    else:
        indent = "  "
        for l in lines[top + 1:]:
            if l.strip() and not l.lstrip().startswith("#"):
                if m := re.match(r"^([ \t]+)\S", l):
                    indent = m.group(1)
                break
        block = (f"{indent}{MARK_BEGIN}\n{indent}{SERVER_NAME}:\n{indent}{indent}command: {launcher}\n"
                 f"{indent}{indent}args: []\n{indent}{indent}enabled: true\n{indent}{MARK_END}\n")
        new = "".join(lines[: top + 1]) + block + "".join(lines[top + 1:])
    check = yaml.safe_load(new)
    if check["mcp_servers"][SERVER_NAME]["command"] != str(launcher):
        raise ValueError("Hermes config validation failed after insertion")
    return new


def hermes_unregister(config_text: str) -> str:
    return _strip_managed(config_text)


# --------------------------------------------------------------------------- apply / verify / rollback
def _write_preserving(path: Path, text: str) -> None:
    st = path.stat()
    tmp = path.with_name(path.name + ".hmd-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, st.st_mode & 0o7777)
    try:
        os.chown(tmp, st.st_uid, st.st_gid)
    except PermissionError:
        pass
    os.replace(tmp, path)


def _chown(path: Path, user: str | None, group: str | None) -> None:
    try:
        shutil.chown(path, user=user, group=group)
    except (PermissionError, LookupError):
        pass


def apply(plan: Plan, args: argparse.Namespace) -> dict[str, Any]:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")  # microseconds: back-to-back runs never share a backup
    backup = plan.prefix / "deploy-backups" / stamp
    backup.mkdir(parents=True, exist_ok=False)
    manifest: dict[str, Any] = {"stamp": stamp, "plan": json.loads(json.dumps(asdict(plan), default=str)),
                                "backups": {}, "created": [], "units": []}

    # 1. package + sync script
    for rel in ("hermes_memory", "scripts/openmausbot_memory_sync.py", "scripts/cjk_fts.py", "scripts/memory_healthcheck.py"):
        src, dst, saved = REPO_ROOT / rel, plan.prefix / rel, backup / "prefix" / rel
        if dst.is_dir():
            shutil.copytree(dst, saved, ignore=shutil.ignore_patterns("__pycache__"))
        elif dst.exists():
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, saved)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dst)

    # 2. shared data dir: setgid + group-writable so root (Hermes) and the OMB user can both write
    data = plan.lite_db.parent
    data.mkdir(parents=True, exist_ok=True)
    _chown(data, None, plan.group)
    os.chmod(data, 0o2775)
    if not plan.lite_db.exists():
        sys.path.insert(0, str(plan.prefix))
        from hermes_memory.lite_store import LiteMemoryStore

        LiteMemoryStore(plan.lite_db)
        manifest["created"].append(str(plan.lite_db))
    _chown(plan.lite_db, None, plan.group)
    os.chmod(plan.lite_db, 0o664)

    # 3. launcher
    plan.launcher.parent.mkdir(parents=True, exist_ok=True)
    if plan.launcher.exists():
        shutil.copy2(plan.launcher, backup / "launcher")
    plan.launcher.write_text(render_launcher(plan, args.python or sys.executable), encoding="utf-8")
    _chown(plan.launcher, None, plan.group)
    os.chmod(plan.launcher, 0o750)

    # 4/5. register in both agents (backup first)
    for key, path, fn in (("omb_config", plan.omb_config, omb_register), ("hermes_config", plan.hermes_config, hermes_register)):
        if path:
            shutil.copy2(path, backup / f"{key}.bak")
            manifest["backups"][key] = {"path": str(path), "backup": str(backup / f"{key}.bak")}
            _write_preserving(path, fn(path.read_text(encoding="utf-8"), plan.launcher))

    # 6. systemd units
    unit_dir = Path(args.systemd_dir)
    for name, body in plan.units.items():
        target = unit_dir / name
        if target.exists():
            shutil.copy2(target, backup / name)
        target.write_text(body, encoding="utf-8")
        manifest["units"].append(name)
    if plan.units and not args.no_systemctl:
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        for name in plan.units:
            if name.endswith(".timer"):
                subprocess.run(["systemctl", "enable", "--now", name], check=False)

    (backup / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _mcp_probe(cmd: list[str]) -> tuple[bool, str]:
    msgs = "\n".join(json.dumps(m) for m in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memory_health", "arguments": {}}},
    )) + "\n"
    try:
        proc = subprocess.run(cmd, input=msgs, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    replies = {}
    for line in proc.stdout.splitlines():
        try:
            m = json.loads(line)
            replies[m.get("id")] = m
        except json.JSONDecodeError:
            continue
    tools = [t["name"] for t in ((replies.get(2) or {}).get("result") or {}).get("tools", [])]
    if "memory_recall" not in tools:
        return False, (proc.stderr or proc.stdout)[-300:]
    health = json.loads(replies[3]["result"]["content"][0]["text"]) if 3 in replies else {}
    return True, f"{len(tools)} tools, health ok={health.get('ok')} mode={health.get('mode')}"


def verify(plan: Plan) -> dict[str, Any]:
    res: dict[str, Any] = {"as_current_user": _mcp_probe([str(plan.launcher)])}
    if plan.omb_user and os.geteuid() == 0 and shutil.which("runuser"):
        # Prove the OpenMausBot service user can run the shared launcher and open the shared DB.
        res[f"as_{plan.omb_user}"] = _mcp_probe(["runuser", "-u", plan.omb_user, "--", str(plan.launcher)])
    if plan.omb_config:
        servers = json.loads(plan.omb_config.read_text(encoding="utf-8")).get("mcpServers", {})
        res["openmausbot_registered"] = servers.get(SERVER_NAME, {}).get("command") == str(plan.launcher)
    if plan.hermes_config:
        import yaml

        cfg = yaml.safe_load(plan.hermes_config.read_text(encoding="utf-8")) or {}
        res["hermes_registered"] = ((cfg.get("mcp_servers") or {}).get(SERVER_NAME) or {}).get("command") == str(plan.launcher)
    return res


def rollback(prefix: Path, which: str, systemd_dir: Path, no_systemctl: bool) -> dict[str, Any]:
    root = prefix / "deploy-backups"
    stamps = sorted(p.name for p in root.iterdir() if (p / "manifest.json").is_file()) if root.is_dir() else []
    if not stamps:
        return {"ok": False, "error": "no deployment manifest found"}
    stamp = stamps[-1] if which == "latest" else which
    man = json.loads((root / stamp / "manifest.json").read_text(encoding="utf-8"))
    for info in man["backups"].values():
        _write_preserving(Path(info["path"]), Path(info["backup"]).read_text(encoding="utf-8"))
    for name in man["units"]:
        if not no_systemctl and name.endswith(".timer"):
            subprocess.run(["systemctl", "disable", "--now", name], check=False)
        saved = root / stamp / name
        target = systemd_dir / name
        if saved.exists():
            shutil.copy2(saved, target)
        elif target.exists():
            target.unlink()
    if man["units"] and not no_systemctl:
        subprocess.run(["systemctl", "daemon-reload"], check=False)
    launcher = Path(man["plan"]["launcher"])
    if (root / stamp / "launcher").exists():
        shutil.copy2(root / stamp / "launcher", launcher)
    elif launcher.exists():
        launcher.unlink()
    return {"ok": True, "restored": stamp, "data_kept": str(Path(man["plan"]["lite_db"]).parent)}


# --------------------------------------------------------------------------- CLI
def describe(det: Detection, plan: Plan) -> str:
    out = ["Detected / 检测结果:"]
    out.append(f"  Hermes:      {det.hermes.config if det.hermes else 'not found / 未发现'}"
               + (f"  (native memory: {det.hermes.native_provider})" if det.hermes and det.hermes.native_provider else ""))
    o = det.openmausbot
    omb_desc = f"{o.data_dir} (user={o.user}, group={o.group}, unit={o.unit or '-'})" if o else "not found / 未发现"
    out.append(f"  OpenMausBot: {omb_desc}")
    out.append(f"\nPlan / 计划 (mode={plan.mode}):")
    out.append(f"  install package   -> {plan.prefix}")
    out.append(f"  shared Lite DB    -> {plan.lite_db}  (dir 2775, file 0664, group {plan.group})")
    out.append(f"  shared launcher   -> {plan.launcher}  (0750, group {plan.group})")
    if plan.omb_config:
        out.append(f"  register in OMB   -> {plan.omb_config} :: mcpServers.{SERVER_NAME}")
    if plan.hermes_config:
        out.append(f"  register in Hermes-> {plan.hermes_config} :: mcp_servers.{SERVER_NAME} (managed block)")
    for name in plan.units:
        out.append(f"  systemd unit      -> {name}")
    for note in det.notes:
        out.append(f"  NOTE: {note}")
    for c in find_conflicts(plan):
        out.append(f"  CONFLICT / 冲突: {c} -> remove or rename it first; nothing will be applied / 请先删除或改名，本次不会执行")
    if plan.omb_config:
        out.append("  After apply, restart OpenMausBot so it loads the new MCP server / 部署后需重启 OpenMausBot。")
    return "\n".join(out)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Deploy the shared memory sidecar for Hermes + OpenMausBot")
    p.add_argument("--prefix", default="/opt/hermes-memory-sidecar")
    p.add_argument("--hermes-config", type=Path)
    p.add_argument("--omb-data-dir", type=Path)
    p.add_argument("--no-hermes", action="store_true")
    p.add_argument("--no-openmausbot", action="store_true")
    p.add_argument("--hindsight-url", default="", help="enable Pro mode: both agents share this Hindsight bank")
    p.add_argument("--bank", default="hermes")
    p.add_argument("--kmm-notes-dir", type=Path)
    p.add_argument("--llm-env-file", help="env file with SLEEP_LLM_BASE_URL/SLEEP_LLM_API_KEY to enable nightly LLM distillation")
    p.add_argument("--python", default="")
    p.add_argument("--systemd-dir", default="/etc/systemd/system")
    p.add_argument("--no-systemd", action="store_true")
    p.add_argument("--no-systemctl", action="store_true", help="write unit files but do not call systemctl")
    p.add_argument("--yes", action="store_true", help="apply without the confirmation prompt")
    p.add_argument("--dry-run", action="store_true", help="only print detection and plan")
    p.add_argument("--json", action="store_true")
    p.add_argument("--rollback", metavar="STAMP|latest")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.rollback:
        res = rollback(Path(args.prefix), args.rollback, Path(args.systemd_dir), args.no_systemctl)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    det = detect(args)
    if not det.hermes and not det.openmausbot:
        print("Neither Hermes nor OpenMausBot was found. Use --hermes-config / --omb-data-dir. / 未检测到 Hermes 或 OpenMausBot。")
        return 2
    plan = make_plan(args, det)
    print(json.dumps(asdict(plan), default=str, ensure_ascii=False, indent=2) if args.json else describe(det, plan))
    if args.dry_run:
        return 0
    if find_conflicts(plan):
        return 3
    if not args.yes:
        if not sys.stdin.isatty() or input("\nApply this plan? / 确认执行? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Aborted, nothing changed. / 已取消，未做任何修改。")
            return 1
    manifest = apply(plan, args)
    result = verify(plan)
    print(json.dumps({"applied": manifest["stamp"], "verify": result}, ensure_ascii=False, indent=2))
    ok = all(v is True or (isinstance(v, tuple) and v[0]) for v in result.values())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
