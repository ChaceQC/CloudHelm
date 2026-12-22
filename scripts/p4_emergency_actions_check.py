"""临时账本使用真实部署类型。模拟 Docker、旧归档核验成功和探针时间，绝不连接现有实例。"""

from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from packages.contracts.p1.emergency_contracts import RecoveryPlan
from scripts.p4_emergency_fixture import deployment, state_of, target

actions = import_module("services.remote-agent.recovery")
runtime = import_module("services.remote-agent.backend")
Ledger = import_module("services.remote-agent.ledger").Ledger


def denied(code, call):
    try:
        call()
    except actions.RemoteError as error:
        assert str(error) == code, str(error)
        return
    raise AssertionError(code)


def check(ledger):
    old = deployment()
    current = deployment(2, state_of(old))
    for item in (old, current):
        ledger.receive(item)
        for step in item.plan.steps:
            ledger.db.execute("INSERT INTO steps VALUES (?,?,?,'grant','succeeded',NULL)",
                (item.operation_id, step.step_id, step.input_digest))
        ledger.complete(item, state_of(item))
    binding = current.plan.binding
    namespace = binding.namespace
    resources = SimpleNamespace(mount=ledger.directory, parent="fixture.slice", verify=Mock())
    docker = Mock()
    backend = runtime.Backend(ledger, docker, resources, None, secret_files={})
    backend.available_secret_refs = lambda: tuple(current.plan.configuration.configuration.secret_refs.values())
    backend._environment = lambda origin, role: origin.plan.normalized_spec.services[role].environment
    live, writes, probes = {}, [], []
    volume = {"Name": namespace + "-database", "Mountpoint": "/fixture", "Labels": actions.containers.labels(old, 1)}

    def container(identity, image, payload):
        return {"Id": identity, "Image": image, "Config": payload, "HostConfig": payload["HostConfig"] | {"Privileged": False},
            "NetworkSettings": {"Networks": {namespace + "-application": {}}}, "Mounts": [],
            "State": {"Status": "running", "Running": True, "StartedAt": "before"}}

    for role, service in state_of(current).services.items():
        origin = old if service.operation_id == old.operation_id else current
        spec = actions.containers.service_payload(resources, origin, role, backend._environment(origin, role),
                                                  origin.plan.expected_state.environment_revision + 1)
        live[namespace + "-" + role] = container(role, service.loaded_image_id, spec)
    live[namespace + "-postgres"]["Mounts"] = [{"Name": volume["Name"], "Source": volume["Mountpoint"],
        "Destination": "/var/lib/postgresql/data"}]

    def command(*args, input_bytes=None):
        assert args[0] == "exec"
        if input_bytes:
            assert b"BEGIN READ ONLY" in input_bytes and b"cloudhelm_delivery.operations" in input_bytes
            assert "operation=" + current.operation_id in args
            return b"1\n"
        if "psql" in args:
            return state_of(current).database_revision.encode("ascii")
        probes.append(next(arg for arg in args if arg.startswith("http://")))

    def api(method, path, payload=None):
        if method == "GET":
            if path.startswith("/containers/json"):
                return [{"Names": ["/" + name]} for name in live if "filters=" not in path or not name.endswith("-migration")]
            if path.startswith("/images/"):
                return {"Id": path.split("/")[2], "Config": {}}
            if path == "/networks/" + namespace + "-application":
                return {"Labels": volume["Labels"], "Driver": "bridge", "Internal": True}
            assert path == "/volumes/" + volume["Name"]
            return volume
        assert writes.pop() == "permission"
        writes.append(path)
        frontend = namespace + "-frontend"
        if path == "/containers/backend/restart?t=20":
            live[namespace + "-backend"]["State"]["StartedAt"] = "restart"
        elif path == "/containers/frontend/stop?t=20":
            live[frontend]["State"].update(Status="exited", Running=False)
        elif method == "DELETE" and path == "/containers/frontend":
            del live[frontend]
        elif path == "/containers/create?name=" + frontend:
            assert payload["Image"] == state_of(old).services["frontend"].loaded_image_id
            assert payload["Labels"]["cloudhelm.recovery_operation"] == "restore"
            live[frontend] = container("restored", payload["Image"], payload)
            return {"Id": "restored"}
        else:
            assert path == "/containers/restored/start"
            live[frontend]["State"]["StartedAt"] = "restored"

    docker.api, docker.command = api, command
    docker.inspect = lambda name: deepcopy(live[name if name in live else namespace + "-" + name])
    common = dict(binding_id=binding.binding_id, original_operation_id=current.operation_id,
        original_plan_digest=current.plan_digest, maintenance_id="maintenance",
        expires_at=datetime.now(UTC) + timedelta(minutes=2))
    restart_check = lambda: actions.inspect(backend, current, "controlled_restart", "backend", None)
    migration = "UPDATE steps SET status=? WHERE operation=? AND step='database_migrate'"
    ledger.db.execute(migration, ("failed_known", current.operation_id))
    denied("emergency_migration_unconfirmed", restart_check)
    ledger.db.execute(migration, ("succeeded", current.operation_id))
    limits = live[namespace + "-backend"]["HostConfig"]
    with patch.dict(limits, {"PidsLimit": 1}):
        denied("remote_actual_state_drift", restart_check)
    with patch.dict(live[namespace + "-backend"], {"Image": state_of(old).services["backend"].loaded_image_id}):
        denied("remote_actual_state_drift", restart_check)
    before = restart_check()
    restart = RecoveryPlan(**common, action="controlled_restart", service="backend",
        recovery_operation_id="restart", before=before)
    permission = lambda: writes.append("permission")
    assert actions.execute(backend, current, restart, permission) == before
    assert writes == ["/containers/backend/restart?t=20"] and any(path.endswith("/ready") for path in probes)
    restore = RecoveryPlan(**common, action="restore_compatible_artifact", service="frontend",
        source_operation_id=old.operation_id, source_plan_digest=old.plan_digest,
        recovery_operation_id="restore", before=before)
    inspect = lambda: actions.inspect(backend, current, restore.action, restore.service, old.operation_id)
    denied("emergency_source_incompatible", lambda: actions.inspect(
        backend, current, restore.action, restore.service, current.operation_id))
    denied("emergency_archive_unconfirmed", inspect)
    with patch.object(actions.archive_receipts, "query_completed", return_value={"status": "succeeded"}):
        live[namespace + "-migration"] = {}
        denied("emergency_execution_unresolved", inspect)
        del live[namespace + "-migration"]
        assert inspect() == before
        saved = deepcopy(live)
        writes.clear()

        def expire():
            if writes:
                raise actions.RemoteError("emergency_plan_expired")
            permission()

        denied("emergency_plan_expired", lambda: actions.execute(backend, current, restore, expire))
        assert writes == ["/containers/frontend/stop?t=20"]
        live.update(saved)
        writes.clear()
        after = actions.execute(backend, current, restore, permission)
        assert len(writes) == 4 and writes[-1] == "/containers/restored/start"
        assert after.release_id is None and after.services["frontend"].operation_id == old.operation_id
        assert after.services["backend"] == before.services["backend"] and after.services["postgres"] == before.services["postgres"]
        denied("remote_actual_state_drift", lambda: actions.execute(backend, current, restart, permission))
        assert len(writes) == 4


if __name__ == "__main__":
    clock = SimpleNamespace(monotonic=iter([0, 0, 15, 30] * 2).__next__, sleep=lambda _: None)
    with TemporaryDirectory() as directory, patch.object(runtime, "time", clock), closing(
            Ledger(Path(directory), target().installation_id, initialize=True)) as ledger:
        check(ledger)
    print("本机重启、迁移记录、资源及镜像变化、归档缺失、旧迁移未停、中途撤权和单服务切换检查通过")
