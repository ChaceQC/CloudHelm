"""审批前只读检查。网络与归档读取均在数据库事务外执行。"""

import os
from pathlib import Path

from sqlalchemy import func, select

from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError
from modules.delivery.deployment_control import (
    check_plan_inputs, check_plan_references, check_plan_resources, current_plan_target,
)
from modules.delivery.deployment_planning import validate_registry_credentials
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import deployment_approvals
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.ssh_https import channel_available
from modules.delivery.target_build import check_target_archive, target_build_required
from packages.contracts.deployments.readiness import DeploymentCheck, DeploymentReadiness
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.releases.build_records import build_artifact_record
from packages.contracts.releases.registry import RegistryImageSource

_MAX_INDIVIDUAL_ARCHIVE_CHECKS = 11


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


_TARGET_BUILD_ERRORS = {
    "target_build_binding_missing": "请先为项目、目标安装和构建平台登记 Runner。",
    "target_build_binding_ambiguous": "当前项目匹配多个构建节点，请指定目标安装和平台。",
    "target_build_host_mismatch": "构建节点和目标安装不在同一台宿主机，请核对宿主机 ID。",
    "target_build_runner_unavailable": "构建节点尚未登记，或它的平台与目标安装不符。",
    "target_build_archive_store_missing": "请先为当前构建节点和目标安装登记归档库。",
    "target_build_archive_store_mismatch": "请核对发布清单中的归档库 ID 和目标安装的读取权限。",
    "target_build_destination_invalid": "请将构建产物的保存位置设为 node，让镜像留在目标机。",
    "target_build_node_archive_required": "该版本只有 Hub 归档，请在目标机重新构建后再部署。",
    "target_build_runner_mismatch": "该版本由另一台 Runner 构建，请选择当前目标机构建的版本。",
}


def inspect_delivery(
    manifest: ReleaseManifest,
    registry_sources: tuple[RegistryImageSource, ...] = (),
    *,
    connection=None,
    installation_id: str | None = None,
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
    if len(registry_by_role) < len(manifest.artifacts):
        try:
            if connection is not None:
                check_target_archive(manifest, connection=connection, installation_id=installation_id)
            elif target_build_required() and manifest.node_runner_id is None:
                raise TaskBoundaryError("target_build_node_archive_required")
        except TaskBoundaryError as error:
            detail = _TARGET_BUILD_ERRORS.get(error.code, "目标机构建配置与当前发布版本不匹配。")
            return (*checks, DeploymentCheck(kind="archive", passed=False, code=error.code, detail=detail))

    root = os.environ.get("CLOUDHELM_REMOTE_ARTIFACT_ROOT")
    archive_checks: list[DeploymentCheck] = []
    for artifact in manifest.artifacts:
        size = f"{artifact.archive_bytes / 1024**2:.2f} MiB"
        if artifact.role in registry_by_role:
            source = registry_by_role[artifact.role]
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
                    "审批时不访问外部仓库，目标节点获批后按清单摘要下载并核对。"
                ),
            ))
            continue
        if manifest.node_runner_id is not None:
            archive_checks.append(DeploymentCheck(
                kind="archive",
                role=artifact.role,
                passed=True,
                code="deployment_node_archive_registered",
                detail=(
                    f"Runner {manifest.node_runner_id} 已将制品写入归档库 {manifest.archive_store_id}"
                    f"（{artifact.archive_bytes} 字节，{size}），"
                    "发布时已通过正式验收。审批时不读取节点文件，获批后由目标节点在准备制品时复核。"
                ),
            ))
            continue
        try:
            if not root:
                raise ArtifactContentError("artifact_storage_unavailable")
            with ArtifactStore(root) as store:
                content = store.query(artifact.storage_id)
            if build_artifact_record(artifact.role, content) != artifact:
                raise ArtifactContentError("artifact_receipt_mismatch")
        except ArtifactContentError as error:
            reason = {
                "artifact_not_found": "未找到归档，请核对原构建的存储盘和归档目录",
                "artifact_storage_unavailable": "归档目录不可用，请核对挂载和访问权限",
                "artifact_receipt_mismatch": "归档、存储记录与发布版本不一致",
            }.get(error.code, "无法验证归档，请核对文件完整性和目录权限")
            archive_checks.append(DeploymentCheck(
                kind="archive",
                role=artifact.role,
                passed=False,
                code=error.code,
                detail=f"{reason}。计划大小为 {size}。",
            ))
        else:
            archive_checks.append(DeploymentCheck(
                kind="archive",
                role=artifact.role,
                passed=True,
                code="deployment_archive_verified",
                detail=f"{size}，归档 SHA-256 和镜像信息与发布记录一致。",
            ))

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
        registry_roles = {item.role for item in plan.registry_sources}
        if len(registry_roles) < len(release_obj.artifacts):
            check_target_archive(
                release_obj,
                connection=context.uow.connection,
                installation_id=plan.binding.installation_id,
            )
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
            **_TARGET_BUILD_ERRORS,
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
        }.get(error.code, "请复核发布版本、验收记录、环境配置和部署步骤。")
        yield DeploymentCheck(kind="plan", passed=False, code=error.code, detail=detail)
    else:
        restart_note = "（已授权重启数据库并轮换密钥）" if plan.allow_database_restart else ""
        yield DeploymentCheck(
            kind="plan",
            passed=True,
            code="deployment_plan_current",
            detail=f"发布版本、验收记录、环境起点、解析后的配置和部署步骤一致，计划仍在有效期内{restart_note}。",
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
