"""在已停止派发的目标机盘点绑定、维护状态、容器和实际数据库版本。"""

import argparse
from contextlib import closing
from importlib import import_module
import json
from pathlib import Path
import sys

from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.maintenance.emergency import EmergencyReport
from packages.contracts.maintenance.recovery import TargetInventory, TargetRequest


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, '{"code":"invalid_cli_arguments"}\n')


def inventory(request, config):
    remote = import_module("services.remote-agent.__main__")
    registration = TargetRegistration.model_validate(config["registration"])
    if request.installation_id != registration.installation_id or any(
        binding.installation_id != request.installation_id or binding.target_id != registration.target_id
        for binding in request.bindings
    ):
        raise remote.RemoteError("recovery_target_scope_mismatch")

    state = Path(config["state_directory"]).resolve(strict=True)
    with closing(remote.Ledger(state, registration.installation_id, maintenance=True)) as ledger:
        ledger.db.execute("PRAGMA query_only=ON")
        docker = remote.Docker(state / "docker-public", config["docker_socket"])
        resources = remote.Resources.from_config(docker, config["resources"])
        backend = remote.Backend(ledger, docker, resources, None)
        states = {}
        for binding in request.bindings:
            with ledger.locked(binding.binding_id):
                states[binding.binding_id] = backend.observe_binding(binding)
        db = ledger.db
        known = {row[0] for row in db.execute("SELECT binding FROM operations UNION SELECT binding FROM environments")}
        pending = db.execute("SELECT id FROM operations WHERE status NOT IN ('succeeded','closed_retained') ORDER BY id")
        pending_maintenance = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_sessions'").fetchone():
            sessions = db.execute("SELECT id, report FROM emergency_sessions WHERE receipt IS NULL ORDER BY id")
            for maintenance_id, payload in sessions:
                if payload is None:
                    pending_maintenance[maintenance_id] = None
                    continue
                report = EmergencyReport.model_validate_json(payload)
                if (report.gate.maintenance_id != maintenance_id
                        or report.gate.installation_id != registration.installation_id
                        or report.target_id != registration.target_id):
                    raise remote.RemoteError("recovery_maintenance_scope_mismatch")
                pending_maintenance[maintenance_id] = delivery_digest(report)
        return TargetInventory(
            request_digest=delivery_digest(request), installation_id=registration.installation_id,
            target_id=registration.target_id, generation=registration.generation,
            maintenance=(state / "maintenance").exists() or bool(pending_maintenance),
            pending_maintenance=pending_maintenance,
            pending_operations=tuple(row[0] for row in pending), unexpected_bindings=tuple(sorted(known - states.keys())),
            states=states,
        )


def main():
    parser = _SafeArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path, help="本次还原发给这台目标机的盘点请求")
    parser.add_argument("--config", required=True, help="本机 Remote Agent 私有配置文件")
    args = parser.parse_args()
    try:
        request = TargetRequest.model_validate_json(args.request.read_text(encoding="utf-8"))
        read_private = import_module("services.remote-agent.channel").read_private
        result = inventory(request, json.loads(read_private(args.config)))
        print(result.model_dump_json())
        return 0
    except Exception:
        print('{"status":"rejected","reason":"recovery_target_inventory_unavailable"}', file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
