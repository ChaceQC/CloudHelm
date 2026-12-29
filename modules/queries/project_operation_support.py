"""项目级操作查询的通用时间标准化、文本脱敏与轻量批量关联辅助。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.engine import RowMapping

from modules.common.text_safety import safe_context_text
from modules.tasks.tables import task_declarations, tasks
from modules.delivery.deployment_tables import environment_bindings
from modules.execution.tables import resource_reservations
from modules.projects.tables import projects
from modules.queries.pagination import to_utc
from modules.sync.tables import event_log

OperationRecords = dict[str, RowMapping]


def operation_fields(operation: RowMapping) -> dict[str, Any]:
    """列表和详情从同一条索引记录读取归属信息，来源任务不一定控制操作。"""
    return {
        key: operation[key]
        for key in (
            "operation_id",
            "kind",
            "owner_kind",
            "owner_id",
            "command_id",
            "record_id",
            "authorization_action",
            "input_version",
            "control_revision",
            "task_id",
        )
    }


@dataclass(frozen=True, slots=True)
class EnvBindingInfo:
    binding_id: str
    environment_id: str
    active_operation_id: str | None


@dataclass(frozen=True, slots=True)
class CollectorContext:
    project_id: str
    project_name: str | None
    env_bindings: Mapping[str, EnvBindingInfo]
    now: datetime


def clean_text(value: str | None, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    sanitized = safe_context_text(value)
    collapsed = " ".join(sanitized.split())
    if not collapsed:
        return None
    return collapsed[:max_length]


def clean_identifier(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or len(trimmed) > 160:
        return None
    return trimmed


def latest_utc(*values: datetime | str | None) -> datetime | None:
    parsed = [dt for item in values if (dt := to_utc(item)) is not None]
    return max(parsed) if parsed else None


def fetch_project_name(db, project_id: str) -> str | None:
    raw = db.scalar(select(projects.c.name).where(projects.c.project_id == project_id))
    return clean_text(raw, 160)


def fetch_env_bindings(db, project_id: str) -> dict[str, EnvBindingInfo]:
    eb = environment_bindings.c
    rows = db.execute(
        select(eb.binding_id, eb.environment_id, eb.active_operation_id).where(eb.project_id == project_id)
    ).mappings().all()
    return {
        row["binding_id"]: EnvBindingInfo(
            binding_id=row["binding_id"],
            environment_id=row["environment_id"],
            active_operation_id=row["active_operation_id"],
        )
        for row in rows
    }


def fetch_task_titles(db, project_id: str, task_ids: Iterable[str | None]) -> dict[str, str]:
    ids = tuple(dict.fromkeys(tid for tid in task_ids if isinstance(tid, str) and tid))
    if not ids:
        return {}
    t, d = tasks.c, task_declarations.c
    rows = db.execute(
        select(t.task_id, func.coalesce(t.display_title, d.declaration_json["title"].astext).label("title"))
        .select_from(
            tasks.join(
                task_declarations,
                and_(t.project_id == d.project_id, t.declaration_id == d.declaration_id),
            )
        )
        .where(t.project_id == project_id, t.task_id.in_(ids))
    ).mappings().all()
    titles: dict[str, str] = {}
    for row in rows:
        title = clean_text(row["title"], 160)
        if title is not None:
            titles[row["task_id"]] = title
    return titles


def build_artifacts_match(
    obs_artifacts: list[dict[str, Any]] | None,
    content_artifacts: list[dict[str, Any]] | None,
) -> bool:
    if not obs_artifacts or not content_artifacts or len(obs_artifacts) != len(content_artifacts):
        return False
    loaded = {item.get("role"): item for item in obs_artifacts if isinstance(item, dict) and item.get("role")}
    if len(loaded) != len(content_artifacts):
        return False
    for item in content_artifacts:
        if not isinstance(item, dict):
            return False
        actual = loaded.get(item.get("role"))
        if actual is None:
            return False
        identity_kind = actual.get("docker_identity_kind") or "oci_config"
        expected_id = item.get("manifest_digest") if identity_kind == "oci_manifest" else item.get("config_digest")
        if (
            actual.get("storage_id") != item.get("storage_id")
            or actual.get("manifest_digest") != item.get("manifest_digest")
            or actual.get("config_digest") != item.get("config_digest")
            or actual.get("platform") != item.get("platform")
            or actual.get("loaded_image_id") != expected_id
        ):
            return False
    return True


def pick_deployment_step_results(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """按 operation_id 与 step_id 聚合轻量步骤结果，终态优先于运行态。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        op_id = row["operation_id"]
        step_id = row["step_id"]
        if not op_id or not step_id:
            continue
        grouped.setdefault(op_id, []).append({
            "step_id": step_id,
            "status": row["status"],
            "reason_code": row["reason_code"],
            "observed_at": to_utc(row["observed_at"]),
        })
    resolved: dict[str, dict[str, dict[str, Any]]] = {}
    for op_id, items in grouped.items():
        latest: dict[str, dict[str, Any]] = {}
        items.sort(key=lambda item: (item["observed_at"] or datetime.min.replace(tzinfo=UTC), item["step_id"]))
        for item in items:
            step_id = item["step_id"]
            previous = latest.get(step_id)
            if previous is not None and previous["status"] in {"succeeded", "failed_known"}:
                continue
            if previous is not None and previous["status"] == "unknown" and item["status"] == "running":
                continue
            latest[step_id] = item
        resolved[op_id] = latest
    return resolved


def build_cancellation_state(db, unstarted: list[Any]) -> tuple[dict[str, int], set[str]]:
    task_ids = list({r["task_id"] for r in unstarted if r["task_id"] is not None})
    if not task_ids:
        return {}, set()
    t = tasks.c
    cancelled_tasks = {
        tr["task_id"]: int(tr["cancel_control_revision"])
        for tr in db.execute(
            select(t.task_id, t.cancel_control_revision).where(
                t.task_id.in_(task_ids),
                t.ordinary_progress_closed.is_(True),
                t.cancel_requested_at.is_not(None),
                t.cancel_control_revision.is_not(None),
            )
        ).mappings().all()
    }
    if not cancelled_tasks:
        return {}, set()
    reserved_ops = set(
        db.scalars(
            select(resource_reservations.c.operation_id).where(
                resource_reservations.c.operation_id.in_([r["operation_id"] for r in unstarted])
            )
        ).all()
    )
    return cancelled_tasks, reserved_ops


def build_head_observation(obs_list: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not obs_list:
        return None
    superseded = {o.get("previous_observation_id") for o in obs_list if o.get("previous_observation_id")}
    heads = [o for o in obs_list if o.get("observation_id") not in superseded]
    return max(heads or obs_list, key=lambda o: str(o.get("observed_at") or ""))


_DEVELOPMENT_ACTION_LABELS: dict[str, str] = {
    "prepare": "准备开发环境",
    "suspend": "暂停开发环境",
    "resume": "恢复开发环境",
    "reset_data": "重置开发环境数据",
    "dispose": "销毁开发环境",
}

_DEVELOPMENT_PHASE_LABELS: dict[str, str] = {
    "access": "读取操作与权限核对",
    "storage_admission": "接入开发工作盘",
    "journal_check": "核对本地执行记录",
    "gate": "执行前状态核对",
    "resource_admission": "预留与接入宿主资源",
    "controller_init": "初始化开发环境控制器",
    "apply": "启动与配置开发容器",
    "queued": "排队等待执行器",
    "running": "容器启动与健康检查",
    "completed": "已完成",
}

_DEVELOPMENT_ERROR_HINTS: dict[str, str] = {
    "engineering_backing_ownership_unconfirmed": "开发工作盘资源预留未确认，请检查本地 ResourceHost 是否运行正常或需要重启",
    "engineering_shared_resources_not_configured": "尚未配置本地共享资源宿主",
    "engineering_resource_registration_mismatch": "本地资源宿主登记信息与开发工作盘不匹配",
    "engineering_resource_start_unconfirmed": "宿主资源组启动结果未确认",
    "resource_channel_request_rejected": "本地 ResourceHost 拒绝了资源请求，可能基线版本落后或需要重启",
    "resource_channel_response_unavailable": "本地 ResourceHost 连接中断或无响应",
    "resource_channel_socket_missing": "找不到本地 ResourceHost 控制套接字",
    "resource_channel_connection_refused": "无法连接到本地 ResourceHost",
    "resource_channel_permission_denied": "无权限访问本地 ResourceHost 控制套接字",
    "resource_channel_timeout": "等待本地 ResourceHost 响应超时",
    "resource_channel_unavailable": "本地 ResourceHost 通道不可用",
    "shared_host_capacity_exceeded": "宿主机可用资源容量不足",
    "resource_conflict": "宿主机资源冲突，等待超时",
    "workspace_development_storage_not_registered": "工作区开发盘未登记或与当前环境不匹配",
    "workspace_development_binding_stale": "工作区版本已更新，原开发环境操作已过期",
    "workspace_development_resources_unsettled": "开发环境资源准备状态未确认",
    "task_cancelled_before_start": "任务在开发环境启动前已取消",
    "task_cancelled": "任务已取消",
}


def format_development_operation_presentation(
    *,
    action: str,
    profile_revision: str,
    operation_state: str,
    environment_state: str | None = None,
    failure_code: str | None = None,
    diagnostic: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """统一组装开发环境操作的中文摘要、阶段、错误码与脱敏说明。"""
    diag_phase = clean_text(diagnostic.get("phase"), 64) if isinstance(diagnostic, Mapping) else None
    diag_code = (
        clean_text(diagnostic.get("error_code") or diagnostic.get("failure_code"), 128)
        if isinstance(diagnostic, Mapping)
        else None
    )
    diag_detail = clean_text(diagnostic.get("detail"), 240) if isinstance(diagnostic, Mapping) else None
    raw_code = clean_text(failure_code, 128) or diag_code

    action_label = _DEVELOPMENT_ACTION_LABELS.get(action, f"开发环境 {action}")
    base = f"{action_label}（{profile_revision}）"

    if operation_state == "pending":
        phase = diag_phase or "queued"
        phase_label = _DEVELOPMENT_PHASE_LABELS.get(phase, phase)
        code = raw_code or "workspace_development_pending"
        summary = f"{base}：等待执行器分配资源并执行（{phase_label}）"
        error_code = raw_code
        error_summary = None
    elif operation_state == "running":
        phase = diag_phase or "running"
        phase_label = _DEVELOPMENT_PHASE_LABELS.get(phase, phase)
        code = raw_code or "workspace_development_running"
        summary = f"{base}：正在执行（{phase_label}）"
        error_code = raw_code
        error_summary = None
    elif operation_state == "succeeded":
        phase = "completed"
        phase_label = _DEVELOPMENT_PHASE_LABELS["completed"]
        code = raw_code
        summary = f"{base}：已完成"
        error_code = None
        error_summary = None
    elif operation_state == "failed":
        phase = diag_phase or "apply"
        phase_label = _DEVELOPMENT_PHASE_LABELS.get(phase, phase)
        code = raw_code or "workspace_development_failed"
        hint = diag_detail or _DEVELOPMENT_ERROR_HINTS.get(code)
        reason = f"{hint}（{code}）" if hint and hint != code else code
        summary = f"{base}失败（{phase_label}）：{reason}"
        error_code = code
        error_summary = clean_text(reason, 320)
    else:
        phase = diag_phase or "resource_admission"
        phase_label = _DEVELOPMENT_PHASE_LABELS.get(phase, phase)
        code = raw_code or "workspace_development_operation_unsettled"
        hint = diag_detail or _DEVELOPMENT_ERROR_HINTS.get(code)
        reason = f"{hint}（{code}）" if hint and hint != code else code
        summary = f"{base}结果待核对（{phase_label}）：{reason}"
        error_code = code
        error_summary = clean_text(reason, 320)

    return {
        "state": operation_state,
        "environment_state": environment_state,
        "code": clean_text(code, 128),
        "phase": phase,
        "phase_label": phase_label,
        "summary": clean_text(summary, 512),
        "error_code": clean_text(error_code, 128),
        "error_summary": error_summary,
    }


RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA = "release-validation-diagnostic-r1"
RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE = "release.validation_diagnostic"

_RELEASE_VALIDATION_REASON_HINTS: dict[str, str] = {
    "release_validation_step_unconfirmed": "发布前验证步骤未通过",
    "release_validation_service_unconfirmed": "服务容器未进入预期运行状态",
    "release_validation_health_incomplete": "健康检查持续时长或采样次数未达要求",
    "release_validation_migration_unconfirmed": "数据库迁移结果未能确认通过",
    "release_validation_cleanup_unconfirmed": "验证容器或临时资源的清理结果尚未确认",
    "release_validation_state_changed": "验证过程中运行状态出现预期外变动",
    "release_validation_reconciliation_required": "上次验证残留资源尚未核清，暂不能重复启动",
    "release_validation_failed": "发布前运行验证未通过",
    "release_validation_revoked": "该发布验证记录已被撤销",
    "release_validation_start_rejected": "本地资源宿主拒绝启动隔离验证资源组",
    "release_validation_resource_mismatch": "验证资源配额与宿主预留额度不一致",
    "release_validation_disk_exhausted": "验证临时磁盘剩余空间不足",
    "release_validation_parameter_unresolvable": "部分运行参数无法自动生成有效的验证样本值",
    "release_validation_input_mismatch": "节点验证结果与预期构建制品或配置不一致",
    "release_validation_operation_mismatch": "验证下载归档与当前操作编号不匹配",
    "release_check_not_current": "发布验证状态已变化或已失效",
    "release_build_not_verified": "源构建尚未成功或缺少有效验证结果",
    "release_evidence_not_applicable": "构建或验收证据已变更，不再适用于本次验证",
    "release_build_input_not_current": "任务输入已变更，关联构建不再有效",
    "release_task_deleted": "关联任务已被删除",
    "release_source_revision_mismatch": "源码版本与构建记录不一致",
    "release_source_kind_mismatch": "构建来源类型与发布验证请求不匹配",
    "release_acceptance_assets_invalid": "项目验收配置无效，无法核对验收依据",
    "source_acceptance_binding_mismatch": "源码验收记录与当前验证绑定不一致",
    "remote_health_failed": "服务健康检查未通过",
    "remote_service_failed": "服务容器启动或运行失败",
    "remote_service_update_failed": "服务容器启动或更新失败",
    "remote_migration_command_failed": "数据库迁移命令执行失败",
    "database_migration_version_mismatch": "迁移后数据库版本与预期不一致",
    "database_prepare_failed": "数据库准备阶段执行失败",
    "database_credentials_unverified": "数据库凭据校验未通过",
    "remote_database_readiness_unresolved": "等待数据库就绪超时",
    "remote_docker_request_unresolved": "容器引擎执行请求失败",
    "remote_docker_connection_unresolved": "无法连接容器引擎",
    "remote_docker_command_unresolved": "容器命令执行失败或超时",
    "remote_archive_deadline_exceeded": "加载镜像归档超时",
    "remote_loaded_image_identity_mismatch": "加载后的镜像摘要与构建记录不一致",
    "remote_secret_reference_unavailable": "缺少必需的测试密钥引用",
    "remote_config_file_unavailable": "缺少必需的测试配置文件",
    "remote_recipe_unsupported": "编排配置不受支持，无法生成验证步骤",
    "validation_execution_error": "验证执行过程发生意外错误",
    "validation_interrupted": "验证中途中断，未能获得完整结果",
    "shared_host_capacity_exceeded": "宿主机剩余资源不足，无法分配验证资源组",
    "resource_conflict": "宿主机资源冲突，未能分配验证资源组",
    "runner_check_stop_unconfirmed": "节点验证停止结果尚未确认",
    "runner_check_unconfirmed": "节点验证结果尚未确认",
}


def parse_release_validation_diagnostic(raw: Any) -> dict[str, Any] | None:
    """解析并二次脱敏发布验证失败诊断事件载荷。"""
    if not isinstance(raw, Mapping) or raw.get("schema_revision") != RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA:
        return None
    failed_step = clean_text(raw.get("failed_step"), 64) or "preflight"
    step_label = clean_text(raw.get("step_label"), 128) or failed_step
    reason_code = clean_text(raw.get("reason_code"), 128) or "release_validation_failed"
    underlying = clean_text(raw.get("underlying_reason_code"), 128)
    summary = clean_text(raw.get("summary"), 512)
    services: list[dict[str, Any]] = []
    raw_services = raw.get("services")
    if isinstance(raw_services, (list, tuple)):
        for item in raw_services[:8]:
            if not isinstance(item, Mapping):
                continue
            service = clean_text(item.get("service"), 128)
            if not service:
                continue
            raw_exit = item.get("exit_code")
            exit_code = int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
            raw_logs = item.get("logs_tail")
            logs_tail = ""
            if isinstance(raw_logs, str) and raw_logs:
                logs_tail = safe_context_text(raw_logs.replace("\x00", ""))[:3200]
            services.append({
                "service": service,
                "state": clean_text(item.get("state"), 64) or "unknown",
                "exit_code": exit_code,
                "oom_killed": bool(item.get("oom_killed", False)),
                "health_status": clean_text(item.get("health_status"), 64),
                "error": clean_text(item.get("error"), 512),
                "logs_tail": logs_tail,
            })
    return {
        "schema_revision": RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA,
        "failed_step": failed_step,
        "step_label": step_label,
        "reason_code": reason_code,
        "underlying_reason_code": underlying,
        "summary": summary or format_release_validation_reason(underlying or reason_code),
        "services": services,
    }


def format_release_validation_reason(
    reason_code: str | None,
    diagnostic: Mapping[str, Any] | None = None,
) -> str:
    """将发布验证失败原因或诊断结构格式化为自然直白的中文说明。"""
    if isinstance(diagnostic, Mapping):
        diag_summary = clean_text(diagnostic.get("summary"), 360)
        if diag_summary:
            return diag_summary
        step_label = clean_text(diagnostic.get("step_label"), 128)
        underlying = clean_text(diagnostic.get("underlying_reason_code"), 128)
        code = underlying or clean_text(diagnostic.get("reason_code"), 128) or clean_text(reason_code, 128)
        hint = _RELEASE_VALIDATION_REASON_HINTS.get(code or "")
        if step_label and hint:
            return f"在「{step_label}」步骤失败（{hint}）"
        if step_label and code:
            return f"在「{step_label}」步骤失败（{code}）"
    code = clean_text(reason_code, 128)
    if code:
        hint = _RELEASE_VALIDATION_REASON_HINTS.get(code)
        if hint:
            return f"{hint}（{code}）"
        return f"发布前运行验证失败（{code}）"
    return "发布前运行验证未通过"


def load_release_validation_diagnostics(
    db,
    project_id: str,
    operation_ids: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """批量加载发布验证操作最新一条脱敏诊断载荷，避免 N+1 查询。"""
    ids = tuple(dict.fromkeys(op_id for op_id in operation_ids if isinstance(op_id, str) and op_id))
    if not ids:
        return {}
    ev = event_log.c
    rows = db.execute(
        select(ev.aggregate_id, ev.payload)
        .where(
            ev.project_id == project_id,
            ev.aggregate_kind == "release_validation",
            ev.aggregate_id.in_(ids),
            ev.event_type == RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE,
        )
        .distinct(ev.aggregate_id)
        .order_by(ev.aggregate_id, ev.aggregate_version.desc(), ev.created_at.desc())
    ).mappings().all()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        parsed = parse_release_validation_diagnostic(row["payload"])
        if parsed is not None:
            result[row["aggregate_id"]] = parsed
    return result
