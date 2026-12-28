"""Fixed Linux maintenance script, sent over the fingerprint-pinned SSH channel."""

import base64
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time


class SwitchBlocked(ValueError):
    pass


def unit_state(unit):
    output = subprocess.check_output(["systemctl", "show", "--property=LoadState,ActiveState,MainPID,InvocationID", unit],
        text=True, encoding="utf-8", stderr=subprocess.DEVNULL, timeout=5)
    values = dict(line.split("=", 1) for line in output.splitlines())
    if values["LoadState"] != "loaded":
        raise SwitchBlocked("remote_executor_reconcile_service_unavailable")
    return values["ActiveState"], int(values["MainPID"]), values["InvocationID"]


def require_idle_ledger(state_directory, installation_id, stopped_operation_ids: tuple[str, ...]):
    path = Path(state_directory) / "ledger.sqlite3"
    if not path.is_file():
        raise SwitchBlocked("remote_ledger_missing")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
        database.execute("BEGIN")
        if database.execute("SELECT installation FROM lineage").fetchmany(2) != [(installation_id,)]:
            raise SwitchBlocked("remote_installation_lineage_mismatch")
        stopped = database.execute("SELECT id FROM operations WHERE status = 'stopped'")
        if {row[0] for row in stopped} != set(stopped_operation_ids):
            raise SwitchBlocked("remote_executor_reconcile_ledger_busy")
        # 恢复后保留已用许可。只有归档清理完成时，原账本才允许保留 unknown 步骤。
        if database.execute("""
            SELECT 1 FROM operations WHERE status NOT IN ('succeeded', 'stopped', 'closed_retained')
            UNION ALL SELECT 1 FROM closeouts WHERE receipt IS NULL
            UNION ALL SELECT 1 FROM steps s
                LEFT JOIN operations o ON o.id = s.operation
                LEFT JOIN grants g ON g.id = s.grant_id AND g.operation = s.operation AND g.step = s.step
                LEFT JOIN closeouts c ON c.operation = s.operation
                WHERE o.id IS NULL OR g.id IS NULL
                    OR (o.status = 'succeeded' AND s.status != 'succeeded')
                    OR ((s.status NOT IN ('succeeded', 'failed_known') OR s.result IS NULL)
                        AND NOT (o.status = 'closed_retained' AND c.receipt IS NOT NULL AND s.status = 'unknown'))
            UNION ALL SELECT 1 FROM grants g LEFT JOIN steps s ON s.grant_id = g.id
                WHERE g.closed = 0 AND s.grant_id IS NULL
            LIMIT 1
        """).fetchone():
            raise SwitchBlocked("remote_executor_reconcile_ledger_busy")


def write_private_json(path, value, directory):
    descriptor, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(value, output)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
        os.fsync(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def observe_startup(unit, target_id, installation_id, generation):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = unit_state(unit)
        active, pid, invocation = state
        if active == "active" and pid > 0 and re.fullmatch(r"[0-9a-f]{32}", invocation):
            logs = subprocess.run(["journalctl", "--no-pager", "--lines=1", "--output=json",
                "--grep=remote_executor_started", f"_SYSTEMD_UNIT={unit}",
                f"_SYSTEMD_INVOCATION_ID={invocation}", f"_PID={pid}"],
                text=True, encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            # journalctl --grep returns 1 while the newly started process has not emitted the record.
            if logs.returncode == 0 and logs.stdout.strip():
                startup = json.loads(json.loads(logs.stdout)["MESSAGE"])
                if (startup["kind"] == "remote_executor_started"
                        and (startup["target_id"], startup["installation_id"], startup["generation"])
                        == (target_id, installation_id, generation)
                        and re.fullmatch(r"remote-[0-9a-f]{32}", startup["executor_instance"])
                        and unit_state(unit) == state):
                    return {key: startup[key] for key in (
                        "target_id", "installation_id", "physical_host_id", "generation", "executor_instance")}
        time.sleep(0.25)
    raise SwitchBlocked("remote_agent_executor_instance_not_observed")


def reconcile(arguments, config_path, directory):
    slug, target_id, selected = arguments["slug"], arguments["target_id"], arguments["selection"]
    installation = selected["installation_id"]
    previous = selected["generation"]
    next_generation = previous + 1
    intent = {"target_id": target_id, "selection": selected, "next_generation": next_generation}
    marker = config_path.with_name("executor-reconciliation.json")
    previous_intent = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None
    retry = previous_intent == intent
    config = json.loads(config_path.read_text(encoding="utf-8"))
    registration = config["registration"]
    if (registration["target_id"], registration["installation_id"]) != (target_id, installation):
        raise SwitchBlocked("remote_installation_lineage_mismatch")
    generation = registration["generation"]
    stale_or_conflicting_intent = (
        previous_intent is not None
        and not retry
        and (
            previous_intent.get("target_id") != target_id
            or (previous_intent.get("selection") or {}).get("installation_id") != installation
            or type(previous_intent.get("next_generation")) is not int
            or previous_intent["next_generation"] > previous
        )
    )
    if (type(generation) is not int or generation not in (previous, next_generation)
            or (generation == next_generation and not retry)
            or stale_or_conflicting_intent):
        raise SwitchBlocked("remote_executor_reconcile_generation_mismatch")

    unit = f"cloudhelm-remote-agent-{slug}.service"
    state, pid, _ = unit_state(unit)
    if generation == previous and not retry and pid == 0 and state in ("inactive", "failed"):
        if not selected["restart_service_if_stopped"]:
            raise SwitchBlocked("remote_agent_service_not_running")
    stopped_operation_ids = tuple(arguments["stopped_operation_ids"])
    require_idle_ledger(config["state_directory"], installation, stopped_operation_ids)
    if arguments["apply_generation"] is None:
        bundle = Path("/opt/cloudhelm-remote") / slug
        check = subprocess.run([bundle / "venv/bin/python", "-B", "-c", "import importlib; importlib.import_module('services.remote-agent')"],
            cwd=bundle / "app", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        if check.returncode != 0:
            raise SwitchBlocked("remote_executor_reconcile_agent_upgrade_required")
        return {"status": "ready"}
    if arguments["apply_generation"] != next_generation:
        raise SwitchBlocked("remote_executor_reconcile_generation_mismatch")

    if generation == previous:
        if not retry:
            write_private_json(marker, intent, directory)
        subprocess.run(["systemctl", "stop", unit], check=True, timeout=25,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        state, pid, _ = unit_state(unit)
        if pid != 0 or state not in ("inactive", "failed"):
            raise SwitchBlocked("remote_executor_reconcile_stop_unconfirmed")
        require_idle_ledger(config["state_directory"], installation, stopped_operation_ids)
        registration["generation"] = next_generation
        write_private_json(config_path, config, directory)
    if state != "active":
        subprocess.run(["systemctl", "start", unit], check=True, timeout=15,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return observe_startup(unit, target_id, installation, next_generation)


if __name__ == "__main__":
    try:
        arguments = json.loads(base64.b64decode(sys.argv[1]))
        config_path = Path("/etc/cloudhelm-remote") / arguments["slug"] / "remote.json"
        directory = os.open(config_path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = reconcile(arguments, config_path, directory)
        finally:
            os.close(directory)
    except SwitchBlocked as error:
        print(json.dumps({"code": str(error)}))
        raise SystemExit(1) from None
    except BlockingIOError:
        print('{"code":"remote_executor_reconcile_busy"}')
        raise SystemExit(1) from None
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError):
        print('{"code":"remote_executor_reconcile_probe_failed"}')
        raise SystemExit(1) from None
    print(json.dumps(result))
