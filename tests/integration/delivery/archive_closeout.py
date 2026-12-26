"""在临时 SQLite 账本中复查归档清理，计划和 Docker 响应使用隔离输入。"""

from contextlib import closing
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import patch

from modules.delivery.closeout_application import closeout_matches_results
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.closeout import archive_closeout_scope
from packages.contracts.deployments.permits import GrantAcceptance
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.execution.resources import ResourceVector

remote = import_module("services.remote-agent.closeout")
ledger_module = import_module("services.remote-agent.ledger")
containers = import_module("services.remote-agent.containers")
DIGEST = "sha256:" + "a" * 64
STEP = "artifact_prepare"


def check(ledger):
    binding = Obj(binding_id="environment", installation_id="node", target_id="target", namespace="demo")
    spec = Obj(ports=(), environment={}, restart="always", volumes=(), configs=None,
        depends_on={}, networks=("application",), entrypoint=None, command=None, user=None,
        working_dir=None, read_only=False, tmpfs=(), mem_limit_bytes=None, cpus_millicores=None,
        pids_limit=None, shm_size_bytes=None, stop_signal=None, stop_grace_period=None,
        dns_opt=(), extra_hosts=(), init=False, ulimits={}, logging=None, healthcheck=None, labels={})
    database = Obj(**(vars(spec) | {"volumes": (Obj(source="database", target="/var/lib/postgresql/data", read_only=False),)}))
    roles = ("postgres", "backend", "frontend")
    resources = ResourceVector(disk_bytes=4096)
    config = {"docker_socket": "isolated", "resources": {
        "mount_root": ledger.directory, "cgroup_path": "demo.slice", "cgroup_parent": "demo.slice",
        "daemon_pid_file": "isolated", "closeout_docker_root": "isolated", "closeout_daemon_unit": "isolated"}}

    def deployment(name, baseline):
        plan = Obj(binding=binding, expected_state=baseline, expected_state_digest=delivery_digest(baseline),
            executor_instance="executor", generation=1, release_id="release-" + name,
            configuration=Obj(resources=resources, configuration=Obj(config_revision_id="config-" + name, secret_refs={}), secret_digests={}),
            normalized_spec=Obj(services=dict.fromkeys(roles, spec) | {"postgres": database},
                                networks={"application": Obj(internal=True)},
                                configs=None, secret_file_mounts={}, config_file_mounts={}),
            docker_identity_kind="oci_config",
            steps=[Obj(kind=STEP, step_id=STEP, input_digest=DIGEST)],
            step_inputs={STEP: {"delivery_mode": "archive", "total_writable_disk_limit_bytes": 4096},
                "database_migrate": {"database_identity": "reference_owner", "database_name": "reference_notes",
                                     "service": "postgres", "version_command": ["psql"]},
                "service_update": {"expected_loaded_image_ids": dict.fromkeys(roles, DIGEST),
                                   "downtime_services": ["backend", "frontend"]},
                "health_verify": {"database_revision": "0002", "database_service": "postgres"}})
        artifacts = [Obj(role=role, manifest_digest=DIGEST, config_digest=DIGEST) for role in roles]
        ledger.db.execute("INSERT INTO operations VALUES (?, 'environment', ?, ?, ?)",
            (name, DIGEST, name, "succeeded" if name == "old" else "active"))
        return Obj(operation_id=name, plan_digest=DIGEST, plan=plan, manifest=Obj(artifacts=artifacts))

    first = deployment("first", EnvironmentState(environment_revision=0))
    with (patch.object(remote.RemotePlan, "model_validate_json", return_value=first),
          patch.object(remote.closeout_facts, "collect", return_value={"containers_empty": True})):
        receipt = remote.closeout(ledger, binding, "first", config)
        assert receipt.scope == "first_install_before_runtime" and receipt.retained_state_digest is None
        assert receipt.runtime_objects_absent and receipt.processes_stopped and receipt.environment_revision == 1
    old = deployment("old", EnvironmentState(environment_revision=1))
    ledger.db.executemany("INSERT INTO steps VALUES ('old', ?, ?, 'original', 'succeeded', NULL)",
        [(step, DIGEST) for step in ("database_migrate", "service_update")])
    host_config = {"RestartPolicy": {"Name": spec.restart}, "Memory": 0, "NanoCpus": 0, "PidsLimit": 0,
        "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}}}
    live = {"demo-" + role: {"Id": role, "Image": DIGEST, "Config": {"Labels": containers.labels(old, 2)},
        "HostConfig": host_config, "State": {"Running": True},
        "NetworkSettings": {"Networks": {"demo-application": {}}}} for role in roles}
    volume = {"Name": "demo-database", "Labels": containers.labels(old, 2), "Mountpoint": "/fixture"}
    live["demo-postgres"].update(Id="database", Mounts=[{"Type": "volume", "Name": volume["Name"],
        "Source": volume["Mountpoint"], "Destination": "/var/lib/postgresql/data", "RW": True}])

    def read(method, path):
        assert method == "GET"
        if path == "/volumes/demo-database":
            return volume
        if path.startswith("/images/"):
            return {"Config": {}}
        assert path.startswith("/containers/json?")
        return [{"Names": [name]} for name in live]

    docker = Obj(endpoint="isolated", inspect=live.__getitem__, api=read, command=lambda *_, **__: b"0002")
    backend = remote.Backend(ledger, docker, Obj(mount=ledger.directory), None)
    baseline = backend.observe(old)
    ledger.db.execute("UPDATE environments SET value=? WHERE binding='environment'", (baseline.model_dump_json(),))
    new = deployment("upgrade", baseline)
    clock = dict(time_epoch="epoch", mapping_epoch="mapping", clock_continuity_id="clock", channel_binding_id="channel")
    permit = dict(operation_id="upgrade", plan_digest=DIGEST, step_id=STEP, input_digest=DIGEST,
        executor_instance="executor", generation=1, hub_incarnation="hub", environment_execution_id="upgrade",
        environment_config_revision_id="config-upgrade", expected_environment_revision_id="state",
        control_revision=1, authorization_revision=1, predecessor_results_digest=DIGEST, actual_state_digest=DIGEST)
    acceptance = GrantAcceptance(first_accepted_mono_us=100, grant=dict(**clock, grant_id="grant", binding=permit,
        issued_at=100, expires_at=200), first_mapping=dict(**clock, executor_instance="executor",
        hub_incarnation="hub", mapping_id="mapping", sample_nonce="0" * 32, sent_mono_us=0, received_mono_us=100,
        hub_sample_us=100, hub_sample_error_us=1, local_read_error_us=1, relative_rate_ppm=0))
    ledger.accept("upgrade", STEP, acceptance)
    ledger.intent("upgrade", STEP, DIGEST, "grant")

    with (patch.object(remote.RemotePlan, "model_validate_json", side_effect={"old": old, "upgrade": new}.__getitem__),
          patch.object(remote, "Docker", return_value=docker),
          patch.object(remote.closeout_facts, "_filesystem", return_value=(ledger.directory, 1, 4096)),
          patch.object(remote.closeout_facts.closeout_daemons, "verify_running", return_value=1),
          patch.object(remote.closeout_facts, "collect", side_effect=AssertionError("升级不能要求停掉旧服务"))):
        docker.command = lambda *_, **__: b"0003"
        try:
            remote.closeout(ledger, binding, "upgrade", config)
        except remote.RemoteError as error:
            assert str(error) == "remote_actual_state_drift"
        else:
            raise AssertionError("数据库版本变化时不得清理")
        assert ledger.db.execute("SELECT receipt FROM closeouts WHERE operation='upgrade'").fetchone()[0] is None
        assert ledger.db.execute("SELECT closed FROM grants WHERE id='grant'").fetchone()[0] == 1
        docker.command = lambda *_, **__: b"0002"
        receipt = remote.closeout(ledger, binding, "upgrade", config)
        assert receipt.scope == "upgrade_before_runtime" and receipt.retained_state_digest == delivery_digest(baseline)
        assert not receipt.processes_stopped and not receipt.runtime_objects_absent
        assert remote.closeout(ledger, binding, "upgrade", {}) == receipt
        assert ledger.step("upgrade", STEP)["status"] == "unknown"
        assert backend.observe_binding(binding) == baseline.model_copy(update={"environment_revision": 3})
        live["demo-frontend"]["State"]["Running"] = False
        assert backend.observe_binding(binding).unregistered_resources
        assert closeout_matches_results(receipt, {STEP: Obj(status="unknown", grant_id="grant")})
        assert not closeout_matches_results(receipt, {STEP: Obj(status="succeeded")})
        assert not closeout_matches_results(receipt, {"database_migrate": Obj()})


def _seed_artifact_grant_and_intent(ledger, operation_id: str, config_revision_id: str, grant_id: str) -> None:
    clock = dict(time_epoch="epoch", mapping_epoch="mapping", clock_continuity_id="clock", channel_binding_id="channel")
    permit = dict(
        operation_id=operation_id, plan_digest=DIGEST, step_id=STEP, input_digest=DIGEST,
        executor_instance="executor", generation=1, hub_incarnation="hub", environment_execution_id=operation_id,
        environment_config_revision_id=config_revision_id, expected_environment_revision_id="state",
        control_revision=1, authorization_revision=1, predecessor_results_digest=DIGEST, actual_state_digest=DIGEST,
    )
    acceptance = GrantAcceptance(
        first_accepted_mono_us=100,
        grant=dict(**clock, grant_id=grant_id, binding=permit, issued_at=100, expires_at=200),
        first_mapping=dict(
            **clock, executor_instance="executor", hub_incarnation="hub", mapping_id="mapping",
            sample_nonce="0" * 32, sent_mono_us=0, received_mono_us=100, hub_sample_us=100,
            hub_sample_error_us=1, local_read_error_us=1, relative_rate_ppm=0,
        ),
    )
    ledger.accept(operation_id, STEP, acceptance)
    ledger.intent(operation_id, STEP, DIGEST, grant_id)


def check_registry_and_custom_services(ledger):
    """ENV-03 扩展验证：registry 模式、无数据库静态站、自定义服务名与二次首装空环境清理。"""
    spec = Obj(
        ports=(), environment={}, restart="always", volumes=(), configs=None,
        depends_on={}, networks=("application",), entrypoint=None, command=None, user=None,
        working_dir=None, read_only=False, tmpfs=(), mem_limit_bytes=None, cpus_millicores=None,
        pids_limit=None, shm_size_bytes=None, stop_signal=None, stop_grace_period=None,
        dns_opt=(), extra_hosts=(), init=False, ulimits={}, logging=None, healthcheck=None, labels={},
    )
    resources = ResourceVector(disk_bytes=4096)
    config = {
        "docker_socket": "isolated",
        "resources": {
            "mount_root": ledger.directory, "cgroup_path": "demo.slice", "cgroup_parent": "demo.slice",
            "daemon_pid_file": "isolated", "closeout_docker_root": "isolated", "closeout_daemon_unit": "isolated",
        },
    }
    host_config = {
        "RestartPolicy": {"Name": spec.restart}, "Memory": 0, "NanoCpus": 0, "PidsLimit": 0,
        "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}},
    }

    def build_plan(binding, name: str, roles: tuple[str, ...], baseline: EnvironmentState, *,
                   delivery_mode: str = "registry", status: str = "active"):
        plan = Obj(
            binding=binding, expected_state=baseline, expected_state_digest=delivery_digest(baseline),
            executor_instance="executor", generation=1, release_id="release-" + name,
            configuration=Obj(
                resources=resources,
                configuration=Obj(config_revision_id="config-" + name, secret_refs={}),
                secret_digests={},
            ),
            normalized_spec=Obj(
                services=dict.fromkeys(roles, spec),
                networks={"application": Obj(internal=True)},
                configs=None, secret_file_mounts={}, config_file_mounts={},
            ),
            docker_identity_kind="oci_config",
            steps=[Obj(kind=STEP, step_id=STEP, input_digest=DIGEST)],
            step_inputs={
                STEP: {"delivery_mode": delivery_mode, "total_writable_disk_limit_bytes": 4096},
                "service_update": {
                    "expected_loaded_image_ids": dict.fromkeys(roles, DIGEST),
                    "downtime_services": list(roles),
                },
                "health_verify": {"database_revision": None, "database_service": None},
            },
        )
        artifacts = [Obj(role=role, manifest_digest=DIGEST, config_digest=DIGEST) for role in roles]
        ledger.db.execute(
            "INSERT INTO operations VALUES (?, ?, ?, ?, ?)",
            (name, binding.binding_id, DIGEST, name, status),
        )
        return Obj(operation_id=name, plan_digest=DIGEST, plan=plan, manifest=Obj(artifacts=artifacts))

    # 1. registry 模式首次首装 + 二次首装（environment_revision > 0 空环境）清理
    retry_binding = Obj(binding_id="env-retry", installation_id="node", target_id="target", namespace="retry")
    first_try = build_plan(retry_binding, "retry-1", ("site",), EnvironmentState(environment_revision=0), delivery_mode="registry")
    assert archive_closeout_scope(first_try.plan) == "first_install_before_runtime"
    with (patch.object(remote.RemotePlan, "model_validate_json", return_value=first_try),
          patch.object(remote.closeout_facts, "collect", return_value={"containers_empty": True})):
        r1 = remote.closeout(ledger, retry_binding, "retry-1", config)
        assert r1.scope == "first_install_before_runtime" and r1.environment_revision == 1
        assert r1.retained_state_digest is None and r1.runtime_objects_absent and r1.processes_stopped

    second_try = build_plan(retry_binding, "retry-2", ("site",), EnvironmentState(environment_revision=1), delivery_mode="registry")
    assert archive_closeout_scope(second_try.plan) == "first_install_before_runtime"
    with (patch.object(remote.RemotePlan, "model_validate_json", return_value=second_try),
          patch.object(remote.closeout_facts, "collect", return_value={"containers_empty": True})):
        r2 = remote.closeout(ledger, retry_binding, "retry-2", config)
        assert r2.scope == "first_install_before_runtime" and r2.environment_revision == 2
        assert r2.retained_state_digest is None and r2.runtime_objects_absent and r2.processes_stopped
        backend_empty = remote.Backend(ledger, Obj(endpoint="isolated"), Obj(mount=ledger.directory), None)
        assert backend_empty.observe_binding(retry_binding) == EnvironmentState(environment_revision=2)

    # 2. 无数据库静态站（单服务 site，registry 模式）与自定义服务名（gateway + worker，registry 模式）升级前清理
    for label, namespace, roles in (
        ("static", "siteapp", ("site",)),
        ("custom", "customapp", ("gateway", "worker")),
    ):
        binding = Obj(binding_id=f"env-{label}", installation_id="node", target_id="target", namespace=namespace)
        old_op = f"{label}-old"
        upg_op = f"{label}-upg"
        old = build_plan(binding, old_op, roles, EnvironmentState(environment_revision=0), delivery_mode="registry", status="succeeded")
        ledger.db.execute(
            "INSERT INTO steps VALUES (?, 'service_update', ?, 'original', 'succeeded', NULL)",
            (old_op, DIGEST),
        )
        live = {
            f"{namespace}-{role}": {
                "Id": f"{label}-{role}",
                "Image": DIGEST,
                "Config": {"Labels": containers.labels(old, 1)},
                "HostConfig": host_config,
                "State": {"Running": True},
                "NetworkSettings": {"Networks": {f"{namespace}-application": {}}},
            }
            for role in roles
        }

        def _make_read(live_map):
            def _read(method, path):
                assert method == "GET"
                if path.startswith("/images/"):
                    return {"Config": {}}
                assert path.startswith("/containers/json?")
                return [{"Names": [name]} for name in live_map]
            return _read

        docker = Obj(endpoint="isolated", inspect=live.__getitem__, api=_make_read(live))
        backend = remote.Backend(ledger, docker, Obj(mount=ledger.directory), None)
        baseline = backend.observe(old)
        assert baseline.database_revision is None and set(baseline.services) == set(roles)
        ledger.db.execute(
            "INSERT INTO environments(binding, value) VALUES (?, ?)",
            (binding.binding_id, baseline.model_dump_json()),
        )
        upg = build_plan(binding, upg_op, roles, baseline, delivery_mode="registry", status="active")
        assert archive_closeout_scope(upg.plan) == "upgrade_before_runtime"
        grant_id = f"grant-{label}"
        _seed_artifact_grant_and_intent(ledger, upg_op, f"config-{upg_op}", grant_id)

        with (patch.object(remote.RemotePlan, "model_validate_json", side_effect={old_op: old, upg_op: upg}.__getitem__),
              patch.object(remote, "Docker", return_value=docker),
              patch.object(remote.closeout_facts, "_filesystem", return_value=(ledger.directory, 1, 4096)),
              patch.object(remote.closeout_facts.closeout_daemons, "verify_running", return_value=1),
              patch.object(remote.closeout_facts, "collect", side_effect=AssertionError("升级不能要求停掉旧服务"))):
            receipt = remote.closeout(ledger, binding, upg_op, config)
            assert receipt.scope == "upgrade_before_runtime"
            assert receipt.retained_state_digest == delivery_digest(baseline)
            assert receipt.environment_revision == baseline.environment_revision + 1
            assert not receipt.processes_stopped and not receipt.runtime_objects_absent
            assert remote.closeout(ledger, binding, upg_op, {}) == receipt
            assert backend.observe_binding(binding) == baseline.model_copy(
                update={"environment_revision": receipt.environment_revision},
            )
            assert closeout_matches_results(receipt, {STEP: Obj(status="unknown", grant_id=grant_id)})
            first_container = f"{namespace}-{roles[0]}"
            live[first_container]["State"]["Running"] = False
            assert backend.observe_binding(binding).unregistered_resources


if __name__ == "__main__":
    with TemporaryDirectory() as directory, closing(ledger_module.Ledger(Path(directory), "node", initialize=True)) as ledger:
        check(ledger)
    with TemporaryDirectory() as directory, closing(ledger_module.Ledger(Path(directory), "node", initialize=True)) as ledger:
        check_registry_and_custom_services(ledger)
    print("首装和升级的归档中断、registry 模式、无数据库静态站、自定义服务名、二次首装与后续步骤阻断检查通过")
