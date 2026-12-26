"""Worker-only DBOS registration; parameters and checkpoints contain bounded facts."""

from datetime import datetime
from typing import Any

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.workflow.preflight import MODEL_PROBE_QUEUE, MODEL_PROBE_WORKFLOW
from packages.contracts.agent.model_configs import (
    ModelConfigTestResult,
    ModelRequestOptions,
    TestModelConfigRequest,
    canonical_base_url_for_compare,
)
from .model_config_probe import probe_model_endpoint
from .model_config_tables import model_config_revisions, model_config_secrets
from .model_secrets import decrypt_api_key
from .registration import WORKFLOW_NAME
from .wait_timeout import mark_reply_timeouts

_application = None
REPLY_TIMEOUT_WORKFLOW = "agent_runtime.reply_timeouts.v1"


def _probe_failure(api_protocol: Any, code: str, message: str) -> dict[str, Any]:
    protocol = api_protocol if api_protocol in {
        "openai_responses", "openai_chat_completions", "anthropic_messages",
    } else "openai_chat_completions"
    return ModelConfigTestResult(
        ok=False,
        code=code,
        latency_ms=0,
        api_protocol=protocol,
        message=message,
    ).model_dump(mode="json")


def execute_model_probe_in_worker(engine, payload: dict[str, Any], *, transport=None) -> dict[str, Any]:
    """Decrypt a stored model secret in a short worker transaction, then probe outside DB locks."""
    if not isinstance(payload, dict):
        return _probe_failure("openai_chat_completions", "model_probe_payload_invalid", "探测载荷无效。")
    api_protocol = payload.get("api_protocol")
    scope_kind = payload.get("scope_kind")
    project_id = payload.get("project_id")
    config_id = payload.get("config_id")
    secret_version_id = payload.get("secret_version_id")
    base_url = payload.get("base_url")
    if (
        scope_kind not in {"global", "project"}
        or (scope_kind == "global" and project_id is not None)
        or (scope_kind == "project" and (not isinstance(project_id, str) or not project_id))
        or not isinstance(config_id, str) or not config_id
        or not isinstance(secret_version_id, str) or not secret_version_id
        or not isinstance(base_url, str) or not base_url
    ):
        return _probe_failure(api_protocol, "model_probe_payload_invalid", "探测载荷缺少必要标识。")

    with UnitOfWork(engine) as uow:
        r = model_config_revisions.c
        latest = uow.connection.execute(
            select(r.config_id, r.scope_kind, r.project_id, r.base_url, r.deleted_at)
            .where(r.config_id == config_id)
            .order_by(r.revision.desc())
            .limit(1)
        ).mappings().one_or_none()
        if (
            latest is None
            or latest["deleted_at"] is not None
            or latest["scope_kind"] != scope_kind
            or latest["project_id"] != project_id
        ):
            return _probe_failure(api_protocol, "model_config_not_found", "未找到对应的有效模型配置。")
        try:
            url_matches = canonical_base_url_for_compare(base_url) == canonical_base_url_for_compare(latest["base_url"])
        except ValueError:
            url_matches = False
        if not url_matches:
            return _probe_failure(
                api_protocol,
                "model_test_base_url_changed_requires_api_key",
                "Base URL 已与已保存配置不同；为防止密钥外泄，修改端点地址后请重新输入 API Key 再测试。",
            )
        s = model_config_secrets.c
        secret_row = uow.connection.execute(
            select(model_config_secrets).where(s.secret_version_id == secret_version_id)
        ).mappings().one_or_none()
        if (
            secret_row is None
            or secret_row["status"] != "active"
            or secret_row["scope_kind"] != scope_kind
            or secret_row["project_id"] != project_id
            or secret_row["config_id"] != config_id
        ):
            return _probe_failure(
                api_protocol,
                "model_secret_not_active",
                "引用的模型密钥不存在或已撤销，请重新输入 API Key。",
            )
        try:
            secret = decrypt_api_key(
                algorithm=secret_row["algorithm"],
                nonce=bytes(secret_row["nonce"]),
                ciphertext=bytes(secret_row["ciphertext"]),
                tag=bytes(secret_row["tag"]),
                scope_kind=secret_row["scope_kind"],
                project_id=secret_row["project_id"],
                config_id=secret_row["config_id"],
                secret_version_id=secret_row["secret_version_id"],
            )
        except TaskBoundaryError as error:
            return _probe_failure(
                api_protocol,
                error.code,
                "服务端无法解密已存模型密钥，请检查模型主密钥配置。",
            )

    try:
        probe_request = TestModelConfigRequest(
            api_protocol=api_protocol,
            base_url=base_url,
            auth_mode="secret_store",
            api_key=secret.get_secret_value(),
            model_name=payload.get("model_name"),
            request_options=ModelRequestOptions.model_validate(payload.get("request_options") or {}),
            verify_inference=bool(payload.get("verify_inference", False)),
            timeout_seconds=int(payload.get("timeout_seconds", 30)),
        )
    except Exception:
        return _probe_failure(api_protocol, "model_probe_payload_invalid", "探测参数格式无效。")

    result = probe_model_endpoint(
        probe_request,
        transport=transport,
        allow_private_endpoints=bool(payload.get("allow_private", False)),
    )
    return result.model_dump(mode="json")


@DBOS.step(name="agent_runtime.advance.apply.v1", retries_allowed=False)
def _advance(run_id: str):
    result = _application.advance_session(run_id)
    # 部署建议和调查详情留在业务库，工作流只保留状态与结果引用。
    if result["turn"]["reason_code"] in {"deployment_analysis_ready", "agent_diagnosis_ready"}:
        return {"state": result["state"], "turn": result["turn"]}
    return result


@DBOS.workflow(name=WORKFLOW_NAME, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def advance_session(run_id: str):
    return _advance(run_id)


@DBOS.step(name="agent_runtime.reply_timeouts.apply.v1", retries_allowed=False)
def _mark_reply_timeouts() -> int:
    return mark_reply_timeouts(_application.engine)


@DBOS.workflow(name=REPLY_TIMEOUT_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def reply_timeouts(scheduled_at: datetime, context) -> int:
    return _mark_reply_timeouts()


@DBOS.step(name="agent_runtime.model_probe.apply.v1", retries_allowed=False)
def _execute_model_probe(payload: dict[str, Any]) -> dict[str, Any]:
    if _application is None:
        return _probe_failure(
            payload.get("api_protocol") if isinstance(payload, dict) else None,
            "model_probe_worker_unavailable",
            "后台 Worker 尚未完成初始化。",
        )
    return execute_model_probe_in_worker(_application.engine, payload)


@DBOS.workflow(name=MODEL_PROBE_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=1)
def model_probe(payload: dict[str, Any]) -> dict[str, Any]:
    return _execute_model_probe(payload)


def register_agent_workflows(application):
    global _application
    _application = application
