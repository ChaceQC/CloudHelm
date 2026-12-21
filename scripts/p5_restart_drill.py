"""第二场联合演练的停机与恢复。调用方保持独立节点和管理通道在线。"""

from datetime import datetime, timedelta
import json

from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.migration_chain import REFERENCE_HEAD
from scripts.p5_incident_drill import post, session, wait_until


def get(client, path):
    response = client.get(path)
    data = response.json()
    assert response.status_code == 200, (path, response.status_code, data.get("code"))
    return data


def evidence(client, environment, state):
    # 探测随现场上报，服务指标每 30 秒才采一次。取得本次状态和失败样本后再继续。
    def sampled():
        window = get(client, environment + "/evidence/backend/10/0")
        points = [point for point in window["metrics"] if point["samples"]]
        backend = [point for point in points if point["source"] == "backend"]
        probes = [point for point in points if point["source"] == "internal_http"]
        if backend and backend[-1]["state"] == state and any(point["failures"] for point in probes):
            return window, backend, probes

    window, backend, probes = wait_until(sampled, f"查到后端 {state} 和机内探测失败记录", 60)
    changes = [(row["at"], row["message"]) for row in window["logs"] if row["message"] in ("STARTUP", "SHUTDOWN")]
    print("后端证据", window["until"], "日志行数", len(window["logs"]), "日志缺口", window["log_gap"],
          "截断", window["truncated"], "启停", changes, "指标", backend, "机内探测", probes, flush=True)


def diagnose(client, url, environment, before):
    claim = post(client, url + "/actions", {"action": "claim"})
    detail = get(client, url)
    item = detail["incident"]
    assert item["status"] == "investigating" and item["owner_id"] == "owner"
    assert detail["deployment_id"] == before["deployment_id"] and not detail["active_operation_id"]
    assert not detail["samples"][-1]["result"]["passed"] and detail["drift"]["kind"] == "matched"
    print("故障", item["incident_id"], "首次失败", item["first_failed_at"], "发现", item["opened_at"],
          "受托认领", item["updated_at"], claim["command_id"], flush=True)
    evidence(client, environment, "stopped")
    investigation = get(client, url + "/investigation")
    report = investigation["report"]
    print("预设诊断", report, flush=True)
    assert investigation["task_id"] is None and investigation["run_id"] is None
    assert report["release_id"] == before["release_id"] and report["recommendation"] == "request_restart"
    assert all(report[key] for key in ("evidence", "inferences", "unknowns", "suggestions"))
    return item


def restart(client, url, item, before, live):
    path = url + "/restarts"
    pending = post(client, path, {"incident_revision": item["revision"]})
    plan, operation = pending["plan"], pending["operation_id"]
    assert pending["status"] == "pending" and pending["plan_digest"] == delivery_digest(plan)
    assert plan["binding"] == live["value"] and plan["environment_revision"] == live["environment_revision"]
    assert plan["deployment_id"] == before["deployment_id"] and plan["release_id"] == before["release_id"]
    assert plan["config_revision_id"] == live["observation"]["state"]["config_revision_id"]
    assert plan["service"] == "backend" and plan["backend_state"] == "stopped"
    assert plan["database_revision"] == REFERENCE_HEAD
    backend = before["services"]["backend"]
    assert plan["loaded_image_id"] == backend["image"]
    print("重启申请", pending["created_at"], operation, pending["command_id"], plan["observation_id"],
          plan["binding"]["binding_id"], plan["environment_revision"], plan["config_revision_id"],
          pending["plan_digest"], plan["impact"], flush=True)
    original = path + "/" + operation
    approved = post(client, original + "/approve", {"plan_digest": pending["plan_digest"]})
    assert approved["status"] == "approved" and approved["approved_by"] == "owner"
    print("受托批准", approved["approved_at"], approved["approval_command_id"], flush=True)

    def confirmed():
        row = get(client, original)
        if row["status"] in ("approved", "issued", "unknown"):
            return
        assert row["status"] == "succeeded", row["status"]
        return row

    saved = wait_until(confirmed, "按原操作号查到重启结果")
    result = saved["result"]
    assert result["operation_id"] == operation and result["plan_digest"] == pending["plan_digest"]
    assert result["grant_id"] and result["grant_id"] == saved["grant_id"]
    assert result["container_digest"] == delivery_digest(backend["id"])
    assert result["loaded_image_id"] == backend["image"]
    assert result["before_digest"] == delivery_digest(backend["started_at"])
    assert result["before_digest"] != result["after_digest"]
    assert get(client, path)["items"] == [saved]
    print("原镜像重启", operation, result["grant_id"], result["observed_at"], result["loaded_image_id"], flush=True)
    return result


def recover(client, node, url, environment, live, before, result):
    def progress(status):
        detail = get(client, url)
        if detail["incident"]["status"] == status:
            return detail

    assert get(client, url)["incident"]["status"] == "investigating"
    first = wait_until(lambda: progress("observing"), "开始观察")
    assert first["recovery"]
    resolved = wait_until(lambda: progress("resolved"), "持续恢复")
    assert not resolved["recovery"] and resolved["drift"]["kind"] == "matched"
    for sample in reversed(resolved["samples"]):
        print("机内采样", sample["sequence"], sample["observed_at"], sample["result"], flush=True)
    latest, previous = resolved["samples"][:2]
    assert latest["result"]["passed"] and previous["result"]["passed"]
    assert latest["sequence"] == previous["sequence"] + 1
    elapsed = datetime.fromisoformat(latest["observed_at"]) - datetime.fromisoformat(previous["observed_at"])
    assert elapsed >= timedelta(seconds=60)
    evidence(client, environment, "running")
    current = get(client, environment)
    assert current["observation_status"] == "current"
    assert current["observation"]["state"] == live["observation"]["state"]
    after = node.run("p5-verify-restart")
    assert after["operation_id"] == result["operation_id"] and len(after["docker_restart_calls"]) == 1
    assert after["database_revision"] == before["database_revision"]
    for role in ("postgres", "frontend"):
        assert after["services"][role] == before["services"][role]
    backend = after["services"]["backend"]
    assert result["after_digest"] == delivery_digest(backend["started_at"])
    print("首次 Docker 重启响应已丢弃，实际重启一次。数据库与前端的容器、镜像和启动时间未变。", flush=True)
    close = post(client, url + "/actions", {"action": "close"})
    closed = get(client, url)["incident"]
    assert closed["status"] == "closed"
    print("故障", closed["incident_id"], "业务恢复", closed["resolved_at"],
          "关闭", closed["closed_at"], close["command_id"], flush=True)


def exercise_restart(task, node, binding, note_id):
    project = f"/api/projects/{binding.project_id}"
    environment = project + "/environments/" + binding.binding_id
    delivery = DeliveryApplication(task.pools.normal, task.pools.control, enqueue_deployment=None)
    with session(task, "delivery", "evidence", "investigation", "restart", delivery=delivery) as client:
        settings = dict(source="internal_http", check="note_id", note_id=note_id, interval_seconds=60,
                        timeout_seconds=3, failure_threshold=1, recovery_seconds=60)
        policy = post(client, environment + "/probes", settings)

        def sample():
            view = get(client, environment + "/probes")
            entry = next(e for e in view["entries"] if e["source"] == "internal_http")
            if entry["latest"]:
                assert entry["coverage"] == "current" and view["drift"]["kind"] == "matched"
                return entry["latest"]

        initial = wait_until(sample, "机内首轮采样")
        assert initial["policy_id"] == policy["policy_id"] and initial["result"]["passed"]
        print("便签", note_id, "策略", policy["policy_id"], initial["observed_at"], initial["result"], flush=True)
        live = get(client, environment)
        assert live["observation_status"] == "current" and not live["active_operation_id"]
        state = live["observation"]["state"]
        assert state["database_revision"] == REFERENCE_HEAD and state["release_id"]
        deployment_id = state["services"]["backend"]["operation_id"]
        history = project + "/deployment-operations/" + deployment_id
        deployment = get(client, history)
        assert deployment["status"] == "succeeded"
        target = dict(binding=binding.model_dump(mode="json"), task_id=task.task_id, deployment_id=deployment_id)
        before = node.run("p5-stop-backend", data=json.dumps(target).encode("utf-8"))
        assert before["status"] == "backend_stopped" and before["release_id"] == state["release_id"]

        def incident():
            items = get(client, project + "/incidents")["items"]
            return [i for i in items if i["policy_id"] == policy["policy_id"] and i["source"] == "internal_http"]

        opened, = wait_until(incident, "发现机内读取故障")
        url = project + "/incidents/" + opened["incident_id"]
        item = diagnose(client, url, environment, before)
        result = restart(client, url, item, before, live)
        recover(client, node, url, environment, live, before, result)
        original = get(client, history)
        assert original["status"] == "succeeded" and original["step_progress"] == deployment["step_progress"]
        return item["incident_id"]
