"""同机多 Remote Agent 宿主容量池扩容与角色权限集成验证。"""

from __future__ import annotations

import ast
import base64
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import insert, select, update
from sqlalchemy.exc import DBAPIError

from database.commands import save_result
from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.bootstrap_hooks import register_all_hooks
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import environment_bindings, environment_configs
from modules.delivery.remote_capacity import target_capacity, target_hard_limits
from modules.delivery.ssh_bootstrap import (
    RemoteBootstrapApplication,
    _render_remote_install_script,
)
from modules.delivery.ssh_transport import HostKeyInfo
from modules.execution.registry import register_pool_in_uow
from modules.execution.tables import resource_pools
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.projects.commands import ProjectApplication
from packages.contracts.common.primitives import Contract, delivery_digest
from packages.contracts.deployments.records import EnvironmentConfigRevision
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.execution.protocol import PoolRegistration
from packages.contracts.execution.resources import HostResourcePool, ResourceVector
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.nodes.remote_bootstrap import (
    RemoteBootstrapRequest,
    SshInstallCheck,
    SshSystemProbe,
)
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from tests.fixtures.hub import isolated_hub, services

register_all_hooks()

METHOD = "ssh-host-pool-capacity-r1"
FAKE_CA_PEM = "-----BEGIN CERTIFICATE-----\nMIIBtestcertificate\n-----END CERTIFICATE-----\n"
FAKE_HOST_FP = "SHA256:" + "A" * 43
AGENT_QUOTA = ResourceVector(
    memory_mib=2048,
    cpu_millicores=2000,
    disk_bytes=8 * 1024**3,
    pids=512,
    heavy_slots=0,
    preview_slots=0,
)
HOST_MEASURED_FIRST = ResourceVector(
    memory_mib=40 * 1024,
    cpu_millicores=6000,
    disk_bytes=100 * 1024**3,
    pids=4096,
    heavy_slots=0,
    preview_slots=0,
)
HOST_MEASURED_SECOND = ResourceVector(
    memory_mib=42 * 1024,
    cpu_millicores=6000,
    disk_bytes=92 * 1024**3,
    pids=4096,
    heavy_slots=0,
    preview_slots=0,
)


class _SeedConfigCommand(Contract):
    tag: str


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _create_project(hub, project_id: str, name: str) -> None:
    res = ProjectApplication(hub.api.normal).create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=project_id, name=name),
        idempotency_key=f"create-project-{project_id}",
    )
    _require(res.status_code == 201 and res.body.outcome == "created", f"创建项目失败：{project_id} -> {res}")


def _read_pool_registration(connection, physical_host_id: str) -> PoolRegistration:
    raw = connection.scalar(
        select(resource_pools.c.registration_json).where(
            resource_pools.c.physical_host_id == physical_host_id,
        )
    )
    _require(raw is not None, f"未找到物理机资源池：{physical_host_id}")
    return PoolRegistration.model_validate(raw)


def _bootstrap_request(target_id: str, resources: ResourceVector = AGENT_QUOTA) -> RemoteBootstrapRequest:
    return RemoteBootstrapRequest(
        target_id=target_id,
        host="203.0.113.10",
        port=22,
        username="root",
        auth_mode="password",
        password=SecretStr("fixture-ssh-password"),
        expected_host_key_sha256=FAKE_HOST_FP,
        connection_mode="direct_https",
        hub_remote_url="https://hub.example.invalid:19443",
        hub_ca_pem=FAKE_CA_PEM,
        storage_mode="loopback_ext4",
        resources=resources,
    )


def _run_ssh_bootstrap(
    hub,
    *,
    project_id: str,
    target_id: str,
    physical_host_id: str,
    executor_instance: str,
    host_capacity: ResourceVector | None,
    resources: ResourceVector = AGENT_QUOTA,
):
    observed = {
        "physical_host_id": physical_host_id,
        "executor_instance": executor_instance,
        "docker_identity_kind": "oci_config",
        "slice_unit": f"cloudhelm-remote-{target_id}.slice",
        "docker_unit": f"cloudhelm-remote-docker-{target_id}.service",
        "service_unit": f"cloudhelm-remote-agent-{target_id}.service",
        "steps": [
            {"step": "bounded_storage", "status": "ok", "detail": "fixture"},
            {"step": "agent_service_running", "status": "ok", "detail": executor_instance},
        ],
    }
    if host_capacity is not None:
        observed["host_capacity"] = host_capacity.model_dump(mode="json")

    class _FakeSshSession:
        def __init__(self, **_kwargs) -> None:
            self.username = "root"

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def upload_file(self, _local_path, _remote_path, *, timeout: int = 120) -> None:
            return None

        def run_bash(self, _script: str, **_kwargs):
            return subprocess.CompletedProcess(
                args=["ssh"],
                returncode=0,
                stdout=json.dumps(observed) + "\n",
                stderr="",
            )

    fake_host_key = HostKeyInfo(
        host="203.0.113.10",
        port=22,
        key_type="ssh-ed25519",
        sha256_fingerprint=FAKE_HOST_FP,
        known_hosts_line="203.0.113.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFixtureKey",
    )
    fake_probe = SshSystemProbe(
        os_pretty_name="Ubuntu 24.04 LTS",
        arch="x86_64",
        cgroup_v2=True,
        systemd_active=True,
        dockerd_present=True,
        iptables_present=True,
        python3_present=True,
        uv_present=True,
        privilege_mode="root",
        free_disk_bytes=100 * 1024**3,
        checks=(SshInstallCheck(key="privilege", passed=True, detail="ok"),),
    )
    fake_bundle = SimpleNamespace(archive_path=Path("/tmp/fake-remote-bundle.tar.gz"))

    app = RemoteBootstrapApplication(hub.api.normal, hub.api.control)
    with ExitStack() as stack:
        stack.enter_context(patch("modules.delivery.ssh_bootstrap.probe_host_key", return_value=fake_host_key))
        stack.enter_context(patch("modules.delivery.ssh_bootstrap.SshSession", _FakeSshSession))
        stack.enter_context(patch("modules.delivery.ssh_bootstrap.probe_installation", return_value=fake_probe))
        stack.enter_context(patch("modules.delivery.ssh_bootstrap.build_remote_agent_bundle", return_value=fake_bundle))
        stack.enter_context(
            patch("modules.delivery.ssh_bootstrap.TunnelLogin.prepare", return_value="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFixtureTunnel")
        )
        return app.bootstrap(hub.actor, project_id, _bootstrap_request(target_id, resources=resources))


def _occupy_environment(
    hub,
    *,
    project_id: str,
    environment_id: str,
    target_id: str,
    installation_id: str,
    resources: ResourceVector,
) -> str:
    delivery = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=None)
    env_res = delivery.command(
        hub.actor,
        project_id,
        CreateEnvironmentRequest(
            environment_id=environment_id,
            target_id=target_id,
            installation_id=installation_id,
        ),
        idempotency_key=f"env-{project_id}-{environment_id}",
    )
    _require(env_res.status_code == 201 and env_res.body.object_id is not None, f"创建环境失败：{env_res}")
    binding_id = env_res.body.object_id

    config_revision_id = f"cfg-{uuid4().hex[:16]}"
    config_obj = EnvironmentConfigRevision(
        binding_id=binding_id,
        revision=1,
        configuration=ComposeEnvironmentConfig(config_revision_id=config_revision_id),
        parameter_contract_digest="sha256:" + "0" * 64,
        resources=resources,
    )
    with UnitOfWork(hub.api.normal) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        decision = authorize_current(uow, hub.actor, resource, "project.manage")
        intent = CommandIntent(
            request_schema_revision="seed-env-config-r1",
            caller=hub.actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action="project.manage",
            expected_resource_revision=0,
        )
        body = _SeedConfigCommand(tag=config_revision_id)
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=f"seed-cfg-{config_revision_id}",
            request_digest=request_digest(intent, body),
        )
        save_result(uow.connection, envelope, body, status_code=201, authorization=decision.envelope)
        uow.connection.execute(insert(environment_configs).values(
            config_revision_id=config_revision_id,
            project_id=project_id,
            digest=delivery_digest(config_obj),
            value_json=config_obj.model_dump(mode="json"),
            command_id=envelope.command_id,
            authorization_decision_id=decision.envelope.decision_id,
        ))
        uow.connection.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == binding_id,
        ).values(
            config_revision=1,
            adopted_config_revision_id=config_revision_id,
            confirmed_config_revision_id=config_revision_id,
            confirmed_state_source="deployment",
        ))
    return binding_id


def _verify_remote_script_host_capacity_snippet() -> dict[str, int]:
    payload = {
        "slug": "probe-host-cap",
        "target_id": "target-script",
        "installation_id": "inst-script",
        "platform": "linux/amd64",
        "hub_url": "https://hub.example.invalid:19443",
        "hub_ca_pem": FAKE_CA_PEM,
        "remote_token": "chra1_testtoken",
        "remote_bundle_path": "/tmp/fake.tar.gz",
        "use_uv": True,
        "storage_mode": "loopback_ext4",
        "existing_mount_root": None,
        "resources": AGENT_QUOTA.model_dump(mode="json"),
        "supported_steps": ["artifact_prepare"],
        "ssh_username": "root",
        "tunnel_authorized_key": None,
        "tunnel_probe": None,
        "reverse_tunnel_remote_port": 19443,
    }
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    rendered = _render_remote_install_script(encoded)
    marker_start = "<<'PYINSTALL'\n"
    marker_end = "\nPYINSTALL"
    start_idx = rendered.index(marker_start) + len(marker_start)
    end_idx = rendered.rindex(marker_end)
    python_source = rendered[start_idx:end_idx]
    ast.parse(python_source, filename="remote_install_script.py")
    _require('"host_capacity": host_capacity' in python_source, "远端安装脚本未输出 host_capacity 字段")

    section_marker = "# 9. Collect physical host allocatable hardware capacity (stdlib only)"
    print_marker = "\nprint(json.dumps({"
    snippet_start = python_source.index(section_marker)
    snippet_end = python_source.index(print_marker, snippet_start)
    snippet = python_source[snippet_start:snippet_end]

    with tempfile.TemporaryDirectory(prefix="ch-host-cap-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        mount_root = tmp_path / "mnt"
        mount_root.mkdir()
        disk_img = tmp_path / "disk.img"
        disk_img.write_bytes(b"\x00" * 65536)
        namespace = {
            "cfg": payload,
            "os": os,
            "pathlib": Path.__module__ and __import__("pathlib"),
            "mount_root": mount_root,
            "disk_img": disk_img,
            "created_loop_disk": True,
        }
        exec(compile(snippet, "host_capacity_snippet.py", "exec"), namespace)
        measured = ResourceVector.model_validate(namespace["host_capacity"])
        _require(measured.cpu_millicores >= AGENT_QUOTA.cpu_millicores, f"CPU 实测低于配额：{measured}")
        _require(measured.memory_mib >= AGENT_QUOTA.memory_mib, f"内存实测低于配额：{measured}")
        _require(measured.disk_bytes >= AGENT_QUOTA.disk_bytes, f"磁盘实测低于配额：{measured}")
        _require(measured.pids >= AGENT_QUOTA.pids, f"PIDs 实测低于配额：{measured}")
        _require(measured.heavy_slots == 0 and measured.preview_slots == 0, f"槽位应为 0：{measured}")
        return measured.model_dump(mode="json")


def _verify_measured_same_host_expansion(hub) -> dict[str, object]:
    host_id = "linux-host-" + "a" * 64
    res1 = _run_ssh_bootstrap(
        hub,
        project_id="proj-alpha",
        target_id="target-alpha-measured",
        physical_host_id=host_id,
        executor_instance="remote-exec-a1",
        host_capacity=HOST_MEASURED_FIRST,
    )
    with UnitOfWork(hub.api.normal) as uow:
        reg1 = _read_pool_registration(uow.connection, host_id)
    _require(reg1.pool.capacity_revision == 1, f"首次接入 revision 应为 1：{reg1.pool.capacity_revision}")
    _require(reg1.pool.configured_budget == HOST_MEASURED_FIRST, f"首次预算不符：{reg1.pool.configured_budget}")
    _require(
        reg1.pool.measured_allocatable_capacity == HOST_MEASURED_FIRST,
        f"首次实测容量不符：{reg1.pool.measured_allocatable_capacity}",
    )
    _require(reg1.pool.executor_instance_ids == ("remote-exec-a1",), f"首次实例列表不符：{reg1.pool.executor_instance_ids}")
    expected_limits_ref = f"ssh-limits-{res1.installation_id}"
    _require(reg1.pool.group_limits_evidence_ref == expected_limits_ref, "首次 group_limits_evidence_ref 不符")

    # 同物理机第二次接入：内存略增、磁盘略减，验证逐维 vector_max 只扩不缩并保留旧 group_limits_evidence_ref
    res2 = _run_ssh_bootstrap(
        hub,
        project_id="proj-beta",
        target_id="target-beta-measured",
        physical_host_id=host_id,
        executor_instance="remote-exec-a2",
        host_capacity=HOST_MEASURED_SECOND,
    )
    expected_expanded = ResourceVector(
        memory_mib=42 * 1024,
        cpu_millicores=6000,
        disk_bytes=100 * 1024**3,
        pids=4096,
        heavy_slots=0,
        preview_slots=0,
    )
    with UnitOfWork(hub.api.normal) as uow:
        reg2 = _read_pool_registration(uow.connection, host_id)
    _require(reg2.pool.capacity_revision == 2, f"第二次接入 revision 应为 2：{reg2.pool.capacity_revision}")
    _require(reg2.pool.configured_budget == expected_expanded, f"扩容后预算不符：{reg2.pool.configured_budget}")
    _require(
        reg2.pool.measured_allocatable_capacity == expected_expanded,
        f"扩容后实测容量不符：{reg2.pool.measured_allocatable_capacity}",
    )
    _require(
        reg2.pool.executor_instance_ids == ("remote-exec-a1", "remote-exec-a2"),
        f"合并后的实例列表不符：{reg2.pool.executor_instance_ids}",
    )
    _require(
        reg2.pool.group_limits_evidence_ref == expected_limits_ref,
        f"必须保留旧 group_limits_evidence_ref：{reg2.pool.group_limits_evidence_ref}",
    )
    _require(
        reg2.pool.unknown_occupancy_upper_bound == ResourceVector(),
        f"必须保留旧 unknown_occupancy_upper_bound：{reg2.pool.unknown_occupancy_upper_bound}",
    )

    # 幂等重放：相同 executor 且无容量增长时，不递增 capacity_revision
    with UnitOfWork(hub.api.normal) as uow:
        register_pool_in_uow(
            uow,
            PoolRegistration(
                pool=HostResourcePool(
                    host_resource_pool_id=f"pool-{host_id}",
                    physical_host_id=host_id,
                    executor_instance_ids=("remote-exec-a2",),
                    capacity_revision=1,
                    configured_budget=HOST_MEASURED_FIRST,
                    measured_allocatable_capacity=HOST_MEASURED_FIRST,
                    unknown_occupancy_upper_bound=ResourceVector(),
                    host_identity_evidence_ref="ssh-host-replay",
                    capacity_evidence_ref="ssh-capacity-replay",
                    group_limits_evidence_ref="ssh-limits-replay",
                ),
                hub_incarnation=reg2.hub_incarnation,
                resource_generation=1,
            ),
            allow_api_bootstrap=True,
            ignore_existing_host=True,
            expand_existing_ssh_pool=True,
            agent_capacity=AGENT_QUOTA,
            has_measured_host_capacity=True,
        )
        reg_replay = _read_pool_registration(uow.connection, host_id)
    _require(reg_replay == reg2, "无变更重放不应修改资源池或递增 capacity_revision")

    # 第一个环境占用 2核/2GiB/8GiB/512 后，第二个环境 target_capacity 仍有完整配额余量
    _occupy_environment(
        hub,
        project_id="proj-alpha",
        environment_id="prod",
        target_id=res1.target_id,
        installation_id=res1.installation_id,
        resources=AGENT_QUOTA,
    )
    with UnitOfWork(hub.api.normal) as uow:
        local2, available2 = target_capacity(uow.connection, res2.registration)
        legacy_target1 = res1.registration.model_copy(update={"hard_limits": None})
        legacy_hard_limits = target_hard_limits(uow.connection, legacy_target1)
    _require(local2 == ResourceVector(), f"第二个环境尚未部署，local 应为空：{local2}")
    _require(available2 == AGENT_QUOTA, f"第一个环境占用后，第二个环境余量不应归零：{available2}")
    _require(
        legacy_hard_limits == AGENT_QUOTA,
        f"保留旧 group_limits_evidence_ref 后，早期无 hard_limits 目标应仍识别硬上限：{legacy_hard_limits}",
    )
    return {
        "capacity_revision": reg2.pool.capacity_revision,
        "executors": list(reg2.pool.executor_instance_ids),
        "second_env_available": available2.model_dump(mode="json"),
    }


def _verify_fallback_same_host_expansion(hub) -> dict[str, object]:
    host_id = "linux-host-" + "b" * 64
    res1 = _run_ssh_bootstrap(
        hub,
        project_id="proj-alpha",
        target_id="target-alpha-fallback",
        physical_host_id=host_id,
        executor_instance="remote-exec-b1",
        host_capacity=None,
    )
    res2 = _run_ssh_bootstrap(
        hub,
        project_id="proj-beta",
        target_id="target-beta-fallback",
        physical_host_id=host_id,
        executor_instance="remote-exec-b2",
        host_capacity=None,
    )
    expected_sum = ResourceVector(
        memory_mib=4096,
        cpu_millicores=4000,
        disk_bytes=16 * 1024**3,
        pids=1024,
        heavy_slots=0,
        preview_slots=0,
    )
    with UnitOfWork(hub.api.normal) as uow:
        reg2 = _read_pool_registration(uow.connection, host_id)
    _require(reg2.pool.capacity_revision == 2, f"兜底扩容 revision 应为 2：{reg2.pool.capacity_revision}")
    _require(reg2.pool.configured_budget == expected_sum, f"兜底扩容预算应累加为 2 倍：{reg2.pool.configured_budget}")
    _require(
        reg2.pool.measured_allocatable_capacity == expected_sum,
        f"兜底扩容实测值应累加为 2 倍：{reg2.pool.measured_allocatable_capacity}",
    )
    _require(reg2.pool.executor_instance_ids == ("remote-exec-b1", "remote-exec-b2"), "兜底合并实例列表不符")
    _require(
        reg2.pool.group_limits_evidence_ref == f"ssh-limits-{res1.installation_id}",
        "兜底扩容必须保留旧 group_limits_evidence_ref",
    )

    _occupy_environment(
        hub,
        project_id="proj-alpha",
        environment_id="staging",
        target_id=res1.target_id,
        installation_id=res1.installation_id,
        resources=AGENT_QUOTA,
    )
    with UnitOfWork(hub.api.normal) as uow:
        _, available2 = target_capacity(uow.connection, res2.registration)
    _require(available2 == AGENT_QUOTA, f"兜底模式下第二个环境余量应完整保留：{available2}")

    # 验证无测量字段模式下重复 executor 不重复叠加，且新增带槽位 executor 时 heavy_slots/preview_slots 封顶为 1
    with UnitOfWork(hub.api.normal) as uow:
        register_pool_in_uow(
            uow,
            PoolRegistration(
                pool=HostResourcePool(
                    host_resource_pool_id=f"pool-{host_id}",
                    physical_host_id=host_id,
                    executor_instance_ids=("remote-exec-b2",),
                    capacity_revision=1,
                    configured_budget=AGENT_QUOTA,
                    measured_allocatable_capacity=AGENT_QUOTA,
                    unknown_occupancy_upper_bound=ResourceVector(),
                    host_identity_evidence_ref="ssh-host-dup",
                    capacity_evidence_ref="ssh-capacity-dup",
                    group_limits_evidence_ref="ssh-limits-dup",
                ),
                hub_incarnation=reg2.hub_incarnation,
                resource_generation=1,
            ),
            allow_api_bootstrap=True,
            ignore_existing_host=True,
            expand_existing_ssh_pool=True,
            agent_capacity=AGENT_QUOTA,
            has_measured_host_capacity=False,
        )
        reg_dup = _read_pool_registration(uow.connection, host_id)
    _require(reg_dup == reg2, "无测量模式重复同一 executor 不应重复累加容量")

    slot_quota = AGENT_QUOTA.model_copy(update={"heavy_slots": 1, "preview_slots": 1})
    with UnitOfWork(hub.api.normal) as uow:
        for idx in ("b3", "b4"):
            register_pool_in_uow(
                uow,
                PoolRegistration(
                    pool=HostResourcePool(
                        host_resource_pool_id=f"pool-{host_id}",
                        physical_host_id=host_id,
                        executor_instance_ids=(f"remote-exec-{idx}",),
                        capacity_revision=1,
                        configured_budget=slot_quota,
                        measured_allocatable_capacity=slot_quota,
                        unknown_occupancy_upper_bound=ResourceVector(),
                        host_identity_evidence_ref=f"ssh-host-{idx}",
                        capacity_evidence_ref=f"ssh-capacity-{idx}",
                        group_limits_evidence_ref=f"ssh-limits-{idx}",
                    ),
                    hub_incarnation=reg2.hub_incarnation,
                    resource_generation=1,
                ),
                allow_api_bootstrap=True,
                ignore_existing_host=True,
                expand_existing_ssh_pool=True,
                agent_capacity=slot_quota,
                has_measured_host_capacity=False,
            )
        reg_slots = _read_pool_registration(uow.connection, host_id)
    _require(
        reg_slots.pool.configured_budget.heavy_slots == 1 and reg_slots.pool.configured_budget.preview_slots == 1,
        f"槽位累加必须封顶为 1：{reg_slots.pool.configured_budget}",
    )
    _require(reg_slots.pool.capacity_revision == 4, f"再追加两个实例后 revision 应为 4：{reg_slots.pool.capacity_revision}")
    return {
        "capacity_revision_after_two": reg2.pool.capacity_revision,
        "second_env_available": available2.model_dump(mode="json"),
        "capped_slots": {
            "heavy_slots": reg_slots.pool.configured_budget.heavy_slots,
            "preview_slots": reg_slots.pool.configured_budget.preview_slots,
        },
    }


def _verify_manual_pool_not_overwritten(fixture, hub) -> dict[str, object]:
    host_id = "linux-host-" + "c" * 64
    manual_budget = ResourceVector(
        memory_mib=16 * 1024,
        cpu_millicores=8000,
        disk_bytes=64 * 1024**3,
        pids=2048,
        heavy_slots=1,
        preview_slots=1,
    )
    manual_reg = PoolRegistration(
        pool=HostResourcePool(
            host_resource_pool_id="runner-pool-manual-c",
            physical_host_id=host_id,
            executor_instance_ids=("runner-manual-c1",),
            capacity_revision=3,
            configured_budget=manual_budget,
            measured_allocatable_capacity=manual_budget,
            unknown_occupancy_upper_bound=ResourceVector(memory_mib=256),
            host_identity_evidence_ref="manual-host-c",
            capacity_evidence_ref="manual-capacity-c",
            group_limits_evidence_ref="manual-limits-c",
        ),
        hub_incarnation=fixture.baseline.installation_id,
        resource_generation=1,
    )
    maint = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        with UnitOfWork(maint) as uow:
            register_pool_in_uow(uow, manual_reg)
    finally:
        maint.dispose()

    # 1. 通过 SSH 自举接入（ignore_existing_host=True, expand_existing_ssh_pool=True）：跳过不覆写手工池
    _run_ssh_bootstrap(
        hub,
        project_id="proj-alpha",
        target_id="target-alpha-on-manual",
        physical_host_id=host_id,
        executor_instance="remote-exec-c1",
        host_capacity=HOST_MEASURED_SECOND,
    )
    with UnitOfWork(hub.api.normal) as uow:
        after_bootstrap = _read_pool_registration(uow.connection, host_id)
    _require(after_bootstrap == manual_reg, f"非 SSH 手工注册池不得被 SSH 自举覆写：{after_bootstrap}")

    # 2. ignore_existing_host=False 且 expand_existing_ssh_pool=True 碰到非 SSH 手工池时应按冲突拒绝
    rejected = False
    with UnitOfWork(hub.api.normal) as uow:
        try:
            register_pool_in_uow(
                uow,
                PoolRegistration(
                    pool=HostResourcePool(
                        host_resource_pool_id=f"pool-{host_id}",
                        physical_host_id=host_id,
                        executor_instance_ids=("remote-exec-c2",),
                        capacity_revision=1,
                        configured_budget=HOST_MEASURED_SECOND,
                        measured_allocatable_capacity=HOST_MEASURED_SECOND,
                        unknown_occupancy_upper_bound=ResourceVector(),
                        host_identity_evidence_ref="ssh-host-c2",
                        capacity_evidence_ref="ssh-capacity-c2",
                        group_limits_evidence_ref="ssh-limits-c2",
                    ),
                    hub_incarnation=fixture.baseline.installation_id,
                    resource_generation=1,
                ),
                allow_api_bootstrap=True,
                ignore_existing_host=False,
                expand_existing_ssh_pool=True,
                agent_capacity=AGENT_QUOTA,
                has_measured_host_capacity=True,
            )
        except ValueError as error:
            rejected = str(error) == "physical_host_pool_already_registered"
    _require(rejected, "ignore_existing_host=False 遇到非 SSH 池应抛出 physical_host_pool_already_registered")
    return {
        "manual_pool_id": after_bootstrap.pool.host_resource_pool_id,
        "manual_pool_preserved": True,
        "conflict_rejected_when_not_ignored": rejected,
    }


def _verify_worker_cannot_update_registration_json(hub) -> bool:
    with UnitOfWork(hub.worker.normal) as uow:
        try:
            with uow.connection.begin_nested():
                uow.connection.exec_driver_sql(
                    "UPDATE cloudhelm.resource_pools SET registration_json = registration_json WHERE false"
                )
        except DBAPIError as failure:
            _require(
                getattr(failure.orig, "sqlstate", None) == "42501",
                f"worker 更新 registration_json 应返回 42501，实际：{getattr(failure.orig, 'sqlstate', None)}",
            )
            return True
        raise AssertionError("worker 角色不应被授予 resource_pools.registration_json 的 UPDATE 权限")


def main() -> int:
    started_at = datetime.now(timezone.utc).isoformat()
    print(json.dumps({"status": "running", "method": METHOD, "started_at": started_at}), flush=True)
    script_host_capacity = _verify_remote_script_host_capacity_snippet()
    with isolated_hub() as (fixture, session_id), services(fixture, session_id) as hub:
        _create_project(hub, "proj-alpha", "项目 Alpha")
        _create_project(hub, "proj-beta", "项目 Beta")
        measured = _verify_measured_same_host_expansion(hub)
        fallback = _verify_fallback_same_host_expansion(hub)
        manual = _verify_manual_pool_not_overwritten(fixture, hub)
        worker_denied = _verify_worker_cannot_update_registration_json(hub)

    print(
        json.dumps(
            {
                "status": "passed",
                "method": METHOD,
                "started_at": started_at,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "script_host_capacity": script_host_capacity,
                "measured_same_host": measured,
                "fallback_same_host": fallback,
                "manual_pool": manual,
                "worker_registration_update_denied": worker_denied,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
