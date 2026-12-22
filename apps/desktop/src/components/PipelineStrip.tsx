import type { AppNavigation } from "../lib/navigation";
import { TASK_STAGE_LABELS } from "../lib/status";
import type { InboxPipelineItem } from "../types";
import { IconArrowUpRight } from "./Icons";
import { StatusBadge } from "./Primitives";

const STEP_LABELS = ["启动", "开发", "验收", "合入完成", "准备发布"] as const;

export function PipelineStrip({
  pipelines,
  nav,
}: {
  pipelines: InboxPipelineItem[];
  nav: AppNavigation;
}) {
  if (pipelines.length === 0) return null;

  return (
    <section className="ch-section" aria-label="正在后台自动推进的任务">
      <div className="ch-section-head">
        <h2 className="ch-section-title">
          <span>正在自动推进</span>
          <span className="ch-nav-badge">{pipelines.length}</span>
        </h2>
        <span className="ch-muted">由 Hub 后台持续推进，关闭桌面端不会中断</span>
      </div>

      <div className="ch-pipeline-grid">
        {pipelines.map(item => (
          <button
            key={item.task_id}
            type="button"
            className="ch-pipeline-card"
            onClick={() => nav.openTask(item.task_id)}
          >
            <div className="ch-pipeline-head">
              <strong className="ch-pipeline-title">{item.title}</strong>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                <span className="ch-code-tag">{item.collaboration_mode === "multi" ? "多 Agent" : "单开发"}</span>
                <StatusBadge
                  value={item.stage === "preparing_release" ? "preparing" : "running"}
                  label={TASK_STAGE_LABELS[item.stage] ?? item.stage}
                />
              </div>
            </div>

            <div className="ch-pipeline-steps" aria-label={`进度第 ${item.step_index} 步，共 ${STEP_LABELS.length} 步`}>
              {STEP_LABELS.map((label, idx) => {
                const stepNo = idx + 1;
                const state = stepNo < item.step_index ? "done" : stepNo === item.step_index ? "active" : "pending";
                return (
                  <div key={label} className={`ch-pipeline-step ${state}`}>
                    <span className="ch-pipeline-step-bar" />
                    <span className="ch-pipeline-step-label">{label}</span>
                  </div>
                );
              })}
            </div>

            <div className="ch-pipeline-foot">
              <span className="ch-muted">{item.progress_summary}</span>
              <span className="ch-pipeline-link">
                <span>查看进度</span>
                <IconArrowUpRight size={12} />
              </span>
            </div>
          </button>
        ))}
      </div>
    </section>
  );
}
