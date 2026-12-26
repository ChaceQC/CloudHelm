"""导入与发布共用的通用 Compose 运行规格编译与校验。"""

import json

from modules.delivery.compose import ComposeParseError, SERVICE_FIELDS, parse_release_source
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.releases.compose import ComposeReleaseSpec

DELIVERY_SUGGESTIONS = {
    "release_image_sources_mismatch": (
        "构建目标与声明的服务不一致。",
        "请核对每个服务的 build 或 image 声明。",
    ),
    "release_image_not_approved": (
        "镜像来源不符合当前发布要求。",
        "请使用合法的 OCI 镜像引用（tag 或完整 @sha256 摘要），或通过 build 构建。",
    ),
    "release_delivery_services_mismatch": (
        "项目描述中的服务与 Compose 不匹配。",
        "请核对入口服务、预览服务和迁移服务对应的服务名。",
    ),
    "release_database_mount_unsupported": (
        "数据库服务缺少持久化数据卷挂载。",
        "请为数据库服务挂载至少一个可读写命名卷。",
    ),
    "remote_field_unsupported": (
        "当前执行器无法按声明保留这项设置。",
        "请检查服务字段或网络配置是否符合支持列表。",
    ),
    "remote_ports_unsupported": (
        "端口映射格式不符合要求。",
        "发布端口请使用本机回环地址（127.0.0.1:<port>:<target>）。",
    ),
}

_SUPPORTED_REMOTE_FIELDS = set(SERVICE_FIELDS)


def compile_runtime_spec(
    compiled,
    build_targets,
    descriptor: ProjectDescriptor | None = None,
    built_images=None,
) -> ComposeReleaseSpec:
    """导入检查保留原镜像，正式交付替换为已核对的归档镜像。"""
    services = compiled["services"]
    targets = {target.service for target in build_targets}
    if built_images is not None:
        for name in services:
            if name not in targets and name in built_images:
                services[name]["image"] = built_images[name]
    if descriptor is not None:
        database = descriptor.migrations.database_service if descriptor.migrations else None
        if database is not None and database not in services:
            raise ComposeParseError("$.services", "release_delivery_services_mismatch")
        for name, service in services.items():
            unsupported = set(service) - _SUPPORTED_REMOTE_FIELDS
            if unsupported:
                raise ComposeParseError(f"$.services.{name}.{min(unsupported)}", "remote_field_unsupported")
    spec = parse_release_source(
        json.dumps(compiled, ensure_ascii=False, sort_keys=True),
        build_targets=tuple(build_targets),
    )
    if descriptor is not None:
        check_delivery_runtime(spec, descriptor)
    return spec


def check_delivery_runtime(runtime: ComposeReleaseSpec, descriptor: ProjectDescriptor) -> None:
    """校验编译后的发布规格符合通用远端部署规则（支持多网络、多端口、Init 容器与第三方镜像）。"""
    services = runtime.services
    service_names = set(services)
    entry = descriptor.effective_entry_service()
    if entry is not None and entry not in service_names:
        raise ComposeParseError("$.services", "release_delivery_services_mismatch")
    try:
        descriptor.preview.check_services(service_names)
    except ValueError:
        raise ComposeParseError("$.services", "release_delivery_services_mismatch") from None
    database = None
    if descriptor.migrations is not None:
        if descriptor.migrations.service not in service_names:
            raise ComposeParseError("$.services", "release_delivery_services_mismatch")
        database = descriptor.migrations.database_service
        if database is not None and database not in service_names:
            raise ComposeParseError("$.services", "release_delivery_services_mismatch")
    if database:
        mounts = services[database].volumes
        if not any(not mount.read_only for mount in mounts):
            raise ComposeParseError(f"$.services.{database}.volumes", "release_database_mount_unsupported")
