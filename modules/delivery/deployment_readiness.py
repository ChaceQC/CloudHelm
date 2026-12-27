"""审批前只读检查。网络与归档读取均在数据库事务外执行。"""

from contextlib import ExitStack
import os
from pathlib import Path

from sqlalchemy import func, select

from modules.artifacts.content_store import ArtifactStore
from modules.common.errors import ArtifactContentError
from modules.artifacts.locations import (
    check_planned_artifact_routes,
    resolve_artifact_delivery_routes,
    verify_registry_artifacts_registered,
)
from modules.common.errors import TaskBoundaryError
from modules.compose.compose import ComposeParseError
from modules.delivery.deployment_control import (
    check_plan_inputs,
    check_plan_references,
    check_plan_resources,
    current_plan_target,
)
from modules.delivery.deployment_planning import validate_registry_credentials
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import deployment_approvals
from modules.delivery.remote_capacity import remaining_target_capacity, target_hard_limits
from modules.delivery.ssh_https import channel_available
from modules.releases.validity import check_release_validity
from packages.contracts.deployments.readiness import DeploymentCheck, DeploymentReadiness
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.releases.artifacts import ArtifactDeliveryRoute
from packages.contracts.releases.build_records import build_artifact_record
from packages.contracts.releases.registry import RegistryImageSource

_MAX_INDIVIDUAL_ARCHIVE_CHECKS = 11

_ARTIFACT_ROUTE_ERRORS = {
    "artifact_not_registered": "服务制品尚未在当前项目完成内容登记，请先完成核验登记。",
    "artifact_platform_mismatch": "制品平台与目标安装不一致，请选择匹配架构的制品。",
    "artifact_content_mismatch": "制品内容摘要与登记记录不一致，请重新核验。",
    "artifact_location_corrupted": "制品副本已损坏，请修复副本或切换到其他可用副本后重新生成计划。",
    "artifact_location_disabled": "制品副本已停用，请重新生成计划以选用其他可用副本。",
    "artifact_location_missing": "未找到该制品的任何存放位置记录，请重新构建或拉取登记。",
    "artifact_location_unavailable": "目标安装无权读取当前可用副本，请检查归档库绑定或补充副本。",
    "artifact_route_replan_required": "制品副本位置或目标安装绑定已变更，请重新生成计划并审批。",
    "registry_artifact_unverified": "镜像仓库来源尚未按摘要拉回并完成内容校验，请先拉取校验并登记后再部署。",
}


def _approved(context, plan_id):
    return context.uow.connection.scalar(select(deployment_approvals.c.plan_id).where(
        deployment_approvals.c.project_id == context.project_id,
        deployment_approvals.c.plan_id == plan_id,
    ))


def pending_manifest(context, plan_id):
    connection = context.uow.connection
    plan = read_object(connection, context.project_id, "plan", plan_id)
    if _approved(context, plan_id):
        return plan, None
    release = read_object(connection, context.project_id, "release", plan.value.release_id)
    if release.digest != plan.value.manifest_digest:
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    return plan, release.value


def _check_hub_file(artifact, root: str | None) -> DeploymentCheck:
    size = f"{artifact.archive_bytes / 1024**2:.2f} MiB"
    try:
        if not root:
            raise ArtifactContentError("artifact_storage_unavailable")
        with ArtifactStore(root) as store:
            content = store.query(artifact.storage_id, expected_platform=artifact.platform)
        if build_artifact_record(artifact.role, content) != artifact:
            raise ArtifactContentError("artifact_receipt_mismatch")
    except ArtifactContentError as error:
        reason = {
            "artifact_not_found": "未找到归档，请核对原构建的存储盘和归档目录",
            "artifact_storage_unavailable": "归档目录不可用，请核对挂载和访问权限",
            "artifact_receipt_mismatch": "归档、存储记录与发布版本不一致",
            "artifact_platform_mismatch": "归档平台与发布记录不一致",
        }.get(error.code, "无法验证归档，请核对文件完整性和目录权限")
        return DeploymentCheck(
            kind="archive",
            role=artifact.role,
            passed=False,
            code=error.code,
            detail=f"{reason}。制品摘要 {artifact.archive_digest}，计划大小为 {size}。",
        )
    return DeploymentCheck(
        kind="archive",
        role=artifact.role,
        passed=True,
        code="deployment_archive_verified",
        detail=f"{size}，归档 SHA-256 和镜像信息与发布记录一致。",
    )


def inspect_delivery(
    manifest: ReleaseManifest,
    registry_sources: tuple[RegistryImageSource, ...] = (),
    *,
    connection=None,
    installation_id: str | None = None,
    artifact_routes: tuple[ArtifactDeliveryRoute, ...] = (),
    target_platform: str | None = None,
) -> tuple[DeploymentCheck, ...]:
    port = os.environ.get("CLOUDHELM_REMOTE_PORT")
    path = os.environ.get("CLOUDHELM_REMOTE_CA_FILE")
    try:
        ca = Path(path).read_text(encoding="utf-8") if path else ""
    except (OSError, UnicodeError):
        ca = ""
    online = bool(port and channel_available(f"https://127.0.0.1:{port}", ca))
    checks = [DeploymentCheck(
        kind="https",
        passed=online,
        code="deployment_https_ready" if online else "deployment_https_unavailable",
        detail="本实例的 HTTPS 证书和远端通道响应正常。" if online else
            "无法验证本实例的 HTTPS 通道。请检查远端通道服务、端口和 CA 证书。",
    )]

    registry_by_role = {item.role: item for item in registry_sources}
    routes_by_role = {item.role: item for item in artifact_routes}
    root = os.environ.get("CLOUDHELM_REMOTE_ARTIFACT_ROOT")
    platform = target_platform or manifest.definition.platform
    archive_checks: list[DeploymentCheck] = []

    unverified_registry_roles: set[str] = set()
    if connection is not None and registry_sources:
        ok_reg, missing_refs = verify_registry_artifacts_registered(
            connection, manifest.project_id, registry_sources, artifacts=manifest.artifacts,
        )
        if not ok_reg:
            unverified_registry_roles = {item.split(":", 1)[0] for item in missing_refs}

    resolved_by_role: dict[str, ArtifactDeliveryRoute] = {}
    missing_by_role = {}
    if connection is not None and installation_id is not None:
        archive_artifacts = tuple(item for item in manifest.artifacts if item.role not in registry_by_role)
        if archive_artifacts:
            with ExitStack() as stack:
                hub_store = None
                if root:
                    try:
                        hub_store = stack.enter_context(ArtifactStore(root))
                    except ArtifactContentError:
                        hub_store = None
                if artifact_routes:
                    ok_planned, planned_reason = check_planned_artifact_routes(
                        connection,
                        manifest.project_id,
                        artifact_routes,
                        installation_id=installation_id,
                        target_platform=platform,
                        expected_artifacts=archive_artifacts,
                        hub_store=hub_store,
                    )
                    if not ok_planned:
                        code = planned_reason or "artifact_route_replan_required"
                        detail = _ARTIFACT_ROUTE_ERRORS.get(code, "计划选定的制品副本已不可用，请重新生成计划。")
                        archive_checks.append(DeploymentCheck(
                            kind="archive",
                            passed=False,
                            code=code,
                            detail=detail,
                        ))
                    else:
                        resolved_by_role = dict(routes_by_role)
                else:
                    resolution = resolve_artifact_delivery_routes(
                        connection,
                        manifest.project_id,
                        archive_artifacts,
                        installation_id=installation_id,
                        target_platform=platform,
                        hub_store=hub_store,
                    )
                    resolved_by_role = resolution.routes_by_role()
                    missing_by_role = resolution.missing_by_role()

    for artifact in manifest.artifacts:
        size = f"{artifact.archive_bytes / 1024**2:.2f} MiB"
        if artifact.role in registry_by_role:
            source = registry_by_role[artifact.role]
            if artifact.role in unverified_registry_roles:
                archive_checks.append(DeploymentCheck(
                    kind="archive",
                    role=artifact.role,
                    passed=False,
                    code="registry_artifact_unverified",
                    detail=(
                        f"服务 {artifact.role} 的镜像仓库来源 {source.reference} 尚未按摘要拉回并完成内容校验，"
                        "不能直接部署。"
                    ),
                ))
                continue
            auth_note = (
                f"使用项目凭据 {source.credential_id}"
                if source.credential_id
                else "使用公开匿名访问"
            )
            archive_checks.append(DeploymentCheck(
                kind="archive",
                role=artifact.role,
                passed=True,
                code="deployment_registry_image_bound",
                detail=(
                    f"计划从镜像仓库 {source.registry_host} 拉取 {source.reference}（{source.platform}），{auth_note}。"
                    f"镜像大小上限为 {source.max_bytes} 字节。"
                ),
            ))
            continue

        if artifact.role in missing_by_role:
            missing = missing_by_role[artifact.role]
            reason_text = _ARTIFACT_ROUTE_ERRORS.get(missing.reason, "无法读取该服务的制品副本。")
            archive_checks.append(DeploymentCheck(
                kind="archive",
                role=artifact.role,
                passed=False,
                code=missing.reason,
                detail=f"服务 {missing.role}（制品 {missing.archive_digest}）：{reason_text}",
            ))
            continue

        route = resolved_by_role.get(artifact.role) or routes_by_role.get(artifact.role)
        if route is not None:
            if route.mode == "node_local":
                archive_checks.append(DeploymentCheck(
                    kind="archive",
                    role=artifact.role,
                    passed=True,
                    code="deployment_node_archive_registered",
                    detail=(
                        f"将从同机只读归档库 {route.archive_store_id}（Runner {route.runner_id}）读取制品"
                        f"（{artifact.archive_bytes} 字节，{size}），获批后由目标节点复核摘要。"
                    ),
                ))
            else:
                archive_checks.append(_check_hub_file(artifact, root))
            continue

        if connection is not None and installation_id is not None and archive_checks and any(
            not item.passed for item in archive_checks
        ):
            continue

        archive_checks.append(_check_hub_file(artifact, root))

    if len(archive_checks) > _MAX_INDIVIDUAL_ARCHIVE_CHECKS:
        failed = [item for item in archive_checks if not item.passed]
        passed = [item for item in archive_checks if item.passed]
        summarized: list[DeploymentCheck] = failed[:_MAX_INDIVIDUAL_ARCHIVE_CHECKS]
        if passed and len(summarized) < _MAX_INDIVIDUAL_ARCHIVE_CHECKS:
            summarized.append(DeploymentCheck(
                kind="archive",
                passed=True,
                code="deployment_archive_verified",
                detail=f"共 {len(passed)} 个服务镜像已通过归档或镜像仓库声明核对。",
            ))
        archive_checks = summarized

    return (*checks, *archive_checks)


def _current_checks(context, plan):
    try:
        row, target, observed, now = current_plan_target(context, plan)
    except TaskBoundaryError as error:
        detail = {
            "target_observation_missing": "当前环境还没有节点上报，请检查节点绑定并等待轮询。",
            "target_observation_stale": "节点上报已过期，请检查 HTTPS 连接或反向隧道后重试。",
            "target_observation_binding_mismatch": "最近的上报来自旧执行器，请等待当前进程重新上报。",
            "target_executor_reconciliation_pending": "节点正在重新登记，请完成登记后重试。",
            "target_state_unknown": "节点仍有未核对的资源或操作，请先核对原操作。",
            "replan_required": "节点登记、执行器或环境配置已变化，请重新生成计划。",
        }.get(error.code, "无法确认当前执行器的回连，请核对节点登记。")
        yield DeploymentCheck(kind="callback", passed=False, code=error.code, detail=detail)
        for kind in ("resources", "configuration", "plan"):
            yield DeploymentCheck(
                kind=kind,
                passed=False,
                code="deployment_target_unconfirmed",
                detail="等待当前执行器上报后再检查。",
            )
        return
    yield DeploymentCheck(
        kind="callback",
        passed=True,
        code="deployment_callback_current",
        detail="当前执行器已在最近 60 秒内上报此环境的状态。",
    )
    resources = plan.configuration.resources
    try:
        check_plan_resources(
            resources,
            target,
            connection=context.uow.connection,
            exclude_binding_id=plan.binding.binding_id,
        )
    except TaskBoundaryError as error:
        labels = (
            ("memory_mib", "内存（MiB）"),
            ("cpu_millicores", "CPU（毫核）"),
            ("disk_bytes", "磁盘（字节）"),
            ("pids", "进程数"),
            ("heavy_slots", "重任务槽"),
            ("preview_slots", "预览槽"),
        )
        if error.code == "deployment_target_capacity_exceeded":
            remaining = remaining_target_capacity(
                context.uow.connection, target=target, exclude_binding_id=plan.binding.binding_id,
            )
            exceeded = [
                f"{label} 申请 {getattr(resources, key)} / 节点剩余 {getattr(remaining, key)}（总上限 {getattr(target.capacity, key)}）"
                for key, label in labels
                if getattr(resources, key) > getattr(remaining, key)
            ]
            detail = "可用资源不足，请核对同机构建和各环境的用量。" + "，".join(exceeded)
        elif error.code == "remote_disk_hard_limit_exceeds_reservation":
            limits = target_hard_limits(context.uow.connection, target) or target.capacity
            detail = (
                f"单安装专用节点要求部署申请的磁盘配额不能低于节点硬上限："
                f"当前申请 {resources.disk_bytes} 字节，节点磁盘硬上限为 {limits.disk_bytes} 字节。"
                f"建议将磁盘配额调整为至少 {limits.disk_bytes} 字节（推荐配额：内存 {limits.memory_mib} MiB、"
                f"CPU {limits.cpu_millicores} 毫核、磁盘 {limits.disk_bytes} 字节、进程数 {limits.pids}）后重新生成计划。"
            )
        elif error.code == "remote_kernel_limit_exceeds_reservation":
            limits = target_hard_limits(context.uow.connection, target) or target.capacity
            below = [
                f"{label} 申请 {getattr(resources, key)} / 节点硬上限 {getattr(limits, key)}"
                for key, label in labels[:4]
                if getattr(resources, key) < getattr(limits, key)
            ]
            detail = (
                "单安装专用节点要求部署申请的内核资源配额不能低于节点硬上限："
                + "，".join(below)
                + f"。建议调整为推荐配额（内存 {limits.memory_mib} MiB、CPU {limits.cpu_millicores} 毫核、"
                f"磁盘 {limits.disk_bytes} 字节、进程数 {limits.pids}）后重新生成计划。"
            )
        elif error.code == "deployment_resources_out_of_bounds":
            invalid = [
                f"{label} {getattr(resources, key)}/{getattr(target.capacity, key)}"
                for key, label in labels
                if (key in ("memory_mib", "cpu_millicores", "disk_bytes", "pids") and getattr(resources, key) <= 0)
                or getattr(resources, key) > getattr(target.capacity, key)
            ]
            detail = "申请资源超出范围（须大于 0 且不超过节点上限），请调整配置后重新生成计划。" + "，".join(invalid)
        elif error.code == "resource_pool_not_registered":
            detail = "请先为这台物理机登记资源池。"
        else:
            detail = "暂时无法确认宿主机的可用资源，请核对节点上报和原操作。"
        yield DeploymentCheck(kind="resources", passed=False, code=error.code, detail=detail)
    else:
        yield DeploymentCheck(
            kind="resources",
            passed=True,
            code="deployment_resources_ready",
            detail="申请的内存、CPU、磁盘和进程数均在节点剩余可用容量范围内。",
        )
    release_obj = read_object(context.uow.connection, context.project_id, "release", plan.release_id).value
    try:
        check_plan_references(
            context.uow.connection,
            context.project_id,
            plan.binding.binding_id,
            release_obj.runtime,
            plan.configuration,
        )
        validate_registry_credentials(
            context.uow.connection,
            context.project_id,
            plan.registry_sources,
        )
    except TaskBoundaryError as error:
        if error.code == "deployment_registry_credential_invalid":
            detail = "计划引用的镜像仓库凭据不存在、已吊销或与仓库地址不匹配，请更新凭据后重新生成计划。"
        else:
            detail = "请核对环境在 Hub 托管的密钥和配置文件版本。"
        yield DeploymentCheck(kind="configuration", passed=False, code=error.code, detail=detail)
    else:
        has_inputs = bool(
            plan.configuration.configuration.secret_refs
            or plan.configuration.configuration.config_files
            or any(item.credential_id for item in plan.registry_sources)
        )
        yield DeploymentCheck(
            kind="configuration",
            passed=True,
            code="deployment_references_ready",
            detail="Hub 已核对所需的密钥、配置文件版本和镜像仓库凭据。"
            if has_inputs
            else "当前版本无需密钥、外部配置文件或镜像仓库凭据。",
        )
    try:
        validity = check_release_validity(context.uow.connection, context.project_id, plan.release_id)
        if not validity.valid:
            code = validity.reasons[0] if validity.reasons else "release_invalid"
            raise TaskBoundaryError(code, object_ids=validity.reasons)
        if plan.registry_sources:
            ok_reg, unverified = verify_registry_artifacts_registered(
                context.uow.connection,
                context.project_id,
                plan.registry_sources,
                artifacts=release_obj.artifacts,
            )
            if not ok_reg:
                raise TaskBoundaryError("registry_artifact_unverified", object_ids=unverified)
        if "artifact_prepare" in plan.step_inputs:
            registry_roles = {item.role for item in plan.registry_sources}
            archive_artifacts = tuple(
                item for item in release_obj.artifacts if item.role not in registry_roles
            )
            if archive_artifacts:
                ok_routes, reason = check_planned_artifact_routes(
                    context.uow.connection,
                    context.project_id,
                    plan.artifact_routes,
                    installation_id=plan.binding.installation_id,
                    target_platform=plan.platform,
                    expected_artifacts=archive_artifacts,
                )
                if not ok_routes:
                    raise TaskBoundaryError(reason or "artifact_route_replan_required")
        check_plan_inputs(context, plan, row, target, observed, now)
    except ComposeParseError:
        yield DeploymentCheck(
            kind="plan",
            passed=False,
            code="deployment_configuration_invalid",
            detail="环境参数与发布规格不一致，请修改配置后重新生成计划。",
        )
    except TaskBoundaryError as error:
        detail = {
            **_ARTIFACT_ROUTE_ERRORS,
            "deployment_plan_expired": "计划已过期，请重新生成计划。",
            "deployment_policy_changed": "审批权限或策略已变更，请重新生成计划。",
            "deployment_registry_credential_invalid": "计划引用的镜像仓库凭据已吊销或与仓库地址不匹配，请更换凭据后重新生成计划。",
            "deployment_registry_source_invalid": "镜像仓库来源声明与发布版本或目标平台不一致，请重新生成计划。",
            "deployment_platform_mismatch": "发布版本的目标架构与当前节点不一致，请使用匹配架构的版本。",
            "deployment_database_restart_required": "数据库密钥槽位已变更，请开启允许重启数据库后重新生成计划。",
            "deployment_target_capacity_exceeded": "目标节点剩余可用容量不足，请调低资源配额或先释放同节点其他环境。",
            "deployment_entry_port_conflict": f"目标机的入口端口 {', '.join(error.object_ids)} 已被其他进程占用，请释放端口后重新检查。",
            "environment_execution_pending": "此环境已有进行中的操作，请先核对原操作。",
            "replan_required": "环境与计划起点不一致，请重新生成计划。",
            "release_invalid": "发布版本已失效，请重新验证并发布后再部署。",
            "release_revoked": "该发布版本已被撤销，不能继续部署。",
            "release_validation_revoked": "该发布版本关联的发布验证已被撤销，请重新验证并发布。",
            "release_validation_not_succeeded": "该发布版本关联的发布验证未通过，不能继续部署。",
            "source_acceptance_revoked": "该发布版本关联的源码独立验收已被撤销，请重新验收并发布。",
            "human_test_revoked": "该发布版本关联的人工测试结论已被撤销，请重新完成人工测试并发布。",
            "verification_not_applicable": "该发布版本关联的集成验收证据已失效，请重新验收并发布。",
        }.get(error.code, "请复核发布版本、验收记录、环境配置和部署步骤。")
        if error.object_ids and (
            error.code in {
                "registry_artifact_unverified",
                "artifact_not_registered",
                "artifact_location_corrupted",
                "artifact_location_unavailable",
            }
            or error.code.startswith(("release_", "source_acceptance_", "human_test_", "verification_"))
        ):
            detail = f"{detail}（原因：{', '.join(error.object_ids)}）"
        yield DeploymentCheck(kind="plan", passed=False, code=error.code, detail=detail)
    else:
        restart_note = "（已授权重启数据库并轮换密钥）" if plan.allow_database_restart else ""
        yield DeploymentCheck(
            kind="plan",
            passed=True,
            code="deployment_plan_current",
            detail=f"发布版本、验收记录、环境起点、解析后的配置、制品副本路径和部署步骤一致，计划仍在有效期内{restart_note}。",
        )


def review_readiness(context, plan, checks) -> DeploymentReadiness:
    checks = (*checks, *_current_checks(context, plan.value))
    if _approved(context, plan.object_id):
        raise TaskBoundaryError("deployment_already_approved")
    return DeploymentReadiness(
        plan_id=plan.object_id,
        plan_digest=plan.digest,
        checked_at=context.uow.connection.scalar(select(func.clock_timestamp())),
        ready=all(item.passed for item in checks),
        checks=checks,
    )
