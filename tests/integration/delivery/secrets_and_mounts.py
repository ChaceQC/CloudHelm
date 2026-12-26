"""阶段 C 端到端自动验证（C1～C5）：Compose 收口、加密隔离、Hub 密钥接口、许可拉取、只读挂载与断网重启。"""

from __future__ import annotations

import base64
from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import select
import uvicorn

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError, bind_environment_config, parse_release_source
from modules.delivery.compose_compiler import compile_source_compose_to_release
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_planning import SUPPORTED_STEPS, plan_steps
from modules.delivery.environment_secrets import decrypt_plan_bundle_inputs
from modules.delivery.permit_clock import ExecutorClock, PermitClock
from modules.releases.validation_recipe import parameter_contract_digest
from packages.contracts.common.primitives import delivery_digest
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_http import create_app as create_remote_app
from modules.delivery.target_facts import collect_target_registration, register_observation, register_target
from modules.identity.actors import _authenticated_actor
from modules.identity.bootstrap import IdentityMaintenance
from modules.projects.commands import ProjectApplication
from packages.contracts.common.references import EngineeringRef, InputSet, input_set_digest
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import (
    COMPOSE_ARCHIVE_VARIANT,
    DeploymentPlan,
    EnvironmentBinding,
    EnvironmentConfigRevision,
    EnvironmentState,
    ReleaseManifest,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.deployments.requests import ApproveDeploymentPlanRequest, CreateEnvironmentRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.sessions import CreateUserRequest, IssueSessionRequest
from packages.contracts.projects.descriptor import ProjectAcceptanceConfig, ProjectHttpCheck, ProjectPreviewConfig
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.releases.build_records import BuildArtifactRecord
from packages.contracts.releases.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.releases.compose import (
    COMPOSE_CONTRACT,
    ComposeEnvironmentConfig,
    EnvironmentConfigFileRef,
)
from packages.contracts.workspaces.git import content_digest
from tests.fixtures.hub import PROJECT, isolated_hub, seed_release_in_uow, services

remote_backend = import_module("services.remote-agent.backend")
remote_channel = import_module("services.remote-agent.channel")
remote_containers = import_module("services.remote-agent.containers")
remote_docker = import_module("services.remote-agent.docker_io")
remote_ledger = import_module("services.remote-agent.ledger")
remote_obs = import_module("services.remote-agent.observations")


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _ref(kind: str, object_id: str) -> EngineeringRef:
    return EngineeringRef(
        kind=kind, object_id=object_id, revision="1", authority="tests",
        digest=_sha(f"{kind}:{object_id}".encode("utf-8")), digest_algorithm="sha256",
    )


def _check_c1_compose_and_planning() -> dict[str, object]:
    """C1：验证 API（自定义 env 密钥 + 文件密钥 + 环境配置文件）、内联 configs 静态站与多服务数据库项目。"""
    # 1. API 项目（env 密钥 + file 密钥 + 环境配置文件槽 + 内联 configs）
    api_compose = """
name: custom-api
services:
  api:
    build: ./api
    environment:
      OPENAI_API_KEY: "${OPENAI_API_KEY}"
      LOG_LEVEL: "${LOG_LEVEL}"
    ports:
      - "127.0.0.1:58210:8000"
    configs:
      - source: defaults_ini
        target: /etc/app/defaults.ini
        mode: "0444"
    restart: unless-stopped
    networks: [application]
networks:
  application:
    internal: true
configs:
  defaults_ini:
    content: |
      [app]
      mode=production
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    LOG_LEVEL:
      services: [api]
      target: environment.LOG_LEVEL
      kind: enum
      allowed_values: ["info", "debug"]
      default: "info"
  secret_refs:
    OPENAI_API_KEY:
      services: [api]
      kind: env
      target: environment.OPENAI_API_KEY
    tls_cert:
      services: [api]
      kind: file
      target: /etc/app/certs/tls.pem
      mode: "0400"
  config_files:
    app_config:
      services: [api]
      target: /etc/app/config.json
      mode: "0444"
      required: true
"""
    img_digest = _sha(b"custom-api-img")
    compiled = compile_source_compose_to_release(
        api_compose, {"api": f"cloudhelm-api@{img_digest}"},
    )
    spec = compiled.release
    assert spec.contract == COMPOSE_CONTRACT
    assert spec.secret_reference_contract["OPENAI_API_KEY"].kind == "env"
    assert spec.secret_reference_contract["tls_cert"].kind == "file"
    assert spec.secret_reference_contract["tls_cert"].target == "/etc/app/certs/tls.pem"
    assert spec.config_file_contract["app_config"].target == "/etc/app/config.json"

    # 缺少 kind 或使用 compose-r1/r2 必须拒绝
    for bad_source, expected_code in (
        (api_compose.replace("cloudhelm.compose-r3", "cloudhelm.compose-r2"), "compose_contract_revision_required"),
        (api_compose.replace("      kind: env\n", ""), "secret_slot_kind_required"),
        (api_compose.replace("/etc/app/config.json", "/etc/app/certs/tls.pem"), "duplicate_mount_target"),
    ):
        try:
            compile_source_compose_to_release(bad_source, {"api": f"cloudhelm-api@{img_digest}"})
        except ComposeParseError as err:
            assert err.code == expected_code, (err.code, expected_code)
        else:
            raise AssertionError(f"expected {expected_code}")

    # 2. 带内联 configs.nginx_conf 的静态站
    site_compose = """
name: inline-nginx-site
services:
  site:
    build: ./site
    ports:
      - "127.0.0.1:58211:8080"
    configs:
      - source: nginx_conf
        target: /etc/nginx/conf.d/default.conf
        mode: "0444"
    restart: unless-stopped
    networks: [application]
networks:
  application:
    internal: true
configs:
  nginx_conf:
    content: "server { listen 8080; location / { return 200 'ok'; } }\\n"
"""
    site_compiled = compile_source_compose_to_release(
        site_compose, {"site": f"cloudhelm-site@{_sha(b'site-img')}"},
    )
    assert site_compiled.release.configs is not None and "nginx_conf" in site_compiled.release.configs

    # 3. 绑定文件型密钥与环境配置文件后生成计划
    cfg_digest = _sha(b'{"env":"staging"}')
    env_cfg = ComposeEnvironmentConfig(
        config_revision_id="cfg-c1-1",
        parameters={"LOG_LEVEL": "debug"},
        secret_refs={
            "OPENAI_API_KEY": "secret://hub/staging/OPENAI_API_KEY@v1",
            "tls_cert": "secret://hub/staging/tls_cert@v1",
        },
        config_files={
            "app_config": EnvironmentConfigFileRef(file_version_id="envcfg-1", content_sha256=cfg_digest),
        },
    )
    plan_spec = bind_environment_config(spec, env_cfg)
    assert plan_spec.services["api"].environment["OPENAI_API_KEY"] == "secret://hub/staging/OPENAI_API_KEY@v1"
    assert len(plan_spec.secret_file_mounts["api"]) == 1
    assert plan_spec.secret_file_mounts["api"][0].target == "/etc/app/certs/tls.pem"
    assert len(plan_spec.config_file_mounts["api"]) == 1
    assert plan_spec.config_file_mounts["api"][0].target == "/etc/app/config.json"

    return {
        "api_slots": {"env": "OPENAI_API_KEY", "file": "tls_cert", "config_file": "app_config"},
        "inline_nginx_site": True,
        "rejected_legacy_cases": 3,
    }


def _seed_api_release(uow, project_id: str, actor, command_id: str, compose_source: str, image_id: str, manifest_digest: str) -> ReleaseManifest:
    preview = ProjectPreviewConfig(mode="api_http", entry_service="api", container_port=8000, health_path="/health")
    acceptance = ProjectAcceptanceConfig(
        mode="http_checks",
        http_checks=(ProjectHttpCheck(id="api.health", service="api", path="/health"),),
    )
    compose_digest = content_digest(compose_source.encode("utf-8"))
    f_recipe = BuildFileInput(path="Dockerfile", digest=_sha(b"dockerfile"))
    f_lock = BuildFileInput(path="requirements.txt", digest=_sha(b"lock"))
    f_desc = BuildFileInput(path="cloudhelm.project.json", digest=_sha(b"desc"))
    f_compose = BuildFileInput(path="compose.yaml", digest=compose_digest)
    runtime_ref = EngineeringRef(
        kind="runtime", object_id="api-runtime", revision="1", authority="runner",
        digest=compose_digest, digest_algorithm="sha256",
    )
    definition = BuildDefinition(
        recipes=(f_recipe,),
        locks=(f_lock,),
        toolchain_refs=(_ref("artifact", "buildkit"),),
        base_image_refs=(_ref("artifact", "python-base"),),
        descriptor=f_desc,
        compose=f_compose,
        compose_source=compose_source,
        runtime_contract_ref=runtime_ref,
        entry_service="api",
        preview=preview,
        acceptance=acceptance,
        acceptance_assets_ref=_ref("acceptance_assets", "api-acc"),
        output_roles=("api",),
    )
    archive_digest = _sha(b"api-archive")
    return seed_release_in_uow(
        uow,
        project_id=project_id,
        actor=actor,
        definition=definition,
        artifacts_spec=(("api", archive_digest, manifest_digest, image_id),),
        release_tag="api-" + image_id[7:19],
        source_commit="b" * 40,
    )


def _pick_local_image() -> tuple[str, str]:
    """选一个本地已有的轻量镜像（含 python3 或 sh）用于容器只读挂载与断网重启实测。"""
    for candidate in ("python:3.12-slim", "python:3.12.13-slim-bookworm", "alpine:3.20", "busybox:latest", "nginx:1.29-alpine"):
        res = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", candidate],
            capture_output=True, text=True, check=False,
        )
        if res.returncode == 0 and res.stdout.strip().startswith("sha256:"):
            return candidate, res.stdout.strip()
    out = subprocess.check_output(["docker", "images", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}"], text=True)
    for line in out.splitlines():
        parts = line.strip().split()
        if parts and parts[0] != "<none>:<none>":
            full_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", parts[0]], text=True).strip()
            if full_id.startswith("sha256:"):
                return parts[0], full_id
    raise RuntimeError("no_local_docker_image_available")


def _run_c2_c3_c4_c5() -> dict[str, object]:
    image_ref, image_id = _pick_local_image()
    manifest_digest = _sha(f"manifest:{image_id}".encode("utf-8"))
    api_compose = """
name: stage-c-demo
services:
  api:
    build: ./api
    command: ["sh", "-c", "sleep 300"]
    environment:
      OPENAI_API_KEY: "${OPENAI_API_KEY}"
      LOG_LEVEL: "${LOG_LEVEL}"
    ports:
      - "127.0.0.1:58291:8000"
    configs:
      - source: nginx_conf
        target: /etc/app/inline-nginx.conf
        mode: "0444"
    restart: unless-stopped
    networks: [application]
networks:
  application:
    internal: true
configs:
  nginx_conf:
    content: "worker_processes 1;\\n"
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    LOG_LEVEL:
      services: [api]
      target: environment.LOG_LEVEL
      kind: enum
      allowed_values: ["info", "debug"]
      default: "info"
  secret_refs:
    OPENAI_API_KEY:
      services: [api]
      kind: env
      target: environment.OPENAI_API_KEY
    tls_cert:
      services: [api]
      kind: file
      target: /etc/app/certs/tls.pem
      mode: "0400"
  config_files:
    app_config:
      services: [api]
      target: /etc/app/config.json
      mode: "0444"
      required: true
"""

    with TemporaryDirectory(prefix="stagec-keys-", dir="/tmp") as key_tmp:
        key_dir = Path(key_tmp)
        model_key_file = key_dir / "model_secret_key"
        delivery_key_file = key_dir / "delivery_secret_key"
        for p in (model_key_file, delivery_key_file):
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(secrets.token_urlsafe(48))

        os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key_file)
        os.environ.pop("CLOUDHELM_DELIVERY_SECRET_KEY_FILE", None)

        with isolated_hub() as (fixture, owner_session_id), services(fixture, owner_session_id) as hub:
            admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
            try:
                identity = IdentityMaintenance(admin)
                identity.create_user(CreateUserRequest(user_id="outsider", display_name="外部成员"))
                outsider_tok_file = fixture.runtime_dir / "outsider-tok"
                identity.issue_session(IssueSessionRequest(user_id="outsider", credential_file=str(outsider_tok_file)))
                outsider_token = outsider_tok_file.read_text(encoding="utf-8").strip()
            finally:
                admin.dispose()

            owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()
            projects = ProjectApplication(hub.api.normal)
            projects.create_project(
                hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="阶段C密钥与配置验证"),
                idempotency_key="stagec-proj",
            )
            delivery_app = DeliveryApplication(
                hub.api.normal, hub.api.control, enqueue_deployment=lambda *a, **kw: None,
            )

            target_cap = ResourceVector(memory_mib=512, cpu_millicores=1000, disk_bytes=2 * 1024**3, pids=128)
            reg_a = TargetRegistration(
                target_id="target-a", installation_id="inst-a", executor_instance="exec-a",
                physical_host_id="host-a",
                generation=1, docker_identity_kind="oci_config", supported_steps=SUPPORTED_STEPS, capacity=target_cap,
            )
            reg_b = TargetRegistration(
                target_id="target-b", installation_id="inst-b", executor_instance="exec-b",
                physical_host_id="host-b",
                generation=1, docker_identity_kind="oci_config", supported_steps=SUPPORTED_STEPS, capacity=target_cap,
            )
            remote_token = "chra1_" + ("Z" * 43)
            hub.register_target_hosts(reg_a, reg_b)
            with UnitOfWork(hub.api.normal) as uow:
                register_target(uow, PROJECT, collect_target_registration(SimpleNamespace(read_registration=lambda: reg_a)),
                                allow_api_bootstrap=True)
                register_target(uow, PROJECT, collect_target_registration(SimpleNamespace(read_registration=lambda: reg_b)),
                                allow_api_bootstrap=True)
                enroll_remote(
                    uow, credential_id="cred-a", project_id=PROJECT, target_id=reg_a.target_id,
                    installation_id=reg_a.installation_id, token=SecretStr(remote_token),
                    expires_at=datetime.now(UTC) + timedelta(hours=2), allow_api_bootstrap=True,
                )

            env_a_res = delivery_app.command(
                hub.actor, PROJECT,
                CreateEnvironmentRequest(environment_id="staging", target_id="target-a", installation_id="inst-a"),
                idempotency_key="env-a",
            ).body
            env_a = env_a_res.object_id
            env_b = delivery_app.command(
                hub.actor, PROJECT,
                CreateEnvironmentRequest(environment_id="prod", target_id="target-b", installation_id="inst-b"),
                idempotency_key="env-b",
            ).body.object_id

            with UnitOfWork(hub.api.normal) as uow:
                manifest = _seed_api_release(uow, PROJECT, hub.actor, env_a_res.command_id, api_compose, image_id, manifest_digest)

            app = import_module("services.hub-api.app").create_app()
            app.state.runtime = SimpleNamespace(
                pools=hub.api,
                client=hub.client,
                projects=projects,
                delivery=delivery_app,
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
                ),
            )
            http = TestClient(app)
            api_schema = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
            hdr = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": api_schema}
            out_hdr = {"Authorization": f"Bearer {outsider_token}", "X-CloudHelm-Api-Schema": api_schema}

            # C3: 未配置 CLOUDHELM_DELIVERY_SECRET_KEY_FILE（即便配了 MODEL 密钥）必须报 delivery_secret_key_unconfigured
            r_unconf = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
                headers=hdr,
                json={"name": "OPENAI_API_KEY", "kind": "env", "value": "sk-test-value-123456"},
            )
            assert r_unconf.status_code == 409 and r_unconf.json()["code"] == "delivery_secret_key_unconfigured", r_unconf.text

            # 配置独立部署主密钥
            os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key_file)

            # C4: 权限拒绝
            assert http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
                headers=out_hdr,
                json={"name": "OPENAI_API_KEY", "kind": "env", "value": "sk-no"},
            ).status_code == 403
            assert http.get(f"/api/projects/{PROJECT}/environments/{env_a}/secrets", headers=out_hdr).status_code == 403

            # C4: 大小超限拒绝
            oversized_b64 = base64.b64encode(b"x" * 262_145).decode("ascii")
            assert http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
                headers=hdr,
                json={"name": "big_cert", "kind": "file", "content_base64": oversized_b64, "filename": "big.pem"},
            ).status_code in {413, 422}
            assert http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/config-files",
                headers=hdr,
                json={"slot_name": "app_config", "content_utf8": "a" * 65_537},
            ).status_code in {413, 422}

            # 上报 env_a 空环境观察
            clock = PermitClock()
            remote_app = RemoteApplication(hub.worker.normal, clock=clock, client=hub.client)
            obs0 = TargetObservation(
                observation_id="obs-" + uuid4().hex[:12],
                binding_id=env_a, target_id=reg_a.target_id, installation_id=reg_a.installation_id,
                executor_instance=reg_a.executor_instance, generation=reg_a.generation,
                reconciled=True, state=EnvironmentState(environment_revision=0), observed_at=datetime.now(UTC),
            )
            from packages.contracts.nodes.remote_channel import RemoteObservationRequest
            remote_app.observe(SecretStr(remote_token), RemoteObservationRequest(observation=obs0))

            # C4: 未录入密钥和配置文件时 prepare-deployment 返回 config_needed 并列出缺失的 env/file 密钥和配置文件
            prep_miss = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "prep-miss-1"},
                json={"release_id": manifest.release_id},
            )
            assert prep_miss.status_code == 200, prep_miss.text
            pm = prep_miss.json()
            assert pm["outcome"] == "config_needed"
            assert {(s["name"], s["kind"]) for s in pm["missing_secret_slots"]} == {
                ("OPENAI_API_KEY", "env"), ("tls_cert", "file"),
            }
            assert [c["name"] for c in pm["missing_config_files"]] == ["app_config"]

            # 录入 env 密钥、file 证书、环境配置文件，以及跨环境密钥（env_b）与已撤销密钥
            api_key_plain = "sk-live-stagec-secret-987654321"
            pem_plain = b"-----BEGIN CERTIFICATE-----\nSTAGE-C-TEST-CERT-CONTENT\n-----END CERTIFICATE-----\n"
            cfg_plain = '{"feature_flag": true, "env": "staging"}\n'

            sec_env = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
                headers=hdr,
                json={"name": "OPENAI_API_KEY", "kind": "env", "value": api_key_plain},
            )
            assert sec_env.status_code == 201, sec_env.text
            sec_env_json = sec_env.json()
            assert api_key_plain not in sec_env.text  # 不回显明文

            sec_file = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
                headers=hdr,
                json={
                    "name": "tls_cert",
                    "kind": "file",
                    "content_base64": base64.b64encode(pem_plain).decode("ascii"),
                    "filename": "tls.pem",
                },
            )
            assert sec_file.status_code == 201, sec_file.text
            sec_file_json = sec_file.json()
            assert sec_file_json["content_sha256"] == _sha(pem_plain) and sec_file_json["filename"] == "tls.pem"

            sec_revoked = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
                headers=hdr,
                json={"name": "OLD_KEY", "kind": "env", "value": "revoked-val"},
            ).json()
            rev_resp = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/secrets/{sec_revoked['secret_version_id']}/revoke",
                headers=hdr,
                json={},
            )
            assert rev_resp.status_code == 200 and rev_resp.json()["revoked_at"] is not None

            sec_other_env = http.post(
                f"/api/projects/{PROJECT}/environments/{env_b}/secrets",
                headers=hdr,
                json={"name": "OPENAI_API_KEY", "kind": "env", "value": "other-env-key"},
            ).json()

            cfg_resp = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/config-files",
                headers=hdr,
                json={"slot_name": "app_config", "content_utf8": cfg_plain},
            )
            assert cfg_resp.status_code == 201, cfg_resp.text
            cfg_json = cfg_resp.json()
            assert cfg_json["content_sha256"] == _sha(cfg_plain.encode("utf-8"))

            # C4: 类型不匹配（把 env 密钥绑到 file 槽）拒绝
            r_kind = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "prep-kind-mismatch"},
                json={
                    "release_id": manifest.release_id,
                    "secret_refs": {"OPENAI_API_KEY": sec_env_json["secret_ref"], "tls_cert": sec_env_json["secret_ref"]},
                },
            )
            assert r_kind.status_code == 422 and r_kind.json()["code"] == "deployment_secret_kind_mismatch", r_kind.text

            # C4: 跨环境引用 & 已撤销密钥拒绝（返回 config_needed / unavailable）
            for key_name, bad_ref in (
                ("prep-cross-env", sec_other_env["secret_ref"]),
                ("prep-revoked", sec_revoked["secret_ref"]),
            ):
                r_bad = http.post(
                    f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
                    headers={**hdr, "Idempotency-Key": key_name},
                    json={"release_id": manifest.release_id, "secret_refs": {"OPENAI_API_KEY": bad_ref}},
                )
                assert r_bad.status_code == 200 and r_bad.json()["outcome"] == "config_needed", r_bad.text

            # C4: 首次上线不自动顶替缺失密钥/配置文件，需返回可选候选；显式指定后生成部署计划
            prep_implicit = http.post(
                f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "prep-implicit-denied"},
                json={"release_id": manifest.release_id, "resources": target_cap.model_dump(mode="json")},
            )
            assert prep_implicit.status_code == 200 and prep_implicit.json()["outcome"] == "config_needed", prep_implicit.text

            from modules.delivery import deployment_prepare as dp_mod
            orig_inspect = dp_mod.inspect_delivery
            dp_mod.inspect_delivery = lambda *a, **kw: (
                DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="ok"),
                DeploymentCheck(kind="archive", role="api", passed=True, code="deployment_archive_verified", detail="ok"),
            )
            try:
                prep_ok = http.post(
                    f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
                    headers={**hdr, "Idempotency-Key": "prep-auto-ok"},
                    json={
                        "release_id": manifest.release_id,
                        "secret_refs": {
                            "OPENAI_API_KEY": sec_env_json["secret_ref"],
                            "tls_cert": sec_file_json["secret_ref"],
                        },
                        "config_files": {
                            "app_config": {
                                "file_version_id": cfg_json["file_version_id"],
                                "content_sha256": cfg_json["content_sha256"],
                            },
                        },
                        "resources": target_cap.model_dump(mode="json"),
                    },
                )
                assert prep_ok.status_code == 201, prep_ok.text
                po = prep_ok.json()
                assert po["outcome"] == "planned" and po["readiness"]["ready"] is True
                plan_id = po["plan_id"]
                plan_digest = po["plan_digest"]
                plan_view = http.get(f"/api/projects/{PROJECT}/deployment-plans/{plan_id}", headers=hdr).json()
                step_rt = plan_view["plan"]["value"]["step_inputs"]["runtime_input_check"]
                assert step_rt["secret_digests"]["OPENAI_API_KEY"] == _sha(api_key_plain.encode("utf-8"))
                assert step_rt["secret_digests"]["tls_cert"] == _sha(pem_plain)
                assert step_rt["config_files"]["app_config"]["file_version_id"] == cfg_json["file_version_id"]

                # 批准计划
                from modules.delivery import deployment_application as da_mod
                orig_da_inspect = da_mod.inspect_delivery
                da_mod.inspect_delivery = dp_mod.inspect_delivery
                try:
                    appr = http.post(
                        f"/api/projects/{PROJECT}/deployment-plans/{plan_id}/approvals",
                        headers={**hdr, "Idempotency-Key": "approve-stagec"},
                        json={"plan_digest": plan_digest},
                    )
                    assert appr.status_code == 200, appr.text
                    operation_id = appr.json()["operation_id"]
                finally:
                    da_mod.inspect_delivery = orig_da_inspect

                # C5 + C2: 启动本地 /remote/v1 HTTP 通道，用真实 Channel + Backend + Docker 容器验证
                remote_http_app = create_remote_app(remote_app)
                remote_client = TestClient(remote_http_app)

                # 先用无效许可请求 bundle-inputs -> 403 remote_bundle_permit_invalid
                r_no_permit = remote_client.post(
                    f"/remote/v1/operations/{operation_id}/bundle-inputs",
                    headers={"Authorization": f"Bearer {remote_token}"},
                    json={"permit_id": "grant-invalid", "executor_instance": reg_a.executor_instance, "generation": 1},
                )
                assert r_no_permit.status_code == 403 and r_no_permit.json()["code"] == "remote_bundle_permit_invalid", r_no_permit.text

                # 轮询拿到 RemotePlan 并按 ENV-03 步骤最小范围规约依次验证 bundle-inputs
                from packages.contracts.nodes.remote_channel import (
                    RemoteBundleInputs,
                    RemoteHello,
                    RemotePermitRequest,
                    RemotePoll,
                    RemoteStepResult,
                )
                polled = remote_app.poll(SecretStr(remote_token), RemotePoll(executor_instance=reg_a.executor_instance, generation=1))
                assert polled.kind == "deployment" and polled.status == "ready" and polled.deployment is not None
                deployment = polled.deployment

                from packages.contracts.deployments.permits import (
                    ONLINE_RATE_MARGIN_PPM,
                    ONLINE_READ_ERROR_US,
                    ONLINE_SAMPLE_ERROR_US,
                    TimeMapping,
                )

                def _issue_step_permit(step_id: str, prev_results: list[RemoteStepResult]):
                    hello = RemoteHello(
                        executor_instance=reg_a.executor_instance, generation=1,
                        mapping_epoch="m-epoch-1", clock_continuity_id="clk-1", sample_nonce=uuid4().hex,
                    )
                    sample = remote_app.sample(SecretStr(remote_token), hello)
                    mapping = TimeMapping(
                        mapping_id="map-" + uuid4().hex[:12],
                        executor_instance=reg_a.executor_instance,
                        hub_incarnation=sample.hub_incarnation,
                        time_epoch=sample.time_epoch,
                        mapping_epoch=hello.mapping_epoch,
                        clock_continuity_id=hello.clock_continuity_id,
                        channel_binding_id=sample.channel_binding_id,
                        sample_nonce=hello.sample_nonce,
                        sent_mono_us=0,
                        received_mono_us=10,
                        hub_sample_us=sample.hub_sample_us,
                        hub_sample_error_us=ONLINE_SAMPLE_ERROR_US,
                        local_read_error_us=ONLINE_READ_ERROR_US,
                        relative_rate_ppm=ONLINE_RATE_MARGIN_PPM,
                    )
                    return remote_app.permit(
                        SecretStr(remote_token),
                        RemotePermitRequest(
                            operation_id=operation_id,
                            plan_digest=deployment.plan_digest,
                            step_id=step_id,
                            mapping=mapping,
                            actual_state_digest=delivery_digest(deployment.plan.expected_state),
                            predecessor_results_digest=delivery_digest(
                                [item.model_dump(mode="json") for item in prev_results],
                            ),
                        ),
                    )

                def _report_step_ok(step_id: str, step_permit) -> RemoteStepResult:
                    step_obj = next(s for s in deployment.plan.steps if s.step_id == step_id)
                    step_res = RemoteStepResult(
                        operation_id=operation_id,
                        plan_digest=deployment.plan_digest,
                        step_id=step_id,
                        input_digest=step_obj.input_digest,
                        grant_id=step_permit.grant.grant_id,
                        executor_instance=reg_a.executor_instance,
                        generation=1,
                        status="succeeded",
                        state=deployment.plan.expected_state,
                        evidence_digest=delivery_digest({"step": step_id, "op": operation_id}),
                        observed_at=datetime.now(UTC),
                    )
                    assert remote_app.report(SecretStr(remote_token), step_res)["status"] == "succeeded"
                    return step_res

                # 1) artifact_prepare 许可绝不下发业务密钥或配置文件，且传业务服务名返回 403 remote_bundle_scope_invalid
                step_results: list[RemoteStepResult] = []
                permit_art = _issue_step_permit("artifact_prepare", step_results)
                r_bundle_art = remote_client.post(
                    f"/remote/v1/operations/{operation_id}/bundle-inputs",
                    headers={"Authorization": f"Bearer {remote_token}"},
                    json={
                        "permit_id": permit_art.grant.grant_id,
                        "executor_instance": reg_a.executor_instance,
                        "generation": 1,
                    },
                )
                assert r_bundle_art.status_code == 200, r_bundle_art.text
                bundle_art = RemoteBundleInputs.model_validate(r_bundle_art.json())
                assert len(bundle_art.secrets) == 0 and len(bundle_art.config_files) == 0, bundle_art

                r_art_scope = remote_client.post(
                    f"/remote/v1/operations/{operation_id}/bundle-inputs",
                    headers={"Authorization": f"Bearer {remote_token}"},
                    json={
                        "permit_id": permit_art.grant.grant_id,
                        "executor_instance": reg_a.executor_instance,
                        "generation": 1,
                        "services": ["api"],
                    },
                )
                assert r_art_scope.status_code == 403 and r_art_scope.json()["code"] == "remote_bundle_scope_invalid", r_art_scope.text
                step_results.append(_report_step_ok("artifact_prepare", permit_art))

                # 2) runtime_input_check 许可调 bundle-inputs 返回 403 remote_bundle_permit_invalid
                permit_rt = _issue_step_permit("runtime_input_check", step_results)
                r_rt_denied = remote_client.post(
                    f"/remote/v1/operations/{operation_id}/bundle-inputs",
                    headers={"Authorization": f"Bearer {remote_token}"},
                    json={
                        "permit_id": permit_rt.grant.grant_id,
                        "executor_instance": reg_a.executor_instance,
                        "generation": 1,
                    },
                )
                assert r_rt_denied.status_code == 403 and r_rt_denied.json()["code"] == "remote_bundle_permit_invalid", r_rt_denied.text
                step_results.append(_report_step_ok("runtime_input_check", permit_rt))

                # 3) service_update 许可按服务范围返回 2 个业务密钥和 1 个配置文件，且不附带 registry_credentials
                permit = _issue_step_permit("service_update", step_results)
                for req_services in (None, ["api"]):
                    payload = {
                        "permit_id": permit.grant.grant_id,
                        "executor_instance": reg_a.executor_instance,
                        "generation": 1,
                    }
                    if req_services is not None:
                        payload["services"] = req_services
                    r_bundle = remote_client.post(
                        f"/remote/v1/operations/{operation_id}/bundle-inputs",
                        headers={"Authorization": f"Bearer {remote_token}"},
                        json=payload,
                    )
                    assert r_bundle.status_code == 200, r_bundle.text
                    bundle_obj = RemoteBundleInputs.model_validate(r_bundle.json())
                    assert len(bundle_obj.secrets) == 2 and len(bundle_obj.config_files) == 1, bundle_obj
                    assert not bundle_obj.registry_credentials, bundle_obj

                # 在真实 WSL Docker 上验证 Backend 拉取落盘（0400）+ 只读 bind 挂载 + 容器内读取 + 断网重启
                with TemporaryDirectory(prefix="stagec-node-", dir="/tmp") as node_tmp:
                    node_root = Path(node_tmp)
                    state_dir = node_root / "state"
                    state_dir.mkdir(mode=0o700)
                    with closing(remote_ledger.Ledger(state_dir, reg_a.installation_id, initialize=True)) as book:
                        docker = remote_docker.Docker(node_root / "docker-pub", "/var/run/docker.sock")
                        resources = SimpleNamespace(
                            mount=node_root,
                            parent="",
                            verify=lambda req: {"available_bytes": req.disk_bytes},
                            authorize_network=lambda net_id, ns: None,
                        )

                        class _TestChannel:
                            def bundle_inputs(self, op_id, permit_id, exec_inst, gen, *, services=None):
                                payload = {"permit_id": permit_id, "executor_instance": exec_inst, "generation": gen}
                                if services is not None:
                                    payload["services"] = list(services)
                                resp = remote_client.post(
                                    f"/remote/v1/operations/{op_id}/bundle-inputs",
                                    headers={"Authorization": f"Bearer {remote_token}"},
                                    json=payload,
                                )
                                assert resp.status_code == 200, resp.text
                                return RemoteBundleInputs.model_validate(resp.json())

                        backend = remote_backend.Backend(book, docker, resources, _TestChannel())
                        backend.validate(deployment)
                        assert not backend.has_managed_inputs(deployment)

                        # 用 service_update 许可按服务拉取并原子落盘到节点私有目录（0400）
                        backend._ensure_bundle_inputs(deployment, permit.grant.grant_id, services=("api",))
                        assert backend.has_managed_inputs(deployment)
                        for p in backend.managed_secrets_dir.iterdir():
                            assert (p.stat().st_mode & 0o777) == 0o400, oct(p.stat().st_mode)

                        # 创建网络并启动容器，验证容器内 env 密钥、只读 .pem（0400）、环境配置和内联配置
                        ns = deployment.plan.binding.namespace
                        cname = ns + "-api"
                        net_name = ns + "-application"
                        try:
                            remote_containers.prepare_storage(docker, deployment, 1, lambda *_: None)
                            cfg_files, sec_files = backend._service_file_inputs(deployment, "api")
                            remote_containers.create_service(
                                docker, resources, deployment, "api",
                                backend._environment(deployment, "api"), 1,
                                mount_base_dir=backend.directory, config_files=cfg_files, secret_files=sec_files,
                            )

                            # 检查容器内环境变量、文件内容、权限和只读挂载
                            got_env = docker.command("exec", cname, "sh", "-c", "printf %s \"$OPENAI_API_KEY\"").decode("utf-8")
                            assert got_env == api_key_plain
                            got_pem = docker.command("exec", cname, "cat", "/etc/app/certs/tls.pem")
                            assert got_pem == pem_plain
                            got_cfg = docker.command("exec", cname, "cat", "/etc/app/config.json").decode("utf-8")
                            assert got_cfg == cfg_plain
                            got_inline = docker.command("exec", cname, "cat", "/etc/app/inline-nginx.conf").decode("utf-8")
                            assert got_inline == "worker_processes 1;\n"

                            pem_mode = docker.command("exec", cname, "stat", "-c", "%a", "/etc/app/certs/tls.pem").decode("utf-8").strip()
                            assert pem_mode == "400", pem_mode
                            cfg_mode = docker.command("exec", cname, "stat", "-c", "%a", "/etc/app/config.json").decode("utf-8").strip()
                            assert cfg_mode == "444", cfg_mode

                            # 验证只读：写入必须失败
                            ro_write = subprocess.run(
                                ["docker", "exec", cname, "sh", "-c", "echo tamper >> /etc/app/certs/tls.pem"],
                                capture_output=True, text=True, check=False,
                            )
                            assert ro_write.returncode != 0

                            # 验证观测核对通过（cloudhelm.mounted_config_digest 匹配）
                            book.receive(deployment)
                            svc_step = next(s for s in deployment.plan.steps if s.step_id == "service_update")
                            book.db.execute(
                                "INSERT INTO steps VALUES (?,?,?,'g-svc','succeeded',NULL)",
                                (operation_id, "service_update", svc_step.input_digest),
                            )
                            book.db.commit()
                            obs_state = backend.observe(deployment)
                            assert not obs_state.unregistered_resources, obs_state.unregistered_resources
                            assert obs_state.services["api"].state == "running"

                            # C5 核心：断开 Hub（channel=None）后重启容器，确认无需 Hub 在线即可正常拉起且文件完好
                            backend.channel = None
                            docker.api("POST", f"/containers/{cname}/restart?t=5", expected=(204,))
                            got_env_after = docker.command("exec", cname, "sh", "-c", "printf %s \"$OPENAI_API_KEY\"").decode("utf-8")
                            got_pem_after = docker.command("exec", cname, "cat", "/etc/app/certs/tls.pem")
                            got_cfg_after = docker.command("exec", cname, "cat", "/etc/app/config.json").decode("utf-8")
                            assert got_env_after == api_key_plain and got_pem_after == pem_plain and got_cfg_after == cfg_plain
                        finally:
                            subprocess.run(["docker", "rm", "-f", cname], capture_output=True, check=False)
                            subprocess.run(["docker", "network", "rm", net_name], capture_output=True, check=False)
            finally:
                dp_mod.inspect_delivery = orig_inspect

    return {
        "c3_unconfigured_key_rejected": True,
        "c4_api_acl_bounds_kind_cross_env_revoked": True,
        "c5_bundle_inputs_permit_checked": True,
        "c2_c5_docker_ro_mounts_and_offline_restart": {
            "image": image_ref,
            "pem_mode": "0400",
            "config_mode": "0444",
            "readonly_write_blocked": True,
            "offline_restart_verified": True,
        },
    }


def _check_api_loopback_health_probe() -> bool:
    """确认纯 API 服务仅声明 /health（JSON）且根路径返回 404 时，FrontendLoopback 仍正常放行。"""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import socket
    from threading import Thread
    from unittest.mock import patch

    loopback = import_module("services.remote-agent.loopback")

    class _ApiHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), _ApiHandler)
    upstream_port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with socket.socket() as probe_sock:
        probe_sock.bind(("127.0.0.1", 0))
        relay_port = probe_sock.getsockname()[1]

    probes = [{"service": "api", "kind": "http", "path": "/health", "port": upstream_port, "status_min": 200, "status_max": 299}]
    port_spec = SimpleNamespace(host_ip="127.0.0.1", published=relay_port, target=upstream_port, protocol="tcp")
    plan = SimpleNamespace(
        binding=SimpleNamespace(binding_id="b-api", namespace="ns-api", installation_id="inst-api"),
        normalized_spec=SimpleNamespace(services={"api": SimpleNamespace(ports=(port_spec,))}),
        step_inputs={"health_verify": {"database_revision": None, "probes": probes}},
    )
    deployment = SimpleNamespace(plan=plan)
    target = loopback._Target("api", "cid-api", "net-api", ("127.0.0.1", upstream_port), ("127.0.0.1", relay_port), False)
    lb = loopback.FrontendLoopback()
    try:
        with patch.object(loopback, "_target", return_value=target):
            targets = lb.verify(None, deployment)
            assert len(targets) == 1 and relay_port in lb.active_ports("b-api")
    finally:
        lb.close()
        server.shutdown()
        server.server_close()
    return True


def main() -> int:
    c1 = _check_c1_compose_and_planning()
    c2_c5 = _run_c2_c3_c4_c5()
    loopback_api = _check_api_loopback_health_probe()
    print(json.dumps({"status": "passed", "c1": c1, **c2_c5, "loopback_api_health_probe": loopback_api}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
