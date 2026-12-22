"""Approval diagnostics. Network and archive reads run without a database transaction."""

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
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import deployment_approvals
from modules.delivery.ssh_https import channel_available
from modules.delivery.target_build import check_target_archive, check_target_installation
from packages.contracts.p1.build_records import build_artifact_record
from packages.contracts.p1.delivery_records import ReleaseManifest
from packages.contracts.p1.deployment_readiness import DeploymentCheck, DeploymentReadiness
from packages.contracts.p1.ghcr import GhcrUploadApproval


def _approved(context, plan_id):
    return context.uow.connection.scalar(select(deployment_approvals.c.plan_id).where(
        deployment_approvals.c.project_id == context.project_id, deployment_approvals.c.plan_id == plan_id))


def pending_manifest(context, plan_id):
    connection = context.uow.connection
    plan = read_object(connection, context.project_id, "plan", plan_id)
    if _approved(context, plan_id):
        return plan, None
    release = read_object(connection, context.project_id, "release", plan.value.release_id)
    if release.digest != plan.value.manifest_digest:
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    return plan, release.value


def inspect_delivery(manifest: ReleaseManifest, ghcr_approval: GhcrUploadApproval | None = None) -> tuple[DeploymentCheck, ...]:
    port = os.environ.get("CLOUDHELM_REMOTE_PORT")
    path = os.environ.get("CLOUDHELM_REMOTE_CA_FILE")
    try:
        ca = Path(path).read_text(encoding="utf-8") if path else ""
    except (OSError, UnicodeError):
        ca = ""
    online = bool(port and channel_available(f"https://127.0.0.1:{port}", ca))
    checks = [DeploymentCheck(kind="https", passed=online,
        code="deployment_https_ready" if online else "deployment_https_unavailable",
        detail="本实例的 HTTPS 证书和远端通道响应正常。" if online else
            "无法验证本实例的 HTTPS 通道。请检查 L3 服务、端口和 CA 证书。")]
    try:
        check_target_archive(manifest)
    except TaskBoundaryError as error:
        detail = {
            "target_build_not_configured": "请先在 Hub 运行 connect-runner 接入目标机，再重启 L3 服务。",
            "target_build_destination_invalid": "请将构建产物的保存位置设为 node，让镜像留在目标机。",
            "target_build_project_mismatch": "当前项目尚未绑定这台构建节点，请核对 Hub 的目标机配置。",
            "target_build_node_archive_required": "该版本只有 Hub 归档，请在目标机重新构建后再部署。",
            "target_build_runner_mismatch": "该版本由另一台 Runner 构建，请选择当前目标机构建的版本。",
        }[error.code]
        return (*checks, DeploymentCheck(kind="archive", passed=False, code=error.code, detail=detail))
    root = os.environ.get("CLOUDHELM_REMOTE_ARTIFACT_ROOT")
    for artifact in manifest.artifacts:
        size = f"{artifact.archive_bytes / 1024**2:.2f} MiB"
        if ghcr_approval is not None and artifact.role == ghcr_approval.image.role:
            image = ghcr_approval.image
            checks.append(DeploymentCheck(kind="archive", role=artifact.role, passed=True,
                code="deployment_ghcr_image_bound",
                detail=f"计划使用 {image.reference}（{artifact.platform}），拉取身份为 {image.pull_identity}。"
                    f"归档大小为 {artifact.archive_bytes} 字节，上限为 {image.max_bytes} 字节。"
                    "审批时不访问 GHCR，目标节点获批后按清单摘要下载并核对归档。"))
            continue
        if manifest.node_runner_id is not None:
            checks.append(DeploymentCheck(kind="archive", role=artifact.role, passed=True,
                code="deployment_node_archive_registered",
                detail=f"节点 Runner {manifest.node_runner_id} 已登记归档（{artifact.archive_bytes} 字节，{size}），"
                    "发布时已通过正式验收。审批时不读取节点文件，获批后由目标节点在准备制品时复核。"))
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
                "artifact_receipt_mismatch": "归档、存储回执与发布记录不一致",
            }.get(error.code, "无法验证归档，请核对文件完整性和目录权限")
            checks.append(DeploymentCheck(kind="archive", role=artifact.role, passed=False, code=error.code,
                detail=f"{reason}。计划大小为 {size}。"))
        else:
            checks.append(DeploymentCheck(kind="archive", role=artifact.role, passed=True,
                code="deployment_archive_verified", detail=f"{size}，归档 SHA-256 和镜像信息与发布记录一致。"))
    return tuple(checks)


def _current_checks(context, plan):
    try:
        row, target, observed, now = current_plan_target(context, plan)
    except TaskBoundaryError as error:
        detail = {
            "target_observation_missing": "当前环境还没有节点回报，请检查节点绑定并等待轮询。",
            "target_observation_stale": "节点回报已过期，请检查 HTTPS 连接或反向隧道后重试。",
            "target_observation_binding_mismatch": "最近的回报来自旧执行器，请等待当前进程重新上报。",
            "target_executor_reconciliation_pending": "节点正在重新登记，请完成登记后重试。",
            "target_state_unknown": "节点仍有未核对的资源或操作，请先核对原操作。",
            "replan_required": "节点登记、执行器或环境配置已变化，请重新生成计划。",
        }.get(error.code, "无法确认当前执行器的回连，请核对节点登记。")
        yield DeploymentCheck(kind="callback", passed=False, code=error.code, detail=detail)
        for kind in ("resources", "configuration", "plan"):
            yield DeploymentCheck(kind=kind, passed=False, code="deployment_target_unconfirmed",
                detail="等待当前执行器回报后再检查。")
        return
    yield DeploymentCheck(kind="callback", passed=True, code="deployment_callback_current",
        detail="当前执行器已在最近 60 秒内回报此环境的状态。")
    resources = plan.configuration.resources
    try:
        check_plan_resources(resources, target)
    except TaskBoundaryError as error:
        differences = [f"{label} {getattr(resources, key)}/{getattr(target.capacity, key)}"
            for key, label in (("memory_mib", "内存（MiB）"), ("cpu_millicores", "CPU（毫核）"),
                ("disk_bytes", "磁盘（字节）"), ("pids", "进程数"), ("heavy_slots", "重任务槽"), ("preview_slots", "预览槽"))
            if getattr(resources, key) != getattr(target.capacity, key)]
        yield DeploymentCheck(kind="resources", passed=False, code=error.code,
            detail="申请值与节点登记上限不符（申请/上限），请调整配置后重新生成计划。" + "，".join(differences))
    else:
        yield DeploymentCheck(kind="resources", passed=True, code="deployment_resources_ready",
            detail="内存、CPU、磁盘和进程数与节点登记上限一致。")
    try:
        check_plan_references(plan.configuration.configuration, observed)
    except TaskBoundaryError as error:
        yield DeploymentCheck(kind="configuration", passed=False, code=error.code,
            detail="请核对节点上报的可用引用，并分别选择数据库口令和应用连接串。")
    else:
        yield DeploymentCheck(kind="configuration", passed=True, code="deployment_references_ready",
            detail="节点已确认所需的密钥引用可用。" if plan.configuration.configuration.secret_refs else "当前版本无需密钥。")
    try:
        check_target_installation(plan.binding.installation_id)
        check_plan_inputs(context, plan, row, target, observed, now)
    except ComposeParseError:
        yield DeploymentCheck(kind="plan", passed=False, code="deployment_configuration_invalid",
            detail="环境参数与发布配方不一致，请修改配置后重新生成计划。")
    except TaskBoundaryError as error:
        detail = {
            "target_build_installation_mismatch": "当前环境的安装 ID 与构建节点不符，请核对环境绑定。",
            "deployment_plan_expired": "计划已过期，请重新生成计划。",
            "deployment_policy_changed": "审批权限或策略已变更，请重新生成计划。",
            "deployment_ghcr_not_authorized": "Hub 未批准此 GHCR 镜像，或原授权已撤销。请核对项目和镜像批准记录。",
            "deployment_entry_port_conflict": f"目标机的入口端口 {', '.join(error.object_ids)} 已被其他进程占用，请释放端口后重新检查。",
            "environment_execution_pending": "此环境已有进行中的操作，请先核对原操作。",
            "replan_required": "环境与计划起点不一致，请重新生成计划。",
        }.get(error.code, "请复核发布版本、验收记录、环境配置和部署步骤。")
        yield DeploymentCheck(kind="plan", passed=False, code=error.code, detail=detail)
    else:
        yield DeploymentCheck(kind="plan", passed=True, code="deployment_plan_current",
            detail="发布版本、验收记录、环境起点、解析后的配置和部署步骤一致，计划仍在有效期内。")


def review_readiness(context, plan, checks) -> DeploymentReadiness:
    checks = (*checks, *_current_checks(context, plan.value))
    if _approved(context, plan.object_id):
        raise TaskBoundaryError("deployment_already_approved")
    return DeploymentReadiness(plan_id=plan.object_id, plan_digest=plan.digest,
        checked_at=context.uow.connection.scalar(select(func.clock_timestamp())),
        ready=all(item.passed for item in checks), checks=checks)
