"""还原库只提供对照值。任务取自停写后的原库，服务和数据库版本由目标机重新查询。"""

from pydantic import StrictBool
from sqlalchemy import select

from database.commands import commands
from modules.agent_runtime.model_config_tables import model_config_commands
from modules.collaboration.tables import task_completion_reports, tasks
from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.delivery.emergency_store import maintenance_pending
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.target_facts import latest_observation
from modules.execution.tables import resource_pools, resource_runners
from modules.identity.tables import project_policies, users
from modules.integration.actions_tables import github_actions_operations
from modules.integration.merge_tables import merge_queue
from modules.sync.tables import event_log
from modules.workflow.tables import workflow_bindings
from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.task_control_contracts import TaskState
from packages.contracts.p1.delivery_records import EnvironmentBinding, EnvironmentState
from packages.contracts.p1.resource_protocol import canonical_digest


class TaskHead(Contract):
    task_id: Identifier
    project_id: Identifier
    state: TaskState
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    operation_set_revision: Revision
    ordinary_progress_closed: StrictBool
    completion_report_id: Identifier | None
    report_digest: Digest | None


class TaskInventory(Contract):
    installation_id: Identifier
    tasks: dict[Identifier, TaskHead]
    operations: dict[Identifier, Digest]


class TargetRequest(Contract):
    hub_incarnation: Identifier
    installation_id: Identifier
    bindings: tuple[EnvironmentBinding, ...]


class TargetInventory(Contract):
    request_digest: Digest
    installation_id: Identifier
    target_id: Identifier
    generation: Revision
    maintenance: StrictBool
    pending_maintenance: dict[Identifier, Digest | None]
    pending_operations: tuple[Identifier, ...]
    unexpected_bindings: tuple[Identifier, ...]
    states: dict[Identifier, EnvironmentState]


def task_inventory(connection, installation_id, *, handback=None):
    task, report = tasks.c, task_completion_reports.c
    statement = select(
        task.task_id, task.project_id, task.state, task.version, task.control_revision,
        task.input_validity_revision, task.operation_set_revision, task.ordinary_progress_closed,
        task.completion_report_id, report.report_digest,
    ).select_from(tasks.outerjoin(task_completion_reports, task.task_id == report.task_id))
    heads = {row.task_id: TaskHead(**row) for row in connection.execute(statement).mappings()}
    # 合入和执行结果可能先于任务版本变化。只比对业务标识与摘要，不导出请求正文。
    cmd, event, flow, merge = commands.c, event_log.c, workflow_bindings.c, merge_queue.c
    user, policy, model = users.c, project_policies.c, model_config_commands.c
    target, pool, runner = delivery_targets.c, resource_pools.c, resource_runners.c
    actions = github_actions_operations.c
    scopes = {
        # 离线管理员可停用账号或登记节点，这些变化不会出现在任务事件里。
        "users": select(user.user_id, user.status, user.revision).order_by(user.user_id),
        "policies": select(policy.project_id, policy.policy_revision, policy.authorization_revision)
            .order_by(policy.project_id),
        "model_configs": select(model.command_id, model.request_digest, model.status_code).order_by(model.command_id),
        "targets": select(target.project_id, target.target_id, target.installation_id, target.digest)
            .order_by(target.project_id, target.target_id),
        "pools": select(pool.host_resource_pool_id, pool.registration_json).order_by(pool.host_resource_pool_id),
        "runners": select(runner.executor_instance_id, runner.registration_json).order_by(runner.executor_instance_id),
        "commands": select(cmd.command_id, cmd.request_digest, cmd.status_code).order_by(cmd.command_id),
        "events": select(event.event_id, event.command_id, event.event_type, event.aggregate_id,
                         event.aggregate_version).order_by(event.event_id),
        "workflows": select(flow.workflow_id, flow.command_id, flow.business_id, flow.request_digest)
            .order_by(flow.workflow_id),
        "merges": select(merge.entry_id, merge.task_id, merge.state, merge.record_json).order_by(merge.entry_id),
        "github_actions": select(actions.operation_id, actions.active_target, actions.record_json)
            .order_by(actions.operation_id),
    }
    if handback:
        # 原库停写后，只有本轮重新交还的命令与事件不在原清单内。其他行仍逐组比对。
        scopes["commands"] = scopes["commands"].where(cmd.command_id != handback["command_id"])
        scopes["events"] = scopes["events"].where(event.event_id.not_in(handback["event_ids"]))
    operations = {name: canonical_digest({"rows": [list(row) for row in connection.execute(query)]})
                  for name, query in scopes.items()}
    return TaskInventory(installation_id=installation_id, tasks=heads, operations=operations)


def compare_tasks(connection, report, current):
    restored = task_inventory(connection, report["installation_id"], handback=report.get("confirmed_handback"))
    report["task_count"] = len(restored.tasks)
    if current is None:
        report["blockers"]["task_inventory_missing"] = True
        return
    if current.installation_id != report["installation_id"]:
        report["blockers"]["task_installation_mismatch"] = True
        return
    report["task_inventory_digest"] = canonical_digest(current.model_dump(mode="json"))
    differences = sorted(name for name in restored.operations.keys() | current.operations.keys()
                         if restored.operations.get(name) != current.operations.get(name))
    if differences:
        report["blockers"]["changed_operations"] = differences
    changed = []
    for task_id in sorted(restored.tasks.keys() | current.tasks.keys()):
        old, new = restored.tasks.get(task_id), current.tasks.get(task_id)
        if old != new:
            changed.append({"task_id": task_id, "backup_state": old and old.state,
                            "current_state": new and new.state,
                            "current_completion_report_id": new and new.completion_report_id})
    if changed:
        report["blockers"]["changed_tasks"] = changed


def compare_targets(connection, report, inventories):
    requests = {row["installation_id"]: {"hub_incarnation": report["hub_incarnation"],
                "installation_id": row["installation_id"], "bindings": []} for row in report["remote_targets"]}
    rows = connection.execute(select(environment_bindings).order_by(environment_bindings.c.binding_id))
    by_binding = {}
    for row in rows:
        binding = EnvironmentBinding.model_validate(row.value_json)
        requests[binding.installation_id]["bindings"].append(row.value_json)
        by_binding[binding.binding_id] = (binding, row.environment_revision)
    report["target_requests"] = requests
    actual = {item.installation_id: item for item in inventories}
    if len(actual) != len(inventories) or actual.keys() != requests.keys():
        report["blockers"]["target_inventory_scope"] = sorted(requests)
        return
    report["target_inventory_digests"] = {key: delivery_digest(item) for key, item in actual.items()}
    blockers = report["blockers"]
    for row in report["remote_targets"]:
        item = actual[row["installation_id"]]
        request = requests[item.installation_id]
        if (item.request_digest != canonical_digest(request) or item.target_id != row["target_id"]
                or item.generation != row["generation"]
                or item.states.keys() != {binding["binding_id"] for binding in request["bindings"]}):
            blockers.setdefault("target_inventory_mismatch", []).append(item.installation_id)
        if item.pending_maintenance:
            report.setdefault("pending_maintenance", {})[item.installation_id] = item.pending_maintenance
        elif connection.scalar(select(maintenance_pending(item.installation_id))):
            # 本机已经解锁但 Hub 没收到确认时，不能凭一份空闲盘点恢复部署。
            blockers.setdefault("handback_unconfirmed", []).append(item.installation_id)
        if item.maintenance or item.pending_maintenance or item.pending_operations or item.unexpected_bindings:
            blockers.setdefault("target_unresolved", {})[item.installation_id] = {
                "maintenance": item.maintenance, "operations": list(item.pending_operations),
                "unexpected_bindings": list(item.unexpected_bindings),
            }
    if "target_inventory_mismatch" in blockers:
        return
    for binding_id, (binding, revision) in by_binding.items():
        observation = latest_observation(connection, binding)
        live = actual[binding.installation_id].states[binding_id]
        # 尚未部署的新环境可能没有观测记录，仍须在现场确认空环境。
        old = observation.state if observation else EnvironmentState(environment_revision=0)
        if (live != old or live.environment_revision != revision or live.unregistered_resources
                or observation and not observation.reconciled):
            blockers.setdefault("changed_environments", []).append({
                "binding_id": binding_id, "backup_revision": revision, "current_revision": live.environment_revision,
                "backup_database_revision": old.database_revision, "current_database_revision": live.database_revision,
                "backup_release": old.release_id, "current_release": live.release_id,
            })
