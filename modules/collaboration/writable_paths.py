"""登记时按本次提交的项目描述选定文件，后续分工只能缩小范围。"""

from sqlalchemy.engine import Connection

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import read_registered_reference
from modules.projects.deployment_inventory import restricted_path
from packages.contracts.p1.project_descriptor import ProjectDescriptor, is_path_mutable
from packages.contracts.p1.task_facts import ResourcePolicyMetadata
from packages.contracts.p1.task_requests import TaskDeclaration
from packages.contracts.p2.work_plan import Assignment


def project_writable_paths(
    paths: tuple[str, ...], descriptor: ProjectDescriptor | None = None, *, app_directory: str = ".",
) -> tuple[str, ...]:
    """请求类型已检查仓库相对路径。拒绝整次无效选择，保留用户选定的顺序。"""
    prefix = "" if app_directory == "." else app_directory + "/"
    seen = set()
    for path in paths:
        name = path.casefold()
        relative = path.removeprefix(prefix)
        if (not path.startswith(prefix) or name in seen or restricted_path(path)
                or {".git", ".gitmodules", ".lfsconfig", "acceptance"}.intersection(name.split("/"))
                or relative.casefold() in {"scripts/static_site/check.py", "scripts/node_pair/check.py"}
                or descriptor is not None and not is_path_mutable(relative, descriptor)):
            raise ValueError("project_writable_path_not_allowed")
        seen.add(name)
    return paths


def read_writable_paths(
    connection: Connection, project_id: str, declaration: TaskDeclaration,
) -> tuple[str, ...]:
    policy = read_registered_reference(connection, project_id, declaration.resource_scope_ref).metadata
    if not isinstance(policy, ResourcePolicyMetadata):
        raise TaskBoundaryError("declaration_reference_kind_mismatch")
    return policy.project_paths


def assigned_paths(project_paths: tuple[str, ...], assignment: Assignment | None) -> tuple[str, ...]:
    if assignment is None:
        return project_paths
    if not set(assignment.writable_paths).issubset(project_paths):
        raise TaskBoundaryError("workspace_path_not_assigned")
    return assignment.writable_paths
