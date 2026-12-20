"""还原库只提供对照值。任务取自停写后的原库，服务和数据库版本由目标机重新查询。"""

from pydantic import StrictBool
from sqlalchemy import select

from modules.collaboration.tables import task_completion_reports, tasks
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.target_facts import latest_observation
from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p1.delivery_records import EnvironmentBinding, EnvironmentState
from packages.contracts.p1.resource_protocol import canonical_digest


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
    pending_operations: tuple[Identifier, ...]
    unexpected_bindings: tuple[Identifier, ...]
    states: dict[Identifier, EnvironmentState]


def task_heads(connection):
    task, report = tasks.c, task_completion_reports.c
    statement = select(
        task.task_id, task.project_id, task.state, task.version, task.control_revision,
        task.input_validity_revision, task.operation_set_revision, task.ordinary_progress_closed,
        task.completion_report_id, report.report_digest,
    ).select_from(tasks.outerjoin(task_completion_reports, task.task_id == report.task_id))
    return {row["task_id"]: dict(row) for row in connection.execute(statement).mappings()}


def compare_tasks(connection, report, current):
    restored = task_heads(connection)
    report["task_count"] = len(restored)
    if current is None:
        if restored:
            report["blockers"]["task_inventory_missing"] = True
        return
    installation, live = current
    if installation != report["installation_id"]:
        report["blockers"]["task_installation_mismatch"] = True
        return
    report["task_inventory_digest"] = canonical_digest(live)
    changed = []
    for task_id in sorted(restored.keys() | live.keys()):
        old, new = restored.get(task_id), live.get(task_id)
        if old != new:
            changed.append({"task_id": task_id, "backup_state": old and old["state"],
                            "current_state": new and new["state"],
                            "current_completion_report_id": new and new["completion_report_id"]})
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
        if item.maintenance or item.pending_operations or item.unexpected_bindings:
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
