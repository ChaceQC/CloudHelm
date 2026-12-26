"""给 P4 临时还原库接入一次性 SSH 节点。"""

from contextlib import contextmanager
from datetime import UTC, datetime
import time
from types import SimpleNamespace

from database.uow import UnitOfWork
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.target_build import register_build_binding, resolve_build_runner
from modules.delivery.target_facts import (
    ExecutorReconcileSelection, ExecutorStartup, begin_target_executor_reconciliation,
    collect_target_registration, complete_target_executor_reconciliation, read_target, replace_unplanned_target_executor,
    stopped_binding_operations,
)
from modules.execution.registry import read_runner
from modules.identity.bootstrap import IdentityMaintenance
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p1.identity_requests import RevokeSessionRequest
from scripts.p4_integrated import approve_observed, https, provision, trial_target
from scripts.p4_node_ssh import Node, bundle, ssh, tunnel
from scripts.p4_node_tools import tools_directory
from scripts.p4_permits_fixture import new_session


def node_target():
    # 节点还没装入本轮源码。只取宿主摘要，Runner 和 Remote Agent 启动时再各自核对。
    digest = ssh("tr -d '[:space:]' </etc/machine-id | sha256sum").split()[0]
    return trial_target("linux-host-" + digest, "oci_config")


def wait_observation(delivery, actor, binding, *, after=None):
    for _ in range(40):
        view = delivery.query(actor, binding.project_id, "environment", binding.binding_id)
        if view.observation_status == "current" and (not after or view.observation.observation_id != after):
            print("节点现场", view.observation.generation, view.environment_revision,
                  view.observation.observed_at, datetime.now(UTC), flush=True)
            return view.observation.observation_id
        time.sleep(1)
    raise AssertionError("remote_observation_timeout")


def wait_deployment(delivery, actor, binding, operation, *, until="succeeded"):
    previous = None
    deadline = None
    while deadline is None or time.monotonic() < deadline:
        view = delivery.deployment_by_operation(actor, binding.project_id, operation)
        if deadline is None:
            deadline = time.monotonic() + view.plan.value.max_runtime_seconds
        mark = (view.status, view.cancellation_status, [(s.status, s.reason_code) for s in view.step_progress])
        if mark != previous:
            print(datetime.now(UTC), operation, *mark, flush=True)
            previous = mark
        if until == "migration" and any(s.step_id == "database_migrate" and s.status in ("permit_issued", "running")
                                        for s in view.step_progress):
            return view
        if until == "stopped" and view.cancellation_status == "stopped" and view.recovery_release_ids:
            return view
        if until == "stopped" and view.status == "partially_applied" and view.cancellation_status:
            time.sleep(1)
            continue
        if until == "succeeded" and view.status == "succeeded":
            return view
        assert view.status in ("awaiting_remote_agent", "execution_registered"), view.status
        time.sleep(.2 if until == "migration" and view.step_progress[0].status == "succeeded" else 1)
    raise AssertionError("remote_plan_timeout")


def upgrade(node, delivery, actor, binding, config, releases, maintenance, root):
    approver = new_session(maintenance, root / "approver")
    operation = approve_observed(delivery, approver, binding, config, releases[1].release_id)
    wait_deployment(delivery, actor, binding, operation, until="migration")
    container = binding.namespace + "-migration"
    watch = f"docker ps -q --filter name=^/{container}$ --filter status=running"
    running = ssh(f"for i in $(seq 1 120); do id=$({watch}); if [ -n \"$id\" ]; then echo $id; break; fi; sleep .1; done")
    assert running, "migration_not_observed"
    maintenance.revoke_session(RevokeSessionRequest(session_id=approver.session_id))
    start = time.monotonic()
    print("迁移中撤销审批会话", running, datetime.now(UTC), flush=True)
    assert ssh(watch) == running, "migration_not_running_after_revocation"
    assert not ssh(f"for i in $(seq 1 200); do test -z \"$({watch})\" && break; sleep .1; done; {watch}")
    exited = time.monotonic() - start
    view = wait_deployment(delivery, actor, binding, operation, until="stopped")
    print("撤权到进程停止、Hub 确认（秒）", round(exited, 3), round(time.monotonic() - start, 3), flush=True)
    assert [s.status for s in view.step_progress] == ["succeeded"] * 3 + ["not_started"] * 2
    operation = approve_observed(delivery, actor, binding, config, releases[1].release_id, operation)
    restored = wait_deployment(delivery, actor, binding, operation)
    assert all(step.step_id != "database_migrate" for step in restored.step_progress)
    second = node.run("check")
    wait_observation(delivery, actor, binding)
    final = approve_observed(delivery, actor, binding, config, releases[2].release_id)
    wait_deployment(delivery, actor, binding, final)
    third = node.run("check")
    assert (second["notes"], third["notes"]) == (2, 3)
    assert all(second[key] == third[key] for key in ("postgres", "database_revision", "xmin", "index_oid"))
    return {**third, "operation_id": final}


@contextmanager
def installation(root, address, actor, delivery, engine, release, *, tools, artifacts=None, restore=None,
                 replacement=False):
    project = release.project_id
    target = None
    if release.node_runner_id is not None:
        with UnitOfWork(engine) as uow:
            source = resolve_build_runner(project, connection=uow.connection, platform=release.definition.platform)
            assert source.runner_id == release.node_runner_id and source.archive_store_id == release.archive_store_id
            if artifacts:
                storage = read_runner(uow, source.runner_id).storage
                assert artifacts.endswith(f"/development-storage/{storage.storage_id}/data/archive/artifacts")
            if replacement:
                stopped_binding_operations(uow.connection, source.installation_id)
            else:
                target = read_target(uow.connection, project, source.target_id, source.installation_id)
    target, binding, config = provision(root, engine, delivery, actor, release, target=target or node_target())
    node = Node(target, tools=tools)
    # 临时登记用于创建环境。正式接入时，使用 systemd 进程上报的实例和下一版本。
    archive = bundle(root, target.model_copy(update={"generation": target.generation + 1}), binding, address[1])
    with node.service(archive, artifacts=artifacts, archive_store_id=release.archive_store_id, restore=restore):
        observed = target.model_copy(update=node.startup())
        proof = collect_target_registration(SimpleNamespace(read_registration=lambda: observed))
        with UnitOfWork(engine) as uow:
            replace_unplanned_target_executor(uow, project, target.executor_instance, proof)
            if replacement and release.node_runner_id is not None:
                register_build_binding(uow, project, target_id=target.target_id, installation_id=target.installation_id,
                                       runner_id=release.node_runner_id, archive_store_id=release.archive_store_id)
        yield node, binding, config, observed


def exercise(root, address, actor, delivery, engine, versions, *, tools, artifacts=None, backup=None, replacement=False):
    with installation(root, address, actor, delivery, engine, versions[0], tools=tools, artifacts=artifacts,
                      replacement=replacement) as installed:
        node, binding, config, observed = installed
        project = binding.project_id
        with tunnel(address[0], node.port):
            original = wait_observation(delivery, actor, binding)
        print("已断开本轮跨机通道", datetime.now(UTC), flush=True)
        operation = approve_observed(delivery, actor, binding, config, versions[0].release_id)
        time.sleep(6)
        pending = delivery.deployment_by_operation(actor, project, operation)
        assert all(step.status == "not_started" for step in pending.step_progress)
        with tunnel(address[0], node.port):
            wait_observation(delivery, actor, binding, after=original)
            wait_deployment(delivery, actor, binding, operation)
            initial = node.run("check")
            assert initial["notes"] == 1
            fingerprint = ssh("ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub").split()[1]
            selection = ExecutorReconcileSelection(installation_id=observed.installation_id, generation=observed.generation,
                host_key_sha256=fingerprint, restart_service_if_stopped=True)
            with UnitOfWork(engine) as uow:
                intent, stopped = begin_target_executor_reconciliation(
                    uow.connection, project, observed.target_id, selection)
                assert not stopped
            startup = ExecutorStartup(**node.restart(observed.model_copy(update={"generation": intent.next_generation})))
            with UnitOfWork(engine) as uow:
                completed = complete_target_executor_reconciliation(
                    uow.connection, project, observed.target_id, intent, startup)
            assert completed.generation == observed.generation + 1
            wait_observation(delivery, actor, binding)
            final = upgrade(node, delivery, actor, binding, config, versions, IdentityMaintenance(engine), root)
            assert initial["postgres"] == final["postgres"]
        if backup is not None:
            from scripts.p4_node_recovery import capture
            return capture(backup, node, binding, versions, final, artifacts)


def run_node(root, hub, engine, versions, store):
    delivery = DeliveryApplication(hub.api.normal, hub.api.control,
        enqueue_deployment=engineering_enqueuer(hub.client, "deployment"))
    with https(root, hub.worker, store) as address:
        exercise(root / "node", address, hub.actor, delivery, engine, versions, tools=tools_directory())
    print("跨机验证与临时节点清理完成", datetime.now(UTC), flush=True)
