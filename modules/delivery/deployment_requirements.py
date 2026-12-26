"""对照已登记的文件、构建能力和远端运行配置，只读检查源 Compose。"""

import re
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath

from modules.agent_runtime.source_context import safe_context_text
from modules.delivery.compose import (
    CONTROLLED_VAR_MARKER,
    ENV_NAME,
    NAME,
    extract_env_var_refs,
    is_secret_env_name,
)
from modules.delivery.compose_compiler import (
    _PINNED_IMAGE,
    _is_valid_image_name,
    validate_compose_source,
)
from packages.contracts.projects.deployment_requirements import DeploymentIssue, DeploymentService
from packages.contracts.projects.descriptor import ProjectDescriptor


_MESSAGES = {
    "invalid_yaml": "无法解析 YAML，请检查缩进、引号和括号。",
    "duplicate_yaml_key": "同一对象中有重复字段，请合并或重命名。",
    "compose_source_required": "Compose 文件内容为空。",
    "service_count_out_of_bounds": "services 必须声明 1 到 16 个服务。",
    "invalid_service_name": "请使用小写字母、数字、下划线和连字符命名服务。",
    "object_required": "此处需要一个对象。",
    "list_required": "此处需要一个数组。",
    "port_bounds_invalid": "端口号必须在 1 到 65535 之间。",
    "loopback_port_required": "请将端口绑定到 127.0.0.1，外部访问需要另行配置代理。",
    "only_tcp_ports_supported": "当前只支持 TCP 端口。",
    "build_context_path_invalid": "请使用相对 Compose 所在目录的仓库内路径。",
    "build_dockerfile_path_invalid": "请使用相对构建目录的 Dockerfile 路径。",
    "undeclared_depends_on_service": "依赖必须指向另一个已声明的服务。",
    "undeclared_controlled_variable": "请在 x-cloudhelm 中为该服务声明参数或密钥引用。",
    "digest_pinned_image_required": "镜像摘要格式非法，请使用完整的 @sha256 摘要。",
    "invalid_image_reference": "镜像名称格式非法，请填写合法的 OCI 镜像引用（tag 或 @sha256 摘要）。",
    "secret_value_must_be_reference": "请移除明文凭据，运行时凭据通过 x-cloudhelm.secret_refs 引用。",
    "bind_mount_or_device_unsupported": "不能挂载宿主目录或设备。需要持久化时请声明命名卷。",
    "unsupported_compose_feature": "CloudHelm 不支持该字段，请核对移除它对应用的影响。",
    "unknown_compose_field": "当前解析器不识别该字段，请核对名称和位置。",
    "secret_slot_kind_required": "每个密钥槽必须声明 kind 为 env 或 file。",
    "duplicate_mount_target": "同一服务内的挂载目标路径发生冲突。",
}
_PORT = re.compile(r"(?:(?:(?:[0-9]{1,3}\.){3}[0-9]{1,3}:)?[0-9]{1,5}:)?[0-9]{1,5}(?:/tcp|/udp)?")
_FIELD = re.compile(r"\$(?:\.[A-Za-z0-9_-]{1,64}|\[[0-9]+\])*")


def _service_name(value) -> bool:
    return isinstance(value, str) and bool(NAME.fullmatch(value)) and safe_context_text(value) == value


def _ports(items, field, add) -> tuple[str, ...]:
    result = []
    for index, item in enumerate(items):
        if isinstance(item, dict):
            host, published, target = item.get("host_ip"), item.get("published"), item.get("target")
            protocol = item.get("protocol", "tcp")
            item = f"{host}:" if host is not None else ""
            item += f"{published}:{target}" if published is not None else str(target)
            if protocol != "tcp":
                item += f"/{protocol}"
        elif type(item) is int:
            item = str(item)
        if isinstance(item, str) and _PORT.fullmatch(item):
            numbers = item.partition("/")[0].split(":")[-2:]
            if not all(1 <= int(port) <= 65535 for port in numbers):
                add("compose", f"{field}.ports[{index}]", "port_bounds_invalid", _MESSAGES["port_bounds_invalid"])
                continue
            result.append(item)
    return tuple(result)


def _check_build(name, target, path, paths, add):
    field = f"$.services.{name}.build"
    directory = PurePosixPath(path).parent / target.context
    if directory != PurePosixPath(".") and not any(file.startswith(f"{directory}/") for file in paths):
        add("compose", field + ".context", "build_context_missing", "当前提交的可读文件中没有这个构建目录。")
    elif str(directory / target.dockerfile) not in paths:
        add("compose", field + ".dockerfile", "build_dockerfile_missing", "构建目录中缺少可读取的 Dockerfile。")


def _iter_env_entries(raw_env) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    if isinstance(raw_env, dict):
        for key, value in raw_env.items():
            if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
                continue
            if value is None:
                entries.append((key, ""))
            elif type(value) is bool:
                entries.append((key, "true" if value else "false"))
            elif isinstance(value, (int, float)):
                entries.append((key, str(value)))
            elif isinstance(value, str):
                entries.append((key, value))
    elif isinstance(raw_env, list):
        for item in raw_env:
            if not isinstance(item, str) or not item:
                continue
            if "=" in item:
                key, value = item.split("=", 1)
            else:
                key, value = item, f"${{{item}}}"
            if ENV_NAME.fullmatch(key):
                entries.append((key, value))
    return entries


def _slot_covers_service(slot: dict, service_name: str) -> bool:
    declared = slot.get("services")
    if declared is None:
        return True
    return isinstance(declared, list) and service_name in declared


def _check_environment(name, spec, extension, add):
    entries = _iter_env_entries(spec.get("environment"))
    if not entries:
        return
    for key, value in entries:
        field = f"$.services.{name}.environment.{key}"
        tokens = extract_env_var_refs(value)
        if not tokens:
            if is_secret_env_name(key) or safe_context_text(value) != value:
                add("compose", field, "secret_value_must_be_reference", _MESSAGES["secret_value_must_be_reference"])
            continue
        exact = CONTROLLED_VAR_MARKER.fullmatch(value)
        if is_secret_env_name(key):
            secret_group = extension.get("secret_refs")
            slot = secret_group.get(key) if isinstance(secret_group, dict) else None
            valid_secret = (
                exact is not None
                and exact.group(1) == key
                and isinstance(slot, dict)
                and slot.get("kind") == "env"
                and _slot_covers_service(slot, name)
            )
            if not valid_secret:
                add("compose", field, "secret_value_must_be_reference", _MESSAGES["secret_value_must_be_reference"])
            continue
        for var_name, inline_default in tokens:
            matched = False
            for group_name in ("secret_refs", "parameters"):
                group = extension.get(group_name)
                if not isinstance(group, dict):
                    continue
                slot = group.get(var_name)
                if not isinstance(slot, dict) or not _slot_covers_service(slot, name):
                    continue
                if group_name == "secret_refs" and slot.get("kind") != "env":
                    continue
                if group_name == "secret_refs" and (exact is None or exact.group(1) != key or inline_default is not None):
                    continue
                matched = True
                break
            if not matched:
                if inline_default is not None and not is_secret_env_name(var_name):
                    continue
                add("compose", field, "undeclared_controlled_variable", _MESSAGES["undeclared_controlled_variable"])


def _check_image_reference(image, field, add) -> None:
    if not isinstance(image, str) or not image:
        add("compose", field + ".image", "invalid_image_reference", _MESSAGES["invalid_image_reference"])
        return
    if "@" in image:
        name_part, _, _ = image.partition("@")
        if not _PINNED_IMAGE.fullmatch(image):
            add("compose", field + ".image", "digest_pinned_image_required", _MESSAGES["digest_pinned_image_required"])
        elif not _is_valid_image_name(name_part):
            add("compose", field + ".image", "invalid_image_reference", _MESSAGES["invalid_image_reference"])
        return
    if not _is_valid_image_name(image):
        add("compose", field + ".image", "invalid_image_reference", _MESSAGES["invalid_image_reference"])


def _inspect_service(name, spec, declarations, extension, add) -> DeploymentService:
    field = f"$.services.{name}"
    source = "build" if "build" in spec else "image" if "image" in spec else "missing"
    if source == "missing":
        add("compose", field + ".image", "image_source_missing", "请为服务声明 build 或 image。")
    elif source == "image":
        _check_image_reference(spec["image"], field, add)
    dependencies = spec.get("depends_on", [])
    depends_on = tuple(dep for dep in dependencies if _service_name(dep)) if isinstance(dependencies, (dict, list)) else ()
    for dep in depends_on:
        if dep not in declarations or dep == name:
            add("compose", f"{field}.depends_on.{dep}", "undeclared_depends_on_service",
                _MESSAGES["undeclared_depends_on_service"])
            continue
        rule = dependencies[dep] if isinstance(dependencies, dict) else None
        if isinstance(rule, dict) and rule.get("condition") == "service_healthy":
            service = declarations[dep]
            health = service.get("healthcheck") if isinstance(service, dict) else None
            if not isinstance(health, dict) or not health.get("test") or health.get("disable"):
                add("compose", f"{field}.depends_on.{dep}.condition", "dependency_healthcheck_missing",
                    f"需要等 {dep} 就绪，但它没有启用健康检查。请补充该服务的 healthcheck。")
    items = spec.get("ports", [])
    ports = _ports(items, field, add) if isinstance(items, list) else ()
    _check_environment(name, spec, extension, add)
    return DeploymentService(name=name, image_source=source, depends_on=depends_on, ports=ports)


def inspect_compose(
    path: str,
    raw: bytes,
    paths: set[str],
    *,
    descriptor: ProjectDescriptor | None = None,
    application_dir: str = ".",
) -> tuple[tuple[DeploymentService, ...], tuple[DeploymentIssue, ...]]:
    """返回服务列表和字段诊断，不回显具体配置值。"""
    del application_dir
    issues = []

    def add(source, field, code, message):
        if not _FIELD.fullmatch(field) or safe_context_text(field) != field:
            field = "$"
        issues.append(DeploymentIssue(source=source, path=path, field=field, code=code, message=message))

    document = {}
    targets = {}
    try:
        report = validate_compose_source(raw.decode("utf-8"), document_out=document, descriptor=descriptor)
    except UnicodeDecodeError:
        add("compose", "$", "compose_encoding", "请将 Compose 文件保存为 UTF-8 编码。")
        return (), tuple(issues)
    except (TypeError, ValueError, OverflowError, RecursionError):
        add("compose", "$", "compose_invalid", "请检查 YAML 嵌套层数、字段类型和取值范围。")
    else:
        for item in report.diagnostics:
            add("compose", item.path, item.code, _MESSAGES.get(item.code, item.message))
        targets = {target.service: target for target in report.build_targets}
    declarations = document.get("services")
    if not isinstance(declarations, dict) or not declarations:
        return (), tuple(issues)
    if len(declarations) > 16:
        add("compose", "$.services", "service_count_out_of_bounds", _MESSAGES["service_count_out_of_bounds"])
        return (), tuple(dict.fromkeys(issues))
    if descriptor is not None:
        entry = descriptor.effective_entry_service()
        if entry is not None and entry not in declarations:
            add("project", "$.services", "release_delivery_services_mismatch", "项目描述中的入口服务未在 Compose 中声明。")
        if descriptor.migrations is not None:
            if descriptor.migrations.service not in declarations:
                add("project", "$.services", "release_delivery_services_mismatch", "项目描述中的迁移服务未在 Compose 中声明。")
            if (
                descriptor.migrations.database_service is not None
                and descriptor.migrations.database_service not in declarations
            ):
                add("project", "$.services", "release_delivery_services_mismatch", "项目描述中的数据库服务未在 Compose 中声明。")
    extension = document.get("x-cloudhelm")
    if not isinstance(extension, dict):
        extension = {}
    services = []
    for name, spec in declarations.items():
        if not _service_name(name):
            add("compose", "$.services", "invalid_service_name", _MESSAGES["invalid_service_name"])
            continue
        if not isinstance(spec, dict):
            continue
        if name in targets:
            _check_build(name, targets[name], path, paths, add)
        services.append(_inspect_service(name, spec, declarations, extension, add))
    try:
        TopologicalSorter({s.name: s.depends_on for s in services}).prepare()
    except CycleError as error:
        cycle = error.args[1]
        if len(cycle) > 2:
            add("compose", f"$.services.{cycle[0]}.depends_on", "dependency_cycle", "服务循环依赖：" + " → ".join(cycle))
    return tuple(services), tuple(dict.fromkeys(issues))
