import type { AppNavigation } from "../lib/navigation";
import { TASK_STAGE_LABELS } from "../lib/status";
import type { InboxPipelineItem } from "../types";
import {
  describeWorkflowBadges,
  resolvePipelineStepLabels,
  useRegisterFlowRuntime,
} from "./flow-launcher";
import { IconArrowUpRight } from "./Icons";
import { StatusBadge } from "./Primitives";

export function PipelineStrip({
  pipelines,
  nav,
  workerOffline = false,
}: {
  pipelines: InboxPipelineItem[];
  nav: AppNavigation;
  workerOffline?: boolean;
}) {
  useRegisterFlowRuntime(undefined, nav);
  if (pipelines.length === 0) return null;

  return (
    <section className="ch-section" aria-label="进行中的需求">
      <div className="ch-section-head">
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <h2 className="ch-section-title">
            <span>进行中的需求</span>
            <span className="ch-nav-badge">{pipelines.length}</span>
          </h2>
          {workerOffline && (
            <span className="ch-worker-pill">
              <span className="ch-worker-pill-dot" />
              Worker 离线，后台推进暂停等待
            </span>
          )}
        </div>
        <span className="ch-muted" style={{ fontSize: 12 }}>点击卡片查看实时进度</span>
      </div>

      <div className="ch-pipeline-grid">
        {pipelines.map(item => {
          const { labels, stepTotal, stepIndex } = resolvePipelineStepLabels(item);
          const badges = describeWorkflowBadges(item.workflow);

          return (
            <button
              key={item.task_id}
              type="button"
              className="ch-pipeline-card"
              onClick={() => nav.openTask(item.task_id)}
            >
              <div className="ch-pipeline-head">
                <strong className="ch-pipeline-title" title={item.title}>{item.title}</strong>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                  {badges.map(badge => (
                    <span key={badge} className="ch-flow-badge neutral">{badge}</span>
                  ))}
                  <StatusBadge
                    value={item.stage === "preparing_release" ? "preparing" : "running"}
                    domain="task"
                    label={TASK_STAGE_LABELS[item.stage] ?? item.stage}
                  />
                </span>
              </div>

              <div
                className="ch-pipeline-steps"
                style={{ gridTemplateColumns: `repeat(${labels.length}, minmax(0, 1fr))` }}
                aria-label={`进度第 ${stepIndex} 步，共 ${stepTotal} 步`}
              >
                {labels.map((label, idx) => {
                  const stepNo = idx + 1;
                  const state = stepNo < stepIndex ? "done" : stepNo === stepIndex ? "active" : "pending";
                  return (
                    <div key={`${label}-${idx}`} className={`ch-pipeline-step ${state}`}>
                      <span className="ch-pipeline-step-bar" />
                      <span className="ch-pipeline-step-label">{label}</span>
                    </div>
                  );
                })}
              </div>

              <div className="ch-pipeline-foot">
                <span className="ch-muted ch-pipeline-summary-text" title={item.progress_summary}>
                  {item.progress_summary}
                </span>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                  {item.delivery_id && (
                    <span
                      role="button"
                      tabIndex={0}
                      className="ch-pipeline-link"
                      onClick={e => {
                        e.stopPropagation();
                        nav.openDelivery(item.delivery_id!);
                      }}
                      onKeyDown={e => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          e.stopPropagation();
                          nav.openDelivery(item.delivery_id!);
                        }
                      }}
                    >
                      <span>交付进度</span>
                    </span>
                  )}
                  <span className="ch-pipeline-link">
                    <span>查看详情</span>
                    <IconArrowUpRight size={12} />
                  </span>
                </span>
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
