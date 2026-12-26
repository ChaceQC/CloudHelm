"""Worker 构建编排：按来源读取源码字节，复核权限与资源，再在单次短事务中登记内容与结果。"""

import importlib
import json
from contextlib import ExitStack, closing, contextmanager, nullcontext

from database.commands import get_by_id
from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text
from modules.builds.commands import resolve_build_operation_in_uow
from modules.builds.queries import build_view, read_build_execution, read_build_intent
from modules.builds.receipts import (
    register_verified_build_content,
    register_verified_build_observation,
    verify_build_content,
    verify_build_observation,
)
from modules.collaboration.command_support import lock_task_access
from modules.execution.operation_index import read_operation
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.integration.merge_builds import is_integration_build, read_integration_bytes
from modules.repositories.revisions import read_source_revision
from modules.workspaces.safe_paths import PrivateRoot, WorkspaceFileError, directory_at, exists_at, read_regular
from modules.workspaces.workspace_views import observe
from packages.contracts.releases.build_records import BuildArtifactLocator
from packages.contracts.tasks.results import TaskCommandResult
from packages.contracts.workspaces.git import MAX_FILE_BYTES, content_digest


def _record(runtime, operation_id, *, control_command_id=None, stop=False):
    if stop and control_command_id is None:
        raise IdentityError("authorization_binding_mismatch")
    with UnitOfWork(runtime.control_engine) as uow:
        _, record = read_build_intent(uow.connection, operation_id)
        if record.source_kind == "source_revision":
            if control_command_id is not None:
                raise IdentityError("authorization_binding_mismatch")
            actor = actor_for_command(uow, record.command_id)
            resource = AuthoritativeResource(record.project_id, "project", record.project_id)
            authorize_current(uow, actor, resource, "project.manage")
            authorize_current(uow, actor, resource, "resource.read")
            authorize_current(uow, actor, resource, "operation.query")
            return record, actor

        actor = actor_for_command(uow, control_command_id or record.command_id)
        task, _ = lock_task_access(uow, actor, record.task_id, "resource.read")
        if control_command_id is not None:
            operation = read_operation(uow.connection, operation_id, project_id=record.project_id)
            if (
                operation is None
                or operation["kind"] != "build"
                or operation["owner_kind"] != "task"
                or operation["owner_id"] != record.task_id
            ):
                raise IdentityError("authorization_binding_mismatch")
            command = get_by_id(uow.connection, control_command_id)
            if task["cancel_requested_at"] is None or command.status_code != 202 or command.envelope.action != "task.cancel":
                raise IdentityError("authorization_binding_mismatch")
            result = TaskCommandResult.model_validate(command.result)
            original = result.outcome == "cancellation_requested" and task["cancel_command_id"] == control_command_id
            if (
                result.task_id != record.task_id
                or result.control_purpose != "cancellation"
                or not (original or result.outcome == "reconciliation_requested")
            ):
                raise IdentityError("authorization_binding_mismatch")
        resource = AuthoritativeResource(record.project_id, "operation", operation_id, task_id=record.task_id)
        authorize_current(uow, actor, resource, "operation.query")
        if stop:
            authorize_current(uow, actor, resource, "operation.stop")
        return record, actor


def _source_revision_files_and_bytes(runtime, storage, record):
    """按已登记的只读 SourceRevision 从裸仓读出全部文件，并核对树 ID 与清单摘要。"""
    with UnitOfWork(runtime.control_engine) as uow:
        resolved = read_source_revision(uow.connection, record.project_id, record.source_revision_id)
    rev = resolved.record
    if (
        rev.repository_id != record.source.repository_id
        or rev.commit_sha != record.source.commit_sha
        or rev.subdirectory != record.source.subdirectory
        or rev.tree_id != record.source.tree_id
        or rev.file_manifest_digest != record.source.file_manifest_digest
    ):
        raise WorkspaceFileError("build_source_revision_mismatch")
    with runtime._git_for_source(storage, resolved.source) as git:
        with git.open_revision(resolved.source, rev.source_revision_id, rev.commit_sha) as (tree, read_file):
            if (
                tree.commit != record.source.commit_sha
                or tree.tree_id != record.source.tree_id
                or tree.manifest_digest != record.source.file_manifest_digest
            ):
                raise WorkspaceFileError("build_source_content_mismatch")
            contents = {entry.path: read_file(entry) for entry in tree.files}
            return tree.files, contents


def _source_bytes(runtime, storage, record):
    if record.source_kind == "source_revision":
        return _source_revision_files_and_bytes(runtime, storage, record)[1]
    if is_integration_build(record):
        return read_integration_bytes(runtime, storage, record)
    return _workspace_candidate_bytes(runtime, storage, record.fixed_inputs.candidate)


def _workspace_candidate_bytes(runtime, storage, candidate):
    intent = runtime._intent(candidate.freeze_operation_id)
    with runtime._git(storage, candidate.binding.project_id, candidate.binding.task_id) as git:
        store = runtime._candidate_store(storage, git, intent, reconciliation=True)
        try:
            with store.open_candidate(candidate.freeze_operation_id) as (receipt, files):
                if receipt.snapshot != candidate:
                    raise WorkspaceFileError("build_candidate_receipt_mismatch")
                observation = observe(files)
                if observation.digest != candidate.manifest_digest:
                    raise WorkspaceFileError("build_candidate_content_mismatch")
                contents = {
                    entry.path: read_regular(files, entry.path, MAX_FILE_BYTES)
                    for entry in observation.manifest.files
                }
                if any(
                    content_digest(contents[entry.path]) != entry.content_digest
                    or len(contents[entry.path]) != entry.size_bytes
                    for entry in observation.manifest.files
                ):
                    raise WorkspaceFileError("build_candidate_content_mismatch")
                return contents
        finally:
            store.close()


def definition_for_snapshot(
    runtime,
    snapshot,
    acceptance_ref,
    *,
    platform: str = "linux/amd64",
    network_mode: str = "online_cached",
    build_args=None,
):
    definitions = importlib.import_module("services.dev-runner.engineering_definition")
    probe_failure = importlib.import_module("services.dev-runner.toolchain").ProbeFailure
    with runtime.registry.admit(0) as storage:
        files = _workspace_candidate_bytes(runtime, storage, snapshot)
        try:
            return definitions.definition_for_candidate(
                files,
                acceptance_ref,
                platform=platform,
                network_mode=network_mode,
                build_args=build_args,
            )
        except probe_failure as failure:
            raise WorkspaceFileError(failure.category) from None


def definition_for_source_revision(
    runtime,
    project_id: str,
    source_revision_id: str,
    *,
    platform: str = "linux/amd64",
    network_mode: str = "online_cached",
    build_args=None,
):
    """按只读源码版本解析构建定义，全程不读取开发任务。"""
    definitions = importlib.import_module("services.dev-runner.engineering_definition")
    probe_failure = importlib.import_module("services.dev-runner.toolchain").ProbeFailure
    with UnitOfWork(runtime.control_engine) as uow:
        resolved = read_source_revision(uow.connection, project_id, source_revision_id)
    rev = resolved.record
    with runtime.registry.admit(0) as storage, runtime._git_for_source(storage, resolved.source) as git:
        with git.open_revision(resolved.source, rev.source_revision_id, rev.commit_sha) as (tree, read_file):
            if tree.tree_id != rev.tree_id or tree.manifest_digest != rev.file_manifest_digest:
                raise WorkspaceFileError("build_source_content_mismatch")
            files = {entry.path: read_file(entry) for entry in tree.files}
        try:
            return definitions.definition_for_source_revision(
                files,
                platform=platform,
                network_mode=network_mode,
                build_args=build_args,
            )
        except probe_failure as failure:
            raise WorkspaceFileError(failure.category) from None


def read_build_result(runtime, record, *, log_role=None, log_offset=0, max_bytes=65536):
    """只读取原构建操作的私有日志，查询操作本身不创建执行器。"""
    runner_module = importlib.import_module("services.dev-runner.engineering_build_runner")
    definition = record.fixed_inputs.definition
    service = log_role if log_role is not None else (definition.entry_service or definition.output_roles[0])
    if service not in definition.output_roles:
        raise WorkspaceFileError("build_log_role_not_found")
    with runtime.registry.pin() as storage, closing(PrivateRoot(storage.archive_root)) as archive, ExitStack() as stack:
        if not exists_at(archive.fd, "build-operations"):
            return {"available": False, "failure": None, "log": None}
        operations = stack.enter_context(directory_at(archive.fd, "build-operations"))
        if not exists_at(operations, record.command_id):
            return {"available": False, "failure": None, "log": None}
        root = stack.enter_context(directory_at(operations, record.command_id))
        intent = runner_module.read_attempt_intent(root)
        if intent is None:
            return {"available": False, "failure": None, "log": None}
        if intent.record != record:
            raise WorkspaceFileError("build_result_binding_mismatch")
        result = json.loads(read_regular(root, "result.json", 1024**2)) if exists_at(root, "result.json") else {}
        report = json.loads(read_regular(root, service + ".json", 1024**2)) if exists_at(root, service + ".json") else {}
        failures = [
            {key: safe_context_text(item[key]) for key in ("category", "diagnostic", "detail") if key in item}
            for item in report.get("failures", [])
        ]
        texts, captures = [], []
        if exists_at(root, service):
            logs = stack.enter_context(directory_at(root, service))
            for phase, name in (("build", "build-output"), ("dependencies", "dependency-output")):
                filename = name + ".json"
                if not exists_at(logs, filename):
                    continue
                value = json.loads(read_regular(logs, filename, 512 * 1024))
                texts.append("[" + phase + "]\n" + value.pop("text"))
                captures.append({"phase": phase, **value})
        raw = "\n".join(texts).encode("utf-8")
        if log_offset > len(raw):
            raise WorkspaceFileError("build_log_offset_out_of_range")
        start = log_offset
        if start < len(raw) and raw[start] & 0xC0 == 0x80:
            raise WorkspaceFileError("build_log_offset_not_utf8_boundary")
        text = raw[start:start + max_bytes].decode("utf-8", errors="ignore")
        end = start + len(text.encode("utf-8"))
        return {
            "available": True,
            "failure": result.get("failure"),
            "failures": failures,
            "log": {
                "role": service,
                "available": bool(captures),
                "text": text,
                "offset": start,
                "next_offset": end if end < len(raw) else None,
                "total_bytes": len(raw),
                "captures": captures,
            },
        }


def execute_build(runtime, operation_id, *, recovery_runner_id=None):
    runner_module = importlib.import_module("services.dev-runner.engineering_build_runner")
    record, _ = _record(runtime, operation_id)
    from . import engineering_remote_build as remote

    if recovery_runner_id is not None or remote.handles(runtime, record):
        return remote.execute_build(runtime, record, recovery_runner_id=recovery_runner_id)
    with runtime.registry.pin() as storage:
        def gate():
            storage.observe()
            with UnitOfWork(runtime.control_engine) as uow:
                current = resolve_build_operation_in_uow(uow, operation_id)
            if current != record:
                raise WorkspaceFileError("build_operation_binding_changed")

        with closing(runner_module.ControlledBuildRunner(storage, record, gate)) as runner:
            group = runtime.resources.build(record)
            prepared = None
            if not runner.exists():
                if group is not None:
                    raise WorkspaceFileError("engineering_build_acceptance_unconfirmed")
                prepared = _prepare_build(runtime, storage, record, gate, runner_module)
                gate()
                group = runtime.resources.reserve_build(record, storage)
            with group.context() if group is not None else nullcontext():
                # 崩溃恢复时如果本地日志已存在，submit 会跳过重复构建直接巡检原操作并核实归档。
                inspection = runner.submit(
                    prepared,
                    start_resource=lambda: runtime.resources.start_build(group, gate),
                )
                return _register_inspection(runtime, record, runner, group, inspection, finish=True)


def _prepare_build(runtime, storage, record, gate, runner_module):
    if storage.observe().allocatable_bytes < 2 * 1024**3:
        development_storage = importlib.import_module("services.dev-runner.development_storage")
        raise development_storage.DevelopmentStorageError("storage_capacity_unavailable")
    gate()

    def registered(previous, observation):
        with UnitOfWork(runtime.control_engine) as uow:
            _, original = read_build_intent(uow.connection, previous.operation_id)
            if original != previous:
                return False
            head = read_build_execution(uow.connection, previous)
            return head is not None and head.observation == observation

    runner_module.check_previous_builds(storage, record, registered)
    definitions = importlib.import_module("services.dev-runner.engineering_definition")
    definition = record.fixed_inputs.definition
    prepared = definitions.prepare_build(
        _source_bytes(runtime, storage, record),
        definition.acceptance_assets_ref,
        platform=definition.platform,
        network_mode=definition.network_mode,
        definition_build_args=definition.build_args,
        build_args=record.fixed_inputs.build_args,
    )
    if prepared.definition != definition:
        raise runner_module.ProbeFailure("engineering_build_definition_mismatch")
    return prepared


def _register_inspection(runtime, record, runner, group, inspection, *, actor=None, finish=False):
    receipt = inspection and (runner.recovered_stop_receipt or inspection.resource_receipt)
    physically_closed = receipt is not None and receipt.state in {"closed_unstarted", "stopped"}
    if physically_closed:
        group.dispatcher.reconcile(group.request.resources.identity.reservation_id, receipt=receipt)
    if inspection is None or inspection.observation is None:
        with UnitOfWork(runtime.control_engine) as uow:
            return build_view(uow.connection, record).model_dump(mode="json")
    operation_id = record.operation_id
    physical = verify_build_observation(operation_id, runner)
    predecessor = None
    if inspection.predecessor is not None:
        predecessor = verify_build_observation(operation_id, runner, predecessor=True)
    observation = physical.observation
    content = None
    if observation.artifacts:
        content = verify_build_content(
            record,
            runner.store,
            tuple(BuildArtifactLocator(role=item.role, storage_id=item.storage_id) for item in observation.artifacts),
            runner_id=observation.executor_instance_id,
        )
    if (
        finish
        and not group.stopped
        and not physically_closed
        and inspection.stop_requested_at is None
        and observation.closure not in {"unknown", "running"}
    ):
        group.stop()
    with UnitOfWork(runtime.engine) as uow:
        if predecessor is not None:
            register_verified_build_observation(uow, operation_id, predecessor, actor=actor)
        if content is not None:
            register_verified_build_content(uow, operation_id, content, actor=actor)
        register_verified_build_observation(uow, operation_id, physical, actor=actor)
        if runtime.client is not None and record.task_id is not None:
            from modules.collaboration.agent_waits import notify_operation_in_uow

            notify_operation_in_uow(
                uow,
                runtime.client,
                operation_id,
                engineering_registration=runtime.registry.registration,
                preview_installation=runtime.preview_installation,
            )
        view = build_view(uow.connection, record)
        if runtime.client is not None and view.state in {"succeeded", "failed"}:
            from modules.builds.commands import settle_build_delivery_in_uow

            settle_build_delivery_in_uow(
                uow,
                record,
                state=view.state,
                autopilot_client=runtime.client,
            )
        return view.model_dump(mode="json")


@contextmanager
def _original_runner(runtime, record):
    runner_module = importlib.import_module("services.dev-runner.engineering_build_runner")
    with runtime.registry.pin() as storage:
        group = runtime.resources.build(record)
        with (
            group.context() if group is not None else nullcontext(),
            closing(runner_module.ControlledBuildRunner(storage, record, storage.observe)) as runner,
        ):
            yield runner, group


def inspect_build(runtime, operation_id, *, control_command_id=None):
    record, actor = _record(runtime, operation_id, control_command_id=control_command_id)
    from . import engineering_remote_build as remote

    if remote.handles(runtime, record):
        return remote.inspect_build(runtime, record, actor if control_command_id is not None else None)
    with _original_runner(runtime, record) as (runner, _):
        return runner.inspect()


def request_build_stop(runtime, operation_id, *, executor_generation, control_command_id):
    record, actor = _record(runtime, operation_id, control_command_id=control_command_id, stop=True)
    from . import engineering_remote_build as remote

    if remote.handles(runtime, record):
        return remote.request_build_stop(runtime, record, actor, executor_generation)
    with _original_runner(runtime, record) as (runner, group):
        inspection = runner.request_stop(operation_id, executor_generation)
        if inspection is not None:
            _register_inspection(runtime, record, runner, group, inspection, actor=actor)
        return inspection
