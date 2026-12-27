"""持久队列与非 HTTP Worker 编排端到端集成测试。

覆盖三组验证：
1. 组 1（Compose 契约与编译）：queue 持久化卷与 healthcheck 校验、worker 非 HTTP 探针与
   stop_grace_period 校验、默认宽限期补齐、以及旧 Compose 向后兼容性。
2. 组 2（步骤规划与摘要）：heartbeat/exec 非 HTTP 探针生成、service_update 排空编排字段、
   drain_timeout_seconds 触发 service_config_digest 变化、停机先停 worker 后停 queue、
   以及多 Worker 排空总时长超出 STEP_LIMITS 上限拦截。
3. 组 3（真实 Docker + Remote Agent Backend 端到端实测）：真实 Redis 持久队列（命名卷 +
   healthcheck）与非 HTTP Python Worker（心跳文件 + drain_command + SIGTERM 在途排空落盘）
   完成首装、心跳失效探测、平滑升级零重叠交接，以及卡死 Worker 触发 fail_on_drain_timeout
   返回 failed_known（remote_worker_drain_timeout）且不启动新容器，测试后零残留。
"""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from uuid import uuid4

from modules.common.errors import TaskBoundaryError
from modules.compose.compose import ComposeParseError, bind_environment_config, parse_release_source
from modules.compose.compose_compiler import compile_source_compose_to_release
from modules.compose.step_planning import plan_steps, service_config_digest
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef, InputSet, input_set_digest
from packages.contracts.deployments.records import (
    COMPOSE_ARCHIVE_VARIANT,
    DeploymentApproval,
    DeploymentPlan,
    EnvironmentBinding,
    EnvironmentConfigRevision,
    EnvironmentState,
    ReleaseManifest,
    TargetRegistration,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.nodes.remote_channel import RemotePlan
from packages.contracts.projects.descriptor import (
    ProjectAcceptanceConfig,
    ProjectPreviewConfig,
    ProjectServiceSpec,
)
from packages.contracts.releases.build_records import BuildArtifactRecord, compute_variant_digest
from packages.contracts.releases.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.releases.compose import (
    COMPOSE_CONTRACT,
    ComposeEnvironmentConfig,
    ComposeWorkloadSpec,
)

remote_backend = import_module("services.remote-agent.backend")
remote_docker = import_module("services.remote-agent.docker_io")
remote_ledger = import_module("services.remote-agent.ledger")
remote_containers = import_module("services.remote-agent.containers")

_IMG_QUEUE = "cloudhelm-broker@sha256:" + "1" * 64
_IMG_WORKER = "cloudhelm-worker@sha256:" + "2" * 64
_IMG_WORKER_V2 = "cloudhelm-worker@sha256:" + "3" * 64
_IMG_WEB = "cloudhelm-web@sha256:" + "4" * 64


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _ref(kind: str, object_id: str) -> EngineeringRef:
    return EngineeringRef(
        kind=kind,
        object_id=object_id,
        revision="1",
        authority="tests",
        digest=_sha(f"{kind}:{object_id}".encode("utf-8")),
        digest_algorithm="sha256",
    )


def _assert_parse_error(source_text: str, expected_code: str) -> None:
    try:
        parse_release_source(source_text)
    except ComposeParseError as error:
        assert error.code == expected_code, f"期望 {expected_code}，实际 {error.code} ({error})"
        return
    raise AssertionError(f"期望抛出 ComposeParseError({expected_code})，但解析意外通过")


def _worker_compose_yaml(
    *,
    queue_name: str = "broker",
    worker_name: str = "worker",
    queue_image: str = _IMG_QUEUE,
    worker_image: str = _IMG_WORKER,
    include_queue_volume: bool = True,
    queue_volume_ro: bool = False,
    include_queue_hc: bool = True,
    queue_hc_disable: bool = False,
    queue_stop_grace: str | None = None,
    worker_readiness_cmd: list[str] | None = None,
    worker_heartbeat_file: str | None = "/tmp/worker.heartbeat",
    worker_heartbeat_max_age: int = 15,
    worker_hc: bool = False,
    worker_drain_cmd: list[str] | None = None,
    worker_drain_timeout: int = 20,
    worker_stop_grace: str | None = None,
    worker_fail_on_timeout: bool = False,
    worker_depends_on_queue: bool = True,
    worker_env: dict[str, str] | None = None,
    worker_command: list[str] | None = None,
    worker_script: str | None = None,
    include_state_volume: bool = False,
) -> str:
    volumes: dict[str, dict] = {}
    if include_queue_volume:
        volumes["queue_data"] = {"driver": "local"}
    if include_state_volume:
        volumes["worker_state"] = {"driver": "local"}

    queue_svc: dict = {
        "image": queue_image,
        "networks": ["application"],
        "restart": "unless-stopped",
        "command": ["redis-server", "--appendonly", "yes", "--dir", "/data"],
    }
    if include_queue_volume:
        queue_svc["volumes"] = [{
            "type": "volume",
            "source": "queue_data",
            "target": "/data",
            "read_only": queue_volume_ro,
        }]
    if include_queue_hc:
        queue_svc["healthcheck"] = {
            "test": ["CMD", "redis-cli", "ping"],
            "interval": "2s",
            "timeout": "2s",
            "retries": 10,
            "start_period": "1s",
            "disable": queue_hc_disable,
        }
    if queue_stop_grace is not None:
        queue_svc["stop_grace_period"] = queue_stop_grace

    worker_svc: dict = {
        "image": worker_image,
        "networks": ["application"],
        "restart": "unless-stopped",
        "environment": worker_env or {"WORKER_VERSION": "v1"},
    }
    if worker_command is not None:
        worker_svc["command"] = worker_command
    if include_state_volume:
        worker_svc["volumes"] = [{
            "type": "volume",
            "source": "worker_state",
            "target": "/state",
            "read_only": False,
        }]
    if worker_script is not None:
        worker_svc["configs"] = [{
            "source": "worker_script",
            "target": "/app/worker.py",
            "mode": "0444",
        }]
    if worker_depends_on_queue:
        worker_svc["depends_on"] = {
            queue_name: {"condition": "service_healthy" if (include_queue_hc and not queue_hc_disable) else "service_started"},
        }
    if worker_hc:
        worker_svc["healthcheck"] = {
            "test": ["CMD", "test", "-f", "/tmp/worker.ready"],
            "interval": "2s",
            "timeout": "2s",
            "retries": 3,
        }
    if worker_stop_grace is not None:
        worker_svc["stop_grace_period"] = worker_stop_grace

    worker_wl: dict = {
        "kind": "worker",
        "drain_timeout_seconds": worker_drain_timeout,
        "handover_mode": "stop_before_start",
        "fail_on_drain_timeout": worker_fail_on_timeout,
    }
    if worker_readiness_cmd is not None:
        worker_wl["readiness_command"] = worker_readiness_cmd
    if worker_heartbeat_file is not None:
        worker_wl["heartbeat_file"] = worker_heartbeat_file
        worker_wl["heartbeat_max_age_seconds"] = worker_heartbeat_max_age
    if worker_drain_cmd is not None:
        worker_wl["drain_command"] = worker_drain_cmd

    doc: dict = {
        "name": "queue-worker-app",
        "services": {
            queue_name: queue_svc,
            worker_name: worker_svc,
        },
        "networks": {"application": {"driver": "bridge", "egress": "restricted"}},
        "volumes": volumes,
        "x-cloudhelm": {
            "contract": COMPOSE_CONTRACT,
            "workloads": {
                queue_name: {"kind": "queue"},
                worker_name: worker_wl,
            },
        },
    }
    if worker_script is not None:
        doc["configs"] = {"worker_script": {"content": worker_script}}
    return json.dumps(doc, ensure_ascii=False, indent=2)


def _check_group1_compose_and_contracts() -> dict[str, object]:
    """组 1：Compose 契约与编译校验。"""
    # 1. queue 缺持久化卷或仅挂只读卷 -> compose_queue_persistence_required
    _assert_parse_error(_worker_compose_yaml(include_queue_volume=False), "compose_queue_persistence_required")
    _assert_parse_error(_worker_compose_yaml(queue_volume_ro=True), "compose_queue_persistence_required")

    # 2. queue 缺 healthcheck 或禁用 healthcheck -> compose_queue_healthcheck_required
    _assert_parse_error(
        _worker_compose_yaml(include_queue_hc=False, worker_depends_on_queue=False),
        "compose_queue_healthcheck_required",
    )
    _assert_parse_error(
        _worker_compose_yaml(queue_hc_disable=True, worker_depends_on_queue=False),
        "compose_queue_healthcheck_required",
    )

    # 3. worker 缺非 HTTP 探针 -> compose_worker_readiness_required
    _assert_parse_error(
        _worker_compose_yaml(worker_heartbeat_file=None, worker_readiness_cmd=None, worker_hc=False),
        "compose_worker_readiness_required",
    )

    # 4. stop_grace_period < drain_timeout_seconds -> compose_worker_stop_grace_too_short
    _assert_parse_error(
        _worker_compose_yaml(worker_drain_timeout=30, worker_stop_grace="15s"),
        "compose_worker_stop_grace_too_short",
    )

    # 5. workloads 引用未知服务 -> compose_workload_service_not_found
    bad_unknown_svc = json.loads(_worker_compose_yaml())
    bad_unknown_svc["x-cloudhelm"]["workloads"]["ghost"] = {"kind": "http"}
    _assert_parse_error(json.dumps(bad_unknown_svc), "compose_workload_service_not_found")

    # 6. 非法 heartbeat_file 路径与非法数值被模型/解析拦截
    for bad_path in ("relative/hb", "/../etc/passwd", "/var/run/docker.sock", "/run/cloudhelm-secrets/a"):
        try:
            ComposeWorkloadSpec(kind="worker", heartbeat_file=bad_path)
            raise AssertionError(f"非法心跳路径未拦截: {bad_path}")
        except ValueError:
            pass
    for bad_kwargs in (
        {"kind": "worker", "heartbeat_max_age_seconds": 4},
        {"kind": "worker", "heartbeat_max_age_seconds": 601},
        {"kind": "worker", "drain_timeout_seconds": 4},
        {"kind": "worker", "drain_timeout_seconds": 301},
    ):
        try:
            ComposeWorkloadSpec(**bad_kwargs)
            raise AssertionError(f"非法数值未拦截: {bad_kwargs}")
        except ValueError:
            pass

    # 7. 合法 queue + worker（heartbeat_file 形态）：补齐默认宽限期并传入 DeploymentPlan
    spec_hb = parse_release_source(_worker_compose_yaml(worker_drain_timeout=25, worker_heartbeat_max_age=12))
    assert spec_hb.services["broker"].stop_grace_period == "30s"
    assert spec_hb.services["worker"].stop_grace_period == "25s"
    assert spec_hb.services["worker"].ports == ()
    assert spec_hb.workloads["broker"].kind == "queue"
    assert spec_hb.workloads["worker"].kind == "worker"
    assert spec_hb.workloads["worker"].heartbeat_file == "/tmp/worker.heartbeat"
    assert spec_hb.workloads["worker"].heartbeat_max_age_seconds == 12

    env_cfg = ComposeEnvironmentConfig(config_revision_id="cfg-r1")
    plan_hb = bind_environment_config(spec_hb, env_cfg)
    assert plan_hb.workloads == spec_hb.workloads

    # 8. 合法 queue + worker（readiness_command 形态，经源码编译入口）
    source_cmd_doc = json.loads(_worker_compose_yaml(
        worker_heartbeat_file=None,
        worker_readiness_cmd=["python3", "-c", "import sys; sys.exit(0)"],
        worker_drain_cmd=["sh", "-c", "touch /tmp/drain"],
        worker_drain_timeout=40,
        worker_stop_grace="45s",
    ))
    source_cmd_doc["services"]["worker"].pop("image")
    source_cmd_doc["services"]["worker"]["build"] = "./worker"
    compiled = compile_source_compose_to_release(
        json.dumps(source_cmd_doc),
        {"broker": _IMG_QUEUE, "worker": _IMG_WORKER},
    )
    assert compiled.release.services["worker"].stop_grace_period == "45s"
    assert compiled.release.workloads["worker"].readiness_command == ("python3", "-c", "import sys; sys.exit(0)")
    assert compiled.release.workloads["worker"].drain_command == ("sh", "-c", "touch /tmp/drain")

    # 9. 向后兼容：不含 x-cloudhelm.workloads 的旧 Compose 序列化不包含 workloads 字段
    legacy_yaml = json.dumps({
        "name": "legacy-web",
        "services": {
            "web": {
                "image": _IMG_WEB,
                "networks": ["application"],
                "ports": ["127.0.0.1:58310:80"],
            },
        },
        "networks": {"application": {"driver": "bridge", "egress": "restricted"}},
    })
    legacy_spec = parse_release_source(legacy_yaml)
    assert "workloads" not in legacy_spec.model_dump(mode="json")
    legacy_plan = bind_environment_config(legacy_spec, env_cfg)
    assert "workloads" not in legacy_plan.model_dump(mode="json")

    return {
        "queue_persistence_and_healthcheck_enforced": True,
        "worker_readiness_and_grace_enforced": True,
        "default_grace_periods_applied": {"queue": "30s", "worker": "25s"},
        "legacy_compose_compat": True,
    }


def _make_manifest_and_target(
    spec,
    *,
    release_id: str,
    image_ids: dict[str, str],
    namespace: str | None = None,
    binding_id: str = "bind-worker-test",
    config_revision_id: str = "cfg-r1",
    config_revision_num: int = 1,
    docker_identity_kind: str = "oci_manifest",
):
    ns = namespace or ("ch-" + hashlib.sha256(binding_id.encode("utf-8")).hexdigest()[:32])
    roles = tuple(sorted(spec.services))
    compose_text = json.dumps({"release": release_id, "roles": list(roles)}, sort_keys=True)
    compose_digest = _sha(compose_text.encode("utf-8"))
    definition = BuildDefinition(
        platform="linux/amd64",
        descriptor=BuildFileInput(path="cloudhelm.project.json", digest=_sha(b"descriptor")),
        compose=BuildFileInput(path="compose.yaml", digest=compose_digest),
        runtime_contract_ref=EngineeringRef(
            kind="runtime",
            object_id="runtime-" + release_id,
            revision="1",
            authority="releases",
            digest=compose_digest,
            digest_algorithm="sha256",
        ),
        compose_source=compose_text,
        entry_service=None,
        services={
            role: ProjectServiceSpec(
                image=spec.services[role].image,
                ports=tuple(p.target for p in spec.services[role].ports),
            )
            for role in roles
        },
        preview=ProjectPreviewConfig(mode="none"),
        acceptance=ProjectAcceptanceConfig(mode="none"),
        output_roles=roles,
    )
    artifacts = []
    for role in roles:
        arch_digest = _sha(f"archive:{release_id}:{role}:{image_ids[role]}".encode("utf-8"))
        storage_id = "oci-" + arch_digest[7:]
        artifacts.append(BuildArtifactRecord(
            role=role,
            storage_id=storage_id,
            content_ref=EngineeringRef(
                kind="artifact",
                object_id=storage_id,
                revision="1",
                authority="artifacts",
                digest=arch_digest,
                digest_algorithm="sha256",
            ),
            archive_digest=arch_digest,
            archive_bytes=4096,
            platform="linux/amd64",
            manifest_digest=image_ids[role],
            config_digest=image_ids[role],
            image_id=image_ids[role],
        ))
    manifest = ReleaseManifest(
        release_id=release_id,
        project_id="proj-worker",
        source_kind="source_revision",
        repository_id="repo-worker",
        source_revision_id="rev-1",
        build_run_id="build-" + release_id,
        build_operation_id="build-op-" + release_id,
        validation_operation_id="val-op-" + release_id,
        build_input_digest=_sha(f"build-in:{release_id}".encode("utf-8")),
        source_commit="a" * 40,
        definition=definition,
        variant=COMPOSE_ARCHIVE_VARIANT,
        variant_digest=compute_variant_digest(definition),
        artifacts=tuple(artifacts),
        runtime=spec,
        build_observation_id="obs-build-" + release_id,
        build_method_ref=_ref("method", release_id),
        verification_refs=(_ref("evidence", release_id),),
        verification_configuration=ComposeEnvironmentConfig(config_revision_id="verify-cfg"),
    )
    binding = EnvironmentBinding(
        binding_id=binding_id,
        project_id="proj-worker",
        environment_id="env-prod",
        target_id="target-worker-1",
        installation_id="inst-worker-1",
        namespace=ns,
    )
    config = EnvironmentConfigRevision(
        binding_id=binding_id,
        revision=config_revision_num,
        configuration=ComposeEnvironmentConfig(config_revision_id=config_revision_id),
        parameter_contract_digest=delivery_digest(spec.parameter_contract),
        secret_digests={},
        resources=ResourceVector(cpu_millicores=1000, memory_mib=512, disk_bytes=512 * 1024**2, pids=128),
    )
    target = TargetRegistration(
        target_id="target-worker-1",
        installation_id="inst-worker-1",
        physical_host_id="host-worker-1",
        executor_instance="exec-worker-1",
        generation=1,
        platform="linux/amd64",
        docker_identity_kind=docker_identity_kind,
        supported_steps=(
            "artifact_prepare",
            "runtime_input_check",
            "database_prepare",
            "database_migrate",
            "service_update",
            "health_verify",
            "approved_compensation",
        ),
        capacity=ResourceVector(cpu_millicores=4000, memory_mib=4096, disk_bytes=8 * 1024**3, pids=1024),
    )
    normalized = bind_environment_config(spec, config.configuration)
    return manifest, binding, config, normalized, target


def _check_group2_step_planning_and_digests() -> dict[str, object]:
    """组 2：步骤规划、非 HTTP 探针、排空顺序与摘要变化验证。"""
    # 1. 心跳探针 + 无显式 depends_on 且字典序倒置（z_queue vs a_worker）
    q_digest = _IMG_QUEUE.split("@", 1)[1]
    w_digest = _IMG_WORKER.split("@", 1)[1]
    spec_hb = parse_release_source(_worker_compose_yaml(
        queue_name="z_queue",
        worker_name="a_worker",
        queue_image=f"cloudhelm-z_queue@{q_digest}",
        worker_image=f"cloudhelm-a_worker@{w_digest}",
        worker_depends_on_queue=False,
        worker_heartbeat_file="/tmp/worker.heartbeat",
        worker_heartbeat_max_age=18,
        worker_drain_timeout=20,
    ))
    img_map = {"z_queue": q_digest, "a_worker": w_digest}
    manifest, binding, config, normalized, target = _make_manifest_and_target(
        spec_hb, release_id="rel-hb-1", image_ids=img_map,
    )
    state0 = EnvironmentState(environment_revision=0)
    steps, inputs = plan_steps(manifest, binding, config, normalized, state0, target)
    assert [s.step_id for s in steps] == [
        "artifact_prepare", "runtime_input_check", "service_update", "health_verify",
    ]
    health_probes = inputs["health_verify"]["probes"]
    worker_probes = [p for p in health_probes if p["service"] == "a_worker"]
    assert worker_probes == [{
        "service": "a_worker",
        "kind": "heartbeat",
        "path": "/tmp/worker.heartbeat",
        "max_age_seconds": 18,
        "timeout_seconds": 5,
    }], worker_probes
    assert all(p["kind"] != "process" for p in worker_probes)

    svc_update = inputs["service_update"]
    # 启动顺序：队列始终在 worker 前；停机逆序：worker 先于队列排空停机
    assert svc_update["order"] == ["z_queue", "a_worker"], svc_update["order"]
    assert list(reversed(svc_update["downtime_services"])) == ["a_worker", "z_queue"]
    assert svc_update["queue_services"] == ["z_queue"]
    assert svc_update["worker_services"] == ["a_worker"]
    assert svc_update["workloads"]["a_worker"]["drain_timeout_seconds"] == 20

    # 2. readiness_command 形态生成 exec 探针（不退化为 process）
    spec_cmd = parse_release_source(_worker_compose_yaml(
        worker_heartbeat_file=None,
        worker_readiness_cmd=["python3", "-c", "print('ok')"],
        worker_drain_timeout=25,
    ))
    m_cmd, b_cmd, c_cmd, n_cmd, t_cmd = _make_manifest_and_target(
        spec_cmd,
        release_id="rel-cmd-1",
        image_ids={"broker": _IMG_QUEUE.split("@", 1)[1], "worker": _IMG_WORKER.split("@", 1)[1]},
    )
    _, inputs_cmd = plan_steps(m_cmd, b_cmd, c_cmd, n_cmd, state0, t_cmd)
    cmd_probes = [p for p in inputs_cmd["health_verify"]["probes"] if p["service"] == "worker"]
    assert len(cmd_probes) == 1 and cmd_probes[0]["kind"] == "exec"
    assert cmd_probes[0]["command"] == ["python3", "-c", "print('ok')"]

    # 3. 修改 drain_timeout_seconds（即使显式 stop_grace_period 相同）触发 service_config_digest 变化
    spec_d1 = parse_release_source(_worker_compose_yaml(worker_stop_grace="60s", worker_drain_timeout=20))
    spec_d2 = parse_release_source(_worker_compose_yaml(worker_stop_grace="60s", worker_drain_timeout=40))
    m1, _, c1, n1, _ = _make_manifest_and_target(
        spec_d1, release_id="rel-d1",
        image_ids={"broker": _IMG_QUEUE.split("@", 1)[1], "worker": _IMG_WORKER.split("@", 1)[1]},
    )
    m2, _, c2, n2, _ = _make_manifest_and_target(
        spec_d2, release_id="rel-d2",
        image_ids={"broker": _IMG_QUEUE.split("@", 1)[1], "worker": _IMG_WORKER.split("@", 1)[1]},
    )
    dig1 = service_config_digest(m1, c1, n1, "worker")
    dig2 = service_config_digest(m2, c2, n2, "worker")
    assert dig1 != dig2, "更新 drain_timeout_seconds 必须触发 service_config_digest 变化"

    # 4. 多 Worker 排空总时长超过 STEP_LIMITS["service_update"] (300s) 被拦截
    multi_doc = json.loads(_worker_compose_yaml(
        worker_name="worker_a",
        worker_image=f"cloudhelm-worker_a@{w_digest}",
        worker_drain_timeout=200,
    ))
    multi_doc["services"]["worker_b"] = {
        **multi_doc["services"]["worker_a"],
        "image": f"cloudhelm-worker_b@{w_digest}",
    }
    multi_doc["x-cloudhelm"]["workloads"]["worker_b"] = {
        "kind": "worker",
        "heartbeat_file": "/tmp/worker.heartbeat",
        "drain_timeout_seconds": 200,
    }
    spec_multi = parse_release_source(json.dumps(multi_doc))
    m_multi, b_multi, c_multi, n_multi, t_multi = _make_manifest_and_target(
        spec_multi,
        release_id="rel-over",
        image_ids={
            "broker": _IMG_QUEUE.split("@", 1)[1],
            "worker_a": _IMG_WORKER.split("@", 1)[1],
            "worker_b": _IMG_WORKER.split("@", 1)[1],
        },
    )
    try:
        plan_steps(m_multi, b_multi, c_multi, n_multi, state0, t_multi)
        raise AssertionError("超过 STEP_LIMITS 的多 Worker 排空总时长未被拒绝")
    except TaskBoundaryError as error:
        assert error.code == "deployment_worker_drain_exceeds_step_limit", error.code

    # 5. 无 workloads 的旧计划不写入 workloads/queue_services/worker_services 键
    legacy_spec = parse_release_source(json.dumps({
        "name": "legacy-web",
        "services": {"web": {"image": _IMG_WEB, "networks": ["application"], "ports": ["127.0.0.1:58311:80"]}},
        "networks": {"application": {"driver": "bridge", "egress": "restricted"}},
    }))
    m_leg, b_leg, c_leg, n_leg, t_leg = _make_manifest_and_target(
        legacy_spec, release_id="rel-leg", image_ids={"web": _IMG_WEB.split("@", 1)[1]},
    )
    _, inputs_leg = plan_steps(m_leg, b_leg, c_leg, n_leg, state0, t_leg)
    for key in ("workloads", "queue_services", "worker_services"):
        assert key not in inputs_leg["service_update"], key

    return {
        "heartbeat_probe_generated": True,
        "readiness_exec_probe_generated": True,
        "drain_timeout_changes_service_config_digest": True,
        "queue_before_worker_order_and_reverse_stop": ["z_queue", "a_worker"],
        "step_limit_budget_enforced": True,
        "legacy_plan_unchanged": True,
    }


def _find_local_docker_image(docker, candidates: tuple[str, ...]) -> tuple[str, str]:
    """在本地 Docker 中查找可用镜像，返回 (pinned_image_ref, image_id)。"""
    raw_list = docker.api("GET", "/images/json")
    for prefix in candidates:
        for item in raw_list:
            tags = [t for t in (item.get("RepoTags") or ()) if t and t != "<none>:<none>"]
            digests = [d for d in (item.get("RepoDigests") or ()) if d and "@sha256:" in d]
            image_id = item.get("Id") or ""
            if not image_id.startswith("sha256:"):
                continue
            matched = any(t.startswith(prefix) for t in tags) or any(d.startswith(prefix) for d in digests)
            if matched:
                repo = prefix.split(":", 1)[0]
                return f"{repo}@{image_id}", image_id
    raise RuntimeError(f"本地 Docker 缺少测试所需镜像: {candidates}")


_GRACEFUL_WORKER_SCRIPT = """
import json, os, signal, socket, sys, time
from pathlib import Path

VERSION = os.environ.get("WORKER_VERSION", "v1")
QUEUE_HOST = os.environ.get("QUEUE_HOST", "broker")
HEARTBEAT = Path("/tmp/worker.heartbeat")
PAUSE_HB = Path("/tmp/pause.heartbeat")
DRAIN_FLAG = Path("/tmp/drain.requested")
EVENTS = Path("/state/events.jsonl")

drain_requested = False

def _record(event: str, **extra) -> None:
    payload = {"version": VERSION, "event": event, "ts": time.time(), "pid": os.getpid(), **extra}
    with EVENTS.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, separators=(",", ":")) + "\\n")
        fh.flush()
        os.fsync(fh.fileno())

def _redis_cmd(*parts: str) -> str:
    dollar = chr(36)
    body = f"*{len(parts)}\\r\\n".encode() + b"".join(
        f"{dollar}{len(p.encode())}\\r\\n{p}\\r\\n".encode() for p in parts
    )
    with socket.create_connection((QUEUE_HOST, 6379), timeout=5) as sock:
        sock.sendall(body)
        return sock.recv(1024).decode("utf-8", errors="ignore")

def _on_signal(signum, _frame):
    global drain_requested
    drain_requested = True

signal.signal(signal.SIGTERM, _on_signal)
signal.signal(signal.SIGINT, _on_signal)

assert "+PONG" in _redis_cmd("PING"), "redis ping failed"
HEARTBEAT.write_text(f"{VERSION}:{time.time()}\\n", encoding="utf-8")
_record("started")

while not drain_requested and not DRAIN_FLAG.exists():
    if not PAUSE_HB.exists():
        HEARTBEAT.write_text(f"{VERSION}:{time.time()}\\n", encoding="utf-8")
    time.sleep(0.25)

_record("drain_started")
# 模拟 2 秒在途消息处理并落盘到持久队列和共享卷
deadline = time.monotonic() + 2.0
while time.monotonic() < deadline:
    HEARTBEAT.write_text(f"{VERSION}:{time.time()}\\n", encoding="utf-8")
    time.sleep(0.25)

assert "+OK" in _redis_cmd("SET", "worker:last_drained", VERSION), "redis set failed"
_record("in_flight_flushed")
_record("exiting")
sys.exit(0)
""".strip() + "\n"

_STUCK_WORKER_SCRIPT = """
import os, signal, time
from pathlib import Path

VERSION = os.environ.get("WORKER_VERSION", "v3")
HEARTBEAT = Path("/tmp/worker.heartbeat")
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.SIG_IGN)

while True:
    HEARTBEAT.write_text(f"{VERSION}:{time.time()}\\n", encoding="utf-8")
    time.sleep(0.25)
""".strip() + "\n"


def _build_remote_plan(
    spec,
    *,
    release_id: str,
    operation_id: str,
    image_ids: dict[str, str],
    namespace: str,
    binding_id: str,
    expected_state: EnvironmentState,
) -> RemotePlan:
    manifest, binding, config, normalized, target = _make_manifest_and_target(
        spec,
        release_id=release_id,
        image_ids=image_ids,
        namespace=namespace,
        binding_id=binding_id,
        config_revision_id="cfg-" + release_id,
    )
    steps, step_inputs = plan_steps(manifest, binding, config, normalized, expected_state, target)
    now = datetime.now(UTC)
    plan = DeploymentPlan(
        plan_id="plan-" + uuid4().hex[:12],
        project_id=manifest.project_id,
        binding=binding,
        release_id=manifest.release_id,
        manifest_digest=delivery_digest(manifest),
        variant_digest=manifest.variant_digest,
        configuration=config,
        normalized_spec=normalized,
        expected_state=expected_state,
        expected_state_digest=delivery_digest(expected_state),
        platform=target.platform,
        docker_identity_kind=target.docker_identity_kind,
        executor_instance=target.executor_instance,
        generation=target.generation,
        start_before=now + timedelta(minutes=10),
        max_runtime_seconds=900,
        policy_revision=1,
        authorization_revision=1,
        steps=steps,
        step_inputs=step_inputs,
    )
    plan_digest = delivery_digest(plan)
    approval = DeploymentApproval(
        approval_id="apr-" + uuid4().hex[:12],
        plan_id=plan.plan_id,
        plan_digest=plan_digest,
        operation_id=operation_id,
        binding_id=binding.binding_id,
        config_revision_id=config.configuration.config_revision_id,
        approver_user_id="operator-1",
        authorization_revision=1,
        policy_revision=1,
        approved_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    return RemotePlan(
        operation_id=operation_id,
        plan_digest=plan_digest,
        plan=plan,
        manifest=manifest,
        approval=approval,
    )


def _tag_plan_images(docker, dep: RemotePlan, image_ids: dict[str, str], created_tags: list[str]) -> None:
    local_tags = dep.plan.step_inputs["service_update"]["local_tags"]
    for role, tag in local_tags.items():
        repo, ref_tag = tag.rsplit(":", 1)
        docker.command("tag", image_ids[role], f"{repo}:{ref_tag}")
        if tag not in created_tags:
            created_tags.append(tag)


def _cleanup_docker_namespace(namespace: str, created_tags: list[str] | None = None) -> None:
    prefix = namespace + "-"
    ps = subprocess.run(["docker", "ps", "-aq", "--filter", f"name={prefix}"], capture_output=True, text=True, check=False)
    for cid in ps.stdout.split():
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)
    nets = subprocess.run(["docker", "network", "ls", "-q", "--filter", f"name={prefix}"], capture_output=True, text=True, check=False)
    for nid in nets.stdout.split():
        subprocess.run(["docker", "network", "rm", nid], capture_output=True, check=False)
    vols = subprocess.run(["docker", "volume", "ls", "-q", "--filter", f"name={prefix}"], capture_output=True, text=True, check=False)
    for vname in vols.stdout.split():
        subprocess.run(["docker", "volume", "rm", "-f", vname], capture_output=True, check=False)
    for tag in (created_tags or ()):
        subprocess.run(["docker", "rmi", tag], capture_output=True, check=False)


def _assert_zero_docker_residue(namespace: str) -> None:
    prefix = namespace + "-"
    ps = subprocess.run(["docker", "ps", "-aq", "--filter", f"name={prefix}"], capture_output=True, text=True, check=False)
    nets = subprocess.run(["docker", "network", "ls", "-q", "--filter", f"name={prefix}"], capture_output=True, text=True, check=False)
    vols = subprocess.run(["docker", "volume", "ls", "-q", "--filter", f"name={prefix}"], capture_output=True, text=True, check=False)
    assert not ps.stdout.strip(), f"残留容器: {ps.stdout}"
    assert not nets.stdout.strip(), f"残留网络: {nets.stdout}"
    assert not vols.stdout.strip(), f"残留卷: {vols.stdout}"


def _record_step_intent(book, op_id: str, step_id: str, digest: str, grant_id: str) -> None:
    book.db.execute(
        "INSERT INTO grants(id,operation,step,acceptance) VALUES (?,?,?,?)",
        (grant_id, op_id, step_id, "{}"),
    )
    book.db.commit()
    book.intent(op_id, step_id, digest, grant_id)


def _complete_deployment(book, dep: RemotePlan, state: EnvironmentState) -> None:
    for step in dep.plan.steps:
        existing = book.step(dep.operation_id, step.step_id)
        if existing is None:
            book.db.execute(
                "INSERT INTO steps(operation,step,digest,grant_id,status) VALUES (?,?,?,?,'succeeded')",
                (dep.operation_id, step.step_id, step.input_digest, f"grant-{dep.operation_id}-{step.step_id}"),
            )
        else:
            book.db.execute(
                "UPDATE steps SET status='succeeded' WHERE operation=? AND step=?",
                (dep.operation_id, step.step_id),
            )
    book.db.commit()
    book.complete(dep, state)


def _check_group3_real_docker_e2e() -> dict[str, object]:
    """组 3：真实 WSL Docker 容器 + Remote Agent Backend 端到端实测。"""
    namespace = "ch-" + uuid4().hex
    binding_id = "bind-" + namespace[:12]
    with TemporaryDirectory(prefix="cloudhelm-worker-e2e-", dir="/tmp") as tmp:
        node_root = Path(tmp)
        state_dir = node_root / "state"
        state_dir.mkdir(mode=0o700)
        docker = remote_docker.Docker(node_root / "docker-pub", "/var/run/docker.sock")
        _, redis_id = _find_local_docker_image(docker, ("redis:", "redis@"))
        _, python_id = _find_local_docker_image(docker, ("python:3.12", "python@"))
        redis_ref = f"cloudhelm-broker@{redis_id}"
        python_ref = f"cloudhelm-worker@{python_id}"
        image_ids = {"broker": redis_id, "worker": python_id}

        resources = SimpleNamespace(
            mount=node_root,
            parent="",
            verify=lambda req: {"available_bytes": req.disk_bytes},
            authorize_network=lambda net_id, ns: None,
        )
        created_tags: list[str] = []

        try:
            with closing(remote_ledger.Ledger(state_dir, "inst-worker-1", initialize=True)) as book:
                backend = remote_backend.Backend(book, docker, resources, None)

                # 1. 首次部署 v1（持久队列 + 心跳 Worker）
                spec_v1 = parse_release_source(_worker_compose_yaml(
                    queue_image=redis_ref,
                    worker_image=python_ref,
                    worker_env={"WORKER_VERSION": "v1", "QUEUE_HOST": "broker"},
                    worker_command=["python3", "/app/worker.py"],
                    worker_script=_GRACEFUL_WORKER_SCRIPT,
                    worker_heartbeat_file="/tmp/worker.heartbeat",
                    worker_heartbeat_max_age=10,
                    worker_drain_cmd=["sh", "-c", "touch /tmp/drain.requested"],
                    worker_drain_timeout=15,
                    worker_fail_on_timeout=False,
                    include_state_volume=True,
                ))
                dep_v1 = _build_remote_plan(
                    spec_v1,
                    release_id="rel-v1",
                    operation_id="op-v1-" + uuid4().hex[:8],
                    image_ids=image_ids,
                    namespace=namespace,
                    binding_id=binding_id,
                    expected_state=EnvironmentState(environment_revision=0),
                )
                _tag_plan_images(docker, dep_v1, image_ids, created_tags)
                backend.validate(dep_v1)
                book.receive(dep_v1)
                svc_v1 = next(s for s in dep_v1.plan.steps if s.step_id == "service_update")
                _record_step_intent(book, dep_v1.operation_id, "service_update", svc_v1.input_digest, "grant-v1-svc")
                res_v1 = backend.execute(dep_v1, svc_v1, revision=1, grant_id="grant-v1-svc")
                assert res_v1["status"] == "succeeded", res_v1

                # 验证心跳文件探针通过 + 陈旧心跳文件会被拦截
                time.sleep(1.0)
                backend._probe(dep_v1, restart_baseline={})
                docker.command(
                    "exec", f"{namespace}-worker", "sh", "-c",
                    "touch /tmp/pause.heartbeat && touch -d '2020-01-01 00:00:00' /tmp/worker.heartbeat",
                )
                try:
                    backend._probe(dep_v1, restart_baseline={})
                    raise AssertionError("陈旧心跳文件未被 heartbeat 探针拦截")
                except remote_ledger.RemoteError as error:
                    assert str(error) == "remote_health_failed", error
                docker.command("exec", f"{namespace}-worker", "rm", "-f", "/tmp/pause.heartbeat")
                time.sleep(0.6)
                backend._probe(dep_v1, restart_baseline={})

                broker_cid_v1 = docker.inspect(f"{namespace}-broker")["Id"]
                state_v1 = backend.observe(dep_v1)
                assert not state_v1.unregistered_resources, state_v1.unregistered_resources
                _complete_deployment(book, dep_v1, state_v1)

                # 2. 升级发布 v2：验证旧 Worker 完整排空、落盘共享卷与 Redis、旧退出早于新启动
                spec_v2 = parse_release_source(_worker_compose_yaml(
                    queue_image=redis_ref,
                    worker_image=python_ref,
                    worker_env={"WORKER_VERSION": "v2", "QUEUE_HOST": "broker"},
                    worker_command=["python3", "/app/worker.py"],
                    worker_script=_GRACEFUL_WORKER_SCRIPT,
                    worker_heartbeat_file="/tmp/worker.heartbeat",
                    worker_heartbeat_max_age=10,
                    worker_drain_cmd=["sh", "-c", "touch /tmp/drain.requested"],
                    worker_drain_timeout=15,
                    worker_fail_on_timeout=False,
                    include_state_volume=True,
                ))
                dep_v2 = _build_remote_plan(
                    spec_v2,
                    release_id="rel-v2",
                    operation_id="op-v2-" + uuid4().hex[:8],
                    image_ids=image_ids,
                    namespace=namespace,
                    binding_id=binding_id,
                    expected_state=state_v1,
                )
                assert dep_v2.plan.step_inputs["service_update"]["downtime_services"] == ["worker"]
                backend.validate(dep_v2)
                book.receive(dep_v2)
                svc_v2 = next(s for s in dep_v2.plan.steps if s.step_id == "service_update")
                _record_step_intent(book, dep_v2.operation_id, "service_update", svc_v2.input_digest, "grant-v2-svc")
                res_v2 = backend.execute(dep_v2, svc_v2, revision=2, grant_id="grant-v2-svc")
                assert res_v2["status"] == "succeeded", res_v2
                drain_v2 = res_v2["worker_drain_results"]["worker"]
                assert drain_v2["drain_command_executed"] is True
                assert drain_v2["drain_command_ok"] is True
                assert drain_v2["drain_timed_out"] is False
                assert drain_v2["forced_kill"] is False
                assert drain_v2["exit_code"] == 0
                assert drain_v2["elapsed_seconds"] >= 1.5, drain_v2

                # 队列未被重启，新 Worker 心跳探针通过
                assert docker.inspect(f"{namespace}-broker")["Id"] == broker_cid_v1
                time.sleep(1.0)
                backend._probe(dep_v2, restart_baseline={})

                # 核验事件时间轴：v1 排空落盘并退出严格早于 v2 启动（零双消费重叠）
                raw_events = docker.command("exec", f"{namespace}-worker", "cat", "/state/events.jsonl").decode("utf-8")
                events = [json.loads(line) for line in raw_events.splitlines() if line.strip()]
                v1_flushed = next(e for e in events if e["version"] == "v1" and e["event"] == "in_flight_flushed")
                v1_exiting = next(e for e in events if e["version"] == "v1" and e["event"] == "exiting")
                v2_started = next(e for e in events if e["version"] == "v2" and e["event"] == "started")
                assert v1_flushed["ts"] <= v1_exiting["ts"] < v2_started["ts"], (v1_exiting, v2_started)

                last_drained = docker.command(
                    "exec", f"{namespace}-broker", "redis-cli", "GET", "worker:last_drained",
                ).decode("utf-8").strip()
                assert last_drained == "v1", last_drained

                state_v2 = backend.observe(dep_v2)
                assert not state_v2.unregistered_resources, state_v2.unregistered_resources
                _complete_deployment(book, dep_v2, state_v2)

                # 3. 部署卡死忽略信号的 v3 Worker，随后升级 v4 并开启 fail_on_drain_timeout=True
                spec_v3 = parse_release_source(_worker_compose_yaml(
                    queue_image=redis_ref,
                    worker_image=python_ref,
                    worker_env={"WORKER_VERSION": "v3", "QUEUE_HOST": "broker"},
                    worker_command=["python3", "/app/worker.py"],
                    worker_script=_STUCK_WORKER_SCRIPT,
                    worker_heartbeat_file="/tmp/worker.heartbeat",
                    worker_heartbeat_max_age=10,
                    worker_drain_cmd=None,
                    worker_drain_timeout=5,
                    worker_fail_on_timeout=True,
                    include_state_volume=True,
                ))
                dep_v3 = _build_remote_plan(
                    spec_v3,
                    release_id="rel-v3",
                    operation_id="op-v3-" + uuid4().hex[:8],
                    image_ids=image_ids,
                    namespace=namespace,
                    binding_id=binding_id,
                    expected_state=state_v2,
                )
                backend.validate(dep_v3)
                book.receive(dep_v3)
                svc_v3 = next(s for s in dep_v3.plan.steps if s.step_id == "service_update")
                _record_step_intent(book, dep_v3.operation_id, "service_update", svc_v3.input_digest, "grant-v3-svc")
                res_v3 = backend.execute(dep_v3, svc_v3, revision=3, grant_id="grant-v3-svc")
                assert res_v3["status"] == "succeeded", res_v3
                state_v3 = backend.observe(dep_v3)
                _complete_deployment(book, dep_v3, state_v3)

                # v4 尝试替换卡死的 v3：超时强杀并清理旧容器，返回 failed_known(remote_worker_drain_timeout)，不启动新容器
                spec_v4 = parse_release_source(_worker_compose_yaml(
                    queue_image=redis_ref,
                    worker_image=python_ref,
                    worker_env={"WORKER_VERSION": "v4", "QUEUE_HOST": "broker"},
                    worker_command=["python3", "/app/worker.py"],
                    worker_script=_GRACEFUL_WORKER_SCRIPT,
                    worker_heartbeat_file="/tmp/worker.heartbeat",
                    worker_heartbeat_max_age=10,
                    worker_drain_cmd=None,
                    worker_drain_timeout=5,
                    worker_fail_on_timeout=True,
                    include_state_volume=True,
                ))
                dep_v4 = _build_remote_plan(
                    spec_v4,
                    release_id="rel-v4",
                    operation_id="op-v4-" + uuid4().hex[:8],
                    image_ids=image_ids,
                    namespace=namespace,
                    binding_id=binding_id,
                    expected_state=state_v3,
                )
                backend.validate(dep_v4)
                book.receive(dep_v4)
                svc_v4 = next(s for s in dep_v4.plan.steps if s.step_id == "service_update")
                _record_step_intent(book, dep_v4.operation_id, "service_update", svc_v4.input_digest, "grant-v4-svc")
                res_v4 = backend.execute(dep_v4, svc_v4, revision=4, grant_id="grant-v4-svc")
                assert res_v4["status"] == "failed_known", res_v4
                assert res_v4["reason_code"] == "remote_worker_drain_timeout", res_v4
                drain_v4 = res_v4["worker_drain_results"]["worker"]
                assert drain_v4["drain_timed_out"] is True
                assert drain_v4["forced_kill"] is True
                assert drain_v4["fail_on_drain_timeout"] is True
                assert drain_v4["elapsed_seconds"] >= 4.5, drain_v4

                # 确认旧容器已清理且未启动新 Worker 容器，而持久队列仍在运行
                names = [n for item in remote_containers.inventory(docker, dep_v4) for n in item["Names"]]
                assert f"/{namespace}-worker" not in names, names
                assert f"/{namespace}-broker" in names, names

                # 核对 query 也能稳定读出 remote_worker_drain_timeout 完工记录
                queried_v4 = backend.query(dep_v4, svc_v4)
                assert queried_v4["status"] == "failed_known", queried_v4
                assert queried_v4["reason_code"] == "remote_worker_drain_timeout", queried_v4

                return {
                    "namespace": namespace,
                    "v1_heartbeat_verified_and_stale_rejected": True,
                    "v1_to_v2_drain": {
                        "drain_timed_out": drain_v2["drain_timed_out"],
                        "exit_code": drain_v2["exit_code"],
                        "elapsed_seconds": drain_v2["elapsed_seconds"],
                        "v1_exiting_before_v2_started": v1_exiting["ts"] < v2_started["ts"],
                        "redis_last_drained": last_drained,
                    },
                    "v3_to_v4_stuck_worker_fail_known": {
                        "status": res_v4["status"],
                        "reason_code": res_v4["reason_code"],
                        "drain_timed_out": drain_v4["drain_timed_out"],
                        "new_worker_not_started": True,
                        "query_consistent": True,
                    },
                }
        finally:
            _cleanup_docker_namespace(namespace, created_tags)
            _assert_zero_docker_residue(namespace)


def main() -> int:
    group1 = _check_group1_compose_and_contracts()
    group2 = _check_group2_step_planning_and_digests()
    group3 = _check_group3_real_docker_e2e()
    print(json.dumps({
        "status": "passed",
        "group1_compose_contracts": group1,
        "group2_step_planning": group2,
        "group3_real_docker_e2e": group3,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
