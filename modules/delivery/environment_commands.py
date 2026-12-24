"""逻辑环境与配置修订命令。"""

from sqlalchemy import insert, select, update

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_secrets import validate_binding_references
from modules.delivery.release_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.target_facts import read_target
from packages.contracts.p1.compose_contracts import ComposeDeploymentPlan, ComposeReleaseSpec
from packages.contracts.p1.delivery_records import DeliveryObject, EnvironmentBinding, EnvironmentConfigRevision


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


def create_config(context, binding_id, request):
    release = read_object(context.uow.connection, context.project_id, "release", request.release_id).value
    row, binding = lock_binding(context.uow.connection, context.project_id, binding_id)
    if request.expected_config_revision != row["config_revision"]:
        raise TaskBoundaryError("configuration_revision_conflict")
    if row["config_revision"] == 9007199254740991:
        raise TaskBoundaryError("configuration_revision_exhausted")
    target = read_target(context.uow.connection, context.project_id, binding.target_id, binding.installation_id)
    check_resources(request.resources, target)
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
    ).values(config_revision=value.revision))
    return result
