"""统一的可写范围 Glob 校验、匹配与项目策略解析。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.engine import Connection

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import read_registered_reference
from packages.contracts.p1.project_descriptor import ProjectDescriptor, match_workspace_glob
from packages.contracts.p1.task_facts import (
    DEFAULT_PROTECTED_GLOBS,
    ResourcePolicyMetadata,
    validate_writable_glob,
)
from packages.contracts.p1.task_requests import TaskDeclaration
from packages.contracts.p2.work_plan import Assignment

_ALLOWED_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
_FORBIDDEN_PATH_SEGMENTS = frozenset({".git", ".gitmodules", ".lfsconfig"})


def _has_wildcard(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


def _match_glob(path: str, pattern: str) -> bool:
    if not path or not pattern:
        return False
    if pattern in ("**", "**/*"):
        return True
    if "**/" in pattern:
        prefix, suffix = pattern.split("**/", 1)
        if prefix and not path.startswith(prefix):
            return False
        rest = path[len(prefix):]
        parts = rest.split("/")
        return any(_match_glob("/".join(parts[i:]), suffix) for i in range(len(parts)))
    return match_workspace_glob(path, pattern)


def path_matches_any(path: str, globs: Sequence[str]) -> bool:
    """判断相对路径是否命中任意一条 POSIX glob 规则。"""
    if not path or not globs:
        return False
    return any(_match_glob(path, pattern) for pattern in globs)


def _is_env_wildcard(pattern_cf: str) -> bool:
    return pattern_cf in {"**/.env.*", ".env.*"} or pattern_cf.endswith("/.env.*")


def _is_protected(path: str, protected_globs: Sequence[str]) -> bool:
    path_cf = path.casefold()
    leaf = path_cf.rsplit("/", 1)[-1]
    is_template = leaf in _ALLOWED_ENV_TEMPLATES
    for pattern in protected_globs:
        pattern_cf = pattern.casefold()
        if is_template and _is_env_wildcard(pattern_cf):
            continue
        if _match_glob(path_cf, pattern_cf):
            return True
    return False


def _valid_relative_path(path: str) -> bool:
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or "\\" in path
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
    ):
        return False
    parts = path.split("/")
    return not any(
        part in {"", ".", ".."} or part.casefold() in _FORBIDDEN_PATH_SEGMENTS
        for part in parts
    )


def is_path_allowed(
    path: str,
    writable_globs: Sequence[str],
    protected_globs: Sequence[str] = DEFAULT_PROTECTED_GLOBS,
) -> bool:
    """受保护规则优先（放行 .env.example/.sample/.template），再判断是否命中可写 glob。"""
    if not _valid_relative_path(path) or not writable_globs:
        return False
    if _is_protected(path, protected_globs):
        return False
    return path_matches_any(path, writable_globs)


def _static_prefix_parts(pattern: str) -> tuple[str, ...]:
    parts: list[str] = []
    for segment in pattern.split("/"):
        if _has_wildcard(segment):
            break
        parts.append(segment)
    return tuple(parts)


def _static_tail(pattern: str) -> str:
    last = pattern.rsplit("/", 1)[-1]
    if last == "**":
        return ""
    last_wild = max((last.rfind(ch) for ch in "*?]"), default=-1)
    if last_wild < 0:
        return last
    return last[last_wild + 1:]


def globs_overlap(a: str, b: str) -> bool:
    """保守判断两条 glob 规则是否可能命中同一路径，用于多人分工防冲突。"""
    a_cf, b_cf = a.casefold(), b.casefold()
    if a_cf == b_cf:
        return True
    if a_cf in ("**", "**/*", "*") or b_cf in ("**", "**/*", "*"):
        return True
    a_wild, b_wild = _has_wildcard(a_cf), _has_wildcard(b_cf)
    if not a_wild and not b_wild:
        return False
    if not a_wild:
        return _match_glob(a_cf, b_cf)
    if not b_wild:
        return _match_glob(b_cf, a_cf)
    pa, pb = _static_prefix_parts(a_cf), _static_prefix_parts(b_cf)
    common = min(len(pa), len(pb))
    if pa[:common] != pb[:common]:
        return False
    ta, tb = _static_tail(a_cf), _static_tail(b_cf)
    if ta and tb and not (ta.endswith(tb) or tb.endswith(ta)):
        return False
    return True


def _glob_covered_by_one(sub: str, parent: str) -> bool:
    if sub == parent or parent in ("**", "**/*", "*"):
        return True
    if not _has_wildcard(sub):
        return _match_glob(sub, parent)
    if not _has_wildcard(parent):
        return False
    if parent.endswith("/**"):
        base = parent[:-3]
        if not _has_wildcard(base):
            return sub == base or sub.startswith(base + "/")
    if "**/" in parent:
        p_prefix, p_suffix = parent.split("**/", 1)
        if p_prefix and not sub.startswith(p_prefix):
            return False
        if p_suffix == "*":
            return True
        if sub.endswith("/" + p_suffix) or sub == p_prefix + p_suffix:
            return True
        if p_suffix.startswith("*") and not _has_wildcard(p_suffix[1:]) and sub.endswith(p_suffix[1:]):
            return True
    if parent.startswith("*") and not _has_wildcard(parent[1:]) and sub.endswith(parent[1:]):
        return True
    return False


def glob_covered_by(sub: str, parents: Sequence[str]) -> bool:
    """判断子 glob 规则是否完全被父级可写规则覆盖。"""
    if not sub or not parents:
        return False
    return any(_glob_covered_by_one(sub, parent) for parent in parents)


def is_glob_allowed(
    pattern: str,
    writable_globs: Sequence[str],
    protected_globs: Sequence[str] = DEFAULT_PROTECTED_GLOBS,
) -> bool:
    """校验一条可写规则（精确路径或 glob）是否处于允许范围且未完全落入保护区。"""
    try:
        validate_writable_glob(pattern)
    except ValueError:
        return False
    if not _has_wildcard(pattern):
        return is_path_allowed(pattern, writable_globs, protected_globs)
    if not glob_covered_by(pattern, writable_globs):
        return False
    protected_cf = tuple(item.casefold() for item in protected_globs)
    if glob_covered_by(pattern.casefold(), protected_cf):
        return False
    return True


def _merge_protected_globs(
    descriptor: ProjectDescriptor | None,
    *,
    prefix: str = "",
) -> tuple[str, ...]:
    merged: list[str] = list(DEFAULT_PROTECTED_GLOBS)
    seen = {item.casefold() for item in merged}
    if descriptor is not None:
        for raw in descriptor.all_protected_path_globs():
            pattern = raw if (not prefix or raw.startswith(("**/", "*."))) else prefix + raw
            key = pattern.casefold()
            if key not in seen:
                seen.add(key)
                merged.append(pattern)
    return tuple(merged)


def project_writable_globs(
    descriptor: ProjectDescriptor | None,
    requested: Sequence[str] | None = None,
    *,
    app_directory: str = ".",
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """解析项目可写与受保护 glob 列表。未指定时按描述符默认或全仓可写 **/*。"""
    prefix = "" if app_directory == "." else app_directory + "/"
    protected_globs = _merge_protected_globs(descriptor, prefix=prefix)
    if descriptor is not None and descriptor.mutable_path_globs:
        descriptor_globs = tuple(prefix + item for item in descriptor.mutable_path_globs)
    else:
        descriptor_globs = (prefix + "**",) if prefix else ("**/*",)
    if not requested:
        return descriptor_globs, protected_globs
    seen: set[str] = set()
    validated: list[str] = []
    for pattern in requested:
        key = pattern.casefold()
        if (
            key in seen
            or (prefix and not pattern.startswith(prefix))
            or not is_glob_allowed(pattern, descriptor_globs, protected_globs)
        ):
            raise ValueError("project_writable_path_not_allowed")
        seen.add(key)
        validated.append(pattern)
    return tuple(validated), protected_globs


def project_writable_paths(
    paths: Sequence[str],
    descriptor: ProjectDescriptor | None = None,
    *,
    app_directory: str = ".",
) -> tuple[str, ...]:
    """校验一组显式请求的路径或 glob，保留原顺序。"""
    if not paths:
        return ()
    globs, _ = project_writable_globs(descriptor, paths, app_directory=app_directory)
    return globs


def read_writable_policy(
    connection: Connection,
    project_id: str,
    declaration: TaskDeclaration,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """读取任务资源策略中的可写 glob 与受保护 glob。"""
    policy = read_registered_reference(connection, project_id, declaration.resource_scope_ref).metadata
    if not isinstance(policy, ResourcePolicyMetadata):
        raise TaskBoundaryError("declaration_reference_kind_mismatch")
    return policy.writable_globs, policy.protected_globs


def read_writable_paths(
    connection: Connection,
    project_id: str,
    declaration: TaskDeclaration,
) -> tuple[str, ...]:
    """读取任务声明允许修改的 glob 列表。"""
    return read_writable_policy(connection, project_id, declaration)[0]


def assigned_paths(project_globs: tuple[str, ...], assignment: Assignment | None) -> tuple[str, ...]:
    if assignment is None:
        return project_globs
    if not all(glob_covered_by(pattern, project_globs) for pattern in assignment.writable_globs):
        raise TaskBoundaryError("workspace_path_not_assigned")
    return assignment.writable_globs
