"""Worker composition for registered engineering intents and real local stores."""

from __future__ import annotations

import importlib
import os
import re
from collections.abc import Callable
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.repositories.task_source import task_source
from modules.execution import engineering_registry as registry_module
from modules.repositories.commands import RepositoryApplication
from modules.repositories.operations import SourceImportAlreadyFailed, SourceImportVerificationError
from modules.repositories.tables import repositories
from modules.workflow.hooks import register_hook
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.candidate_freeze import CandidateFreezeController
from modules.workspaces.candidate_store import CandidateStore
from modules.workspaces.candidate_writers import process_start_ticks
from modules.workspaces.file_operations import WorkspaceFileService
from modules.common.git_objects import GitObjectStore
from modules.workspaces.handoffs import WorkspaceHandoffApplication
from modules.workspaces.operations import resolve_workspace_operation_in_uow
from modules.workspaces.subagent_git import (
    SubagentWorkspacePrepared,
    ThreeWayMergePlan,
    compute_three_way_merge,
    create_subagent_branch_ref,
    diff_workspace_against_commit,
    seed_subagent_workspace_from_parent,
    snapshot_workspace_to_branch,
)
from modules.workspaces.workspace_views import observe
from modules.common.safe_paths import PrivateRoot, exists_at
from modules.common.errors import WorkspaceFileError
from modules.workspaces.workfiles import WorkfileStore, _storage_id
from packages.contracts.agent.runtime import ContextSourceRead
from packages.contracts.agent.subagents import SubagentBaseSource
from packages.contracts.tasks.work_items import WorkItemRunHandoff
from packages.contracts.workspaces.candidates import WorkspaceWriterScope, workspace_runtime_scope_id
from packages.contracts.workspaces.git import MAX_SOURCE_BYTES, RegisteredGitSource, WorkspaceReadSpec
from packages.contracts.workspaces.records import workspace_metadata_digest

from .engineering_development import EngineeringDevelopmentRuntime


def _create_candidate_verifier_hook(**kwargs):
    verify_mod = importlib.import_module("services.dev-runner.candidate_verification")
    return verify_mod.CandidateVerification(**kwargs)


def _reclaim_stopped_candidate_data_hook(admission, operation_id: str, resource_binding: str) -> None:
    verify_mod = importlib.import_module("services.dev-runner.candidate_verification")
    stack_mod = importlib.import_module("services.dev-runner.candidate_stack")
    stack_mod.reclaim_stopped_data(
        admission,
        verify_mod.CandidateVerification.operation_prefix,
        operation_id,
        resource_binding,
    )


def _execute_local_release_validation_hook(
    resources, storage, group, operation_id, build, configuration, progress,
):
    validation_mod = importlib.import_module("services.remote-agent.release_validation")
    return validation_mod.run(resources, storage, group, operation_id, build, configuration, progress)


def register_engineering_hooks() -> None:
    """注册业务域基础钩子以及工程运行时提供的本地执行器与资源上下文钩子。"""
    from modules.bootstrap_hooks import register_all_hooks

    register_all_hooks()
    context_mod = importlib.import_module("services.dev-runner.resource_context")
    register_hook("execution.current_resource_group", context_mod.current_group)
    register_hook("verification.create_candidate_verifier", _create_candidate_verifier_hook)
    register_hook("verification.reclaim_stopped_candidate_data", _reclaim_stopped_candidate_data_hook)
    register_hook("releases.execute_local_validation", _execute_local_release_validation_hook)


register_engineering_hooks()


def _result(operation_id, state, code, **payload):
    return {"operation_id": operation_id, "state": state, "code": code, **payload}


_CODE_FILE_LIMIT = 256 * 1024
_CODE_SNIPPET_LIMIT = 240


def _read_commit_text(read_file, entry) -> str:
    from modules.common.text_safety import safe_context_text

    if entry.size_bytes > _CODE_FILE_LIMIT:
        raise WorkspaceFileError("workspace_code_file_too_large")
    data = read_file(entry)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise WorkspaceFileError("workspace_code_not_text") from None
    if "\x00" in text:
        raise WorkspaceFileError("workspace_code_not_text")
    return safe_context_text(text)


def _code_list_files(tree, query, base: dict) -> dict:
    from modules.agent_runtime.code_reading import _append_page
    from modules.common.text_safety import secret_context_path

    prefix = f"{query.path}/" if query.path else ""
    if prefix and not any(entry.path.startswith(prefix) for entry in tree.files):
        raise WorkspaceFileError("workspace_directory_unavailable")
    dirs: set[str] = set()
    files_map = {}
    for entry in tree.files:
        if secret_context_path(entry.path):
            continue
        if prefix and not entry.path.startswith(prefix):
            continue
        rel = entry.path[len(prefix):]
        if "/" in rel:
            child_path = f"{prefix}{rel.split('/', 1)[0]}"
            if not secret_context_path(child_path):
                dirs.add(child_path)
        else:
            files_map[entry.path] = entry
    children = sorted(
        [{"path": path, "kind": "directory"} for path in dirs]
        + [{"path": item.path, "kind": "file", "digest": item.content_digest, "size_bytes": item.size_bytes}
           for item in files_map.values()],
        key=lambda item: item["path"].encode("utf-8"),
    )
    result = {
        **base, "path": query.path, "offset": query.offset, "total_entries": len(children),
        "entries": [], "truncated": True, "next_offset": query.offset,
    }
    for item in children[query.offset:]:
        if not _append_page(result, "entries", item, query.max_entries):
            break
    else:
        result.update(truncated=False, next_offset=None)
    return result


def _code_search(tree, read_file, query, base: dict) -> dict:
    from modules.agent_runtime.code_reading import _append_page, _glob_matches
    from modules.common.text_safety import secret_context_path

    if query.path and not any(entry.path == query.path or entry.path.startswith(query.path + "/")
                              for entry in tree.files):
        raise WorkspaceFileError("workspace_directory_unavailable")
    pattern = re.compile(query.query, 0 if query.case_sensitive else re.IGNORECASE) if query.regex else None
    needle = query.query if query.case_sensitive else query.query.casefold()
    result = {
        **base, "path": query.path, "offset": query.offset, "matches": [],
        "skipped_too_large": 0, "skipped_not_text": 0, "skipped_counts_complete": False,
        "truncated": True, "next_offset": query.offset,
    }
    seen = 0
    for entry in tree.files:
        if secret_context_path(entry.path) or (query.path and entry.path != query.path
                                               and not entry.path.startswith(query.path + "/")):
            continue
        if not _glob_matches(entry.path, query.glob):
            continue
        try:
            text = _read_commit_text(read_file, entry)
        except WorkspaceFileError as error:
            if error.code == "workspace_code_file_too_large":
                result["skipped_too_large"] += 1
                continue
            if error.code == "workspace_code_not_text":
                result["skipped_not_text"] += 1
                continue
            raise
        for line_number, line in enumerate(text.splitlines(), 1):
            if pattern is not None:
                found = pattern.search(line)
                column = found.start() if found is not None else -1
            else:
                haystack = line if query.case_sensitive else line.casefold()
                column = haystack.find(needle)
            if column < 0:
                continue
            if seen < query.offset:
                seen += 1
                continue
            start = max(0, column - 40)
            item = {
                "path": entry.path, "digest": entry.content_digest, "line": line_number,
                "column": column + 1, "snippet_start_column": start + 1,
                "snippet": line[start:start + _CODE_SNIPPET_LIMIT],
            }
            if not _append_page(result, "matches", item, query.max_results):
                return result
            seen += 1
    result.update(truncated=False, next_offset=None, skipped_counts_complete=True)
    return result


def _code_repo_map(tree, read_file, query, base: dict) -> dict:
    from modules.agent_runtime.code_reading import _append_page
    from modules.agent_runtime.repo_map import extract_file_symbols
    from modules.common.text_safety import secret_context_path

    if query.path and not any(entry.path == query.path or entry.path.startswith(query.path + "/")
                              for entry in tree.files):
        raise WorkspaceFileError("workspace_directory_unavailable")
    matched = [
        entry for entry in tree.files
        if not secret_context_path(entry.path)
        and (not query.path or entry.path == query.path or entry.path.startswith(query.path + "/"))
    ]
    result = {
        **base, "path": query.path, "offset": query.offset, "files": [],
        "total_matched_files": len(matched), "truncated": True, "next_offset": query.offset,
    }
    for entry in matched[query.offset:]:
        symbols: list[dict] = []
        note = None
        try:
            text = _read_commit_text(read_file, entry)
            symbols = extract_file_symbols(entry.path, text, max_symbols=query.max_symbols_per_file)
        except WorkspaceFileError as error:
            if error.code in {"workspace_code_file_too_large", "workspace_code_not_text"}:
                note = error.code
            else:
                raise
        item = {
            "path": entry.path, "digest": entry.content_digest, "size_bytes": entry.size_bytes,
            "symbols": symbols, **({"note": note} if note else {}),
        }
        if not _append_page(result, "files", item, query.max_files):
            return result
    result.update(truncated=False, next_offset=None)
    return result


class EngineeringRuntime:
    def __init__(self, engine, control_engine, registry, *, development_controller_factory=None, client=None,
                 preview_installation=None):
        register_engineering_hooks()
        self.engine, self.control_engine, self.registry = engine, control_engine, registry
        self.client = client
        self.preview_installation = preview_installation
        from .engineering_resources import EngineeringResources

        self.resources = EngineeringResources(engine, control_engine, registry)
        self.resources.application.autopilot_client = client
        self.instance_id = "engineering-worker-" + uuid4().hex
        self.repositories = RepositoryApplication(engine, control_engine)
        self.handoffs = WorkspaceHandoffApplication(engine, control_engine, client=client)
        from modules.integration.merge_queue import MergeQueueApplication
        from modules.workflow.engineering_enqueuers import engineering_enqueuer

        self.merges = MergeQueueApplication(engine, control_engine,
            enqueue_operation=engineering_enqueuer(client, "integration") if client is not None else None,
            client=client)
        if client is not None:
            from modules.agent_runtime.agent_waits import notify_operation_in_uow
            from modules.orchestration.development_workflow import enqueue_candidate_progress_in_uow

            notify = lambda uow, operation_id: notify_operation_in_uow(uow, client, operation_id,
                engineering_registration=registry.registration, preview_installation=self.preview_installation)
            notify_candidate = lambda uow, operation_id, registration: enqueue_candidate_progress_in_uow(
                uow, client, operation_id, registration,
            )
        else:
            notify = None
            notify_candidate = None
        self.workspaces = WorkspaceApplication(
            engine, control_engine, admit_operation=self._admitted,
            runtime_scope_for=self.runtime_scope_for, load_mutation_content=self._load_mutation_content,
            notify_materialization=notify,
            notify_candidate=notify_candidate,
        )
        self._development = EngineeringDevelopmentRuntime(
            engine, control_engine, registry, controller_factory=development_controller_factory,
        )
        self._development.resources = self.resources
        self.development = self._development.application
        if client is not None:
            from modules.workflow.engineering_enqueuers import development_environment_enqueuer

            def notify_disposed(uow, operation_id, observation):
                from modules.collaboration.engineering_operations import enqueue_cancellation_if_ready
                from modules.orchestration.integration_handlers import enqueue_after_dev_env_disposed_in_uow
                from modules.sandboxes.development_tables import (
                    workspace_development_environment_operations as dev_operations,
                )
                from modules.tasks.guards import read_task

                task_id = uow.connection.scalar(select(dev_operations.c.task_id).where(
                    dev_operations.c.operation_id == operation_id,
                ))
                if task_id is not None:
                    task = read_task(uow.connection, task_id, for_update=True)
                    if task["cancel_requested_at"] is not None:
                        enqueue_cancellation_if_ready(uow, client, task)
                        return None
                return enqueue_after_dev_env_disposed_in_uow(uow, client, operation_id, observation)

            self.development.enqueue_operation = development_environment_enqueuer(client)
            self.development.notify_observation = notify
            self.development.notify_disposed = notify_disposed

    def development_controller_for(self, operation_id):
        return self._development.controller_for(operation_id)

    def load_source_context(self, source: RegisteredGitSource, commit: str, reads: tuple[ContextSourceRead, ...]) -> dict:
        from modules.agent_runtime.source_context import read_source_context

        with self.registry.admit(0) as storage, self._git_for_source(storage, source) as git:
            return read_source_context(git, source, commit, reads)

    def read_source_code(self, source: RegisteredGitSource, commit: str, name: str, query) -> dict:
        """协调员只读查询基准提交源码，自动过滤敏感路径与脱敏文本。"""
        from modules.agent_runtime.code_reading import _text_range
        from modules.common.text_safety import secret_context_path

        if getattr(query, "path", "") and secret_context_path(query.path):
            raise WorkspaceFileError("workspace_code_secret_path")
        with self.registry.admit(0) as storage, self._git_for_source(storage, source) as git:
            with git.open_commit(source, commit) as (tree, read_file):
                base = {"commit": tree.commit, "manifest_digest": tree.manifest_digest}
                if name == "code.list_files":
                    return _code_list_files(tree, query, base)
                if name == "code.read_file":
                    entry = next((item for item in tree.files if item.path == query.path), None)
                    if entry is None:
                        raise WorkspaceFileError("workspace_code_file_not_found")
                    return {
                        **base, "path": entry.path, "digest": entry.content_digest,
                        "size_bytes": entry.size_bytes, **_text_range(_read_commit_text(read_file, entry), query),
                    }
                if name == "code.search":
                    return _code_search(tree, read_file, query, base)
                if name == "code.repo_map":
                    return _code_repo_map(tree, read_file, query, base)
                raise WorkspaceFileError("workspace_code_tool_unknown")

    def load_deployment_materials(self, source: RegisteredGitSource, commit: str, application_dir: str):
        from modules.agent_runtime.deployment import DeploymentMaterials

        with self.registry.admit(0) as storage, self._git_for_source(storage, source) as git:
            return DeploymentMaterials(git, source, commit, application_dir)

    def load_handoff_context(self, handoff: WorkItemRunHandoff, source: RegisteredGitSource) -> dict:
        from .engineering_context import read_handoff_context

        return read_handoff_context(self, handoff, source)

    def read_workspace_code(self, spec, name, query):
        from modules.agent_runtime.code_reading import read_workspace_code
        from modules.agent_runtime.code_editing import prepare_workspace_edit
        from modules.agent_runtime.compose_tools import inspect_workspace_tool
        from packages.contracts.agent.workspace_edits import WORKSPACE_EDIT_SCHEMAS
        from packages.contracts.agent.workspace_sandbox import WORKSPACE_INSPECT_SCHEMAS

        if name == "workspace.diff":
            from .engineering_context import read_workspace_diff

            return read_workspace_diff(self, spec, query)
        if name == "workspace.status":
            from modules.common.text_safety import secret_context_path

            with self.registry.admit(0) as storage:
                service = WorkspaceFileService(storage.workspace_root, None, lambda _: spec)
                try:
                    status = service.status(spec.materialization_operation_id, getattr(query, "paths", ()))
                finally:
                    service.close()
            if (query.expected_manifest_digest is not None
                    and query.expected_manifest_digest != status.current_manifest_digest):
                raise WorkspaceFileError(
                    "workspace_manifest_mismatch",
                    details={"current_manifest_digest": status.current_manifest_digest},
                )
            changes = [
                item.model_dump(mode="json")
                for item in status.changes
                if not secret_context_path(item.path)
            ]
            return {
                "binding": status.binding.model_dump(mode="json"),
                "manifest_digest": status.current_manifest_digest,
                "initial_manifest_digest": status.initial_manifest_digest,
                "file_count": status.file_count,
                "change_count": len(changes),
                "changes": changes,
                "changes_truncated": status.changes_truncated,
                "unresolved_operations": status.unresolved_operations,
            }

        with self.registry.admit(0) as storage:
            service = WorkspaceFileService(storage.workspace_root, None, lambda _: spec)
            try:
                with service.open_read(spec.materialization_operation_id) as (files, binding):
                    if name in WORKSPACE_EDIT_SCHEMAS:
                        return prepare_workspace_edit(files, binding, name, query)
                    if name in WORKSPACE_INSPECT_SCHEMAS:
                        return inspect_workspace_tool(files, binding, name, query)
                    return read_workspace_code(files, binding, name, query)
            finally:
                service.close()

    def read_candidate_code(self, spec, name, query):
        from .engineering_verification import read_candidate_code

        return read_candidate_code(self, spec, name, query)

    def development_environment(self, operation_id):
        return self._development.execute(operation_id)

    def cancel_development_environment(self, environment_id: str, *, control_command_id: str):
        return self._development.cancel_environment(
            environment_id, control_command_id=control_command_id, client=self.client,
        )

    def preview_environment(self, operation_id):
        from .engineering_previews import execute_preview

        return execute_preview(self, operation_id)

    def preview_maintenance(self):
        from modules.integration.check_execution import maintain_verification_cleanup
        from modules.releases.validation import maintain_release_validation_cleanup
        from .engineering_previews import maintain_previews

        return {
            **maintain_previews(self),
            "verification_cleanups": maintain_verification_cleanup(self),
            "release_validation_cleanups": maintain_release_validation_cleanup(self),
        }

    def close(self):
        self._development.close()

    def _admitted(self, operation_id, kind, binding):
        self.registry.current_storage()

    @staticmethod
    def runtime_scope_for(binding):
        return workspace_runtime_scope_id(binding)

    def _source_spec(self, operation_id):
        self.registry.current_storage()
        return self.repositories.resolve_import_operation(operation_id)

    def _intent(self, operation_id):
        with UnitOfWork(self.control_engine) as uow:
            return resolve_workspace_operation_in_uow(uow, operation_id, reconciliation=True)[0]

    @contextmanager
    def _git(self, storage, project_id, task_id=None, *, source_id=None):
        with UnitOfWork(self.control_engine) as uow:
            query = select(repositories).where(repositories.c.project_id == project_id)
            if source_id is not None:
                query = query.where(repositories.c.repository_id == source_id)
            rows = uow.connection.execute(query).mappings().all()
            if not rows or (source_id is not None and len(rows) != 1):
                raise WorkspaceFileError("git_source_record_invalid")
            sources = []
            for row in rows:
                source = RegisteredGitSource.model_validate(row["source_json"])
                if workspace_metadata_digest(source) != row["source_digest"]:
                    raise WorkspaceFileError("git_source_record_invalid")
                if task_id is not None:
                    source = task_source(uow.connection, task_id, source)
                sources.append(source)
        git = GitObjectStore(storage.git_root)
        try:
            for source in sources:
                git.register_source(source)
            yield git
        finally:
            git.close()

    @contextmanager
    def _git_for_source(self, storage, source: RegisteredGitSource):
        git = GitObjectStore(storage.git_root)
        try:
            git.register_source(source)
            yield git
        finally:
            git.close()

    def source_import(self, operation_id):
        if operation_id.startswith("source-push-"):
            from modules.repositories.push import execute_source_push

            return execute_source_push(self, operation_id)
        from modules.repositories.git_url_import import ExternalGitImportSpec, ExternalGitSourceImporter

        with self.registry.admit(MAX_SOURCE_BYTES) as storage:
            try:
                spec = self._source_spec(operation_id)
            except SourceImportAlreadyFailed as error:
                return _result(operation_id, "failed", str(error))
            if not isinstance(spec, ExternalGitImportSpec):
                raise WorkspaceFileError("source_import_spec_invalid")
            importer = ExternalGitSourceImporter(storage.git_root, self._source_spec)
            try:
                try:
                    status = importer.import_repository(operation_id)
                except WorkspaceFileError as error:
                    return _result(operation_id, "unknown", error.code)
                if status.state == "failed":
                    code = self.repositories.finish_failed_git_import(operation_id, importer)
                    return _result(operation_id, "failed", code)
                if status.state != "published":
                    return _result(operation_id, "unknown", status.reason_code or "source_import_unsettled")
                try:
                    registered = self.repositories.finish_import(operation_id, importer)
                except SourceImportVerificationError as error:
                    return _result(operation_id, "failed", str(error))
                return _result(
                    operation_id, "registered", "source_import_registered",
                    registration=registered.model_dump(mode="json"),
                )
            finally:
                importer.close()

    def _materialize(self, storage, git, operation_id, intent):
        reconcile = lambda value: self.workspaces.resolve_materialization_operation(value, reconciliation=True)
        store = WorkfileStore(storage.workspace_root, git, reconcile)
        try:
            root = PrivateRoot(storage.workspace_root)
            try:
                with root.exclusive() as directory:
                    present = exists_at(directory, _storage_id(intent.result.binding))
                    unfinished = any(name.startswith("stage-") for name in os.listdir(directory))
            finally:
                root.close()
            if not present:
                if unfinished:
                    return _result(operation_id, "unknown", "workspace_materialization_pending_reconciliation")
                store.close()
                store = WorkfileStore(storage.workspace_root, git, self.workspaces.resolve_materialization_operation)
                binding = self.workspaces.resolve_materialization_operation(operation_id)
                store.materialize(binding, operation_id)
                store.close()
                store = WorkfileStore(storage.workspace_root, git, reconcile)
            value = self.workspaces.finish_materialization(operation_id, store)
            return _result(operation_id, "registered", "workspace_materialization_registered",
                           registration=value.model_dump(mode="json"))
        finally:
            store.close()

    def _mutate(self, storage, git, operation_id):
        reconcile = lambda value: self.workspaces.resolve_mutation_operation(value, reconciliation=True)
        service = WorkspaceFileService(storage.workspace_root, git, reconcile)
        try:
            status = service.query(operation_id)
            if status.state == "not_found":
                service.close()
                service = WorkspaceFileService(storage.workspace_root, git, self.workspaces.resolve_mutation_operation)
                service.apply(operation_id)
                service.close()
                service = WorkspaceFileService(storage.workspace_root, git, reconcile)
                status = service.query(operation_id)
            if status.state not in {"applied", "not_applied"}:
                return _result(operation_id, "unknown", status.reason_code or "workspace_mutation_unsettled")
            value = self.workspaces.finish_mutation(operation_id, service)
            return _result(operation_id, "registered", "workspace_mutation_registered",
                           registration=value.model_dump(mode="json"))
        finally:
            service.close()

    def _candidate_store(self, storage, git, intent, *, reconciliation):
        def resolve_scope(scope_id):
            self.registry.current_storage()
            spec = self.workspaces.resolve_candidate_operation(intent.result.operation_id)
            if scope_id != spec.runtime_scope_id or scope_id != self.runtime_scope_for(spec.binding):
                raise WorkspaceFileError("workspace_runtime_scope_mismatch")
            readers = self._development.registered_readers(spec.binding)
            return WorkspaceWriterScope(scope_id=scope_id, binding=spec.binding,
                service_instance_id=self.instance_id, service_pid=os.getpid(),
                service_start_ticks=process_start_ticks(os.getpid()), readers=readers)

        resolver = lambda value: self.workspaces.resolve_candidate_operation(value, reconciliation=reconciliation)
        return CandidateStore(storage.workspace_root, git, resolver, CandidateFreezeController(resolve_scope))

    def _candidate(self, storage, git, operation_id, intent):
        store = self._candidate_store(storage, git, intent, reconciliation=True)
        try:
            status = store.query(operation_id)
            if status.state == "not_found":
                store.close()
                store = self._candidate_store(storage, git, intent, reconciliation=False)
                store.capture(operation_id)
                store.close()
                store = self._candidate_store(storage, git, intent, reconciliation=True)
                status = store.query(operation_id)
            if status.state != "captured":
                return _result(operation_id, "unknown", status.reason_code or "workspace_candidate_unsettled")
            value = self.workspaces.finish_candidate(operation_id, store)
            return _result(operation_id, "registered", "workspace_candidate_registered",
                           registration=value.model_dump(mode="json"))
        finally:
            store.close()

    def apply_workspace_mutation_sync(self, operation_id: str) -> dict:
        """同步落盘单文件修改，完成本地原子写入并在数据库登记最新工作区版本与事件。"""
        with self.registry.admit(MAX_SOURCE_BYTES) as storage:
            intent = self._intent(operation_id)
            if intent.result.kind != "mutate":
                raise WorkspaceFileError("workspace_operation_kind_invalid")
            with self._git(
                storage,
                intent.result.binding.project_id,
                intent.result.task_id,
                source_id=intent.result.binding.source_id,
            ) as git:
                return self._mutate(storage, git, operation_id)

    def workspace_operation(self, operation_id):
        if operation_id.startswith("workspace-handoff-"):
            from .engineering_handoffs import execute_handoff

            return execute_handoff(self, operation_id)
        with self.registry.admit(MAX_SOURCE_BYTES) as storage:
            intent = self._intent(operation_id)
            with self._git(
                storage, intent.result.binding.project_id, intent.result.task_id,
                source_id=intent.result.binding.source_id,
            ) as git:
                kind = intent.result.kind
                if kind == "materialize":
                    return self._materialize(storage, git, operation_id, intent)
                if kind == "mutate":
                    return self._mutate(storage, git, operation_id)
                if kind == "candidate":
                    return self._candidate(storage, git, operation_id, intent)
                raise WorkspaceFileError("workspace_operation_kind_invalid")

    def stage_mutation_content(self, content: bytes):
        """Internal authenticated adapter: stage before accepting the digest-only intent."""
        payloads = importlib.import_module("services.dev-runner.engineering_payloads")
        return payloads.stage_mutation_content(self.registry, content)

    def _load_mutation_content(self, operation_id):
        storage = self.registry.current_storage()
        intent = self._intent(operation_id)
        replacement = intent.request.replacement
        if intent.request.kind != "mutate" or replacement is None:
            raise WorkspaceFileError("workspace_mutation_content_invalid")
        payloads = importlib.import_module("services.dev-runner.engineering_payloads")
        return payloads.load_mutation_content(storage, replacement)

    def build(self, operation_id, *, recovery_runner_id=None):
        from .engineering_build import execute_build

        return execute_build(self, operation_id, recovery_runner_id=recovery_runner_id)

    def inspect_build(self, operation_id, *, control_command_id=None):
        from .engineering_build import inspect_build

        return inspect_build(self, operation_id, control_command_id=control_command_id)

    def request_build_stop(self, operation_id, *, executor_generation, control_command_id):
        from .engineering_build import request_build_stop

        return request_build_stop(self, operation_id, executor_generation=executor_generation,
                                  control_command_id=control_command_id)

    def build_definition(self, snapshot, acceptance_ref):
        from .engineering_build import definition_for_snapshot

        return definition_for_snapshot(self, snapshot, acceptance_ref)

    def build_definition_for_revision(
        self,
        project_id: str,
        source_revision_id: str,
        *,
        platform: str = "linux/amd64",
        network_mode: str = "online_cached",
        build_args=None,
    ):
        from .engineering_build import definition_for_source_revision

        return definition_for_source_revision(
            self,
            project_id,
            source_revision_id,
            platform=platform,
            network_mode=network_mode,
            build_args=build_args,
        )

    def read_build_result(self, record, **query):
        from .engineering_build import read_build_result

        return read_build_result(self, record, **query)

    def merge_operation(self, operation_id):
        from modules.integration.merge_execution import execute_merge

        return execute_merge(self, operation_id)

    def subagent_bridge(self) -> SubagentWorkspaceBridge:
        return SubagentWorkspaceBridge(self)


class SubagentWorkspaceBridge:
    """为写代码子 Agent 封装隔离工作区初始化、差异统计与三方合并规划。"""

    def __init__(self, runtime: EngineeringRuntime) -> None:
        self._runtime = runtime

    @contextmanager
    def _open_source(self, spec: WorkspaceReadSpec, *, requested_bytes: int):
        binding = spec.binding
        with self._runtime.registry.admit(requested_bytes) as storage:
            with self._runtime._git(
                storage, binding.project_id, binding.task_id, source_id=binding.source_id,
            ) as git:
                source = git.resolve_source(binding.project_id, binding.source_id, binding.source_revision)
                yield storage, git, source

    @staticmethod
    def _observe_manifest_digest(workspace_root, spec: WorkspaceReadSpec) -> str:
        service = WorkspaceFileService(workspace_root, None, lambda _: spec)
        try:
            with service.open_read(spec.materialization_operation_id) as (files, _):
                return observe(files).digest
        finally:
            service.close()

    def prepare_subagent_workspace(
        self,
        *,
        materialize_operation_id: str,
        parent_spec: WorkspaceReadSpec | None,
        child_spec_loader: Callable[[], WorkspaceReadSpec],
        branch_name: str,
        base_from: SubagentBaseSource,
    ) -> SubagentWorkspacePrepared:
        res = self._runtime.workspace_operation(materialize_operation_id)
        if res.get("state") != "registered":
            raise WorkspaceFileError(res.get("code") or "workspace_materialization_unconfirmed")
        child_spec = child_spec_loader()
        with self._open_source(child_spec, requested_bytes=MAX_SOURCE_BYTES) as (storage, git, source):
            if base_from == "parent_current" and parent_spec is not None:
                seed_subagent_workspace_from_parent(storage.workspace_root, parent_spec, child_spec)
                base_commit, manifest_digest = snapshot_workspace_to_branch(
                    storage.workspace_root,
                    git,
                    source,
                    child_spec,
                    branch_name=branch_name,
                    parent_commit=child_spec.binding.base_commit,
                    label="seed-from-parent",
                )
            else:
                base_commit = create_subagent_branch_ref(
                    git,
                    source,
                    branch_name=branch_name,
                    target_commit=child_spec.binding.base_commit,
                )
                manifest_digest = self._observe_manifest_digest(storage.workspace_root, child_spec)
        return SubagentWorkspacePrepared(
            branch_name=branch_name,
            base_commit=base_commit,
            manifest_digest=manifest_digest,
        )

    def list_changed_files(
        self,
        *,
        child_spec: WorkspaceReadSpec,
        base_commit: str,
    ) -> tuple[str, ...]:
        with self._open_source(child_spec, requested_bytes=0) as (storage, git, source):
            return diff_workspace_against_commit(storage.workspace_root, git, source, child_spec, base_commit)

    def plan_three_way_merge(
        self,
        *,
        base_commit: str,
        parent_spec: WorkspaceReadSpec,
        child_spec: WorkspaceReadSpec,
        child_branch: str,
    ) -> ThreeWayMergePlan:
        with self._open_source(child_spec, requested_bytes=MAX_SOURCE_BYTES) as (storage, git, source):
            return compute_three_way_merge(
                storage.workspace_root,
                git,
                source,
                base_commit=base_commit,
                parent_spec=parent_spec,
                child_spec=child_spec,
                child_branch=child_branch,
            )


def create_engineering_runtime(pools, registration=None, *, development_controller_factory=None, client=None):
    from modules.sandboxes.preview_environments import installation_descriptor

    selected = registry_module.load_registration() if registration is None else registration
    return EngineeringRuntime(
        pools.normal, pools.control, registry_module.EngineeringRegistry(selected),
        development_controller_factory=development_controller_factory, client=client,
        preview_installation=installation_descriptor(),
    )
