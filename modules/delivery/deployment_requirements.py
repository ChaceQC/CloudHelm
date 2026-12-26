"""对照已登记文件和项目描述，统一通过 Compose 编译器产出部署要求与逐服务配置清单。"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from modules.agent_runtime.source_context import safe_context_text
from modules.delivery.compose import NAME, _text_digest
from modules.delivery.compose_compiler import diff_config_manifests, validate_compose_source
from modules.projects.deployment_inventory import extract_env_template_hints
from packages.contracts.projects.deployment_requirements import DeploymentIssue, DeploymentService
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.releases.compose import (
    ComposeBuildSpec,
    ComposeReleaseSpec,
    ConfigHint,
    ServiceConfigRequirement,
)

__all__ = [
    "ComposeRequirementsResult",
    "diff_config_manifests",
    "inspect_compose",
    "inspect_compose_requirements",
]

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
    "secret_value_must_be_reference": "请移除明文凭据，运行时凭据通过 x-cloudhelm.secret_refs 或 secrets 引用。",
    "bind_mount_or_device_unsupported": "不能挂载宿主目录或设备。需要持久化时请声明命名卷。",
    "unsupported_compose_feature": "CloudHelm 不支持该字段，请核对移除它对应用的影响。",
    "unknown_compose_field": "当前解析器不识别该字段，请核对名称和位置。",
    "secret_slot_kind_required": "每个密钥槽必须声明 kind 为 env 或 file。",
    "duplicate_mount_target": "同一服务内的挂载目标路径发生冲突。",
    "duplicate_environment_target": "同一服务的同一环境变量不能被两个不同来源占用。",
    "duplicate_secret_slot": "存在重复声明的密钥槽位，请合并或重命名。",
    "parameter_default_conflict": "同一个未声明变量在不同位置使用了不一致的默认值。",
    "undeclared_secret_reference": "服务引用的 secrets 未在顶层 secrets 中声明。",
    "config_source_conflict": "同一 configs 项不能同时声明内联 content 和外部 file/external。",
    "env_file_path_invalid": "env_file 路径必须指向仓库内的相对路径。",
}
_FIELD = re.compile(r"\$(?:\.[A-Za-z0-9_-]{1,64}|\[[0-9]+\])*")
_PORT_TEXT = re.compile(r"(?:(?:(?:[0-9]{1,3}\.){3}[0-9]{1,3}:)?[0-9]{1,5}:)?[0-9]{1,5}(?:/tcp|/udp)?")


@dataclass(frozen=True, slots=True)
class ComposeRequirementsResult:
    services: tuple[DeploymentService, ...]
    issues: tuple[DeploymentIssue, ...]
    config_manifest: tuple[ServiceConfigRequirement, ...]
    build_args: tuple[ServiceConfigRequirement, ...]
    config_hints: tuple[ConfigHint, ...]
    compose_digest: str
    spec: ComposeReleaseSpec | None


def _service_name(value: object) -> bool:
    return isinstance(value, str) and bool(NAME.fullmatch(value)) and safe_context_text(value) == value


def _check_build(target: ComposeBuildSpec, path: str, paths: set[str], add) -> None:
    field = f"$.services.{target.service}.build"
    directory = PurePosixPath(path).parent / target.context
    if directory != PurePosixPath(".") and not any(file.startswith(f"{directory}/") for file in paths):
        add("compose", field + ".context", "build_context_missing", "当前提交的可读文件中没有这个构建目录。")
    elif str(directory / target.dockerfile) not in paths:
        add("compose", field + ".dockerfile", "build_dockerfile_missing", "构建目录中缺少可读取的 Dockerfile。")


def _format_raw_ports(items: object) -> tuple[str, ...]:
    if not isinstance(items, list):
        return ()
    result: list[str] = []
    for item in items:
        text = item
        if isinstance(item, dict):
            host, published, target = item.get("host_ip"), item.get("published"), item.get("target")
            protocol = item.get("protocol", "tcp")
            text = f"{host}:" if host is not None else ""
            text += f"{published}:{target}" if published is not None else str(target)
            if protocol != "tcp":
                text += f"/{protocol}"
        elif type(item) is int:
            text = str(item)
        if isinstance(text, str) and _PORT_TEXT.fullmatch(text):
            numbers = text.partition("/")[0].split(":")[-2:]
            if all(1 <= int(port) <= 65535 for port in numbers):
                result.append(text)
    return tuple(result)


def _services_from_spec(
    spec: ComposeReleaseSpec,
    build_targets: dict[str, ComposeBuildSpec],
) -> tuple[DeploymentService, ...]:
    items: list[DeploymentService] = []
    for name, service in spec.services.items():
        source = "build" if name in build_targets else "image"
        depends_on = tuple(service.depends_on or ())
        ports = tuple(
            f"{port.host_ip}:{port.published}:{port.target}"
            for port in service.ports
        )
        items.append(DeploymentService(name=name, image_source=source, depends_on=depends_on, ports=ports))
    return tuple(items)


def _summarize_raw_services(document: Mapping[str, Any]) -> tuple[DeploymentService, ...]:
    """当编译因字段错误未产出 spec 时，只读提取服务名、来源、依赖与端口摘要，不重复做校验。"""
    declarations = document.get("services")
    if not isinstance(declarations, dict) or not declarations or len(declarations) > 16:
        return ()
    services: list[DeploymentService] = []
    for name, spec in declarations.items():
        if not _service_name(name) or not isinstance(spec, dict):
            continue
        source = "build" if "build" in spec else ("image" if "image" in spec else "missing")
        raw_deps = spec.get("depends_on", ())
        depends_on = (
            tuple(dep for dep in raw_deps if _service_name(dep))
            if isinstance(raw_deps, (dict, list))
            else ()
        )
        ports = _format_raw_ports(spec.get("ports", ()))
        services.append(DeploymentService(name=name, image_source=source, depends_on=depends_on, ports=ports))
    return tuple(services)


def inspect_compose_requirements(
    compose_text: str | bytes,
    *,
    path: str = "compose.yaml",
    paths: set[str] | frozenset[str] | None = None,
    descriptor: ProjectDescriptor | None = None,
    files: Mapping[str, Any] | set[str] | frozenset[str] | None = None,
    read_file: Callable[[Any], bytes] | None = None,
    application_dir: str = ".",
) -> ComposeRequirementsResult:
    """统一通过 Compose 编译器检查源 Compose，返回服务摘要、诊断、逐服务配置清单、构建参数与配置提示。"""
    del application_dir
    issues: list[DeploymentIssue] = []

    def add(source, field, code, message, *, issue_path: str = path) -> None:
        if not _FIELD.fullmatch(field) or safe_context_text(field) != field:
            field = "$"
        issues.append(DeploymentIssue(source=source, path=issue_path, field=field, code=code, message=message))

    template_hints: tuple[ConfigHint, ...] = ()
    repo_paths: set[str] | None = set(paths) if paths is not None else None
    if isinstance(files, Mapping):
        template_hints, template_issues = extract_env_template_hints(files, read_file)
        issues.extend(template_issues)
        if repo_paths is None:
            repo_paths = set(files)
    elif isinstance(files, (set, frozenset)) and repo_paths is None:
        repo_paths = set(files)

    if isinstance(compose_text, bytes):
        try:
            source_text = compose_text.decode("utf-8")
        except UnicodeDecodeError:
            add("compose", "$", "compose_encoding", "请将 Compose 文件保存为 UTF-8 编码。")
            return ComposeRequirementsResult(
                services=(),
                issues=tuple(issues),
                config_manifest=(),
                build_args=(),
                config_hints=template_hints,
                compose_digest=_text_digest(""),
                spec=None,
            )
    else:
        source_text = compose_text

    document: dict[str, Any] = {}
    try:
        report = validate_compose_source(
            source_text,
            allow_build=True,
            document_out=document,
            descriptor=descriptor,
            template_hints=template_hints,
        )
    except (TypeError, ValueError, OverflowError, RecursionError):
        add("compose", "$", "compose_invalid", "请检查 YAML 嵌套层数、字段类型和取值范围。")
        return ComposeRequirementsResult(
            services=(),
            issues=tuple(dict.fromkeys(issues)),
            config_manifest=(),
            build_args=(),
            config_hints=template_hints,
            compose_digest=_text_digest(source_text),
            spec=None,
        )

    for item in report.diagnostics:
        issue_source = "project" if item.code == "release_delivery_services_mismatch" else "compose"
        add(issue_source, item.path, item.code, _MESSAGES.get(item.code, item.message))

    build_targets = {target.service: target for target in report.build_targets}
    if repo_paths is not None:
        for target in report.build_targets:
            _check_build(target, path, repo_paths, add)

    if report.spec is not None:
        services = _services_from_spec(report.spec, build_targets)
    else:
        services = _summarize_raw_services(document)

    return ComposeRequirementsResult(
        services=services,
        issues=tuple(dict.fromkeys(issues)),
        config_manifest=report.config_manifest,
        build_args=report.build_args,
        config_hints=report.config_hints,
        compose_digest=report.source_digest,
        spec=report.spec,
    )


def inspect_compose(
    path_or_source: str,
    raw: bytes | None = None,
    paths: set[str] | None = None,
    *,
    descriptor: ProjectDescriptor | None = None,
    files: Mapping[str, Any] | set[str] | frozenset[str] | None = None,
    application_dir: str = ".",
) -> tuple[tuple[DeploymentService, ...], tuple[DeploymentIssue, ...]]:
    """兼容单参数 compose_text 调用与既有 (path, raw, paths) 调用，返回服务列表与诊断。"""
    if raw is None:
        result = inspect_compose_requirements(
            path_or_source,
            paths=paths,
            descriptor=descriptor,
            files=files,
            application_dir=application_dir,
        )
    else:
        result = inspect_compose_requirements(
            raw,
            path=path_or_source,
            paths=paths,
            descriptor=descriptor,
            files=files,
            application_dir=application_dir,
        )
    return result.services, result.issues
