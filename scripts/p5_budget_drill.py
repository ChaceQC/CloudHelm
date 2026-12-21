"""在修复任务上核对普通额度、应急预算和到期后的请求。演练只预留费用，不向模型发请求。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.collaboration.errors import TaskBoundaryError
from packages.contracts.p1.repair import IncidentRepair
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.task_agent import StartTaskAgentRequest
from scripts.p4_release_project import guard
from scripts.p4_sessions_check import reserve_request
from scripts.p5_incident_drill import post, wait_until
from scripts.p5_repair_inputs import start_repair
from scripts.p5_restart_drill import get


def exercise_budget(task, client, url, repair: IncidentRepair):
    current = start_repair(task, repair)
    actor, tid, path = task.actor, repair.task_id, url + "/budgets"
    view = task.app.query(actor, tid)
    budget = view.declaration.budget
    assert budget.amount == "0" and view.state == "active"
    item, = view.work_items
    config = UpsertModelConfigRequest(config_id="p5-budget", display_name="离线核对应急预算", auth_mode="none",
        base_url="https://budget.invalid/v1", default_model_name="offline",
        models=({"model_id": "offline", "pricing": {"basis": "custom", "currency": budget.currency,
                 "short": {"input_rate": "1", "output_rate": "2"}}},))
    status, saved = ModelConfigApplication(task.pools.normal, task.pools.control).upsert_config(
        actor, config, project_id=repair.project_id, idempotency_key="p5-budget-model")
    assert status == 201 and saved.default_config_id == "p4-local", saved.code

    # 协调员读取初始工作项，不会占用开发会话或创建工作区。
    def start(key):
        request = StartTaskAgentRequest(**guard(task.app.query(actor, tid)), role="coordinator",
            work_item_id=item.work_item_id, model_config_id=config.config_id, model_name=config.default_model_name)
        return current.agents.start(actor, tid, request, idempotency_key="p5-budget-" + key)

    def blocked(key, label):
        status, result = start(key)
        assert status == 409 and result.code == "model_budget_exhausted" and result.run_id is None, result.code
        print(label, "新 Run 被拒", result.command_id, result.code, flush=True)

    blocked("ordinary", "修复任务普通额度为 0")
    expires = datetime.now(UTC) + timedelta(seconds=10)
    pending = post(client, path, dict(task_id=tid, amount="1", currency=budget.currency,
        expires_at=expires.isoformat(), reason="受托演练。为线上便签搜索修复核对模型请求额度。"))
    assert pending["status"] == "pending" and pending["remaining_budget"] == "0"
    assert pending["incident_id"] == repair.incident_id and pending["task_id"] == tid
    print("应急预算申请", pending["created_at"], pending["command_id"], pending["budget_id"], tid, flush=True)
    blocked("pending", "应急预算等待审批")
    approved = post(client, path + "/" + pending["budget_id"] + "/decision", {"decision": "approved"})
    assert approved["status"] == "approved" and approved["decided_by"] == "owner"
    assert approved["budget_id"] == pending["budget_id"] and approved["remaining_budget"] == "1"
    assert datetime.fromisoformat(approved["expires_at"]) == expires
    print("受托批准应急预算", approved["decided_at"], approved["decision_command_id"], approved["amount"],
          approved["currency"], "到期", approved["expires_at"], flush=True)
    status, queued = start("approved")
    assert status == 202 and queued.state == "queued", queued.code
    check_reservation(current, client, path, queued, approved)
    blocked("expired", "应急预算已到期")
    return current


def check_reservation(task, client, path, queued, approved):
    # 与 P4 的中断演练共用请求前的登记事务，保留未知费用，不写入模拟用量或账单。
    run_id = queued.run_id
    RuntimeAdmission(task.worker.normal, run_id).begin()
    record = reserve_request(task, run_id)
    active, = get(client, path)["items"]
    assert active["budget_id"] == approved["budget_id"] and active["status"] == "approved"
    reserved = Decimal(active["unknown_reserved_cost"])
    remaining = Decimal(active["remaining_budget"])
    assert remaining > reserved > 0 and remaining + reserved == Decimal(approved["amount"])
    assert active["unknown_request_count"] == 1 and active["effective_budget_cost"] == active["unknown_reserved_cost"]
    assert active["known_calculated_cost"] is None and active["known_billed_cost"] is None
    print("获批后启动 Run", run_id, "请求登记", record, "预留", reserved, "余额", remaining, "未调用模型", flush=True)

    wait_until(lambda: get(client, path)["items"][0]["status"] == "expired", "应急预算到期", seconds=20)
    try:
        reserve_request(task, run_id)
    except TaskBoundaryError as error:
        assert error.code == "model_budget_exhausted", error.code
        runtime = AgentRuntimeApplication(task.worker.normal, task.client)
        result = runtime._finish(run_id, None, error.code)
    else:
        raise AssertionError("预算到期后仍能新增预留")
    assert result["state"] == "failed" and result["turn"]["request_records"] == [record]
    task.client.cancel_workflow(queued.workflow_id)
    expired, = get(client, path)["items"]
    assert expired == {**active, "status": "expired", "remaining_budget": "0"}
    print("到期后同一 Run 的新请求被拒", result["turn"]["reason_code"], "原请求仍待核对", record, reserved,
          expired["currency"], flush=True)
