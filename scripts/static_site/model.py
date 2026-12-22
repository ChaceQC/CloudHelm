"""以项目所有者身份核对观星手册。只将公开样例和选定结果交给项目登记的模型。"""

from datetime import UTC, datetime
import logging
import os
import secrets

from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.projects.deployment_analysis import analysis_detail, start_analysis
from packages.contracts.p2.deployment_analysis import AnalyzeDeployment
from packages.contracts.p2.model_configs import CreateModelSecretRequest, UpsertModelConfigRequest
from scripts.p4_release_host import failure
from scripts.stack_runtime_io import write_private_file


def configure(hub, project, credential):
    key = hub.directory / "analysis-model-key"
    write_private_file(key, secrets.token_urlsafe(48))
    os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(key)
    configs = ModelConfigApplication(hub.api.normal, hub.api.control)
    version = configs.store_secret(hub.actor, CreateModelSecretRequest(
        config_id="handbook-analysis", api_key=credential), project_id=project)
    # 按供应商公布的 UTC 时段选用费率，仅供本次演练计算，不作为账单。
    now = datetime.now(UTC)
    peak = now.weekday() < 5 and (1 <= now.hour < 4 or 6 <= now.hour < 10)
    rates = ("0.3", "0.006", "1.2") if peak else ("0.15", "0.003", "0.6")
    config = UpsertModelConfigRequest(config_id="handbook-analysis", display_name="观星手册部署分析",
        secret_version_id=version.secret_version_id, base_url="https://api.deepseek.com/v1",
        default_model_name="deepseek-flash", models=({"model_id": "deepseek-flash", "response_model_match": "any",
            "pricing": {"basis": "custom", "currency": "USD", "short": {
                "input_rate": rates[0], "cached_input_rate": rates[1], "output_rate": rates[2]}}},))
    status, saved = configs.upsert_config(hub.actor, config, project_id=project, idempotency_key="analysis-model")
    assert status == 201, saved.code


def analyze(hub, project, source, *, binding_id=None, report_id=None, run_worker=False):
    from time import sleep

    reason = ("请分别调用 deployment_read_target 与 deployment_read_result 获取指定的现场与验收报告，"
              "读取 site/src/index.html，把已合入的线上提交与尚未合入的失败候选分开。"
              "在摘要中写明失败检查编号、资源路径、HTTP 响应类型和开发应修复的地方。请对照正常版本的脚本引用，不生成文件。" if report_id else
              "请核对 site/package.json 与 site/src/index.html，简述站点构建和部署前缺少的文件。不要生成文件。")
    body = AnalyzeDeployment(source_ref=source, reason=reason, binding_id=binding_id, result_id=report_id, max_output_tokens=16384,
        budget={"amount": "0.25", "currency": "USD"}, model_config_id="handbook-analysis")
    started = start_analysis(hub.agents, hub.actor, project, body, "diagnose" if report_id else "analyze")
    print("分析任务", started.task_id, started.run_id, datetime.now(UTC))
    if run_worker:
        worker = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control,
                                         deployment_loader=hub.eng.load_deployment_materials)
        worker.advance_session(started.run_id)
    for _ in range(240):
        detail = analysis_detail(hub.api.normal, hub.actor, project, started.analysis_id)
        if detail.state not in {"queued", "running"}:
            break
        sleep(1)
    print("分析状态", detail.state, detail.task_state, detail.completion_report_id,
          [r.calculated_cost for r in detail.run.requests], getattr(detail.run, "reason_code", None))
    assert detail.task_state == "completed" and detail.handoff
    print("分析", detail.handoff.summary, "依据", detail.handoff.observed_refs)
    if report_id:
        assert report_id in detail.handoff.observed_refs and len(detail.handoff.observed_refs) >= 2
        findings = detail.handoff.summary + " ".join(f.description for f in detail.handoff.findings)
        assert "/missing.js" in findings and "site.entry_asset" in findings


if __name__ == "__main__":
    from scripts.p1.check_deployment_requirements import _import
    from scripts.p4_sessions_fixture import isolated_hub, services
    from scripts.p4_sessions_workspace import engineering
    from scripts.static_site.prepare import prepare

    logging.disable(logging.CRITICAL)
    credential = os.environ.pop("DS_API_KEY")
    try:
        with isolated_hub() as (fixture, session), services(fixture, session) as hub, engineering(hub) as worker:
            hub.eng = worker
            repo = hub.directory / "handbook"
            prepare(repo)
            source = _import(hub, repo).source_ref
            configure(hub, "handbook", credential)
            analyze(hub, "handbook", source, run_worker=True)
    except Exception as error:
        failure(error)
        raise SystemExit(1) from None
