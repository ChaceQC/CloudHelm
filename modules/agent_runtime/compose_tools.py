"""Read-only workspace inspection tools: Compose preflight validation and dependency update planning."""

from __future__ import annotations

from database.uow import UnitOfWork
from modules.common.text_safety import secret_context_path
from modules.common.errors import TaskBoundaryError
from modules.compose.compose_compiler import validate_compose_source
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.compose.deployment_inventory import is_env_template_path, parse_env_template_text
from modules.workspaces.operations import read_workspace_row
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import read_regular
from modules.workspaces.workspace_views import file_parent, observe
from packages.contracts.agent.workspace_sandbox import ComposeValidate, WorkspaceDependencyPlan
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    PROJECT_DESCRIPTOR_SCHEMA_HINT,
    diagnose_project_descriptor_bytes,
    parse_project_descriptor_bytes,
)
from packages.contracts.workspaces.git import WorkspaceBinding, content_digest
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run

COMPOSE_SCHEMA_HINT = (
    "CloudHelm Compose（cloudhelm.compose-r3）规范要点：\n"
    "- 顶层允许字段：name、services、networks、volumes、configs、secrets、x-cloudhelm（不要写 version）。\n"
    "- 每个服务只写 build 或 image 其一（不可同时填写，不支持 container_name）；build 仅支持相对路径或 {context, dockerfile, target?, args?}。\n"
    "- 端口映射仅允许绑定本机回环：'127.0.0.1:<host>:<container>'（宿主机端口避开常用端口，优先 18080～28080）。\n"
    "- 无动态参数、密钥或托管配置文件时可直接省略整个 x-cloudhelm 段；"
    "需要时 x-cloudhelm 顶层仅允许 contract（'cloudhelm.compose-r3'）、parameters、secret_refs、config_files、workloads（没有 services/entry_service/project 字段）。\n"
    "- parameters/secret_refs/config_files 槽位内用 services: [<服务名>, ...] 绑定服务；敏感环境变量使用 ${VAR} 并在 secret_refs 声明，禁止明文。"
)


def _read_optional_file(files: int, observed, path: str, limit: int = 65536) -> tuple[bytes | None, str | None]:
    entry = next((item for item in observed.manifest.files if item.path == path), None)
    if entry is None:
        return None, None
    if entry.size_bytes > limit:
        raise WorkspaceFileError("workspace_code_file_too_large")
    with file_parent(files, path) as (parent, leaf):
        data = read_regular(parent, leaf, limit)
    if content_digest(data) != entry.content_digest:
        raise WorkspaceFileError("workspace_file_changed")
    return data, entry.content_digest


def inspect_workspace_tool(files: int, binding: WorkspaceBinding, name: str, query) -> dict:
    """Execute read-only Compose validation or dependency manifest inspection inside the locked workspace."""
    observed = observe(files)
    manifest_digest = observed.digest
    if query.expected_manifest_digest is not None and query.expected_manifest_digest != manifest_digest:
        raise WorkspaceFileError("workspace_manifest_mismatch")
    descriptor_bytes, _ = _read_optional_file(files, observed, DESCRIPTOR_FILENAME, limit=32 * 1024)
    if descriptor_bytes is None:
        return {
            "status": "rejected",
            "code": "project_descriptor_required",
            "message": f"Missing {DESCRIPTOR_FILENAME} in workspace root; declare a project descriptor before running this tool.",
            "schema_hint": PROJECT_DESCRIPTOR_SCHEMA_HINT,
        }
    try:
        descriptor = parse_project_descriptor_bytes(descriptor_bytes)
    except ValueError:
        diagnostics = diagnose_project_descriptor_bytes(descriptor_bytes)
        return {
            "status": "rejected",
            "code": "workspace_project_descriptor_invalid",
            "diagnostics": diagnostics,
            "schema_hint": PROJECT_DESCRIPTOR_SCHEMA_HINT,
        }
    base = {"binding": binding.model_dump(mode="json"), "manifest_digest": manifest_digest}
    if name == "compose.validate":
        if query.source_text is not None:
            source_text = query.source_text
            target_path = None
        else:
            target_path = query.path or descriptor.compose_path
            if secret_context_path(target_path):
                raise WorkspaceFileError("workspace_code_secret_path")
            raw, _ = _read_optional_file(files, observed, target_path, limit=65536)
            if raw is None:
                raise WorkspaceFileError("workspace_code_file_not_found")
            try:
                source_text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise WorkspaceFileError("workspace_code_not_text") from None
        template_hints = []
        for entry in sorted(observed.manifest.files, key=lambda item: item.path):
            if not is_env_template_path(entry.path) or entry.size_bytes > 65536:
                continue
            try:
                tpl_bytes, _ = _read_optional_file(files, observed, entry.path, limit=65536)
            except WorkspaceFileError:
                continue
            if tpl_bytes is None or b"\x00" in tpl_bytes:
                continue
            try:
                tpl_text = tpl_bytes.decode("utf-8")
            except UnicodeDecodeError:
                continue
            hint, _ = parse_env_template_text(entry.path, tpl_text)
            template_hints.append(hint)
        report = validate_compose_source(
            source_text,
            allow_build=query.allow_build,
            descriptor=descriptor,
            template_hints=tuple(template_hints),
        )
        result = {**base, "path": target_path, "report": report.model_dump(mode="json", exclude={"spec"})}
        if not report.valid:
            result["compose_schema_hint"] = COMPOSE_SCHEMA_HINT
        return result
    if name == "workspace.dependency_plan":
        items = []
        for entry in descriptor.dependency_manifests:
            manifest_entry = next((f for f in observed.manifest.files if f.path == entry.manifest_path), None)
            lock_entry = (
                next((f for f in observed.manifest.files if f.path == entry.lock_path), None)
                if entry.lock_path is not None
                else None
            )
            items.append({
                "ecosystem": entry.ecosystem,
                "manifest_path": entry.manifest_path,
                "manifest_present": manifest_entry is not None,
                "manifest_digest": None if manifest_entry is None else manifest_entry.content_digest,
                "lock_path": entry.lock_path,
                "lock_present": lock_entry is not None,
                "lock_digest": None if lock_entry is None else lock_entry.content_digest,
                "offline_install_policy": (
                    "controlled_offline_cache_refresh_required"
                    if manifest_entry is not None and (entry.lock_path is None or lock_entry is not None)
                    else "manifest_or_lock_missing"
                ),
            })
        return {
            **base,
            "project_kind": descriptor.project_kind,
            "entry_service": descriptor.effective_entry_service(),
            "services": sorted(descriptor.services),
            "mutable_path_globs": list(descriptor.mutable_path_globs),
            "dependencies": items,
            "guidance": (
                "Do not run network package installs inside the isolated sandbox. "
                "Update manifest/lock declarations cleanly and submit for controlled offline dependency cache refresh."
            ),
        }
    raise WorkspaceFileError("workspace_inspect_tool_unknown")


class WorkspaceInspectGateway:
    def __init__(self, engine, reader):
        self.engine, self.reader = engine, reader

    def query(self, run_id, name, query: ComposeValidate | WorkspaceDependencyPlan):
        try:
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                workspace = read_workspace_row(uow.connection, query.workspace_id)
                if (workspace["project_id"] != task["project_id"]
                        or workspace["task_id"] != task["task_id"]
                        or workspace["work_item_id"] != request.context.work_item_id):
                    raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                actor = actor_for_command(uow, run["source_command_id"])
                spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
                if self.reader is None:
                    raise TaskBoundaryError("agent_workspace_reader_unavailable")
            try:
                result = self.reader(spec, name, query)
            finally:
                with UnitOfWork(self.engine) as uow:
                    task, _, run, _, _ = current_run(uow, run_id)
                    actor = actor_for_command(uow, run["source_command_id"])
                    if workspace_read_spec_in_uow(uow, actor, query.workspace_id) != spec:
                        raise TaskBoundaryError("workspace_revision_conflict")
            return result
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return {"status": "rejected", "code": error.code}
