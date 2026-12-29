"""独立 Release 创建、去重、列表查询以及发布模块统一应用入口。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.common.text_safety import safe_context_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_declarations, tasks
from modules.compose.compose import ComposeParseError, bind_environment_config
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.projects.deliveries import update_project_delivery_in_uow
from modules.projects.tables import project_deliveries
from modules.releases.acceptance import (
    list_source_acceptances,
    read_source_acceptance,
    record_source_acceptance,
    revoke_source_acceptance,
)
from modules.releases.requests import (
    enqueue_delivery_advance_in_uow,
    load_source_revision_definition,
    read_delivery_start_options,
    start_project_delivery,
)
from modules.releases.source_verifications import (
    accept_source_verification,
    list_source_verifications,
    read_source_verification,
)
from modules.releases.tables import releases
from modules.releases.validation import (
    accept_release_validation,
    list_release_validations,
    read_release_validation,
    revoke_release_validation,
    verify_validation_basis,
)
from modules.compose.validation_recipe import (
    artifacts_digest,
    build_variant,
    compile_release_bundle,
    config_manifest_digest,
    delivery_digest,
    variant_digest,
)
from modules.releases.validity import (
    check_release_validity,
    check_runtime_evidence,
    revoke_release,
)
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from modules.workflow.engineering_enqueuers import source_verification_enqueuer
from modules.workflow.hooks import require_hook
from packages.contracts.deployments.records import ReleaseListView, ReleaseManifest, ReleaseView
from packages.contracts.deployments.requests import (
    CreateReleaseRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
    DeliveryHttpResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.source_verifications import (
    SourceVerificationListView,
    SourceVerificationView,
    StartSourceVerificationRequest,
)
from packages.contracts.releases.validations import (
    ProjectDeliveryCommandResult,
    RecordSourceAcceptanceRequest,
    ReleaseValidationListView,
    ReleaseValidationRecord,
    ReleaseValidityView,
    RevokeEvidenceRequest,
    SourceAcceptanceListView,
    SourceAcceptanceRecord,
    StartProjectDeliveryRequest,
    StartReleaseValidationRequest,
)

RELEASE_CREATE_SCHEMA = "release-create-r2"


def _compute_release_input_digest(
    *,
    project_id: str,
    source_kind: str,
    source_revision_id: str,
    build_operation_id: str,
    variant_digest_value: str,
    artifacts_digest_value: str,
    runtime_digest: str,
    verification_refs,
) -> str:
    return delivery_digest({
        "project_id": project_id,
        "source_kind": source_kind,
        "source_revision_id": source_revision_id,
        "build_operation_id": build_operation_id,
        "variant_digest": variant_digest_value,
        "artifacts_digest": artifacts_digest_value,
        "runtime_digest": runtime_digest,
        "verification_refs": [
            ref.model_dump(mode="json")
            for ref in sorted(verification_refs, key=lambda item: item.model_dump_json())
        ],
    })


def _link_delivery_release(db, project_id: str, delivery_id: str | None, release_id: str) -> None:
    if delivery_id is None:
        return
    update_project_delivery_in_uow(
        db,
        delivery_id=delivery_id,
        project_id=project_id,
        only_when_release_unset=True,
        release_id=release_id,
    )


def create_release(
    uow,
    actor,
    project_id: str,
    request: CreateReleaseRequest,
    *,
    idempotency_key: str,
    command_id: str | None = None,
    enqueue_prepare=None,
) -> DeliveryHttpResult:
    """仅凭发布验证记录 ID 创建不可变 Release，按发布输入摘要确定性去重。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)
    if type(request) is not CreateReleaseRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    resource = AuthoritativeResource(project_id, "project", project_id)
    authorization = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=RELEASE_CREATE_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=0,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=command_id or uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(
            intent,
            DeliveryCommandBody(target_id=None, request=request.model_dump(mode="json")),
        ),
    )
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return DeliveryHttpResult(
            status_code=existing.status_code,
            body=DeliveryCommandResult.model_validate(existing.result),
        )

    delivery_id: str | None = None
    reused_duplicate = False
    newly_linked_delivery = False
    try:
        with db.begin_nested():
            validation = read_release_validation(
                db, project_id, request.validation_operation_id, for_update=True,
            )
            if validation is None:
                raise TaskBoundaryError("release_validation_not_found", status_code=404)
            if validation.revoked_at is not None or validation.state == "revoked":
                raise TaskBoundaryError("release_validation_revoked")
            if validation.state != "succeeded":
                raise TaskBoundaryError("release_validation_not_succeeded")
            if validation.verification_configuration is None or not validation.verification_refs:
                raise TaskBoundaryError("release_verification_incomplete")

            basis = verify_validation_basis(
                db,
                project_id,
                validation.source_kind,
                validation.build_operation_id,
                expected_acceptance_ref=validation.acceptance_ref,
                for_update_task=(validation.source_kind == "task_merge"),
            )
            build_record = basis.build_view.record
            v_digest = variant_digest(build_record)
            if validation.variant_digest != v_digest:
                raise TaskBoundaryError("release_variant_mismatch", status_code=422)
            artifacts = tuple(sorted(basis.build_view.content.artifacts, key=lambda item: item.role))
            art_digest = artifacts_digest(artifacts)
            if artifacts != validation.artifacts or art_digest != validation.artifacts_digest:
                raise TaskBoundaryError("release_validation_binding_mismatch")

            bundle = compile_release_bundle(build_record.fixed_inputs.definition, artifacts)
            runtime_spec = bundle.release
            cfg_manifest = bundle.config_manifest
            cfg_digest = config_manifest_digest(cfg_manifest)
            bind_environment_config(runtime_spec, validation.verification_configuration)

            delivery_id = request.delivery_id or validation.delivery_id
            if delivery_id is not None:
                delivery_exists = db.scalar(select(project_deliveries.c.delivery_id).where(
                    project_deliveries.c.project_id == project_id,
                    project_deliveries.c.delivery_id == delivery_id,
                ))
                if delivery_exists is None:
                    raise TaskBoundaryError("delivery_not_found", status_code=404)
            elif validation.task_id is not None:
                delivery_id = db.scalar(select(project_deliveries.c.delivery_id).where(
                    project_deliveries.c.project_id == project_id,
                    project_deliveries.c.task_id == validation.task_id,
                ))

            sorted_refs = tuple(sorted(validation.verification_refs, key=lambda ref: ref.model_dump_json()))
            release_input_digest = _compute_release_input_digest(
                project_id=project_id,
                source_kind=validation.source_kind,
                source_revision_id=validation.source_revision_id,
                build_operation_id=build_record.operation_id,
                variant_digest_value=v_digest,
                artifacts_digest_value=art_digest,
                runtime_digest=runtime_spec.release_digest,
                verification_refs=sorted_refs,
            )

            # 按项目和确定性发布输入摘要加锁去重，防止自动与手动发布或重试重复生成 Release。
            db.execute(select(func.pg_advisory_xact_lock(
                func.hashtext(f"cloudhelm.release:{project_id}:{release_input_digest}"),
            )))
            duplicate = db.execute(select(releases).where(
                releases.c.project_id == project_id,
                releases.c.release_input_digest == release_input_digest,
            ).with_for_update()).mappings().one_or_none()
            reused_duplicate = duplicate is not None
            newly_linked_delivery = False
            if duplicate is not None:
                if duplicate["revoked_at"] is not None:
                    raise TaskBoundaryError("release_revoked")
                if delivery_id is not None:
                    prev_release = db.scalar(select(project_deliveries.c.release_id).where(
                        project_deliveries.c.project_id == project_id,
                        project_deliveries.c.delivery_id == delivery_id,
                    ))
                    newly_linked_delivery = prev_release != duplicate["release_id"]
                _link_delivery_release(db, project_id, delivery_id, duplicate["release_id"])
                result = DeliveryCommandResult(
                    command_id=envelope.command_id,
                    project_id=project_id,
                    outcome="created",
                    code="delivery_object_created",
                    object_id=duplicate["release_id"],
                    digest=duplicate["digest"],
                )
                status = 201
            else:
                definition = build_record.fixed_inputs.definition
                observation = basis.build_view.execution.observation
                manifest = ReleaseManifest(
                    release_id="release-" + release_input_digest[7:],
                    project_id=project_id,
                    source_kind=validation.source_kind,
                    repository_id=build_record.repository_id,
                    source_revision_id=validation.source_revision_id,
                    task_id=validation.task_id,
                    delivery_id=delivery_id,
                    build_run_id=build_record.build_run_id,
                    build_operation_id=build_record.operation_id,
                    validation_operation_id=validation.operation_id,
                    build_input_digest=build_record.build_input_digest,
                    source_commit=build_record.source_commit,
                    input_set=build_record.fixed_inputs.input_set,
                    definition=definition,
                    build_args=dict(build_record.fixed_inputs.build_args),
                    variant=build_variant(definition),
                    variant_digest=v_digest,
                    artifacts=artifacts,
                    runtime=runtime_spec,
                    config_manifest=cfg_manifest,
                    config_manifest_digest=cfg_digest,
                    build_observation_id=observation.observation_id,
                    build_method_ref=observation.method_ref,
                    verification_refs=sorted_refs,
                    verification_configuration=validation.verification_configuration,
                )
                runtime_reasons: list[str] = []
                check_runtime_evidence(db, project_id, manifest, build_record, runtime_reasons)
                if runtime_reasons:
                    raise TaskBoundaryError(runtime_reasons[0])
                manifest_digest = delivery_digest(manifest)
                db.execute(insert(releases).values(
                    release_id=manifest.release_id,
                    project_id=project_id,
                    source_kind=manifest.source_kind,
                    source_revision_id=manifest.source_revision_id,
                    build_operation_id=manifest.build_operation_id,
                    validation_operation_id=manifest.validation_operation_id,
                    variant_digest=manifest.variant_digest,
                    release_input_digest=release_input_digest,
                    task_id=manifest.task_id,
                    delivery_id=delivery_id,
                    digest=manifest_digest,
                    value_json=manifest.model_dump(mode="json"),
                    command_id=envelope.command_id,
                    authorization_decision_id=authorization.envelope.decision_id,
                ))
                _link_delivery_release(db, project_id, delivery_id, manifest.release_id)
                result = DeliveryCommandResult(
                    command_id=envelope.command_id,
                    project_id=project_id,
                    outcome="created",
                    code="delivery_object_created",
                    object_id=manifest.release_id,
                    digest=manifest_digest,
                )
                append_event(
                    db,
                    command_id=envelope.command_id,
                    project_id=project_id,
                    aggregate_kind="release",
                    aggregate_id=manifest.release_id,
                    aggregate_version=1,
                    event_type="delivery.created",
                    schema_version=RELEASE_CREATE_SCHEMA,
                    payload=result,
                )
                status = 201
    except ComposeParseError:
        result = DeliveryCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            outcome="rejected",
            code="deployment_configuration_invalid",
        )
        status = 422
    except TaskBoundaryError as error:
        if error.status_code not in {409, 422}:
            raise
        result = DeliveryCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            outcome="rejected",
            code=error.code,
        )
        status = error.status_code

    save_result(db, envelope, result, status_code=status, authorization=authorization.envelope)
    should_enqueue = not reused_duplicate or newly_linked_delivery
    if (
        status == 201
        and result.outcome == "created"
        and result.object_id is not None
        and enqueue_prepare is not None
        and should_enqueue
    ):
        enqueue_prepare(
            uow,
            project_id=project_id,
            release_id=result.object_id,
            delivery_id=delivery_id,
            source_command_id=envelope.command_id,
            permission_revision=authorization.envelope.permission_revision,
        )
    return DeliveryHttpResult(status_code=status, body=result)


def _clean_release_text(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    cleaned = " ".join(safe_context_text(text).split())
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _ranked_releases_subquery(project_id: str):
    return (
        select(
            releases.c.release_id,
            releases.c.source_kind,
            releases.c.source_revision_id,
            releases.c.digest,
            releases.c.value_json,
            releases.c.revoked_at,
            releases.c.revoked_reason,
            releases.c.created_at,
            func.row_number().over(
                partition_by=releases.c.project_id,
                order_by=(releases.c.created_at.asc(), releases.c.release_id.asc()),
            ).label("sequence_number"),
        )
        .where(releases.c.project_id == project_id)
        .subquery()
    )


def _load_release_task_context(
    connection,
    project_id: str,
    task_ids: Sequence[str | None],
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    unique_ids = tuple(dict.fromkeys(tid for tid in task_ids if tid))
    if not unique_ids:
        return {}, {}

    declaration = task_declarations.c.declaration_json
    task_rows = connection.execute(
        select(
            tasks.c.task_id,
            func.coalesce(tasks.c.display_title, declaration["title"].astext).label("title"),
            declaration["goal"].astext.label("goal"),
        )
        .select_from(tasks.join(task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id))
        .where(tasks.c.project_id == project_id, tasks.c.task_id.in_(unique_ids))
    ).mappings().all()
    titles: dict[str, str | None] = {}
    summaries: dict[str, str | None] = {}
    for row in task_rows:
        titles[row["task_id"]] = _clean_release_text(row["title"], 160)
        summaries[row["task_id"]] = _clean_release_text(row["goal"], 512)

    runs, sessions = agent_runs.c, agent_sessions.c
    summary_expr = runs.result_json["handoff"]["summary"].astext
    run_rows = connection.execute(
        select(sessions.task_id, summary_expr.label("summary"))
        .select_from(agent_runs.join(agent_sessions, sessions.session_id == runs.session_id))
        .where(
            sessions.task_id.in_(unique_ids),
            sessions.deleted_at.is_(None),
            runs.state == "succeeded",
            runs.start_json["policy"]["role"].astext == "developer",
            runs.result_json["turn"]["reason_code"].astext == "agent_candidate_ready",
            summary_expr.is_not(None),
            func.btrim(summary_expr) != "",
        )
        .distinct(sessions.task_id)
        .order_by(sessions.task_id, runs.created_at.desc(), runs.run_id.desc())
    ).mappings().all()
    for row in run_rows:
        cleaned = _clean_release_text(row["summary"], 512)
        if cleaned is not None:
            summaries[row["task_id"]] = cleaned
    return titles, summaries


def _load_latest_release_deliveries(
    connection,
    project_id: str,
    release_ids: Sequence[str],
) -> dict[str, str]:
    unique_ids = tuple(dict.fromkeys(rid for rid in release_ids if rid))
    if not unique_ids:
        return {}
    d = project_deliveries.c
    rows = connection.execute(
        select(d.release_id, d.delivery_id)
        .where(
            d.project_id == project_id,
            d.release_id.in_(unique_ids),
        )
        .distinct(d.release_id)
        .order_by(d.release_id, d.created_at.desc(), d.delivery_id.desc())
    ).all()
    return {row.release_id: row.delivery_id for row in rows}


def _build_release_views(connection, project_id: str, rows) -> tuple[ReleaseView, ...]:
    parsed: list[tuple[Mapping, ReleaseManifest]] = []
    for row in rows:
        try:
            manifest = ReleaseManifest.model_validate(row["value_json"])
            if manifest.release_id != row["release_id"] or delivery_digest(manifest) != row["digest"]:
                raise ValueError
        except ValueError:
            raise TaskBoundaryError("delivery_object_invalid") from None
        parsed.append((row, manifest))
    if not parsed:
        return ()
    titles, summaries = _load_release_task_context(
        connection, project_id, [manifest.task_id for _, manifest in parsed],
    )
    latest_deliveries = _load_latest_release_deliveries(
        connection, project_id, [manifest.release_id for _, manifest in parsed],
    )
    items: list[ReleaseView] = []
    for row, manifest in parsed:
        validity = check_release_validity(connection, project_id, row["release_id"])
        items.append(ReleaseView(
            object_id=row["release_id"],
            digest=row["digest"],
            value=manifest,
            delivery_id=manifest.delivery_id,
            latest_delivery_id=latest_deliveries.get(manifest.release_id) or manifest.delivery_id,
            created_at=row["created_at"],
            sequence_number=int(row["sequence_number"]),
            source_kind=manifest.source_kind,
            source_revision_id=manifest.source_revision_id,
            valid=validity.valid,
            invalid_reasons=validity.reasons,
            revoked_at=row["revoked_at"],
            revoked_reason=row["revoked_reason"],
            task_title=titles.get(manifest.task_id) if manifest.task_id else None,
            change_summary=summaries.get(manifest.task_id) if manifest.task_id else None,
        ))
    return tuple(items)


class ReleaseApplication:
    """发布模块 API 应用入口，统一管理事务边界与 DBOS 队列投递。"""

    def __init__(
        self,
        engine,
        control_engine,
        *,
        enqueue_build=None,
        enqueue_validation=None,
        enqueue_source_verification=None,
        autopilot_client=None,
        engineering_registration=None,
    ):
        self.engine = engine
        self.control_engine = control_engine
        self.enqueue_build = enqueue_build
        self.enqueue_validation = enqueue_validation
        self.enqueue_source_verification = (
            enqueue_source_verification
            if enqueue_source_verification is not None
            else (source_verification_enqueuer(autopilot_client) if autopilot_client is not None else None)
        )
        self.autopilot_client = autopilot_client
        self.engineering_registration = engineering_registration

    def _enqueue_prepare(
        self,
        uow,
        *,
        project_id: str,
        release_id: str,
        delivery_id: str | None,
        source_command_id: str,
        permission_revision: int,
    ):
        if self.autopilot_client is None:
            return None
        if delivery_id is not None:
            stop_after, _ = read_delivery_start_options(uow.connection, project_id, delivery_id)
            if stop_after == "release":
                return None
        subject_kind = "delivery" if delivery_id is not None else "release"
        subject_id = delivery_id if delivery_id is not None else release_id
        dedupe_suffix = delivery_id or release_id
        return enqueue_delivery_advance_in_uow(
            uow,
            self.autopilot_client,
            project_id=project_id,
            delivery_id=dedupe_suffix,
            source_command_id=source_command_id,
            permission_revision=permission_revision,
            action="release.prepare_deployments",
            dedupe_key=f"auto-prepare-deployments-{dedupe_suffix}",
            subject_kind=subject_kind,
            subject_id=subject_id,
            trigger_kind="release_created",
            related_object_kind="release",
            related_object_id=release_id,
        )

    def record_source_acceptance(
        self,
        actor,
        project_id: str,
        request: RecordSourceAcceptanceRequest,
        *,
        idempotency_key: str,
    ) -> SourceAcceptanceRecord:
        with UnitOfWork(self.engine) as uow:
            return record_source_acceptance(
                uow, actor, project_id, request, idempotency_key=idempotency_key,
            )

    def list_source_acceptances(
        self,
        actor,
        project_id: str,
        *,
        source_revision_id: str | None = None,
        build_operation_id: str | None = None,
        limit: int = 50,
    ) -> SourceAcceptanceListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            return list_source_acceptances(
                uow.connection,
                project_id,
                source_revision_id=source_revision_id,
                build_operation_id=build_operation_id,
                limit=limit,
            )

    def read_source_acceptance(
        self,
        actor,
        project_id: str,
        acceptance_id: str,
    ) -> SourceAcceptanceRecord:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            record = read_source_acceptance(uow.connection, project_id, acceptance_id)
            if record is None:
                raise TaskBoundaryError("source_acceptance_not_found", status_code=404)
            return record

    def revoke_source_acceptance(
        self,
        actor,
        project_id: str,
        acceptance_id: str,
        request: RevokeEvidenceRequest,
        *,
        idempotency_key: str,
    ) -> SourceAcceptanceRecord:
        with UnitOfWork(self.engine) as uow:
            return revoke_source_acceptance(
                uow, actor, project_id, acceptance_id,
                reason=request.reason, idempotency_key=idempotency_key,
            )

    def start_source_verification(
        self,
        actor,
        project_id: str,
        request: StartSourceVerificationRequest,
        *,
        idempotency_key: str,
    ) -> SourceVerificationView:
        with UnitOfWork(self.engine) as uow:
            return accept_source_verification(
                uow,
                actor,
                project_id,
                request,
                idempotency_key=idempotency_key,
                enqueue_operation=self.enqueue_source_verification,
            )

    def list_source_verifications(
        self,
        actor,
        project_id: str,
        *,
        source_revision_id: str | None = None,
        delivery_id: str | None = None,
        limit: int = 50,
    ) -> SourceVerificationListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            return list_source_verifications(
                uow.connection,
                project_id,
                source_revision_id=source_revision_id,
                delivery_id=delivery_id,
                limit=limit,
            )

    def read_source_verification(
        self,
        actor,
        project_id: str,
        verification_id: str,
    ) -> SourceVerificationView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            record = read_source_verification(uow.connection, project_id, verification_id)
            if record is None:
                raise TaskBoundaryError("source_verification_not_found", status_code=404)
            return record

    def start_validation(
        self,
        actor,
        project_id: str,
        request: StartReleaseValidationRequest,
        *,
        idempotency_key: str,
    ) -> ReleaseValidationRecord:
        with UnitOfWork(self.engine) as uow:
            return accept_release_validation(
                uow,
                actor,
                project_id,
                request,
                idempotency_key=idempotency_key,
                enqueue_operation=self.enqueue_validation,
            )

    def query_validation(
        self,
        actor,
        project_id: str,
        operation_id: str,
    ) -> ReleaseValidationRecord:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            resource = AuthoritativeResource(project_id, "project", project_id)
            authorize_current(uow, actor, resource, "resource.read")
            authorize_current(uow, actor, resource, "operation.query")
            record = read_release_validation(uow.connection, project_id, operation_id)
            if record is None:
                raise TaskBoundaryError("release_validation_not_found", status_code=404)
            return record

    def list_validations(
        self,
        actor,
        project_id: str,
        *,
        build_operation_id: str | None = None,
        source_revision_id: str | None = None,
        limit: int = 50,
    ) -> ReleaseValidationListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            resource = AuthoritativeResource(project_id, "project", project_id)
            authorize_current(uow, actor, resource, "resource.read")
            authorize_current(uow, actor, resource, "operation.query")
            return list_release_validations(
                uow.connection,
                project_id,
                build_operation_id=build_operation_id,
                source_revision_id=source_revision_id,
                limit=limit,
            )

    def revoke_validation(
        self,
        actor,
        project_id: str,
        operation_id: str,
        request: RevokeEvidenceRequest,
        *,
        idempotency_key: str,
    ) -> ReleaseValidationRecord:
        with UnitOfWork(self.engine) as uow:
            return revoke_release_validation(
                uow, actor, project_id, operation_id,
                reason=request.reason, idempotency_key=idempotency_key,
            )

    def create_release(
        self,
        actor,
        project_id: str,
        request: CreateReleaseRequest,
        *,
        idempotency_key: str,
    ) -> DeliveryHttpResult:
        with UnitOfWork(self.engine) as uow:
            return create_release(
                uow,
                actor,
                project_id,
                request,
                idempotency_key=idempotency_key,
                enqueue_prepare=self._enqueue_prepare if self.autopilot_client is not None else None,
            )

    def list_releases(self, actor, project_id: str) -> ReleaseListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            ranked = _ranked_releases_subquery(project_id)
            rows = uow.connection.execute(
                select(ranked)
                .order_by(ranked.c.created_at.desc(), ranked.c.release_id.desc())
                .limit(128)
            ).mappings().all()
            return ReleaseListView(items=_build_release_views(uow.connection, project_id, rows))

    def get_release(self, actor, project_id: str, release_id: str) -> ReleaseView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            ranked = _ranked_releases_subquery(project_id)
            row = uow.connection.execute(
                select(ranked).where(ranked.c.release_id == release_id)
            ).mappings().one_or_none()
            if row is None:
                raise TaskBoundaryError("delivery_object_not_found", status_code=404)
            return _build_release_views(uow.connection, project_id, (row,))[0]

    def check_validity(self, actor, project_id: str, release_id: str) -> ReleaseValidityView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            return check_release_validity(uow.connection, project_id, release_id)

    def revoke_release(
        self,
        actor,
        project_id: str,
        release_id: str,
        request: RevokeEvidenceRequest,
        *,
        idempotency_key: str,
    ) -> DeliveryHttpResult:
        with UnitOfWork(self.engine) as uow:
            return revoke_release(
                uow, actor, project_id, release_id,
                reason=request.reason, idempotency_key=idempotency_key,
            )

    def start_delivery(
        self,
        actor,
        project_id: str,
        request: StartProjectDeliveryRequest,
        *,
        idempotency_key: str,
    ) -> ProjectDeliveryCommandResult:
        # 源码读取与 Compose 解析放在写事务外完成，避免持锁期间访问本地仓库磁盘。
        definition = None
        if request.source_revision_id is not None and self.engineering_registration is not None:
            with UnitOfWork(self.control_engine) as uow:
                validate_actor(actor)
                resource = AuthoritativeResource(project_id, "project", project_id)
                authorize_current(uow, actor, resource, "project.manage")
                authorize_current(uow, actor, resource, "resource.read")
                resolved = read_source_revision(uow.connection, project_id, request.source_revision_id)
                target = require_hook("delivery.resolve_build_runner")(project_id, connection=uow.connection)
                platform = target.platform if target is not None else "linux/amd64"
            definition = load_source_revision_definition(
                self.engineering_registration,
                resolved,
                platform=platform,
                build_args=dict(request.build_args),
            )

        with UnitOfWork(self.engine) as uow:
            return start_project_delivery(
                uow,
                actor,
                project_id,
                request,
                idempotency_key=idempotency_key,
                enqueue_build=self.enqueue_build,
                enqueue_validation=self.enqueue_validation,
                enqueue_source_verification=self.enqueue_source_verification,
                enqueue_autopilot=self.autopilot_client,
                definition=definition,
                engineering_registration=self.engineering_registration,
            )
