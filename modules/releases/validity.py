"""Release 有效性实时回查（单条与批量统一规则）与撤销命令。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, update

from database.commands import CommandConflict, _stored as decode_stored_command, commands, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import DatabaseFailure, require_transaction
from modules.builds.errors import BuildBoundaryError
from modules.builds.queries import (
    BUILD_CONTENT_EVENT_SCHEMA,
    BUILD_OBSERVATION_EVENT_SCHEMA,
    SETTLED_BUILD_CLOSURES,
    _event_matches,
    _verify_intent_binding,
    observation_event_id,
)
from modules.builds.tables import build_runs
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import _check_producer, contract_digest, reference_key
from modules.collaboration.tables import task_declarations, task_fact_sources, task_inputs, task_reference_records, tasks
from modules.execution.tables import resource_reservations
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.integration.merge_validity import (
    build_completion_projection,
    require_merged_build,
    require_merged_report,
    verified_final_build,
)
from modules.integration.validity import require_verified_report
from modules.projects.tables import projects
from modules.releases.acceptance import _row_to_record as _parse_source_acceptance, source_acceptance_ref
from modules.releases.human import check_release_human
from modules.releases.tables import release_validations, releases, source_acceptances
from modules.releases.validation import (
    RELEASE_VALIDATION_SCHEMA,
    _accepted_scopes,
    _row_to_validation,
)
from modules.releases.validation_recipe import (
    artifacts_digest,
    delivery_digest,
    runtime_verification_digest,
    variant_digest,
)
from modules.repositories.revisions import _validate_repository_source, _validate_revision_row
from modules.repositories.tables import repositories, source_revisions
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.deployments.requests import (
    DeliveryCommandBody,
    DeliveryCommandResult,
    DeliveryHttpResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.releases.build_records import (
    BuildContentRegistration,
    BuildFixedInputs,
    BuildObservationRegistration,
    BuildRunRecord,
    BuildView,
)
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.releases.validations import (
    ReleaseValidationRecord,
    ReleaseValidityView,
    SourceAcceptanceRecord,
)
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    EvidenceMetadata,
    RegisteredReference,
    TaskFactSource,
)
from packages.contracts.tasks.requests import TaskDeclaration

RELEASE_REVOKE_SCHEMA = "release-revoke-r1"


def _add_reason(reasons: list[str], code: str) -> None:
    if code and code not in reasons and len(reasons) < 32:
        reasons.append(code)


def _load_fact_sources_batch(
    connection, project_id: str, source_ids: Sequence[str],
) -> dict[str, TaskFactSource]:
    unique_ids = tuple(dict.fromkeys(sid for sid in source_ids if sid))
    if not unique_ids:
        return {}
    loaded: dict[str, TaskFactSource] = {}
    for row in connection.execute(
        select(task_fact_sources).where(
            task_fact_sources.c.project_id == project_id,
            task_fact_sources.c.source_id.in_(unique_ids),
        )
    ).mappings():
        if not row["enabled"]:
            continue
        try:
            source = TaskFactSource.model_validate(row["source_json"])
        except ValidationError:
            continue
        if (
            source.project_id == project_id
            and source.source_id == row["source_id"]
            and contract_digest(source) == row["source_digest"]
        ):
            loaded[row["source_id"]] = source
    return loaded


def _load_registered_references_batch(
    connection,
    project_id: str,
    ref_keys: Sequence[str],
) -> tuple[dict[str, RegisteredReference], dict[str, TaskFactSource]]:
    unique_keys = tuple(dict.fromkeys(key for key in ref_keys if key))
    if not unique_keys:
        return {}, {}
    rows = connection.execute(
        select(task_reference_records).where(
            task_reference_records.c.project_id == project_id,
            task_reference_records.c.reference_key.in_(unique_keys),
        )
    ).mappings().all()
    if not rows:
        return {}, {}
    sources = _load_fact_sources_batch(connection, project_id, [row["source_id"] for row in rows])
    records: dict[str, RegisteredReference] = {}
    for row in rows:
        key = row["reference_key"]
        try:
            record = RegisteredReference.model_validate(row["record_json"])
        except ValidationError:
            continue
        ref = record.reference
        actual = (ref.kind, ref.object_id, ref.revision, ref.authority, record.metadata.record_kind)
        stored = tuple(row[field] for field in ("reference_kind", "object_id", "revision", "authority", "record_kind"))
        if (
            record.project_id != project_id
            or record.source_id != row["source_id"]
            or actual != stored
            or reference_key(project_id, ref) != key
            or contract_digest(record) != row["record_digest"]
            or record.reference.digest != row["source_content_digest"]
            or record.registration_id != row["registration_id"]
            or record.source_record_id != row["source_record_id"]
        ):
            continue
        source = sources.get(record.source_id)
        if source is None:
            continue
        try:
            _check_producer(source, record)
        except TaskBoundaryError:
            continue
        records[key] = record
    return records, sources


def _load_builds_batch(
    connection,
    project_id: str,
    build_operation_ids: Sequence[str],
) -> tuple[
    dict[str, tuple[Mapping[str, Any], BuildRunRecord]],
    dict[str, str],
    dict[str, BuildView],
]:
    unique_ids = tuple(dict.fromkeys(bid for bid in build_operation_ids if bid))
    if not unique_ids:
        return {}, {}, {}

    rows = connection.execute(
        select(build_runs).where(build_runs.c.operation_id.in_(unique_ids))
    ).mappings().all()
    rows_by_op = {row["operation_id"]: row for row in rows}
    cmd_ids = tuple(dict.fromkeys(row["command_id"] for row in rows))
    cmds_by_id: dict[str, Any] = {}
    if cmd_ids:
        for crow in connection.execute(select(commands).where(commands.c.command_id.in_(cmd_ids))).mappings():
            try:
                cmds_by_id[crow["command_id"]] = decode_stored_command(crow)
            except DatabaseFailure:
                continue

    intents: dict[str, tuple[Mapping[str, Any], BuildRunRecord]] = {}
    intent_errors: dict[str, str] = {}
    for op_id in unique_ids:
        row = rows_by_op.get(op_id)
        if row is None:
            intent_errors[op_id] = "build_not_found"
            continue
        try:
            fixed_inputs = BuildFixedInputs.model_validate(row["fixed_inputs_json"])
            record = BuildRunRecord(
                build_run_id=row["build_run_id"],
                operation_id=row["operation_id"],
                command_id=row["command_id"],
                project_id=row["project_id"],
                source_kind=row["source_kind"],
                source=fixed_inputs.source,
                variant_digest=row["variant_digest"],
                task_context=fixed_inputs.task_context,
                request_digest=row["request_digest"],
                fixed_inputs=fixed_inputs,
                build_input_digest=row["build_input_digest"],
                accepted_at=row["accepted_at"],
            )
            request = RequestBuildRequest.model_validate(row["request_json"])
            command = cmds_by_id.get(row["command_id"])
            if not _verify_intent_binding(row, record, request, command):
                raise ValueError
            intents[op_id] = (row, record)
        except (ValueError, TypeError, KeyError):
            intent_errors[op_id] = "build_intent_invalid"

    project_records = [rec for _, rec in intents.values() if rec.project_id == project_id]
    if not project_records:
        return intents, intent_errors, {}

    ev = event_log.c
    content_events: dict[str, Mapping[str, Any]] = {}
    content_event_ids = tuple("build-content-" + rec.command_id for rec in project_records)
    for erow in connection.execute(select(event_log).where(ev.event_id.in_(content_event_ids))).mappings():
        content_events[erow["event_id"]] = erow

    obs_events_by_run: dict[str, list[Mapping[str, Any]]] = {}
    build_run_ids = tuple(rec.build_run_id for rec in project_records)
    for erow in connection.execute(
        select(event_log).where(
            ev.aggregate_kind == "build",
            ev.aggregate_id.in_(build_run_ids),
            ev.event_type == "build.execution_observed",
        )
    ).mappings():
        obs_events_by_run.setdefault(erow["aggregate_id"], []).append(erow)

    parsed_contents: dict[str, BuildContentRegistration | None] = {}
    parsed_executions: dict[str, BuildObservationRegistration | None] = {}
    unstarted_candidates: list[BuildRunRecord] = []

    for record in project_records:
        # 1. 校验 build.content_verified
        c_event = content_events.get("build-content-" + record.command_id)
        content: BuildContentRegistration | None = None
        if c_event is not None:
            try:
                cand_content = BuildContentRegistration.model_validate(c_event["payload"])
                if (
                    not _event_matches(c_event, record, "build.content_verified", BUILD_CONTENT_EVENT_SCHEMA)
                    or cand_content.operation_id != record.operation_id
                    or cand_content.build_input_digest != record.build_input_digest
                    or not record.fixed_inputs.definition.matches_services(cand_content.artifacts)
                ):
                    raise ValueError
                content = cand_content
            except ValueError:
                raise BuildBoundaryError("build_content_record_invalid") from None
        parsed_contents[record.operation_id] = content

        # 2. 校验 build.execution_observed 链
        run_events = obs_events_by_run.get(record.build_run_id, [])
        if len(run_events) > 128:
            raise BuildBoundaryError("build_observation_scope_too_large")
        execution: BuildObservationRegistration | None = None
        if run_events:
            entries: dict[str, BuildObservationRegistration] = {}
            superseded: set[str] = set()
            try:
                for event in run_events:
                    entry = BuildObservationRegistration.model_validate(event["payload"])
                    receipt = entry.observation
                    if (
                        not _event_matches(event, record, "build.execution_observed", BUILD_OBSERVATION_EVENT_SCHEMA)
                        or receipt.operation_id != record.operation_id
                        or receipt.request_digest != record.request_digest
                        or receipt.build_input_digest != record.build_input_digest
                        or receipt.observation_id in entries
                        or event["event_id"] != observation_event_id(receipt.observation_id)
                    ):
                        raise ValueError
                    entries[receipt.observation_id] = entry
                for entry in entries.values():
                    prev_id = entry.observation.previous_observation_id
                    if prev_id is not None:
                        prev = entries[prev_id].observation
                        if (
                            (
                                prev.closure in SETTLED_BUILD_CLOSURES
                                and (
                                    prev.closure != entry.observation.closure
                                    or prev.exit_code != entry.observation.exit_code
                                )
                            )
                            or prev.observed_at > entry.observation.observed_at
                            or prev.executor_instance_id != entry.observation.executor_instance_id
                            or prev.executor_generation != entry.observation.executor_generation
                        ):
                            raise ValueError
                        superseded.add(prev_id)
                heads = set(entries) - superseded
                if len(heads) != 1:
                    raise ValueError
                head = entries[heads.pop()]
                visited: set[str] = set()
                cursor: BuildObservationRegistration | None = head
                while cursor is not None:
                    ident = cursor.observation.observation_id
                    if ident in visited:
                        raise ValueError
                    visited.add(ident)
                    prev_id = cursor.observation.previous_observation_id
                    cursor = None if prev_id is None else entries[prev_id]
                if len(visited) != len(entries):
                    raise ValueError
                execution = head
            except (ValueError, KeyError):
                raise BuildBoundaryError("build_observation_record_invalid") from None
        parsed_executions[record.operation_id] = execution

        if (
            content is None
            and execution is None
            and record.source_kind == "candidate"
            and record.task_id is not None
            and record.control_revision is not None
        ):
            unstarted_candidates.append(record)

    cancelled_task_revs: dict[str, int] = {}
    reserved_ops: set[str] = set()
    if unstarted_candidates:
        cand_task_ids = tuple(dict.fromkeys(r.task_id for r in unstarted_candidates if r.task_id))
        t = tasks.c
        for trow in connection.execute(
            select(t.task_id, t.cancel_control_revision).where(
                t.task_id.in_(cand_task_ids),
                t.ordinary_progress_closed.is_(True),
                t.cancel_requested_at.is_not(None),
                t.cancel_control_revision.is_not(None),
            )
        ).mappings():
            cancelled_task_revs[trow["task_id"]] = int(trow["cancel_control_revision"])
        if cancelled_task_revs:
            reserved_ops = set(
                connection.scalars(
                    select(resource_reservations.c.operation_id).where(
                        resource_reservations.c.operation_id.in_(
                            tuple(r.operation_id for r in unstarted_candidates)
                        )
                    )
                )
            )

    views: dict[str, BuildView] = {}
    for record in project_records:
        content = parsed_contents[record.operation_id]
        execution = parsed_executions[record.operation_id]
        state = "accepted"
        if (
            content is None
            and execution is None
            and record.source_kind == "candidate"
            and record.task_id is not None
            and record.control_revision is not None
        ):
            cancel_rev = cancelled_task_revs.get(record.task_id)
            if cancel_rev is not None and cancel_rev > record.control_revision and record.operation_id not in reserved_ops:
                state = "failed"
        if execution is not None:
            receipt = execution.observation
            state = "running" if receipt.closure == "running" else "unknown"
            if receipt.closure in {"closed_unstarted", "safely_stopped"}:
                state = "failed"
            elif receipt.closure == "ended_reconciled":
                if receipt.exit_code != 0:
                    state = "failed"
                elif content is not None and receipt.matches_artifacts(content.artifacts):
                    state = "succeeded"
        views[record.operation_id] = BuildView(
            record=record,
            state=state,
            content_verified=content is not None,
            content=content,
            execution=execution,
        )
    return intents, intent_errors, views


def _check_runtime_evidence_in_memory(
    project_id: str,
    manifest: ReleaseManifest,
    build_record: BuildRunRecord,
    refs_by_key: Mapping[str, RegisteredReference],
    sources_by_id: Mapping[str, TaskFactSource],
    reasons: list[str],
) -> None:
    expected_digest = runtime_verification_digest(
        build_record,
        manifest.artifacts,
        manifest.verification_configuration,
        runtime=manifest.runtime,
    )
    if manifest.source_kind == "source_revision":
        expected_id = "release-validation-" + manifest.validation_operation_id
        matched = any(
            ref.kind == "evidence"
            and ref.authority == "releases"
            and ref.object_id == expected_id
            and ref.revision == RELEASE_VALIDATION_SCHEMA
            and ref.digest == expected_digest
            for ref in manifest.verification_refs
        )
        if not matched:
            _add_reason(reasons, "release_runtime_verification_mismatch")
        return

    runtime_matched = False
    for ref in manifest.verification_refs:
        if ref.kind != "evidence":
            continue
        key = reference_key(project_id, ref)
        registered = refs_by_key.get(key)
        if registered is None or registered.reference != ref:
            continue
        source = sources_by_id.get(registered.source_id)
        if source is None or source.purpose != "product":
            continue
        data = registered.metadata
        if (
            isinstance(data, EvidenceMetadata)
            and data.role == "verification"
            and data.evidence.result == "passed"
            and "artifact_runtime" in data.check_ids
            and data.fact_digest == expected_digest
        ):
            runtime_matched = True
            break
    if not runtime_matched:
        _add_reason(reasons, "release_runtime_verification_mismatch")


def check_runtime_evidence(
    connection,
    project_id: str,
    manifest: ReleaseManifest,
    build_record: BuildRunRecord,
    reasons: list[str],
) -> None:
    """核验 Release 关联的运行期验收证据摘要。"""
    refs_by_key: dict[str, RegisteredReference] = {}
    sources_by_id: dict[str, TaskFactSource] = {}
    if manifest.source_kind != "source_revision":
        ref_keys = [
            reference_key(project_id, ref)
            for ref in manifest.verification_refs
            if ref.kind == "evidence"
        ]
        refs_by_key, sources_by_id = _load_registered_references_batch(connection, project_id, ref_keys)
    _check_runtime_evidence_in_memory(
        project_id,
        manifest,
        build_record,
        refs_by_key,
        sources_by_id,
        reasons,
    )


def _verify_source_revision_basis(
    project_row: Mapping[str, Any] | None,
    build_record: BuildRunRecord,
    bview: BuildView,
    expected_acceptance_ref: EngineeringRef | None,
    revisions_by_id: Mapping[str, Any],
    revision_errors: Mapping[str, str],
    valid_repos: set[str],
    repo_errors: Mapping[str, str],
    acceptances_by_id: Mapping[str, SourceAcceptanceRecord],
    acceptance_errors: Mapping[str, str],
) -> None:
    if (
        bview.state != "succeeded"
        or not bview.content_verified
        or bview.content is None
        or not bview.content.applicable
        or bview.execution is None
        or not bview.execution.applicable
    ):
        raise TaskBoundaryError("release_build_not_verified")
    if build_record.source_kind != "source_revision" or build_record.task_id is not None:
        raise TaskBoundaryError("release_source_kind_mismatch")

    rev_id = build_record.source_revision_id
    if not isinstance(rev_id, str) or not rev_id.startswith("srev-"):
        raise TaskBoundaryError("source_revision_not_found", status_code=404)
    if rev_id in revision_errors:
        raise TaskBoundaryError(revision_errors[rev_id])
    rev = revisions_by_id.get(rev_id)
    if rev is None:
        raise TaskBoundaryError("source_revision_not_found", status_code=404)
    if rev.repository_id in repo_errors:
        raise TaskBoundaryError(repo_errors[rev.repository_id])
    if rev.repository_id not in valid_repos:
        raise TaskBoundaryError("repository_not_found", status_code=404)
    if (
        rev.repository_id != build_record.source.repository_id
        or rev.commit_sha != build_record.source.commit_sha
        or rev.subdirectory != build_record.source.subdirectory
        or rev.tree_id != build_record.source.tree_id
        or rev.file_manifest_digest != build_record.source.file_manifest_digest
    ):
        raise TaskBoundaryError("release_source_revision_mismatch")

    if project_row is None or project_row["delivery_policy"] is None:
        raise TaskBoundaryError("project_not_found", status_code=404)
    policy = DeliveryPolicy.model_validate(project_row["delivery_policy"])
    acceptance_cfg = build_record.fixed_inputs.definition.acceptance

    effective_acc_id = expected_acceptance_ref.object_id if expected_acceptance_ref is not None else None
    if effective_acc_id is not None:
        if effective_acc_id in acceptance_errors:
            raise TaskBoundaryError(acceptance_errors[effective_acc_id])
        record = acceptances_by_id.get(effective_acc_id)
        if record is None:
            raise TaskBoundaryError("source_acceptance_not_found", status_code=404)
        if (
            record.source_revision_id != build_record.source_revision_id
            or record.build_operation_id != build_record.operation_id
        ):
            raise TaskBoundaryError("source_acceptance_binding_mismatch")
        if record.revoked_at is not None or record.status == "revoked":
            raise TaskBoundaryError("source_acceptance_revoked")
        if record.status != "passed":
            raise TaskBoundaryError("source_acceptance_not_passed")
        required = set(record.required_checks)
        passed = set(record.passed_checks)
        if record.failed_checks or not required <= passed:
            raise TaskBoundaryError("source_acceptance_required_checks_missing")
        declared = set(acceptance_cfg.check_ids())
        if declared and not declared <= passed:
            raise TaskBoundaryError("source_acceptance_required_checks_missing")
        if expected_acceptance_ref is not None and source_acceptance_ref(record) != expected_acceptance_ref:
            raise TaskBoundaryError("source_acceptance_binding_mismatch")
    else:
        if not (acceptance_cfg.mode == "none" and policy.acceptance != "required"):
            raise TaskBoundaryError("source_acceptance_required")

    if project_row["default_human_test"] == "required":
        raise TaskBoundaryError("release_human_test_pending")


def _verify_task_merge_basis(
    connection,
    project_id: str,
    build_row: Mapping[str, Any],
    build_record: BuildRunRecord,
    bview: BuildView,
    expected_acceptance_ref: EngineeringRef | None,
    tasks_by_id: Mapping[str, Mapping[str, Any]],
    task_inputs_by_key: Mapping[tuple[str, int], Mapping[str, Any]],
    declarations_by_id: Mapping[str, TaskDeclaration],
    declaration_errors: Mapping[str, str],
    refs_by_key: Mapping[str, RegisteredReference],
    sources_by_id: Mapping[str, TaskFactSource],
) -> None:
    if (
        bview.state != "succeeded"
        or not bview.content_verified
        or bview.content is None
        or not bview.content.applicable
        or bview.execution is None
        or not bview.execution.applicable
    ):
        raise TaskBoundaryError("release_build_not_verified")
    if build_record.source_kind != "candidate" or build_record.task_id is None:
        raise TaskBoundaryError("release_source_kind_mismatch")

    task = tasks_by_id.get(build_record.task_id)
    if task is None or task["project_id"] != project_id:
        raise TaskBoundaryError("task_not_found", status_code=404)
    if task["deleted_at"] is not None:
        raise TaskBoundaryError("release_task_deleted")

    current_input = task_inputs_by_key.get((task["task_id"], int(task["input_validity_revision"])))
    if (
        task["input_status"] != "valid"
        or task["cancel_requested_at"] is not None
        or current_input is None
        or current_input["input_set_key"] != build_row["input_set_key"]
        or task["input_validity_revision"] != build_record.input_validity_revision
    ):
        raise TaskBoundaryError("release_build_input_not_current")

    decl_id = task["declaration_id"]
    if decl_id in declaration_errors:
        raise TaskBoundaryError(declaration_errors[decl_id])
    declaration = declarations_by_id.get(decl_id)
    if declaration is None:
        raise TaskBoundaryError("task_declaration_missing")

    acc_key = reference_key(project_id, declaration.acceptance_assets_ref)
    acceptance = refs_by_key.get(acc_key)
    if acceptance is None or acceptance.reference != declaration.acceptance_assets_ref:
        raise TaskBoundaryError("reference_not_registered", object_ids=(acc_key,))
    acc_source = sources_by_id.get(acceptance.source_id)
    if (
        not isinstance(acceptance.metadata, AcceptanceMetadata)
        or acc_source is None
        or acc_source.purpose != "product"
    ):
        raise TaskBoundaryError("release_acceptance_assets_invalid")

    build_evidence_id = "build-verified-" + build_record.operation_id
    effective_report_id = (
        expected_acceptance_ref.object_id
        if expected_acceptance_ref is not None and expected_acceptance_ref.object_id != build_evidence_id
        else None
    )

    if effective_report_id is not None:
        tview = require_verified_report(
            connection,
            task,
            effective_report_id,
            evidence_ref=expected_acceptance_ref,
            build_operation_id=build_record.operation_id,
        )
        require_merged_report(connection, task, tview)
        if (
            tview.report.acceptance_assets_ref != build_record.fixed_inputs.definition.acceptance_assets_ref
            or tview.report.source_input_set_ref != build_record.fixed_inputs.source_input_set_ref
            or not (set(tview.report.evidence.support_scope) & _accepted_scopes(build_record.fixed_inputs.definition))
        ):
            raise TaskBoundaryError("release_evidence_not_applicable")
        acceptance_ref = tview.evidence_ref
        subject_ref = tview.report.evidence.subject_ref
    else:
        if acceptance.metadata.acceptance_mode != "none":
            raise TaskBoundaryError("release_evidence_not_applicable")
        entry = require_merged_build(connection, task, build_record.operation_id)
        fbview = verified_final_build(connection, task, entry, build_record.operation_id)
        if acceptance.reference != build_record.fixed_inputs.definition.acceptance_assets_ref:
            raise TaskBoundaryError("release_evidence_not_applicable")
        tview = build_completion_projection(fbview, entry, acceptance)
        if expected_acceptance_ref is not None and tview.evidence_ref != expected_acceptance_ref:
            raise TaskBoundaryError("release_evidence_not_applicable")
        acceptance_ref = tview.evidence_ref
        subject_ref = tview.candidate_ref

    check_release_human(
        connection,
        task,
        declaration,
        subject_ref,
        expected_evidence_ref=acceptance_ref,
        expected_build_operation_id=build_record.operation_id,
    )


def check_releases_validity_batch(
    connection,
    project_id: str,
    release_rows: Sequence[Mapping[str, Any]],
) -> dict[str, ReleaseValidityView]:
    """批量无 N+1 回查多条 Release 的完整有效性，与单条校验共用同一套规则。"""
    require_transaction(connection)
    if not release_rows:
        return {}

    parsed: list[tuple[Mapping[str, Any], ReleaseManifest]] = []
    for row in release_rows:
        try:
            manifest = ReleaseManifest.model_validate(row["value_json"])
        except ValidationError:
            raise TaskBoundaryError("delivery_object_invalid") from None
        parsed.append((row, manifest))

    # 1. 批量加载并校验 release_validations
    val_ids = tuple(dict.fromkeys(m.validation_operation_id for _, m in parsed))
    validations_by_id: dict[str, ReleaseValidationRecord] = {}
    val_errors: dict[str, str] = {}
    if val_ids:
        for vrow in connection.execute(
            select(release_validations).where(
                release_validations.c.project_id == project_id,
                release_validations.c.operation_id.in_(val_ids),
            )
        ).mappings():
            op_id = vrow["operation_id"]
            try:
                validations_by_id[op_id] = _row_to_validation(vrow)
            except TaskBoundaryError as error:
                val_errors[op_id] = error.code

    # 2. 批量加载并校验 build_runs + build_view
    build_ids = tuple(dict.fromkeys(m.build_operation_id for _, m in parsed))
    build_intents, build_intent_errors, build_views = _load_builds_batch(connection, project_id, build_ids)

    # 3. 按来源类型分类收集需要批量预加载的依据表
    has_source_revision = False
    need_srev_ids: list[str] = []
    need_acc_ids: list[str] = []
    need_task_ids: list[str] = []
    need_ref_keys: list[str] = []

    for _, manifest in parsed:
        intent = build_intents.get(manifest.build_operation_id)
        if intent is None or intent[1].project_id != project_id:
            continue
        build_record = intent[1]
        val = validations_by_id.get(manifest.validation_operation_id)
        if manifest.source_kind == "source_revision":
            has_source_revision = True
            if build_record.source_revision_id:
                need_srev_ids.append(build_record.source_revision_id)
            if val is not None and val.acceptance_ref is not None:
                need_acc_ids.append(val.acceptance_ref.object_id)
        else:
            if build_record.task_id:
                need_task_ids.append(build_record.task_id)
            for ref in manifest.verification_refs:
                if ref.kind == "evidence":
                    need_ref_keys.append(reference_key(project_id, ref))

    # 3a. 源码直交来源的批量预加载（projects, source_revisions, repositories, source_acceptances）
    project_row: Mapping[str, Any] | None = None
    revisions_by_id: dict[str, Any] = {}
    revision_errors: dict[str, str] = {}
    valid_repos: set[str] = set()
    repo_errors: dict[str, str] = {}
    acceptances_by_id: dict[str, SourceAcceptanceRecord] = {}
    acceptance_errors: dict[str, str] = {}

    if has_source_revision:
        project_row = connection.execute(
            select(
                projects.c.delivery_policy,
                projects.c.default_human_test,
                projects.c.default_human_test_skip_allowed,
            ).where(projects.c.project_id == project_id)
        ).mappings().one_or_none()

        unique_srevs = tuple(dict.fromkeys(sid for sid in need_srev_ids if sid.startswith("srev-")))
        need_repo_ids: list[str] = []
        if unique_srevs:
            for srow in connection.execute(
                select(source_revisions).where(
                    source_revisions.c.project_id == project_id,
                    source_revisions.c.source_revision_id.in_(unique_srevs),
                )
            ).mappings():
                sid = srow["source_revision_id"]
                try:
                    rev_rec = _validate_revision_row(srow)
                    revisions_by_id[sid] = rev_rec
                    need_repo_ids.append(rev_rec.repository_id)
                except TaskBoundaryError as error:
                    revision_errors[sid] = error.code

        unique_repos = tuple(dict.fromkeys(need_repo_ids))
        if unique_repos:
            for rrow in connection.execute(
                select(repositories).where(
                    repositories.c.project_id == project_id,
                    repositories.c.repository_id.in_(unique_repos),
                )
            ).mappings():
                rid = rrow["repository_id"]
                try:
                    _validate_repository_source(rrow)
                    valid_repos.add(rid)
                except TaskBoundaryError as error:
                    repo_errors[rid] = error.code

        unique_accs = tuple(dict.fromkeys(aid for aid in need_acc_ids if aid))
        if unique_accs:
            for arow in connection.execute(
                select(source_acceptances).where(
                    source_acceptances.c.project_id == project_id,
                    source_acceptances.c.acceptance_id.in_(unique_accs),
                )
            ).mappings():
                aid = arow["acceptance_id"]
                try:
                    acceptances_by_id[aid] = _parse_source_acceptance(arow)
                except TaskBoundaryError as error:
                    acceptance_errors[aid] = error.code

    # 3b. 任务合入来源的批量预加载（tasks, task_inputs, task_declarations, task_reference_records, task_fact_sources）
    tasks_by_id: dict[str, Mapping[str, Any]] = {}
    task_inputs_by_key: dict[tuple[str, int], Mapping[str, Any]] = {}
    declarations_by_id: dict[str, TaskDeclaration] = {}
    declaration_errors: dict[str, str] = {}

    unique_task_ids = tuple(dict.fromkeys(need_task_ids))
    if unique_task_ids:
        for trow in connection.execute(
            select(tasks).where(tasks.c.task_id.in_(unique_task_ids))
        ).mappings():
            tasks_by_id[trow["task_id"]] = trow

        for irow in connection.execute(
            select(task_inputs).where(task_inputs.c.task_id.in_(unique_task_ids))
        ).mappings():
            task_inputs_by_key[(irow["task_id"], int(irow["input_validity_revision"]))] = irow

        decl_ids = tuple(dict.fromkeys(
            trow["declaration_id"]
            for trow in tasks_by_id.values()
            if trow["project_id"] == project_id
        ))
        if decl_ids:
            for drow in connection.execute(
                select(task_declarations).where(
                    task_declarations.c.project_id == project_id,
                    task_declarations.c.declaration_id.in_(decl_ids),
                )
            ).mappings():
                did = drow["declaration_id"]
                try:
                    decl = TaskDeclaration.model_validate(drow["declaration_json"])
                    if contract_digest(decl) != drow["declaration_digest"]:
                        raise ValueError
                    declarations_by_id[did] = decl
                    need_ref_keys.append(reference_key(project_id, decl.acceptance_assets_ref))
                except (ValidationError, ValueError):
                    declaration_errors[did] = "task_declaration_invalid"

    refs_by_key, sources_by_id = _load_registered_references_batch(connection, project_id, need_ref_keys)

    # 4. 逐条执行完整校验规则（同键 task_merge basis 缓存去重）
    basis_error_cache: dict[tuple[str, str, str | None], str | None] = {}
    views: dict[str, ReleaseValidityView] = {}

    for row, manifest in parsed:
        release_id = row["release_id"]
        reasons: list[str] = []

        if (
            manifest.release_id != release_id
            or manifest.project_id != row["project_id"]
            or manifest.source_kind != row["source_kind"]
            or manifest.source_revision_id != row["source_revision_id"]
            or manifest.build_operation_id != row["build_operation_id"]
            or manifest.validation_operation_id != row["validation_operation_id"]
            or manifest.variant_digest != row["variant_digest"]
            or manifest.task_id != row["task_id"]
            or delivery_digest(manifest) != row["digest"]
        ):
            _add_reason(reasons, "release_manifest_invalid")

        if row["revoked_at"] is not None:
            _add_reason(reasons, "release_revoked")

        val_op_id = manifest.validation_operation_id
        if val_op_id in val_errors:
            _add_reason(reasons, val_errors[val_op_id])
        validation = validations_by_id.get(val_op_id)
        if validation is None:
            _add_reason(reasons, "release_validation_missing")
        else:
            if validation.revoked_at is not None or validation.state == "revoked":
                _add_reason(reasons, "release_validation_revoked")
            elif validation.state != "succeeded":
                _add_reason(reasons, "release_validation_not_succeeded")
            if (
                validation.source_kind != manifest.source_kind
                or validation.source_revision_id != manifest.source_revision_id
                or validation.build_operation_id != manifest.build_operation_id
                or validation.variant_digest != manifest.variant_digest
                or validation.task_id != manifest.task_id
                or validation.artifacts_digest != artifacts_digest(manifest.artifacts)
            ):
                _add_reason(reasons, "release_validation_binding_mismatch")

        build_op_id = manifest.build_operation_id
        if build_op_id in build_intent_errors:
            _add_reason(reasons, build_intent_errors[build_op_id])
        intent = build_intents.get(build_op_id)
        if intent is not None:
            build_row, build_record = intent
            if build_record.project_id != project_id:
                _add_reason(reasons, "build_not_found")
            else:
                bview = build_views[build_op_id]
                if (
                    bview.state != "succeeded"
                    or not bview.content_verified
                    or bview.content is None
                    or not bview.content.applicable
                    or bview.execution is None
                    or not bview.execution.applicable
                ):
                    _add_reason(reasons, "release_build_not_verified")
                else:
                    sorted_artifacts = tuple(sorted(bview.content.artifacts, key=lambda item: item.role))
                    if (
                        build_record.build_input_digest != manifest.build_input_digest
                        or variant_digest(build_record) != manifest.variant_digest
                        or sorted_artifacts != manifest.artifacts
                    ):
                        _add_reason(reasons, "release_build_binding_mismatch")

                expected_acc = validation.acceptance_ref if validation is not None else None
                acc_cache_key = reference_key(project_id, expected_acc) if expected_acc is not None else None
                basis_key = (manifest.source_kind, build_op_id, acc_cache_key)
                if basis_key not in basis_error_cache:
                    try:
                        if manifest.source_kind == "source_revision":
                            _verify_source_revision_basis(
                                project_row,
                                build_record,
                                bview,
                                expected_acc,
                                revisions_by_id,
                                revision_errors,
                                valid_repos,
                                repo_errors,
                                acceptances_by_id,
                                acceptance_errors,
                            )
                        else:
                            _verify_task_merge_basis(
                                connection,
                                project_id,
                                build_row,
                                build_record,
                                bview,
                                expected_acc,
                                tasks_by_id,
                                task_inputs_by_key,
                                declarations_by_id,
                                declaration_errors,
                                refs_by_key,
                                sources_by_id,
                            )
                        basis_error_cache[basis_key] = None
                    except TaskBoundaryError as error:
                        basis_error_cache[basis_key] = error.code
                basis_err = basis_error_cache[basis_key]
                if basis_err is not None:
                    _add_reason(reasons, basis_err)

                _check_runtime_evidence_in_memory(
                    project_id, manifest, build_record, refs_by_key, sources_by_id, reasons,
                )

        views[release_id] = ReleaseValidityView(
            release_id=release_id,
            project_id=project_id,
            valid=not reasons,
            reasons=tuple(reasons),
            source_kind=manifest.source_kind,
            source_revision_id=manifest.source_revision_id,
            build_operation_id=manifest.build_operation_id,
            validation_operation_id=manifest.validation_operation_id,
            manifest_digest=row["digest"],
            revoked_at=row["revoked_at"],
            revoked_reason=row["revoked_reason"],
        )
    return views


def check_release_validity(connection, project_id: str, release_id: str) -> ReleaseValidityView:
    """全面回查单条 Release 的撤销状态、发布验证、构建证据、来源验收与人工测试结论。"""
    require_transaction(connection)
    row = connection.execute(select(releases).where(
        releases.c.project_id == project_id,
        releases.c.release_id == release_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    return check_releases_validity_batch(connection, project_id, (row,))[release_id]


def require_release_valid(connection, project_id: str, release_id: str) -> ReleaseValidityView:
    """要求 Release 当前全部依据均有效，否则以 409 阻止后续规划、审批与许可签发。"""
    view = check_release_validity(connection, project_id, release_id)
    if not view.valid:
        raise TaskBoundaryError(view.reasons[0] if view.reasons else "release_invalid", status_code=409)
    return view


def revoke_release(
    uow,
    actor,
    project_id: str,
    release_id: str,
    *,
    reason: str,
    idempotency_key: str,
) -> DeliveryHttpResult:
    """撤销 Release，之后的新部署规划、审批与在线步骤许可都会立即被阻止。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=RELEASE_REVOKE_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=0,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(
            intent,
            DeliveryCommandBody(target_id=release_id, request={"reason": reason}),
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

    row = db.execute(select(releases).where(
        releases.c.project_id == project_id,
        releases.c.release_id == release_id,
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)

    result = DeliveryCommandResult(
        command_id=envelope.command_id,
        project_id=project_id,
        outcome="closed",
        code="release_revoked",
        object_id=release_id,
        digest=row["digest"],
    )
    if row["revoked_at"] is None:
        now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
        db.execute(update(releases).where(
            releases.c.project_id == project_id,
            releases.c.release_id == release_id,
        ).values(
            revoked_at=now,
            revoked_reason=reason,
            revoked_by_command_id=envelope.command_id,
        ))
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="release",
            aggregate_id=release_id,
            aggregate_version=2,
            event_type="release.revoked",
            schema_version=RELEASE_REVOKE_SCHEMA,
            payload=result,
        )
    save_result(db, envelope, result, status_code=200, authorization=manage.envelope)
    return DeliveryHttpResult(status_code=200, body=result)
