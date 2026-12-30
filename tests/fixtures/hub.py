"""在临时 PostgreSQL 和独立 Git 目录中创建隔离的 Hub 测试夹具。"""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
from pathlib import Path
import socket
from types import SimpleNamespace
from uuid import uuid4

from dbos import DBOSClient, DBOSPortableJSONSerializer
from sqlalchemy import func, insert, select

from database.commands import save_result
from database.connection import create_business_pools, create_engine_from_settings
from database.uow import UnitOfWork
from modules.bootstrap_hooks import register_all_hooks

register_all_hooks()
from modules.collaboration.task_entry import TaskAgentApplication
from modules.artifacts.registry_store import register_artifact_location_in_uow
from modules.builds.commands import accept_build
from modules.builds.queries import read_build_intent
from modules.builds.receipts import (
    _CONTENT_PROOF,
    _EXECUTION_PROOF,
    _VerifiedBuildContent,
    _VerifiedBuildObservation,
    register_verified_build_content,
    register_verified_build_observation,
)
from modules.collaboration.application import TaskApplication
from modules.delivery.deployment_store import read_object
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource, _authenticated_actor
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.password_auth import exchange_pairing_code
from modules.projects.tables import projects
from modules.releases.acceptance import record_source_acceptance, source_acceptance_ref
from modules.releases.commands import create_release
from modules.releases.tables import release_validations
from modules.releases.validation import RELEASE_VALIDATION_SCHEMA, build_validation_configuration
from modules.compose.validation_recipe import (
    artifacts_digest,
    compile_release_bundle,
    runtime_verification_digest,
)
from modules.repositories.revisions import source_revision_digest
from modules.repositories.tables import repositories, source_revisions
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from packages.contracts.common.primitives import Contract, delivery_digest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.deployments.requests import CreateReleaseRequest
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    LoginResult,
    MaintenanceIssuePairingCodeRequest,
    PairingExchangeRequest,
)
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
    build_digest,
)
from packages.contracts.releases.build_requests import BuildDefinition, RequestBuildRequest
from packages.contracts.releases.validations import (
    RecordSourceAcceptanceRequest,
    ReleaseValidationRecord,
)
from packages.contracts.workspaces.git import RegisteredGitSource
from packages.contracts.workspaces.records import workspace_metadata_digest
from tests.fixtures.database import DatabaseFixture, database_fixture
from tests.fixtures.target import register_target_pool

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "reference-notes"


def guard(view):
    return dict(expected_version=view.version, expected_control_revision=view.control_revision,
                expected_input_validity_revision=view.input_validity_revision)


def client_for(engine):
    return DBOSClient(system_database_engine=engine, dbos_system_schema=DBOS_SCHEMA,
                      application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
                      use_listen_notify=False, retry_connection_errors=False)


@dataclass(frozen=True, slots=True)
class HubFixture(DatabaseFixture):
    owner_session: LoginResult | None = field(default=None, repr=False)

    @property
    def owner_access_token(self) -> str:
        if self.owner_session is None:
            raise RuntimeError("owner_session_not_initialized")
        return self.owner_session.access_token

    @property
    def owner_refresh_token(self) -> str:
        if self.owner_session is None:
            raise RuntimeError("owner_session_not_initialized")
        return self.owner_session.refresh_token


def issue_test_session(
    migrator_engine,
    api_engine,
    user_id: str,
    *,
    lifetime_seconds: int = 2592000,
) -> LoginResult:
    """通过配对码流程在内存中为测试用户签发双令牌会话（不写入磁盘令牌文件）。"""
    maintenance = IdentityMaintenance(migrator_engine)
    pairing = maintenance.issue_pairing_code(
        MaintenanceIssuePairingCodeRequest(
            user_id=user_id,
            lifetime_seconds=lifetime_seconds,
            code_ttl_seconds=300,
        )
    )
    assert pairing.pairing_code is not None
    return exchange_pairing_code(api_engine, PairingExchangeRequest(pairing_code=pairing.pairing_code))


@contextmanager
def isolated_hub(*, port=None):
    if port is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    with database_fixture(port=port) as fixture:
        migrator_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        api_engine = create_engine_from_settings(fixture.settings("api"), purpose="control")
        with ExitStack() as cleanup:
            cleanup.callback(api_engine.dispose)
            cleanup.callback(migrator_engine.dispose)
            maintenance = IdentityMaintenance(migrator_engine)
            maintenance.create_user(CreateUserRequest(user_id="owner", display_name="便签负责人"))
            owner_session = issue_test_session(migrator_engine, api_engine, "owner")
        hub_fixture = HubFixture(
            fixture.project_name,
            fixture.port,
            fixture.runtime_dir,
            fixture.baseline,
            owner_session=owner_session,
        )
        (fixture.runtime_dir / "git").mkdir(mode=0o700)
        (fixture.runtime_dir / "workspaces").mkdir(mode=0o700)
        try:
            yield hub_fixture, owner_session.identity.session_id
        finally:
            # 冻结的候选只读。只在所有进程结束后恢复临时目录权限，交给夹具清理。
            for folder in (fixture.runtime_dir / "workspaces" / "candidates").rglob("*/"):
                folder.chmod(0o700)


@contextmanager
def services(fixture, session_id):
    def register_target_hosts(*targets):
        with ExitStack() as setup:
            engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
            setup.callback(engine.dispose)
            with UnitOfWork(engine) as uow:
                for target in targets:
                    register_target_pool(uow, target)

    with ExitStack() as cleanup:
        api = create_business_pools(fixture.settings("api"))
        cleanup.callback(api.dispose)
        worker = create_business_pools(fixture.settings("worker"))
        cleanup.callback(worker.dispose)
        client = client_for(api.normal)
        cleanup.callback(client.destroy)
        owner_session = getattr(fixture, "owner_session", None)
        yield SimpleNamespace(
            api=api, worker=worker, client=client, directory=fixture.runtime_dir,
            register_target_hosts=register_target_hosts,
            actor=_authenticated_actor("owner", session_id, 1),
            owner_session=owner_session,
            owner_access_token=owner_session.access_token if owner_session is not None else None,
            owner_refresh_token=owner_session.refresh_token if owner_session is not None else None,
            tasks=TaskApplication(api.normal, api.control, client),
            agents=TaskAgentApplication(api.normal, api.control, client),
        )


class _SeedCommandBody(Contract):
    tag: str


def _save_seed_command(uow, actor, project_id: str, schema: str, tag: str):
    resource = AuthoritativeResource(project_id, "project", project_id)
    authorization = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    authorize_current(uow, actor, resource, "fact.archive")
    intent = CommandIntent(
        request_schema_revision=schema,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=0,
    )
    body = _SeedCommandBody(tag=tag)
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=f"seed-{schema}-{tag}-{uuid4().hex[:12]}",
        request_digest=request_digest(intent, body),
    )
    save_result(uow.connection, envelope, body, status_code=201, authorization=authorization.envelope)
    return envelope, authorization.envelope


def seed_release_in_uow(
    uow,
    *,
    project_id: str,
    actor,
    definition: BuildDefinition,
    artifacts_spec: tuple[tuple[str, str, str, str], ...],
    release_tag: str,
    repository_id: str | None = None,
    source_revision_id: str | None = None,
    source_commit: str | None = None,
    source_tree_id: str | None = None,
    source_manifest_digest: str | None = None,
    target_branch: str = "refs/heads/main",
    delivery_id: str | None = None,
    registry_references: dict[str, tuple[str, ...]] | None = None,
    archive_bytes: int = 4096,
) -> ReleaseManifest:
    """在临时测试事务中按阶段 4 完整外键与校验链真实落库一份只读源码 Release。

    artifacts_spec 每项为 (role, archive_digest, manifest_digest, config_digest)。
    """
    db = uow.connection
    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)

    # 1. 确保存在仓库与只读源码版本
    commit_sha = source_commit or ("c" * 40)
    repo_row = None
    if repository_id is not None:
        repo_row = db.execute(select(repositories).where(
            repositories.c.project_id == project_id,
            repositories.c.repository_id == repository_id,
        )).mappings().one_or_none()
    elif source_revision_id is not None:
        srev_existing = db.execute(select(source_revisions).where(
            source_revisions.c.project_id == project_id,
            source_revisions.c.source_revision_id == source_revision_id,
        )).mappings().one_or_none()
        if srev_existing is not None:
            repository_id = srev_existing["repository_id"]
            commit_sha = srev_existing["commit_sha"]
            repo_row = db.execute(select(repositories).where(
                repositories.c.project_id == project_id,
                repositories.c.repository_id == repository_id,
            )).mappings().one_or_none()
    if repo_row is None:
        repo_row = db.execute(select(repositories).where(
            repositories.c.project_id == project_id,
        ).order_by(repositories.c.registered_at.desc(), repositories.c.repository_id.desc()).limit(1)).mappings().one_or_none()

    if repo_row is None:
        repo_env, repo_auth = _save_seed_command(uow, actor, project_id, "seed-repository-r1", release_tag)
        repo_id = repository_id or ("repo-" + repo_env.command_id)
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
        srev_id_init = make_source_revision_id(repo_id, commit_sha, "")
        db.execute(insert(repositories).values(
            repository_id=repo_id,
            project_id=project_id,
            source_revision=1,
            kind="managed_bare",
            repository_url=None,
            credential_id=None,
            target_branch=target_branch,
            subdirectory="",
            latest_source_revision_id=srev_id_init,
            latest_commit=commit_sha,
            source_json=source_obj.model_dump(mode="json"),
            source_digest=workspace_metadata_digest(source_obj),
            registered_by_command_id=repo_env.command_id,
            authorization_decision_id=repo_auth.decision_id,
            registered_at=now,
            updated_at=now,
        ))
        resolved_branch = target_branch
        resolved_subdir = ""
    else:
        repo_id = repo_row["repository_id"]
        resolved_branch = repo_row["target_branch"]
        resolved_subdir = repo_row["subdirectory"]

    srev_id = source_revision_id or make_source_revision_id(repo_id, commit_sha, resolved_subdir)
    srev_row = db.execute(select(source_revisions).where(
        source_revisions.c.project_id == project_id,
        source_revisions.c.source_revision_id == srev_id,
    )).mappings().one_or_none()
    if srev_row is None:
        srev_env, srev_auth = _save_seed_command(uow, actor, project_id, "seed-source-rev-r1", release_tag)
        tree_id = source_tree_id or hashlib.sha1(f"tree:{repo_id}:{commit_sha}:{resolved_subdir}".encode("utf-8")).hexdigest()
        manifest_file_digest = source_manifest_digest or (
            "sha256:" + hashlib.sha256(
                f"manifest:{repo_id}:{commit_sha}:{resolved_subdir}".encode("utf-8")
            ).hexdigest()
        )
        rev_record = SourceRevisionRecord(
            source_revision_id=srev_id,
            project_id=project_id,
            repository_id=repo_id,
            branch=resolved_branch,
            commit_sha=commit_sha,
            subdirectory=resolved_subdir,
            tree_id=tree_id,
            file_manifest_digest=manifest_file_digest,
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
    else:
        rev_record = SourceRevisionRecord.model_validate(srev_row["value_json"])

    # 2. 通过真实 accept_build 创建并登记 source_revision 构建、制品目录与观测证据
    effective_args = dict(definition.build_args)
    build_req = RequestBuildRequest(
        source_kind="source_revision",
        source_revision_id=rev_record.source_revision_id,
        definition=definition,
        build_args=effective_args,
    )
    accepted_build = accept_build(
        uow,
        actor,
        project_id,
        build_req,
        idempotency_key=f"seed-build-{release_tag}-{uuid4().hex[:12]}",
        enqueue_operation=None,
    )
    assert accepted_build.status_code == 202 and accepted_build.body.outcome == "accepted", (
        accepted_build.status_code, accepted_build.body,
    )
    build_run_id = accepted_build.body.build_run_id
    build_op_id = accepted_build.body.operation_id
    b_input_digest = accepted_build.body.build_input_digest
    b_phys_digest = accepted_build.body.request_digest
    v_digest = accepted_build.body.variant_digest

    unique_contents: dict[str, ArtifactContent] = {}
    artifact_records = []
    exec_artifacts = []
    for role, arch_digest, man_digest, cfg_digest in sorted(artifacts_spec, key=lambda item: item[0]):
        storage_id = "oci-" + arch_digest.removeprefix("sha256:")
        if storage_id not in unique_contents:
            layer_digest = "sha256:" + hashlib.sha256(
                f"layer:{arch_digest}".encode("utf-8")
            ).hexdigest()
            unique_contents[storage_id] = ArtifactContent(
                storage_id=storage_id,
                archive_digest=arch_digest,
                archive_bytes=archive_bytes,
                platform=definition.platform,
                manifest=OciDescriptor(media_type=OCI_MANIFEST, digest=man_digest, size_bytes=512),
                config=OciDescriptor(media_type=OCI_CONFIG, digest=cfg_digest, size_bytes=512),
                image_id=cfg_digest,
                layers=(OciDescriptor(media_type=OCI_LAYER, digest=layer_digest, size_bytes=1024),),
            )
        content_obj = unique_contents[storage_id]
        artifact_records.append(build_artifact_record(role, content_obj))
        exec_artifacts.append(BuildExecutionArtifact(
            role=role,
            storage_id=storage_id,
            manifest_digest=man_digest,
            config_digest=cfg_digest,
            loaded_image_id=cfg_digest,
            docker_identity_kind="oci_config",
            platform=definition.platform,
        ))
    sorted_artifacts = tuple(sorted(artifact_records, key=lambda item: item.role))
    register_verified_build_content(
        uow,
        build_op_id,
        _VerifiedBuildContent(
            operation_id=build_op_id,
            build_input_digest=b_input_digest,
            artifacts=sorted_artifacts,
            observed_at=now,
            _proof=_CONTENT_PROOF,
            contents=tuple(unique_contents.values()),
        ),
        actor=actor,
    )
    if registry_references:
        by_role = {item.role: unique_contents[item.storage_id] for item in sorted_artifacts}
        for role, refs in registry_references.items():
            if role in by_role and refs:
                register_artifact_location_in_uow(
                    uow,
                    project_id,
                    by_role[role],
                    store_kind="hub",
                    source_kind="build",
                    source_operation_id=build_op_id,
                    metadata={"registry_verified": True, "registry_references": list(refs)},
                )

    method_ref = EngineeringRef(
        kind="method",
        object_id=f"seed-build-method-{release_tag}",
        revision="1",
        authority="execution",
        digest="sha256:" + hashlib.sha256(f"method:{release_tag}".encode("utf-8")).hexdigest(),
        digest_algorithm="sha256",
    )
    obs = BuildExecutionObservation(
        observation_id="obs-" + uuid4().hex,
        operation_id=build_op_id,
        request_digest=b_phys_digest,
        build_input_digest=b_input_digest,
        executor_instance_id="seed-builder-1",
        executor_generation=1,
        closure="ended_reconciled",
        exit_code=0,
        artifacts=tuple(exec_artifacts),
        method_ref=method_ref,
        observed_at=now,
    )
    register_verified_build_observation(
        uow, build_op_id, _VerifiedBuildObservation(observation=obs, _proof=_EXECUTION_PROOF), actor=actor,
    )

    # 3. 若项目或项目描述要求独立验收，登记 passed 的 source_acceptance
    policy_raw = db.scalar(select(projects.c.delivery_policy).where(projects.c.project_id == project_id))
    policy = DeliveryPolicy.model_validate(policy_raw or {})
    acceptance_ref: EngineeringRef | None = None
    if definition.acceptance.mode != "none" or policy.acceptance == "required":
        checks = tuple(definition.acceptance.check_ids()) or ("seed.verified",)
        acc = record_source_acceptance(
            uow,
            actor,
            project_id,
            RecordSourceAcceptanceRequest(
                source_revision_id=rev_record.source_revision_id,
                build_operation_id=build_op_id,
                status="passed",
                required_checks=checks,
                passed_checks=checks,
                summary=f"seed acceptance for {release_tag}",
            ),
            idempotency_key=f"seed-acc-{release_tag}-{uuid4().hex[:12]}",
        )
        acceptance_ref = source_acceptance_ref(acc)

    # 4. 登记已通过的发布验证记录
    _, build_record = read_build_intent(db, build_op_id)
    bundle = compile_release_bundle(definition, sorted_artifacts)
    compiled = bundle.release
    val_env, val_auth = _save_seed_command(uow, actor, project_id, RELEASE_VALIDATION_SCHEMA, release_tag)
    val_op_id = "release-validation-" + val_env.command_id
    ver_cfg, _ = build_validation_configuration(val_op_id, compiled)
    rt_digest = runtime_verification_digest(build_record, sorted_artifacts, ver_cfg, runtime=compiled)
    runtime_ref = EngineeringRef(
        kind="evidence",
        object_id="release-validation-" + val_op_id,
        revision=RELEASE_VALIDATION_SCHEMA,
        authority="releases",
        digest=rt_digest,
        digest_algorithm="sha256",
    )
    build_ref = EngineeringRef(
        kind="build",
        object_id=build_run_id,
        revision="1",
        authority="builds",
        digest=build_digest(build_record),
        digest_algorithm="sha256",
    )
    raw_refs = [runtime_ref, build_ref]
    if acceptance_ref is not None:
        raw_refs.append(acceptance_ref)
    verification_refs = tuple(sorted(raw_refs, key=lambda item: item.model_dump_json()))
    art_digest = artifacts_digest(sorted_artifacts)
    val_record = ReleaseValidationRecord(
        operation_id=val_op_id,
        command_id=val_env.command_id,
        project_id=project_id,
        source_kind="source_revision",
        source_revision_id=rev_record.source_revision_id,
        build_operation_id=build_op_id,
        task_id=None,
        delivery_id=delivery_id,
        state="succeeded",
        stage="finished",
        reservation_id=None,
        acceptance_ref=acceptance_ref,
        human_test_ref=None,
        variant_digest=v_digest,
        artifacts=sorted_artifacts,
        artifacts_digest=art_digest,
        verification_config_digest=delivery_digest(ver_cfg),
        verification_configuration=ver_cfg,
        verification_refs=verification_refs,
        reason_code=None,
        created_at=now,
        updated_at=now,
        finished_at=now,
    )
    register_operation(
        db,
        operation_id=val_op_id,
        project_id=project_id,
        kind="release_check",
        owner_kind="project",
        owner_id=project_id,
        command_id=val_env.command_id,
        request_digest=val_env.request_digest,
        record_id=val_op_id,
        authorization_action=val_env.action,
        input_version=build_op_id,
        task_id=None,
        control_revision=None,
    )
    db.execute(insert(release_validations).values(
        operation_id=val_op_id,
        command_id=val_env.command_id,
        project_id=project_id,
        source_kind="source_revision",
        source_revision_id=rev_record.source_revision_id,
        build_operation_id=build_op_id,
        task_id=None,
        delivery_id=delivery_id,
        acceptance_ref_json=acceptance_ref.model_dump(mode="json") if acceptance_ref else None,
        human_test_ref_json=None,
        state="succeeded",
        stage="finished",
        reservation_id=None,
        artifacts_digest=art_digest,
        verification_config_digest=val_record.verification_config_digest,
        value_json=val_record.model_dump(mode="json"),
        digest=delivery_digest(val_record),
        authorization_decision_id=val_auth.decision_id,
        created_at=now,
        updated_at=now,
        finished_at=now,
    ))

    # 5. 通过真实 create_release 生成并落库不可变 Release
    created = create_release(
        uow,
        actor,
        project_id,
        CreateReleaseRequest(validation_operation_id=val_op_id, delivery_id=delivery_id),
        idempotency_key=f"seed-release-{release_tag}-{uuid4().hex[:12]}",
    )
    assert created.status_code == 201 and created.body.outcome == "created", (created.status_code, created.body)
    return read_object(db, project_id, "release", created.body.object_id).value
