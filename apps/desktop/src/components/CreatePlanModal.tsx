import { useEffect, useMemo, useRef, useState } from "react";
import { shortenId } from "../lib/format";
import type { DeliveryObject, PrepareDeploymentResult, ReleaseListItem, ReleaseListView } from "../types";
import type { Hub } from "../useHub";
import { IconClose, IconRocket } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, Callout, ErrorNotice } from "./Primitives";

export function CreatePlanModal({
  hub,
  objects,
  initialBindingId,
  onPlanned,
  close,
}: {
  hub: Hub;
  objects: DeliveryObject[];
  initialBindingId?: string;
  onPlanned?: (planId: string) => void;
  close: () => void;
}) {
  const project = hub.snapshot?.project;
  const projectId = project?.project_id ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const fallbackReleases = useMemo(
    () => objects.filter(o => o.kind === "release"),
    [objects],
  );

  const [serverReleases, setServerReleases] = useState<ReleaseListItem[] | null>(null);
  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const [releaseId, setReleaseId] = useState(fallbackReleases[0]?.object_id || "");
  const userSelectedRelease = useRef(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [missingResult, setMissingResult] = useState<PrepareDeploymentResult | null>(null);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) return;
    let active = true;
    void hub.query<ReleaseListView>(`/api/projects/${encodeURIComponent(projectId)}/releases`, () => active)
      .then(data => {
        if (!active) return;
        setServerReleases(data.items);
        if (!userSelectedRelease.current && data.items[0]?.object_id) {
          setReleaseId(data.items[0].object_id);
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, [projectId, hub.generation, canRead]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  if (!project) return null;

  const disabledReason = hub.whyCannot("project.manage")
    ?? (!bindingId ? "请先绑定目标环境" : !releaseId ? "当前项目还没有可部署的版本 (Release)" : undefined);

  const handlePrepare = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason) return;
    setError("");
    setMissingResult(null);
    setSubmitting(true);
    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/prepare-deployment`;
    const outcome = await hub.command(route, { release_id: releaseId });
    setSubmitting(false);
    if (outcome.ok && outcome.receipt) {
      const result = outcome.receipt.result as unknown as PrepareDeploymentResult;
      if (result.outcome === "planned") {
        void hub.refreshInbox();
        close();
        if (result.plan_id && onPlanned) onPlanned(result.plan_id);
      } else if (result.outcome === "config_needed") {
        setMissingResult(result);
      } else {
        setError(result.code || "未能生成部署计划");
      }
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-create-plan-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <div className="ch-modal" style={{ width: "min(560px, 100%)" }}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-create-plan-title" className="ch-modal-title">部署指定版本</h2>
            <span className="ch-field-hint">
              选择目标环境和 Release，后台会自动复用兼容配置、获取最新节点状态并提前跑完 L3 预检
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <form id="ch-prepare-deploy-form" className="ch-form-stack" onSubmit={handlePrepare}>
            <label className="ch-field">
              <span className="ch-field-label">目标环境</span>
              <select
                className="ch-select"
                value={bindingId}
                onChange={e => { setBindingId(e.target.value); setMissingResult(null); setError(""); }}
                required
              >
                {environments.length === 0 && <option value="">当前项目尚未绑定环境</option>}
                {environments.map(env => (
                  <option key={env.object_id} value={env.object_id}>
                    {env.target_id ?? shortenId(env.object_id)} ({shortenId(env.object_id, 10, 4)})
                  </option>
                ))}
              </select>
            </label>

            <label className="ch-field">
              <span className="ch-field-label">要部署的版本 (Release)</span>
              <select
                className="ch-select ch-input-mono"
                value={releaseId}
                onChange={e => {
                  userSelectedRelease.current = true;
                  setReleaseId(e.target.value);
                  setMissingResult(null);
                  setError("");
                }}
                required
              >
                {serverReleases ? (
                  <>
                    {serverReleases.length === 0 && <option value="">当前项目暂无 Release</option>}
                    {serverReleases.map(rel => (
                      <option key={rel.object_id} value={rel.object_id}>
                        {shortenId(rel.object_id, 18, 6)}
                        {typeof rel.value.source_commit === "string" ? ` · ${rel.value.source_commit.slice(0, 8)}` : ""}
                        {typeof rel.value.task_id === "string" ? ` · 任务 ${shortenId(rel.value.task_id, 10, 4)}` : ""}
                      </option>
                    ))}
                  </>
                ) : (
                  <>
                    {fallbackReleases.length === 0 && <option value="">当前项目暂无 Release</option>}
                    {fallbackReleases.map(rel => (
                      <option key={rel.object_id} value={rel.object_id}>
                        {shortenId(rel.object_id, 18, 6)}
                      </option>
                    ))}
                  </>
                )}
              </select>
            </label>
          </form>

          {missingResult && (
            <div className="ch-card-subtle">
              <Callout tone="warn" title="该版本新增了必需配置项">
                请补充下方新增参数或密钥引用，原有兼容配置会自动沿用。
              </Callout>
              <MissingConfigForm
                hub={hub}
                projectId={project.project_id}
                bindingId={bindingId}
                releaseId={releaseId}
                missingParameters={missingResult.missing_parameters}
                missingSecretSlots={missingResult.missing_secret_slots}
                availableSecretRefs={missingResult.available_secret_refs}
                disabledReason={hub.whyCannot("project.manage")}
                submitLabel="补充并生成计划"
                onPrepared={result => {
                  if (result.outcome === "planned") {
                    close();
                    if (result.plan_id && onPlanned) onPlanned(result.plan_id);
                  } else if (result.outcome === "config_needed") {
                    setMissingResult(result);
                  }
                }}
              />
            </div>
          )}

          {error && <ErrorNotice code={error} prefix="生成部署计划失败" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          {!missingResult && (
            <ActionButton
              type="submit"
              form="ch-prepare-deploy-form"
              variant="primary"
              disabled={submitting || !!disabledReason}
              disabledReason={disabledReason}
            >
              <IconRocket size={12} />
              <span>{submitting ? "正在生成并预检…" : "生成计划并预检"}</span>
            </ActionButton>
          )}
        </div>
      </div>
    </div>
  );
}
