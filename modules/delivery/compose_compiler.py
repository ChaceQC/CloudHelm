"""第一阶段 Compose 校验诊断与源 Compose 到 Release 规格的编译。"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

import yaml

from modules.delivery.compose import (
    DENIED_FIELDS,
    ENV_NAME,
    INTERPOLATION,
    ROOT_FIELDS,
    SERVICE_FIELDS,
    ComposeParseError,
    _StrictLoader,
    _text_digest,
    is_secret_env_name,
    is_valid_env_interpolation,
)
from modules.delivery.compose_delivery import DELIVERY_SUGGESTIONS, compile_runtime_spec
from packages.contracts.p1.compose_contracts import (
    COMPOSE_CONTRACT,
    PARSER_REVISION,
    ComposeBuildSpec,
    ComposeCompileResult,
    ComposeDiagnostic,
    ComposeValidationReport,
)
from packages.contracts.p1.project_descriptor import ProjectDescriptor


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
        "请移除特权、宿主直通或外部文件字段；配置文件请改用内联只读 configs 或 x-cloudhelm.config_files，环境变量请改用 x-cloudhelm.parameters/secret_refs。",
    ),
    "unknown_compose_field": (
        "包含未纳入支持范围的 Compose 字段。",
        "请检查字段名和位置；x-cloudhelm 槽位请使用 services 列表，不再使用单数 service。",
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
_PINNED_IMAGE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
_DOMAIN_COMPONENT = r"(?:[A-Za-z0-9]|[A-Za-z0-9][A-Za-z0-9-]*[A-Za-z0-9])"
_REGISTRY = rf"(?:{_DOMAIN_COMPONENT}(?:\.{_DOMAIN_COMPONENT})+(?::[0-9]{{1,5}})?|{_DOMAIN_COMPONENT}:[0-9]{{1,5}}|localhost)"
_REPO_SEGMENT = r"[a-z0-9]+(?:(?:[._]|__|[-]+)[a-z0-9]+)*"
_TAG = r":[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"
_UNPINNED_IMAGE = re.compile(
    rf"^(?:{_REGISTRY}/)?{_REPO_SEGMENT}(?:/{_REPO_SEGMENT})*(?:{_TAG})?$"
)
_BUILD_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _is_valid_image_name(value: str) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 255 and bool(_UNPINNED_IMAGE.fullmatch(value))


def _diagnostic(path: str, code: str, *, severity: str = "error", detail: str | None = None) -> ComposeDiagnostic:
    message, suggestion = _SUGGESTIONS.get(
        code,
        (f"Compose 校验失败：{code}。", "请按 CloudHelm Compose 规范修正该字段。"),
    )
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
    if not isinstance(raw_args, dict) or len(raw_args) > 32:
        diagnostics.append(_diagnostic(f"{path}.args", "build_args_invalid"))
        return None
    args: dict[str, str] = {}
    for key, value in raw_args.items():
        if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
            diagnostics.append(_diagnostic(f"{path}.args.{key}", "invalid_environment_name"))
            continue
        if is_secret_env_name(key):
            diagnostics.append(_diagnostic(
                f"{path}.args.{key}", "secret_value_must_be_reference", detail="构建参数不能传递敏感凭据",
            ))
            continue
        if not isinstance(value, str) or INTERPOLATION.search(value):
            diagnostics.append(_diagnostic(f"{path}.args.{key}", "interpolation_unsupported"))
            continue
        args[key] = value
    return ComposeBuildSpec(service=service_name, context=context, dockerfile=dockerfile, target=target, args=args)


def _normalize_short_volume(
    item: Any, known_volumes: set[str], service_path: str, diagnostics: list[ComposeDiagnostic],
) -> Any:
    if not isinstance(item, str):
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
        changes.append("未声明顶层 name，已按默认项目名补齐。")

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

    if need_default_network and default_network not in networks:
        networks[default_network] = {"driver": "bridge", "egress": "restricted", "internal": True}
        changes.append(f"已补齐顶层内部网络 {default_network}（egress: restricted）。")

    return compiled, build_targets, changes, diagnostics


def validate_compose_source(
    source_text: str,
    *,
    allow_build: bool = True,
    default_network: str = "application",
    document_out: dict[str, Any] | None = None,
    descriptor: ProjectDescriptor | None = None,
) -> ComposeValidationReport:
    """校验 Compose。可在进程内检查原声明，原文档不会写入返回报告。"""
    source_digest = _text_digest(source_text) if isinstance(source_text, str) else _text_digest("")
    document, diagnostics = _load_raw_document(source_text)
    if document is None:
        return ComposeValidationReport(
            valid=False, contract=COMPOSE_CONTRACT, parser_revision=PARSER_REVISION,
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
    runtime_inputs = ()
    if not diagnostics:
        try:
            spec = compile_runtime_spec(compiled, build_targets, descriptor)
            contract, parser_revision = spec.contract, spec.parser_revision
            runtime_inputs = spec.runtime_inputs()
        except ComposeParseError as error:
            diagnostics.append(_diagnostic(error.path, error.code, detail=error.detail))
    return ComposeValidationReport(
        valid=not diagnostics,
        contract=contract,
        parser_revision=parser_revision,
        source_digest=source_digest,
        build_targets=tuple(build_targets),
        runtime_inputs=runtime_inputs,
        diagnostics=tuple(diagnostics),
    )


def compile_source_compose_to_release(
    source_text: str,
    built_images: Mapping[str, str],
    *,
    default_network: str = "application",
    descriptor: ProjectDescriptor | None = None,
) -> ComposeCompileResult:
    """将源 Compose（含可选 build 与第三方镜像）编译为不可变的 Release 规格。"""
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
    release = compile_runtime_spec(compiled, build_targets, descriptor, built_images)
    return ComposeCompileResult(
        release=release,
        build_targets=tuple(build_targets),
        compiled_changes=tuple(changes),
        diagnostics=(),
    )
