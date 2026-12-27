"""逻辑环境与配置修订命令。"""

from __future__ import annotations

from sqlalchemy import func, insert, or_, select, update

from modules.common.errors import TaskBoundaryError
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.common.outcomes import make_bounded_dedupe_key
from modules.compose.compose import bind_environment_config
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import delivery_config_todos, environment_bindings
from modules.delivery.environment_secrets import validate_binding_references
from modules.delivery.remote_capacity import check_target_hard_limits
from modules.compose.validation_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.target_facts import read_target
from modules.projects.tables import project_deliveries
from packages.contracts.deployments.records import DeliveryObject, EnvironmentBinding, EnvironmentConfigRevision
from packages.contracts.releases.compose import ComposeDeploymentPlan, ComposeReleaseSpec


def create_environment(context, request):
    read_target(context.uow.connection, context.project_id, request.target_id, request.installation_id)
    digest = delivery_digest({"project": context.project_id, **request.model_dump(mode="json")})
    binding = EnvironmentBinding(
        binding_id="binding-" + digest[7:],
        project_id=context.project_id,
        environment_id=request.environment_id,
        target_id=request.target_id,
        installation_id=request.installation_id,
        namespace="ch-" + digest[7:39],
    )
    existing = context.uow.connection.execute(select(environment_bindings.c.binding_id).where(
        environment_bindings.c.project_id == context.project_id,
        environment_bindings.c.environment_id == request.environment_id,
    )).scalar_one_or_none()
    if existing is not None:
        if existing != binding.binding_id:
            raise TaskBoundaryError("environment_rebinding_requires_review")
    else:
        context.uow.connection.execute(insert(environment_bindings).values(
            binding_id=binding.binding_id,
            project_id=context.project_id,
            environment_id=binding.environment_id,
            target_id=binding.target_id,
            installation_id=binding.installation_id,
            value_json=binding.model_dump(mode="json"),
            digest=delivery_digest(binding),
        ))
    return DeliveryObject(object_id=binding.binding_id, digest=delivery_digest(binding), value=binding)


def check_resources(resources, target):
    if (
        any(getattr(resources, key) <= 0 for key in ("memory_mib", "cpu_millicores", "disk_bytes", "pids"))
        or any(getattr(resources, key) > getattr(target.capacity, key) for key in type(resources).model_fields)
    ):
        raise TaskBoundaryError("deployment_resources_out_of_bounds", status_code=422)


def _check_multi_service_slots(runtime: ComposeReleaseSpec, normalized: ComposeDeploymentPlan) -> None:
    """确认发布规格中的所有多服务槽位均归属已声明服务，并在绑定计划中完整展开。"""
    service_names = set(runtime.services)
    for slot in (
        *runtime.parameter_contract.values(),
        *runtime.secret_reference_contract.values(),
        *runtime.config_file_contract.values(),
    ):
        if not slot.services or not set(slot.services) <= service_names:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)

    for slot_name, slot in runtime.secret_reference_contract.items():
        if slot.kind != "file":
            continue
        for service_name in slot.services:
            mounts = normalized.secret_file_mounts.get(service_name, ())
            if not any(item.slot == slot_name and item.target == slot.target for item in mounts):
                raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)

    for slot_name, slot in runtime.config_file_contract.items():
        present = any(
            any(item.slot == slot_name for item in mounts)
            for mounts in normalized.config_file_mounts.values()
        )
        if not present and not slot.required:
            continue
        for service_name in slot.services:
            mounts = normalized.config_file_mounts.get(service_name, ())
            if not any(item.slot == slot_name and item.target == slot.target for item in mounts):
                raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)


def _validate_clear_config_files(runtime: ComposeReleaseSpec, request) -> None:
    cleared = tuple(getattr(request, "clear_config_files", ()) or ())
    if not cleared:
        return
    contract = runtime.config_file_contract
    for slot_name in cleared:
        slot = contract.get(slot_name)
        if slot is None or slot.required or slot_name in request.configuration.config_files:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)


def _resolve_and_wake_config_todos(
    context,
    *,
    binding_id: str,
    release_id: str,
    new_config_revision_id: str,
    delivery_id: str | None,
) -> None:
    """保存并采用配置修订后，在同一短事务内关闭对应缺配置待办并唤醒原交付续跑。"""
    db = context.uow.connection
    todos = delivery_config_todos.c
    filters = [
        todos.project_id == context.project_id,
        todos.binding_id == binding_id,
        todos.release_id == release_id,
        todos.state == "open",
    ]
    if delivery_id is not None:
        filters.append(or_(todos.delivery_id == delivery_id, todos.delivery_id.is_(None)))

    matched_rows = db.execute(
        select(todos.todo_id, todos.delivery_id)
        .where(*filters)
        .order_by(todos.created_at.asc(), todos.todo_id.asc())
        .with_for_update()
    ).mappings().all()

    now = db.scalar(select(func.clock_timestamp()))
    matched_todo_ids = [row["todo_id"] for row in matched_rows]
    if matched_todo_ids:
        db.execute(
            update(delivery_config_todos)
            .where(todos.todo_id.in_(matched_todo_ids))
            .values(
                state="resolved",
                resolved_config_revision_id=new_config_revision_id,
                resolved_at=now,
                updated_at=now,
            )
        )

    autopilot_client = getattr(context, "autopilot_client", None)
    if autopilot_client is None:
        return

    deliveries_to_wake: list[str] = []
    for row in matched_rows:
        if row["delivery_id"] and row["delivery_id"] not in deliveries_to_wake:
            deliveries_to_wake.append(row["delivery_id"])

    # 如果调用方明确带着 delivery_id 补配置且属于当前项目，即使待办已被先关也确保能唤醒原交付。
    if delivery_id is not None and delivery_id not in deliveries_to_wake:
        exists = db.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == context.project_id,
            project_deliveries.c.delivery_id == delivery_id,
        ))
        if exists is not None:
            deliveries_to_wake.append(delivery_id)

    for target_delivery_id in deliveries_to_wake:
        dedupe_key = make_bounded_dedupe_key(
            "resume-cfg",
            target_delivery_id,
            release_id,
            binding_id,
            new_config_revision_id,
        )
        enqueue_delivery_advance(
            context.uow,
            autopilot_client,
            action="release.prepare_deployments",
            delivery_id=target_delivery_id,
            release_id=release_id,
            project_id=context.project_id,
            source_command_id=context.envelope.command_id,
            dedupe_key=dedupe_key,
            trigger_kind="config_updated",
            related_object_kind="environment_config",
            related_object_id=new_config_revision_id,
        )

    if any(row["delivery_id"] is None for row in matched_rows):
        post_commit_wakes = getattr(context, "post_commit_wakes", None)
        if post_commit_wakes is not None:
            from modules.workflow.waking import EnvironmentWakeRequest

            post_commit_wakes.append(
                EnvironmentWakeRequest(
                    project_id=context.project_id,
                    binding_id=binding_id,
                    trigger_kind="config_updated",
                    trigger_id=new_config_revision_id,
                    wake_deliveries=False,
                    wake_incidents=True,
                )
            )


def create_config(context, binding_id, request, *, resume_todos: bool = True):
    release = read_object(context.uow.connection, context.project_id, "release", request.release_id).value
    row, binding = lock_binding(context.uow.connection, context.project_id, binding_id)
    if request.expected_config_revision != row["config_revision"]:
        raise TaskBoundaryError("configuration_revision_conflict")
    if row["config_revision"] == 9007199254740991:
        raise TaskBoundaryError("configuration_revision_exhausted")
    target = read_target(context.uow.connection, context.project_id, binding.target_id, binding.installation_id)
    check_resources(request.resources, target)
    check_target_hard_limits(context.uow.connection, request.resources, target)
    _validate_clear_config_files(release.runtime, request)
    normalized = bind_environment_config(release.runtime, request.configuration)
    _check_multi_service_slots(release.runtime, normalized)
    secret_digests = validate_binding_references(
        context.uow.connection, context.project_id, binding_id, release.runtime, request.configuration,
    )
    value = EnvironmentConfigRevision(
        binding_id=binding_id,
        revision=row["config_revision"] + 1,
        configuration=request.configuration,
        secret_digests=secret_digests,
        parameter_contract_digest=parameter_contract_digest(release.runtime),
        resources=request.resources,
    )
    result = write_object(context, "configuration", request.configuration.config_revision_id, value)
    context.uow.connection.execute(update(environment_bindings).where(
        environment_bindings.c.binding_id == binding_id,
    ).values(
        config_revision=value.revision,
        adopted_config_revision_id=result.object_id,
    ))
    if resume_todos:
        wake = lambda: _resolve_and_wake_config_todos(
            context,
            binding_id=binding_id,
            release_id=request.release_id,
            new_config_revision_id=result.object_id,
            delivery_id=getattr(request, "delivery_id", None),
        )
        callbacks = getattr(context, "post_save_callbacks", None)
        if callbacks is not None:
            callbacks.append(wake)
        else:
            wake()
    return result
