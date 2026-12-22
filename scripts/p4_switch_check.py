"""在临时 Hub 上中断并重启真实 Worker，核对开发版切换前的停写检查。"""

from contextlib import ExitStack, closing
from datetime import UTC, datetime
import json
import signal
import subprocess
import sys
import time
from unittest.mock import patch

from sqlalchemy import select

from database.connection import create_engine_from_settings
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.collaboration.tables import tasks, work_items
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.sync.tables import event_log
from modules.workflow.version import APPLICATION_VERSION
from modules.workspaces.source_import import ReferenceSourceImporter
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_requests import PauseTaskRequest
from scripts.p4_sessions_fixture import PROJECT, ROOT, client_for, guard, isolated_hub, services

WORKER = [sys.executable, "-B", "-m", "services.hub-worker"]


def start_task(hub):
    actor, api, worker = hub.actor, hub.api, hub.worker
    project = ProjectApplication(api.normal).create_project(actor, CreateProjectApiRequest(
        project_id=PROJECT, name="便签"), idempotency_key="project").body.project
    imports = SourceImportApplication(api.normal, api.control)
    accepted = imports.import_reference(actor, PROJECT,
        ImportReferenceSourceRequest(expected_project_revision=project.revision), idempotency_key="import")
    assert accepted.status_code == 202, accepted.body.code
    executor = SourceImportApplication(worker.normal, worker.control)
    with closing(ReferenceSourceImporter(hub.directory / "git", ROOT, executor.resolve_import_operation)) as importer:
        importer.import_reference(accepted.body.operation_id)
        registration = executor.finish_import(accepted.body.operation_id, importer)
    task = ReferenceTaskApplication(api.normal, ROOT, dbos_client=hub.client).create(
        actor, PROJECT, registration,
        expected_project_revision=accepted.body.project_revision, idempotency_key="task",
    )
    assert task.started is not None and task.started.status_code == 202, task.task_result.body.code
    return task.started.body


def check_switch(fixture, expected):
    process = subprocess.run([sys.executable, "-B", "-m", "scripts.p4_recovery", "check-switch"],
        env=fixture.environment_for("migrator"), capture_output=True, encoding="utf-8", timeout=60)
    result = json.loads(process.stdout or process.stderr)
    assert result["status"] == expected and process.returncode == int(expected != "reviewed"), result["status"]
    return result


def run_worker(env, client, workflow_id, *, interrupt):
    with subprocess.Popen(WORKER, env=env, stdout=subprocess.PIPE, encoding="utf-8") as process:
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(process.stdout.read())
                workflow, = client.list_workflows(workflow_ids=[workflow_id], load_input=False, load_output=False)
                if workflow.status == ("PENDING" if interrupt else "SUCCESS"):
                    # 初始工作项就绪时还会入队自动推进工作流，正常停机前等它执行完。
                    if interrupt or not client.list_workflows(
                        status=["PENDING", "ENQUEUED"], limit=1, load_input=False, load_output=False,
                    ):
                        break
                else:
                    assert workflow.status in {"PENDING", "ENQUEUED"}, workflow.status
                time.sleep(0.1)
            else:
                raise AssertionError("等待工作流超时")
            if interrupt:
                process.kill()
                assert process.wait(timeout=10) == -signal.SIGKILL
            else:
                process.terminate()
                assert process.wait(timeout=30) == 0
        finally:
            if process.poll() is None:
                process.kill()


def check_resume(fixture, env, engine, client, started):
    workflow_id = started.workflow_id
    # 锁住本次任务，确保 Worker 取到工作流后无法先提交业务结果。
    with engine.begin() as db:
        db.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = '120s'")
        db.execute(select(tasks.c.task_id).where(tasks.c.task_id == started.task_id).with_for_update()).one()
        run_worker(env, client, workflow_id, interrupt=True)
    blocked = check_switch(fixture, "blocked")
    assert blocked["blockers"]["in_flight"] == [workflow_id]
    assert workflow_id in blocked["blockers"]["unfinished_workflows"]
    item = next(row for row in blocked["workflows"] if row["workflow_id"] == workflow_id)
    assert item["compatible"] and item["state"] == "PENDING" and item["business_id"] == started.task_id
    assert not client.list_workflow_steps(workflow_id, load_output=False)
    print("中断后仍有在途工作，切换被阻止", workflow_id, flush=True)

    run_worker(env, client, workflow_id, interrupt=False)
    reviewed = check_switch(fixture, "reviewed")
    assert not reviewed["blockers"] and not reviewed["workflows"]
    step, = client.list_workflow_steps(workflow_id, load_output=False)
    assert step["function_name"] == "collaboration.task_initial.apply.v1"
    with engine.connect() as db:
        assert db.scalars(select(work_items.c.state)).one() == "ready"
        assert db.scalars(select(tasks.c.version)).one() == started.version + 1
        event = db.execute(select(event_log.c.aggregate_id, event_log.c.aggregate_version).where(
            event_log.c.event_type == "task.initial_work_item_ready")).one()
        assert event == (started.task_id, started.version + 1)
    print("同版恢复后只有一个成功步骤和一次工作项就绪事件，停机检查通过", flush=True)


def check_incompatible(source, env, client, task_id):
    fixture, _ = source
    with services(*source) as hub:
        request = PauseTaskRequest(**guard(hub.tasks.query(hub.actor, task_id)))
        # 仅给这次入队及其业务绑定标记另一版本。核对命令和 Worker 均在原版独立进程中运行。
        with patch("modules.workflow.dispatch.APPLICATION_VERSION", "0.6.0"):
            paused = hub.tasks.pause(hub.actor, task_id, request, idempotency_key="pause")
        assert paused.status_code == 202, paused.body.code
    workflow_id = paused.body.workflow_id
    blocked = check_switch(fixture, "blocked")
    assert blocked["blockers"]["incompatible"] == ["dbos_pending_workflow_incompatible"]
    item, = blocked["workflows"]
    assert item["workflow_id"] == workflow_id and item["version"] == "0.6.0" and not item["compatible"]
    process = subprocess.run(WORKER, env=env, capture_output=True, encoding="utf-8", timeout=60)
    result = json.loads(process.stdout)
    assert process.returncode == 1 and result["status"] == "rejected"
    assert result["reason"] == "dbos_pending_workflow_incompatible"
    original, = client.list_workflows(workflow_ids=[workflow_id], load_input=False, load_output=False)
    assert original.status == "ENQUEUED" and not client.list_workflow_steps(workflow_id, load_output=False)
    print("旧版工作流仍在队列，Worker 拒绝启动", workflow_id, result["reason"])


def main():
    with isolated_hub(port=55591) as source, ExitStack() as cleanup:
        fixture, _ = source
        print(fixture.project_name, fixture.baseline.installation_id, APPLICATION_VERSION, flush=True)
        with services(*source) as hub:
            started = start_task(hub)
            assert check_switch(fixture, "rejected")["reason"] == "recovery_runtime_still_connected"
        env = fixture.environment_for("worker") | {"CLOUDHELM_STATE_ROOT": str(fixture.runtime_dir)}
        engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        cleanup.callback(engine.dispose)
        client = client_for(engine)
        cleanup.callback(client.destroy)
        check_resume(fixture, env, engine, client, started)
        check_incompatible(source, env, client, started.task_id)
    print("演练结束，已清理临时环境", datetime.now(UTC).isoformat())


if __name__ == "__main__":
    main()
