"""第一阶段 Compose 校验诊断与源 Compose 到 Release 规格的编译。"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

import yaml

from modules.compose.compose import (
    DENIED_FIELDS,
    ENV_NAME,
    INTERPOLATION,
    ROOT_FIELDS,
    SERVICE_FIELDS,
    ComposeParseError,
    _StrictLoader,
    _text_digest,
    extract_env_var_refs,
    is_secret_env_name,
    is_valid_env_interpolation,
    normalize_native_compose_slots,
)
from modules.compose.compose_delivery import DELIVERY_SUGGESTIONS, compile_runtime_spec
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.releases.compose import (
    COMPOSE_CONTRACT,
    ComposeBuildSpec,
    ComposeCompileResult,
    ComposeDiagnostic,
    ComposeValidationReport,
    ConfigHint,
    ConfigManifestChange,
    ConfigManifestDiff,
    PARSER_REVISION,
    ServiceConfigRequirement,
    build_arg_requirements_from_targets,
)


_SUGGESTIONS: dict[str, tuple[str, str]] = {
    "dependency_cycle": (
        "服务之间存在循环依赖。",
        "请检查列出的依赖路径，移除反向或多余的 depends_on 声明。",
    ),
    "dependency_healthcheck_missing": (
        "依赖服务没有可用的健康检查。",
        "请为依赖的服务启用 healthcheck 并提供可执行的 test 命令，或改用 service_started / service_completed_successfully。",
    ),
    "healthcheck_test_invalid": (
        "健康检查命令为空或参数太多。",
        "请提供包含 1 到 32 项的 test 数组。",
    ),
    "image_source_conflict": (
        "同一服务同时指定了构建目录和镜像。",
        "请只保留 build 或 image 中的一项。",
    ),
    "image_source_missing": (
        "服务缺少镜像来源。",
        "请声明 build 构建目录或指定 image。",
    ),
    **DELIVERY_SUGGESTIONS,
    "unsupported_compose_feature": (
        "该 Compose 字段超出 CloudHelm 支持的安全范围，不能进入构建或部署计划。",
        "请移除特权、宿主设备直通或宿主机网络模式字段；配置文件可使用 configs 或 x-cloudhelm.config_files，机密文件可使用 secrets 或 x-cloudhelm.secret_refs。",
    ),
    "unknown_compose_field": (
        "包含未纳入支持范围的 Compose 字段。",
        "请核对报错路径上的字段名和位置，移除未纳入 CloudHelm 支持范围的字段。",
    ),
    "duplicate_environment_target": (
        "同一服务的同一环境变量被多个参数或密钥来源同时占用。",
        "请为该服务的每个环境变量只保留一个明确来源，或将不同来源映射到不同的环境变量名。",
    ),
    "duplicate_secret_slot": (
        "存在重名的密钥槽位声明。",
        "请合并或重命名重复的密钥槽位，避免在 secrets 与 x-cloudhelm.secret_refs 中重复声明同名槽。",
    ),
    "duplicate_config_file_slot": (
        "存在重名的配置文件槽位声明。",
        "请合并或重命名重复的配置文件槽位。",
    ),
    "parameter_default_conflict": (
        "同一个未声明变量在不同位置写了不一致的默认值。",
        "请在 x-cloudhelm.parameters 中统一声明该参数，或在各处使用一致的默认值。",
    ),
    "undeclared_secret_reference": (
        "服务引用的 secrets 未在顶层 secrets 中声明。",
        "请在 Compose 顶层 secrets 中先声明该名称，再在对应服务的 secrets 列表中引用。",
    ),
    "config_source_conflict": (
        "同一顶层 configs 项同时声明了内联 content 与外部 file/external。",
        "请只保留 content（内联静态文本）或 file/external（托管配置文件）中的一种。",
    ),
    "env_file_path_invalid": (
        "env_file 路径无效或指向仓库外部。",
        "请填写仓库内相对路径（例如 .env 或 config/.env.example），不能使用绝对路径或 ..。",
    ),
    "readonly_secret_mode_required": (
        "机密文件的挂载权限只能是 0400 或 0440。",
        "请将机密文件 mode 调整为 '0400' 或 '0440'，禁止对所有用户开放读取。",
    ),
    "readonly_config_mode_required": (
        "只读配置文件的挂载权限只能是 0400、0440 或 0444。",
        "请将配置文件 mode 调整为只读权限（例如 '0444'）。",
    ),
    "digest_pinned_image_required": (
        "正式发布规格中的镜像必须固定 @sha256 摘要。",
        "为第三方镜像固定完整 digest（例如 postgres@sha256:...），或在源 Compose 中声明 build / 第三方 tag 由构建阶段解析固定。",
    ),
    "invalid_image_reference": (
        "镜像名称格式非法。",
        "请填写合法的 OCI 镜像引用（例如 postgres:17-alpine、redis:7-alpine 或 ghcr.io/org/app:v1.2），不要包含空白或非法字符。",
    ),
    "bind_mount_or_device_unsupported": (
        "不支持挂载宿主机目录或设备。",
        "持久化数据请使用顶层 volumes 声明的命名卷；只读配置文件请改用顶层 configs 内联对象或 x-cloudhelm.config_files。",
    ),
    "loopback_port_required": (
        "服务端口必须只绑定本机回环地址 127.0.0.1。",
        "请将端口改写为 '127.0.0.1:<host_port>:<container_port>' 或对象形式 {host_ip: '127.0.0.1', published: ..., target: ...}。",
    ),
    "only_bridge_networks_supported": (
        "仅支持 bridge 驱动网络。",
        "请在顶层 networks 中使用 driver: bridge，并通过 internal 或 egress（restricted / allowed）声明出网策略。",
    ),
    "compose_network_egress_conflict": (
        "网络的 internal 与 egress 设置冲突。",
        "egress: restricted 对应 internal: true，egress: allowed 对应 internal: false，两者保留其一或保持一致即可。",
    ),
    "interpolation_unsupported": (
        "环境变量以外的字段不支持变量插值，环境变量中仅支持 ${VAR} 与 ${VAR:-default}。",
        "请在 environment 中使用 ${VAR} 或 ${VAR:-default}，并在 x-cloudhelm.parameters / secret_refs 中声明需要按环境配置的槽位。",
    ),
    "undeclared_controlled_variable": (
        "变量引用未在 x-cloudhelm 中为当前服务声明，且未提供默认值。",
        "请在 x-cloudhelm.parameters 或 x-cloudhelm.secret_refs 中把当前服务加入 services 列表，或使用 ${VAR:-default} 提供非敏感默认值。",
    ),
    "secret_value_must_be_reference": (
        "敏感环境变量不能以明文或普通参数形式写入 Compose。",
        "请在 x-cloudhelm.secret_refs 中声明该变量，并在 environment 中使用 '${NAME}'。",
    ),
    "non_root_user_required": (
        "容器运行用户不能使用 root 或 0。",
        "请将 user 改为非 root 用户名或数字 UID[:GID]（例如 node、nginx 或 1000:1000）。",
    ),
    "cloudhelm_label_prefix_forbidden": (
        "服务 labels 不能使用平台保留前缀 cloudhelm.。",
        "请更换其他标签前缀（例如 com.example.*）。",
    ),
    "tmpfs_size_required": (
        "tmpfs 挂载必须声明明确的内存大小上限（64KiB～1GiB）。",
        "请改写为 '/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777' 或 {target: '/tmp', size: '16m'}。",
    ),
    "only_bounded_json_file_logging_supported": (
        "仅支持带明确轮转上限的 json-file 日志配置。",
        "请将 logging 设为 driver: json-file，并在 options 中指定 max-size（如 '10m'）与 max-file（1～10）。",
    ),
    "docker_socket_unsupported": (
        "禁止引用 Docker socket 或平台密钥路径。",
        "请移除 docker.sock 或平台内部私有路径。",
    ),
    "external_or_host_file_config_unsupported": (
        "configs 不能引用宿主机文件或 external 外部对象。",
        "请在顶层 configs.<name>.content 中内联只读配置文本（不超过 64KiB）。",
    ),
}

_SOURCE_DENIED_FIELDS = DENIED_FIELDS - {"build"}
_SOURCE_ROOT_FIELDS = ROOT_FIELDS | {"secrets"}
_SOURCE_SERVICE_FIELDS = SERVICE_FIELDS | {"env_file", "secrets"}
_PINNED_IMAGE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
_DOMAIN_COMPONENT = r"(?:[A-Za-z0-9]|[A-Za-z0-9][A-Za-z0-9-]*[A-Za-z0-9])"
_REGISTRY = rf"(?:{_DOMAIN_COMPONENT}(?:\.{_DOMAIN_COMPONENT})+(?::[0-9]{{1,5}})?|{_DOMAIN_COMPONENT}:[0-9]{{1,5}}|localhost)"
_REPO_SEGMENT = r"[a-z0-9]+(?:(?:[._]|__|[-]+)[a-z0-9]+)*"
_TAG = r":[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"
_UNPINNED_IMAGE = re.compile(
    rf"^(?:{_REGISTRY}/)?{_REPO_SEGMENT}(?:/{_REPO_SEGMENT})*(?:{_TAG})?$"
)
_BUILD_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


_UNKNOWN_TOP_LEVEL_RE = re.compile(r"^\$\.[^.\[\]]+$")
_UNKNOWN_X_CLOUDHELM_TOP_RE = re.compile(r"^\$\.x-cloudhelm\.[^.\[\]]+$")
_UNKNOWN_X_CLOUDHELM_SLOT_RE = re.compile(
    r"^\$\.x-cloudhelm\.(?:parameters|secret_refs|secrets|config_files)\.[^.\[\]]+\..+$"
)
_UNKNOWN_X_CLOUDHELM_WORKLOAD_RE = re.compile(r"^\$\.x-cloudhelm\.workloads\.[^.\[\]]+\..+$")
_UNKNOWN_SERVICE_FIELD_RE = re.compile(r"^\$\.services\.[^.\[\]]+\.[^.\[\]]+$")


def _is_valid_image_name(value: str) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 255 and bool(_UNPINNED_IMAGE.fullmatch(value))


def _unknown_compose_field_suggestion(path: str) -> str:
    if _UNKNOWN_X_CLOUDHELM_TOP_RE.fullmatch(path):
        return (
            "x-cloudhelm 顶层仅允许 contract、parameters、secret_refs、config_files、workloads"
            "（没有 services、entry_service 或 project 字段）；"
            "若无动态参数/密钥/托管配置文件，可直接省略整个 x-cloudhelm 段。"
        )
    if _UNKNOWN_X_CLOUDHELM_SLOT_RE.fullmatch(path):
        return "请核对该 x-cloudhelm 槽位的允许字段；绑定服务请使用 services: [<服务名>, ...] 列表，不使用单数 service。"
    if _UNKNOWN_X_CLOUDHELM_WORKLOAD_RE.fullmatch(path):
        return (
            "x-cloudhelm.workloads.<服务名> 仅允许 kind、readiness_command、heartbeat_file、"
            "heartbeat_max_age_seconds、drain_command、drain_timeout_seconds、handover_mode、fail_on_drain_timeout。"
        )
    if _UNKNOWN_TOP_LEVEL_RE.fullmatch(path):
        return "Compose 顶层仅允许 name, services, networks, volumes, configs, secrets, x-cloudhelm（不要写 version）。"
    if _UNKNOWN_SERVICE_FIELD_RE.fullmatch(path):
        return (
            "请检查服务级允许字段（如 build 与 image 二选一、不支持 container_name 等字段；"
            "常用字段包括 build、image、ports、environment、networks、volumes、command、restart、healthcheck、depends_on、configs、secrets、env_file、logging）。"
        )
    return "请核对报错路径上的字段名和位置，移除未纳入 CloudHelm 支持范围的字段。"


def _diagnostic(path: str, code: str, *, severity: str = "error", detail: str | None = None) -> ComposeDiagnostic:
    message, suggestion = _SUGGESTIONS.get(
        code,
        (f"Compose 校验失败：{code}。", "请按 CloudHelm Compose 规范修正该字段。"),
    )
    if code == "unknown_compose_field":
        suggestion = _unknown_compose_field_suggestion(path)
    if detail:
        message = f"{message.removesuffix('。')}（{detail}）。"
    return ComposeDiagnostic(path=path, code=code, severity=severity, message=message, suggestion=suggestion)


def _safe_relative_path(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw or raw.startswith("/") or "\\" in raw:
        return None
    parts = PurePosixPath(raw).parts
    if ".." in parts:
        return None
    return "/".join(parts) or "."


def _parse_build_spec(service_name: str, raw_build: Any, diagnostics: list[ComposeDiagnostic]) -> ComposeBuildSpec | None:
    path = f"$.services.{service_name}.build"
    if isinstance(raw_build, str):
        context = _safe_relative_path(raw_build)
        if context is None:
            diagnostics.append(_diagnostic(path, "build_context_path_invalid", detail="需使用工作区内相对路径"))
            return None
        return ComposeBuildSpec(service=service_name, context=context)
    if not isinstance(raw_build, dict):
        diagnostics.append(_diagnostic(path, "build_spec_invalid", detail="build 必须为相对路径或对象"))
        return None
    unknown = set(raw_build) - {"context", "dockerfile", "target", "args"}
    if unknown:
        diagnostics.append(_diagnostic(
            f"{path}.{sorted(unknown)[0]}",
            "unsupported_compose_feature",
            detail="build 仅允许 context/dockerfile/target/args",
        ))
        return None
    context = _safe_relative_path(raw_build.get("context", "."))
    if context is None:
        diagnostics.append(_diagnostic(f"{path}.context", "build_context_path_invalid"))
        return None
    dockerfile = raw_build.get("dockerfile", "Dockerfile")
    if _safe_relative_path(dockerfile) in (None, "."):
        diagnostics.append(_diagnostic(f"{path}.dockerfile", "build_dockerfile_path_invalid"))
        return None
    raw_target = raw_build.get("target")
    target: str | None = None
    if raw_target is not None:
        if not isinstance(raw_target, str) or not _BUILD_TARGET_RE.fullmatch(raw_target):
            diagnostics.append(_diagnostic(f"{path}.target", "build_target_invalid"))
            return None
        target = raw_target
    raw_args = raw_build.get("args", {})
    args: dict[str, str] = {}
    if isinstance(raw_args, dict):
        if len(raw_args) > 32:
            diagnostics.append(_diagnostic(f"{path}.args", "build_args_invalid"))
            return None
        entries: list[tuple[Any, Any, str]] = [
            (key, value, f"{path}.args.{key}") for key, value in raw_args.items()
        ]
    elif isinstance(raw_args, list):
        if len(raw_args) > 32:
            diagnostics.append(_diagnostic(f"{path}.args", "build_args_invalid"))
            return None
        entries = []
        for idx, item in enumerate(raw_args):
            item_path = f"{path}.args[{idx}]"
            if not isinstance(item, str) or not item:
                diagnostics.append(_diagnostic(item_path, "build_args_invalid"))
                continue
            if "=" in item:
                key, value = item.split("=", 1)
                entries.append((key, value, item_path))
            else:
                entries.append((item, None, item_path))
    else:
        diagnostics.append(_diagnostic(f"{path}.args", "build_args_invalid"))
        return None

    for key, value, item_path in entries:
        if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
            diagnostics.append(_diagnostic(item_path, "invalid_environment_name"))
            continue
        if is_secret_env_name(key):
            diagnostics.append(_diagnostic(
                item_path, "secret_value_must_be_reference", detail="构建参数不能传递敏感凭据",
            ))
            continue
        if key in args:
            diagnostics.append(_diagnostic(item_path, "duplicate_environment_name"))
            continue
        if value is None:
            args[key] = f"${{{key}}}"
            continue
        if type(value) is bool:
            args[key] = "true" if value else "false"
            continue
        if isinstance(value, (int, float)):
            args[key] = str(value)
            continue
        if not isinstance(value, str):
            diagnostics.append(_diagnostic(item_path, "string_values_required"))
            continue
        if not is_valid_env_interpolation(value):
            diagnostics.append(_diagnostic(item_path, "interpolation_unsupported"))
            continue
        if any(is_secret_env_name(var_name) for var_name, _ in extract_env_var_refs(value)):
            diagnostics.append(_diagnostic(
                item_path, "secret_value_must_be_reference", detail="构建参数不能引用敏感凭据",
            ))
            continue
        args[key] = value
    return ComposeBuildSpec(service=service_name, context=context, dockerfile=dockerfile, target=target, args=args)


def _normalize_short_volume(
    item: Any, known_volumes: set[str], service_path: str, diagnostics: list[ComposeDiagnostic],
) -> Any:
    if not isinstance(item, str):
        return item
    if INTERPOLATION.search(item):
        diagnostics.append(_diagnostic(service_path, "interpolation_unsupported"))
        return item
    parts = item.split(":")
    if len(parts) not in {2, 3}:
        diagnostics.append(_diagnostic(service_path, "bind_mount_or_device_unsupported"))
        return item
    source, target = parts[0], parts[1]
    if "/" in source or "\\" in source or source.startswith(".") or source not in known_volumes:
        diagnostics.append(_diagnostic(
            service_path, "bind_mount_or_device_unsupported", detail="短语法源路径只支持顶层已声明的命名卷",
        ))
        return item
    read_only = False
    if len(parts) == 3:
        if parts[2] == "ro":
            read_only = True
        elif parts[2] != "rw":
            diagnostics.append(_diagnostic(service_path, "unknown_compose_field", detail="卷模式只支持 ro 或 rw"))
            return item
    return {"type": "volume", "source": source, "target": target, "read_only": read_only}


def _load_raw_document(source_text: str) -> tuple[dict[str, Any] | None, list[ComposeDiagnostic]]:
    diagnostics: list[ComposeDiagnostic] = []
    if not isinstance(source_text, str) or not source_text.strip():
        return None, [_diagnostic("$", "compose_source_required")]
    try:
        for token in yaml.scan(source_text):
            if isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken)):
                diagnostics.append(_diagnostic("$", "yaml_anchor_alias_unsupported"))
                return None, diagnostics
            if isinstance(token, yaml.tokens.TagToken):
                diagnostics.append(_diagnostic("$", "yaml_tag_unsupported"))
                return None, diagnostics
        document = yaml.load(source_text, Loader=_StrictLoader)
    except ComposeParseError as error:
        diagnostics.append(_diagnostic(error.path, error.code))
        return None, diagnostics
    except yaml.YAMLError:
        diagnostics.append(_diagnostic("$", "invalid_yaml"))
        return None, diagnostics
    if not isinstance(document, dict):
        diagnostics.append(_diagnostic("$", "compose_document_mapping_required"))
        return None, diagnostics
    return document, diagnostics


def _check_service_env_diagnostics(service_name: str, env: Any, diagnostics: list[ComposeDiagnostic]) -> None:
    if isinstance(env, dict):
        for env_key, env_val in env.items():
            if isinstance(env_val, str) and not is_valid_env_interpolation(env_val):
                diagnostics.append(_diagnostic(
                    f"$.services.{service_name}.environment.{env_key}", "interpolation_unsupported",
                ))
    elif isinstance(env, list):
        for index, item in enumerate(env):
            if isinstance(item, str) and "=" in item:
                _, env_val = item.split("=", 1)
                if not is_valid_env_interpolation(env_val):
                    diagnostics.append(_diagnostic(
                        f"$.services.{service_name}.environment[{index}]", "interpolation_unsupported",
                    ))


def _match_template_for_env_file(
    env_file_path: str,
    template_hints: tuple[ConfigHint, ...],
) -> ConfigHint | None:
    """为 env_file 匹配对应的示例模板文件，绝不读取真实 .env。"""
    by_path = {hint.path: hint for hint in template_hints}
    if env_file_path in by_path:
        return by_path[env_file_path]
    parent = PurePosixPath(env_file_path).parent
    prefix = "" if str(parent) == "." else f"{parent}/"
    for suffix in (".env.example", ".env.sample", ".env.template", ".env.schema"):
        candidate = f"{prefix}{suffix}"
        if candidate in by_path:
            return by_path[candidate]
    return None


def _build_config_hints(
    env_files_by_path: Mapping[str, list[str]],
    template_hints: tuple[ConfigHint, ...],
) -> tuple[ConfigHint, ...]:
    hints: list[ConfigHint] = []
    used_templates: set[str] = set()
    for rel_path, svc_list in env_files_by_path.items():
        matched = _match_template_for_env_file(rel_path, template_hints)
        services_tuple = tuple(svc_list)
        joined_services = "、".join(services_tuple)
        if matched is not None:
            used_templates.add(matched.path)
            if matched.path == rel_path:
                message = f"服务 {joined_services} 引用了示例环境文件 {rel_path}，已提取其中声明的键名供配置参考，上线时不会加载本地文件。"
            else:
                message = (
                    f"服务 {joined_services} 引用了 env_file「{rel_path}」，已从同目录示例文件 {matched.path} 提取候选键名；"
                    "平台不会读取真实 .env，请按环境单独配置参数或密钥。"
                )
            hints.append(
                ConfigHint(
                    source="env_file",
                    path=rel_path,
                    services=services_tuple,
                    keys=matched.keys,
                    line_numbers=dict(matched.line_numbers),
                    message=message,
                )
            )
        else:
            hints.append(
                ConfigHint(
                    source="env_file",
                    path=rel_path,
                    services=services_tuple,
                    keys=(),
                    line_numbers={},
                    message=(
                        f"服务 {joined_services} 引用了 env_file「{rel_path}」。平台不会读取本地 .env 文件，"
                        "请在 Compose 或目标环境配置中声明并填写所需参数或密钥。"
                    ),
                )
            )
    for hint in template_hints:
        if hint.path not in used_templates:
            hints.append(hint)
    return tuple(hints)


def _prepare_compiled_document(
    document: dict[str, Any],
    *,
    allow_build: bool,
    built_images: Mapping[str, str] | None,
    default_network: str,
    template_hints: tuple[ConfigHint, ...] = (),
) -> tuple[dict[str, Any], list[ComposeBuildSpec], list[str], list[ComposeDiagnostic], tuple[ConfigHint, ...]]:
    compiled = copy.deepcopy(document)
    build_targets: list[ComposeBuildSpec] = []
    changes: list[str] = []
    diagnostics: list[ComposeDiagnostic] = []
    env_files_by_path: dict[str, list[str]] = {}

    for key in list(compiled):
        if key in _SOURCE_DENIED_FIELDS or (key == "build" and not allow_build):
            diagnostics.append(_diagnostic(f"$.{key}", "unsupported_compose_feature"))
        elif key not in _SOURCE_ROOT_FIELDS:
            diagnostics.append(_diagnostic(f"$.{key}", "unknown_compose_field"))

    if not compiled.get("name"):
        compiled["name"] = "cloudhelm-project"
        changes.append("未声明顶层 name，已按默认项目名补齐。")

    services = compiled.get("services")
    if not isinstance(services, dict) or not services:
        diagnostics.append(_diagnostic("$.services", "service_count_out_of_bounds"))
        return compiled, build_targets, changes, diagnostics, _build_config_hints(env_files_by_path, template_hints)

    volumes = compiled.get("volumes")
    known_volumes = set(volumes) if isinstance(volumes, dict) else set()
    networks = compiled.get("networks")
    if networks is None:
        networks = {}
        compiled["networks"] = networks
    if not isinstance(networks, dict):
        diagnostics.append(_diagnostic("$.networks", "object_required"))
        return compiled, build_targets, changes, diagnostics, _build_config_hints(env_files_by_path, template_hints)

    need_default_network = False
    for service_name, raw_service in list(services.items()):
        if not isinstance(raw_service, dict):
            diagnostics.append(_diagnostic(f"$.services.{service_name}", "object_required"))
            continue
        allowed_fields = _SOURCE_SERVICE_FIELDS | ({"build"} if allow_build else set())
        for key in list(raw_service):
            if key in (_SOURCE_DENIED_FIELDS if allow_build else DENIED_FIELDS):
                diagnostics.append(_diagnostic(f"$.services.{service_name}.{key}", "unsupported_compose_feature"))
            elif key not in allowed_fields:
                diagnostics.append(_diagnostic(f"$.services.{service_name}.{key}", "unknown_compose_field"))

        if "build" in raw_service and "image" in raw_service:
            diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "image_source_conflict"))
        elif "build" not in raw_service and "image" not in raw_service:
            diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "image_source_missing"))
        if "build" in raw_service and allow_build:
            target = _parse_build_spec(service_name, raw_service["build"], diagnostics)
            if target is not None:
                build_targets.append(target)
            raw_service.pop("build")
            if built_images and service_name in built_images:
                raw_service["image"] = built_images[service_name]
                changes.append(f"服务 {service_name} 的 build 已替换为固定制品镜像。")
            elif built_images is None:
                # 干跑校验阶段填入占位摘要，继续检查其余运行字段。
                raw_service["image"] = f"cloudhelm-build-{service_name}@sha256:" + "0" * 64
            else:
                diagnostics.append(_diagnostic(
                    f"$.services.{service_name}.image",
                    "built_image_digest_missing",
                    detail=f"缺少服务 {service_name} 的不可变制品摘要",
                ))
        elif "image" in raw_service and "build" not in raw_service and allow_build and built_images is None:
            raw_image = raw_service["image"]
            if not isinstance(raw_image, str) or not raw_image:
                diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "nonempty_string_required"))
            elif INTERPOLATION.search(raw_image):
                diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "interpolation_unsupported"))
            elif "@" in raw_image:
                name_part, _, _ = raw_image.partition("@")
                if not _PINNED_IMAGE.fullmatch(raw_image):
                    diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "digest_pinned_image_required"))
                elif not _is_valid_image_name(name_part):
                    diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "invalid_image_reference"))
            elif _is_valid_image_name(raw_image):
                # 构建前干跑校验允许合法第三方镜像 tag，临时填入占位摘要完成其余字段检查。
                raw_service["image"] = f"{raw_image}@sha256:" + "0" * 64
            else:
                diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "invalid_image_reference"))

        if "networks" not in raw_service or not raw_service["networks"]:
            need_default_network = True
            raw_service["networks"] = [default_network]
            changes.append(f"服务 {service_name} 已接入默认内部网络 {default_network}。")

        if isinstance(raw_service.get("volumes"), list):
            normalized_mounts = []
            for idx, mount in enumerate(raw_service["volumes"]):
                norm = _normalize_short_volume(
                    mount, known_volumes, f"$.services.{service_name}.volumes[{idx}]", diagnostics,
                )
                if norm is not mount:
                    changes.append(f"服务 {service_name} 的命名卷短语法已规范化为 volume 长语法。")
                normalized_mounts.append(norm)
            raw_service["volumes"] = normalized_mounts

        _check_service_env_diagnostics(service_name, raw_service.get("environment"), diagnostics)

    try:
        env_files_by_path, native_changes = normalize_native_compose_slots(compiled)
        changes.extend(native_changes)
    except ComposeParseError as error:
        diagnostics.append(_diagnostic(error.path, error.code, detail=error.detail))

    if need_default_network and default_network not in networks:
        networks[default_network] = {"driver": "bridge", "egress": "restricted", "internal": True}
        changes.append(f"已补齐顶层内部网络 {default_network}（egress: restricted）。")

    hints = _build_config_hints(env_files_by_path, template_hints)
    return compiled, build_targets, changes, diagnostics, hints


def validate_compose_source(
    source_text: str,
    *,
    allow_build: bool = True,
    default_network: str = "application",
    document_out: dict[str, Any] | None = None,
    descriptor: ProjectDescriptor | None = None,
    template_hints: tuple[ConfigHint, ...] = (),
) -> ComposeValidationReport:
    """校验 Compose 并返回编译后的运行规格、逐服务配置清单、构建参数与配置提示。"""
    source_digest = _text_digest(source_text) if isinstance(source_text, str) else _text_digest("")
    document, diagnostics = _load_raw_document(source_text)
    if document is None:
        return ComposeValidationReport(
            valid=False,
            contract=COMPOSE_CONTRACT,
            parser_revision=PARSER_REVISION,
            source_digest=source_digest,
            config_hints=template_hints,
            diagnostics=tuple(diagnostics),
        )
    if document_out is not None:
        document_out.update(document)
    compiled, build_targets, _, prep_diags, config_hints = _prepare_compiled_document(
        document,
        allow_build=allow_build,
        built_images=None,
        default_network=default_network,
        template_hints=template_hints,
    )
    diagnostics.extend(prep_diags)
    contract = COMPOSE_CONTRACT
    parser_revision = PARSER_REVISION
    spec = None
    runtime_inputs = ()
    build_args = build_arg_requirements_from_targets(tuple(build_targets))
    config_manifest = build_args
    if not diagnostics:
        try:
            spec = compile_runtime_spec(compiled, build_targets, descriptor)
            contract, parser_revision = spec.contract, spec.parser_revision
            runtime_inputs = spec.runtime_inputs()
            build_args = spec.build_arg_requirements()
            config_manifest = spec.config_manifest()
        except ComposeParseError as error:
            diagnostics.append(_diagnostic(error.path, error.code, detail=error.detail))
    return ComposeValidationReport(
        valid=not diagnostics,
        contract=contract,
        parser_revision=parser_revision,
        source_digest=source_digest,
        build_targets=tuple(build_targets),
        runtime_inputs=runtime_inputs,
        config_manifest=config_manifest,
        build_args=build_args,
        config_hints=config_hints,
        spec=spec,
        diagnostics=tuple(diagnostics),
    )


def compile_source_compose_to_release(
    source_text: str,
    built_images: Mapping[str, str],
    *,
    default_network: str = "application",
    descriptor: ProjectDescriptor | None = None,
    template_hints: tuple[ConfigHint, ...] = (),
) -> ComposeCompileResult:
    """将源 Compose（含可选 build 与第三方镜像）编译为不可变的 Release 规格。"""
    document, diagnostics = _load_raw_document(source_text)
    if document is None:
        first = diagnostics[0]
        raise ComposeParseError(first.path, first.code)
    for service_name, image in built_images.items():
        if not isinstance(image, str) or not _PINNED_IMAGE.fullmatch(image):
            raise ComposeParseError(f"$.services.{service_name}.image", "digest_pinned_image_required")
    compiled, build_targets, changes, prep_diags, config_hints = _prepare_compiled_document(
        document,
        allow_build=True,
        built_images=built_images,
        default_network=default_network,
        template_hints=template_hints,
    )
    if prep_diags:
        first = prep_diags[0]
        raise ComposeParseError(first.path, first.code)
    release = compile_runtime_spec(compiled, build_targets, descriptor, built_images)
    return ComposeCompileResult(
        release=release,
        build_targets=tuple(build_targets),
        config_manifest=release.config_manifest(),
        build_args=release.build_arg_requirements(),
        config_hints=config_hints,
        compiled_changes=tuple(changes),
        diagnostics=(),
    )


_DIFF_FIELDS = (
    "scope",
    "usage_stage",
    "name",
    "source_name",
    "target",
    "purpose",
    "parameter_type",
    "constraints",
    "required",
    "default_value",
    "default_source",
    "mode",
)
_FILE_SCOPES = frozenset({"runtime_secret_file", "runtime_config_file"})
_ENV_SCOPES = frozenset({"build_arg", "runtime_parameter", "runtime_secret_env"})


def _changed_fields(previous: ServiceConfigRequirement, current: ServiceConfigRequirement) -> tuple[str, ...]:
    return tuple(
        field for field in _DIFF_FIELDS
        if getattr(previous, field) != getattr(current, field)
    )


def _pair_by_unique_key(
    old_items: list[ServiceConfigRequirement],
    new_items: list[ServiceConfigRequirement],
    key_fn,
) -> tuple[
    list[tuple[ServiceConfigRequirement, ServiceConfigRequirement]],
    list[ServiceConfigRequirement],
    list[ServiceConfigRequirement],
]:
    old_buckets: dict[Any, list[ServiceConfigRequirement]] = {}
    new_buckets: dict[Any, list[ServiceConfigRequirement]] = {}
    for item in old_items:
        key = key_fn(item)
        if key is not None:
            old_buckets.setdefault(key, []).append(item)
    for item in new_items:
        key = key_fn(item)
        if key is not None:
            new_buckets.setdefault(key, []).append(item)

    paired: list[tuple[ServiceConfigRequirement, ServiceConfigRequirement]] = []
    matched_old: set[int] = set()
    matched_new: set[int] = set()
    for key, old_group in old_buckets.items():
        new_group = new_buckets.get(key)
        if new_group is not None and len(old_group) == 1 and len(new_group) == 1:
            paired.append((old_group[0], new_group[0]))
            matched_old.add(id(old_group[0]))
            matched_new.add(id(new_group[0]))
    rem_old = [item for item in old_items if id(item) not in matched_old]
    rem_new = [item for item in new_items if id(item) not in matched_new]
    return paired, rem_old, rem_new


def diff_config_manifests(
    previous: tuple[ServiceConfigRequirement, ...],
    current: tuple[ServiceConfigRequirement, ...],
) -> ConfigManifestDiff:
    """比较前后两份逐服务配置清单，识别新增、删除、修改及受影响的服务。"""
    rem_old = list(previous)
    rem_new = list(current)
    all_pairs: list[tuple[ServiceConfigRequirement, ServiceConfigRequirement]] = []

    match_stages = (
        lambda item: (item.service, item.scope, item.name, item.source_name),
        lambda item: (item.service, item.name) if item.scope in _ENV_SCOPES else None,
        lambda item: (item.service, item.scope, item.source_name) if item.scope in _FILE_SCOPES else None,
        lambda item: (item.service, item.target) if item.scope in _FILE_SCOPES and item.target else None,
        lambda item: (item.service, item.scope, item.source_name) if item.scope in _ENV_SCOPES else None,
    )
    for key_fn in match_stages:
        paired, rem_old, rem_new = _pair_by_unique_key(rem_old, rem_new, key_fn)
        all_pairs.extend(paired)

    changes: list[ConfigManifestChange] = []
    for old_item, new_item in all_pairs:
        fields = _changed_fields(old_item, new_item)
        if fields:
            changes.append(
                ConfigManifestChange(
                    service=new_item.service,
                    scope=new_item.scope,
                    name=new_item.name,
                    source_name=new_item.source_name,
                    changed_fields=fields,
                    previous=old_item,
                    current=new_item,
                )
            )

    added = tuple(sorted(rem_new, key=lambda item: (item.service, item.scope, item.name, item.source_name)))
    removed = tuple(sorted(rem_old, key=lambda item: (item.service, item.scope, item.name, item.source_name)))
    changed = tuple(sorted(changes, key=lambda item: (item.service, item.scope, item.name, item.source_name)))
    affected = tuple(sorted(
        {item.service for item in added}
        | {item.service for item in removed}
        | {item.service for item in changed}
    ))
    return ConfigManifestDiff(
        added=added,
        removed=removed,
        changed=changed,
        affected_services=affected,
    )
