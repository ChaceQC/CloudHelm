"""RUN-02。复用发布验证的已完成任务，模拟 Runner 和容器，实际登记和核对资源。"""

from contextlib import contextmanager
from datetime import datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs
from modules.collaboration.errors import TaskBoundaryError
from modules.releases import validation as release_validation
from modules.execution.application import ResourceApplication
from modules.execution.operation_index import read_operation
from modules.integration.human_test_wiring import human_test_application
from modules.operations.project_operations import get_project_operation, list_project_operations
from modules.sandboxes.preview_environments import PreviewEnvironmentApplication, PreviewInstallation
from modules.sandboxes.preview_profiles import describe_preview_profile
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import preview_environment_enqueuer
from packages.contracts.execution.protocol import LIFECYCLE_PROTOCOL, ExecutorReceipt
from packages.contracts.integration.human_tests import StartHumanTestRequest
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.sandboxes.preview_policy import PreviewProxyIdentity
from tests.e2e.universal_preview_proxy import _verified_client_route
from tests.integration.execution.resource_access import register_host
from tests.fixtures.runner import configuration
from tests.fixtures.hub import guard


@contextmanager
def validation_runner(fixture, hub):
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    with UnitOfWork(admin) as uow:
        process, backing = register_host(uow, configuration().registrations[0], preview=True)
    admin.dispose()
    (hub.directory / "artifacts").mkdir(mode=0o700)
    limits = import_module("services.dev-runner.resource_limits")
    receipts = {}

    class Channel:
        def __init__(self, registration):
            self.registration = registration

        def accept(self, request, *, backend):
            self.request = request
            receipts[request.identity.reservation_id] = ExecutorReceipt(protocol_revision=LIFECYCLE_PROTOCOL,
                identity=request.identity, request_digest=request.request_digest, sequence=1, state="accepted")

        def start(self, key, check):
            check()
            receipts[key] = receipts[key].model_copy(update={
                "sequence": 2, "state": "running", "process_binding": limits.process_binding(self.request)})

        def query(self, key):
            return receipts[key]

        def stop(self, key):
            receipts[key] = receipts[key].model_copy(update={
                "sequence": 3, "state": "stopped", "disk_reclaimed": True, "disk_remaining_bytes": 0,
                "evidence": {"process_group_removed": True, "runtime_tmpfs_reclaimed": True,
                             "backing_owner_retained": True}})

    validate = release_validation.execute_release_validation

    def release(runtime, operation_id):
        runtime.resources._configuration = lambda: (process, backing)
        runtime.registry.storage.archive_root = hub.directory
        runtime.registry.storage.admission = SimpleNamespace(directory=hub.directory,
            snapshot=SimpleNamespace(accounted_backing_bytes=backing.maximum.disk_bytes))
        return validate(runtime, operation_id)

    with (
        patch.object(import_module("services.dev-runner.resource_channel"), "ResourceChannel", Channel),
        patch.object(import_module("services.remote-agent.release_validation"), "run",
                     side_effect=TaskBoundaryError("test_release_failed")),
        patch.object(release_validation, "execute_release_validation", side_effect=release) as verify,
    ):
        yield verify


def check_preview(hub, runtime, run):
    resources = runtime.resources
    api = ResourceApplication(hub.api.normal, hub.api.control)
    assert api.query(hub.actor, run.operation_id).state == "released"
    process, backing = resources._configuration()
    registration = SimpleNamespace(resource_runner_id=process.executor_instance_id, storage=process.storage,
        storage_runner_id=backing.executor_instance_id, storage_owner_reservation_id=process.storage_owner_reservation_id)
    previews = PreviewEnvironmentApplication(hub.api.normal, hub.api.control, load_installation=False,
        enqueue=preview_environment_enqueuer(hub.client), engineering_registration=registration,
        proxy_identity=PreviewProxyIdentity(proxy_id="test", boot_id="temporary"))
    previews.installation = PreviewInstallation(management_origin="http://127.0.0.1", scheme="http",
        preview_domain="preview.localhost", client_route=_verified_client_route())
    tests = human_test_application(hub.api.normal, hub.api.control, previews, client=hub.client)
    task = hub.tasks.query(hub.actor, run.task_id)
    assert task.state == "completed"
    with hub.api.control.connect() as db:
        runs = set(db.scalars(select(agent_runs.c.run_id)))
        report_id = run.acceptance_ref.object_id
        report = VerificationReport.model_validate(db.scalars(select(event_log.c.payload).where(
            event_log.c.event_type == "verification.reported", event_log.c.event_id == report_id)).one())
        profile = describe_preview_profile(db, report)
    request = StartHumanTestRequest(**guard(task), tester_id=hub.actor.principal.subject_id,
        candidate_id=report.candidate_id, test_config_ref=profile.test_config_ref, dataset_ref=profile.dataset_ref)
    with patch.object(import_module("services.dev-runner.candidate_preview"), "CandidatePreview") as candidate:
        candidate.return_value.prepare.return_value = {
            "state": "ready", "targets": {"site": {"ipv4": "172.18.0.2", "port": 8080}}}
        session = tests.start(hub.actor, run.task_id, request, idempotency_key="post-completion").session
        assert session.verification_mode == "live_preview" and session.environment_id, session.preparation_reason
        assert session.verification_report_id == report.report_id and session.candidate_id == report.candidate_id
        result = hub.client.retrieve_workflow("engineering-" + session.environment_id).get_result(polling_interval_sec=0.1)
        assert result["state"] == "ready", result["code"]
        candidate.return_value.prepare.assert_called_once()
    view = previews.query(hub.actor, session.environment_id, for_open=True)
    assert view.state == "ready" and view.purpose == "human_test" and view.actual_revision == report.source_ref.revision
    allocation = api.query(hub.actor, session.environment_id)
    assert allocation.state == "active" and allocation.accounted_vector.preview_slots == 1
    assert allocation.identity.reservation_id == view.resource_reservation_id
    scope = hub.api.control, hub.actor, run.project_id
    items = {item.operation_id: item for item in list_project_operations(*scope).items}
    assert items[session.environment_id].state == "ready"
    assert items[run.operation_id].owner_kind == "project"
    assert {"merge", "storage", "final_check", "release_check", "preview"} <= {i.kind for i in items.values()}
    detail = get_project_operation(*scope, session.environment_id)
    assert detail.summary == items[session.environment_id] and detail.detail["reservation_id"] == view.resource_reservation_id
    assert resources._existing(view.resource_reservation_id)[0].expires_at_utc == datetime.fromisoformat(view.expires_at)
    with hub.api.control.connect() as db:
        op = read_operation(db, session.environment_id)
        assert op["owner_kind"] == "human_test" and op["owner_id"] == session.session_id
        assert op["command_id"] == session.command_id and op["task_id"] == task.task_id
        assert runs and set(db.scalars(select(agent_runs.c.run_id))) == runs
    print("任务完成后，人工预览按已验证候选和测试会话预留资源，没有启动新的 AgentRun。")
