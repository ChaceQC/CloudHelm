"""通过 DBOS 查询接口核对运行版本和队列，不加载工作流参数、输出或错误。"""

from dbos import DBOSClient
from sqlalchemy import select
from sqlalchemy.engine import Connection

from modules.workflow.tables import workflow_bindings
from modules.workflow.version import (
    APPLICATION_NAME, APPLICATION_VERSION, AUTOPILOT_WORKFLOW, WORKFLOW_QUEUES,
)


EXTERNAL_PROBE_WORKFLOW = "operations.external_probe.v1"
EXTERNAL_PROBE_BATCH_WORKFLOW = "operations.external_probe_batch.v1"
NOTIFICATIONS_WORKFLOW = "operations.notifications.v1"
DATA_RETENTION_WORKFLOW = "operations.data_retention.v1"
MODEL_PROBE_WORKFLOW = "agent_runtime.model_probe.v1"
PUSH_RECONCILIATION_WORKFLOW = "repositories.reconcile_push.v1"
MODEL_PROBE_QUEUE = "model_probe"
EXTERNAL_PROBE_QUEUE = "external_probes"
NOTIFICATIONS_QUEUE = "notifications"
UNBOUND_EPHEMERAL_WORKFLOWS = {
    MODEL_PROBE_WORKFLOW: MODEL_PROBE_QUEUE,
    EXTERNAL_PROBE_BATCH_WORKFLOW: EXTERNAL_PROBE_QUEUE,
}
MAINTENANCE_SCHEDULES = {
    "cloudhelm-preview-maintenance-v1": ("workspaces.preview.maintenance.v1", "maintenance", "* * * * *"),
    "cloudhelm-reply-timeouts-v1": ("agent_runtime.reply_timeouts.v1", "maintenance", "* * * * *"),
    "cloudhelm-external-probe-v1": (EXTERNAL_PROBE_WORKFLOW, EXTERNAL_PROBE_QUEUE, "*/5 * * * * *"),
    "cloudhelm-notifications-v1": (NOTIFICATIONS_WORKFLOW, NOTIFICATIONS_QUEUE, "*/15 * * * * *"),
    "cloudhelm-push-reconciliation-v1": (PUSH_RECONCILIATION_WORKFLOW, "engineering", "* * * * *"),
    "cloudhelm-data-retention-v1": (DATA_RETENTION_WORKFLOW, "maintenance", "*/15 * * * *"),
}


def workflow_inventory(connection: Connection, client: DBOSClient, installation_id: str) -> dict:
    versions = client.list_application_versions()
    issues = []
    if versions and versions[0]["version_name"] != APPLICATION_VERSION:
        issues.append("dbos_latest_version_incompatible")
    for schedule in client.list_schedules(application_name=[]):
        if (schedule["application_name"] != APPLICATION_NAME or schedule["status"] != "ACTIVE"
                or MAINTENANCE_SCHEDULES.get(schedule["schedule_name"]) != (
                    schedule["workflow_name"], schedule["queue_name"], schedule["schedule"],
                )
                or schedule["automatic_backfill"]):
            issues.append("dbos_schedule_incompatible")

    # DBOS 3.2 中空应用列表表示查询整个库，不能遗漏旧应用名或未登记所属应用的工作流。
    pending = client.list_workflows(status=["ENQUEUED", "DELAYED", "PENDING"], application_name=[],
                                    load_input=False, load_output=False)
    bindings = {row.workflow_id: row for row in connection.execute(select(workflow_bindings).where(
        workflow_bindings.c.workflow_id.in_([item.workflow_id for item in pending]),
    ))} if pending else {}
    workflows = []
    for item in sorted(pending, key=lambda row: row.workflow_id):
        binding = bindings.get(item.workflow_id)
        compatible = (item.application_name == APPLICATION_NAME and item.app_version == APPLICATION_VERSION
                      and (item.status != "PENDING" or item.executor_id == f"cloudhelm-hub-{installation_id}"))
        if item.schedule_name:
            spec = MAINTENANCE_SCHEDULES.get(item.schedule_name)
            compatible &= (binding is None and spec is not None and (item.name, item.queue_name) == spec[:2])
        elif item.name in UNBOUND_EPHEMERAL_WORKFLOWS:
            compatible &= (binding is None and item.queue_name == UNBOUND_EPHEMERAL_WORKFLOWS[item.name])
        else:
            queue = "models" if item.name == "agent_runtime.advance.v1" else WORKFLOW_QUEUES.get(item.name)
            compatible &= (binding is not None and queue is not None
                           and binding.workflow_name == item.name and binding.queue_name == item.queue_name == queue
                           and (item.name != AUTOPILOT_WORKFLOW or binding.business_kind == "autopilot")
                           and binding.application_name == APPLICATION_NAME
                           and binding.application_version == APPLICATION_VERSION)
        if not compatible:
            issues.append("dbos_pending_workflow_incompatible")
        workflows.append({
            "workflow_id": item.workflow_id, "name": item.name, "state": item.status,
            "version": item.app_version, "queue": item.queue_name, "compatible": compatible,
            "business_id": binding.business_id if binding else None,
            "business_kind": binding.business_kind if binding else None,
        })
    return {"workflows": workflows, "issues": sorted(set(issues))}
