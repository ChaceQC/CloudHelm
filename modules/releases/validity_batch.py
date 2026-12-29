"""Release 有效性批量回查的构建、验证、来源与任务依据预加载模块。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from database.commands import _stored as decode_stored_command, commands
from database.uow import DatabaseFailure
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import (
    BUILD_CONTENT_EVENT_SCHEMA,
    BUILD_OBSERVATION_EVENT_SCHEMA,
    SETTLED_BUILD_CLOSURES,
    build_event_matches,
    verify_build_intent_binding,
    observation_event_id,
)
from modules.builds.tables import build_runs
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import (
    check_reference_producer,
    contract_digest,
    declaration_digest_matches,
    reference_key,
)
from modules.tasks.tables import task_declarations, task_fact_sources, task_inputs, task_reference_records, tasks
from modules.execution.tables import resource_reservations
from modules.projects.tables import projects
from modules.releases.acceptance import _row_to_record as _parse_source_acceptance
from modules.releases.tables import release_validations, source_acceptances
from modules.releases.validation_results import _row_to_validation
from modules.repositories.revisions import validate_repository_source, validate_revision_row
from modules.repositories.tables import repositories, source_revisions
from modules.sync.tables import event_log
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.releases.build_records import (
    BuildContentRegistration,
    BuildFixedInputs,
    BuildObservationRegistration,
    BuildRunRecord,
    BuildView,
)
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.releases.validations import ReleaseValidationRecord, SourceAcceptanceRecord
from packages.contracts.tasks.facts import RegisteredReference, TaskFactSource
from packages.contracts.tasks.requests import TaskDeclaration


@dataclass(frozen=True, slots=True)
class SourceRevisionBatchContext:
    project_row: Mapping[str, Any] | None
    revisions_by_id: Mapping[str, Any]
    revision_errors: Mapping[str, str]
    valid_repos: set[str]
    repo_errors: Mapping[str, str]
    acceptances_by_id: Mapping[str, SourceAcceptanceRecord]
    acceptance_errors: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class TaskMergeBatchContext:
    tasks_by_id: Mapping[str, Mapping[str, Any]]
    task_inputs_by_key: Mapping[tuple[str, int], Mapping[str, Any]]
    declarations_by_id: Mapping[str, TaskDeclaration]
    declaration_errors: Mapping[str, str]
    refs_by_key: Mapping[str, RegisteredReference]
    sources_by_id: Mapping[str, TaskFactSource]


@dataclass(frozen=True, slots=True)
class ReleaseValidityBatchData:
    validations_by_id: Mapping[str, ReleaseValidationRecord]
    val_errors: Mapping[str, str]
    build_intents: Mapping[str, tuple[Mapping[str, Any], BuildRunRecord]]
    build_intent_errors: Mapping[str, str]
    build_views: Mapping[str, BuildView]
    source_ctx: SourceRevisionBatchContext
    task_ctx: TaskMergeBatchContext


def _load_fact_sources_batch(connection, project_id: str, source_ids: Sequence[str]) -> dict[str, TaskFactSource]:
    unique_ids = tuple(dict.fromkeys(sid for sid in source_ids if sid))
    if not unique_ids:
        return {}
    loaded: dict[str, TaskFactSource] = {}
    for row in connection.execute(
        select(task_fact_sources).where(
            task_fact_sources.c.project_id == project_id, task_fact_sources.c.source_id.in_(unique_ids),
        )
    ).mappings():
        if not row["enabled"]:
            continue
        try:
            source = TaskFactSource.model_validate(row["source_json"])
        except ValidationError:
            continue
        if source.project_id == project_id and source.source_id == row["source_id"] and contract_digest(source) == row["source_digest"]:
            loaded[row["source_id"]] = source
    return loaded


def _load_registered_references_batch(
    connection, project_id: str, ref_keys: Sequence[str],
) -> tuple[dict[str, RegisteredReference], dict[str, TaskFactSource]]:
    unique_keys = tuple(dict.fromkeys(key for key in ref_keys if key))
    if not unique_keys:
        return {}, {}
    rows = connection.execute(
        select(task_reference_records).where(
            task_reference_records.c.project_id == project_id, task_reference_records.c.reference_key.in_(unique_keys),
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
            record.project_id != project_id or record.source_id != row["source_id"]
            or actual != stored or reference_key(project_id, ref) != key
            or contract_digest(record) != row["record_digest"]
            or record.reference.digest != row["source_content_digest"]
            or record.registration_id != row["registration_id"]
            or record.source_record_id != row["source_record_id"]
        ):
            continue
        if (source := sources.get(record.source_id)) is None:
            continue
        try:
            check_reference_producer(source, record)
        except TaskBoundaryError:
            continue
        records[key] = record
    return records, sources


def _load_build_intents_batch(
    connection, unique_ids: Sequence[str],
) -> tuple[dict[str, tuple[Mapping[str, Any], BuildRunRecord]], dict[str, str]]:
    rows = connection.execute(select(build_runs).where(build_runs.c.operation_id.in_(unique_ids))).mappings().all()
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
                build_run_id=row["build_run_id"], operation_id=row["operation_id"], command_id=row["command_id"],
                project_id=row["project_id"], source_kind=row["source_kind"], source=fixed_inputs.source,
                variant_digest=row["variant_digest"], task_context=fixed_inputs.task_context,
                request_digest=row["request_digest"], fixed_inputs=fixed_inputs,
                build_input_digest=row["build_input_digest"], accepted_at=row["accepted_at"],
            )
            request = RequestBuildRequest.model_validate(row["request_json"])
            if not verify_build_intent_binding(row, record, request, cmds_by_id.get(row["command_id"])):
                raise ValueError
            intents[op_id] = (row, record)
        except (ValueError, TypeError, KeyError):
            intent_errors[op_id] = "build_intent_invalid"
    return intents, intent_errors


def _verify_build_content_event(
    c_event: Mapping[str, Any] | None, record: BuildRunRecord,
) -> BuildContentRegistration | None:
    if c_event is None:
        return None
    try:
        cand = BuildContentRegistration.model_validate(c_event["payload"])
        if (
            not build_event_matches(c_event, record, "build.content_verified", BUILD_CONTENT_EVENT_SCHEMA)
            or cand.operation_id != record.operation_id
            or cand.build_input_digest != record.build_input_digest
            or not record.fixed_inputs.definition.matches_services(cand.artifacts)
        ):
            raise ValueError
        return cand
    except ValueError:
        raise BuildBoundaryError("build_content_record_invalid") from None


def _verify_build_observation_chain(
    run_events: Sequence[Mapping[str, Any]], record: BuildRunRecord,
) -> BuildObservationRegistration | None:
    if len(run_events) > 128:
        raise BuildBoundaryError("build_observation_scope_too_large")
    if not run_events:
        return None
    entries: dict[str, BuildObservationRegistration] = {}
    superseded: set[str] = set()
    try:
        for event in run_events:
            entry = BuildObservationRegistration.model_validate(event["payload"])
            receipt = entry.observation
            if (
                not build_event_matches(event, record, "build.execution_observed", BUILD_OBSERVATION_EVENT_SCHEMA)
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
            if prev_id is None:
                continue
            prev = entries[prev_id].observation
            if (
                (prev.closure in SETTLED_BUILD_CLOSURES and (prev.closure != entry.observation.closure or prev.exit_code != entry.observation.exit_code))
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
        return head
    except (ValueError, KeyError):
        raise BuildBoundaryError("build_observation_record_invalid") from None


def _load_cancelled_candidate_state(
    connection, unstarted_candidates: Sequence[BuildRunRecord],
) -> tuple[dict[str, int], set[str]]:
    if not unstarted_candidates:
        return {}, set()
    cand_task_ids = tuple(dict.fromkeys(r.task_id for r in unstarted_candidates if r.task_id))
    t = tasks.c
    cancelled_task_revs = {
        trow["task_id"]: int(trow["cancel_control_revision"])
        for trow in connection.execute(
            select(t.task_id, t.cancel_control_revision).where(
                t.task_id.in_(cand_task_ids), t.ordinary_progress_closed.is_(True),
                t.cancel_requested_at.is_not(None), t.cancel_control_revision.is_not(None),
            )
        ).mappings()
    }
    reserved_ops: set[str] = set()
    if cancelled_task_revs:
        reserved_ops = set(connection.scalars(
            select(resource_reservations.c.operation_id).where(
                resource_reservations.c.operation_id.in_(tuple(r.operation_id for r in unstarted_candidates))
            )
        ))
    return cancelled_task_revs, reserved_ops


def _resolve_build_view(
    record: BuildRunRecord,
    content: BuildContentRegistration | None,
    execution: BuildObservationRegistration | None,
    cancelled_task_revs: Mapping[str, int],
    reserved_ops: set[str],
) -> BuildView:
    state = "accepted"
    if (
        content is None and execution is None and record.source_kind == "candidate"
        and record.task_id is not None and record.control_revision is not None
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
    return BuildView(record=record, state=state, content_verified=content is not None, content=content, execution=execution)


def _load_builds_batch(
    connection, project_id: str, build_operation_ids: Sequence[str],
) -> tuple[dict[str, tuple[Mapping[str, Any], BuildRunRecord]], dict[str, str], dict[str, BuildView]]:
    """批量加载构建意图、内容验证与执行观测链，并组装构建视图。"""
    unique_ids = tuple(dict.fromkeys(bid for bid in build_operation_ids if bid))
    if not unique_ids:
        return {}, {}, {}

    intents, intent_errors = _load_build_intents_batch(connection, unique_ids)
    project_records = [rec for _, rec in intents.values() if rec.project_id == project_id]
    if not project_records:
        return intents, intent_errors, {}

    ev = event_log.c
    content_events = {
        erow["event_id"]: erow
        for erow in connection.execute(
            select(event_log).where(ev.event_id.in_(tuple("build-content-" + rec.command_id for rec in project_records)))
        ).mappings()
    }
    obs_events_by_run: dict[str, list[Mapping[str, Any]]] = {}
    for erow in connection.execute(
        select(event_log).where(
            ev.aggregate_kind == "build",
            ev.aggregate_id.in_(tuple(rec.build_run_id for rec in project_records)),
            ev.event_type == "build.execution_observed",
        )
    ).mappings():
        obs_events_by_run.setdefault(erow["aggregate_id"], []).append(erow)

    parsed_contents: dict[str, BuildContentRegistration | None] = {}
    parsed_executions: dict[str, BuildObservationRegistration | None] = {}
    unstarted_candidates: list[BuildRunRecord] = []
    for record in project_records:
        content = _verify_build_content_event(content_events.get("build-content-" + record.command_id), record)
        execution = _verify_build_observation_chain(obs_events_by_run.get(record.build_run_id, ()), record)
        parsed_contents[record.operation_id] = content
        parsed_executions[record.operation_id] = execution
        if (
            content is None and execution is None and record.source_kind == "candidate"
            and record.task_id is not None and record.control_revision is not None
        ):
            unstarted_candidates.append(record)

    cancelled_task_revs, reserved_ops = _load_cancelled_candidate_state(connection, unstarted_candidates)
    views = {
        record.operation_id: _resolve_build_view(
            record, parsed_contents[record.operation_id], parsed_executions[record.operation_id],
            cancelled_task_revs, reserved_ops,
        )
        for record in project_records
    }
    return intents, intent_errors, views


def _load_validations_batch(
    connection, project_id: str, val_ids: Sequence[str],
) -> tuple[dict[str, ReleaseValidationRecord], dict[str, str]]:
    validations_by_id: dict[str, ReleaseValidationRecord] = {}
    val_errors: dict[str, str] = {}
    if not val_ids:
        return validations_by_id, val_errors
    for vrow in connection.execute(
        select(release_validations).where(
            release_validations.c.project_id == project_id, release_validations.c.operation_id.in_(val_ids),
        )
    ).mappings():
        try:
            validations_by_id[vrow["operation_id"]] = _row_to_validation(vrow)
        except TaskBoundaryError as error:
            val_errors[vrow["operation_id"]] = error.code
    return validations_by_id, val_errors


def _load_source_revision_batch(
    connection, project_id: str, has_source_revision: bool,
    need_srev_ids: Sequence[str], need_acc_ids: Sequence[str],
) -> SourceRevisionBatchContext:
    if not has_source_revision:
        return SourceRevisionBatchContext(None, {}, {}, set(), {}, {}, {})

    project_row = connection.execute(
        select(projects.c.delivery_policy, projects.c.default_human_test, projects.c.default_human_test_skip_allowed)
        .where(projects.c.project_id == project_id)
    ).mappings().one_or_none()

    revisions_by_id: dict[str, Any] = {}
    revision_errors: dict[str, str] = {}
    need_repo_ids: list[str] = []
    unique_srevs = tuple(dict.fromkeys(sid for sid in need_srev_ids if sid.startswith("srev-")))
    if unique_srevs:
        for srow in connection.execute(
            select(source_revisions).where(
                source_revisions.c.project_id == project_id, source_revisions.c.source_revision_id.in_(unique_srevs),
            )
        ).mappings():
            try:
                rev_rec = validate_revision_row(srow)
                revisions_by_id[srow["source_revision_id"]] = rev_rec
                need_repo_ids.append(rev_rec.repository_id)
            except TaskBoundaryError as error:
                revision_errors[srow["source_revision_id"]] = error.code

    valid_repos: set[str] = set()
    repo_errors: dict[str, str] = {}
    if unique_repos := tuple(dict.fromkeys(need_repo_ids)):
        for rrow in connection.execute(
            select(repositories).where(repositories.c.project_id == project_id, repositories.c.repository_id.in_(unique_repos))
        ).mappings():
            try:
                validate_repository_source(rrow)
                valid_repos.add(rrow["repository_id"])
            except TaskBoundaryError as error:
                repo_errors[rrow["repository_id"]] = error.code

    acceptances_by_id: dict[str, SourceAcceptanceRecord] = {}
    acceptance_errors: dict[str, str] = {}
    if unique_accs := tuple(dict.fromkeys(aid for aid in need_acc_ids if aid)):
        for arow in connection.execute(
            select(source_acceptances).where(
                source_acceptances.c.project_id == project_id, source_acceptances.c.acceptance_id.in_(unique_accs),
            )
        ).mappings():
            try:
                acceptances_by_id[arow["acceptance_id"]] = _parse_source_acceptance(arow)
            except TaskBoundaryError as error:
                acceptance_errors[arow["acceptance_id"]] = error.code

    return SourceRevisionBatchContext(
        project_row, revisions_by_id, revision_errors, valid_repos, repo_errors, acceptances_by_id, acceptance_errors,
    )


def _load_task_merge_batch(
    connection, project_id: str, need_task_ids: Sequence[str], evidence_ref_keys: Sequence[str],
) -> TaskMergeBatchContext:
    tasks_by_id: dict[str, Mapping[str, Any]] = {}
    task_inputs_by_key: dict[tuple[str, int], Mapping[str, Any]] = {}
    declarations_by_id: dict[str, TaskDeclaration] = {}
    declaration_errors: dict[str, str] = {}
    all_ref_keys = list(evidence_ref_keys)

    if unique_task_ids := tuple(dict.fromkeys(need_task_ids)):
        for trow in connection.execute(select(tasks).where(tasks.c.task_id.in_(unique_task_ids))).mappings():
            tasks_by_id[trow["task_id"]] = trow
        for irow in connection.execute(select(task_inputs).where(task_inputs.c.task_id.in_(unique_task_ids))).mappings():
            task_inputs_by_key[(irow["task_id"], int(irow["input_validity_revision"]))] = irow
        decl_ids = tuple(dict.fromkeys(
            trow["declaration_id"] for trow in tasks_by_id.values() if trow["project_id"] == project_id
        ))
        if decl_ids:
            for drow in connection.execute(
                select(task_declarations).where(
                    task_declarations.c.project_id == project_id, task_declarations.c.declaration_id.in_(decl_ids),
                )
            ).mappings():
                try:
                    decl = TaskDeclaration.model_validate(drow["declaration_json"])
                    if not declaration_digest_matches(drow["declaration_json"], decl, drow["declaration_digest"]):
                        raise ValueError
                    declarations_by_id[drow["declaration_id"]] = decl
                    all_ref_keys.append(reference_key(project_id, decl.acceptance_assets_ref))
                except (ValidationError, ValueError):
                    declaration_errors[drow["declaration_id"]] = "task_declaration_invalid"

    refs_by_key, sources_by_id = _load_registered_references_batch(connection, project_id, all_ref_keys)
    return TaskMergeBatchContext(
        tasks_by_id, task_inputs_by_key, declarations_by_id, declaration_errors, refs_by_key, sources_by_id,
    )


def load_release_validity_batch_data(
    connection, project_id: str, parsed: Sequence[tuple[Mapping[str, Any], ReleaseManifest]],
) -> ReleaseValidityBatchData:
    """一次性批量预加载多条 Release 所需的验证记录、构建记录、源码修订与任务验收依据。"""
    val_ids = tuple(dict.fromkeys(m.validation_operation_id for _, m in parsed))
    validations_by_id, val_errors = _load_validations_batch(connection, project_id, val_ids)
    build_ids = tuple(dict.fromkeys(m.build_operation_id for _, m in parsed))
    build_intents, build_intent_errors, build_views = _load_builds_batch(connection, project_id, build_ids)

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

    source_ctx = _load_source_revision_batch(connection, project_id, has_source_revision, need_srev_ids, need_acc_ids)
    task_ctx = _load_task_merge_batch(connection, project_id, need_task_ids, need_ref_keys)
    return ReleaseValidityBatchData(
        validations_by_id, val_errors, build_intents, build_intent_errors, build_views, source_ctx, task_ctx,
    )
