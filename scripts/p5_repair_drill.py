"""在独立节点部署 A，保留未发布的主线 B，只上线维护分支的搜索修复 C。"""

from datetime import UTC, datetime, timedelta
import os
from uuid import uuid4

from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.integration.git_merge import MergeGitStore
from modules.integration.product_checks import query_checks
from packages.contracts.p1.migration_chain import REFERENCE_HEAD
from packages.contracts.p1.repair import IncidentRepair
from scripts.p4_integrated import approve_observed
from scripts.p4_node_hub import installation, wait_deployment, wait_observation
from scripts.p4_node_ssh import tunnel
from scripts.p4_release import accept_items, complete_task, release, review, verify
from scripts.p5_budget_drill import exercise_budget
from scripts.p5_desktop import wait_for_desktop
from scripts.p5_incident_drill import post, session, wait_until
from scripts.p5_repair_inputs import prepare_repair
from scripts.p5_restart_drill import exercise_restart, get
from scripts.p5_search_node import check, seed


def deploy_search(delivery, actor, binding, config, release):
    operation = approve_observed(delivery, actor, binding, config, release.release_id)
    deployment = wait_deployment(delivery, actor, binding, operation)
    # 最后一步的结果先到。等节点记下成功状态并再次核对回环入口，才能用新现场检查 A 或 C。
    finished = deployment.step_progress[-1].observed_at

    def observed():
        view = delivery.deployment_by_operation(actor, binding.project_id, operation)
        if view.observation_status == "current" and view.observed_at > finished:
            return view

    view = wait_until(observed, f"收到部署 {operation} 完成后的节点上报", 60)
    state = view.observed_state
    print("节点现场", view.observed_at, state.environment_revision, state.release_id, state.database_revision, flush=True)
    assert state.environment_revision == deployment.execution_revision
    assert state.release_id == release.release_id and state.config_revision_id == config.config_revision_id
    assert state.database_revision == REFERENCE_HEAD
    assert all(state.services[role].operation_id == operation for role in ("frontend", "backend"))
    return operation


def search_failure(client, binding, ids, deployed, operation):
    project = f"/api/projects/{binding.project_id}"
    policy = post(client, project + f"/environments/{binding.binding_id}/probes", dict(
        source="internal_http", check="search_ids", expected_ids=ids, interval_seconds=60,
        timeout_seconds=3, failure_threshold=1, recovery_seconds=60))
    print("搜索探测", policy["created_at"], policy["policy_id"], "预期便签", ids, flush=True)

    def opened():
        items = get(client, project + "/incidents")["items"]
        return [item for item in items if item["policy_id"] == policy["policy_id"]]

    incident, = wait_until(opened, "发现搜索故障")
    assert incident["source"] == "internal_http" and incident["reason"] == "assertion_failed"
    url = project + "/incidents/" + incident["incident_id"]
    claimed = post(client, url + "/actions", {"action": "claim"})
    detail = get(client, url)
    item = detail["incident"]
    assert item["owner_id"] == "owner" and item["status"] == "investigating"
    assert detail["deployment_id"] == operation and detail["drift"]["kind"] == "matched"
    sample = detail["samples"][-1]
    result = sample["result"]
    assert result["status_code"] == 200 and not result["passed"] and result["reason"] == "assertion_failed"
    print("搜索故障", item["incident_id"], "首次失败", item["first_failed_at"], result,
          "发现", item["opened_at"], "受托认领", item["updated_at"], claimed["command_id"], flush=True)
    report = get(client, url + "/investigation")["report"]
    assert report["release_id"] == deployed.release_id and report["recommendation"] == "request_repair"
    assert all(report[key] for key in ("evidence", "inferences", "unknowns", "suggestions"))
    print("搜索故障预设诊断", report, flush=True)
    return url


def verify_and_review(task, inputs, client, url, previous, grant=None):
    # 在正式验收提交后、等结果前，按任务查实际的构建占用。
    path = url + "/priority"
    occupant = None

    def during_build(run):
        nonlocal occupant

        def reserved():
            overview = get(client, path)
            if overview["occupants"]:
                return overview
            current = query_checks(task, task.actor, task.task_id, run.subject_id).run
            assert current.state in ("running", "queued"), current.reason_code

        overview = wait_until(reserved, "查到构建占用")
        occupant, = overview["occupants"]
        assert occupant["task_id"] == task.task_id and occupant["option"] == "request_stop"
        assert overview["queue_head_task_id"] == task.task_id and not overview["waiting_for_review"]
        print("构建占用", occupant, "调度", overview["last_decision"], flush=True)

    entry, ids, status, view = verify(task, inputs, during_build)
    assert occupant["operation_id"] == status.build_operation_id
    pending = get(client, path)
    assert pending["queue_head_task_id"] == task.task_id and pending["waiting_for_review"]
    assert not pending["occupants"]
    if grant:
        assert pending["approval"] == grant and pending["active"] and pending["last_decision"] == "emergency"
        assert occupant["expires_at"] == grant["expires_at"]
    print("队首等待审查", datetime.now(UTC), pending, flush=True)
    review(task, entry, ids, view, previous)
    return ids, status, view


def request_repair(task, client, url, deployed, operation, config):
    source = get(client, url + "/repair-source")
    assert source["release_id"] == deployed.release_id and source["source_commit"] == deployed.source_commit
    assert source["build_operation_id"] == deployed.build_operation_id and source["original_task_id"] == task.task_id
    assert source["config_revision_id"] == config.config_revision_id
    assert source["database_revision"] == task.version.database_revision
    assert source["repository_id"] == task.source.source_id
    for artifact in deployed.artifacts:
        service = source["services"][artifact.role]
        assert service["operation_id"] == operation and service["loaded_image_id"] == artifact.config_digest
    print("线上仍为 A", source["observed_at"], source["observation_id"], source["release_id"],
          source["source_commit"], source["config_revision_id"], source["database_revision"], flush=True)

    path = url + "/repair"
    body = dict(observation_id=source["observation_id"],
                acceptance_criteria="搜索“周报”时按编号升序返回《周报草稿》和正文含周报的《会议记录》，保留便签读写和线上页面标题。")
    headers = {"Idempotency-Key": uuid4().hex}
    created = client.post(path, json=body, headers=headers)
    assert created.status_code == 201, created.json().get("code")
    replay = client.post(path, json=body, headers=headers)
    assert replay.status_code == 201 and replay.json() == created.json()
    assert post(client, path, body) == get(client, path) == created.json()
    repair = IncidentRepair.model_validate(created.json())
    assert repair.source.source_commit == deployed.source_commit and repair.source.release_id == deployed.release_id
    assert repair.maintenance_branch != task.source.target_branch
    assert repair.acceptance_criteria == body["acceptance_criteria"]
    print("修复申请重复提交只创建一个任务", repair.created_at, repair.command_id, repair.task_id,
          repair.maintenance_branch, repair.source.observation_id, flush=True)
    return repair


def build_repair(task, main, main_inputs, client, url, deployed, operation, config):
    ids, _, view = verify_and_review(main, main_inputs, client, url, deployed.source_commit)
    accept_items(main, ids, view)
    head = complete_task(main).basis.integrated_source_ref
    assert head == view.report.source_ref and head.revision != deployed.source_commit
    print("主线 B 已合入，未发布", datetime.now(UTC), main.task_id, head.revision, flush=True)

    repair = request_repair(task, client, url, deployed, operation, config)
    current = exercise_budget(task, client, url, repair)
    grant = post(client, url + "/priority", dict(task_id=repair.task_id, minutes=30,
                 reason="受托演练。线上搜索遗漏正文匹配的便签，优先构建修复版本。"))
    assert grant["approved_by"] == "owner" and grant["task_id"] == repair.task_id
    print("受托批准紧急优先级", grant["approved_at"], grant["command_id"], "到期", grant["expires_at"], flush=True)
    inputs = prepare_repair(current, task.agents)
    ids, status, view = verify_and_review(current, inputs, client, url, deployed.source_commit, grant)
    fixed = release(current, status, view)
    assert fixed.node_runner_id == deployed.node_runner_id
    assert fixed.source_commit not in (head.revision, deployed.source_commit)
    accept_items(current, ids, view)
    assert complete_task(current).basis.integrated_source_ref == view.report.source_ref
    with main.eng.registry.admit(0) as store, main.eng._git(store, main.project_id, main.task_id) as git:
        assert MergeGitStore(git).current_tip(main.source) == head.revision
    progress = get(client, url + "/repair-progress")
    assert progress["repair_task_id"] == current.task_id and progress["repair_state"] == "completed"
    assert progress["maintenance_branch"] == repair.maintenance_branch
    assert progress["integrated_commit"] == fixed.source_commit
    assert progress["status"] == "investigating" and progress["deployed_release_id"] is None
    assert progress["backmerge_state"] == "draft" and progress["backmerge_queue_state"] is None
    backmerge = task.app.query(task.actor, progress["backmerge_task_id"])
    assert backmerge.declaration.source_ref.revision == head.revision
    print("主线保留 B", head.revision, "修复 C 和回合并草稿", datetime.now(UTC), progress, flush=True)
    return fixed


def recover_search(client, url, fixed, operation):
    def status(expected):
        detail = get(client, url)
        if detail["incident"]["status"] == expected:
            return detail

    first = wait_until(lambda: status("observing"), "搜索开始恢复观察")
    assert first["recovery"] and first["drift"]["kind"] == "matched"
    resolved = wait_until(lambda: status("resolved"), "搜索持续恢复")
    assert not resolved["recovery"]
    latest, previous = resolved["samples"][:2]
    assert latest["result"]["passed"] and previous["result"]["passed"]
    elapsed = datetime.fromisoformat(latest["observed_at"]) - datetime.fromisoformat(previous["observed_at"])
    assert elapsed >= timedelta(seconds=60)
    for sample in reversed(resolved["samples"]):
        print("搜索探测", sample["sequence"], sample["observed_at"], sample["result"], flush=True)
    source = get(client, url + "/repair-source")
    assert source["release_id"] == fixed.release_id and source["source_commit"] == fixed.source_commit
    assert source["original_task_id"] == fixed.task_id and source["build_operation_id"] == fixed.build_operation_id
    assert all(source["services"][role]["operation_id"] == operation for role in ("frontend", "backend"))
    closed = post(client, url + "/actions", {"action": "close"})
    item = get(client, url)["incident"]
    progress = get(client, url + "/repair-progress")
    assert item["status"] == progress["status"] == "closed" and item["resolved_at"] == progress["resolved_at"]
    assert progress["deployed_release_id"] == fixed.release_id and progress["deployment_id"] == operation
    assert progress["deployed_at"] and progress["backmerge_state"] == "draft"
    print("故障", item["incident_id"], "业务恢复", item["resolved_at"], "受托关闭", item["closed_at"],
          closed["command_id"], "上线与回合并进度", progress, flush=True)
    return item["incident_id"]


def exercise_repairs(root, address, tasks, main_inputs, delivery, deployed, tools, archives):
    task, main = tasks
    actor = task.actor
    with installation(root, address, actor, delivery, task.maintenance_engine, deployed,
                      tools=tools, artifacts=archives) as installed:
        node, binding, config, _ = installed
        with tunnel(address[0], node.port):
            wait_observation(delivery, actor, binding)
            operation = deploy_search(delivery, actor, binding, config, deployed)
            ids = seed(node)
            print("已部署搜索版本 A", datetime.now(UTC), binding.binding_id, deployed.release_id, deployed.source_commit,
                  operation, "便签", ids, flush=True)
            incident_ids = []
            if os.environ.get("P5_SKIP_RESTART") == "1":
                print("本轮只复跑搜索修复，未执行后端重启", flush=True)
            else:
                incident_ids.append(exercise_restart(task, node, binding, ids[0]))

            agents = TaskAgentApplication(task.pools.normal, task.pools.control, task.client,
                                          engineering_registration=task.eng.registry.registration)
            with session(task, "investigation", "repair", "backmerge", "budget", "priority", agents=agents) as client:
                url = search_failure(client, binding, ids, deployed, operation)
                fixed = build_repair(task, main, main_inputs, client, url, deployed, operation, config)
                releases = delivery.list_releases(actor, binding.project_id).items
                assert [entry.value for entry in releases] == [fixed, deployed]
                operation = deploy_search(delivery, actor, binding, config, fixed)
                check(node, ids)
                print("线上搜索修复已核对", datetime.now(UTC), fixed.release_id, fixed.source_commit, operation, flush=True)
                incident_ids.append(recover_search(client, url, fixed, operation))
            wait_for_desktop(task, binding, incident_ids)
