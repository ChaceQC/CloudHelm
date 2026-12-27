"""单文件增删改同步落盘网关：服务端自动核对工作区状态、实时可写范围与幂等回执。"""

from __future__ import annotations

import difflib
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.tables import work_items
from modules.collaboration.writable_paths import is_path_allowed, read_writable_policy
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.commands import accept_workspace_command_in_uow
from modules.workspaces.operations import (
    REQUEST_SCHEMAS,
    pending_workspace_operations,
    read_workspace_operation,
    read_workspace_row,
)
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.receipts import read_workspace_registration
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.agent.workspace_edits import WorkspaceApplyPatch, WorkspaceCreateFile, WorkspaceDeleteFile
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.workspaces.requests import MutateWorkspaceFileRequest, WorkspaceCommandResult
from .admission import RunDisqualified, current_run
from .command_idempotency import agent_tool_idempotency_keys, find_agent_tool_command_in_uow
from .tool_errors import rejected_response


def _noop_enqueue(*_args, **_kwargs) -> None:
    return None


def _pending_operation_ids_for_workspace(connection, task_id: str, workspace_id: str) -> tuple[str, ...]:
    ids: list[str] = []
    for item in pending_workspace_operations(connection, task_id):
        operation_id = item.operation_ref.object_id
        intent, _ = read_workspace_operation(connection, operation_id)
        if intent.result.workspace_id == workspace_id:
            ids.append(operation_id)
    return tuple(ids)


def _check_writable_path_in_uow(connection, task, request, path: str) -> None:
    """读取任务策略和 work_items 最新可写范围，拒绝时明确区分受保护路径与越界路径。"""
    declaration = read_declaration(connection, task)
    policy_writable, policy_protected = read_writable_policy(connection, task["project_id"], declaration)
    row = connection.execute(
        select(work_items.c.run_requirements_json).where(
            work_items.c.task_id == task["task_id"],
            work_items.c.work_item_id == request.context.work_item_id,
        )
    ).mappings().one_or_none()
    requirements = (row["run_requirements_json"] if row is not None else None) or {}
    assignment = requirements.get("assignment") if isinstance(requirements, dict) else None

    if isinstance(assignment, dict) and assignment.get("writable_globs"):
        effective_writable = tuple(str(item) for item in assignment["writable_globs"])
    elif isinstance(requirements, dict) and requirements.get("writable_globs"):
        effective_writable = tuple(str(item) for item in requirements["writable_globs"])
    elif request.context.work_item_spec is not None and request.context.work_item_spec.writable_globs:
        effective_writable = tuple(request.context.work_item_spec.writable_globs)
    else:
        effective_writable = tuple(policy_writable)

    protected_list = list(policy_protected)
    seen_protected = {item.casefold() for item in protected_list}
    if request.context.work_item_spec is not None:
        for pattern in request.context.work_item_spec.protected_globs:
            if pattern.casefold() not in seen_protected:
                seen_protected.add(pattern.casefold())
                protected_list.append(pattern)
    effective_protected = tuple(protected_list)

    if not is_path_allowed(path, ("**/*",), effective_protected):
        raise TaskBoundaryError(
            "workspace_path_not_assigned",
            details={
                "path": path,
                "reason": "protected_path",
                "writable_globs": list(effective_writable),
                "hint": "该路径命中受保护文件规则（如 .env、密钥或受保护配置），禁止修改。",
            },
        )
    if (
        not is_path_allowed(path, policy_writable, effective_protected)
        or not is_path_allowed(path, effective_writable, effective_protected)
    ):
        raise TaskBoundaryError(
            "workspace_path_not_assigned",
            details={
                "path": path,
                "reason": "outside_writable_globs",
                "writable_globs": list(effective_writable),
                "hint": "目标路径不在当前工作项的 writable_globs 范围内，请检查允许修改的路径规则。",
            },
        )


def _fallback_edit_stats(
    name: str,
    query: WorkspaceCreateFile | WorkspaceApplyPatch | WorkspaceDeleteFile,
) -> dict[str, Any]:
    """幂等重放且未经历本地 prepare_edit 时，按请求参数估算统计字段。"""
    if name == "workspace.create_file":
        total = len(query.content_utf8.splitlines())
        return {"lines_added": total, "lines_removed": 0, "total_lines": total, "hunks_applied": 0}
    if name == "workspace.delete_file":
        return {"lines_added": 0, "lines_removed": 0, "total_lines": 0, "hunks_applied": 0}
    hunks = query.hunks()
    added = 0
    removed = 0
    for hunk in hunks:
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, hunk.old_text.splitlines(), hunk.new_text.splitlines(),
        ).get_opcodes():
            if tag in {"replace", "delete"}:
                removed += i2 - i1
            if tag in {"replace", "insert"}:
                added += j2 - j1
    return {"lines_added": added, "lines_removed": removed, "total_lines": None, "hunks_applied": len(hunks)}


def _build_applied_response(
    name: str,
    query: WorkspaceCreateFile | WorkspaceApplyPatch | WorkspaceDeleteFile,
    operation_id: str,
    registration,
    *,
    binding: WorkspaceBinding | None = None,
    edit_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    receipt = registration.receipt
    after_file = receipt.after_file
    effective_binding = binding if binding is not None else registration.binding_after
    stats = edit_summary if edit_summary is not None else _fallback_edit_stats(name, query)
    return {
        "status": "applied",
        "action": name,
        "workspace_id": query.workspace_id,
        "path": query.path,
        "operation_id": operation_id,
        "workspace_revision": effective_binding.workspace_revision,
        "write_generation": effective_binding.write_generation,
        "manifest_digest": receipt.after_manifest_digest,
        "file_digest": after_file.content_digest if after_file is not None else None,
        "lines_added": stats["lines_added"],
        "lines_removed": stats["lines_removed"],
        "total_lines": stats["total_lines"],
        "size_bytes": after_file.size_bytes if after_file is not None else 0,
        "hunks_applied": stats["hunks_applied"],
    }


def _reject_command_result(connection, task_id: str, query, accepted: WorkspaceCommandResult) -> dict[str, Any]:
    extra: dict[str, Any] = {"workspace_id": query.workspace_id, "path": query.path}
    if accepted.code in {
        "workspace_revision_conflict",
        "workspace_write_generation_conflict",
        "workspace_operation_pending",
    }:
        workspace = read_workspace_row(connection, query.workspace_id)
        binding = WorkspaceBinding.model_validate(workspace["binding_json"])
        extra["workspace_revision"] = binding.workspace_revision
        extra["write_generation"] = binding.write_generation
        if accepted.code == "workspace_operation_pending":
            extra["pending_operation_ids"] = list(
                _pending_operation_ids_for_workspace(connection, task_id, query.workspace_id)
            )
    return rejected_response(accepted.code, **extra)


class WorkspaceEditGateway:
    def __init__(self, engine, client, prepare_edit, stage_content, apply_edit=None):
        self.engine, self.client = engine, client
        self.prepare_edit, self.stage_content = prepare_edit, stage_content
        self.apply_edit = apply_edit

    def _lookup_previous_edit(self, uow, actor, task, name, query, prefix: str, key: str):
        """回查当前工具调用是否已受理：已落盘直接返回结果，未落盘返回待补齐的操作信息。"""
        previous = find_agent_tool_command_in_uow(
            uow,
            actor,
            task,
            prefix,
            key=key,
            expected_action="workspace.write",
            expected_schema=REQUEST_SCHEMAS["mutate"],
        )
        if previous is None:
            return None, None
        result = WorkspaceCommandResult.model_validate(previous.result)
        if result.kind != "mutate" or result.workspace_id != query.workspace_id:
            raise TaskBoundaryError("agent_tool_call_identity_conflict")
        if result.outcome != "accepted":
            return _reject_command_result(uow.connection, task["task_id"], query, result), None
        intent, _ = read_workspace_operation(uow.connection, result.operation_id)
        registration = read_workspace_registration(uow.connection, intent)
        if registration is not None:
            if registration.receipt.outcome != "applied":
                return rejected_response(
                    "workspace_file_not_applied",
                    workspace_id=query.workspace_id,
                    path=query.path,
                    operation_id=result.operation_id,
                ), None
            return _build_applied_response(name, query, result.operation_id, registration), None
        fallback_meta = (
            result.operation_id,
            result.command_id,
            result.workspace_id,
            result.version,
            result.request_digest,
        )
        return None, (result.operation_id, fallback_meta)

    def _enqueue_fallback(self, fallback_meta: tuple[str, str, str, int, str]) -> None:
        """同步落盘意外失败或结果未决时，立即补入 DBOS 队列防止操作悬挂。"""
        if self.client is None:
            return
        operation_id = fallback_meta[0]
        try:
            with UnitOfWork(self.engine) as uow:
                intent, _ = read_workspace_operation(uow.connection, operation_id)
                if read_workspace_registration(uow.connection, intent) is not None:
                    return
                engineering_enqueuer(self.client, "workspace")(uow, *fallback_meta)
        except Exception:
            pass

    def submit(
        self,
        run_id,
        tool_call_id,
        name,
        query: WorkspaceCreateFile | WorkspaceApplyPatch | WorkspaceDeleteFile,
    ):
        try:
            prefix, key = agent_tool_idempotency_keys(run_id, tool_call_id, [name, query.model_dump(mode="json")])
            is_delete = name == "workspace.delete_file"
            pending_op = None
            spec = None
            edit_summary: dict[str, Any] | None = None

            # 短事务 1：鉴权、幂等回查、未结操作检查、实时可写范围校验并获取当前读取规格。
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
                workspace = read_workspace_row(uow.connection, query.workspace_id)
                if (workspace["project_id"] != task["project_id"]
                        or workspace["task_id"] != task["task_id"]
                        or workspace["work_item_id"] != request.context.work_item_id):
                    raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                replayed, pending_op = self._lookup_previous_edit(uow, actor, task, name, query, prefix, key)
                if replayed is not None:
                    return replayed
                if pending_op is None:
                    if self.prepare_edit is None or self.apply_edit is None or (not is_delete and self.stage_content is None):
                        raise TaskBoundaryError("agent_workspace_editor_unavailable")
                    pending_ids = _pending_operation_ids_for_workspace(uow.connection, task["task_id"], query.workspace_id)
                    if pending_ids:
                        binding = WorkspaceBinding.model_validate(workspace["binding_json"])
                        raise TaskBoundaryError(
                            "workspace_operation_pending",
                            details={
                                "workspace_id": query.workspace_id,
                                "workspace_revision": binding.workspace_revision,
                                "write_generation": binding.write_generation,
                                "pending_operation_ids": list(pending_ids),
                            },
                        )
                    _check_writable_path_in_uow(uow.connection, task, request, query.path)
                    spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)

            if pending_op is None:
                # 事务外：读取当前磁盘内容、计算补丁与统计并暂存目标字节。
                try:
                    before, replacement, content, edit_summary = self.prepare_edit(spec, name, query)
                except WorkspaceFileError as error:
                    if (
                        error.code == "storage_path_unavailable"
                        and name == "workspace.create_file"
                        and not bool(getattr(query, "create_parents", False))
                    ):
                        missing_parent = query.path.rsplit("/", 1)[0] if "/" in query.path else ""
                        details = dict(error.details)
                        details.setdefault("path", query.path)
                        if missing_parent:
                            details.setdefault("missing_parent", missing_parent)
                        details.setdefault("hint", "父目录不存在，请传入 create_parents=true 自动创建缺失目录。")
                        raise WorkspaceFileError(error.code, details=details) from None
                    raise
                if replacement is not None and self.stage_content(content) != replacement.content_digest:
                    raise WorkspaceFileError("workspace_mutation_content_mismatch", details={"path": query.path})

                # 短事务 2：复核当前 Run 与工作区版本，登记命令但不走异步入队。
                with UnitOfWork(self.engine) as uow:
                    task, _, run, request, _ = current_run(uow, run_id)
                    actor = actor_for_command(uow, run["source_command_id"])
                    task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
                    replayed, pending_op = self._lookup_previous_edit(uow, actor, task, name, query, prefix, key)
                    if replayed is not None:
                        return replayed
                    if pending_op is None:
                        current_spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
                        if current_spec != spec:
                            raise TaskBoundaryError(
                                "workspace_revision_conflict",
                                details={
                                    "workspace_id": query.workspace_id,
                                    "workspace_revision": current_spec.binding.workspace_revision,
                                    "write_generation": current_spec.binding.write_generation,
                                },
                            )
                        value = MutateWorkspaceFileRequest(
                            expected_version=task["version"],
                            expected_control_revision=request.runtime_input.expected_task_control_revision,
                            expected_input_validity_revision=request.runtime_input.expected_input_validity_revision,
                            input_set_ref=request.context.input_set_ref,
                            expected_workspace_revision=spec.binding.workspace_revision,
                            expected_write_generation=spec.binding.write_generation,
                            expected_manifest_digest=edit_summary["current_manifest_digest"],
                            action="delete" if is_delete else "write",
                            path=query.path,
                            expected_file=before,
                            replacement=replacement,
                            create_parents=bool(getattr(query, "create_parents", False)) and not is_delete,
                        )
                        accepted = accept_workspace_command_in_uow(
                            uow,
                            actor,
                            task["task_id"],
                            value,
                            idempotency_key=key,
                            workspace_id=query.workspace_id,
                            enqueue_operation=_noop_enqueue,
                        ).body
                        if accepted.outcome != "accepted":
                            return _reject_command_result(uow.connection, task["task_id"], query, accepted)
                        operation_id = accepted.operation_id
                        fallback_meta = (
                            accepted.operation_id,
                            accepted.command_id,
                            accepted.workspace_id,
                            accepted.version,
                            accepted.request_digest,
                        )
                    else:
                        operation_id, fallback_meta = pending_op
            else:
                operation_id, fallback_meta = pending_op

            if self.apply_edit is None:
                self._enqueue_fallback(fallback_meta)
                raise TaskBoundaryError("agent_workspace_editor_unavailable")

            # 同步落盘：直接原子写入并注册工作区版本；若出现意外异常，立刻入队兜底再抛出。
            try:
                apply_result = self.apply_edit(operation_id)
            except Exception:
                self._enqueue_fallback(fallback_meta)
                raise

            if isinstance(apply_result, dict) and apply_result.get("state") != "registered":
                self._enqueue_fallback(fallback_meta)
                return rejected_response(
                    apply_result.get("code") or "workspace_mutation_unsettled",
                    workspace_id=query.workspace_id,
                    path=query.path,
                    operation_id=operation_id,
                )

            with UnitOfWork(self.engine) as uow:
                current_run(uow, run_id)
                intent, _ = read_workspace_operation(uow.connection, operation_id)
                registration = read_workspace_registration(uow.connection, intent)
                if registration is not None:
                    if registration.receipt.outcome != "applied":
                        return rejected_response(
                            "workspace_file_not_applied",
                            workspace_id=query.workspace_id,
                            path=query.path,
                            operation_id=operation_id,
                        )
                    workspace = read_workspace_row(uow.connection, query.workspace_id)
                    latest_binding = WorkspaceBinding.model_validate(workspace["binding_json"])
                    return _build_applied_response(
                        name,
                        query,
                        operation_id,
                        registration,
                        binding=latest_binding,
                        edit_summary=edit_summary,
                    )

            self._enqueue_fallback(fallback_meta)
            return rejected_response(
                "workspace_mutation_unsettled",
                workspace_id=query.workspace_id,
                path=query.path,
                operation_id=operation_id,
            )
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            extra: dict[str, Any] = {"workspace_id": query.workspace_id}
            if "path" not in getattr(error, "details", {}):
                extra["path"] = query.path
            return rejected_response(error, **extra)
