"""对照已登记的文件、构建能力和远端运行配置，只读检查源 Compose。"""

import re
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath

from modules.agent_runtime.source_context import safe_context_text
from modules.delivery.compose import (
    CONTROLLED_VAR_MARKER, ENV_NAME, NAME, R2_SERVICE_FIELDS, SECRET_MARKER, SECRET_NAME,
)
from modules.delivery.compose_compiler import _PINNED_IMAGE, validate_compose_source
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p1.compose_contracts import ComposeValidationReport
from packages.contracts.p1.deployment_requirements import DeploymentIssue, DeploymentService
from packages.contracts.p1.development_environment import POSTGRES_REFERENCE, ROLES
from packages.contracts.p1.project_descriptor import ProjectDelivery
from packages.contracts.p2.verification import HANDBOOK_CHECK_IDS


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
    "undeclared_controlled_variable": "请在 x-cloudhelm 中为该服务声明参数或凭据引用。",
    "digest_pinned_image_required": "请用完整的 @sha256 摘要指定镜像。",
    "secret_value_must_be_reference": "请移除明文凭据，运行时凭据通过 x-cloudhelm.secret_refs 引用。",
    "bind_mount_or_device_unsupported": "不能挂载宿主目录或设备。需要持久化时请声明命名卷。",
    "unsupported_compose_feature": "CloudHelm 不支持该字段，请核对移除它对应用的影响。",
    "unknown_compose_field": "当前解析器不识别该字段，请核对名称和位置。",
}
_INPUTS = {"frontend": ("package.json", "package-lock.json"), "backend": ("pyproject.toml", "uv.lock")}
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


def site_compose(source: str, entry_service: str) -> ComposeValidationReport:
    """校验将随构建记录保存的站点声明，拒绝未接入的运行字段。"""
    if safe_context_text(source) != source:
        raise WorkspaceFileError("build_site_compose_sensitive_value")
    document = {}
    report = validate_compose_source(source, document_out=document)
    if not report.valid:
        raise WorkspaceFileError(report.diagnostics[0].code)
    if (set(document) - {"name", "services", "networks"}
            or set(document["services"]) != {entry_service} or len(report.build_targets) != 1):
        raise WorkspaceFileError("build_site_single_service_required")
    target, = report.build_targets
    if target.args or target.dockerfile != "Dockerfile":
        raise WorkspaceFileError("build_site_recipe_unsupported")
    service = document["services"][entry_service]
    if (set(service) != {"build", "ports", "restart", "networks"}
            or service["restart"] != "unless-stopped"
            or service["networks"] != ["application"] or set(document.get("networks", {})) != {"application"}):
        raise WorkspaceFileError("build_site_runtime_unsupported")
    ports = service["ports"]
    if len(ports) != 1 or (ports[0].split(":")[-1] if isinstance(ports[0], str)
                           else str(ports[0]["target"])) != "8080":
        raise WorkspaceFileError("build_site_port_unsupported")
    return report


def _check_build(name, target, path, paths, add, *, single, delivery, application_dir):
    field = f"$.services.{name}.build"
    directory = PurePosixPath(path).parent / target.context
    if directory != PurePosixPath(".") and not any(file.startswith(f"{directory}/") for file in paths):
        add("compose", field + ".context", "build_context_missing", "当前提交的可读文件中没有这个构建目录。")
    elif str(directory / target.dockerfile) not in paths:
        add("compose", field + ".dockerfile", "build_dockerfile_missing", "构建目录中缺少可读取的 Dockerfile。")
    if single:
        required = ("package.json", "package-lock.json", "build.mjs", "nginx.conf")
    elif delivery and delivery.database.mode == "none":
        required = ("package.json", "package-lock.json", "server.mjs", "health.mjs", "version.txt")
    else:
        role = name
        if delivery:
            role = {delivery.entry_service: "frontend", delivery.database.migration_service: "backend"}.get(name)
        required = _INPUTS.get(role, ())
        if not required:
            add("runner", field, "runner_build_unsupported", "请核对该服务与项目描述中的入口、迁移服务是否对应。")
        elif directory != PurePosixPath(application_dir) / role:
            add("runner", field + ".context", "runner_context_unsupported", f"便签的 {name} 服务需要从 {role} 目录构建。")
    for file in required:
        if str(directory / file) not in paths:
            add("runner", field + ".context", "runner_dependency_missing", f"构建所需的 {directory / file} 不在可读文件中。")
    if target.dockerfile != "Dockerfile":
        add("runner", field + ".dockerfile", "runner_dockerfile_unsupported", "当前只支持经过审核的离线 Dockerfile。")
    if target.args:
        add("runner", field + ".args", "runner_build_args_unsupported", "Runner 不会把源 Compose 的构建参数传给离线构建。")


def _check_runtime(name, spec, ports, add):
    field = f"$.services.{name}"
    if name not in ROLES:
        add("remote", field, "remote_service_unsupported", "当前节点只会部署和检查便签的 frontend、backend 和 postgres。")
    expected = ("127.0.0.1:58080:80",) if name == "frontend" else ()
    items = spec.get("ports", [])
    if ports != expected or not isinstance(items, list) or len(items) != len(expected):
        add("remote", field + ".ports", "remote_ports_unsupported", "便签只将 frontend 的 80 端口映射到本机 58080，无法保留其他映射。")
    unsupported = (R2_SERVICE_FIELDS | {"command", "environment", "healthcheck"}) & spec.keys()
    if "restart" in spec and spec["restart"] != "unless-stopped":
        unsupported.add("restart")
    if "networks" in spec and spec["networks"] not in (["application"], {"application": None}, {"application": {}}):
        unsupported.add("networks")
    volumes = spec.get("volumes")
    if isinstance(volumes, list):
        for index, mount in enumerate(volumes):
            if isinstance(mount, dict) and mount.get("type") == "bind":
                add("compose", f"{field}.volumes[{index}].type", "bind_mount_or_device_unsupported",
                    _MESSAGES["bind_mount_or_device_unsupported"])
        database = {"type": "volume", "source": "database", "target": "/var/lib/postgresql/data"}
        if volumes and (name != "postgres" or volumes not in (
            ["database:/var/lib/postgresql/data"], [database], [{**database, "read_only": False}],
        )):
            unsupported.add("volumes")
    for key in sorted(unsupported):
        add("remote", f"{field}.{key}", "remote_field_unsupported",
            "现有目标机仅支持便签的运行配置，无法保留这项设置。")


def _check_environment(name, spec, extension, add):
    environment = spec.get("environment")
    if not isinstance(environment, dict):
        return
    for key, value in environment.items():
        if not ENV_NAME.fullmatch(key) or not isinstance(value, str):
            continue
        field = f"$.services.{name}.environment.{key}"
        if binding := CONTROLLED_VAR_MARKER.fullmatch(value):
            groups = ("secret_refs",) if SECRET_NAME.search(key) else ("secret_refs", "parameters")
            slots = [extension.get(group) for group in groups]
            if binding[1] != key or not any(isinstance(group, dict) and isinstance(group.get(key), dict)
                                           and group[key].get("service") == name for group in slots):
                add("compose", field, "undeclared_controlled_variable", _MESSAGES["undeclared_controlled_variable"])
        elif (SECRET_NAME.search(key) and not SECRET_MARKER.fullmatch(value)) or safe_context_text(value) != value:
            add("compose", field, "secret_value_must_be_reference", _MESSAGES["secret_value_must_be_reference"])


def _inspect_service(name, spec, declarations, extension, add, *, delivery) -> DeploymentService:
    field = f"$.services.{name}"
    source = "build" if "build" in spec else "image" if "image" in spec else "missing"
    if source == "missing":
        add("compose", field + ".image", "image_source_missing", "请为服务声明 build 或 image。")
    elif source == "image":
        image = spec["image"]
        if not isinstance(image, str) or not _PINNED_IMAGE.fullmatch(image):
            add("compose", field + ".image", "digest_pinned_image_required", _MESSAGES["digest_pinned_image_required"])
        if name != (delivery.database.service if delivery else "postgres") or image != POSTGRES_REFERENCE:
            add("runner", field + ".image", "runner_image_unsupported",
                "Runner 只能导出便签指定的 PostgreSQL 镜像，不能直接使用其他镜像。")
        if isinstance(image, str) and re.search(r"(?:^|/)(?:mysql|flyway)(?=[:@]|$)", image):
            add("remote", field + ".image", "remote_database_unsupported",
                "节点只支持便签的 PostgreSQL 与 Alembic 迁移，无法执行 MySQL 或 Flyway 的部署和升级。")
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
    if not delivery and len(declarations) == 1 and source == "build":
        if len(ports) != 1 or not re.fullmatch(r"127\.0\.0\.1:\d+:8080", ports[0]):
            add("remote", field + ".ports", "remote_ports_unsupported", "站点需要将容器 8080 映射到一个本机回环端口。")
        if spec.get("restart") != "unless-stopped" or spec.get("networks") != ["application"]:
            add("remote", field, "remote_site_runtime_unsupported", "站点需要 application 网络和 unless-stopped 重启策略。")
    elif not delivery:
        _check_runtime(name, spec, ports, add)
    return DeploymentService(name=name, image_source=source, depends_on=depends_on, ports=ports)


def inspect_compose(
    path: str, raw: bytes, paths: set[str], *, delivery: ProjectDelivery | None = None, application_dir: str = ".",
) -> tuple[tuple[DeploymentService, ...], tuple[DeploymentIssue, ...]]:
    """仅返回服务名、镜像来源类别、依赖、端口以及字段诊断。"""
    issues = []

    def add(source, field, code, message):
        if not _FIELD.fullmatch(field) or safe_context_text(field) != field:
            field = "$"
        issues.append(DeploymentIssue(source=source, path=path, field=field, code=code, message=message))

    document = {}
    targets = {}
    site = (delivery is not None and delivery.database.mode == "none"
            and {check.check_id for check in delivery.checks} == set(HANDBOOK_CHECK_IDS)
            and all(check.service == delivery.entry_service for check in delivery.checks))
    multi_delivery = None if site else delivery
    try:
        report = validate_compose_source(raw.decode("utf-8"), document_out=document, delivery=multi_delivery)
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
    single = not multi_delivery and len(declarations) == 1 and len(targets) == 1
    if site and (not single or delivery.entry_service not in declarations):
        add("runner", "$.services", "build_site_single_service_required", "静态站点只能构建项目描述指定的入口服务。")
    elif not delivery and not single and set(declarations) != set(ROLES):
        add("runner", "$.services", "runner_services_unsupported", "多服务构建需要在项目描述中声明入口、数据模式和检查编号。")
        add("remote", "$.services", "remote_services_unsupported", "缺少交付声明时仅支持单服务站点或原便签三服务。")
    if not multi_delivery:
        for key in ("configs", "x-cloudhelm"):
            if key in document:
                add("remote", f"$.{key}", "remote_field_unsupported", "该项目的运行配置无法使用自定义声明。")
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
            _check_build(name, targets[name], path, paths, add, single=single, delivery=multi_delivery,
                         application_dir=application_dir)
            if single and set(spec) != {"build", "ports", "restart", "networks"}:
                add("runner", f"$.services.{name}", "runner_site_fields_unsupported",
                    "静态站点服务只支持 build、ports、restart、networks 四项，四项都需声明。")
        services.append(_inspect_service(name, spec, declarations, extension, add, delivery=multi_delivery))
    try:
        TopologicalSorter({s.name: s.depends_on for s in services}).prepare()
    except CycleError as error:
        cycle = error.args[1]
        if len(cycle) > 2:
            add("compose", f"$.services.{cycle[0]}.depends_on", "dependency_cycle", "服务循环依赖：" + " → ".join(cycle))
    return tuple(services), tuple(dict.fromkeys(issues))
