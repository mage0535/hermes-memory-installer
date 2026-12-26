#!/usr/bin/env python3
"""Read-only memory-sidecar health check for a systemd timer.

Checks: sidecar ``memory_health`` through the shared launcher, the last OpenMausBot sync
(Hindsight push/delete failures, staleness), failed systemd units other than an ignore
list, and the optional ``hermes-pin-drift`` baseline. Writes a JSON report and exits 1 when
anything is wrong, so the unit turns ``failed`` and existing unit alerting picks it up.

Environment / flags:
  --launcher         MCP launcher to probe (default $MEMORY_HEALTH_LAUNCHER)
  --sync-db          OpenMausBot sync state DB (default $OPENMAUSBOT_SYNC_STATE_DB)
  --expect-pins      expected "edges/stale/missing", e.g. 519/2/0 (default $MEMORY_HEALTH_EXPECT_PINS)
  --allow-degraded   sidecar components allowed to be degraded (repeatable; $MEMORY_HEALTH_ALLOW_DEGRADED, comma separated)
  --ignore-unit      failed unit names to ignore (repeatable; $MEMORY_HEALTH_IGNORE_UNITS, comma separated)
  --report           JSON report path (default /var/log/hermes-memory/health-latest.json)
"""

from __future__ import annotations

import argparse
from contextlib import closing
import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SYNC_STALE_HOURS = 2.0
RECHECK_SECONDS = 30


def probe_sidecar(launcher: str, allow_degraded: set[str] | None = None) -> tuple[list[str], dict]:
    msgs = "\n".join(json.dumps(m) for m in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_health", "arguments": {}}},
    )) + "\n"
    try:
        proc = subprocess.run([launcher], input=msgs, capture_output=True, text=True, timeout=90)
        for line in proc.stdout.splitlines():
            reply = json.loads(line)
            if reply.get("id") == 2:
                health = json.loads(reply["result"]["content"][0]["text"])
                problems = [] if health.get("ok") else ["sidecar_not_ok"]
                problems += [f"sidecar_degraded:{d}" for d in health.get("degraded") or [] if d not in (allow_degraded or set())]
                return problems, {"ok": health.get("ok"), "degraded": health.get("degraded"), "mode": health.get("mode")}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
        return [f"sidecar_probe_error:{type(exc).__name__}"], {}
    return ["sidecar_no_health_reply"], {}


def probe_sidecar_confirmed(launcher: str, allow_degraded: set[str] | None = None) -> tuple[list[str], dict]:
    """Probe again once before reporting: one slow cross-server reply is not an outage. The blip stays in the report."""
    problems, info = probe_sidecar(launcher, allow_degraded)
    if not problems:
        return problems, info
    print(json.dumps({"sidecar_first_attempt": problems}), flush=True)
    time.sleep(RECHECK_SECONDS)
    again, info = probe_sidecar(launcher, allow_degraded)
    return again, info | {"first_attempt": problems}


def check_sync(sync_db: Path, now: dt.datetime) -> tuple[list[str], dict]:
    if not sync_db.is_file():
        return [], {"skipped": "no sync db"}
    try:
        with closing(sqlite3.connect(f"file:{sync_db}?mode=ro", uri=True, timeout=10)) as conn:
            meta = dict(conn.execute("SELECT key, value FROM sync_meta"))
        stats = json.loads(meta.get("last_sync_stats") or "{}")
    except (sqlite3.Error, ValueError) as exc:
        return [f"sync_db_error:{type(exc).__name__}"], {}
    problems = []
    for key in ("hindsight_failed", "hindsight_delete_failed"):
        if int(stats.get(key) or 0) > 0:
            problems.append(f"sync_{key}:{stats[key]}")
    last = meta.get("last_sync_at")
    if last:
        try:
            age_h = (now - dt.datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() / 3600
            if age_h > SYNC_STALE_HOURS:
                problems.append(f"sync_stale_hours:{age_h:.1f}")
        except ValueError:
            problems.append("sync_last_run_unparsable")
    return problems, {k: stats.get(k) for k in ("hindsight_pushed", "hindsight_failed", "hindsight_delete_failed")} | {"last_sync_at": last}


def _is_transient_unit(unit: str) -> bool:
    """Return True when systemd marks *unit* as a one-off transient ``systemd-run`` unit."""
    try:
        res = subprocess.run(
            ["systemctl", "show", "-p", "Transient", "--value", unit],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.stdout.strip().lower() == "yes"
    except (OSError, subprocess.SubprocessError):
        return False


def check_units(ignore: set[str]) -> tuple[list[str], dict]:
    if not shutil.which("systemctl"):
        return [], {"skipped": "no systemctl"}
    out = subprocess.run(["systemctl", "--failed", "--no-legend", "--plain"], capture_output=True, text=True, timeout=20).stdout
    failed = [line.split()[0] for line in out.splitlines() if line.strip()]
    # Skip our own unit and transient one-off ``systemd-run`` units (unnamed run-* or named Transient=yes).
    transient = [u for u in failed if u.startswith("run-") or _is_transient_unit(u)]
    transient_set = set(transient)
    bad = [u for u in failed if u not in ignore and u not in transient_set and not u.startswith("hermes-memory-health")]
    return [f"unit_failed:{u}" for u in bad], {"failed": failed, "transient_ignored": transient}


def check_pins(expect: str) -> tuple[list[str], dict]:
    tool = shutil.which("hermes-pin-drift")
    if not expect or not tool:
        return [], {"skipped": "no pin tool or expectation"}
    try:
        line = subprocess.run([tool], capture_output=True, text=True, timeout=120).stdout.strip().splitlines()[-1]
        value = json.loads(line)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        return [f"pin_check_error:{type(exc).__name__}"], {}
    got = f"{value.get('edges')}/{value.get('stale')}/{value.get('missing')}"
    return ([] if got == expect else [f"pin_drift:{got}!={expect}"]), {"pins": got}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--launcher", default=os.environ.get("MEMORY_HEALTH_LAUNCHER", ""))
    p.add_argument("--sync-db", default=os.environ.get("OPENMAUSBOT_SYNC_STATE_DB", ""))
    p.add_argument("--expect-pins", default=os.environ.get("MEMORY_HEALTH_EXPECT_PINS", ""))
    p.add_argument("--ignore-unit", action="append", default=[u for u in os.environ.get("MEMORY_HEALTH_IGNORE_UNITS", "").split(",") if u])
    p.add_argument("--allow-degraded", action="append", default=[d for d in os.environ.get("MEMORY_HEALTH_ALLOW_DEGRADED", "").split(",") if d])
    p.add_argument("--report", default="/var/log/hermes-memory/health-latest.json")
    args = p.parse_args(argv)

    now = dt.datetime.now(dt.timezone.utc)
    problems: list[str] = []
    details: dict = {}
    for name, (probs, info) in (
        ("sidecar", probe_sidecar_confirmed(args.launcher, set(args.allow_degraded)) if args.launcher else ([], {"skipped": "no launcher"})),
        ("sync", check_sync(Path(args.sync_db), now) if args.sync_db else ([], {"skipped": "no sync db"})),
        ("units", check_units(set(args.ignore_unit))),
        ("pins", check_pins(args.expect_pins)),
    ):
        problems += probs
        details[name] = info
    report = {"checked_at": now.isoformat(), "ok": not problems, "problems": problems, "details": details}
    try:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    print(json.dumps({"ok": report["ok"], "problems": problems}, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
