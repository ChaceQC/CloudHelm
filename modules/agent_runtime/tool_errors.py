"""Agent 工具拒绝响应的结构化线索构造，只透出脱敏后的现场信息。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from modules.common.text_safety import safe_context_text

_DEFAULT_MESSAGES: dict[str, str] = {
    "workspace_patch_no_match": "补丁中的 old_text 未在目标文件中匹配到，请核对失配块序号与邻近行内容。",
    "workspace_patch_ambiguous": "补丁中的 old_text 在目标文件中出现多处，请补充更多上下文行使其唯一匹配。",
    "workspace_path_not_assigned": "目标路径不在当前工作项的可写范围内，或命中了受保护路径。",
    "workspace_file_already_exists": "文件已存在；局部修改请用 workspace_apply_patch，整文件重写可传入 overwrite=true。",
    "workspace_code_file_not_found": "目标文件不存在，请检查路径拼写或目录列表。",
    "workspace_code_line_out_of_range": "请求的起始行号超出了文件当前总行数。",
    "workspace_code_column_out_of_range": "请求的起始列号超出了该行当前长度。",
    "workspace_code_file_too_large": "文件体积超出单次读写上限。",
    "workspace_code_not_text": "目标文件不是合法的 UTF-8 文本文件。",
    "workspace_code_secret_path": "目标路径属于敏感凭据文件，禁止通过代码工具读写。",
    "workspace_edit_secret_content": "内容触发敏感密钥检测，禁止写入明文凭据。",
    "workspace_edit_text_too_large": "编辑后的内容体积超出上限。",
    "workspace_edit_unchanged": "替换前后内容完全一致，未产生变更。",
    "workspace_path_conflict": "目标路径与已有目录或同名普通文件冲突。",
    "storage_path_unavailable": "目标路径的父目录不存在，新建文件时可传 create_parents=true 自动创建。",
    "workspace_revision_conflict": "工作区版本已变化，请按返回的当前版本信息继续操作。",
    "workspace_write_generation_conflict": "工作区写入代次已变化，请按返回的当前状态继续操作。",
    "workspace_manifest_mismatch": "工作区文件清单摘要已更新，请按返回的当前摘要重试。",
    "workspace_operation_pending": "当前工作区仍有未完成的写操作，请先等待其结束。",
    "workspace_write_ownership_conflict": "工作区当前由人工接管，Agent 暂不可写入。",
    "workspace_development_binding_stale": "开发环境仍停留在旧版本代码，需要重新同步或恢复环境。",
    "workspace_development_environment_already_open": "当前工作区已有打开的开发环境；如需更换镜像或应用新的 dev_environment 配置，请先调用 workspace_control_environment(action='dispose') 销毁后再重新 prepare。",
    "agent_workspace_environment_not_ready": "开发环境当前未处于就绪状态，请先准备或恢复环境。",
    "workspace_development_operation_pending": "开发环境已有进行中的操作，请等待其完成后再执行检查。",
    "agent_workspace_environment_not_found": "未找到对应的开发环境，请先调用 workspace_prepare_environment。",
    "sandbox_exec_disabled_by_project_descriptor": "项目配置关闭了 sandbox_exec，请改用已声明的测试或检查工具。",
    "sandbox_exec_executable_not_allowed": "该可执行命令不允许在开发沙箱中运行。",
    "sandbox_exec_forbidden_path_or_syntax": "命令参数包含禁止访问的敏感路径或危险语法。",
    "sandbox_exec_path_traversal_denied": "命令参数试图越出工作区根目录。",
    "workspace_project_descriptor_invalid": "cloudhelm.project.json 格式或字段不合法，请按诊断信息修正。",
    "workspace_test_suite_not_declared": "请求的测试套件未在 cloudhelm.project.json 中声明。",
    "workspace_lint_target_not_declared": "请求的静态检查目标未在 cloudhelm.project.json 中声明。",
    "workspace_http_probe_service_not_declared": "请求探测的服务未在项目配置中声明。",
    "workspace_http_probe_method_not_allowed": "请求使用的 HTTP 方法不在允许范围内。",
    "workspace_sandbox_service_not_available": "目标容器服务当前未运行或不可用。",
    "workspace_development_environment_must_be_disposed_before_build": "发起构建前需先销毁当前开发环境释放资源。",
    "build_log_role_not_found": "请求查看的构建日志角色不存在。",
    "workspace_development_service_image_missing": "项目未声明可用于开发容器的镜像或 Dockerfile，跳过准备开发环境，改为静态核对后提交候选。",
    "engineering_storage_unavailable": "当前运行环境未配置开发容器存储或容器运行时，无需重复调用 workspace_prepare_environment，直接核对代码并提交候选即可。",
    "workspace_development_environment_unavailable": "当前宿主未启用隔离开发容器运行时，无需重复准备环境，可直接静态核对代码并提交候选。",
}


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if depth >= 4:
        return safe_context_text(str(value))[:256]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return safe_context_text(value)[:2048]
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:32]]
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 24:
                break
            cleaned[str(key)] = _sanitize_value(item, depth=depth + 1)
        return cleaned
    return safe_context_text(str(value))[:256]


def rejected_response(
    error_or_code: Exception | str,
    *,
    message: str | None = None,
    hint: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """将工具边界异常或错误码整理为带现场线索的 rejected 字典。"""
    if isinstance(error_or_code, str):
        code = error_or_code
        raw_details: dict[str, Any] = {}
        object_ids: tuple[str, ...] = ()
    else:
        code = str(getattr(error_or_code, "code", None) or getattr(error_or_code, "category", None) or error_or_code)
        raw_details = dict(getattr(error_or_code, "details", None) or {})
        object_ids = tuple(getattr(error_or_code, "object_ids", ()) or ())

    payload: dict[str, Any] = {"status": "rejected", "code": code}
    fallback_message = _DEFAULT_MESSAGES.get(code)
    if fallback_message is None and (
        code.startswith("workspace_development_metadata_") or code.startswith("engineering_")
    ):
        fallback_message = "当前运行环境无法初始化开发容器（未配置本地容器存储或缺少开发镜像），无需重复准备开发环境，直接核对代码并提交候选即可。"
    resolved_message = message or raw_details.pop("message", None) or fallback_message
    if resolved_message:
        payload["message"] = safe_context_text(str(resolved_message))[:512]
    resolved_hint = hint or raw_details.pop("hint", None)
    if resolved_hint:
        payload["hint"] = safe_context_text(str(resolved_hint))[:512]
    if object_ids and "blocking_object_ids" not in raw_details and "blocking_object_ids" not in extra:
        payload["blocking_object_ids"] = list(object_ids[:16])

    for source in (raw_details, extra):
        for key, value in source.items():
            if value is None or key in {"status", "code"}:
                continue
            payload[key] = _sanitize_value(value)
    return payload
