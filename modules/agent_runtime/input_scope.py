"""任务改需求后，核对原开发会话是否仍能按原分工继续。"""

from sqlalchemy import select

from modules.common.errors import TaskBoundaryError
from modules.tasks.records import contract_digest
from modules.tasks.tables import work_items
from modules.agent_runtime.work_item_run import WorkItemRunInputs, read_work_item_run_inputs
from packages.contracts.agent.runtime import RuntimeStartRequest


def continued_work_item(connection, task, request: RuntimeStartRequest, *, item=None):
    """轮询只核对连续保留的分工，真正使用新输入时再查登记记录。"""
    incoming, context = request.runtime_input, request.context
    spec = context.work_item_spec
    assignment = getattr(spec, "assignment", None)
    if (request.policy.role != "developer" or spec is None or assignment is None
            or task["control_revision"] != incoming.expected_task_control_revision):
        raise TaskBoundaryError("input_validity_revision_conflict")
    if item is None:
        item = connection.execute(select(work_items).where(
            work_items.c.task_id == incoming.task_id, work_items.c.work_item_id == context.work_item_id,
        )).mappings().one_or_none()
    # 工作区操作也会推进工作项版本，不能仅凭版本号认定分工已经变化。
    if (item is None or item["declaration_id"] != task["declaration_id"]
            or item["state"] not in {"ready", "running", "submitted"}
            or item["owner_session_id"] != incoming.session_id):
        raise TaskBoundaryError("agent_work_item_not_current")
    requirements = item["run_requirements_json"]
    first = requirements.get("continued_from")
    if (first is None or not first <= incoming.expected_input_validity_revision < task["input_validity_revision"]
            or requirements.get("continued_through") != task["input_validity_revision"]
            or requirements.get("assignment") != spec.assignment.model_dump(mode="json")):
        raise TaskBoundaryError("input_validity_revision_conflict")
    return item


def request_for_current_input(
    connection, task, request: RuntimeStartRequest, *, item=None, inputs: WorkItemRunInputs | None = None,
) -> RuntimeStartRequest:
    """调用方核对权限和任务状态。只替换本次调用的输入，保留 Run 的原始登记内容。"""
    incoming, context = request.runtime_input, request.context
    revision = task["input_validity_revision"]
    if incoming.expected_input_validity_revision == revision:
        return request
    item = continued_work_item(connection, task, request, item=item)
    if inputs is None:
        inputs = read_work_item_run_inputs(connection, task, item)
    if inputs.declaration.source_ref != context.source_ref:
        raise TaskBoundaryError("agent_context_input_mismatch")
    spec = context.work_item_spec.model_copy(update={
        "acceptance_method_ref": inputs.acceptance.method_ref,
        "required_check_ids": inputs.acceptance.required_check_ids,
    })
    context = context.model_copy(update={
        "input_set_ref": inputs.input_set_ref, "requirement_ref": inputs.declaration.requirement_ref,
        "acceptance_assets_ref": inputs.declaration.acceptance_assets_ref, "work_item_spec": spec,
    })
    incoming = incoming.model_copy(update={
        "expected_input_validity_revision": revision, "input_set": inputs.input_set_ref,
        "context_package": incoming.context_package.model_copy(update={"digest": contract_digest(context)}),
    })
    return RuntimeStartRequest(runtime_input=incoming, context=context, policy=request.policy)
