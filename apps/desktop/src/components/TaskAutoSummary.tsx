import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import { codeOf, sessionChanged, taskPath } from "../api";
import { workItemName } from "../lib/format";
import type { AppNavigation, TaskDiffIntent } from "../lib/navigation";
import { TASK_ATTENTION_LABELS, TASK_STAGE_LABELS } from "../lib/status";
import type { AgentDiff, ReleaseListView, Task, VerificationListView, VerificationSummaryItem } from "../types";
import type { Hub } from "../useHub";
import { AgentRunLiveStream } from "./AgentRunLiveStream";
import { CompletionReportView } from "./CompletionReportView";
import { DiffViewer } from "./DiffViewer";
import { IconAlert, IconCode, IconFileCheck, IconPlay } from "./Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

const PIPELINE_STEPS = [
  { key: "start", num: "1", label: "启动" },
  { key: "dev", num: "2", label: "开发" },
  { key: "verify", num: "3", label: "验收" },
  { key: "merge", num: "4", label: "合入完成" },
  { key: "release", num: "5", label: "准备发布" },
] as const;

type StepState = "done" | "active" | "pending" | "warn";

function computeSteps(task: Task): StepState[] {
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const activeStep = (() => {
    switch (stage) {
      case "starting":
      case "planning":
        return 0;
      case "developing":
      case "composing":
        return 1;
      case "verifying":
        return 2;
      case "merging":
      case "completing":
        return 3;
      case "preparing_release":
        return 4;
      case "done":
        return 5;
      default: {
        // Infer furthest reached step when needs_attention
        if (task.state === "completed") return 4;
        if (task.attention?.kind === "human_test") return 3;
        if (task.attention?.kind === "merge_conflict" || task.attention?.kind === "rework_limit") return 2;
        if (task.work_items.some(w => w.state === "submitted" || w.state === "accepted")) return 2;
        return 1;
      }
    }
  })();

  return PIPELINE_STEPS.map((_, idx) => {
    if (stage === "done" && task.state === "completed") return "done";
    if (stage === "needs_attention") {
      if (idx < activeStep) return "done";
      if (idx === activeStep) return "warn";
      return "pending";
    }
    if (idx < activeStep) return "done";
    if (idx === activeStep) return "active";
    return "pending";
  });
}

export function TaskAutoSummary({
  hub,
  task,
  agent,
  diffIntent,
  nav,
  onOpenDrawer,
  onResume,
}: {
  hub: Hub;
  task: Task;
  agent: AgentSummary | undefined;
  diffIntent?: TaskDiffIntent | null;
  nav: AppNavigation;
  onOpenDrawer: (section: "agent" | "verification" | "human_test" | "advanced") => void;
  onResume: () => void;
}) {
  const [reports, setReports] = useState<VerificationSummaryItem[]>([]);
  const [releaseState, setReleaseState] = useState<{ taskId: string; hasRelease: boolean }>({
    taskId: "",
    hasRelease: false,
  });
  const [diffItemId, setDiffItemId] = useState("");
  const [diff, setDiff] = useState<AgentDiff | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState("");
  const diffSectionRef = useRef<HTMLElement | null>(null);
  const handledDiffNonce = useRef<number>(0);

  const canReadResource = !!hub.snapshot?.available_actions.includes("resource.read");
  const canRead = canReadResource && !!hub.snapshot?.available_actions.includes("operation.query");
  const taskHasRelease = releaseState.taskId === task.task_id && releaseState.hasRelease;

  useEffect(() => {
    setReports([]);
    if (!canRead || !hub.generation || task.state === "draft") return;
    let active = true;
    void hub.query<VerificationListView>(`${taskPath(task.task_id)}/verifications`, () => active)
      .then(data => { if (active) setReports(data.items); })
      .catch(() => {});
    return () => { active = false; };
  }, [task.task_id, task.version, hub.generation, canRead]);

  useEffect(() => {
    if (task.state !== "completed" || !canReadResource || !hub.generation) {
      setReleaseState({ taskId: task.task_id, hasRelease: false });
      return;
    }
    let active = true;
    void hub.query<ReleaseListView>(
      `/api/projects/${encodeURIComponent(task.project_id)}/releases`,
      () => active,
    )
      .then(data => {
        if (active) {
          setReleaseState({
            taskId: task.task_id,
            hasRelease: data.items.some(rel => rel.value.task_id === task.task_id),
          });
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, [task.project_id, task.task_id, task.state, hub.generation, hub.snapshot?.captured_at, canReadResource]);

  const materializedItems = useMemo(() => {
    return (agent?.work_items ?? []).filter(item => !!item.materialization_operation_id);
  }, [agent]);

  useEffect(() => {
    setDiff(null);
    setDiffError("");
    setDiffItemId("");
  }, [task.task_id]);

  useEffect(() => {
    if (materializedItems.length === 0) return;
    if (!diffItemId || !materializedItems.some(item => item.work_item_id === diffItemId)) {
      setDiffItemId(materializedItems[0].work_item_id);
    }
  }, [materializedItems, diffItemId]);

  const loadDiff = useCallback((workItemId: string) => {
    if (!workItemId || !canRead) return;
    setDiffItemId(workItemId);
    setDiff(null);
    setDiffLoading(true);
    setDiffError("");
    void hub.query<AgentDiff>(`${taskPath(task.task_id)}/agent-diff/${encodeURIComponent(workItemId)}`)
      .then(data => setDiff(data))
      .catch(reason => { if (!sessionChanged(reason)) setDiffError(codeOf(reason)); })
      .finally(() => setDiffLoading(false));
  }, [canRead, hub, task.task_id]);

  useEffect(() => {
    if (!diffIntent || diffIntent.taskId !== task.task_id || !canRead) return;
    if (handledDiffNonce.current === diffIntent.nonce) return;
    const integration = task.work_items.find(item => item.assignment?.key === "integration");
    const targetItem = materializedItems.find(item => item.work_item_id === integration?.work_item_id)
      ?? materializedItems[0];
    if (!targetItem) return;
    handledDiffNonce.current = diffIntent.nonce;
    loadDiff(targetItem.work_item_id);
    diffSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [diffIntent, task.task_id, task.work_items, canRead, materializedItems, loadDiff]);

  const stepStates = computeSteps(task);
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const requiredItems = task.work_items.filter(item => item.required && !item.assignment?.transferred_to);
  const doneItems = requiredItems.filter(item => item.state === "submitted" || item.state === "accepted").length;
  const latestReport = reports[0];

  const activeRun = useMemo(() => {
    if (!agent) return null;
    for (const session of agent.sessions) {
      const live = session.runs.find(r => r.state === "running" || r.state === "queued");
      if (live) return { session, run: live };
    }
    return null;
  }, [agent]);

  const latestSummaries = useMemo(() => {
    if (!agent) return [];
    const lines: { label: string; text: string; createdAt: string }[] = [];
    for (const session of agent.sessions) {
      const run = session.runs[0];
      if (!run?.handoff_summary) continue;
      const work = task.work_items.find(w => w.work_item_id === session.work_item_id);
      const label = session.policy?.role === "coordinator"
        ? "协调拆分"
        : work?.assignment ? workItemName(work.assignment.key) : "开发进展";
      lines.push({ label, text: run.handoff_summary, createdAt: run.created_at });
    }
    return lines.sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt)).slice(0, 3);
  }, [agent, task.work_items]);

  const costText = (() => {
    const cap = `${task.declaration.budget.amount} ${task.declaration.budget.currency}`;
    if (!agent) return `上限 ${cap}`;
    const used = agent.budget.known_calculated_cost ?? "0";
    return `${used} / ${cap}`;
  })();

  const attention = task.attention;
  const resumeDisabledReason = hub.whyCannot("task.command")
    ?? (task.state === "paused" && task.input_status !== "valid"
      ? "请先在工作区确认人工交还的输入，再恢复任务" : undefined);

  return (
    <>
      <section className="ch-auto-progress-bar" aria-label="自动交付进度">
        <div className="ch-workflow-steps">
          {PIPELINE_STEPS.map((step, idx) => (
            <span key={step.key} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <span className={`ch-step-pill ${stepStates[idx]}`}>
                <span className="ch-step-pill-num">{step.num}</span>
                <span>{step.label}</span>
              </span>
              {idx < PIPELINE_STEPS.length - 1 && <span className="ch-step-sep" aria-hidden="true">→</span>}
            </span>
          ))}
        </div>
        <span className="ch-muted" style={{ fontSize: 12 }}>
          当前阶段：<strong>{TASK_STAGE_LABELS[stage] ?? stage}</strong>
        </span>
      </section>

      {attention && (
        <Callout
          tone={attention.kind === "failed" ? "danger" : "warn"}
          title={`${TASK_ATTENTION_LABELS[attention.kind] ?? "已暂停自动推进"}`}
          action={
            <div className="ch-btn-group">
              {attention.kind === "paused" && (
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!!resumeDisabledReason}
                  disabledReason={resumeDisabledReason}
                  onClick={onResume}
                >
                  <IconPlay size={11} />
                  <span>恢复继续</span>
                </ActionButton>
              )}
              {attention.kind === "human_test" ? (
                <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onOpenDrawer("human_test")}>
                  进入人工测试
                </button>
              ) : attention.kind === "operation_unknown" ? (
                <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.goPage("operations")}>
                  前往操作核对
                </button>
              ) : (
                <button type="button" className="ch-btn ch-btn-sm" onClick={() => onOpenDrawer("agent")}>
                  查看并介入处理
                </button>
              )}
            </div>
          }
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div>{attention.summary}</div>
            <div style={{ opacity: 0.9 }}>建议下一步：{attention.next_action}</div>
          </div>
        </Callout>
      )}

      <div className="ch-goal-box">{task.declaration.goal}</div>

      <div className="ch-stat-strip">
        <div className="ch-stat-tile">
          <span className="ch-stat-label">费用 / 预算</span>
          <span className="ch-stat-value ch-mono">{costText}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">开发进度</span>
          <span className="ch-stat-value">
            {requiredItems.length > 0 ? `${doneItems} / ${requiredItems.length} 项已完成` : "初始化中"}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">正式验收</span>
          <span className="ch-stat-value">
            {latestReport ? (
              latestReport.result === "passed"
                ? <span style={{ color: "var(--success-fg)" }}>通过 {latestReport.passed_count} 项</span>
                : <span style={{ color: "var(--danger-fg)" }}>未通过 {latestReport.failed_count} 项</span>
            ) : "等待进入验收"}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">发布准备</span>
          <span className="ch-stat-value">
            {task.state === "completed"
              ? stage === "preparing_release"
                ? "正在打包 Release"
                : stage === "needs_attention"
                  ? "发布打包待处理"
                  : taskHasRelease
                    ? "已完成，可前往上线"
                    : "未生成 Release"
              : "验收合入后自动打包"}
          </span>
        </div>
      </div>

      {activeRun && (
        <section className="ch-card">
          <div className="ch-section-head">
            <h3 className="ch-section-title">实时执行输出</h3>
            <StatusBadge value={activeRun.run.state} label={activeRun.run.state === "running" ? "正在执行" : "排队中"} />
          </div>
          <AgentRunLiveStream
            generation={hub.generation}
            taskId={task.task_id}
            runId={activeRun.run.run_id}
            runState={activeRun.run.state}
            nav={nav}
            onTerminal={() => { void hub.refresh(); }}
          />
        </section>
      )}

      {latestSummaries.length > 0 && (
        <section className="ch-card">
          <div className="ch-section-head">
            <h3 className="ch-section-title">最新进展摘要</h3>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onOpenDrawer("agent")}>
              查看全部会话记录
            </button>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {latestSummaries.map((entry, idx) => (
              <div className="ch-card-subtle" key={`${entry.label}-${idx}`}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <strong>{entry.label}</strong>
                  <TimeText value={entry.createdAt} />
                </div>
                <div style={{ fontSize: 13, lineHeight: 1.55 }}>{entry.text}</div>
              </div>
            ))}
          </div>
        </section>
      )}

      {materializedItems.length > 0 && (
        <section ref={diffSectionRef} className="ch-card">
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <h3 className="ch-section-title">
              <IconCode size={15} />
              <span>代码改动 Diff</span>
            </h3>
            <div className="ch-btn-group">
              {materializedItems.length > 1 && (
                <select
                  className="ch-select ch-input-sm"
                  disabled={diffLoading}
                  value={diffItemId}
                  onChange={e => loadDiff(e.target.value)}
                >
                  {materializedItems.map(item => {
                    const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
                    const label = work?.assignment ? workItemName(work.assignment.key) : "开发工作区";
                    return <option key={item.work_item_id} value={item.work_item_id}>{label}</option>;
                  })}
                </select>
              )}
              <ActionButton
                size="sm"
                disabled={diffLoading || !diffItemId}
                onClick={() => loadDiff(diffItemId || materializedItems[0].work_item_id)}
              >
                {diffLoading ? "读取改动中…" : diff ? "刷新改动 Diff" : "查看代码改动 Diff"}
              </ActionButton>
            </div>
          </div>
          {diffError && <ErrorNotice code={diffError} prefix="读取代码改动失败" />}
          {diff ? (
            <DiffViewer diff={diff} onClose={() => setDiff(null)} />
          ) : !diffLoading && !diffError && (
            <span className="ch-muted">点击右侧按钮即可查看当前工作区的代码变更。</span>
          )}
        </section>
      )}

      {diffIntent?.taskId === task.task_id && agent && materializedItems.length === 0 && (
        <Callout tone="warn">该任务没有可查看差异的工作区。</Callout>
      )}

      {latestReport && (
        <section className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <IconFileCheck size={15} />
              <h3 className="ch-section-title">最近一次正式验收</h3>
              <StatusBadge
                value={latestReport.result}
                label={latestReport.result === "passed" ? `通过 ${latestReport.passed_count} 项` : `失败 ${latestReport.failed_count} 项`}
              />
            </div>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onOpenDrawer("verification")}>
              查看完整报告
            </button>
          </div>
          <div className="ch-inbox-meta-row">
            <span>验收时间 <TimeText value={latestReport.observed_at} /></span>
            <span>适用状态：{latestReport.usable ? "有效" : "待更新"}</span>
            {reports.length > 1 && <span>共 {reports.length} 份历史报告</span>}
          </div>
        </section>
      )}

      {task.completion_report_id && (
        <CompletionReportView
          hub={hub}
          taskId={task.task_id}
          reportId={task.completion_report_id}
          nav={nav}
        />
      )}

      {task.state === "completed" && stage === "done" && (
        <Callout
          tone="success"
          title={taskHasRelease ? "研发任务已自动完成" : "研发任务已完成"}
          action={taskHasRelease ? (
            <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.goPage("deploy")}>
              前往发布与环境
            </button>
          ) : undefined}
        >
          {taskHasRelease
            ? "代码已合入主线并完成发布打包，可在「待办总览」或「发布与环境」核对预检结果并批准上线。"
            : "研发任务已完成。"}
        </Callout>
      )}

      {!attention && task.blockers.length > 0 && task.state !== "completed" && (
        <div className="ch-muted" style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
          <IconAlert size={13} />
          <span>后台自动推进中，仍有 {task.blockers.length} 项待自动完成的步骤（可在下方「执行明细与人工干预」查看细节）。</span>
        </div>
      )}
    </>
  );
}
