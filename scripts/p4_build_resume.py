"""首版真实构建已经写盘、尚未登记到 Hub 时中断 Worker。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from importlib import import_module
from multiprocessing import get_context
import os
import signal
from threading import Event
from unittest.mock import patch

from sqlalchemy import select

from modules.delivery.commands import BuildApplication
from modules.delivery.tables import build_runs
from modules.integration.product_checks import query_checks
from modules.sync.tables import event_log
from scripts.p4_release_host import failure


def _worker(db, registration, task_id):
    runtime = import_module("services.hub-worker.runtime")
    engineering = import_module("services.hub-worker.engineering_runtime")
    builds = import_module("services.hub-worker.engineering_build")
    journal = import_module("services.dev-runner.engineering_build_observation")
    register = builds._register_inspection

    def interrupt(worker, record, runner, group, inspection, **options):
        result = inspection.observation
        if record.task_id == task_id and result and result.exit_code == 0:
            # Runner 已验证三份归档和加载结果。先从磁盘读回，避免在写入前中断。
            intent = journal.read_attempt_intent(runner.root.fd)
            assert journal.read_observations(runner.root.fd, intent) == (None, result)
            assert result.method_ref == journal.BUILD_METHOD
            print("构建结果已写盘", result.observed_at, result.operation_id, result.observation_id, flush=True)
            os.kill(os.getpid(), signal.SIGKILL)
        return register(worker, record, runner, group, inspection, **options)

    create = partial(engineering.create_engineering_runtime, registration=registration)
    start = partial(runtime._start_dbos, enable_autopilot=False)
    try:
        with patch.object(runtime, "load_database_settings", db.settings), \
             patch.object(runtime, "_start_dbos", start), \
             patch.object(engineering, "create_engineering_runtime", create), \
             patch.object(builds, "_register_inspection", interrupt):
            runtime.run_worker(Event())
    except Exception as error:
        failure(error)
        raise SystemExit(1) from None


def _wait_for_interrupt(process, task, first):
    operation = None
    for _ in range(600):
        process.join(2)
        run = query_checks(task, task.actor, task.task_id, first.subject_id).run
        assert run.command_id == first.command_id and run.state in {"queued", "running"}, run.reason_code
        if run.build_operation_id and not operation:
            operation = run.build_operation_id
            print(datetime.now(UTC), "首版构建", operation, flush=True)
        if process.exitcode is not None:
            assert process.exitcode == -signal.SIGKILL and run.stage == "building"
            assert run.build_operation_id == operation and operation
            return operation
    raise AssertionError("build_interrupt_timeout")


@contextmanager
def interrupted_worker(db, registration, task, start):
    """仅在首版验收使用。子进程自行建立连接，退出后由原发布入口启动同版 Worker。"""
    process = get_context("spawn").Process(target=_worker, args=(db, registration, task.task_id))
    builds = BuildApplication(task.pools.normal, task.pools.control)
    process.start()

    def resume(first):
        nonlocal before, original
        operation = _wait_for_interrupt(process, task, first)
        before = builds.query(task.actor, task.task_id, operation)
        assert before.state == "accepted" and before.content is None and before.execution is None
        original = task.eng.inspect_build(operation)
        assert original.observation.exit_code == 0 and original.resource_receipt.state == "running"
        workflow_id = "engineering-" + operation
        workflow, = task.client.list_workflows(workflow_ids=[workflow_id], load_input=False, load_output=False)
        assert (workflow.status, workflow.recovery_attempts) == ("PENDING", 1)
        assert not task.client.list_workflow_steps(workflow_id, load_output=False)
        print("中断后核对原构建", process.pid, before.state, workflow.status, before.record.request_digest,
              original.resource_receipt.identity.reservation_id, original.resource_receipt.sequence, flush=True)
        start()

    before = original = None
    try:
        yield resume
        record = before.record
        after = builds.query(task.actor, task.task_id, record.operation_id)
        assert after.record == record and after.state == "succeeded" and after.content_verified
        assert after.execution.observation == original.observation
        group = task.eng.resources.build(record)
        assert group.stopped and group.request.resources.identity == original.resource_receipt.identity
        receipt = group.dispatcher.runner.query(original.resource_receipt.identity.reservation_id)
        assert receipt.state == "stopped" and receipt.disk_reclaimed
        assert receipt.process_binding == original.resource_receipt.process_binding
        assert receipt.evidence["process_group_removed"] and receipt.evidence["runtime_tmpfs_reclaimed"]
        with task.pools.control.connect() as connection:
            assert connection.scalars(select(build_runs.c.operation_id).where(
                build_runs.c.task_id == task.task_id)).one() == record.operation_id
            events = connection.scalars(select(event_log.c.event_type).where(
                event_log.c.aggregate_id == record.build_run_id,
                event_log.c.event_type.in_(("build.content_verified", "build.execution_observed"))))
            assert sorted(events) == ["build.content_verified", "build.execution_observed"]
        workflow_id = "engineering-" + record.operation_id
        workflow, = task.client.list_workflows(workflow_ids=[workflow_id], load_input=False, load_output=False)
        assert (workflow.status, workflow.recovery_attempts) == ("SUCCESS", 2)
        step, = task.client.list_workflow_steps(workflow_id, load_output=False)
        assert step["function_name"] == "delivery.build.apply.v1"
        print("恢复后核对原构建", os.getpid(), workflow_id, workflow.status, workflow.recovery_attempts,
              record.build_run_id, receipt.state, receipt.sequence, flush=True)
    finally:
        if process.is_alive():
            process.kill()
            process.join()
