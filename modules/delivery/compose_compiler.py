"""Stage-one Compose validation diagnostics and controlled source-to-Release compilation."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

import yaml

from modules.delivery.compose import (
    CONTROLLED_VAR_MARKER,
    DENIED_FIELDS,
    ENV_NAME,
    INTERPOLATION,
    NAME,
    ROOT_FIELDS,
    SECRET_NAME,
    SERVICE_FIELDS,
    ComposeParseError,
    _StrictLoader,
    _text_digest,
)
from modules.delivery.compose_delivery import DELIVERY_SUGGESTIONS, compile_runtime_spec
from packages.contracts.p1.compose_contracts import (
    COMPOSE_CONTRACT,
    COMPOSE_CONTRACT_R2,
    PARSER_REVISION,
    PARSER_REVISION_R2,
    ComposeBuildSpec,
    ComposeCompileResult,
    ComposeDiagnostic,
    ComposeValidationReport,
)
from packages.contracts.p1.project_descriptor import ProjectDelivery


_SUGGESTIONS: dict[str, tuple[str, str]] = {
    "dependency_cycle": (
        "服务之间存在循环依赖。",
        "请检查列出的依赖路径，移除反向或多余的 depends_on 声明。",
    ),
    "dependency_healthcheck_missing": (
        "依赖服务没有可用的健康检查。",
        "请为依赖的服务启用 healthcheck 并提供可执行的 test 命令。",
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
        "请声明 build 构建目录或指定带摘要的 image。",
    ),
    **DELIVERY_SUGGESTIONS,
    "unsupported_compose_feature": (
        "该 Compose 字段超出 CloudHelm 受控安全子集，禁止进入构建或部署计划。",
        "移除特权/宿主直通/外部文件字段；如需配置文件请改用内联只读 configs，如需环境变量请改用 x-cloudhelm.parameters/secret_refs。",
    ),
    "unknown_compose_field": (
        "包含未纳入受控子集的 Compose 字段。",
        "仅保留支持的字段（image/environment/networks/volumes/ports/command/restart/healthcheck/depends_on/read_only/tmpfs/mem_limit/cpus/pids_limit/user/working_dir/entrypoint/dns_opt/stop_grace_period/stop_signal/configs/logging）。",
    ),
    "digest_pinned_image_required": (
        "镜像未固定不可变 @sha256 摘要。",
        "为第三方镜像固定完整 digest（例如 postgres@sha256:...），或在源 Compose 中声明受控 build 由平台编译替换。",
    ),
    "bind_mount_or_device_unsupported": (
        "禁止任意宿主机 bind mount 或设备挂载。",
        "持久化数据请使用顶层 volumes 声明的受管命名卷；只读配置文件请改用顶层 configs 内联对象挂载。",
    ),
    "loopback_port_required": (
        "服务端口必须仅绑定本机回环地址 127.0.0.1。",
        "将端口改写为 '127.0.0.1:<host_port>:<container_port>' 或对象形式 {host_ip: '127.0.0.1', published: ..., target: ...}，外部流量由受控代理接入。",
    ),
    "only_internal_bridge_networks_supported": (
        "网络必须为显式内部桥接网络（driver: bridge, internal: true）。",
        "在顶层 networks 中设置 internal: true（不要使用 host 网络或默认外网桥）。",
    ),
    "interpolation_unsupported": (
        "禁止隐式宿主环境变量插值或带默认回退的插值语法。",
        "在 x-cloudhelm.parameters 或 x-cloudhelm.secret_refs 中显式声明同服务变量，再于 environment 中使用 '${VAR}' 或 '__CH_PARAMETER:VAR__'。",
    ),
    "undeclared_controlled_variable": (
        "变量引用未在 x-cloudhelm 中为当前服务显式声明。",
        "在 x-cloudhelm.parameters（非敏感，支持 enum/string/integer/boolean/url）或 x-cloudhelm.secret_refs（敏感引用）中补齐声明。",
    ),
    "secret_value_must_be_reference": (
        "疑似敏感环境变量禁止以明文或普通参数形式出现。",
        "在 x-cloudhelm.secret_refs 中登记该变量，并将其值设为 '${NAME}' 或 '__CH_SECRET_REF:NAME__'。",
    ),
    "non_root_numeric_user_required": (
        "容器运行用户必须为显式非 root 数字 UID（如 '1000:1000'）。",
        "将 user 改为非零数字 UID[:GID]（例如 '1000:1000'），不要使用 root 或 0。",
    ),
    "tmpfs_size_required": (
        "tmpfs 挂载必须声明明确的内存大小上限（64KiB～1GiB）。",
        "改写为 '/tmp:rw,nosuid,nodev,noexec,size=16m' 或 {target: '/tmp', size: '16m'}。",
    ),
    "only_bounded_json_file_logging_supported": (
        "仅支持带明确轮转上限的 json-file 日志配置。",
        "将 logging 设为 driver: json-file，并在 options 中指定 max-size（如 '10m'）与 max-file（1～10）。",
    ),
    "docker_socket_unsupported": (
        "禁止任何形式的 Docker socket 或控制面秘密路径引用。",
        "移除 docker.sock 或控制面私有路径。",
    ),
    "external_or_host_file_config_unsupported": (
        "configs 禁止引用宿主机文件或 external 外部对象。",
        "在顶层 configs.<name>.content 中内联只读配置文本（≤64KiB），由平台纳入 Release 摘要。",
    ),
}

_SOURCE_DENIED_FIELDS = DENIED_FIELDS - {"build"}
_PINNED_IMAGE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")


def _diagnostic(path: str, code: str, *, severity: str = "error", detail: str | None = None) -> ComposeDiagnostic:
    message, suggestion = _SUGGESTIONS.get(code, (f"Compose 校验失败：{code}。", "按 CloudHelm 受控 Compose 子集规范修正该字段。"))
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
    unknown = set(raw_build) - {"context", "dockerfile", "args"}
    if unknown:
        diagnostics.append(_diagnostic(f"{path}.{sorted(unknown)[0]}", "unsupported_compose_feature",
                                       detail="build 仅允许 context/dockerfile/args"))
        return None
    context = _safe_relative_path(raw_build.get("context", "."))
    if context is None:
        diagnostics.append(_diagnostic(f"{path}.context", "build_context_path_invalid"))
        return None
    dockerfile = raw_build.get("dockerfile", "Dockerfile")
    if _safe_relative_path(dockerfile) in (None, "."):
        diagnostics.append(_diagnostic(f"{path}.dockerfile", "build_dockerfile_path_invalid"))
        return None
    raw_args = raw_build.get("args", {})
    if not isinstance(raw_args, dict) or len(raw_args) > 32:
        diagnostics.append(_diagnostic(f"{path}.args", "build_args_invalid"))
        return None
    args: dict[str, str] = {}
    for key, value in raw_args.items():
        if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
            diagnostics.append(_diagnostic(f"{path}.args.{key}", "invalid_environment_name"))
            continue
        if SECRET_NAME.search(key):
            diagnostics.append(_diagnostic(f"{path}.args.{key}", "secret_value_must_be_reference",
                                           detail="构建参数禁止传递敏感凭据"))
            continue
        if not isinstance(value, str) or INTERPOLATION.search(value):
            diagnostics.append(_diagnostic(f"{path}.args.{key}", "interpolation_unsupported"))
            continue
        args[key] = value
    return ComposeBuildSpec(service=service_name, context=context, dockerfile=dockerfile, args=args)


def _normalize_short_volume(item: Any, known_volumes: set[str], service_path: str, diagnostics: list[ComposeDiagnostic]) -> Any:
    if not isinstance(item, str):
        return item
    parts = item.split(":")
    if len(parts) not in {2, 3}:
        diagnostics.append(_diagnostic(service_path, "bind_mount_or_device_unsupported"))
        return item
    source, target = parts[0], parts[1]
    if "/" in source or "\\" in source or source.startswith(".") or source not in known_volumes:
        diagnostics.append(_diagnostic(service_path, "bind_mount_or_device_unsupported",
                                       detail="短语法源路径仅支持顶层已声明的命名卷"))
        return item
    read_only = False
    if len(parts) == 3:
        if parts[2] == "ro":
            read_only = True
        elif parts[2] != "rw":
            diagnostics.append(_diagnostic(service_path, "unknown_compose_field", detail="卷模式仅支持 ro/rw"))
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


def _prepare_compiled_document(
    document: dict[str, Any],
    *,
    allow_build: bool,
    built_images: Mapping[str, str] | None,
    default_network: str,
) -> tuple[dict[str, Any], list[ComposeBuildSpec], list[str], list[ComposeDiagnostic]]:
    compiled = copy.deepcopy(document)
    build_targets: list[ComposeBuildSpec] = []
    changes: list[str] = []
    diagnostics: list[ComposeDiagnostic] = []

    for key in list(compiled):
        if key in _SOURCE_DENIED_FIELDS or (key == "build" and not allow_build):
            diagnostics.append(_diagnostic(f"$.{key}", "unsupported_compose_feature"))
        elif key not in ROOT_FIELDS:
            diagnostics.append(_diagnostic(f"$.{key}", "unknown_compose_field"))

    if not compiled.get("name"):
        compiled["name"] = "cloudhelm-project"
        changes.append("未声明顶层 name，已按受控默认项目名补齐。")

    services = compiled.get("services")
    if not isinstance(services, dict) or not services:
        diagnostics.append(_diagnostic("$.services", "service_count_out_of_bounds"))
        return compiled, build_targets, changes, diagnostics

    volumes = compiled.get("volumes")
    known_volumes = set(volumes) if isinstance(volumes, dict) else set()
    networks = compiled.get("networks")
    if networks is None:
        networks = {}
        compiled["networks"] = networks
    if not isinstance(networks, dict):
        diagnostics.append(_diagnostic("$.networks", "object_required"))
        return compiled, build_targets, changes, diagnostics

    need_default_network = False
    for service_name, raw_service in list(services.items()):
        if not isinstance(raw_service, dict):
            diagnostics.append(_diagnostic(f"$.services.{service_name}", "object_required"))
            continue
        allowed_fields = SERVICE_FIELDS | ({"build"} if allow_build else set())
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
                # Dry-run validation placeholder digest so remaining fields are still checked.
                raw_service["image"] = f"cloudhelm-build-{service_name}@sha256:" + "0" * 64
            else:
                diagnostics.append(_diagnostic(f"$.services.{service_name}.image", "built_image_digest_missing",
                                               detail=f"缺少服务 {service_name} 的 BuildKit 不可变制品摘要"))

        if "networks" not in raw_service or not raw_service["networks"]:
            need_default_network = True
            raw_service["networks"] = [default_network]
            changes.append(f"服务 {service_name} 已接入显式内部桥接网络 {default_network}。")

        if isinstance(raw_service.get("volumes"), list):
            normalized_mounts = []
            for idx, mount in enumerate(raw_service["volumes"]):
                norm = _normalize_short_volume(mount, known_volumes, f"$.services.{service_name}.volumes[{idx}]", diagnostics)
                if norm is not mount:
                    changes.append(f"服务 {service_name} 的命名卷短语法已规范化为受管 volume 长语法。")
                normalized_mounts.append(norm)
            raw_service["volumes"] = normalized_mounts

        env = raw_service.get("environment")
        if isinstance(env, dict):
            for env_key, env_val in env.items():
                if isinstance(env_val, str) and INTERPOLATION.search(env_val) and not CONTROLLED_VAR_MARKER.fullmatch(env_val):
                    diagnostics.append(_diagnostic(f"$.services.{service_name}.environment.{env_key}", "interpolation_unsupported"))

    if need_default_network and default_network not in networks:
        networks[default_network] = {"driver": "bridge", "internal": True}
        changes.append(f"已补齐顶层内部隔离网络 {default_network}（internal: true）。")

    return compiled, build_targets, changes, diagnostics


def validate_compose_source(
    source_text: str, *, allow_build: bool = True, default_network: str = "application",
    document_out: dict[str, Any] | None = None, delivery: ProjectDelivery | None = None,
) -> ComposeValidationReport:
    """校验 Compose。可在进程内检查原声明，原文档不得写入返回报告。"""
    source_digest = _text_digest(source_text) if isinstance(source_text, str) else _text_digest("")
    document, diagnostics = _load_raw_document(source_text)
    if document is None:
        return ComposeValidationReport(
            valid=False, contract=COMPOSE_CONTRACT_R2, parser_revision=PARSER_REVISION_R2,
            source_digest=source_digest, diagnostics=tuple(diagnostics),
        )
    if document_out is not None:
        document_out.update(document)
    compiled, build_targets, _, prep_diags = _prepare_compiled_document(
        document, allow_build=allow_build, built_images=None, default_network=default_network,
    )
    diagnostics.extend(prep_diags)
    contract = COMPOSE_CONTRACT
    parser_revision = PARSER_REVISION
    if not diagnostics:
        try:
            spec = compile_runtime_spec(compiled, build_targets, delivery)
            contract, parser_revision = spec.contract, spec.parser_revision
        except ComposeParseError as error:
            diagnostics.append(_diagnostic(error.path, error.code, detail=error.detail))
    return ComposeValidationReport(
        valid=not diagnostics,
        contract=contract,
        parser_revision=parser_revision,
        source_digest=source_digest,
        build_targets=tuple(build_targets),
        diagnostics=tuple(diagnostics),
    )


def compile_source_compose_to_release(
    source_text: str,
    built_images: Mapping[str, str],
    *,
    default_network: str = "application",
    delivery: ProjectDelivery | None = None,
) -> ComposeCompileResult:
    """Compile a controlled source Compose (with optional build blocks) into an immutable Release."""
    document, diagnostics = _load_raw_document(source_text)
    if document is None:
        first = diagnostics[0]
        raise ComposeParseError(first.path, first.code)
    for service_name, image in built_images.items():
        if not isinstance(image, str) or not _PINNED_IMAGE.fullmatch(image):
            raise ComposeParseError(f"$.services.{service_name}.image", "digest_pinned_image_required")
    compiled, build_targets, changes, prep_diags = _prepare_compiled_document(
        document, allow_build=True, built_images=built_images, default_network=default_network,
    )
    if prep_diags:
        first = prep_diags[0]
        raise ComposeParseError(first.path, first.code)
    release = compile_runtime_spec(compiled, build_targets, delivery, built_images)
    return ComposeCompileResult(
        release=release,
        build_targets=tuple(build_targets),
        compiled_changes=tuple(changes),
        diagnostics=(),
    )
