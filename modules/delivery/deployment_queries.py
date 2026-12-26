"""Read the original approval, execution revision and recorded executor observations."""

from collections.abc import Mapping, Sequence
from datetime import timedelta

from sqlalchemy import and_, func, select

from modules.agent_runtime.source_context import safe_context_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import task_declarations, tasks
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.closeout_application import closeout_matches_results
from modules.delivery.deployment_prepare import latest_plan_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_revisions,
)
from modules.delivery.environment_state import resolve_environment_runtime, resolve_plan_delivery_id
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_tables import remote_closeouts, remote_grants
from modules.delivery.target_facts import latest_observation
from modules.identity.tables import users
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.releases.validity import check_release_validity
from modules.repositories.tables import source_revisions
from packages.contracts.deployments.closeout import RemoteCloseoutReceipt
from packages.contracts.deployments.records import (
    DeploymentApprovalView,
    DeploymentStepProgress,
    DeploymentView,
    ReleaseListView,
    ReleaseManifest,
    ReleaseView,
)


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
            releases.c.digest,
            releases.c.value_json,
            releases.c.source_kind,
            releases.c.source_revision_id,
            releases.c.task_id,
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


def _load_release_source_summaries(
    connection, project_id: str, manifests: Sequence[ReleaseManifest],
) -> dict[str, str]:
    rev_ids = tuple(dict.fromkeys(
        m.source_revision_id for m in manifests if m.task_id is None and m.source_revision_id
    ))
    branches: dict[str, str] = {}
    if rev_ids:
        rows = connection.execute(
            select(source_revisions.c.source_revision_id, source_revisions.c.branch).where(
                source_revisions.c.project_id == project_id,
                source_revisions.c.source_revision_id.in_(rev_ids),
            )
        ).all()
        branches = {rev_id: branch for rev_id, branch in rows}
    result: dict[str, str] = {}
    for manifest in manifests:
        if manifest.task_id is not None:
            continue
        branch = branches.get(manifest.source_revision_id)
        prefix = f"分支 {branch} · " if branch else ""
        result[manifest.release_id] = _clean_release_text(
            f"{prefix}源码版本 {manifest.source_revision_id}（提交 {manifest.source_commit[:12]}）",
            512,
        ) or manifest.source_revision_id
    return result


def _load_release_task_context(
    connection, project_id: str, task_ids: Sequence[str],
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    unique_ids = tuple(dict.fromkeys(task_ids))
    if not unique_ids:
        return {}, {}

    declaration = task_declarations.c.declaration_json
    task_rows = connection.execute(
        select(
            tasks.c.task_id,
            declaration["title"].astext.label("title"),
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

    runs = agent_runs.c
    sessions = agent_sessions.c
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
    connection, project_id: str, release_ids: Sequence[str],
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
        connection, project_id, [manifest.task_id for _, manifest in parsed if manifest.task_id is not None],
    )
    source_summaries = _load_release_source_summaries(
        connection, project_id, [manifest for _, manifest in parsed],
    )
    latest_deliveries = _load_latest_release_deliveries(
        connection, project_id, [manifest.release_id for _, manifest in parsed],
    )
    views: list[ReleaseView] = []
    for row, manifest in parsed:
        validity = check_release_validity(connection, project_id, row["release_id"])
        views.append(ReleaseView(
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
            revoked_at=row["revoked_at"] or validity.revoked_at,
            revoked_reason=row["revoked_reason"] or validity.revoked_reason,
            task_title=titles.get(manifest.task_id) if manifest.task_id is not None else None,
            change_summary=(
                summaries.get(manifest.task_id)
                if manifest.task_id is not None
                else source_summaries.get(manifest.release_id)
            ),
        ))
    return tuple(views)


def list_release_views(connection, project_id: str) -> ReleaseListView:
    ranked = _ranked_releases_subquery(project_id)
    rows = connection.execute(
        select(ranked)
        .order_by(ranked.c.created_at.desc(), ranked.c.release_id.desc())
        .limit(128)
    ).mappings().all()
    return ReleaseListView(items=_build_release_views(connection, project_id, rows))


def release_view(connection, project_id: str, release_id: str) -> ReleaseView:
    ranked = _ranked_releases_subquery(project_id)
    row = connection.execute(
        select(ranked).where(ranked.c.release_id == release_id)
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    return _build_release_views(connection, project_id, (row,))[0]


def _load_user_display_names(connection, user_ids: Sequence[str | None]) -> dict[str, str]:
    unique_ids = tuple(dict.fromkeys(uid for uid in user_ids if uid))
    if not unique_ids:
        return {}
    rows = connection.execute(
        select(users.c.user_id, users.c.display_name).where(users.c.user_id.in_(unique_ids))
    ).all()
    return {user_id: display_name for user_id, display_name in rows}


def _execution(connection, project_id, plan, binding_row, approval):
    if approval is None:
        return "approval_pending", None, {}
    operation = approval.operation_id
    revisions, closed, receipts = environment_revisions.c, deployment_closeouts.c, remote_closeouts.c
    revision = connection.execute(
        select(revisions.environment_revision, closed.operation_id.label("closed"), receipts.digest, receipts.value_json)
        .select_from(environment_revisions)
        .outerjoin(deployment_closeouts, and_(closed.operation_id == revisions.operation_id, closed.project_id == project_id))
        .outerjoin(remote_closeouts, receipts.id == revisions.operation_id)
        .where(revisions.operation_id == operation, revisions.plan_id == plan.plan_id,
               revisions.binding_id == plan.binding.binding_id)
    ).mappings().one_or_none()
    if revision is None:
        return "awaiting_remote_agent", None, {}

    from modules.delivery.remote_store import step_results

    results = step_results(connection, operation)
    if revision["closed"] is not None:
        status = "closed_retained"
    elif revision["value_json"] is not None:
        status = "closeout_pending"
    elif any(value.status == "unknown" for value in results.values()):
        status = "needs_reconciliation"
    elif "service_update" in results and results["service_update"].status == "failed_known":
        status = "partially_applied"
    elif any(value.status == "failed_known" for value in results.values()):
        status = "failed_known"
    elif all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps):
        status = "succeeded"
    elif binding_row is not None and binding_row["active_operation_id"] == operation:
        status = "execution_registered"
    else:
        status = "awaiting_remote_agent"
    return status, revision, results


def project_deployment_status(connection, project_id, plan_value, binding_row, approval):
    status = _execution(connection, project_id, plan_value, binding_row, approval)[0]
    if approval and status not in ("succeeded", "closeout_pending", "closed_retained"):
        return cancellation_status(connection, approval.operation_id) or status
    return status


def _step_progress(connection, steps, operation_id, results, receipt):
    issued = set()
    if operation_id and receipt is None and len(results) < len(steps):
        issued = set(connection.scalars(select(remote_grants.c.step_id).where(
            remote_grants.c.operation_id == operation_id).distinct()))
    for step in steps:
        result = results.get(step.step_id)
        status = "permit_issued" if step.step_id in issued else "not_started"
        reason = observed_at = None
        if result:
            status, reason, observed_at = result.status, result.reason_code, result.observed_at
        # A closeout proves the process stopped, never that the step succeeded or failed.
        if receipt and (status == "running" or status == "not_started" and step.step_id in receipt.started_step_ids):
            status, reason, observed_at = "unknown", "remote_step_result_unconfirmed", receipt.observed_at
        yield DeploymentStepProgress(step_id=step.step_id, status=status, reason_code=reason, observed_at=observed_at)


def deployment_view(connection, project_id, plan_id, *, display_names: Mapping[str, str] | None = None):
    plan = read_object(connection, project_id, "plan", plan_id)
    row, binding = lock_binding(connection, project_id, plan.value.binding.binding_id)
    approved = connection.scalar(select(deployment_approvals.c.plan_id).where(
        deployment_approvals.c.plan_id == plan_id, deployment_approvals.c.project_id == project_id))
    approval = read_object(connection, project_id, "approval", plan_id).value if approved else None
    if approval is not None:
        names = (
            display_names if display_names is not None
            else _load_user_display_names(connection, (approval.approver_user_id,))
        )
        approval = DeploymentApprovalView(
            **approval.model_dump(),
            approver_display_name=names.get(approval.approver_user_id),
        )
    operation_id = approval.operation_id if approval else None
    status, revision, results = _execution(connection, project_id, plan.value, row, approval)
    receipt = None
    if revision and revision["value_json"] is not None:
        receipt = RemoteCloseoutReceipt.model_validate(revision["value_json"])
        if (receipt.operation_id != operation_id or receipt.plan_digest != plan.digest
                or receipt.binding_id != binding.binding_id or receipt.environment_revision != revision["environment_revision"]
                or delivery_digest(receipt) != revision["digest"]):
            raise TaskBoundaryError("remote_closeout_receipt_mismatch")
    pending = (status == "closeout_pending"
               and row["active_operation_id"] == operation_id and row["environment_revision"] == receipt.environment_revision
               and closeout_matches_results(receipt, results))

    now = connection.scalar(select(func.clock_timestamp()))
    runtime = resolve_environment_runtime(connection, project_id, row, now)
    observation = latest_observation(connection, binding, current_only=True)
    state = runtime.observation_status
    cancellation = cancellation_status(connection, operation_id) if operation_id else None
    if cancellation and receipt:
        cancellation = "stopped"
    recoverable = []
    if (cancellation == "stopped" and state == "current" and observation is not None
            and row["active_operation_id"] == operation_id
            and not receipt and not observation.state.unregistered_resources):
        from modules.delivery.deployment_planning import deployment_baseline

        for release_id in dict.fromkeys((plan.value.release_id, plan.value.expected_state.release_id)):
            if not release_id:
                continue
            manifest = read_object(connection, project_id, "release", release_id).value
            try:
                deployment_baseline(connection, project_id, row, observation, operation_id, manifest, plan.value.configuration)
            except TaskBoundaryError:
                continue
            recoverable.append(release_id)
    node_route = next((route for route in plan.value.artifact_routes if route.mode == "node_local"), None)
    node_runner_id = node_route.runner_id if node_route is not None else None
    archive_store_id = node_route.archive_store_id if node_route is not None else None
    plan_delivery_id = resolve_plan_delivery_id(
        connection,
        project_id,
        plan_id=plan_id,
        operation_id=operation_id,
        release_id=plan.value.release_id,
    )
    resolved_delivery_id = plan_delivery_id or (approval.delivery_id if approval is not None else None)
    return DeploymentView(plan=plan, delivery_id=resolved_delivery_id, approval=approval, operation_id=operation_id, status=status,
        node_runner_id=node_runner_id, archive_store_id=archive_store_id,
        observed_state=observation.state if observation else None, observed_at=observation.observed_at if observation else None,
        observed_state_digest=delivery_digest(observation.state) if observation else None,
        recovery_release_ids=tuple(recoverable),
        control_revision=plan.value.expected_state.environment_revision + 1 + int(bool(cancellation)) if approval else None,
        cancellation_status=cancellation,
        environment_revision=row["environment_revision"],
        execution_revision=revision["environment_revision"] if revision else None,
        observed_environment_revision=observation.state.environment_revision if observation else None,
        observation_status=state,
        step_progress=tuple(_step_progress(connection, plan.value.steps, operation_id, results, receipt)),
        closeout_receipt=receipt if pending else None,
        closeout_receipt_digest=revision["digest"] if pending else None,
        latest_readiness=latest_plan_readiness(connection, project_id, plan_id))


def deployment_views(connection, project_id: str, plan_ids: Sequence[str]) -> tuple[DeploymentView, ...]:
    if not plan_ids:
        return ()
    approver_ids = connection.execute(
        select(deployment_approvals.c.value_json["approver_user_id"].astext)
        .where(
            deployment_approvals.c.project_id == project_id,
            deployment_approvals.c.plan_id.in_(plan_ids),
        )
        .distinct()
    ).scalars().all()
    display_names = _load_user_display_names(connection, approver_ids)
    return tuple(
        deployment_view(connection, project_id, plan_id, display_names=display_names)
        for plan_id in plan_ids
    )
