"""从已登记提交中发现应用和部署文件，只读取根目录的项目描述。"""

import json
import re
from collections.abc import Callable
from pathlib import PurePosixPath

from pydantic import ValidationError

from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p1.deployment_requirements import DeploymentInventory, DeploymentIssue
from packages.contracts.p1.project_descriptor import (
    DESCRIPTOR_FILENAME, MAX_DESCRIPTOR_BYTES, ProjectDelivery, ProjectDescriptor,
)
from packages.contracts.p1.workspace_git import GitFile


_COMPOSE = re.compile(r"(?:docker-)?compose(?:[._-].+)?\.ya?ml")
_DEPENDENCIES = {
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
    "pyproject.toml", "uv.lock", "poetry.lock", "pdm.lock", "pipfile", "pipfile.lock", "setup.py", "setup.cfg",
    "cargo.toml", "cargo.lock", "go.mod", "go.sum", "gemfile", "gemfile.lock", "composer.json", "composer.lock",
    "pom.xml", "build.gradle", "build.gradle.kts", "gradle.lockfile", "packages.lock.json",
}
_FIELD_ERRORS = {
    "missing": "缺少必填字段。",
    "extra_forbidden": "当前项目描述不支持这个字段。",
    "literal_error": "请使用项目描述支持的枚举值。",
    "tuple_type": "此处需要一个数组。",
    "model_type": "此处需要一个 JSON 对象。",
    "string_type": "此处需要字符串。",
    "int_type": "此处需要整数。",
    "bool_parsing": "此处需要布尔值。",
    "too_long": "数组中的项目过多。",
    "string_too_long": "字符串过长。",
    "string_too_short": "字符串不能为空。",
    "greater_than_equal": "数值小于允许的最小值。",
    "less_than_equal": "数值超过允许的最大值。",
    "value_error": "请检查相对路径或匹配规则，不能指向仓库外。",
}


def _issue(code: str, message: str, field: str = "$") -> DeploymentIssue:
    return DeploymentIssue(source="project", path=DESCRIPTOR_FILENAME, field=field, code=code, message=message)


def _read_descriptor(
    entry: GitFile | None, read_file: Callable[[GitFile], bytes], issues: list[DeploymentIssue],
) -> tuple[str, ProjectDescriptor | None]:
    if entry is None:
        issues.append(_issue("descriptor_missing", "请在仓库根目录补充 cloudhelm.project.json。"))
        return "missing", None
    if entry.size_bytes > MAX_DESCRIPTOR_BYTES:
        issues.append(_issue("descriptor_too_large", "项目描述超过 32 KiB，请精简后再检查。"))
        return "invalid", None
    try:
        raw = read_file(entry)
    except (WorkspaceFileError, OSError):
        issues.append(_issue("descriptor_restricted", "无法读取项目描述，请检查仓库访问权限和存储状态。"))
        return "restricted", None
    try:
        data = json.loads(raw.decode("utf-8"))
        return "valid", ProjectDescriptor.model_validate(data)
    except UnicodeDecodeError:
        issues.append(_issue("descriptor_encoding", "请将项目描述保存为 UTF-8 编码。"))
    except json.JSONDecodeError as error:
        issues.append(_issue("descriptor_invalid_json", f"JSON 语法错误，位置在第 {error.lineno} 行第 {error.colno} 列。"))
    except ValidationError as error:
        for item in error.errors(include_input=False, include_context=False, include_url=False):
            field = ".".join(str(part) for part in item["loc"]) or "$"
            reason = _FIELD_ERRORS.get(item["type"], "字段格式不符合项目描述的要求。")
            if field.startswith("delivery") and item["type"] == "value_error":
                reason = "请检查数据库模式与服务的对应关系，并确认检查编号没有重复。"
            issues.append(_issue("descriptor_invalid_field", reason, safe_context_text(field)[:128]))
    except (RecursionError, ValueError):
        issues.append(_issue("descriptor_invalid_json", "JSON 嵌套过深或数值过大，请简化项目描述。"))
    return "invalid", None


def restricted_path(path: str) -> bool:
    # 源码文件名可以通过检查，但报告还会单独列出它的目录。
    return secret_context_path(path) or secret_context_path(path.rpartition("/")[0]) or safe_context_text(path) != path


def _discover(files: dict[str, GitFile]) -> tuple[set[str], set[str], set[str], list[str]]:
    apps, deployments, dependencies, candidates = set(), set(), set(), []
    for path in files:
        file = PurePosixPath(path)
        name = file.name.casefold()
        if _COMPOSE.fullmatch(name):
            candidates.append(path)
            deployments.add(path)
        elif name in {DESCRIPTOR_FILENAME, ".dockerignore"}:
            deployments.add(path)
        elif (name in {"dockerfile", "containerfile"} or name.startswith(("dockerfile.", "containerfile."))
              or name.endswith((".dockerfile", ".containerfile"))):
            deployments.add(path)
            apps.add(str(file.parent))
        elif (name in _DEPENDENCIES or name.endswith((".csproj", ".fsproj"))
              or name.startswith("requirements") and name.endswith((".txt", ".in"))):
            dependencies.add(path)
            apps.add(str(file.parent))
        elif name == "index.html":
            directory = file.parent
            apps.add(str(directory.parent if directory.name in {"src", "public"} else directory))
    return apps, deployments, dependencies, candidates


def inspect_inventory(
    files: dict[str, GitFile], read_file: Callable[[GitFile], bytes], compose_path: str | None, *, draft: bool,
) -> tuple[DeploymentInventory, ProjectDelivery | None]:
    issues: list[DeploymentIssue] = []
    status, descriptor = _read_descriptor(files.get(DESCRIPTOR_FILENAME), read_file, issues)
    apps, deployments, dependencies, candidates = _discover(files)
    if descriptor:
        if descriptor.delivery is None and descriptor.project_kind != "reference-notes-fastapi-react":
            issues.append(_issue("delivery_missing", "请在 delivery 中声明入口服务、数据模式和独立检查编号。", "delivery"))
        for index, manifest in enumerate(descriptor.dependency_manifests):
            for key, path in (("manifest_path", manifest.manifest_path), ("lock_path", manifest.lock_path)):
                field = f"dependency_manifests.{index}.{key}"
                if restricted_path(path):
                    issues.append(_issue("dependency_restricted", "该依赖文件位于禁止读取的路径。", field))
                elif path not in files:
                    issues.append(_issue("dependency_missing", "当前提交缺少声明的依赖文件。", field))
                else:
                    dependencies.add(path)
                    apps.add(str(PurePosixPath(path).parent))
        declared = descriptor.compose_path
        if compose_path is not None and compose_path != declared:
            if restricted_path(declared):
                issues.append(_issue("compose_restricted", "原声明指向禁止读取的路径。", "compose_path"))
            elif declared not in files:
                issues.append(_issue("compose_missing", "当前提交缺少原声明指定的 Compose 文件。", "compose_path"))
            else:
                deployments.add(declared)

    if draft:
        selection = "draft"
        compose_path = compose_path or (descriptor.compose_path if descriptor else "compose.yaml")
    elif compose_path is not None:
        selection = "manual"
    elif descriptor:
        selection, compose_path = "descriptor", descriptor.compose_path
    elif status == "restricted":
        selection = "none"
    elif len(candidates) == 1:
        selection, compose_path = "candidate", candidates[0]
    else:
        selection = "none"
        if candidates:
            issues.append(_issue("compose_selection_required", "发现多份 Compose 文件，请指定要检查的路径。", "compose_path"))
        else:
            issues.append(_issue("compose_missing", "未发现 Compose 文件，请补充文件或指定路径。", "compose_path"))
    if compose_path is not None and restricted_path(compose_path):
        issues.append(_issue("compose_restricted", "禁止读取该路径，请选择非敏感的部署文件。", "compose_path"))
        compose_path = None
    elif compose_path in files:
        deployments.add(compose_path)
    elif compose_path is not None:
        issues.append(DeploymentIssue(source="project", path=compose_path, field="$", code="compose_missing",
                                      message="这份草稿尚未写入当前提交。" if draft else "当前提交中找不到指定的 Compose 文件。"))
    inventory = DeploymentInventory(
        application_dirs=tuple(sorted(apps)), deployment_files=tuple(sorted(deployments)),
        dependency_files=tuple(sorted(dependencies)), descriptor_status=status,
        compose_path=compose_path, selection=selection, issues=tuple(issues),
    )
    return inventory, descriptor.delivery if descriptor else None
