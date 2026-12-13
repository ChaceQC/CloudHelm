import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatLocalTime, formatUtcTime, shortenId } from "../lib/format";
import type { DeliveryObject, Json } from "../types";
import type { Hub } from "../useHub";
import { IconCheck, IconClose, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export function CreatePlanModal({
  hub,
  objects,
  initialBindingId,
  close,
}: {
  hub: Hub;
  objects: DeliveryObject[];
  initialBindingId?: string;
  close: () => void;
}) {
  const project = hub.snapshot?.project;
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const releases = useMemo(() => objects.filter(o => o.kind === "release"), [objects]);
  const allConfigs = useMemo(() => objects.filter(o => o.kind === "configuration"), [objects]);

  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const hasBindingProjection = useMemo(() => allConfigs.some(c => !!c.binding_id), [allConfigs]);
  const configs = useMemo(() => {
    if (!bindingId || !hasBindingProjection) return allConfigs;
    return allConfigs
      .filter(c => !c.binding_id || c.binding_id === bindingId)
      .sort((a, b) => b.revision - a.revision);
  }, [allConfigs, bindingId, hasBindingProjection]);

  const [releaseId, setReleaseId] = useState(releases.length === 1 ? releases[0].object_id : "");
  const [configId, setConfigId] = useState(() => {
    const initial = initialBindingId || environments[0]?.object_id || "";
    const filtered = allConfigs.filter(c => !c.binding_id || c.binding_id === initial);
    return filtered.sort((a, b) => b.revision - a.revision)[0]?.object_id || "";
  });

  useEffect(() => {
    if (!configs.some(c => c.object_id === configId)) {
      setConfigId(configs[0]?.object_id || "");
    }
  }, [configs, configId]);
  const [expectedEnvRev, setExpectedEnvRev] = useState("0");
  const [expectedStateDigest, setExpectedStateDigest] = useState("");
  const [startBefore, setStartBefore] = useState(() => new Date(Date.now() + 4 * 3600_000).toISOString());
  const [envDetail, setEnvDetail] = useState<Json | null>(null);
  const [loadingEnv, setLoadingEnv] = useState(false);
  const [envError, setEnvError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 15000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  const loadEnv = (targetBinding: string) => {
    if (!project || !targetBinding) return;
    setLoadingEnv(true);
    setEnvError("");
    void hub.query<Json>(objectPath(project.project_id, "environments", targetBinding)).then(data => {
      setEnvDetail(data);
      if (data.environment_revision != null) setExpectedEnvRev(String(data.environment_revision));
      setExpectedStateDigest(data.observation_state_digest ? String(data.observation_state_digest) : "");
    }).catch(reason => {
      if (!sessionChanged(reason)) setEnvError(codeOf(reason));
    }).finally(() => setLoadingEnv(false));
  };

  useEffect(() => {
    setEnvDetail(null);
    if (bindingId) loadEnv(bindingId);
  }, [bindingId, project?.project_id]);

  if (!project) return null;

  const deadlineMs = Date.parse(startBefore);
  const maxDeadlineMs = nowMs + 24 * 3600_000;
  const validTime = Number.isFinite(deadlineMs) && deadlineMs > nowMs && deadlineMs <= maxDeadlineMs;
  const timeMsg = !Number.isFinite(deadlineMs)
    ? "时间格式无效（需 ISO 8601 带时区字符串）"
    : deadlineMs <= nowMs
      ? "执行截止时间必须晚于当前时间"
      : deadlineMs > maxDeadlineMs
        ? "执行截止时间不得超过 24 小时上限"
        : "截止时间窗口有效";

  const obsStatus = String(envDetail?.observation_status ?? "missing");
  const obs = envDetail?.observation as Json | null | undefined;

  const disabledReason = hub.whyCannot("project.manage")
    ?? (!bindingId ? "请先绑定目标环境"
      : !releaseId ? "请先创建 Release"
        : !configId ? "请先创建环境配置修订"
          : !expectedStateDigest.trim() ? "缺少最新目标观察状态摘要 (`expected_state_digest`)"
            : !validTime ? timeMsg : undefined);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason) return;
    setError("");
    setSubmitting(true);
    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/deployment-plans`;
    const outcome = await hub.command(route, {
      release_id: releaseId,
      config_revision_id: configId,
      expected_environment_revision: Number(expectedEnvRev),
      expected_state_digest: expectedStateDigest.trim(),
      start_before: new Date(startBefore).toISOString(),
    });
    setSubmitting(false);
    if (outcome.ok) close();
    else if (outcome.error) setError(outcome.error);
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-create-plan-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" style={{ width: "min(600px, 100%)" }} onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-create-plan-title" className="ch-modal-title">创建固定部署计划</h2>
            <span className="ch-field-hint">基于 Release、配置修订与最新目标观察固定不可变部署计划（批准仍需独立决策）</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div className="ch-field">
            <div className="ch-field-label">
              <span>目标环境绑定 (`binding_id`)</span>
              <button type="button" className="ch-btn ch-btn-sm" disabled={loadingEnv || !bindingId} onClick={() => loadEnv(bindingId)}>
                <IconRefresh size={12} />
                <span>{loadingEnv ? "读取观察中…" : "刷新目标观察"}</span>
              </button>
            </div>
            <select className="ch-select ch-input-mono" value={bindingId} onChange={e => setBindingId(e.target.value)} required>
              {environments.length === 0 && <option value="">当前项目尚未绑定环境</option>}
              {environments.map(env => (
                <option key={env.object_id} value={env.object_id}>
                  {env.target_id ?? shortenId(env.object_id)} ({shortenId(env.object_id, 10, 4)} · r{env.revision})
                </option>
              ))}
            </select>
          </div>

          {envError && <ErrorNotice code={envError} prefix="读取目标观察失败" />}

          {envDetail && (
            <div className="ch-card-subtle">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <StatusBadge value={obsStatus} />
                  <span style={{ fontSize: 12 }}>当前环境修订 r{String(envDetail.environment_revision ?? 0)}</span>
                </div>
                {obs?.observed_at != null && <TimeText value={String(obs.observed_at)} />}
              </div>
              {obsStatus !== "current" && (
                <Callout tone="warn">
                  当前目标观察状态为「{obsStatus}」，服务端生成计划要求 60 秒内的最新已核对观察；若已过期请先等待远端重新上报。
                </Callout>
              )}
              {envDetail.observation_state_digest != null && (
                <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                  <span className="ch-muted">观察状态摘要：</span>
                  <IdChip value={String(envDetail.observation_state_digest)} />
                </div>
              )}
            </div>
          )}

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">目标 Release (`release_id`)</span>
              <select className="ch-select ch-input-mono" value={releaseId} onChange={e => setReleaseId(e.target.value)} required>
                  <option value="">{releases.length ? "请选择目标 Release" : "暂无 Release"}</option>
                {releases.map(rel => (
                  <option key={rel.object_id} value={rel.object_id}>{shortenId(rel.object_id, 16, 6)}</option>
                ))}
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">配置修订 (`config_revision_id`)</span>
              <select className="ch-select ch-input-mono" value={configId} onChange={e => setConfigId(e.target.value)} required>
                {configs.length === 0 && (
                  <option value="">{hasBindingProjection ? "当前环境暂无配置修订" : "暂无配置修订"}</option>
                )}
                {configs.map(cfg => (
                  <option key={cfg.object_id} value={cfg.object_id}>
                    {shortenId(cfg.object_id, 14, 6)} (r{cfg.revision}{cfg.target_id ? ` · ${cfg.target_id}` : ""})
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">预期环境修订 (`expected_environment_revision`)</span>
              <input className="ch-input ch-input-mono" type="number" min={0} value={expectedEnvRev} onChange={e => setExpectedEnvRev(e.target.value)} required />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">预期状态摘要 (`expected_state_digest`)</span>
              <input className="ch-input ch-input-mono" value={expectedStateDigest} onChange={e => setExpectedStateDigest(e.target.value)} required placeholder="sha256:..." />
            </label>
          </div>

          <div className="ch-field">
            <div className="ch-field-label">
              <span>计划执行截止 (`start_before`，≤ 24 小时)</span>
              <div className="ch-preset-row">
                {[1, 4, 12, 23].map(h => (
                  <button
                    key={h}
                    type="button"
                    className="ch-preset-btn"
                    onClick={() => setStartBefore(new Date(Date.now() + h * 3600_000).toISOString())}
                  >
                    +{h} 小时
                  </button>
                ))}
              </div>
            </div>
            <input className="ch-input ch-input-mono" value={startBefore} onChange={e => setStartBefore(e.target.value)} required spellCheck={false} />
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
              <span className={`ch-valid-pill ${validTime ? "ok" : "bad"}`}>
                {validTime && <IconCheck size={12} />}
                <span>{timeMsg}</span>
              </span>
              {Number.isFinite(deadlineMs) && (
                <span className="ch-field-hint ch-mono">
                  本地：{formatLocalTime(startBefore)} · UTC：{formatUtcTime(startBefore)}
                </span>
              )}
            </div>
          </div>

          {error && <ErrorNotice code={error} prefix="创建部署计划失败" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !hub.can("project.manage") || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting ? "正在生成固定计划…" : "创建固定计划"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
