"""用已验收的制品和最新节点状态生成部署计划。"""

import os
from datetime import timedelta

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config, service_start_order
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import deployment_closeouts, environment_revisions
from modules.delivery.environment_commands import check_resources
from modules.delivery.release_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from packages.contracts.p0.permit_contracts import PlanStep, STEP_LIMITS
from packages.contracts.p1.delivery_records import DeploymentPlan
from packages.contracts.p1.ghcr import GhcrUploadApproval
from packages.contracts.p1.migration_chain import REFERENCE_HEAD

STEP_KINDS = ("artifact_prepare", "runtime_input_check", "database_migrate", "service_update", "health_verify")
SUPPORTED_STEPS = (*STEP_KINDS, "approved_compensation")


def _release_migrations(manifest):
    try:
        return manifest.definition.deployment_migrations()
    except ValueError:
        raise TaskBoundaryError("deployment_migration_chain_required", status_code=422) from None


def _health_checks(definition, order, target):
    entry, *dependencies = (("frontend", "backend", "postgres") if target and not definition.delivery
                            else definition.output_roles)
    checks = {"window_seconds": 30, "required_services": order, "database_revision": target,
              "entry_service": entry, "on_failure": "stop_and_reconcile"}
    if target:
        api, database = dependencies
        checks.update(database_service=database, migration_service=api)
        probes = [(api, 8000, "/health"), (api, 8000, "/ready"), (entry, 80, "/")]
        if target == REFERENCE_HEAD or definition.delivery:
            probes.append((entry, 80, "/api/notes"))
    elif dependencies:
        probes = [(dependencies[0], 3000, "/status"), (entry, 8080, "/"), (entry, 8080, "/api/status")]
    else:
        probes = [(entry, 8080, path) for path in ("/", "/app.js", "/edition.js", "/help")]
    checks["http_probes"] = [{"service": role, "port": port, "path": path, "expected_status": 200}
                             for role, port, path in probes]
    return checks


def check_baseline(connection, project_id, row, observation):
    state = observation.state
    applied_migrations = ()
    mixed = row["release_id"] is None and row["config_revision_id"] is not None
    if (state.environment_revision != row["environment_revision"] or state.release_id != row["release_id"]
            or (not mixed and state.config_revision_id != row["config_revision_id"]) or state.unregistered_resources):
        raise TaskBoundaryError("replan_required")
    if row["environment_revision"] == 0:
        if (state.services or state.database_revision is not None or state.release_id is not None
                or state.config_revision_id is not None):
            raise TaskBoundaryError("first_installation_not_empty")
    elif mixed:
        from modules.delivery.emergency_reconciliation import mixed_release

        applied_migrations = _release_migrations(mixed_release(connection, project_id, row, observation))
    elif row["release_id"] is None and row["config_revision_id"] is None:
        revision = connection.execute(select(environment_revisions.c.operation_id, environment_revisions.c.plan_id).where(
            environment_revisions.c.binding_id == row["binding_id"],
            environment_revisions.c.environment_revision == row["environment_revision"])).one_or_none()
        if revision is None:
            raise TaskBoundaryError("replan_required")
        exists = connection.scalar(select(deployment_closeouts.c.operation_id).where(
            deployment_closeouts.c.operation_id == revision.operation_id, deployment_closeouts.c.project_id == project_id))
        if exists is None:
            raise TaskBoundaryError("replan_required")
        closeout = read_object(connection, project_id, "closeout", exists).value
        if (closeout.plan_id != revision.plan_id or closeout.binding_id != row["binding_id"]
                or closeout.environment_revision != row["environment_revision"]
                or closeout.target_id != observation.target_id or closeout.installation_id != observation.installation_id
                or state.services or state.database_revision is not None):
            raise TaskBoundaryError("replan_required")
    else:
        if row["release_id"] is None or row["config_revision_id"] is None:
            raise TaskBoundaryError("replan_required")
        current = read_object(connection, project_id, "release", row["release_id"]).value
        applied_migrations = _release_migrations(current)
        revision = applied_migrations[-1].revision if applied_migrations else None
        if (set(state.services) != {item.role for item in current.artifacts}
                or state.database_revision != revision):
            raise TaskBoundaryError("replan_required")
        for item in current.artifacts:
            service = state.services[item.role]
            expected = item.manifest_digest if service.docker_identity_kind == "oci_manifest" else item.config_digest
            if (service.manifest_digest != item.manifest_digest or service.config_digest != item.config_digest
                    or service.loaded_image_id != expected):
                raise TaskBoundaryError("replan_required")
    if row["active_operation_id"] is not None:
        raise TaskBoundaryError("environment_execution_pending")
    return applied_migrations


def ghcr_authorized(approval: GhcrUploadApproval | None) -> bool:
    # Hub 管理员单独批准一项测试制品。编号由完整批准记录重算，含项目、仓库、身份和配额。
    return approval is None or approval.operation_id == os.environ.get("CLOUDHELM_GHCR_APPROVAL_ID")


def plan_steps(manifest, binding, config, normalized, state, target, *, applied_migrations=(), recovery_of=None,
               ghcr_approval: GhcrUploadApproval | None = None):
    artifacts = {item.role: item for item in manifest.artifacts}
    definition = manifest.definition
    if not definition.matches_services(manifest.artifacts) or set(artifacts) != set(normalized.services):
        raise TaskBoundaryError("release_artifact_roles_incomplete")
    chain = _release_migrations(manifest)
    order = (list(service_start_order(normalized.services)) if definition.delivery or not chain
             else ["postgres", "backend", "frontend"])
    if (chain[:len(applied_migrations)] != applied_migrations
            or (state.database_revision is not None and all(item.revision != state.database_revision for item in chain))):
        raise TaskBoundaryError("deployment_migration_baseline_incompatible")
    if state.release_id is not None and not recovery_of and set(state.services) != set(artifacts):
        raise TaskBoundaryError("replan_required")
    target_revision = chain[-1].revision if chain else None
    local_tags = {role: f"cloudhelm/{binding.namespace}/{role}:{item.config_digest[7:]}"
                  for role, item in artifacts.items()}
    health = _health_checks(definition, order, target_revision)
    database_role = health.get("database_service")
    downtime_services = [role for role in order if role != database_role]
    if definition.delivery and not chain and not recovery_of:
        # 双服务的 API 运行参数和就绪命令已由编译器核对。保留同配置的原容器与操作编号。
        api = definition.output_roles[1]
        live = state.services.get(api)
        if (live and live.state == "running" and live.config_revision_id == config.configuration.config_revision_id
                and live.manifest_digest == artifacts[api].manifest_digest
                and live.config_digest == artifacts[api].config_digest):
            downtime_services.remove(api)
    inputs = {
        "artifact_prepare": {"delivery_mode": "archive", "artifacts": [item.model_dump(mode="json") for item in manifest.artifacts],
            "local_tags": local_tags, "verify": ["archive_sha256", "config_digest", "platform", "loaded_image_id"],
            "pull": "never", "build": False,
            "archive_bytes": sum({item.storage_id: item.archive_bytes for item in manifest.artifacts}.values()),
            "total_writable_disk_limit_bytes": config.resources.disk_bytes,
            "require_load_unpack_space_preflight": True},
        "runtime_input_check": {"spec": normalized.model_dump(mode="json"), "namespace": binding.namespace,
            "local_tags": local_tags, "resources": config.resources.model_dump(mode="json"),
            "resource_scope": "all_processes_and_writable_storage", "secret_refs": config.configuration.secret_refs,
            "networks": list(normalized.networks), "volumes": list(normalized.volumes)},
    }
    if chain:
        inputs["database_migrate"] = {
            "migration_service": health["migration_service"], "database_service": database_role,
            "database_instance_id": binding.namespace + "-" + database_role,
            "backend_artifact": artifacts[health["migration_service"]].model_dump(mode="json"),
            "postgres_artifact": artifacts[database_role].model_dump(mode="json"),
            "migration_files": [item.model_dump(mode="json") for item in manifest.definition.migrations],
            "expected_database_revision": state.database_revision, "target_database_revision": target_revision,
            "command": ["alembic", "upgrade", target_revision],
            "database_identity": "reference_owner",
            "application_identity": "reference_app", "on_unknown": "query_original_operation",
            "automatic_rollback": False}
        if manifest.definition.migration_chain is not None:
            inputs["database_migrate"]["migration_chain"] = [item.model_dump(mode="json") for item in chain]
    inputs.update({
        "service_update": {"namespace": binding.namespace, "spec_digest": normalized.plan_digest,
            "local_tags": local_tags, "docker_identity_kind": target.docker_identity_kind,
            "expected_loaded_image_ids": {role: item.manifest_digest if target.docker_identity_kind == "oci_manifest"
                else item.config_digest for role, item in artifacts.items()},
            "expected_config_digests": {role: item.config_digest for role, item in artifacts.items()},
            "order": order, "downtime_services": downtime_services,
            "pull": "never", "build": False},
        "health_verify": health,
    })
    if ghcr_approval is not None:
        image = ghcr_approval.image
        if (recovery_of or manifest.node_runner_id is not None or image.project_id != binding.project_id
                or image.project_id != manifest.project_id or image.artifact != artifacts.get(image.role)
                or image.artifact.platform != target.platform):
            raise TaskBoundaryError("deployment_ghcr_binding_invalid", status_code=422)
        # 升级沿用现有数据库容器，不能把新下载的镜像当成正在运行的数据库。
        database = state.services.get(database_role)
        if chain and image.role == database_role and database and (database.manifest_digest != image.artifact.manifest_digest
                or database.config_digest != image.artifact.config_digest):
            raise TaskBoundaryError("deployment_ghcr_postgres_change_unsupported", status_code=422)
        inputs["artifact_prepare"].update(delivery_mode="ghcr", ghcr_operation_id=ghcr_approval.operation_id)
    if recovery_of:
        update = inputs["service_update"]
        database = state.services.get(database_role)
        if (state.unregistered_resources or state.database_revision != target_revision
                or (chain and (not database or database.state != "running"
                    or database.loaded_image_id != update["expected_loaded_image_ids"][database_role]))):
            raise TaskBoundaryError("deployment_recovery_incompatible")
        update["recovery_of"] = recovery_of
        update["downtime_services"] = [role for role in downtime_services
            if (live := state.services.get(role)) is None or live.state != "running"
            or live.release_id != manifest.release_id or live.config_revision_id != config.configuration.config_revision_id
            or live.loaded_image_id != update["expected_loaded_image_ids"][role]]
        inputs = {"service_update": update, "health_verify": inputs["health_verify"]}
    return make_steps(inputs, state, recovery_of=recovery_of)


def make_steps(inputs, state, *, recovery_of=None):
    steps, previous = [], {"initial_state_digest": delivery_digest(state)}
    for step_id, value in inputs.items():
        kind = "approved_compensation" if recovery_of and step_id == "service_update" else step_id
        post = {"required_fact": kind + "_verified", "subject_digest": delivery_digest(value)}
        limit, stop_mode = STEP_LIMITS[kind]
        value["preconditions"] = previous
        value["postconditions"] = post
        steps.append(PlanStep(step_id=step_id, kind=kind, input_ref=step_id, input_digest=delivery_digest(value),
            preconditions_digest=delivery_digest(previous), postconditions_digest=delivery_digest(post),
            max_runtime_seconds=limit, stop_mode=stop_mode, result_query_ref="original-operation-" + kind))
        previous = post
    return tuple(steps), inputs


def create_plan(context, binding_id, request):
    connection = context.uow.connection
    if not ghcr_authorized(request.ghcr_approval):
        raise TaskBoundaryError("deployment_ghcr_not_authorized")
    release = read_object(connection, context.project_id, "release", request.release_id)
    config = read_object(connection, context.project_id, "configuration", request.config_revision_id).value
    row, binding = lock_binding(connection, context.project_id, binding_id)
    if config.revision != row["config_revision"]:
        raise TaskBoundaryError("replan_required")
    if config.binding_id != binding_id or config.parameter_contract_digest != parameter_contract_digest(release.value.runtime):
        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    if request.recovery_of and target_reconciliation_pending(connection, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target, observed, now = fresh_target(connection, binding)
    applied_migrations = deployment_baseline(connection, context.project_id, row, observed, request.recovery_of,
        release.value, config)
    if (request.expected_environment_revision != row["environment_revision"]
            or request.expected_state_digest != delivery_digest(observed.state)):
        raise TaskBoundaryError("replan_required")
    if not now < request.start_before <= now + timedelta(hours=24):
        raise TaskBoundaryError("deployment_start_deadline_invalid", status_code=422)
    check_resources(config.resources, target)
    if not set(config.configuration.secret_refs.values()) <= set(observed.available_secret_refs):
        raise TaskBoundaryError("deployment_secret_reference_unavailable")
    normalized = bind_environment_config(release.value.runtime, config.configuration)
    steps, inputs = plan_steps(release.value, binding, config, normalized, observed.state, target,
        applied_migrations=applied_migrations, recovery_of=request.recovery_of, ghcr_approval=request.ghcr_approval)
    if any(step.kind not in target.supported_steps for step in steps):
        raise TaskBoundaryError("deployment_step_unsupported")
    if not request.recovery_of and inputs["artifact_prepare"]["archive_bytes"] > config.resources.disk_bytes:
        raise TaskBoundaryError("deployment_archive_space_insufficient")
    # The id is derived before adding itself; its entire final payload has a separate digest.
    identity = delivery_digest({"project": context.project_id, "binding": binding_id, **request.model_dump(mode="json"),
        "manifest": release.digest, "configuration": delivery_digest(config), "executor": target.model_dump(mode="json"),
        "policy": context.authorization.envelope.policy_revision,
        "authorization": context.authorization.envelope.permission_revision})
    plan = DeploymentPlan(plan_id="plan-" + identity[7:], project_id=context.project_id,
        release_id=request.release_id, manifest_digest=release.digest, variant_digest=release.value.variant_digest,
        binding=binding, executor_instance=target.executor_instance, generation=target.generation,
        docker_identity_kind=target.docker_identity_kind, ghcr_approval=request.ghcr_approval,
        expected_state=observed.state, expected_state_digest=delivery_digest(observed.state), configuration=config,
        normalized_spec=normalized, steps=steps, step_inputs=inputs, start_before=request.start_before,
        recovery_of=request.recovery_of, compensation="approved_compensation" if request.recovery_of else "stop_and_reconcile",
        max_runtime_seconds=sum(step.max_runtime_seconds for step in steps),
        policy_revision=context.authorization.envelope.policy_revision,
        authorization_revision=context.authorization.envelope.permission_revision)
    return write_object(context, "plan", plan.plan_id, plan)


def deployment_baseline(connection, project_id, row, observed, recovery_of, manifest, config):
    if not recovery_of:
        return check_baseline(connection, project_id, row, observed)
    from modules.delivery.cancel_application import stop_receipt
    from modules.delivery.remote_store import step_results

    if row["active_operation_id"] != recovery_of or row["environment_revision"] != observed.state.environment_revision:
        raise TaskBoundaryError("replan_required")
    original_id = connection.scalar(select(environment_revisions.c.plan_id).where(
        environment_revisions.c.operation_id == recovery_of, environment_revisions.c.binding_id == row["binding_id"],
        environment_revisions.c.environment_revision == row["environment_revision"]))
    plan = read_object(connection, project_id, "plan", original_id)
    original = plan.value
    stopped = stop_receipt(connection, recovery_of)
    # 停止记录始终对应原计划。现场由当前登记的原进程或同一安装重新登记的新进程上报。
    same_executor = observed.executor_instance == original.executor_instance and observed.generation == original.generation
    replacement = observed.executor_instance != original.executor_instance and observed.generation > original.generation
    if (not stopped or stopped.operation_id != recovery_of or stopped.plan_digest != plan.digest
            or stopped.executor_instance != original.executor_instance or stopped.generation != original.generation
            or stopped.control_revision != row["environment_revision"] + 1 or stopped.state != observed.state
            or (observed.binding_id, observed.target_id, observed.installation_id) != (
                original.binding.binding_id, original.binding.target_id, original.binding.installation_id)
            or not (same_executor or replacement) or original.configuration != config
            or manifest.release_id not in (original.release_id, original.expected_state.release_id)):
        raise TaskBoundaryError("deployment_recovery_unconfirmed")
    if not original.recovery_of:
        required = "database_migrate" if "database_migrate" in original.step_inputs else "runtime_input_check"
        result = step_results(connection, recovery_of).get(required)
        if result is None or result.status != "succeeded":
            raise TaskBoundaryError("deployment_recovery_migration_unconfirmed" if required == "database_migrate"
                else "deployment_recovery_unconfirmed")
    current = read_object(connection, project_id, "release", original.release_id).value
    chain = _release_migrations(current)
    if chain != _release_migrations(manifest):
        raise TaskBoundaryError("deployment_recovery_incompatible")
    if not chain:
        return ()
    role = manifest.definition.delivery.database.service if manifest.definition.delivery else "postgres"
    database = observed.state.services.get(role)
    postgres = next(item for item in manifest.artifacts if item.role == role)
    if (not database or database.state != "running" or database.config_digest != postgres.config_digest
            or database.manifest_digest != postgres.manifest_digest
            or observed.state.database_revision != chain[-1].revision):
        raise TaskBoundaryError("deployment_recovery_incompatible")
    return chain
