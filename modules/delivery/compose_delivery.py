"""导入和发布共用的多服务归档运行规则。"""

import json

from modules.delivery.compose import ComposeParseError, parse_release_source
from packages.contracts.p1.compose_contracts import ComposeHealthcheck, ComposeReleaseSpec
from packages.contracts.p1.development_environment import POSTGRES_REFERENCE
from packages.contracts.p1.project_descriptor import ProjectDelivery

NOTES_WEB_CHECK = ("CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1/")
NOTES_API_CHECK = ("CMD", "python", "-c",
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2)")
POSTGRES_CHECK = ("CMD", "pg_isready", "-U", "reference_owner", "-d", "reference_notes")
POSTGRES_ENV = {"POSTGRES_DB": "reference_notes", "POSTGRES_USER": "reference_owner",
                "POSTGRES_PASSWORD": "__CH_SECRET_REF:POSTGRES_PASSWORD__"}

DELIVERY_SUGGESTIONS = {
    "release_image_sources_mismatch": (
        "构建目标与声明的服务不一致。",
        "应用服务使用 build，只有项目指定的数据库服务可以直接使用已批准的 PostgreSQL 镜像。",
    ),
    "release_image_not_approved": (
        "数据库镜像未经批准。",
        "请使用已批准的 PostgreSQL 版本和对应的镜像摘要。",
    ),
    "release_delivery_services_mismatch": (
        "项目描述中的服务或业务检查与应用不匹配。",
        "请核对入口、数据库、迁移服务以及独立验收包中的检查编号。",
    ),
    "release_service_alias_conflict": (
        "便签前端已使用 backend 作为 API 的网络别名。",
        "请为入口和数据库选用其他服务名。",
    ),
    "release_database_mode_unsupported": (
        "当前项目的数据库模式尚未接入归档交付。",
        "请使用无库项目或带线性 Alembic 迁移的 PostgreSQL 项目。",
    ),
    "release_database_mount_unsupported": (
        "数据库数据卷与当前便签运行方式不符。",
        "请把 database 卷以可读写方式挂载到 /var/lib/postgresql/data。",
    ),
    "release_notes_configuration_unsupported": (
        "便签的进程数参数或数据库凭据引用不匹配。",
        "请核对 NGINX_WORKER_PROCESSES 的允许值和两个数据库凭据引用的位置。",
    ),
    "release_service_order_unsupported": (
        "依赖关系不符合当前支持的启停顺序。",
        "入口须等待 API 健康，使用 PostgreSQL 时还需让 API 等待数据库健康。",
    ),
    "release_healthcheck_unsupported": (
        "该健康检查与已验证的镜像运行方式不匹配。",
        "请使用对应示例中已验证的就绪命令和检查参数。",
    ),
    "remote_field_unsupported": (
        "当前执行器无法按声明保留这项设置。",
        "请对照项目类型支持的运行字段核对该服务。",
    ),
    "remote_ports_unsupported": (
        "端口映射与项目入口不匹配。",
        "仅允许入口发布一个回环端口，Node 和便签的容器端口分别为 8080 和 80。",
    ),
}


def compile_runtime_spec(compiled, build_targets, delivery, built_images=None) -> ComposeReleaseSpec:
    """导入检查保留原镜像，正式交付改用已核对的归档。"""
    if delivery:
        services = compiled["services"]
        database = delivery.database.service
        targets = {target.service for target in build_targets}
        if set(services) - targets != ({database} if database else set()):
            raise ComposeParseError("$.services", "release_image_sources_mismatch")
        if database:
            if services[database]["image"] != POSTGRES_REFERENCE:
                raise ComposeParseError(f"$.services.{database}.image", "release_image_not_approved")
            if built_images is not None:
                if database not in built_images:
                    raise ComposeParseError(f"$.services.{database}.image", "built_image_digest_missing")
                services[database]["image"] = built_images[database]
        allowed = {"image", "environment", "networks", "ports", "volumes", "healthcheck", "restart", "depends_on"}
        for name, service in services.items():
            unsupported = set(service) - allowed
            if unsupported:
                raise ComposeParseError(f"$.services.{name}.{min(unsupported)}", "remote_field_unsupported")
    spec = parse_release_source(json.dumps(compiled, ensure_ascii=False, sort_keys=True))
    if delivery:
        check_delivery_runtime(spec, delivery)
    return spec


def _check_notes(runtime, web, api, database):
    # Nginx 仍用 backend 访问 API，不能让另一个服务占用这个别名。
    if "backend" in {web, database}:
        raise ComposeParseError("$.services.backend", "release_service_alias_conflict")
    slot = runtime.parameter_contract.get("NGINX_WORKER_PROCESSES")
    if (len(runtime.parameter_contract) != 1 or not slot or slot.allowed_values != ("1", "2")
            or set(runtime.secret_reference_contract) != {"DATABASE_URL", "POSTGRES_PASSWORD"}):
        raise ComposeParseError("$.x-cloudhelm", "release_notes_configuration_unsupported")
    mounts = runtime.services[database].volumes
    if (len(mounts) != 1 or mounts[0].read_only or mounts[0].target != "/var/lib/postgresql/data"):
        raise ComposeParseError(f"$.services.{database}.volumes", "release_database_mount_unsupported")
    for role, test in ((web, NOTES_WEB_CHECK), (api, NOTES_API_CHECK), (database, POSTGRES_CHECK)):
        check = runtime.services[role].healthcheck
        if check and (check.disable or check.test != test):
            raise ComposeParseError(f"$.services.{role}.healthcheck", "release_healthcheck_unsupported")


def check_delivery_runtime(runtime: ComposeReleaseSpec, delivery: ProjectDelivery) -> None:
    """仅接受当前归档执行器能按声明启动、停止和检查的组合。"""
    services = runtime.services
    web = delivery.entry_service
    database = delivery.database.service
    checks = {check.check_id: check.service for check in delivery.checks}
    if delivery.database.mode == "postgres_alembic":
        api = delivery.database.migration_service
        expected_checks = {"REF-01.static_root_html_200": web, "REF-06.ready_200": api}
        environments = {web: {"NGINX_WORKER_PROCESSES": "__CH_PARAMETER:NGINX_WORKER_PROCESSES__"},
                        api: {"DATABASE_URL": "__CH_SECRET_REF:DATABASE_URL__"}, database: POSTGRES_ENV}
        dependencies = {web: api, api: database}
    elif delivery.database.mode == "none":
        api = checks.get("api.status")
        expected_checks = {"web.home": web, "api.status": api}
        environments = {web: {"API_HOST": api}, api: {}}
        dependencies = {web: api}
    else:
        raise ComposeParseError("$.services", "release_database_mode_unsupported")
    if checks != expected_checks or services.keys() != environments.keys():
        raise ComposeParseError("$.services", "release_delivery_services_mismatch")
    if set(runtime.networks) != {"application"}:
        raise ComposeParseError("$.networks", "remote_field_unsupported")
    if runtime.configs is not None:
        raise ComposeParseError("$.configs", "remote_field_unsupported")
    if set(runtime.volumes) != ({"database"} if database else set()):
        raise ComposeParseError("$.volumes", "remote_field_unsupported")
    entry_port = 80 if database else 8080
    for name, service in services.items():
        path = f"$.services.{name}"
        if service.networks != ("application",):
            raise ComposeParseError(f"{path}.networks", "remote_field_unsupported")
        if service.restart != "unless-stopped":
            raise ComposeParseError(f"{path}.restart", "remote_field_unsupported")
        if service.environment != environments[name]:
            raise ComposeParseError(f"{path}.environment", "remote_field_unsupported")
        targets = [port.target for port in service.ports]
        if targets != ([entry_port] if name == web else []):
            raise ComposeParseError(f"{path}.ports", "remote_ports_unsupported")
        if name != database and service.volumes:
            raise ComposeParseError(f"{path}.volumes", "remote_field_unsupported")
        required = {dependencies[name]: "service_healthy"} if name in dependencies else {}
        if {dep: rule.condition for dep, rule in (service.depends_on or {}).items()} != required:
            raise ComposeParseError(f"{path}.depends_on", "release_service_order_unsupported")
    if database:
        _check_notes(runtime, web, api, database)
    else:
        # 只更新入口时会保留原 API，需保证它的运行参数和就绪检查没有变化。
        if services[api].healthcheck != ComposeHealthcheck(
                test=("CMD", "node", "health.mjs"), interval="2s", timeout="2s", retries=10):
            raise ComposeParseError(f"$.services.{api}.healthcheck", "release_healthcheck_unsupported")
        if services[web].healthcheck:
            raise ComposeParseError(f"$.services.{web}.healthcheck", "release_healthcheck_unsupported")
