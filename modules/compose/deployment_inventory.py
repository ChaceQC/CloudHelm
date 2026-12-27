"""从已登记提交中发现应用和部署文件，只读取根目录的项目描述。"""

import json
import re
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath
from typing import Any

import yaml
from pydantic import ValidationError

from modules.common.text_safety import safe_context_text, secret_context_path
from modules.common.errors import WorkspaceFileError
from packages.contracts.projects.deployment_requirements import DeploymentInventory, DeploymentIssue
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    DESCRIPTOR_SCHEMA_REVISION,
    MAX_DESCRIPTOR_BYTES,
    ProjectDescriptor,
)
from packages.contracts.releases.compose import ConfigHint
from packages.contracts.workspaces.git import GitFile


COMPOSE_FILENAMES = re.compile(r"(?:docker-)?compose(?:[._-].+)?\.ya?ml")
_SERVICE_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_IMAGE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")
_EXPOSE_LINE = re.compile(r"(?im)^\s*EXPOSE\s+([^\r\n#]+)")
_ENV_TEMPLATE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
ENV_TEMPLATE_FILENAMES = frozenset({".env.example", ".env.sample", ".env.template", ".env.schema"})
_REMOVED_SERVICE_FIELDS = frozenset({"environment", "secrets", "config_files"})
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
    "dict_type": "此处需要一个 JSON 对象。",
    "model_type": "此处需要一个 JSON 对象。",
    "string_type": "此处需要字符串。",
    "string_pattern_mismatch": "字段格式不符合命名或标识要求。",
    "int_type": "此处需要整数。",
    "bool_parsing": "此处需要布尔值。",
    "too_long": "数组或对象中的项目过多。",
    "string_too_long": "字符串过长。",
    "string_too_short": "字符串不能为空。",
    "greater_than_equal": "数值小于允许的最小值。",
    "less_than_equal": "数值超过允许的最大值。",
    "value_error": "请检查字段取值和相对路径，路径不能指向仓库外。",
}
_MANIFEST_SPECS = (
    ("pyproject.toml", "python", ("uv.lock", "poetry.lock", "pdm.lock")),
    ("package.json", "node", ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock")),
    ("go.mod", "go", ("go.sum",)),
    ("cargo.toml", "rust", ("cargo.lock",)),
    ("pom.xml", "maven", ()),
    ("build.gradle", "gradle", ("gradle.lockfile",)),
    ("build.gradle.kts", "gradle", ("gradle.lockfile",)),
)
_ECOSYSTEM_KINDS = {
    "python": "python-app",
    "node": "node-app",
    "go": "go-app",
    "rust": "rust-app",
    "maven": "java-app",
    "gradle": "java-app",
}


def _issue(code: str, message: str, field: str = "$") -> DeploymentIssue:
    return DeploymentIssue(source="project", path=DESCRIPTOR_FILENAME, field=field, code=code, message=message)


def _field_value_error(field: str) -> str:
    if field.startswith("services"):
        return "请检查服务声明：每个服务需指定 build 或 image，端口在 1 到 65535 之间且不重复，depends_on 只能引用已声明服务。"
    if field.startswith("dev_environment"):
        return "请检查开发环境配置：镜像、命令参数和工作目录需合法，命令编号与探测服务名不能重复。"
    if field.startswith("preview"):
        return "在线预览需填写有效的服务名和端口，路径以单个 / 开头；关闭预览只需将 mode 设为 none。"
    if field.startswith("acceptance"):
        return "请检查验收配置：commands 模式需提供验收命令，http_checks 模式需提供检查项，使用 json_equals 时必须先指定 json_path，且检查项编号不能重复。"
    if field.startswith("migrations"):
        return "请检查迁移配置：需提供有效的迁移命令，且迁移服务和数据库服务必须在 services 中声明。"
    if field in ("$", "entry_service"):
        return "请检查入口服务、预览服务和迁移服务是否都在 services 中声明。"
    return _FIELD_ERRORS["value_error"]


def read_project_descriptor(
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
            loc = item["loc"]
            field = ".".join(str(part) for part in loc) or "$"
            if (
                item["type"] == "extra_forbidden"
                and len(loc) == 3
                and loc[0] == "services"
                and loc[2] in _REMOVED_SERVICE_FIELDS
            ):
                reason = "服务级环境变量、密钥和配置文件请统一在 Compose 中声明，项目描述不再接受该字段。"
            elif item["type"] == "value_error":
                reason = _field_value_error(field)
            else:
                reason = _FIELD_ERRORS.get(item["type"], "字段格式不符合项目描述的要求。")
            issues.append(_issue("descriptor_invalid_field", reason, safe_context_text(field)[:128]))
    except (RecursionError, ValueError):
        issues.append(_issue("descriptor_invalid_json", "JSON 嵌套过深或数值过大，请简化项目描述。"))
    return "invalid", None


def restricted_path(path: str) -> bool:
    # 源码文件名可以通过检查，但报告还会单独列出它的目录。
    return secret_context_path(path) or secret_context_path(path.rpartition("/")[0]) or safe_context_text(path) != path


def is_env_template_path(path: str) -> bool:
    """只匹配明确白名单内的示例环境文件，绝不读取真实 .env。"""
    if not isinstance(path, str) or not path or restricted_path(path):
        return False
    return PurePosixPath(path).name.casefold() in ENV_TEMPLATE_FILENAMES


def _scan_quoted_closing(value: str, quote: str) -> bool:
    """判断以 quote 开头的字符串片段是否在当前行闭合（忽略反斜杠转义的双引号）。"""
    escaped = False
    for index, ch in enumerate(value):
        if quote == '"' and ch == "\\" and not escaped:
            escaped = True
            continue
        if ch == quote and not escaped:
            rest = value[index + 1:].strip()
            return not rest or rest.startswith("#")
        escaped = False
    return False


def parse_env_template_text(path: str, text: str) -> tuple[ConfigHint, tuple[DeploymentIssue, ...]]:
    """纯文本解析 .env.example / .env.sample，只提取键名和行号，绝不保留或输出任何值。"""
    keys: list[str] = []
    line_numbers: dict[str, int] = {}
    issues: list[DeploymentIssue] = []
    open_quote: tuple[str, int, str] | None = None

    def record_key(key: str, lineno: int) -> None:
        if key not in line_numbers:
            keys.append(key)
            line_numbers[key] = lineno

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        if open_quote is not None:
            quote, start_line, pending_key = open_quote
            if _scan_quoted_closing(raw_line, quote):
                record_key(pending_key, start_line)
                open_quote = None
            continue
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        body = stripped[7:].lstrip() if stripped.startswith("export ") else stripped
        opened: str | None = None
        if "=" in body:
            raw_key, _, raw_val = body.partition("=")
            key = raw_key.strip()
            val = raw_val.lstrip()
            if val and val[0] in {"'", '"'}:
                quote = val[0]
                if not _scan_quoted_closing(val[1:], quote):
                    opened = quote
        else:
            key = body.split("#", 1)[0].strip()
        if not _ENV_TEMPLATE_KEY.fullmatch(key):
            issues.append(DeploymentIssue(
                source="project",
                path=path,
                field=f"line:{lineno}",
                code="env_template_invalid_key",
                message=f"示例环境文件第 {lineno} 行变量名格式不合法。",
            ))
            continue
        if opened is not None:
            open_quote = (opened, lineno, key)
            continue
        record_key(key, lineno)

    if open_quote is not None:
        _, start_line, _ = open_quote
        issues.append(DeploymentIssue(
            source="project",
            path=path,
            field=f"line:{start_line}",
            code="env_template_unclosed_quote",
            message=f"示例环境文件第 {start_line} 行存在未闭合引号。",
        ))

    message = (
        f"从示例文件 {path} 发现 {len(keys)} 个候选环境变量键名（不含值），可作为配置声明参考。"
        if keys
        else f"示例文件 {path} 中未发现可用的环境变量键名。"
    )
    hint = ConfigHint(
        source="env_template",
        path=path,
        services=(),
        keys=tuple(keys),
        line_numbers=line_numbers,
        message=message,
    )
    return hint, tuple(issues)


def extract_env_template_hints(
    files: Mapping[str, Any],
    read_file: Callable[[GitFile], bytes] | None = None,
) -> tuple[tuple[ConfigHint, ...], tuple[DeploymentIssue, ...]]:
    """从仓库或内存文件集合中读取示例环境文件键名，跳过真实 .env 文件。"""
    hints: list[ConfigHint] = []
    issues: list[DeploymentIssue] = []
    for path in sorted(files):
        if not is_env_template_path(path):
            continue
        entry = files[path]
        text: str | None = None
        if isinstance(entry, str):
            if len(entry.encode("utf-8")) <= 65536 and "\x00" not in entry:
                text = entry
        elif isinstance(entry, bytes):
            if len(entry) <= 65536 and b"\x00" not in entry:
                try:
                    text = entry.decode("utf-8")
                except UnicodeDecodeError:
                    issues.append(DeploymentIssue(
                        source="project",
                        path=path,
                        field="$",
                        code="env_template_encoding",
                        message="请将示例环境文件保存为 UTF-8 编码。",
                    ))
                    continue
        elif isinstance(entry, GitFile) and read_file is not None:
            text = _read_text_limited(path, entry, read_file, 65536)
        if text is None or "\x00" in text:
            continue
        hint, file_issues = parse_env_template_text(path, text)
        hints.append(hint)
        issues.extend(file_issues)
    return tuple(hints), tuple(issues)


def _normalize_rel_path(raw: str, base: PurePosixPath = PurePosixPath(".")) -> str | None:
    if not isinstance(raw, str) or not raw or raw.startswith("/") or "\\" in raw:
        return None
    parts: list[str] = [] if str(base) == "." else list(base.parts)
    for part in PurePosixPath(raw).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts) if parts else "."


def _parse_port_target(item: object) -> int | None:
    if type(item) is int and 1 <= item <= 65535:
        return item
    if isinstance(item, dict):
        target = item.get("target")
        if type(target) is int and 1 <= target <= 65535:
            return target
        if isinstance(target, str) and target.isdigit() and 1 <= int(target) <= 65535:
            return int(target)
        return None
    if isinstance(item, str):
        port_part = item.partition("/")[0].rsplit(":", 1)[-1]
        if port_part.isdigit() and 1 <= int(port_part) <= 65535:
            return int(port_part)
    return None


def _read_text_limited(path: str, entry: GitFile, read_file: Callable[[GitFile], bytes], limit: int) -> str | None:
    if restricted_path(path) or entry.size_bytes > limit:
        return None
    try:
        return read_file(entry).decode("utf-8")
    except (WorkspaceFileError, OSError, UnicodeDecodeError):
        return None


def _services_from_compose(
    compose_path: str, entry: GitFile, read_file: Callable[[GitFile], bytes],
) -> dict[str, dict[str, object]]:
    text = _read_text_limited(compose_path, entry, read_file, 65536)
    if text is None:
        return {}
    try:
        document = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError):
        return {}
    if not isinstance(document, dict) or not isinstance(document.get("services"), dict):
        return {}
    base = PurePosixPath(compose_path).parent
    raw_services: dict[str, tuple[dict[str, object], list[str]]] = {}
    for name, spec in document["services"].items():
        if len(raw_services) >= 16 or not isinstance(name, str) or not _SERVICE_KEY.fullmatch(name):
            continue
        if not isinstance(spec, dict):
            continue
        entry_spec: dict[str, object] = {}
        raw_build = spec.get("build")
        if isinstance(raw_build, str):
            ctx = _normalize_rel_path(raw_build, base)
            if ctx is not None:
                entry_spec["build"] = {"context": ctx, "dockerfile": "Dockerfile"}
        elif isinstance(raw_build, dict):
            ctx = _normalize_rel_path(str(raw_build.get("context", ".")), base)
            df = _normalize_rel_path(str(raw_build.get("dockerfile", "Dockerfile")))
            if ctx is not None and df not in (None, "."):
                entry_spec["build"] = {"context": ctx, "dockerfile": df}
        raw_image = spec.get("image")
        if isinstance(raw_image, str) and _IMAGE_REF.fullmatch(raw_image):
            entry_spec["image"] = raw_image
        if "build" not in entry_spec and "image" not in entry_spec:
            continue
        ports: list[int] = []
        raw_ports = spec.get("ports")
        if isinstance(raw_ports, list):
            for item in raw_ports:
                port = _parse_port_target(item)
                if port is not None and port not in ports and len(ports) < 16:
                    ports.append(port)
        if ports:
            entry_spec["ports"] = ports
        raw_deps = spec.get("depends_on")
        deps = (
            [d for d in raw_deps if isinstance(d, str)]
            if isinstance(raw_deps, (list, dict)) else []
        )
        raw_services[name] = (entry_spec, deps)
    services: dict[str, dict[str, object]] = {}
    for name, (entry_spec, deps) in raw_services.items():
        valid_deps = [d for d in dict.fromkeys(deps) if d in raw_services and d != name][:16]
        if valid_deps:
            entry_spec["depends_on"] = valid_deps
        services[name] = entry_spec
    return services


def _services_from_dockerfile(
    files: dict[str, GitFile], read_file: Callable[[GitFile], bytes],
) -> dict[str, dict[str, object]]:
    dockerfiles = [
        path for path in files
        if PurePosixPath(path).name.casefold() in {"dockerfile", "containerfile"}
    ]
    if not dockerfiles:
        return {}
    dockerfiles.sort(key=lambda item: (len(PurePosixPath(item).parts), item))
    chosen = dockerfiles[0]
    ports: list[int] = []
    text = _read_text_limited(chosen, files[chosen], read_file, 32768)
    if text:
        for match in _EXPOSE_LINE.findall(text):
            for token in match.split():
                port = _parse_port_target(token)
                if port is not None and port not in ports and len(ports) < 16:
                    ports.append(port)
    file = PurePosixPath(chosen)
    spec: dict[str, object] = {"build": {"context": str(file.parent), "dockerfile": file.name}}
    if ports:
        spec["ports"] = ports
    return {"app": spec}


def _detect_manifests_and_dev(
    files: dict[str, GitFile], read_file: Callable[[GitFile], bytes],
) -> tuple[list[dict[str, object]], dict[str, object] | None, set[str]]:
    lower_lookup = {path.casefold(): path for path in files}
    manifests: list[dict[str, object]] = []
    ecosystems: set[str] = set()
    test_cmds: list[dict[str, object]] = []
    lint_cmds: list[dict[str, object]] = []
    build_cmds: list[dict[str, object]] = []
    used_ids: set[str] = set()

    def add_cmd(target: list[dict[str, object]], base_id: str, command: list[str], working_dir: str) -> None:
        if len(target) >= 16:
            return
        cmd_id = base_id
        suffix = 2
        while cmd_id in used_ids:
            cmd_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(cmd_id)
        target.append({"id": cmd_id, "command": command, "working_dir": working_dir})

    for path in sorted(files):
        file = PurePosixPath(path)
        name = file.name.casefold()
        parent = str(file.parent)
        prefix = "" if parent == "." else f"{parent}/"
        for manifest_name, ecosystem, lock_names in _MANIFEST_SPECS:
            if name != manifest_name:
                continue
            ecosystems.add(ecosystem)
            lock_path = next(
                (lower_lookup[f"{prefix}{lock}".casefold()] for lock in lock_names
                 if f"{prefix}{lock}".casefold() in lower_lookup),
                None,
            )
            if len(manifests) < 16:
                item: dict[str, object] = {"ecosystem": ecosystem, "manifest_path": path}
                if lock_path is not None:
                    item["lock_path"] = lock_path
                manifests.append(item)
            if ecosystem == "python":
                cmd = ["uv", "run", "pytest"] if lock_path and lock_path.casefold().endswith("uv.lock") else ["pytest"]
                add_cmd(test_cmds, "python-test", cmd, parent)
            elif ecosystem == "node":
                runner = "npm"
                if lock_path:
                    lf = PurePosixPath(lock_path).name.casefold()
                    runner = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lock": "bun"}.get(lf, "npm")
                raw_pkg = _read_text_limited(path, files[path], read_file, 32768)
                try:
                    pkg = json.loads(raw_pkg) if raw_pkg else {}
                except ValueError:
                    pkg = {}
                scripts = pkg.get("scripts") if isinstance(pkg, dict) and isinstance(pkg.get("scripts"), dict) else {}
                if "test" in scripts:
                    add_cmd(test_cmds, "node-test", [runner, "run", "test"], parent)
                if "lint" in scripts:
                    add_cmd(lint_cmds, "node-lint", [runner, "run", "lint"], parent)
                if "build" in scripts:
                    add_cmd(build_cmds, "node-build", [runner, "run", "build"], parent)
            elif ecosystem == "go":
                add_cmd(test_cmds, "go-test", ["go", "test", "./..."], parent)
                add_cmd(build_cmds, "go-build", ["go", "build", "./..."], parent)
            elif ecosystem == "rust":
                add_cmd(test_cmds, "rust-test", ["cargo", "test"], parent)
                add_cmd(build_cmds, "rust-build", ["cargo", "build"], parent)
            elif ecosystem == "maven":
                add_cmd(test_cmds, "maven-test", ["mvn", "test"], parent)
            elif ecosystem == "gradle":
                wrapper = f"{prefix}gradlew".casefold() in lower_lookup
                add_cmd(test_cmds, "gradle-test", ["./gradlew", "test"] if wrapper else ["gradle", "test"], parent)
            break

    dev_env: dict[str, object] | None = None
    if test_cmds or lint_cmds or build_cmds:
        dev_env = {}
        if test_cmds:
            dev_env["test_commands"] = test_cmds
        if lint_cmds:
            dev_env["lint_commands"] = lint_cmds
        if build_cmds:
            dev_env["build_commands"] = build_cmds
    return manifests, dev_env, ecosystems


def suggest_project_descriptor(
    files: dict[str, GitFile], read_file: Callable[[GitFile], bytes],
) -> dict[str, object]:
    """根据仓库现有文件只读生成合法的 project-descriptor-r2 草稿。"""
    compose_candidates = sorted(
        (path for path in files if COMPOSE_FILENAMES.fullmatch(PurePosixPath(path).name.casefold())),
        key=lambda item: (len(PurePosixPath(item).parts), item != "compose.yaml", item),
    )
    compose_path = compose_candidates[0] if compose_candidates else "compose.yaml"
    services: dict[str, dict[str, object]] = {}
    if compose_candidates:
        services = _services_from_compose(compose_path, files[compose_path], read_file)
    if not services:
        services = _services_from_dockerfile(files, read_file)

    manifests, dev_env, ecosystems = _detect_manifests_and_dev(files, read_file)
    entry_service: str | None = None
    if services:
        entry_service = (
            next((name for name, spec in services.items() if spec.get("ports")), None)
            or next((name for name, spec in services.items() if "build" in spec), None)
            or next(iter(services))
        )
    preview: dict[str, object] = {"mode": "none"}
    if entry_service and services[entry_service].get("ports"):
        ports = services[entry_service]["ports"]
        if isinstance(ports, list) and ports:
            preview = {
                "mode": "web_http",
                "entry_service": entry_service,
                "container_port": ports[0],
                "health_path": "/",
            }
    project_kind = (
        _ECOSYSTEM_KINDS[next(iter(ecosystems))]
        if not compose_candidates and len(ecosystems) == 1
        else "generic-web"
    )
    draft: dict[str, object] = {
        "schema_revision": DESCRIPTOR_SCHEMA_REVISION,
        "project_kind": project_kind,
        "compose_path": compose_path,
        "entry_service": entry_service,
        "services": services,
        "preview": preview,
        "acceptance": {"mode": "none"},
        "dependency_manifests": manifests,
    }
    if dev_env is not None:
        draft["dev_environment"] = dev_env
    try:
        return ProjectDescriptor.model_validate(draft).model_dump(mode="json")
    except ValidationError:
        return ProjectDescriptor().model_dump(mode="json")


def discover_deployment_inventory(files: dict[str, GitFile]) -> tuple[set[str], set[str], set[str], list[str]]:
    apps, deployments, dependencies, candidates = set(), set(), set(), []
    for path in files:
        file = PurePosixPath(path)
        name = file.name.casefold()
        if COMPOSE_FILENAMES.fullmatch(name):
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
) -> tuple[DeploymentInventory, ProjectDescriptor | None]:
    issues: list[DeploymentIssue] = []
    status, descriptor = read_project_descriptor(files.get(DESCRIPTOR_FILENAME), read_file, issues)
    apps, deployments, dependencies, candidates = discover_deployment_inventory(files)
    if descriptor:
        for index, manifest in enumerate(descriptor.dependency_manifests):
            for key, path in (("manifest_path", manifest.manifest_path), ("lock_path", manifest.lock_path)):
                if path is None:
                    continue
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
    suggested = suggest_project_descriptor(files, read_file) if status == "missing" else None
    inventory = DeploymentInventory(
        application_dirs=tuple(sorted(apps)), deployment_files=tuple(sorted(deployments)),
        dependency_files=tuple(sorted(dependencies)), descriptor_status=status,
        compose_path=compose_path, selection=selection,
        preview=descriptor.preview if descriptor else None,
        acceptance=descriptor.acceptance if descriptor else None,
        suggested_descriptor=suggested,
        issues=tuple(issues),
    )
    return inventory, descriptor
