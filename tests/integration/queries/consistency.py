"""查询一致性、状态聚合、分页下推与关键索引执行计划集成测试套件。

在真实隔离临时 PostgreSQL、真实分权数据库角色（api / worker / migrator）与真实 Hub HTTP API
上验证三组核心一致性检查：
1. task_stage：任务详情、任务列表、项目概览、收件箱与交付进度在 6 类历史漂移与主会话返工建议下 100% 一致；
2. overview_delivery：概览环境运行态、Release 有效性、交付终态汇总、部署计划全状态 SQL 过滤分页与收件箱截断/无 N+1；
3. index_plans：核心业务表填充真实样本并执行 ANALYZE 后，以 EXPLAIN (ANALYZE, FORMAT JSON) 确认全部关键查询命中索引。
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
import rfc8785
from sqlalchemy import func, insert, select, text, update

from database.commands import commands
from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.builds.commands import accept_build
from modules.builds.receipts import (
    _CONTENT_PROOF,
    _EXECUTION_PROOF,
    _VerifiedBuildContent,
    _VerifiedBuildObservation,
    register_verified_build_content,
    register_verified_build_observation,
)
from modules.tasks.command_support import TaskCommandContext, lock_task_access
from modules.tasks.guards import read_task
from modules.collaboration.project_inputs import create_bound_task, project_checks, register_project_inputs
from modules.tasks.records import contract_digest, reference_key, register_fact_source, register_reference
from modules.collaboration.rework import ReworkApplication, record_feedback_in_uow
from modules.tasks.tables import task_inputs, task_operation_links, tasks, work_items
from modules.queries.task_stage import load_task_stage_inputs
from modules.delivery.cancel_application import cancel_deployment
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_queries import (
    deployment_view,
    project_deployment_status,
    resolve_effective_deployment_status,
)
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
)
from modules.orchestration.remote_application import RemoteApplication
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.human_test_conclusions import archive_conclusion
from modules.integration.human_test_records import current_verification, now_utc, read_session, save_session
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_tables import merge_queue
from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from modules.operations.incident_store import persist_incident
from modules.operations.response_tables import incident_remediation_states
from modules.projects.tables import project_deliveries
from modules.releases.commands import ReleaseApplication
from modules.releases.tables import release_validations, releases, source_acceptances
from modules.releases.validity import check_release_validity
from modules.repositories.revisions import source_revision_digest
from modules.repositories.tables import repositories, source_revisions
from modules.builds.preview_profiles import describe_preview_profile
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.tables import workspaces
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.cancellation import CancelDeploymentRequest
from packages.contracts.deployments.permits import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    TimeMapping,
)
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.records import (
    EnvironmentState,
    ObservedService,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.deployments.requests import ApproveDeploymentPlanRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.integration.human_tests import (
    HumanTestConclusionRequest,
    HumanTestFeedback,
    StartHumanTestRequest,
)
from packages.contracts.integration.merge_queue import IntegrationAttempt, MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.nodes.remote_channel import (
    RemoteHello,
    RemoteObservationRequest,
    RemotePermit,
    RemotePermitRequest,
    RemotePoll,
    RemoteStepResult,
)
from packages.contracts.operations.incidents import Incident
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.projects.sources import (
    SourceRevisionRecord,
    make_source_revision_id,
    revision_git_ref,
)
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    OCI_CONFIG,
    OCI_LAYER,
    OCI_MANIFEST,
    OciDescriptor,
)
from packages.contracts.releases.build_records import (
    BuildExecutionArtifact,
    BuildExecutionObservation,
    build_artifact_record,
)
from packages.contracts.releases.build_requests import BuildDefinition, RequestBuildRequest
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.facts import (
    BUILD_VERIFIED_CHECK_ID,
    MethodMetadata,
    RegisteredReference,
    SourceMetadata,
    TaskFactSource,
)
from packages.contracts.tasks.rework import ResolveReworkRequest
from packages.contracts.workspaces.git import (
    CandidateSnapshot,
    RegisteredGitSource,
    WorkspaceBinding,
    content_digest,
)
from packages.contracts.workspaces.records import workspace_metadata_digest
from tests.fixtures.hub import _save_seed_command, guard, isolated_hub, seed_release_in_uow, services
from tests.integration.queries._support import (
    API_SCHEMA,
    DEFAULT_QUOTA,
    DualPoolAuditProbe,
    build_queries_app,
    create_draft_task,
    create_project,
    create_secret_key_file,
    create_target_and_env,
    fake_inspect_delivery,
    insert_delivery_record,
    register_synthetic_source,
)

DEFINITION_MOD = importlib.import_module("modules.builds.definition")
AUTH_MOD = importlib.import_module("services.hub-api.auth")

COMPOSE_SIMPLE = """\
name: consistency-site-app
services:
  site:
    build:
      context: ./site
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19501:8080"
    environment:
      LOG_LEVEL: "${LOG_LEVEL:-info}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_SIMPLE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "site",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

DESCRIPTOR_WITH_ACCEPTANCE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "site",
    "preview": {"mode": "none"},
    "acceptance": {
        "mode": "commands",
        "commands": [
            {
                "id": "smoke",
                "service": "site",
                "command": ["true"],
            }
        ],
    },
}

COMPOSE_WITH_DB_MIGRATION = """\
name: consistency-db-app
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: "appuser"
      POSTGRES_DB: "appdb"
      POSTGRES_PASSWORD: "${DB_PASS}"
    volumes:
      - pgdata:/var/lib/postgresql/data
  api:
    build:
      context: ./site
      dockerfile: Dockerfile
    depends_on:
      postgres:
        condition: service_started
    ports:
      - "127.0.0.1:19502:8080"
    environment:
      DATABASE_URL: "${APP_DB_URL}"
    user: "10001:10001"
volumes:
  pgdata: {}
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    DB_PASS:
      services: ["postgres"]
      kind: env
      target: environment.POSTGRES_PASSWORD
      purpose: "数据库主密码"
    APP_DB_URL:
      services: ["api"]
      kind: env
      target: environment.DATABASE_URL
      purpose: "数据库连接串"
"""

DESCRIPTOR_WITH_DB_MIGRATION = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
    "migrations": {
        "service": "api",
        "database_service": "postgres",
        "command": ["alembic", "upgrade", "head"],
        "version_command": ["alembic", "current"],
    },
}

MIGRATION_0001 = 'revision = "0001"\ndown_revision = None\n'

_RUNNING_INBOX_STAGES = frozenset({
    "starting",
    "planning",
    "developing",
    "composing",
    "verifying",
    "merging",
    "completing",
    "preparing_release",
})
_INDEX_SCAN_TYPES = frozenset({"Index Scan", "Index Only Scan", "Bitmap Index Scan"})
_CANCEL_FILTER_STATUSES = frozenset({"cancel_requested", "stopped"})


def _sha256_text(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _db_now(engine) -> datetime:
    with engine.connect() as conn:
        return conn.scalar(select(func.clock_timestamp())).astimezone(UTC)


def _make_definition(
    compose_text: str,
    descriptor_dict: dict,
    *,
    tag: str,
    migrations: dict[str, str] | None = None,
    acceptance_ref: EngineeringRef | None = None,
) -> BuildDefinition:
    files: dict[str, bytes] = {
        "compose.yaml": compose_text.encode("utf-8"),
        "cloudhelm.project.json": json.dumps(descriptor_dict, ensure_ascii=False, indent=2).encode("utf-8"),
        "site/Dockerfile": f"FROM scratch\nCOPY index.html /index.html\n# {tag}\n".encode("utf-8"),
        "site/index.html": f"<h1>{tag}</h1>\n".encode("utf-8"),
    }
    if migrations:
        for rel_path, body in migrations.items():
            files[rel_path] = body.encode("utf-8")
    if acceptance_ref is not None:
        return DEFINITION_MOD.definition_for_candidate(files, acceptance_ref, platform="linux/amd64")
    return DEFINITION_MOD.definition_for_source_revision(files, platform="linux/amd64")


def _seed_release(
    hub,
    project_id: str,
    definition: BuildDefinition,
    *,
    tag: str,
    repository_id: str | None = None,
    delivery_id: str | None = None,
):
    artifacts_spec = tuple(
        (
            role,
            _sha256_text(f"arch:{project_id}:{tag}:{role}"),
            _sha256_text(f"man:{project_id}:{tag}:{role}"),
            _sha256_text(f"cfg:{project_id}:{tag}:{role}"),
        )
        for role in sorted(definition.output_roles)
    )
    commit = hashlib.sha1(f"commit:{project_id}:{tag}".encode("utf-8")).hexdigest()
    with UnitOfWork(hub.api.normal) as uow:
        return seed_release_in_uow(
            uow,
            project_id=project_id,
            actor=hub.actor,
            definition=definition,
            artifacts_spec=artifacts_spec,
            release_tag=tag,
            repository_id=repository_id,
            source_commit=commit,
            delivery_id=delivery_id,
        )


def _seed_managed_repo_and_source(
    uow: UnitOfWork,
    actor,
    project_id: str,
    *,
    repo_id: str,
    commit_sha: str,
    target_branch: str = "refs/heads/main",
) -> tuple[RegisteredGitSource, str, EngineeringRef]:
    """在当前事务中登记托管仓库、只读源码版本以及对应的任务输入源码引用。"""
    db = uow.connection
    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
    repo_env, repo_auth = _save_seed_command(uow, actor, project_id, "seed-repository-r1", repo_id)
    source_obj = RegisteredGitSource(
        project_id=project_id,
        source_id=repo_id,
        source_revision=1,
        kind="managed_bare",
        target_branch=target_branch,
        source_prefix="",
        object_format="sha1",
        access_mode="read_write",
    )
    srev_id = make_source_revision_id(repo_id, commit_sha, "")
    db.execute(insert(repositories).values(
        repository_id=repo_id,
        project_id=project_id,
        source_revision=1,
        kind="managed_bare",
        repository_url=None,
        credential_id=None,
        target_branch=target_branch,
        subdirectory="",
        latest_source_revision_id=srev_id,
        latest_commit=commit_sha,
        source_json=source_obj.model_dump(mode="json"),
        source_digest=workspace_metadata_digest(source_obj),
        registered_by_command_id=repo_env.command_id,
        authorization_decision_id=repo_auth.decision_id,
        registered_at=now,
        updated_at=now,
    ))
    srev_env, srev_auth = _save_seed_command(uow, actor, project_id, "seed-source-rev-r1", repo_id)
    tree_id = hashlib.sha1(f"tree:{repo_id}:{commit_sha}".encode("utf-8")).hexdigest()
    manifest_digest = _sha256_text(f"manifest:{repo_id}:{commit_sha}")
    rev_record = SourceRevisionRecord(
        source_revision_id=srev_id,
        project_id=project_id,
        repository_id=repo_id,
        branch=target_branch,
        commit_sha=commit_sha,
        subdirectory="",
        tree_id=tree_id,
        file_manifest_digest=manifest_digest,
        git_ref=revision_git_ref(srev_id),
        origin_kind="git_url",
        origin_operation_id=None,
        created_at=now,
    )
    db.execute(insert(source_revisions).values(
        source_revision_id=srev_id,
        project_id=project_id,
        repository_id=repo_id,
        branch=rev_record.branch,
        commit_sha=rev_record.commit_sha,
        subdirectory=rev_record.subdirectory,
        tree_id=rev_record.tree_id,
        file_manifest_digest=rev_record.file_manifest_digest,
        git_ref=rev_record.git_ref,
        origin_kind=rev_record.origin_kind,
        origin_operation_id=None,
        value_json=rev_record.model_dump(mode="json"),
        digest=source_revision_digest(rev_record),
        command_id=srev_env.command_id,
        authorization_decision_id=srev_auth.decision_id,
        created_at=now,
    ))

    source_meta = SourceMetadata(commit=commit_sha)
    source_bytes = rfc8785.dumps(source_meta.model_dump(mode="json"))
    source_ref = EngineeringRef(
        kind="source",
        object_id=repo_id,
        revision=commit_sha,
        authority="projects",
        digest="sha256:" + hashlib.sha256(source_bytes).hexdigest(),
        digest_algorithm="sha256",
    )
    method_meta = MethodMetadata(description="一致性测试源码登记")
    method_ref = EngineeringRef(
        kind="method",
        object_id=f"{repo_id}-method",
        revision="1",
        authority="projects",
        digest=contract_digest(method_meta),
        digest_algorithm="sha256",
    )
    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    archive = authorize_current(uow, actor, resource, "fact.archive")
    register_fact_source(
        db,
        TaskFactSource(
            project_id=project_id,
            source_id=f"{repo_id}-provider",
            producer_domain="projects",
            authority="projects",
            principal=actor.principal,
            purpose="product",
            method_ref=method_ref,
        ),
        authorization=manage.envelope,
    )
    register_reference(
        db,
        RegisteredReference(
            project_id=project_id,
            registration_id=f"{repo_id}-reg-1",
            source_id=f"{repo_id}-provider",
            source_record_id=f"{repo_id}-1",
            reference=source_ref,
            metadata=source_meta,
            observed_at_utc=now,
        ),
        source_bytes=source_bytes,
        authorization=archive.envelope,
    )
    return source_obj, srev_id, source_ref


def _register_verified_candidate_build(
    uow: UnitOfWork,
    actor,
    project_id: str,
    *,
    task_row,
    input_set_ref: EngineeringRef,
    candidate_id: str,
    definition: BuildDefinition,
    tag: str,
) -> tuple[str, str]:
    """为集成候选发起真实构建并落库制品内容与执行观测，返回 (build_operation_id, build_run_id)。"""
    now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
    req = RequestBuildRequest(
        source_kind="candidate",
        task_id=task_row["task_id"],
        candidate_id=candidate_id,
        expected_version=int(task_row["version"]),
        expected_control_revision=int(task_row["control_revision"]),
        expected_input_validity_revision=int(task_row["input_validity_revision"]),
        input_set_ref=input_set_ref,
        definition=definition,
        build_args={},
    )
    accepted = accept_build(
        uow,
        actor,
        project_id,
        req,
        idempotency_key=f"cand-build-{tag}-{uuid4().hex[:8]}",
        enqueue_operation=None,
    )
    assert accepted.status_code == 202 and accepted.body.outcome == "accepted", (
        accepted.status_code,
        accepted.body,
    )
    build_op_id = accepted.body.operation_id
    build_run_id = accepted.body.build_run_id
    b_input_digest = accepted.body.build_input_digest
    b_phys_digest = accepted.body.request_digest

    contents: list[ArtifactContent] = []
    artifact_records = []
    exec_artifacts = []
    for role in sorted(definition.output_roles):
        arch = _sha256_text(f"cand-arch:{project_id}:{tag}:{role}")
        man = _sha256_text(f"cand-man:{project_id}:{tag}:{role}")
        cfg = _sha256_text(f"cand-cfg:{project_id}:{tag}:{role}")
        lay = _sha256_text(f"cand-lay:{project_id}:{tag}:{role}")
        sid = "oci-" + arch.removeprefix("sha256:")
        content_obj = ArtifactContent(
            storage_id=sid,
            archive_digest=arch,
            archive_bytes=2048,
            platform=definition.platform,
            manifest=OciDescriptor(media_type=OCI_MANIFEST, digest=man, size_bytes=256),
            config=OciDescriptor(media_type=OCI_CONFIG, digest=cfg, size_bytes=256),
            image_id=cfg,
            layers=(OciDescriptor(media_type=OCI_LAYER, digest=lay, size_bytes=512),),
        )
        contents.append(content_obj)
        artifact_records.append(build_artifact_record(role, content_obj))
        exec_artifacts.append(
            BuildExecutionArtifact(
                role=role,
                storage_id=sid,
                manifest_digest=man,
                config_digest=cfg,
                loaded_image_id=cfg,
                docker_identity_kind="oci_config",
                platform=definition.platform,
            )
        )
    register_verified_build_content(
        uow,
        build_op_id,
        _VerifiedBuildContent(
            operation_id=build_op_id,
            build_input_digest=b_input_digest,
            artifacts=tuple(artifact_records),
            observed_at=now,
            _proof=_CONTENT_PROOF,
            contents=tuple(contents),
        ),
        actor=actor,
    )
    method_ref = EngineeringRef(
        kind="method",
        object_id=f"cand-build-method-{tag}",
        revision="1",
        authority="execution",
        digest=_sha256_text(f"cand-build-method:{tag}"),
        digest_algorithm="sha256",
    )
    obs = BuildExecutionObservation(
        observation_id="obs-" + uuid4().hex,
        operation_id=build_op_id,
        request_digest=b_phys_digest,
        build_input_digest=b_input_digest,
        executor_instance_id="consistency-builder",
        executor_generation=1,
        closure="ended_reconciled",
        exit_code=0,
        artifacts=tuple(exec_artifacts),
        method_ref=method_ref,
        observed_at=now,
    )
    register_verified_build_observation(
        uow,
        build_op_id,
        _VerifiedBuildObservation(observation=obs, _proof=_EXECUTION_PROOF),
        actor=actor,
    )
    return build_op_id, build_run_id


def _append_merged_build_round(
    hub,
    admin,
    project_id: str,
    *,
    task_id: str,
    input_set_ref: EngineeringRef,
    ws_binding: WorkspaceBinding,
    repo_source: RegisteredGitSource,
    acceptance_ref: EngineeringRef,
    tag: str,
    merge_created_at: datetime | None = None,
) -> SimpleNamespace:
    """在任务上落库一轮已合入的合并队列记录与对应已验证集成构建。"""
    now = merge_created_at or _db_now(hub.api.normal)
    dev_commit = hashlib.sha1(f"dev:{tag}:{uuid4().hex}".encode("utf-8")).hexdigest()
    merged_commit = hashlib.sha1(f"merged:{tag}:{uuid4().hex}".encode("utf-8")).hexdigest()
    attempt_id = f"merge-attempt-{tag}-{uuid4().hex[:8]}"
    suffix = content_digest(attempt_id.encode("utf-8"))[7:]
    int_candidate_id = "integration-candidate-" + suffix
    int_storage_id = "candidate-" + suffix
    entry_id = f"merge-entry-{tag}-{uuid4().hex[:8]}"

    dev_candidate = CandidateSnapshot(
        binding=ws_binding,
        source_revision_id=ws_binding.source_revision_id,
        candidate_kind="workspace_candidate",
        candidate_id=f"candidate-{tag}-{uuid4().hex[:8]}",
        candidate_commit=dev_commit,
        parent_commit=ws_binding.base_commit,
        freeze_operation_id=f"freeze-{tag}-{uuid4().hex[:8]}",
        storage_id="candidate-" + hashlib.sha256(f"dev-st:{tag}:{uuid4().hex}".encode("utf-8")).hexdigest(),
        manifest_digest=_sha256_text(f"dev-mf:{tag}:{uuid4().hex}"),
    )
    int_candidate = CandidateSnapshot(
        binding=ws_binding,
        source_revision_id=ws_binding.source_revision_id,
        candidate_kind="integration_candidate",
        candidate_id=int_candidate_id,
        candidate_commit=merged_commit,
        parent_commit=ws_binding.base_commit,
        freeze_operation_id=attempt_id,
        storage_id=int_storage_id,
        manifest_digest=_sha256_text(f"int-mf:{tag}:{uuid4().hex}"),
    )

    with UnitOfWork(hub.api.normal) as uow:
        task_row = read_task(uow.connection, task_id, for_update=True)
        merge_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-merge-r1", tag)
        entry = MergeQueueEntry(
            entry_id=entry_id,
            command_id=merge_env.command_id,
            project_id=project_id,
            task_id=task_id,
            version=int(task_row["version"]),
            control_revision=int(task_row["control_revision"]),
            input_validity_revision=int(task_row["input_validity_revision"]),
            source_input_set_ref=input_set_ref,
            source=repo_source,
            candidate=dev_candidate,
            state="awaiting_evidence",
            attempt_id=attempt_id,
            acceptance_mode="none",
            created_at=now,
        )
        uow.connection.execute(insert(merge_queue).values(
            entry_id=entry_id,
            project_id=project_id,
            source_id=repo_source.source_id,
            target_branch=repo_source.target_branch,
            task_id=task_id,
            state="awaiting_evidence",
            record_json=entry.model_dump(mode="json"),
            created_at=now,
        ))
        attempt = IntegrationAttempt(
            attempt_id=attempt_id,
            entry_id=entry_id,
            project_id=project_id,
            task_id=task_id,
            base_commit=ws_binding.base_commit,
            candidate_commit=dev_commit,
            state="prepared",
            snapshot=int_candidate,
        )
        uow.connection.execute(insert(event_log).values(
            event_id=attempt_id,
            command_id=merge_env.command_id,
            project_id=project_id,
            aggregate_kind="integration",
            aggregate_id=entry_id,
            aggregate_version=1,
            event_type="integration.prepared",
            schema_version="project-merge-r2",
            payload=attempt.model_dump(mode="json"),
            created_at=now,
        ))
        definition = _make_definition(
            COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag=tag, acceptance_ref=acceptance_ref,
        )
        build_op_id, build_run_id = _register_verified_candidate_build(
            uow,
            hub.actor,
            project_id,
            task_row=task_row,
            input_set_ref=input_set_ref,
            candidate_id=int_candidate_id,
            definition=definition,
            tag=tag,
        )
        apply_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-merge-apply-r1", tag)
        merged_entry = entry.model_copy(update={
            "state": "merged",
            "build_operation_id": build_op_id,
            "apply_command_id": apply_env.command_id,
        })
        uow.connection.execute(
            update(merge_queue)
            .where(merge_queue.c.entry_id == entry_id)
            .values(state="merged", record_json=merged_entry.model_dump(mode="json"))
        )
        uow.connection.execute(
            update(work_items)
            .where(work_items.c.task_id == task_id, work_items.c.work_item_id == ws_binding.work_item_id)
            .values(state="submitted")
        )

    if merge_created_at is not None:
        with UnitOfWork(admin) as uow:
            uow.connection.execute(
                update(merge_queue)
                .where(merge_queue.c.entry_id == entry_id)
                .values(created_at=merge_created_at)
            )
            uow.connection.execute(
                update(event_log)
                .where(event_log.c.event_id == attempt_id)
                .values(created_at=merge_created_at)
            )

    return SimpleNamespace(
        entry_id=entry_id,
        attempt_id=attempt_id,
        build_operation_id=build_op_id,
        build_run_id=build_run_id,
        integration_candidate_id=int_candidate_id,
        developer_candidate=dev_candidate,
        merged_commit=merged_commit,
    )


def _create_merged_task_fixture(
    hub,
    admin,
    project_id: str,
    project_rev: int,
    repo_source: RegisteredGitSource,
    source_revision_id: str,
    source_ref: EngineeringRef,
    *,
    title: str,
    tag: str,
    human_test: str = "disabled",
    skip_allowed: bool = False,
    merge_created_at: datetime | None = None,
    with_delivery: bool = True,
) -> SimpleNamespace:
    """创建一个已绑定输入、已启动、存在工作区且已完成首轮合入与集成构建的活跃任务。"""
    with UnitOfWork(hub.api.normal) as uow:
        created = create_bound_task(
            uow,
            hub.actor,
            project_id,
            project_rev,
            tag,
            source_ref,
            project_checks(None),
            title=title,
            goal=f"目标：{title}",
            budget={"amount": "2", "currency": "USD"},
            human_test=human_test,
            skip_allowed=skip_allowed,
            client=hub.client,
        )
        task_id = created.task.task_id
        wi_id = uow.connection.scalar(
            select(work_items.c.work_item_id).where(work_items.c.task_id == task_id).limit(1)
        )
        assert wi_id is not None
        ws_env, ws_auth = _save_seed_command(uow, hub.actor, project_id, "seed-workspace-r1", tag)
        ws_binding = WorkspaceBinding(
            workspace_id=f"ws-{tag}-{uuid4().hex[:8]}",
            project_id=project_id,
            task_id=task_id,
            work_item_id=wi_id,
            owner_user_id=hub.actor.principal.subject_id,
            source_id=repo_source.source_id,
            source_revision=repo_source.source_revision,
            source_revision_id=source_revision_id,
            base_commit=source_ref.revision,
            workspace_revision=1,
            write_generation=1,
        )
        uow.connection.execute(insert(workspaces).values(
            workspace_id=ws_binding.workspace_id,
            project_id=project_id,
            task_id=task_id,
            work_item_id=wi_id,
            owner_user_id=ws_binding.owner_user_id,
            source_id=ws_binding.source_id,
            source_revision=ws_binding.source_revision,
            source_revision_id=ws_binding.source_revision_id,
            base_commit=ws_binding.base_commit,
            workspace_revision=ws_binding.workspace_revision,
            write_generation=ws_binding.write_generation,
            binding_json=ws_binding.model_dump(mode="json"),
            binding_digest=workspace_metadata_digest(ws_binding),
            created_by_command_id=ws_env.command_id,
            authorization_decision_id=ws_auth.decision_id,
        ))
        delivery_id: str | None = None
        if with_delivery:
            delivery_id = f"dlv-{tag}-{uuid4().hex[:8]}"
            insert_delivery_record(
                uow,
                hub.actor,
                delivery_id=delivery_id,
                project_id=project_id,
                origin="requirement",
                task_id=task_id,
                source_id=repo_source.source_id,
                source_revision_id=source_revision_id,
                source_commit=source_ref.revision,
                target_branch=repo_source.target_branch,
                project_revision=project_rev,
                policy=DeliveryPolicy(
                    target_branch="main",
                    auto_deploy=False,
                    default_resources=DEFAULT_QUOTA,
                    monitoring="disabled",
                ).model_dump(mode="json"),
                binding_ids=[],
                tag=f"dlv-{tag}",
            )

    tview = hub.tasks.query(hub.actor, task_id)
    round_info = _append_merged_build_round(
        hub,
        admin,
        project_id,
        task_id=task_id,
        input_set_ref=created.input_set_ref,
        ws_binding=ws_binding,
        repo_source=repo_source,
        acceptance_ref=tview.declaration.acceptance_assets_ref,
        tag=f"{tag}-r1",
        merge_created_at=merge_created_at,
    )
    return SimpleNamespace(
        task_id=task_id,
        delivery_id=delivery_id,
        work_item_id=wi_id,
        input_set_ref=created.input_set_ref,
        acceptance_ref=tview.declaration.acceptance_assets_ref,
        ws_binding=ws_binding,
        round1=round_info,
    )


def _insert_finished_task_job(
    hub,
    project_id: str,
    task_id: str,
    *,
    state: str,
    reason_code: str,
    finished_at: datetime,
    action: str = "task.after_agent_run",
    tag: str,
) -> str:
    """在 autopilot_jobs 写入一条绑定任务当前版本的已结束自动推进作业。"""
    with UnitOfWork(hub.api.normal) as uow:
        task_row = read_task(uow.connection, task_id)
        env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-autopilot-r1", tag)
        wf_id = f"wf-{tag}-{uuid4().hex[:8]}"
        uow.connection.execute(insert(autopilot_jobs).values(
            workflow_id=wf_id,
            dedupe_key=f"dedupe-{tag}-{uuid4().hex[:8]}",
            action=action,
            subject_kind="task",
            subject_id=task_id,
            project_id=project_id,
            source_command_id=env.command_id,
            expected_permission_revision=1,
            expected_control_revision=int(task_row["control_revision"]),
            expected_input_validity_revision=int(task_row["input_validity_revision"]),
            request_digest=_sha256_text(wf_id),
            state=state,
            reason_code=reason_code,
            attempts=1,
            created_at=finished_at - timedelta(seconds=5),
            finished_at=finished_at,
        ))
    return wf_id


def _assert_task_views_consistent(
    api: TestClient,
    project_id: str,
    task_id: str,
    *,
    expected_stage: str,
    expected_attention_kind: str | None = None,
    expected_attention_code: str | None = None,
    delivery_id: str | None = None,
    expected_delivery_current_state: str | None = None,
    expected_delivery_reason: str | None = None,
) -> dict[str, object]:
    """交叉核对详情、列表、收件箱、概览及交付进度视图，断言全部关键字段 100% 一致。"""
    detail_resp = api.get(f"/api/tasks/{task_id}")
    assert detail_resp.status_code == 200, (task_id, detail_resp.status_code, detail_resp.text)
    detail = detail_resp.json()

    list_resp = api.get(f"/api/projects/{project_id}/tasks", params={"limit": 100})
    assert list_resp.status_code == 200, (list_resp.status_code, list_resp.text)
    listed = next((item for item in list_resp.json()["items"] if item["task_id"] == task_id), None)
    assert listed is not None, f"任务列表缺少任务 {task_id}"

    inbox_resp = api.get(f"/api/projects/{project_id}/inbox")
    assert inbox_resp.status_code == 200, (inbox_resp.status_code, inbox_resp.text)
    inbox = inbox_resp.json()

    overview_resp = api.get(f"/api/projects/{project_id}/overview")
    assert overview_resp.status_code == 200, (overview_resp.status_code, overview_resp.text)
    overview = overview_resp.json()
    assert overview["counts"]["tasks_total"] >= len(list_resp.json()["items"])

    assert detail["state"] == listed["state"], (task_id, detail["state"], listed["state"])
    assert detail["stage"] == listed["stage"] == expected_stage, (
        task_id,
        detail["stage"],
        listed["stage"],
        expected_stage,
    )
    assert detail["attention"] == listed["attention"], (
        task_id,
        detail["attention"],
        listed["attention"],
    )
    if expected_attention_kind is None:
        assert detail["attention"] is None, (task_id, detail["attention"])
    else:
        assert detail["attention"] is not None, (task_id, "预期存在 attention")
        assert detail["attention"]["kind"] == expected_attention_kind, (
            task_id,
            detail["attention"],
            expected_attention_kind,
        )
        if expected_attention_code is not None:
            assert detail["attention"]["code"] == expected_attention_code, (
                task_id,
                detail["attention"],
                expected_attention_code,
            )

    pipes = {item["task_id"]: item for item in inbox["running_pipelines"]}
    atts = {item["task_id"]: item for item in inbox["task_attentions"]}
    hts = {item["task_id"]: item for item in inbox["human_tests"]}

    if detail["stage"] == "needs_attention" and detail["attention"] is not None:
        if detail["attention"]["kind"] == "human_test":
            assert task_id in hts, (task_id, "收件箱 human_tests 缺少任务", inbox)
            assert task_id not in atts and task_id not in pipes, (task_id, inbox)
            assert hts[task_id]["summary"] == detail["attention"]["summary"]
            assert hts[task_id]["delivery_id"] == detail["delivery_id"]
        else:
            assert task_id in atts, (task_id, "收件箱 task_attentions 缺少任务", inbox)
            assert task_id not in pipes, (task_id, inbox)
            assert atts[task_id]["attention"] == detail["attention"], (
                task_id,
                atts[task_id]["attention"],
                detail["attention"],
            )
            assert atts[task_id]["delivery_id"] == detail["delivery_id"]
    elif detail["stage"] in _RUNNING_INBOX_STAGES:
        assert task_id in pipes, (task_id, "收件箱 running_pipelines 缺少任务", inbox)
        assert task_id not in atts, (task_id, inbox)
        assert pipes[task_id]["stage"] == detail["stage"]
        assert pipes[task_id]["state"] == detail["state"]
    elif detail["stage"] == "awaiting_reply":
        assert task_id not in pipes and task_id not in atts and task_id not in hts, (task_id, inbox)

    progress = None
    if delivery_id is not None:
        assert detail["delivery_id"] == listed["delivery_id"] == delivery_id, (
            detail["delivery_id"],
            listed["delivery_id"],
            delivery_id,
        )
        prog_resp = api.get(f"/api/projects/{project_id}/deliveries/{delivery_id}")
        assert prog_resp.status_code == 200, (delivery_id, prog_resp.status_code, prog_resp.text)
        progress = prog_resp.json()
        assert progress["task_id"] == task_id and progress["task_state"] == detail["state"]
        if expected_delivery_current_state is not None:
            assert progress["current"] is not None, (delivery_id, progress)
            assert progress["current"]["state"] == expected_delivery_current_state, progress["current"]
        if expected_delivery_reason is not None:
            assert progress["current"] is not None, (delivery_id, progress)
            assert progress["current"]["reason_code"] == expected_delivery_reason, progress["current"]

    return {"detail": detail, "listed": listed, "inbox": inbox, "overview": overview, "progress": progress}


def _send_observation(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    binding_id: str,
    state: EnvironmentState,
    *,
    reconciled: bool = True,
    observed_at: datetime | None = None,
) -> TargetObservation:
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:20],
        binding_id=binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=reconciled,
        state=state,
        observed_at=observed_at or (_db_now(remote.engine) - timedelta(milliseconds=50)),
    )
    remote.observe(SecretStr(token), RemoteObservationRequest(observation=obs))
    return obs


def _make_time_mapping(remote: RemoteApplication, token: str, target: TargetRegistration) -> TimeMapping:
    hello = RemoteHello(
        executor_instance=target.executor_instance,
        generation=target.generation,
        mapping_epoch="map-1",
        clock_continuity_id="clk-1",
        sample_nonce=secrets.token_hex(16),
    )
    sample = remote.sample(SecretStr(token), hello)
    return TimeMapping(
        mapping_id="mapping-" + secrets.token_hex(6),
        executor_instance=target.executor_instance,
        hub_incarnation=sample.hub_incarnation,
        time_epoch=sample.time_epoch,
        mapping_epoch=hello.mapping_epoch,
        clock_continuity_id=hello.clock_continuity_id,
        channel_binding_id=sample.channel_binding_id,
        sample_nonce=hello.sample_nonce,
        sent_mono_us=1000,
        received_mono_us=1100,
        hub_sample_us=sample.hub_sample_us,
        hub_sample_error_us=ONLINE_SAMPLE_ERROR_US,
        local_read_error_us=ONLINE_READ_ERROR_US,
        relative_rate_ppm=ONLINE_RATE_MARGIN_PPM,
    )


def _issue_step_permit(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    deployment,
    step_id: str,
    state: EnvironmentState,
    predecessors: list[RemoteStepResult],
) -> RemotePermit:
    _send_observation(remote, token, target, deployment.plan.binding.binding_id, state)
    mapping = _make_time_mapping(remote, token, target)
    pred_payloads = [item.model_dump(mode="json") for item in predecessors]
    req = RemotePermitRequest(
        operation_id=deployment.operation_id,
        plan_digest=deployment.plan_digest,
        step_id=step_id,
        mapping=mapping,
        actual_state_digest=delivery_digest(state),
        predecessor_results_digest=delivery_digest(pred_payloads),
    )
    return remote.permit(SecretStr(token), req)


def _build_post_deploy_state(
    deployment,
    *,
    environment_revision: int,
    database_revision: str | None = None,
) -> EnvironmentState:
    plan = deployment.plan
    su = plan.step_inputs["service_update"]
    hv = plan.step_inputs["health_verify"]
    init_services = set(hv.get("init_services") or ())
    downtime = set(su.get("downtime_services") or ())
    prev_services = dict(plan.expected_state.services)
    svc_cfg_digests = su.get("service_config_digests") or {}
    new_services: dict[str, ObservedService] = {}
    for role, svc_spec in plan.normalized_spec.services.items():
        manifest_digest = svc_spec.image.partition("@")[2]
        loaded_id = su["expected_loaded_image_ids"][role]
        cfg_digest = su["expected_config_digests"][role]
        state_val = "completed" if role in init_services else "running"
        if role not in downtime and role in prev_services:
            new_services[role] = prev_services[role].model_copy(update={"state": state_val})
        else:
            new_services[role] = ObservedService(
                state=state_val,
                docker_identity_kind=plan.docker_identity_kind,
                loaded_image_id=loaded_id,
                manifest_digest=manifest_digest,
                config_digest=cfg_digest,
                operation_id=deployment.operation_id,
                release_id=plan.release_id,
                config_revision_id=plan.configuration.configuration.config_revision_id,
                service_config_digest=svc_cfg_digests.get(role),
            )
    resolved_db_rev = database_revision if database_revision is not None else hv.get("database_revision")
    return EnvironmentState(
        environment_revision=environment_revision,
        release_id=plan.release_id,
        config_revision_id=plan.configuration.configuration.config_revision_id,
        database_revision=resolved_db_rev,
        services=new_services,
    )


def _complete_deployment(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    deployment,
) -> EnvironmentState:
    plan = deployment.plan
    cur_state = plan.expected_state
    predecessors: list[RemoteStepResult] = []
    target_rev = plan.expected_state.environment_revision + 1
    health_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    ts = _db_now(remote.engine)

    for step in plan.steps:
        permit = _issue_step_permit(remote, token, target, deployment, step.step_id, cur_state, predecessors)
        assert permit.grant is not None, (step.step_id, permit)
        next_state = cur_state
        extra: dict[str, object] = {}
        if step.kind == "database_prepare":
            prep = plan.step_inputs["database_prepare"]
            db_role = prep["database_service"]
            if prep["mode"] == "init":
                upd = plan.step_inputs["service_update"]
                manifest_digest = plan.normalized_spec.services[db_role].image.partition("@")[2]
                svcs = dict(cur_state.services)
                svcs[db_role] = ObservedService(
                    manifest_digest=manifest_digest,
                    config_digest=upd["expected_config_digests"][db_role],
                    loaded_image_id=prep["expected_loaded_image_id"],
                    docker_identity_kind=plan.docker_identity_kind,
                    state="running",
                    operation_id=deployment.operation_id,
                    release_id=plan.release_id,
                    config_revision_id=plan.configuration.configuration.config_revision_id,
                    service_config_digest=prep.get("service_config_digest"),
                )
                next_state = cur_state.model_copy(update={"services": svcs})
        elif step.kind == "database_migrate":
            target_db = plan.step_inputs["database_migrate"]["target_database_revision"]
            next_state = cur_state.model_copy(update={"database_revision": target_db})
            extra = {
                "database_operation_id": deployment.operation_id,
                "database_input_digest": step.input_digest,
                "database_postchecks": ("alembic_current_matches",),
            }
        elif step.kind == "service_update":
            next_state = _build_post_deploy_state(
                deployment, environment_revision=target_rev, database_revision=health_db_rev,
            )
        elif step.kind == "health_verify":
            next_state = _build_post_deploy_state(
                deployment, environment_revision=target_rev, database_revision=health_db_rev,
            )
            extra = {
                "health_started_at": ts - timedelta(seconds=35),
                "health_finished_at": ts,
                "health_samples": 3,
            }

        res = RemoteStepResult(
            operation_id=deployment.operation_id,
            plan_digest=deployment.plan_digest,
            step_id=step.step_id,
            input_digest=step.input_digest,
            grant_id=permit.grant.grant_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            status="succeeded",
            state=next_state,
            evidence_digest=delivery_digest({"op": deployment.operation_id, "step": step.step_id}),
            observed_at=ts,
            **extra,
        )
        remote.report(SecretStr(token), res)
        predecessors.append(res)
        cur_state = next_state

    _send_observation(remote, token, target, plan.binding.binding_id, cur_state)
    return cur_state


def _drive_plan_to_state(
    hub,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    project_id: str,
    binding_id: str,
    target: TargetRegistration,
    token: str,
    release_id: str,
    *,
    desired_status: str,
    key: str,
    delivery_id: str | None = None,
    parameters: dict[str, str] | None = None,
    secret_refs: dict[str, str] | None = None,
    base_state: EnvironmentState | None = None,
) -> tuple[str, str | None, EnvironmentState]:
    """通过真实准备、审批、领单、步骤上报与取消接口将部署计划推进到目标状态。"""
    cur_state = base_state or EnvironmentState(environment_revision=0)
    _send_observation(remote, token, target, binding_id, cur_state)
    prep = delivery_app.prepare_deployment(
        hub.actor,
        project_id,
        binding_id,
        PrepareDeploymentRequest(
            release_id=release_id,
            delivery_id=delivery_id,
            parameters=parameters or {},
            secret_refs=secret_refs or {},
            resources=DEFAULT_QUOTA,
        ),
        idempotency_key=f"prep-{key}",
    )
    assert prep.status_code == 201 and prep.body.outcome == "planned", (key, prep.status_code, prep.body)
    plan_id = prep.body.plan_id
    plan_digest = prep.body.plan_digest
    if desired_status == "approval_pending":
        return plan_id, None, cur_state

    appr = delivery_app.command(
        hub.actor,
        project_id,
        ApproveDeploymentPlanRequest(plan_digest=plan_digest, delivery_id=delivery_id),
        idempotency_key=f"appr-{key}",
        target_id=plan_id,
    )
    assert appr.status_code == 200 and appr.body.outcome == "approved", (key, appr.status_code, appr.body)
    op_id = appr.body.operation_id
    assert op_id is not None

    if desired_status == "awaiting_remote_agent":
        return plan_id, op_id, cur_state

    if desired_status == "stopped":
        cancel_res = cancel_deployment(
            hub.api.control,
            hub.actor,
            project_id,
            op_id,
            CancelDeploymentRequest(
                plan_digest=plan_digest,
                expected_control_revision=cur_state.environment_revision + 1,
            ),
            idempotency_key=f"cancel-{key}",
        )
        assert cancel_res.status == "stopped", cancel_res
        return plan_id, op_id, cur_state

    polled = remote.poll(
        SecretStr(token),
        RemotePoll(executor_instance=target.executor_instance, generation=target.generation),
    )
    assert polled.kind == "deployment" and polled.deployment is not None, (key, polled)
    dep = polled.deployment
    assert dep.operation_id == op_id

    if desired_status == "succeeded":
        final_state = _complete_deployment(remote, token, target, dep)
        return plan_id, op_id, final_state

    ts = _db_now(remote.engine)
    predecessors: list[RemoteStepResult] = []
    steps = dep.plan.steps
    first_step = steps[0]

    if desired_status == "execution_registered":
        permit = _issue_step_permit(remote, token, target, dep, first_step.step_id, cur_state, predecessors)
        assert permit.grant is not None
        return plan_id, op_id, cur_state

    if desired_status == "cancel_requested":
        permit = _issue_step_permit(remote, token, target, dep, first_step.step_id, cur_state, predecessors)
        assert permit.grant is not None
        cancel_res = cancel_deployment(
            hub.api.control,
            hub.actor,
            project_id,
            op_id,
            CancelDeploymentRequest(
                plan_digest=plan_digest,
                expected_control_revision=cur_state.environment_revision + 1,
            ),
            idempotency_key=f"cancel-{key}",
        )
        assert cancel_res.status == "cancel_requested", cancel_res
        return plan_id, op_id, cur_state

    if desired_status == "failed_known":
        permit = _issue_step_permit(remote, token, target, dep, first_step.step_id, cur_state, predecessors)
        assert permit.grant is not None
        remote.report(
            SecretStr(token),
            RemoteStepResult(
                operation_id=op_id,
                plan_digest=plan_digest,
                step_id=first_step.step_id,
                input_digest=first_step.input_digest,
                grant_id=permit.grant.grant_id,
                executor_instance=target.executor_instance,
                generation=target.generation,
                status="failed_known",
                reason_code="remote_step_execution_error",
                state=cur_state,
                evidence_digest=delivery_digest({"op": op_id, "step": first_step.step_id, "failed": True}),
                observed_at=ts,
            ),
        )
        return plan_id, op_id, cur_state

    if desired_status == "needs_reconciliation":
        permit = _issue_step_permit(remote, token, target, dep, first_step.step_id, cur_state, predecessors)
        assert permit.grant is not None
        remote.report(
            SecretStr(token),
            RemoteStepResult(
                operation_id=op_id,
                plan_digest=plan_digest,
                step_id=first_step.step_id,
                input_digest=first_step.input_digest,
                grant_id=permit.grant.grant_id,
                executor_instance=target.executor_instance,
                generation=target.generation,
                status="unknown",
                reason_code="remote_step_result_unconfirmed",
                state=cur_state,
                evidence_digest=delivery_digest({"op": op_id, "step": first_step.step_id, "unknown": True}),
                observed_at=ts,
            ),
        )
        return plan_id, op_id, cur_state

    if desired_status == "partially_applied":
        for step in steps:
            permit = _issue_step_permit(remote, token, target, dep, step.step_id, cur_state, predecessors)
            assert permit.grant is not None
            if step.step_id == "service_update":
                remote.report(
                    SecretStr(token),
                    RemoteStepResult(
                        operation_id=op_id,
                        plan_digest=plan_digest,
                        step_id=step.step_id,
                        input_digest=step.input_digest,
                        grant_id=permit.grant.grant_id,
                        executor_instance=target.executor_instance,
                        generation=target.generation,
                        status="failed_known",
                        reason_code="remote_service_update_failed",
                        state=cur_state,
                        evidence_digest=delivery_digest({"op": op_id, "step": step.step_id, "partial": True}),
                        observed_at=ts,
                    ),
                )
                return plan_id, op_id, cur_state
            step_res = RemoteStepResult(
                operation_id=op_id,
                plan_digest=plan_digest,
                step_id=step.step_id,
                input_digest=step.input_digest,
                grant_id=permit.grant.grant_id,
                executor_instance=target.executor_instance,
                generation=target.generation,
                status="succeeded",
                state=cur_state,
                evidence_digest=delivery_digest({"op": op_id, "step": step.step_id}),
                observed_at=ts,
            )
            remote.report(SecretStr(token), step_res)
            predecessors.append(step_res)
        raise AssertionError("部署计划缺少 service_update 步骤")

    raise ValueError(f"不支持的目标部署状态：{desired_status}")


def _paginate_all(
    client: TestClient,
    path: str,
    *,
    limit: int,
    id_field: str,
    extra_params: dict[str, object] | None = None,
) -> tuple[list[dict], int, int]:
    """沿游标翻完整条分页接口，返回 (全部条目列表, 页数, 首屏 total_count)。"""
    all_items: list[dict] = []
    pages = 0
    cursor = None
    first_total = -1
    while True:
        params: dict[str, object] = {"limit": limit}
        if extra_params:
            params.update(extra_params)
        if cursor is not None:
            params["after"] = cursor
        resp = client.get(path, params=params)
        assert resp.status_code == 200, (path, params, resp.status_code, resp.text)
        body = resp.json()
        if first_total < 0:
            first_total = int(body.get("total_count", -1))
        items = body["items"]
        assert len(items) <= limit, (path, len(items), limit)
        all_items.extend(items)
        pages += 1
        cursor = body.get("next_cursor")
        if cursor is None:
            break
        assert pages <= 50, f"分页循环异常超过 50 页：{path}"
    ids = [item[id_field] for item in all_items]
    assert len(ids) == len(set(ids)), f"{path} 分页出现重复项"
    return all_items, pages, first_total


def _build_api_client(hub, delivery_app, releases_app) -> TestClient:
    app = build_queries_app(
        hub,
        delivery_app=delivery_app,
        releases_app=releases_app,
        sync_epoch="consistency-epoch",
    )
    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})


# ==============================================================================
# 测试组 1：任务阶段与详情 100% 一致性（6 处漂移 + agent_rework_suggested）
# ==============================================================================


def run_task_stage_consistency(fixture, hub) -> dict[str, object]:
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    releases_app = ReleaseApplication(hub.api.normal, hub.api.control, autopilot_client=hub.client)
    human_tests = HumanTestApplication(
        hub.api.normal,
        hub.api.control,
        prepare=None,
        readiness=None,
        stop=None,
        can_renew=None,
        create_repair=None,
        preview_blocker=None,
        client=None,
    )
    rework_app = ReworkApplication(hub.api.normal)
    checks_passed: list[str] = []

    try:
        project_id = "task-stage-consistency"
        created_proj = create_project(hub, project_id, "任务阶段与详情一致性验证")
        proj_rev = created_proj.project.revision
        base_commit = hashlib.sha1(b"consistency-base-commit").hexdigest()
        with UnitOfWork(hub.api.normal) as uow:
            repo_source, srev_id, source_ref = _seed_managed_repo_and_source(
                uow, hub.actor, project_id, repo_id="repo-consistency", commit_sha=base_commit,
            )

        base_now = _db_now(hub.api.normal)
        t0 = base_now - timedelta(minutes=12)
        t1 = base_now - timedelta(minutes=6)
        t2 = base_now - timedelta(minutes=1)

        with ExitStack() as stack:
            api = _build_api_client(hub, delivery_app, releases_app)
            stack.callback(api.close)

            # ---- (a) 合入后已有更新 integration 事件时，旧告警在列表与详情都被清除 ----
            ta = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="合入后旧告警清除",
                tag="case-a",
                merge_created_at=t0,
            )
            _insert_finished_task_job(
                hub,
                project_id,
                ta.task_id,
                state="waiting_user",
                reason_code="auto_continue_limit_reached",
                finished_at=t1,
                tag="case-a-old-alert",
            )
            _assert_task_views_consistent(
                api,
                project_id,
                ta.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="auto_continue_limit_reached",
                delivery_id=ta.delivery_id,
            )
            with UnitOfWork(hub.api.normal) as uow:
                ev_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-int-applied-r1", "case-a")
                uow.connection.execute(insert(event_log).values(
                    event_id=f"int-applied-{uuid4().hex[:10]}",
                    command_id=ev_env.command_id,
                    project_id=project_id,
                    aggregate_kind="integration",
                    aggregate_id=ta.round1.entry_id,
                    aggregate_version=2,
                    event_type="integration.applied",
                    schema_version="project-merge-r2",
                    payload={"entry_id": ta.round1.entry_id, "attempt_id": ta.round1.attempt_id},
                    created_at=t2,
                ))
            _assert_task_views_consistent(
                api,
                project_id,
                ta.task_id,
                expected_stage="completing",
                expected_attention_kind=None,
                delivery_id=ta.delivery_id,
            )
            checks_passed.append("integration_event_clears_stale_alert")

            # ---- (b1) 存在更新的 product_check 时，latest_check_at 口径一致 ----
            tb1 = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="验收事件时间口径一致",
                tag="case-b1",
                merge_created_at=t0,
            )
            _insert_finished_task_job(
                hub,
                project_id,
                tb1.task_id,
                state="waiting_user",
                reason_code="task_action_required",
                finished_at=t1,
                tag="case-b1-old-alert",
            )
            _assert_task_views_consistent(
                api,
                project_id,
                tb1.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="task_action_required",
                delivery_id=tb1.delivery_id,
            )
            with UnitOfWork(hub.api.normal) as uow:
                pc_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-product-check-r1", "case-b1")
                check_op_id = f"final-check-{uuid4().hex[:10]}"
                pc_payload = ProductCheck(
                    command_id=pc_env.command_id,
                    operation_id=check_op_id,
                    project_id=project_id,
                    task_id=tb1.task_id,
                    subject_id=tb1.round1.attempt_id,
                    request=FinalCheckRequest(
                        expected_version=1,
                        entry_id=tb1.round1.entry_id,
                        attempt_id=tb1.round1.attempt_id,
                    ),
                    state="succeeded",
                    stage="finished",
                    build_operation_id=tb1.round1.build_operation_id,
                )
                uow.connection.execute(insert(event_log).values(
                    event_id=f"pc-ev-{uuid4().hex[:10]}",
                    command_id=pc_env.command_id,
                    project_id=project_id,
                    aggregate_kind="product_check",
                    aggregate_id=check_op_id,
                    aggregate_version=1,
                    event_type="product_check.finished",
                    schema_version="product-check-r1",
                    payload=pc_payload.model_dump(mode="json"),
                    created_at=t2,
                ))
            _assert_task_views_consistent(
                api,
                project_id,
                tb1.task_id,
                expected_stage="completing",
                expected_attention_kind=None,
                delivery_id=tb1.delivery_id,
            )
            checks_passed.append("latest_check_at_product_check_consistent")

            # ---- (b2) 存在更新的 release_validations.updated_at 时，latest_check_at 口径一致 ----
            tb2 = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="发布验证更新时间口径一致",
                tag="case-b2",
                merge_created_at=t0,
            )
            _insert_finished_task_job(
                hub,
                project_id,
                tb2.task_id,
                state="waiting_user",
                reason_code="task_action_required",
                finished_at=t1,
                tag="case-b2-old-alert",
            )
            val_op_id = f"rel-val-{uuid4().hex[:10]}"
            with UnitOfWork(hub.api.normal) as uow:
                rv_env, rv_auth = _save_seed_command(uow, hub.actor, project_id, "seed-rel-val-r1", "case-b2")
                val_created = t0 + timedelta(minutes=1)
                val_rec = ReleaseValidationRecord(
                    operation_id=val_op_id,
                    command_id=rv_env.command_id,
                    project_id=project_id,
                    source_kind="task_merge",
                    source_revision_id=srev_id,
                    build_operation_id=tb2.round1.build_operation_id,
                    task_id=tb2.task_id,
                    delivery_id=tb2.delivery_id,
                    state="running",
                    stage="running",
                    created_at=val_created,
                    updated_at=val_created,
                )
                uow.connection.execute(insert(release_validations).values(
                    operation_id=val_op_id,
                    command_id=rv_env.command_id,
                    project_id=project_id,
                    source_kind="task_merge",
                    source_revision_id=srev_id,
                    build_operation_id=tb2.round1.build_operation_id,
                    task_id=tb2.task_id,
                    delivery_id=tb2.delivery_id,
                    state="running",
                    stage="running",
                    value_json=val_rec.model_dump(mode="json"),
                    digest=delivery_digest(val_rec),
                    authorization_decision_id=rv_auth.decision_id,
                    created_at=val_created,
                    updated_at=val_created,
                ))
            # 更新时间仍早于告警完成时间时，两端都继续保留告警
            _assert_task_views_consistent(
                api,
                project_id,
                tb2.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="task_action_required",
                delivery_id=tb2.delivery_id,
            )
            # 将 updated_at 推进到 t2（仍保留更早的 created_at），验证两端按 updated_at 同步清除旧告警
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(release_validations)
                    .where(release_validations.c.operation_id == val_op_id)
                    .values(state="succeeded", stage="finished", updated_at=t2, finished_at=t2)
                )
            _assert_task_views_consistent(
                api,
                project_id,
                tb2.task_id,
                expected_stage="completing",
                expected_attention_kind=None,
                delivery_id=tb2.delivery_id,
            )
            checks_passed.append("latest_check_at_release_validation_updated_at_consistent")

            # ---- (c) 已合入任务存在未结写操作（writes_unsettled）时，列表与详情一致阻塞 ----
            tc = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="未结写操作阻塞一致",
                tag="case-c",
            )
            _assert_task_views_consistent(
                api,
                project_id,
                tc.task_id,
                expected_stage="completing",
                expected_attention_kind=None,
                delivery_id=tc.delivery_id,
            )
            unsettled_op_id = f"op-unsettled-{uuid4().hex[:10]}"
            with UnitOfWork(hub.api.normal) as uow:
                trow = read_task(uow.connection, tc.task_id)
                in_key = uow.connection.scalar(select(task_inputs.c.input_set_key).where(
                    task_inputs.c.task_id == tc.task_id,
                    task_inputs.c.input_validity_revision == trow["input_validity_revision"],
                ))
                op_ref = EngineeringRef(
                    kind="operation",
                    object_id=unsettled_op_id,
                    revision="1",
                    authority="execution",
                    digest=_sha256_text(unsettled_op_id),
                    digest_algorithm="sha256",
                )
                uow.connection.execute(insert(task_operation_links).values(
                    task_id=tc.task_id,
                    operation_id=unsettled_op_id,
                    operation_ref=op_ref.model_dump(mode="json"),
                    owner_kind="task",
                    owner_id=tc.task_id,
                    affects_completion=True,
                    attempt_id="attempt-unsettled-1",
                    executor_id="exec-consistency-1",
                    executor_generation=1,
                    input_set_key=in_key,
                    effect_scope_digest=_sha256_text(f"scope:{unsettled_op_id}"),
                    admitted_control_revision=int(trow["control_revision"]),
                ))
            res_c = _assert_task_views_consistent(
                api,
                project_id,
                tc.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="operation_unknown",
                expected_attention_code="writes_unsettled",
                delivery_id=tc.delivery_id,
            )
            assert any(b["code"] == "writes_unsettled" for b in res_c["detail"]["blockers"]), res_c["detail"]["blockers"]
            checks_passed.append("writes_unsettled_blocks_detail_list_and_inbox")

            # ---- (d1) 人工测试门禁过期（human_test_not_current）时，列表与详情完全一致 ----
            td1 = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="人工测试结论过期一致",
                tag="case-d1",
                human_test="required",
                skip_allowed=False,
            )
            with UnitOfWork(hub.api.control) as uow:
                prof_d1 = describe_preview_profile(
                    uow.connection, SimpleNamespace(build_operation_id=td1.round1.build_operation_id),
                )
            t_d1_view = hub.tasks.query(hub.actor, td1.task_id)
            s_d1 = human_tests.start(
                hub.actor,
                td1.task_id,
                StartHumanTestRequest(
                    **guard(t_d1_view),
                    tester_id=hub.actor.principal.subject_id,
                    candidate_id=td1.round1.integration_candidate_id,
                    test_config_ref=prof_d1.test_config_ref,
                    dataset_ref=prof_d1.dataset_ref,
                ),
                idempotency_key="ht-d1-start",
            ).session
            t_d1_after_start = hub.tasks.query(hub.actor, td1.task_id)
            human_tests.conclude(
                hub.actor,
                s_d1.session_id,
                HumanTestConclusionRequest(
                    **guard(t_d1_after_start),
                    expected_session_revision=s_d1.revision,
                    conclusion="passed",
                ),
                idempotency_key="ht-d1-pass",
            )
            # 通过后当前输入已满足人工测试门禁
            _assert_task_views_consistent(
                api,
                project_id,
                td1.task_id,
                expected_stage="completing",
                expected_attention_kind=None,
                delivery_id=td1.delivery_id,
            )
            # 合入新一轮构建，旧人工测试结论与当前受测输入失配 -> human_test_not_current
            _append_merged_build_round(
                hub,
                admin,
                project_id,
                task_id=td1.task_id,
                input_set_ref=td1.input_set_ref,
                ws_binding=td1.ws_binding,
                repo_source=repo_source,
                acceptance_ref=td1.acceptance_ref,
                tag="case-d1-r2",
            )
            res_d1 = _assert_task_views_consistent(
                api,
                project_id,
                td1.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="human_test",
                expected_attention_code="human_test_required",
                delivery_id=td1.delivery_id,
            )
            assert any(b["code"] == "human_test_not_current" for b in res_d1["detail"]["blockers"]), (
                res_d1["detail"]["blockers"]
            )
            checks_passed.append("human_test_expired_not_current_consistent")

            # ---- (d2) 人工测试 changes_requested 时，列表与详情判定完全一致 ----
            td2 = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="人工测试退回修改一致",
                tag="case-d2",
                human_test="required",
                skip_allowed=False,
            )
            with UnitOfWork(hub.api.control) as uow:
                prof_d2 = describe_preview_profile(
                    uow.connection, SimpleNamespace(build_operation_id=td2.round1.build_operation_id),
                )
            t_d2_view = hub.tasks.query(hub.actor, td2.task_id)
            s_d2 = human_tests.start(
                hub.actor,
                td2.task_id,
                StartHumanTestRequest(
                    **guard(t_d2_view),
                    tester_id=hub.actor.principal.subject_id,
                    candidate_id=td2.round1.integration_candidate_id,
                    test_config_ref=prof_d2.test_config_ref,
                    dataset_ref=prof_d2.dataset_ref,
                ),
                idempotency_key="ht-d2-start",
            ).session
            t_d2_after_start = hub.tasks.query(hub.actor, td2.task_id)
            human_tests.conclude(
                hub.actor,
                s_d2.session_id,
                HumanTestConclusionRequest(
                    **guard(t_d2_after_start),
                    expected_session_revision=s_d2.revision,
                    conclusion="changes_requested",
                    feedback=HumanTestFeedback(summary="页面标题与需求不符，需返工修改"),
                ),
                idempotency_key="ht-d2-reject",
            )
            # 退回后工作项回到 ready 且存在未解决返工，两端一致识别 rework_unresolved
            _assert_task_views_consistent(
                api,
                project_id,
                td2.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="rework_unresolved",
                delivery_id=td2.delivery_id,
            )
            # 另建独立合入任务归档 changes_requested 结论（保持工作项已提交且无 rework_base_commit 失配），
            # 精准验证 human_test_gate_unresolved 分支在详情、列表与收件箱完全一致
            td2_gate = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="人工测试退回结论门禁一致",
                tag="case-d2-gate",
                human_test="required",
                skip_allowed=False,
            )
            with UnitOfWork(hub.api.control) as uow:
                prof_d2g = describe_preview_profile(
                    uow.connection, SimpleNamespace(build_operation_id=td2_gate.round1.build_operation_id),
                )
            t_d2g_view = hub.tasks.query(hub.actor, td2_gate.task_id)
            s_d2g = human_tests.start(
                hub.actor,
                td2_gate.task_id,
                StartHumanTestRequest(
                    **guard(t_d2g_view),
                    tester_id=hub.actor.principal.subject_id,
                    candidate_id=td2_gate.round1.integration_candidate_id,
                    test_config_ref=prof_d2g.test_config_ref,
                    dataset_ref=prof_d2g.dataset_ref,
                ),
                idempotency_key="ht-d2g-start",
            ).session
            with UnitOfWork(hub.api.normal) as uow:
                trow_d2g, _ = lock_task_access(uow, hub.actor, td2_gate.task_id, "resource.read")
                sess_d2g = read_session(uow.connection, s_d2g.session_id, for_update=True)
                chg_res = AuthoritativeResource(
                    project_id, "human_test_session", sess_d2g.session_id,
                    revision=sess_d2g.revision, task_id=td2_gate.task_id,
                )
                chg_auth = authorize_current(uow, hub.actor, chg_res, "human_test.request_changes")
                chg_fb = HumanTestFeedback(summary="人工测试核验未通过，等待修订复测")
                chg_req = HumanTestConclusionRequest(
                    expected_version=int(trow_d2g["version"]),
                    expected_control_revision=int(trow_d2g["control_revision"]),
                    expected_input_validity_revision=int(trow_d2g["input_validity_revision"]),
                    expected_session_revision=sess_d2g.revision,
                    conclusion="changes_requested",
                    feedback=chg_fb,
                )
                at_d2g = now_utc(uow.connection)
                view_d2g = current_verification(uow.connection, trow_d2g, sess_d2g)
                fact_sess_d2g = sess_d2g.model_copy(update={"feedback": chg_fb})
                conc_d2g, conc_ref_d2g = archive_conclusion(
                    uow, trow_d2g, fact_sess_d2g, chg_req, chg_auth, view_d2g, at_d2g,
                )
                save_session(
                    uow.connection,
                    sess_d2g,
                    state="completed",
                    ended_at=at_d2g,
                    feedback=chg_fb,
                    conclusion=conc_d2g,
                    conclusion_ref=conc_ref_d2g,
                )
            res_d2 = _assert_task_views_consistent(
                api,
                project_id,
                td2_gate.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="human_test",
                expected_attention_code="human_test_required",
                delivery_id=td2_gate.delivery_id,
            )
            assert any(b["code"] == "human_test_gate_unresolved" for b in res_d2["detail"]["blockers"]), (
                res_d2["detail"]["blockers"]
            )
            checks_passed.append("human_test_changes_requested_consistent")

            # ---- (d3) 策略不允许跳过（skip_allowed=False）且存在 skipped 结论时，列表与详情完全一致 ----
            td3 = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="禁止跳过策略下跳过结论一致拦截",
                tag="case-d3",
                human_test="required",
                skip_allowed=False,
            )
            with UnitOfWork(hub.api.control) as uow:
                prof_d3 = describe_preview_profile(
                    uow.connection, SimpleNamespace(build_operation_id=td3.round1.build_operation_id),
                )
            t_d3_view = hub.tasks.query(hub.actor, td3.task_id)
            s_d3 = human_tests.start(
                hub.actor,
                td3.task_id,
                StartHumanTestRequest(
                    **guard(t_d3_view),
                    tester_id=hub.actor.principal.subject_id,
                    candidate_id=td3.round1.integration_candidate_id,
                    test_config_ref=prof_d3.test_config_ref,
                    dataset_ref=prof_d3.dataset_ref,
                ),
                idempotency_key="ht-d3-start",
            ).session
            # 归档带完整授权审计绑定的 skipped 结论，验证详情与列表均触发 human_skip_not_authorized_by_policy
            with UnitOfWork(hub.api.normal) as uow:
                trow_d3, _ = lock_task_access(uow, hub.actor, td3.task_id, "resource.read")
                sess_d3 = read_session(uow.connection, s_d3.session_id, for_update=True)
                skip_res = AuthoritativeResource(
                    project_id, "human_test_session", sess_d3.session_id,
                    revision=sess_d3.revision, task_id=td3.task_id,
                )
                skip_auth = authorize_current(uow, hub.actor, skip_res, "human_test.skip")
                skip_req = HumanTestConclusionRequest(
                    expected_version=int(trow_d3["version"]),
                    expected_control_revision=int(trow_d3["control_revision"]),
                    expected_input_validity_revision=int(trow_d3["input_validity_revision"]),
                    expected_session_revision=sess_d3.revision,
                    conclusion="skipped",
                    skip_reason="policy_skip_probe",
                )
                at_d3 = now_utc(uow.connection)
                view_d3 = current_verification(uow.connection, trow_d3, sess_d3)
                conc_d3, conc_ref_d3 = archive_conclusion(
                    uow, trow_d3, sess_d3, skip_req, skip_auth, view_d3, at_d3,
                )
                save_session(
                    uow.connection,
                    sess_d3,
                    state="completed",
                    ended_at=at_d3,
                    conclusion=conc_d3,
                    conclusion_ref=conc_ref_d3,
                )
            res_d3 = _assert_task_views_consistent(
                api,
                project_id,
                td3.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="human_test",
                expected_attention_code="human_test_required",
                delivery_id=td3.delivery_id,
            )
            assert any(b["code"] == "human_skip_not_authorized_by_policy" for b in res_d3["detail"]["blockers"]), (
                res_d3["detail"]["blockers"]
            )
            checks_passed.append("human_test_skip_disallowed_consistent")

            # ---- (e) 返工关闭已失效（resolution_is_current=False）时，列表与详情判定完全一致 ----
            te = _create_merged_task_fixture(
                hub,
                admin,
                project_id,
                proj_rev,
                repo_source,
                srev_id,
                source_ref,
                title="返工关闭失效后一致重阻",
                tag="case-e",
                human_test="disabled",
            )
            old_ev_ref = EngineeringRef(
                kind="evidence",
                object_id="old-verification-evidence",
                revision="1",
                authority="integration",
                digest=_sha256_text("old-verification-evidence"),
                digest_algorithm="sha256",
            )
            with UnitOfWork(hub.api.normal) as uow:
                trow_e, auth_e = lock_task_access(uow, hub.actor, te.task_id, "task.command")
                fb_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-rework-fb-r1", "case-e")
                fb_ctx = TaskCommandContext(uow, hub.actor, trow_e, auth_e, fb_env)
                fb_receipt = record_feedback_in_uow(
                    fb_ctx,
                    {
                        "source_kind": "integration",
                        "source_id": "src-rework-case-e",
                        "candidate_id": "candidate-stale-0",
                        "candidate_commit": base_commit,
                        "source_input_set_ref": te.input_set_ref,
                        "evidence_refs": (old_ev_ref,),
                        "work_item_id": te.work_item_id,
                        "owner_session_id": None,
                        "control_revision": int(trow_e["control_revision"]),
                        "input_validity_revision": int(trow_e["input_validity_revision"]),
                        "issues": [
                            {
                                "fingerprint": _sha256_text("case-e-blocking-fp"),
                                "title": "旧候选构建不通过",
                                "reason": "需要基于最新合入构建重新验证",
                                "severity": "blocking",
                                "check_ids": (BUILD_VERIFIED_CHECK_ID,),
                            }
                        ],
                    },
                )
                uow.connection.execute(
                    update(work_items)
                    .where(work_items.c.task_id == te.task_id, work_items.c.work_item_id == te.work_item_id)
                    .values(state="submitted")
                )
            issue_id_e = fb_receipt.issue_ids[0]
            t_e_view = hub.tasks.query(hub.actor, te.task_id)
            rework_app.resolve(
                hub.actor,
                te.task_id,
                ResolveReworkRequest(
                    **guard(t_e_view),
                    issue_id=issue_id_e,
                    build_operation_id=te.round1.build_operation_id,
                ),
                idempotency_key="resolve-case-e-r1",
            )
            # 使用第 1 轮构建解决后，返工项当前有效（resolved），两端均进入 completing
            resolved_rows = rework_app.query(hub.actor, te.task_id)
            assert len(resolved_rows) == 1 and resolved_rows[0]["state"] == "resolved", resolved_rows
            _assert_task_views_consistent(
                api,
                project_id,
                te.task_id,
                expected_stage="completing",
                expected_attention_kind=None,
                delivery_id=te.delivery_id,
            )
            # 合入第 2 轮新构建后，原有关闭记录不再匹配当前合入构建（resolution_is_current=False）
            _append_merged_build_round(
                hub,
                admin,
                project_id,
                task_id=te.task_id,
                input_set_ref=te.input_set_ref,
                ws_binding=te.ws_binding,
                repo_source=repo_source,
                acceptance_ref=te.acceptance_ref,
                tag="case-e-r2",
            )
            stale_rows = rework_app.query(hub.actor, te.task_id)
            assert len(stale_rows) == 1 and stale_rows[0]["state"] == "needs_review", stale_rows
            res_e = _assert_task_views_consistent(
                api,
                project_id,
                te.task_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="rework_unresolved",
                delivery_id=te.delivery_id,
            )
            assert any(b["code"] == "rework_unresolved" for b in res_e["detail"]["blockers"]), (
                res_e["detail"]["blockers"]
            )
            checks_passed.append("rework_resolution_not_current_consistent")

            # ---- (f) 单任务跨 18 个会话、超过 16 轮（共 20 轮）agent_runs 时不被截断 ----
            with UnitOfWork(hub.api.normal) as uow:
                tf_created = create_bound_task(
                    uow,
                    hub.actor,
                    project_id,
                    proj_rev,
                    "case-f",
                    source_ref,
                    project_checks(None),
                    title="超过16轮多会话运行不截断",
                    goal="验证超过16轮跨会话运行时详情与列表一致",
                    budget={"amount": "2", "currency": "USD"},
                    human_test="disabled",
                    client=hub.client,
                )
                tf_id = tf_created.task.task_id
                tf_row = read_task(uow.connection, tf_id)
                first_wi = uow.connection.scalar(
                    select(work_items.c.work_item_id).where(work_items.c.task_id == tf_id).limit(1)
                )
                assert first_wi is not None
                uow.connection.execute(
                    update(work_items).where(work_items.c.work_item_id == first_wi).values(state="running")
                )
                session_work_items = [first_wi]
                for idx in range(1, 18):
                    extra_wi = f"wi-case-f-{idx:02d}-{uuid4().hex[:6]}"
                    uow.connection.execute(insert(work_items).values(
                        work_item_id=extra_wi,
                        task_id=tf_id,
                        declaration_id=tf_row["declaration_id"],
                        revision=1,
                        state="running",
                        required=True,
                        goal=f"子工作项-{idx:02d}",
                    ))
                    session_work_items.append(extra_wi)

                run_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-runs-r1", "case-f")
                run_clock = base_now - timedelta(minutes=30)
                total_runs = 0
                for idx, wid in enumerate(session_work_items):
                    sid = f"sess-case-f-{idx:02d}-{uuid4().hex[:6]}"
                    uow.connection.execute(insert(agent_sessions).values(
                        session_id=sid,
                        task_id=tf_id,
                        work_item_id=wid,
                        source_command_id=run_env.command_id,
                        state="idle",
                        epoch_id="epoch-consistency",
                    ))
                    # 最早的会话 0 放 1 条失败轮次；会话 1 放 3 轮；其余 16 个会话各放 1 轮成功续跑（总计 20 轮、18 会话）
                    rounds = 3 if idx == 1 else 1
                    for r_idx in range(rounds):
                        run_clock += timedelta(seconds=30)
                        total_runs += 1
                        is_failed = idx == 0
                        run_id = f"run-case-f-{idx:02d}-{r_idx}-{uuid4().hex[:6]}"
                        uow.connection.execute(insert(agent_runs).values(
                            run_id=run_id,
                            session_id=sid,
                            source_command_id=run_env.command_id,
                            workflow_id=f"wf-{run_id}",
                            request_digest=_sha256_text(run_id),
                            start_json={"policy": {"role": "developer"}, "context": {"work_item_id": wid}},
                            state="failed" if is_failed else "succeeded",
                            result_json=(
                                {
                                    "turn": {"reason_code": "agent_turn_failed"},
                                    "handoff": {
                                        "summary": "最早会话运行失败，不应被前16轮截断",
                                        "next_action": "检查最早会话执行明细",
                                    },
                                }
                                if is_failed
                                else {"turn": {"reason_code": "agent_continue_required"}}
                            ),
                            created_at=run_clock,
                        ))
                assert total_runs == 20

            with UnitOfWork(hub.api.control) as uow:
                tf_db_row = read_task(uow.connection, tf_id)
                tf_stage_inputs = load_task_stage_inputs(uow.connection, tf_db_row, (), (), None)
                assert len(tf_stage_inputs.latest_runs) == 18, len(tf_stage_inputs.latest_runs)
            res_f = _assert_task_views_consistent(
                api,
                project_id,
                tf_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="agent_turn_failed",
            )
            assert res_f["detail"]["attention"]["summary"] == "最早会话运行失败，不应被前16轮截断"
            checks_passed.append("over_16_agent_runs_across_sessions_not_truncated")

            # ---- (g) 存在动态子 Agent 时主开发会话返回 agent_rework_suggested，四端一致等待用户确认 ----
            with UnitOfWork(hub.api.normal) as uow:
                tg_created = create_bound_task(
                    uow,
                    hub.actor,
                    project_id,
                    proj_rev,
                    "case-g",
                    source_ref,
                    project_checks(None),
                    title="主会话建议返工等待用户确认",
                    goal="主会话与子代理协作中返回返工建议必须一致等待人工确认",
                    budget={"amount": "2", "currency": "USD"},
                    human_test="disabled",
                    client=hub.client,
                )
                tg_id = tg_created.task.task_id
                tg_row = read_task(uow.connection, tg_id)
                primary_wi = uow.connection.scalar(
                    select(work_items.c.work_item_id).where(work_items.c.task_id == tg_id).limit(1)
                )
                assert primary_wi is not None
                uow.connection.execute(
                    update(work_items).where(work_items.c.work_item_id == primary_wi).values(state="running")
                )
                dlv_g_id = f"dlv-case-g-{uuid4().hex[:8]}"
                insert_delivery_record(
                    uow,
                    hub.actor,
                    delivery_id=dlv_g_id,
                    project_id=project_id,
                    origin="requirement",
                    task_id=tg_id,
                    source_id=repo_source.source_id,
                    source_revision_id=srev_id,
                    source_commit=base_commit,
                    target_branch=repo_source.target_branch,
                    project_revision=proj_rev,
                    policy=DeliveryPolicy(
                        target_branch="main",
                        auto_deploy=False,
                        default_resources=DEFAULT_QUOTA,
                        monitoring="disabled",
                    ).model_dump(mode="json"),
                    binding_ids=[],
                    tag="dlv-case-g",
                )

                run_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-primary-run-r1", "case-g")
                primary_sid = f"sess-primary-{uuid4().hex[:8]}"
                primary_run_id = f"run-primary-{uuid4().hex[:8]}"
                sub_wi = f"wi-sub-case-g-{uuid4().hex[:6]}"
                sub_sid = f"sess-sub-{uuid4().hex[:8]}"
                sub_run_id = f"run-sub-{uuid4().hex[:8]}"
                now_g = _db_now(hub.api.normal)

                uow.connection.execute(insert(work_items).values(
                    work_item_id=sub_wi,
                    task_id=tg_id,
                    declaration_id=tg_row["declaration_id"],
                    revision=1,
                    state="running",
                    required=False,
                    goal="实现子模块接口改动",
                    owner_session_id=sub_sid,
                ))
                uow.connection.execute(insert(agent_sessions).values(
                    session_id=primary_sid,
                    session_kind="primary",
                    title="主开发会话",
                    task_id=tg_id,
                    work_item_id=primary_wi,
                    source_command_id=run_env.command_id,
                    state="idle",
                    epoch_id="epoch-consistency",
                ))
                uow.connection.execute(insert(agent_sessions).values(
                    session_id=sub_sid,
                    parent_session_id=primary_sid,
                    session_kind="subagent_write",
                    title="子模块写代码子代理",
                    task_id=tg_id,
                    work_item_id=sub_wi,
                    source_command_id=run_env.command_id,
                    state="idle",
                    epoch_id="epoch-consistency",
                ))
                uow.connection.execute(insert(agent_runs).values(
                    run_id=sub_run_id,
                    session_id=sub_sid,
                    source_command_id=run_env.command_id,
                    workflow_id=f"wf-{sub_run_id}",
                    request_digest=_sha256_text(sub_run_id),
                    start_json={"policy": {"role": "subagent_write"}, "context": {"work_item_id": sub_wi}},
                    state="succeeded",
                    result_json={"turn": {"reason_code": "agent_turn_committed"}},
                    created_at=now_g - timedelta(seconds=10),
                ))
                uow.connection.execute(insert(agent_runs).values(
                    run_id=primary_run_id,
                    session_id=primary_sid,
                    source_command_id=run_env.command_id,
                    workflow_id=f"wf-{primary_run_id}",
                    request_digest=_sha256_text(primary_run_id),
                    start_json={"policy": {"role": "developer"}, "context": {"work_item_id": primary_wi}},
                    state="succeeded",
                    result_json={
                        "turn": {"reason_code": "agent_rework_suggested"},
                        "handoff": {
                            "reason": "agent_rework_suggested",
                            "summary": "主开发会话发现模块改动接口冲突，建议返工调整",
                            "next_action": "请确认返工方案后继续",
                        },
                    },
                    created_at=now_g,
                ))

            res_g = _assert_task_views_consistent(
                api,
                project_id,
                tg_id,
                expected_stage="needs_attention",
                expected_attention_kind="blocked",
                expected_attention_code="agent_rework_suggested",
                delivery_id=dlv_g_id,
                expected_delivery_current_state="waiting_user",
                expected_delivery_reason="agent_rework_suggested",
            )
            assert res_g["progress"]["current"]["kind"] == "agent_run", res_g["progress"]["current"]
            assert res_g["progress"]["current"]["object_id"] == primary_run_id
            checks_passed.append("primary_rework_suggested_consistent_across_all_views")

            # ---- (h) 主开发会话停在 waiting_input 时四端一致返回 awaiting_reply，续跑后立即恢复 developing ----
            with UnitOfWork(hub.api.normal) as uow:
                th_created = create_bound_task(
                    uow,
                    hub.actor,
                    project_id,
                    proj_rev,
                    "case-h",
                    source_ref,
                    project_checks(None),
                    title="主会话等待回复阶段一致",
                    goal="验证主开发会话停在 waiting_input 时详情、列表与收件箱一致返回 awaiting_reply",
                    budget={"amount": "2", "currency": "USD"},
                    human_test="disabled",
                    client=hub.client,
                )
                th_id = th_created.task.task_id
                th_wi = uow.connection.scalar(
                    select(work_items.c.work_item_id).where(work_items.c.task_id == th_id).limit(1)
                )
                assert th_wi is not None
                uow.connection.execute(
                    update(work_items).where(work_items.c.work_item_id == th_wi).values(state="running")
                )
                run_env_h, _ = _save_seed_command(uow, hub.actor, project_id, "seed-awaiting-reply-r1", "case-h")
                th_sid = f"sess-awaiting-{uuid4().hex[:8]}"
                th_run1 = f"run-awaiting-1-{uuid4().hex[:8]}"
                now_h = _db_now(hub.api.normal)
                uow.connection.execute(insert(agent_sessions).values(
                    session_id=th_sid,
                    session_kind="primary",
                    title="主开发会话-等待回复",
                    task_id=th_id,
                    work_item_id=th_wi,
                    source_command_id=run_env_h.command_id,
                    state="waiting_input",
                    epoch_id="epoch-consistency",
                    last_activity_at=now_h,
                ))
                uow.connection.execute(insert(agent_runs).values(
                    run_id=th_run1,
                    session_id=th_sid,
                    source_command_id=run_env_h.command_id,
                    workflow_id=f"wf-{th_run1}",
                    request_digest=_sha256_text(th_run1),
                    start_json={"policy": {"role": "developer"}, "context": {"work_item_id": th_wi}},
                    state="succeeded",
                    result_json={
                        "turn": {"reason_code": "agent_waiting_input"},
                        "handoff": {"reason": "agent_waiting_input", "summary": "已完成初稿，等待下一步指令。"},
                    },
                    created_at=now_h,
                ))

            _assert_task_views_consistent(
                api,
                project_id,
                th_id,
                expected_stage="awaiting_reply",
                expected_attention_kind=None,
            )

            # 启动新 Run 后单查、批查和收件箱应立即恢复为 developing
            with UnitOfWork(hub.api.normal) as uow:
                th_run2 = f"run-awaiting-2-{uuid4().hex[:8]}"
                uow.connection.execute(
                    update(agent_sessions)
                    .where(agent_sessions.c.session_id == th_sid)
                    .values(state="queued", last_activity_at=now_h + timedelta(seconds=5))
                )
                uow.connection.execute(insert(agent_runs).values(
                    run_id=th_run2,
                    session_id=th_sid,
                    source_command_id=run_env_h.command_id,
                    workflow_id=f"wf-{th_run2}",
                    request_digest=_sha256_text(th_run2),
                    start_json={"policy": {"role": "developer"}, "context": {"work_item_id": th_wi}},
                    state="queued",
                    result_json=None,
                    created_at=now_h + timedelta(seconds=5),
                ))

            _assert_task_views_consistent(
                api,
                project_id,
                th_id,
                expected_stage="developing",
                expected_attention_kind=None,
            )
            checks_passed.append("primary_waiting_input_awaiting_reply_and_resume_consistent")

        return {
            "group": "task_stage",
            "ok": True,
            "checks_passed": checks_passed,
        }
    finally:
        admin.dispose()


# ==============================================================================
# 测试组 2：概览运行态、Release 有效性、交付汇总、部署分页下推与收件箱截断/无 N+1
# ==============================================================================


def run_overview_release_delivery_consistency(fixture, hub) -> dict[str, object]:
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    releases_app = ReleaseApplication(hub.api.normal, hub.api.control, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    checks_passed: list[str] = []
    inbox_sql_metrics: dict[str, int] = {}
    status_pagination_summary: dict[str, dict[str, int]] = {}

    try:
        with ExitStack() as stack:
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
            api = _build_api_client(hub, delivery_app, releases_app)
            stack.callback(api.close)

            # ------------------------------------------------------------------
            # 2.1 概览 vs 环境详情：镜像/来源不匹配 & 数据库迁移版本不匹配
            # ------------------------------------------------------------------
            p_env = "env-runtime-consistency"
            create_project(hub, p_env, "概览与环境运行态一致性验证")

            defn_site = _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="site-v1")
            rel_site = _seed_release(hub, p_env, defn_site, tag="site-v1")
            env_img, t_img, tok_img = create_target_and_env(hub, delivery_app, remote, p_env, "env-image-drift")
            _, _, st_img_ok = _drive_plan_to_state(
                hub, delivery_app, remote, p_env, env_img, t_img, tok_img, rel_site.release_id,
                desired_status="succeeded", key="env-img-ok",
            )
            ov_ok = api.get(f"/api/projects/{p_env}/overview").json()
            ev_img_ok = api.get(f"/api/projects/{p_env}/environments/{env_img}").json()
            ov_img_ok = next(e for e in ov_ok["environments"] if e["binding_id"] == env_img)
            assert ov_img_ok["version_status"] == ev_img_ok["runtime"]["version_status"] == "confirmed"
            assert ov_img_ok["live_release_id"] == ev_img_ok["runtime"]["effective_release_id"] == rel_site.release_id

            # 注入镜像摘要篡改的现场观测（仍保留顶层 release_id），验证概览与环境详情均降为 unknown
            tampered_site = st_img_ok.services["site"].model_copy(
                update={"loaded_image_id": _sha256_text("tampered-image-id")},
            )
            _send_observation(
                remote,
                tok_img,
                t_img,
                env_img,
                st_img_ok.model_copy(update={"services": {"site": tampered_site}}),
            )
            ov_img_bad = next(
                e for e in api.get(f"/api/projects/{p_env}/overview").json()["environments"]
                if e["binding_id"] == env_img
            )
            ev_img_bad = api.get(f"/api/projects/{p_env}/environments/{env_img}").json()
            assert ev_img_bad["runtime"]["version_status"] == "unknown", ev_img_bad["runtime"]
            assert ov_img_bad["version_status"] == ev_img_bad["runtime"]["version_status"] == "unknown"
            assert ov_img_bad["live_release_id"] is None and ev_img_bad["runtime"]["effective_release_id"] is None
            assert ov_img_bad["observation_status"] == ev_img_bad["runtime"]["observation_status"] == "current"

            # 数据库迁移版本不匹配：成功部署带 0001 迁移的版本后，上报 database_revision="0000"
            defn_db = _make_definition(
                COMPOSE_WITH_DB_MIGRATION,
                DESCRIPTOR_WITH_DB_MIGRATION,
                tag="db-v1",
                migrations={"migrations/versions/0001.py": MIGRATION_0001},
            )
            rel_db = _seed_release(hub, p_env, defn_db, tag="db-v1", repository_id=rel_site.repository_id)
            env_db, t_db, tok_db = create_target_and_env(hub, delivery_app, remote, p_env, "env-db-drift")
            db_secret_refs: dict[str, str] = {}
            for slot, val in (
                ("DB_PASS", "consistency-pg-pass"),
                ("APP_DB_URL", "postgresql://appuser:consistency-pg-pass@postgres:5432/appdb"),
            ):
                sr = api.post(
                    f"/api/projects/{p_env}/environments/{env_db}/secrets",
                    json={"name": slot, "kind": "env", "value": val},
                )
                assert sr.status_code == 201, sr.text
                db_secret_refs[slot] = sr.json()["secret_ref"]
            _, _, st_db_ok = _drive_plan_to_state(
                hub, delivery_app, remote, p_env, env_db, t_db, tok_db, rel_db.release_id,
                desired_status="succeeded", key="env-db-ok", secret_refs=db_secret_refs,
            )
            ov_db_ok = next(
                e for e in api.get(f"/api/projects/{p_env}/overview").json()["environments"]
                if e["binding_id"] == env_db
            )
            ev_db_ok = api.get(f"/api/projects/{p_env}/environments/{env_db}").json()
            assert ov_db_ok["version_status"] == ev_db_ok["runtime"]["version_status"] == "confirmed"
            assert ov_db_ok["live_release_id"] == rel_db.release_id

            _send_observation(
                remote,
                tok_db,
                t_db,
                env_db,
                st_db_ok.model_copy(update={"database_revision": "0000"}),
            )
            ov_db_bad = next(
                e for e in api.get(f"/api/projects/{p_env}/overview").json()["environments"]
                if e["binding_id"] == env_db
            )
            ev_db_bad = api.get(f"/api/projects/{p_env}/environments/{env_db}").json()
            assert ev_db_bad["runtime"]["version_status"] == "mixed", ev_db_bad["runtime"]
            assert ov_db_bad["version_status"] == ev_db_bad["runtime"]["version_status"] == "mixed"
            assert ov_db_bad["live_release_id"] is None and ev_db_bad["runtime"]["effective_release_id"] is None
            checks_passed.append("overview_vs_environment_runtime_version_status_consistent")

            # ------------------------------------------------------------------
            # 2.2 Release 列表 vs 有效性接口与部署预检
            # ------------------------------------------------------------------
            p_rel = "release-validity-consistency"
            create_project(hub, p_rel, "Release 列表与有效性接口一致性验证")
            env_rel, t_rel, tok_rel = create_target_and_env(hub, delivery_app, remote, p_rel, "env-rel-check")

            rel_valid = _seed_release(
                hub, p_rel, _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="rel-ok"), tag="rel-ok",
            )
            rel_acc_revoked = _seed_release(
                hub,
                p_rel,
                _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_WITH_ACCEPTANCE, tag="rel-acc"),
                tag="rel-acc",
                repository_id=rel_valid.repository_id,
            )
            rel_art_mismatch = _seed_release(
                hub,
                p_rel,
                _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="rel-art"),
                tag="rel-art",
                repository_id=rel_valid.repository_id,
            )

            # 撤销 rel_acc_revoked 依赖的 source_acceptance
            with hub.api.control.connect() as db:
                acc_id = db.scalar(select(source_acceptances.c.acceptance_id).where(
                    source_acceptances.c.project_id == p_rel,
                    source_acceptances.c.build_operation_id == rel_acc_revoked.build_operation_id,
                ))
            assert acc_id is not None
            rev_resp = api.post(
                f"/api/projects/{p_rel}/source-acceptances/{acc_id}/revoke",
                json={"reason": "acceptance_superseded"},
                headers={"Idempotency-Key": "revoke-acc-consistency"},
            )
            assert rev_resp.status_code == 200, rev_resp.text

            # 令 rel_art_mismatch 的发布验证制品摘要与 Release 清单制品摘要失配
            with UnitOfWork(admin) as uow:
                rv_row = uow.connection.execute(select(release_validations).where(
                    release_validations.c.operation_id == rel_art_mismatch.validation_operation_id,
                )).mappings().one()
                bad_val_rec = ReleaseValidationRecord.model_validate(rv_row["value_json"]).model_copy(
                    update={"artifacts_digest": "sha256:" + "f" * 64},
                )
                uow.connection.execute(
                    update(release_validations)
                    .where(release_validations.c.operation_id == rel_art_mismatch.validation_operation_id)
                    .values(
                        artifacts_digest=bad_val_rec.artifacts_digest,
                        value_json=bad_val_rec.model_dump(mode="json"),
                        digest=delivery_digest(bad_val_rec),
                    )
                )

            rel_list_items = api.get(f"/api/projects/{p_rel}/releases", params={"limit": 50}).json()["items"]
            by_rel_id = {item["release_id"]: item for item in rel_list_items}
            assert {rel_valid.release_id, rel_acc_revoked.release_id, rel_art_mismatch.release_id} <= set(by_rel_id)

            for rid, expect_valid, expect_reason in (
                (rel_valid.release_id, True, None),
                (rel_acc_revoked.release_id, False, "source_acceptance_revoked"),
                (rel_art_mismatch.release_id, False, "release_validation_binding_mismatch"),
            ):
                list_item = by_rel_id[rid]
                val_resp = api.get(f"/api/projects/{p_rel}/releases/{rid}/validity")
                assert val_resp.status_code == 200, (rid, val_resp.status_code, val_resp.text)
                val_http = val_resp.json()
                with UnitOfWork(hub.api.control) as uow:
                    val_direct = check_release_validity(uow.connection, p_rel, rid)

                assert list_item["valid"] is expect_valid, (rid, list_item)
                assert list_item["valid"] == val_http["valid"] == val_direct.valid
                assert tuple(list_item["invalid_reasons"]) == tuple(val_http["reasons"]) == val_direct.reasons
                if expect_reason is not None:
                    assert expect_reason in list_item["invalid_reasons"], (rid, list_item["invalid_reasons"])
                    # 部署规划入口同样拒绝失效 Release
                    _send_observation(remote, tok_rel, t_rel, env_rel, EnvironmentState(environment_revision=0))
                    prep_bad = api.post(
                        f"/api/projects/{p_rel}/environments/{env_rel}/prepare-deployment",
                        json={
                            "release_id": rid,
                            "resources": DEFAULT_QUOTA.model_dump(mode="json"),
                        },
                        headers={"Idempotency-Key": f"prep-invalid-{rid}"},
                    )
                    assert prep_bad.status_code == 409, (rid, prep_bad.status_code, prep_bad.text)
                    assert prep_bad.json()["code"] == expect_reason, (rid, prep_bad.json(), expect_reason)
            checks_passed.append("release_list_vs_validity_and_preflight_consistent")

            # ------------------------------------------------------------------
            # 2.3 交付列表 vs 交付进度详情（多种已审批部署终态/中断态）
            # ------------------------------------------------------------------
            p_dlv = "delivery-summary-consistency"
            dlv_proj = create_project(hub, p_dlv, "交付列表与进度详情一致性验证")
            rel_dlv = _seed_release(
                hub, p_dlv, _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="dlv-v1"), tag="dlv-v1",
            )
            dlv_cases = (
                ("succeeded", None),
                ("failed_known", "remote_step_execution_error"),
                ("partially_applied", "remote_service_update_failed"),
                ("needs_reconciliation", "remote_step_result_unconfirmed"),
                ("stopped", "deployment_cancel_requested"),
            )
            dlv_expected: dict[str, tuple[str, str | None]] = {}
            for state_name, expected_reason in dlv_cases:
                bid, tgt, tok = create_target_and_env(hub, delivery_app, remote, p_dlv, f"env-{state_name}")
                did = f"dlv-{state_name}-{uuid4().hex[:8]}"
                with UnitOfWork(hub.api.normal) as uow:
                    insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=did,
                        project_id=p_dlv,
                        origin="release",
                        task_id=None,
                        source_id=rel_dlv.repository_id,
                        source_revision_id=rel_dlv.source_revision_id,
                        source_commit=rel_dlv.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=dlv_proj.project.revision,
                        policy=DeliveryPolicy(
                            target_branch="main",
                            auto_deploy=False,
                            default_resources=DEFAULT_QUOTA,
                            monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[bid],
                        release_id=rel_dlv.release_id,
                        tag=f"dlv-case-{state_name}",
                    )
                _drive_plan_to_state(
                    hub, delivery_app, remote, p_dlv, bid, tgt, tok, rel_dlv.release_id,
                    desired_status=state_name, key=f"dlv-{state_name}", delivery_id=did,
                )
                dlv_expected[did] = (state_name, expected_reason)

            dlv_list_resp = api.get(f"/api/projects/{p_dlv}/deliveries", params={"limit": 50})
            assert dlv_list_resp.status_code == 200, dlv_list_resp.text
            dlv_by_id = {item["delivery_id"]: item for item in dlv_list_resp.json()["items"]}
            for did, (exp_state, exp_reason) in dlv_expected.items():
                summary = dlv_by_id[did]
                detail = api.get(f"/api/projects/{p_dlv}/deliveries/{did}").json()
                step = detail["current"] or detail["final_result"]
                assert step is not None, (did, detail)
                assert summary["current_state"] != "execution_registered", (did, summary)
                assert summary["current_kind"] == step["kind"] == "deployment", (did, summary, step)
                assert summary["current_state"] == step["state"] == detail["deployments"][0]["state"] == exp_state, (
                    did, summary, step, detail["deployments"],
                )
                assert summary["reason_code"] == step["reason_code"] == exp_reason, (did, summary, step)
            checks_passed.append("delivery_list_vs_delivery_progress_terminal_states_consistent")

            # ------------------------------------------------------------------
            # 2.4 部署计划按 status SQL 过滤下推与多页游标分页
            # ------------------------------------------------------------------
            p_dp = "deployment-status-filter"
            create_project(hub, p_dp, "部署计划状态过滤与分页下推验证")
            rel_dp = _seed_release(
                hub, p_dp, _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="dp-v1"), tag="dp-v1",
            )
            plan_pool_host = "host-dp-shared"
            large_cap = ResourceVector(memory_mib=65536, cpu_millicores=64000, disk_bytes=256 * 1024**3, pids=16384)
            host_registered = False

            def _new_dp_env(name: str):
                nonlocal host_registered
                bid, tgt, tok = create_target_and_env(
                    hub,
                    delivery_app,
                    remote,
                    p_dp,
                    name,
                    host_id=plan_pool_host,
                    capacity=large_cap,
                    register_pool=not host_registered,
                )
                host_registered = True
                return bid, tgt, tok

            all_created_plan_ids: list[str] = []

            # 3 条 approval_pending（同环境不同参数）
            b_ap, t_ap, tok_ap = _new_dp_env("dp-ap")
            for idx in range(3):
                pid_item, _, _ = _drive_plan_to_state(
                    hub, delivery_app, remote, p_dp, b_ap, t_ap, tok_ap, rel_dp.release_id,
                    desired_status="approval_pending", key=f"ap-{idx}", parameters={"LOG_LEVEL": f"ap-{idx}"},
                )
                all_created_plan_ids.append(pid_item)

            # 3 条 succeeded（同环境连续 3 次成功部署）
            b_ok, t_ok, tok_ok = _new_dp_env("dp-ok")
            st_ok = EnvironmentState(environment_revision=0)
            for idx in range(3):
                pid_item, _, st_ok = _drive_plan_to_state(
                    hub, delivery_app, remote, p_dp, b_ok, t_ok, tok_ok, rel_dp.release_id,
                    desired_status="succeeded", key=f"ok-{idx}", parameters={"LOG_LEVEL": f"ok-{idx}"},
                    base_state=st_ok,
                )
                all_created_plan_ids.append(pid_item)

            # 其余 7 种状态各造 3 条计划，保证每种状态均可跨页翻页（limit=2 至少 2 页）
            per_env_statuses = (
                "awaiting_remote_agent",
                "execution_registered",
                "failed_known",
                "partially_applied",
                "needs_reconciliation",
                "cancel_requested",
                "stopped",
            )
            for st_name in per_env_statuses:
                for idx in range(3):
                    bid, tgt, tok = _new_dp_env(f"dp-{st_name}-{idx}")
                    pid_item, _, _ = _drive_plan_to_state(
                        hub, delivery_app, remote, p_dp, bid, tgt, tok, rel_dp.release_id,
                        desired_status=st_name, key=f"{st_name}-{idx}",
                    )
                    all_created_plan_ids.append(pid_item)

            # 读取全量计划的权威时间排序与逐条 project_deployment_status / deployment_view 基准
            with hub.api.control.connect() as db:
                ordered_plan_ids = list(db.scalars(
                    select(deployment_plans.c.plan_id)
                    .where(deployment_plans.c.project_id == p_dp)
                    .order_by(deployment_plans.c.created_at.desc(), deployment_plans.c.plan_id.desc())
                ))
                assert set(ordered_plan_ids) == set(all_created_plan_ids) and len(ordered_plan_ids) == 27

                ref_exec_status: dict[str, str] = {}
                ref_cancel_status: dict[str, str | None] = {}
                ref_projected_status: dict[str, str] = {}
                for pid_item in ordered_plan_ids:
                    dv = deployment_view(db, p_dp, pid_item)
                    plan_obj = read_object(db, p_dp, "plan", pid_item).value
                    bind_row = db.execute(select(environment_bindings).where(
                        environment_bindings.c.project_id == p_dp,
                        environment_bindings.c.binding_id == plan_obj.binding.binding_id,
                    )).mappings().one()
                    has_app = db.scalar(select(deployment_approvals.c.plan_id).where(
                        deployment_approvals.c.project_id == p_dp,
                        deployment_approvals.c.plan_id == pid_item,
                    ))
                    app_obj = read_object(db, p_dp, "approval", pid_item).value if has_app else None
                    ref_exec_status[pid_item] = dv.status
                    ref_cancel_status[pid_item] = dv.cancellation_status
                    ref_projected_status[pid_item] = project_deployment_status(db, p_dp, plan_obj, bind_row, app_obj)

            # 全量分页校验：顺序、总数及逐条有效状态与 project_deployment_status 100% 一致
            full_items, full_pages, full_total = _paginate_all(
                api, f"/api/projects/{p_dp}/deployment-plans", limit=6, id_field="plan_id",
            )
            assert full_total == 27 and full_pages >= 5
            assert [item["plan_id"] for item in full_items] == ordered_plan_ids
            for item in full_items:
                pid_item = item["plan_id"]
                assert item["status"] == ref_exec_status[pid_item]
                assert item["cancellation_status"] == ref_cancel_status[pid_item]
                eff = resolve_effective_deployment_status(
                    item["status"], item["cancellation_status"], approved=item["approved"],
                )
                assert eff == ref_projected_status[pid_item], (pid_item, eff, ref_projected_status[pid_item])

            # 逐状态过滤 + limit=2 多页翻页校验
            tested_statuses = ("approval_pending", "succeeded", *per_env_statuses)
            for st_filter in tested_statuses:
                items, pages, total_count = _paginate_all(
                    api,
                    f"/api/projects/{p_dp}/deployment-plans",
                    limit=2,
                    id_field="plan_id",
                    extra_params={"status": st_filter},
                )
                if st_filter in _CANCEL_FILTER_STATUSES:
                    expected_ids = [
                        pid_item for pid_item in ordered_plan_ids if ref_projected_status[pid_item] == st_filter
                    ]
                else:
                    expected_ids = [
                        pid_item for pid_item in ordered_plan_ids if ref_exec_status[pid_item] == st_filter
                    ]
                assert len(expected_ids) >= 3, (st_filter, len(expected_ids))
                assert pages >= 2, (st_filter, pages)
                assert total_count == len(expected_ids), (st_filter, total_count, len(expected_ids))
                assert [item["plan_id"] for item in items] == expected_ids, (
                    st_filter,
                    [item["plan_id"] for item in items],
                    expected_ids,
                )
                if st_filter not in _CANCEL_FILTER_STATUSES and st_filter not in {
                    "awaiting_remote_agent",
                    "execution_registered",
                }:
                    # 未取消的纯执行态与 project_deployment_status 集合完全相同
                    projected_ids = [
                        pid_item for pid_item in ordered_plan_ids if ref_projected_status[pid_item] == st_filter
                    ]
                    assert expected_ids == projected_ids, (st_filter, expected_ids, projected_ids)
                status_pagination_summary[st_filter] = {"total": total_count, "pages": pages}
            checks_passed.append("deployment_plans_sql_status_filter_and_cursor_pagination")

            # ------------------------------------------------------------------
            # 2.5 收件箱显式截断提示与无 N+1 查询验证
            # ------------------------------------------------------------------
            p_inbox = "inbox-truncation-n1"
            inbox_proj = create_project(hub, p_inbox, "收件箱截断与无 N+1 验证")
            rel_inbox = _seed_release(
                hub, p_inbox, _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="inbox-v1"), tag="inbox-v1",
            )
            inbox_host = "host-inbox-shared"
            inbox_host_registered = False
            inbox_envs: list[str] = []

            def _add_inbox_pending_plan(idx: int) -> str:
                nonlocal inbox_host_registered
                bid, tgt, tok = create_target_and_env(
                    hub,
                    delivery_app,
                    remote,
                    p_inbox,
                    f"inbox-env-{idx:03d}",
                    host_id=inbox_host,
                    capacity=large_cap,
                    register_pool=not inbox_host_registered,
                )
                inbox_host_registered = True
                inbox_envs.append(bid)
                _drive_plan_to_state(
                    hub, delivery_app, remote, p_inbox, bid, tgt, tok, rel_inbox.release_id,
                    desired_status="approval_pending", key=f"inbox-plan-{idx:03d}",
                )
                return bid

            def _add_inbox_incidents(start_idx: int, end_idx: int, binding_id: str) -> None:
                now_inc = _db_now(hub.worker.normal)
                with UnitOfWork(hub.worker.normal) as uow:
                    for idx in range(start_idx, end_idx):
                        iid = f"inc-inbox-{idx:03d}"
                        inc = Incident(
                            incident_id=iid,
                            project_id=p_inbox,
                            binding_id=binding_id,
                            environment_id="inbox-env-000",
                            group_key=f"svc-{idx:03d}",
                            source="container",
                            reason="stopped",
                            severity="critical" if idx % 2 == 0 else "warning",
                            impact=f"收件箱规模测试故障-{idx:03d}",
                            status="investigating",
                            opened_at=now_inc - timedelta(seconds=idx),
                            updated_at=now_inc - timedelta(seconds=idx),
                            first_failed_at=now_inc - timedelta(seconds=idx),
                            affected_services=("site",),
                            confirmed_release_id=rel_inbox.release_id,
                        )
                        persist_incident(uow.connection, inc, "opened")
                        uow.connection.execute(insert(incident_remediation_states).values(
                            incident_id=iid,
                            project_id=p_inbox,
                            binding_id=binding_id,
                            status="waiting_human",
                            pending_todo_kind="manual_check",
                        ))

            # N = 2 规模：2 条待审批计划 + 2 条故障
            for i in range(2):
                _add_inbox_pending_plan(i)
            _add_inbox_incidents(0, 2, inbox_envs[0])

            probe = DualPoolAuditProbe(hub.api.normal, hub.api.control, admin)
            with probe.measure() as m_small:
                r_small = api.get(f"/api/projects/{p_inbox}/inbox")
            assert r_small.status_code == 200, r_small.text
            b_small = r_small.json()
            assert len(b_small["pending_approvals"]) == 2 and len(b_small["incident_actions"]) == 2
            assert b_small["truncated"] is False
            assert b_small["truncated_sections"] == {
                "tasks": False,
                "pending_approvals": False,
                "config_needed": False,
                "incident_actions": False,
                "human_tests": False,
            }
            inbox_sql_metrics["scale_2"] = int(m_small["total_sql"])

            # N = 20 规模：扩充至 20 条待审批计划 + 20 条故障，验证 SQL 次数无 N+1 增长
            for i in range(2, 20):
                _add_inbox_pending_plan(i)
            _add_inbox_incidents(2, 20, inbox_envs[0])

            with probe.measure() as m_med:
                r_med = api.get(f"/api/projects/{p_inbox}/inbox")
            assert r_med.status_code == 200, r_med.text
            b_med = r_med.json()
            assert len(b_med["pending_approvals"]) == 20 and len(b_med["incident_actions"]) == 20
            assert b_med["truncated"] is False
            inbox_sql_metrics["scale_20"] = int(m_med["total_sql"])
            assert abs(inbox_sql_metrics["scale_20"] - inbox_sql_metrics["scale_2"]) <= 4, (
                f"收件箱存在疑似 N+1 查询：N=2 SQL={inbox_sql_metrics['scale_2']}，N=20 SQL={inbox_sql_metrics['scale_20']}"
            )
            assert inbox_sql_metrics["scale_20"] < 45, inbox_sql_metrics

            # 截断步骤 1：故障超限（66 > 64）
            _add_inbox_incidents(20, 66, inbox_envs[0])
            with probe.measure() as m_inc66:
                r_inc66 = api.get(f"/api/projects/{p_inbox}/inbox")
            assert r_inc66.status_code == 200, r_inc66.text
            b_inc66 = r_inc66.json()
            assert len(b_inc66["incident_actions"]) == 64
            assert b_inc66["truncated"] is True
            assert b_inc66["truncated_sections"] == {
                "tasks": False,
                "pending_approvals": False,
                "config_needed": False,
                "incident_actions": True,
                "human_tests": False,
            }
            inbox_sql_metrics["incidents_66"] = int(m_inc66["total_sql"])
            assert abs(inbox_sql_metrics["incidents_66"] - inbox_sql_metrics["scale_20"]) <= 4, inbox_sql_metrics

            # 截断步骤 2：缺配置待办超限（66 > 64）
            with UnitOfWork(hub.api.normal) as uow:
                uow.connection.execute(
                    insert(delivery_config_todos),
                    [
                        {
                            "todo_id": f"todo-inbox-{idx:03d}",
                            "project_id": p_inbox,
                            "delivery_id": None,
                            "binding_id": inbox_envs[0],
                            "release_id": rel_inbox.release_id,
                            "state": "open",
                            "missing_json": {"missing_resources": True},
                        }
                        for idx in range(66)
                    ],
                )
            b_cfg66 = api.get(f"/api/projects/{p_inbox}/inbox").json()
            assert len(b_cfg66["config_needed"]) == 64
            assert b_cfg66["truncated"] is True
            assert b_cfg66["truncated_sections"] == {
                "tasks": False,
                "pending_approvals": False,
                "config_needed": True,
                "incident_actions": True,
                "human_tests": False,
            }

            # 截断步骤 3：待审批计划超限（66 > 64），同时核对满载 SQL 仍为常数级
            for i in range(20, 66):
                _add_inbox_pending_plan(i)
            with probe.measure() as m_all66:
                r_all66 = api.get(f"/api/projects/{p_inbox}/inbox")
            assert r_all66.status_code == 200, r_all66.text
            b_all66 = r_all66.json()
            assert len(b_all66["pending_approvals"]) == 64
            assert b_all66["truncated"] is True
            assert b_all66["truncated_sections"] == {
                "tasks": False,
                "pending_approvals": True,
                "config_needed": True,
                "incident_actions": True,
                "human_tests": False,
            }
            inbox_sql_metrics["approvals_66_incidents_66"] = int(m_all66["total_sql"])
            assert abs(inbox_sql_metrics["approvals_66_incidents_66"] - inbox_sql_metrics["scale_2"]) <= 8, (
                inbox_sql_metrics
            )

            # 截断步骤 4：活跃任务超限（102 > 100），此时 human_tests 仍为 False
            inbox_src = register_synthetic_source(hub.api.normal, hub.actor, p_inbox, repo_id="inbox-repo")
            with UnitOfWork(hub.api.normal) as uow:
                _, shared_refs = register_project_inputs(
                    uow, hub.actor, p_inbox, "inbox-shared", inbox_src,
                    project_checks(None), "收件箱截断共享任务输入", (), "disabled",
                )
            created_inbox_tasks: list[str] = []
            for idx in range(102):
                tk = create_draft_task(
                    hub.api.normal,
                    hub.tasks,
                    hub.actor,
                    p_inbox,
                    inbox_proj.project.revision,
                    inbox_src,
                    title=f"收件箱任务-{idx:03d}",
                    key=f"inbox-t-{idx:03d}",
                    shared_refs=shared_refs,
                )
                created_inbox_tasks.append(tk.task_id)

            b_tasks102 = api.get(f"/api/projects/{p_inbox}/inbox").json()
            assert b_tasks102["truncated"] is True
            assert b_tasks102["truncated_sections"] == {
                "tasks": True,
                "pending_approvals": True,
                "config_needed": True,
                "incident_actions": True,
                "human_tests": False,
            }

            # 截断步骤 5：对最新的 66 个任务挂载活跃人工测试会话，验证 human_tests 分区截断标记置 True
            newest_66_tasks = created_inbox_tasks[-66:]
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(tasks)
                    .where(tasks.c.project_id == p_inbox, tasks.c.task_id.in_(newest_66_tasks))
                    .values(state="active", input_status="valid")
                )
                uow.connection.execute(
                    insert(human_test_sessions),
                    [
                        {
                            "session_id": f"ht-inbox-{idx:03d}",
                            "project_id": p_inbox,
                            "task_id": tid,
                            "round_id": f"round-inbox-{idx:03d}",
                            "revision": 1,
                            "state": "awaiting_human",
                            "record_json": {
                                "session_id": f"ht-inbox-{idx:03d}",
                                "project_id": p_inbox,
                                "task_id": tid,
                                "round_id": f"round-inbox-{idx:03d}",
                                "revision": 1,
                                "state": "awaiting_human",
                            },
                        }
                        for idx, tid in enumerate(newest_66_tasks)
                    ],
                )
            b_all_trunc = api.get(f"/api/projects/{p_inbox}/inbox").json()
            assert len(b_all_trunc["human_tests"]) == 64
            assert b_all_trunc["truncated"] is True
            assert b_all_trunc["truncated_sections"] == {
                "tasks": True,
                "pending_approvals": True,
                "config_needed": True,
                "incident_actions": True,
                "human_tests": True,
            }
            checks_passed.append("inbox_explicit_truncation_and_constant_sql_without_n_plus_1")

        return {
            "group": "overview_delivery",
            "ok": True,
            "checks_passed": checks_passed,
            "inbox_sql_metrics": inbox_sql_metrics,
            "status_pagination": status_pagination_summary,
        }
    finally:
        admin.dispose()


# ==============================================================================
# 测试组 3：关键索引 EXPLAIN (ANALYZE, FORMAT JSON) 专项检查
# ==============================================================================


def _collect_plan_nodes(plan_root: dict) -> list[dict]:
    nodes: list[dict] = []
    stack = [plan_root]
    while stack:
        current = stack.pop()
        nodes.append(current)
        for child in current.get("Plans") or ():
            stack.append(child)
    return nodes


def _explain_and_assert_index(
    engine,
    *,
    label: str,
    sql_text: str,
    params: dict[str, object],
    table_name: str,
    expected_index: str,
) -> dict[str, object]:
    """在真实默认规划器下执行 EXPLAIN (ANALYZE, FORMAT JSON) 并断言走指定索引、零 Seq Scan。"""
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            raw = conn.execute(text(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql_text}"), params).scalar_one()
            plan_doc = json.loads(raw) if isinstance(raw, str) else raw
            root = plan_doc[0]["Plan"]
            nodes = _collect_plan_nodes(root)
            target_nodes = [
                n for n in nodes
                if n.get("Relation Name") == table_name
                or (n.get("Node Type") in _INDEX_SCAN_TYPES and n.get("Index Name") == expected_index)
            ]
            seq_scans = [
                n for n in nodes
                if n.get("Node Type") == "Seq Scan" and n.get("Relation Name") == table_name
            ]
            index_nodes = [n for n in nodes if n.get("Node Type") in _INDEX_SCAN_TYPES]
            used_indexes = sorted({n["Index Name"] for n in index_nodes if n.get("Index Name")})
            scan_types = sorted({n["Node Type"] for n in index_nodes})

            assert not seq_scans, f"{label} 发生了全表扫描 Seq Scan：{json.dumps(root, ensure_ascii=False)}"
            assert index_nodes, f"{label} 未命中任何索引扫描：{json.dumps(root, ensure_ascii=False)}"
            assert expected_index in used_indexes, (
                f"{label} 未命中预期索引 {expected_index}，实际命中 {used_indexes}：{json.dumps(target_nodes, ensure_ascii=False)}"
            )
            return {
                "label": label,
                "table": table_name,
                "expected_index": expected_index,
                "used_indexes": used_indexes,
                "scan_types": scan_types,
                "execution_time_ms": round(float(plan_doc[0].get("Execution Time", 0.0)), 3),
            }
        finally:
            tx.rollback()


def run_index_plan_checks(fixture, hub) -> dict[str, object]:
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    remote = RemoteApplication(hub.worker.normal, client=hub.client)

    try:
        proj_ids = [f"idx-proj-{i}" for i in range(4)]
        for pid in proj_ids:
            create_project(hub, pid, f"索引执行计划验证-{pid}")
        main_proj = proj_ids[0]
        other_proj = proj_ids[1]

        env_binding_id, _, _ = create_target_and_env(hub, delivery_app, remote, main_proj, "idx-env-main")
        with UnitOfWork(hub.api.normal) as uow:
            seed_env, seed_auth = _save_seed_command(uow, hub.actor, main_proj, "seed-index-anchor-r1", "idx-anchor")
        anchor_cmd_id = seed_env.command_id
        anchor_decision_id = seed_auth.decision_id

        base_now = _db_now(admin)
        n_rows = 2000

        # 批量灌入 6 张核心表的真实样本数据（含足量行宽与高选择率目标键）
        with UnitOfWork(admin) as uow:
            # 1. commands（2000 条，80% release_id 为空，20% 带 release_id 与 prepare schema）
            cmd_ids: list[str] = []
            cmd_batch: list[dict[str, object]] = []
            for idx in range(n_rows):
                cid = f"idx-cmd-{idx:05d}"
                cmd_ids.append(cid)
                pid = main_proj if idx < 1600 else proj_ids[1 + (idx % 3)]
                has_rel = idx < 400
                rel_id = f"idx-rel-{idx % 40:02d}" if has_rel else None
                schema_rev = "deployment-prepare-r1" if (has_rel and idx % 2 == 0) else "project-op-r1"
                cmd_batch.append({
                    "command_id": cid,
                    "caller_kind": "human",
                    "subject_id": hub.actor.principal.subject_id,
                    "delegator_id": None,
                    "project_id": pid,
                    "resource_kind": "project",
                    "resource_id": f"res-{idx % 200:03d}",
                    "idempotency_key": f"idem-idx-{idx:05d}",
                    "request_schema_revision": schema_rev,
                    "release_id": rel_id,
                    "request_digest": _sha256_text(cid),
                    "envelope_json": {"command_id": cid, "padding": "e" * 160},
                    "status_code": 201,
                    "result_json": {"ok": True, "padding": "r" * 160},
                    "audit_session_id": "idx-audit-session",
                    "authorization_decision_id": anchor_decision_id,
                    "created_at": base_now - timedelta(seconds=n_rows - idx),
                })
            uow.connection.execute(insert(commands), cmd_batch)

            # 2. event_log（2400 条，覆盖多 aggregate_id 与稀有 event_type）
            ev_batch: list[dict[str, object]] = []
            for idx in range(2400):
                pid = main_proj if idx < 2000 else other_proj
                agg_id = f"agg-{idx % 200:03d}"
                etype = "consistency.rare_event" if idx < 12 else f"consistency.common_{idx % 30:02d}"
                ev_batch.append({
                    "event_id": f"idx-ev-{idx:05d}",
                    "command_id": anchor_cmd_id,
                    "project_id": pid,
                    "aggregate_kind": "integration",
                    "aggregate_id": agg_id,
                    "aggregate_version": idx + 1,
                    "event_type": etype,
                    "schema_version": "consistency-event-r1",
                    "correlation_id": None,
                    "payload": {"seq": idx, "detail": "x" * 200},
                    "created_at": base_now - timedelta(seconds=2400 - idx),
                })
            uow.connection.execute(insert(event_log), ev_batch)

            # 3. evidence_logs（2000 条，30 秒步长，仅最早 10 条落在过期阈值之前）
            log_origin = base_now - timedelta(seconds=30 * n_rows)
            log_batch = [
                {
                    "binding_id": env_binding_id,
                    "service": "site",
                    "at": log_origin + timedelta(seconds=30 * idx),
                    "lines_json": [{"msg": f"line-{idx}-" + ("L" * 220)}],
                    "truncated": False,
                    "gap": False,
                }
                for idx in range(n_rows)
            ]
            uow.connection.execute(insert(evidence_logs), log_batch)

            # 4. evidence_metrics（2400 条：60s 与 300s 各 1200 条，仅最早 10 条 60s 样本在过期阈值之前）
            metric_origin = base_now - timedelta(seconds=60 * 1200)
            metric_batch: list[dict[str, object]] = []
            for idx in range(1200):
                ts_m = metric_origin + timedelta(seconds=60 * idx)
                for period in (60, 300):
                    metric_batch.append({
                        "binding_id": env_binding_id,
                        "period_seconds": period,
                        "at": ts_m,
                        "source": "site",
                        "last_at": ts_m,
                        "samples": 1,
                        "state": "running",
                        "cpu_millicores": 120,
                        "memory_bytes": 64 * 1024 * 1024,
                        "duration_ms": 15,
                        "failures": 0,
                        "gap": False,
                    })
            uow.connection.execute(insert(evidence_metrics), metric_batch)

            # 5. project_deliveries（2000 条，复用已写入 commands；仅 8 条包含目标 binding_id）
            dlv_batch: list[dict[str, object]] = []
            for idx in range(n_rows):
                pid = main_proj if idx < 1400 else proj_ids[1 + (idx % 3)]
                bindings_val = ["env-rare-target"] if idx < 8 else [f"env-common-{idx % 40:02d}"]
                dlv_batch.append({
                    "delivery_id": f"idx-dlv-{idx:05d}",
                    "project_id": pid,
                    "task_id": None,
                    "command_id": cmd_ids[idx],
                    "origin": "release",
                    "source_id": "repo-idx",
                    "source_revision_id": None,
                    "source_commit": "a" * 40,
                    "target_branch": "refs/heads/main",
                    "release_id": f"idx-rel-{idx % 40:02d}",
                    "project_revision": 1,
                    "policy_json": {"target_branch": "main", "monitoring": "disabled", "padding": "p" * 200},
                    "binding_ids": bindings_val,
                    "created_at": base_now - timedelta(seconds=n_rows - idx),
                })
            uow.connection.execute(insert(project_deliveries), dlv_batch)

            # 6. deployment_plans（2000 条，100 个 config_revision_id × 100 个 binding_id）
            plan_batch: list[dict[str, object]] = []
            for idx in range(n_rows):
                pid = main_proj if idx < 1600 else other_proj
                plan_id = f"idx-plan-{idx:05d}"
                plan_batch.append({
                    "plan_id": plan_id,
                    "project_id": pid,
                    "digest": _sha256_text(plan_id),
                    "value_json": {"plan_id": plan_id, "padding": "d" * 240},
                    "command_id": anchor_cmd_id,
                    "authorization_decision_id": anchor_decision_id,
                    "created_at": base_now - timedelta(seconds=n_rows - idx),
                    "delivery_id": None,
                    "binding_id": f"idx-bind-{idx % 100:03d}",
                    "release_id": f"idx-rel-{idx % 40:02d}",
                    "config_revision_id": f"idx-cfg-{idx % 100:03d}",
                })
            uow.connection.execute(insert(deployment_plans), plan_batch)

        # 以表属主角色刷新统计信息，确保真实成本规划器感知分布
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for tbl in (
                "event_log",
                "evidence_logs",
                "evidence_metrics",
                "project_deliveries",
                "commands",
                "deployment_plans",
            ):
                conn.exec_driver_sql(f"ANALYZE cloudhelm.{tbl}")

        log_before_at = log_origin + timedelta(seconds=30 * 10)
        metric_before_at = metric_origin + timedelta(seconds=60 * 10)

        plan_results = [
            _explain_and_assert_index(
                hub.api.normal,
                label="event_log_by_aggregate_created",
                sql_text=(
                    "SELECT event_id, event_type, created_at FROM cloudhelm.event_log "
                    "WHERE project_id = :pid AND aggregate_kind = 'integration' AND aggregate_id = :agg_id "
                    "ORDER BY created_at DESC LIMIT 10"
                ),
                params={"pid": main_proj, "agg_id": "agg-005"},
                table_name="event_log",
                expected_index="ix_event_log_project_aggregate_created",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="event_log_by_type_created",
                sql_text=(
                    "SELECT event_id, aggregate_id, created_at FROM cloudhelm.event_log "
                    "WHERE project_id = :pid AND event_type = :etype AND created_at >= :since "
                    "ORDER BY created_at DESC LIMIT 10"
                ),
                params={
                    "pid": main_proj,
                    "etype": "consistency.rare_event",
                    "since": base_now - timedelta(hours=2),
                },
                table_name="event_log",
                expected_index="ix_event_log_project_type_created",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="evidence_logs_select_by_at",
                sql_text="SELECT binding_id, service, at FROM cloudhelm.evidence_logs WHERE at < :before_at",
                params={"before_at": log_before_at},
                table_name="evidence_logs",
                expected_index="ix_evidence_logs_at",
            ),
            _explain_and_assert_index(
                hub.worker.normal,
                label="evidence_logs_delete_by_at",
                sql_text="DELETE FROM cloudhelm.evidence_logs WHERE at < :before_at",
                params={"before_at": log_before_at},
                table_name="evidence_logs",
                expected_index="ix_evidence_logs_at",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="evidence_metrics_select_by_period_and_at",
                sql_text=(
                    "SELECT binding_id, at FROM cloudhelm.evidence_metrics "
                    "WHERE period_seconds = 60 AND at < :before_at"
                ),
                params={"before_at": metric_before_at},
                table_name="evidence_metrics",
                expected_index="ix_evidence_metrics_at_period",
            ),
            _explain_and_assert_index(
                hub.worker.normal,
                label="evidence_metrics_delete_by_period_and_at",
                sql_text="DELETE FROM cloudhelm.evidence_metrics WHERE period_seconds = 60 AND at < :before_at",
                params={"before_at": metric_before_at},
                table_name="evidence_metrics",
                expected_index="ix_evidence_metrics_at_period",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="project_deliveries_by_binding_ids_gin",
                sql_text=(
                    "SELECT delivery_id FROM cloudhelm.project_deliveries "
                    "WHERE project_id = :pid AND binding_ids @> CAST(:binding_json AS jsonb)"
                ),
                params={"pid": main_proj, "binding_json": '["env-rare-target"]'},
                table_name="project_deliveries",
                expected_index="ix_project_deliveries_binding_ids",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="project_deliveries_by_project_created_desc",
                sql_text=(
                    "SELECT delivery_id, created_at FROM cloudhelm.project_deliveries "
                    "WHERE project_id = :pid ORDER BY created_at DESC, delivery_id DESC LIMIT 20"
                ),
                params={"pid": other_proj},
                table_name="project_deliveries",
                expected_index="ix_project_deliveries_project_created",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="commands_by_project_resource_created",
                sql_text=(
                    "SELECT command_id, created_at FROM cloudhelm.commands "
                    "WHERE project_id = :pid AND resource_kind = 'project' AND resource_id = :rid "
                    "ORDER BY created_at DESC LIMIT 10"
                ),
                params={"pid": main_proj, "rid": "res-005"},
                table_name="commands",
                expected_index="ix_commands_project_resource_created",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="commands_by_project_release_schema",
                sql_text=(
                    "SELECT command_id, created_at FROM cloudhelm.commands "
                    "WHERE project_id = :pid AND release_id IS NOT NULL AND release_id = :rel_id "
                    "AND request_schema_revision = :schema_rev "
                    "ORDER BY created_at DESC LIMIT 10"
                ),
                params={
                    "pid": main_proj,
                    "rel_id": "idx-rel-02",
                    "schema_rev": "deployment-prepare-r1",
                },
                table_name="commands",
                expected_index="ix_commands_project_release_schema",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="deployment_plans_by_project_config_revision",
                sql_text=(
                    "SELECT plan_id, created_at FROM cloudhelm.deployment_plans "
                    "WHERE project_id = :pid AND config_revision_id = :cfg_id "
                    "ORDER BY created_at DESC LIMIT 10"
                ),
                params={"pid": main_proj, "cfg_id": "idx-cfg-007"},
                table_name="deployment_plans",
                expected_index="ix_deployment_plans_project_config_revision",
            ),
            _explain_and_assert_index(
                hub.api.normal,
                label="deployment_plans_by_project_binding_created",
                sql_text=(
                    "SELECT plan_id, created_at FROM cloudhelm.deployment_plans "
                    "WHERE project_id = :pid AND binding_id = :bid "
                    "ORDER BY created_at DESC, plan_id DESC LIMIT 20"
                ),
                params={"pid": main_proj, "bid": "idx-bind-007"},
                table_name="deployment_plans",
                expected_index="ix_deployment_plans_binding_page",
            ),
        ]

        return {
            "group": "index_plans",
            "ok": True,
            "plans_checked": len(plan_results),
            "plans": plan_results,
        }
    finally:
        admin.dispose()


# ==============================================================================
# 独立执行入口
# ==============================================================================


def _run_in_isolated_hub(label: str, fn) -> dict[str, object]:
    started_at = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    with TemporaryDirectory(prefix=f"ch-consistency-{label}-") as root:
        root_path = Path(root)
        delivery_key = create_secret_key_file(root_path, "delivery-secret.key")
        env_updates = {
            "CLOUDHELM_STATE_ROOT": root,
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(delivery_key),
        }
        with patch.dict(os.environ, env_updates):
            with isolated_hub() as source, services(*source) as hub:
                result = fn(source[0], hub)
    return {
        **result,
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "duration_seconds": round(time.perf_counter() - t0, 3),
    }


def _print_summary(report: dict[str, object]) -> None:
    print("\n================ 查询一致性与关键索引执行计划验收汇总 ================")
    for name, detail in (report.get("groups") or {}).items():
        if not isinstance(detail, dict):
            continue
        state_text = "通过" if detail.get("ok") else "失败"
        duration = detail.get("duration_seconds", "-")
        print(f"\n[{name}] {state_text}（耗时 {duration}s）")
        for item in detail.get("checks_passed") or ():
            print(f"  [PASS] {item}")
        for plan in detail.get("plans") or ():
            print(
                f"  [PASS] {plan['label']} -> {plan['used_indexes']} "
                f"({', '.join(plan['scan_types'])}, {plan['execution_time_ms']} ms)"
            )
        if not detail.get("ok"):
            print(f"  [FAIL] {detail.get('error_type')}: {detail.get('error_message')}")
    print("========================================================================\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="查询一致性、分页下推与关键索引执行计划集成测试")
    parser.add_argument(
        "--groups",
        default="task_stage,overview_delivery,index_plans",
        help="要运行的测试组名称，逗号分隔（默认 task_stage,overview_delivery,index_plans）",
    )
    args = parser.parse_args()
    selected = [g.strip() for g in args.groups.split(",") if g.strip()]

    dispatch = {
        "task_stage": run_task_stage_consistency,
        "overview_delivery": run_overview_release_delivery_consistency,
        "index_plans": run_index_plan_checks,
    }

    overall_started = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    results: dict[str, object] = {}
    failed: list[str] = []

    for gid in selected:
        if gid not in dispatch:
            print(f"未知测试组名称：{gid}")
            return 2
        try:
            out = _run_in_isolated_hub(gid, dispatch[gid])
            results[gid] = out
            if not out.get("ok"):
                failed.append(gid)
        except Exception as error:
            frames = [
                f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                for f in traceback.extract_tb(error.__traceback__)[-10:]
            ]
            results[gid] = {
                "group": gid,
                "ok": False,
                "error_type": type(error).__name__,
                "error_message": str(error)[:2000],
                "frames": frames,
            }
            failed.append(gid)

    report = {
        "suite": "query_consistency",
        "status": "passed" if not failed else "failed",
        "started_at_utc": overall_started,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "total_duration_seconds": round(time.perf_counter() - t0, 3),
        "failed_groups": failed,
        "groups": results,
    }
    _print_summary(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
