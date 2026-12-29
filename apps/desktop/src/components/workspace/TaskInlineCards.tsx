import type { DeliveryProgressView } from "../DeliveryProgress";
import {
  IconAlert,
  IconArrowUpRight,
  IconCheckCircle,
  IconEye,
  IconFileCheck,
  IconFolder,
  IconGitMerge,
  IconRocket,
} from "../Icons";
import { StatusBadge, TimeText } from "../Primitives";
import type { AppNavigation } from "../../lib/navigation";
import type {
  HumanTestSession,
  MergeQueueEntry,
  Task,
  TaskAgentSummary,
  TaskMergeQueueView,
  VerificationSummaryItem,
  WorkItem,
} from "../../types";

export interface TaskInlineCardsProps {
  task: Task;
  agent?: TaskAgentSummary | null;
  reports: readonly VerificationSummaryItem[];
  humanTests: readonly HumanTestSession[];
  mergeView: TaskMergeQueueView | null;
  acceptableWorkItems: readonly WorkItem[];
  delivery?: DeliveryProgressView | null;
  nav: AppNavigation;
  onOpenTakeover: () => void;
  onOpenVerification: (reportId?: string) => void;
  onOpenHumanTest: () => void;
  onOpenCompletionReport: () => void;
  onAcceptWorkItem: (workItem: WorkItem) => void;
}

export function TaskInlineCards({
  task,
  agent,
  reports,
  humanTests,
  mergeView,
  acceptableWorkItems,
  delivery,
  nav,
  onOpenTakeover,
  onOpenVerification,
  onOpenHumanTest,
  onOpenCompletionReport,
  onAcceptWorkItem,
}: TaskInlineCardsProps) {
  const workItems = agent?.work_items ?? [];
  const handoffItem = workItems.find(
    item => item.handoff_state && item.handoff_state !== "agent_owned",
  );
  const needsHandoffReview = task.input_status === "needs_review" || Boolean(handoffItem);

  const entries: MergeQueueEntry[] = mergeView?.entries ?? [];
  const conflictEntry = entries.find(e => e.state === "conflict");
  const awaitingEntry = entries.find(e => e.state === "awaiting_evidence");
  const showMergeCard = Boolean(conflictEntry || awaitingEntry || acceptableWorkItems.length > 0);

  const latestReport = reports[0] ?? null;
  const isCompleted = task.state === "completed" || Boolean(task.completion_report_id);
  const showVerificationCard = Boolean(
    latestReport && (!isCompleted || latestReport.result !== "passed" || !latestReport.usable),
  );

  const latestHumanTest = humanTests[0] ?? null;
  const activeHumanTest = humanTests.find(s =>
    s.state === "preparing" || s.state === "awaiting_human" || s.state === "testing",
  );
  const needsHumanTest = task.attention?.kind === "human_test" || Boolean(activeHumanTest);
  const showHumanTestCard = needsHumanTest || Boolean(latestHumanTest && !isCompleted);

  if (!needsHandoffReview && !showMergeCard && !showVerificationCard && !showHumanTestCard && !isCompleted) {
    return null;
  }

  return (
    <div className="ch-inline-cards-stack" aria-label="任务状态与快捷操作">
      {/* 1. 工作区人工接管 / 交还待确认卡 */}
      {needsHandoffReview && (
        <section className="ch-inline-card warn">
          <div className="ch-inline-card-head">
            <div className="ch-inline-card-title-row">
              <IconFolder size={16} />
              <h3 className="ch-inline-card-title">
                {handoffItem?.handoff_state === "human_owned"
                  ? "工作区已由人工接管"
                  : handoffItem?.handoff_state === "return_pending"
                    ? "工作区正在交还给 Agent"
                    : task.input_status === "needs_review"
                      ? "人工交还的改动待确认"
                      : "工作区接管处理中"}
              </h3>
              <StatusBadge value={handoffItem?.handoff_state ?? task.input_status} />
            </div>
            <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={onOpenTakeover}>
              <span>{task.input_status === "needs_review" ? "查看并确认交还改动" : "打开工作区接管"}</span>
            </button>
          </div>
          <p className="ch-inline-card-body">
            {handoffItem?.handoff_state === "human_owned"
              ? "当前工作区处于人工编辑状态，Agent 暂停写入。完成修改并交还工作区后即可继续对话推进。"
              : task.input_status === "needs_review"
                ? "请核对人工接管期间的文件变更并确认输入，确认后 Agent 将基于最新代码继续推进。"
                : "正在同步工作区交接状态，可点右侧按钮查看实时进度。"}
          </p>
        </section>
      )}

      {/* 2. 合并队列待审 / 冲突 / 待接受工作项卡 */}
      {showMergeCard && (
        <section className={`ch-inline-card ${conflictEntry ? "danger" : "warn"}`}>
          <div className="ch-inline-card-head">
            <div className="ch-inline-card-title-row">
              {conflictEntry ? <IconAlert size={16} /> : <IconGitMerge size={16} />}
              <h3 className="ch-inline-card-title">
                {conflictEntry
                  ? "合并队列存在冲突"
                  : awaitingEntry
                    ? "合并队列等待审查与证据确认"
                    : "候选已合入，待确认接受工作项"}
              </h3>
              <StatusBadge
                value={conflictEntry?.state ?? awaitingEntry?.state ?? "merged"}
                domain="review"
              />
            </div>
            <div className="ch-btn-group">
              {acceptableWorkItems[0] && (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-primary"
                  onClick={() => onAcceptWorkItem(acceptableWorkItems[0])}
                >
                  <span>接受工作项结果</span>
                </button>
              )}
              <button
                type="button"
                className={`ch-btn ch-btn-sm${acceptableWorkItems.length === 0 ? " ch-btn-primary" : ""}`}
                onClick={() => nav.openMergeQueue(conflictEntry?.entry_id ?? awaitingEntry?.entry_id, task.task_id)}
              >
                <span>{conflictEntry ? "前往处理冲突" : "查看合并队列"}</span>
                <IconArrowUpRight size={14} />
              </button>
            </div>
          </div>
          <p className="ch-inline-card-body">
            {conflictEntry
              ? "候选分支与目标分支发生冲突，请前往合并队列查看冲突详情并安排重做或合并。"
              : awaitingEntry
                ? "代码候选已进入合并队列，完成审查或确认必需证据后即可自动合入目标分支。"
                : `有 ${acceptableWorkItems.length} 项工作项已完成合入，确认接受后可推进任务收尾。`}
          </p>
        </section>
      )}

      {/* 3. 正式验收报告卡 */}
      {showVerificationCard && latestReport && (
        <section className={`ch-inline-card ${latestReport.result === "passed" ? "success" : "danger"}`}>
          <div className="ch-inline-card-head">
            <div className="ch-inline-card-title-row">
              <IconFileCheck size={16} />
              <h3 className="ch-inline-card-title">正式验收报告</h3>
              <StatusBadge
                value={latestReport.result}
                label={latestReport.result === "passed"
                  ? `通过 ${latestReport.passed_count} 项`
                  : `失败 ${latestReport.failed_count} 项`}
              />
              {!latestReport.usable && <StatusBadge value="needs_review" label="需重新验收" />}
            </div>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => onOpenVerification(latestReport.report_id)}
            >
              <span>查看验收报告</span>
            </button>
          </div>
          <div className="ch-inline-card-meta">
            <span>验收时间：<TimeText value={latestReport.observed_at} /></span>
            <span>·</span>
            <span>共 {reports.length} 份报告</span>
            {latestReport.usable && <span>· 当前报告适用于任务最新输入</span>}
          </div>
        </section>
      )}

      {/* 4. 待人工测试 / 人工测试结果卡 */}
      {showHumanTestCard && (() => {
        const conclusionKind = latestHumanTest?.conclusion?.conclusion ?? null;
        return (
          <section
            className={`ch-inline-card ${
              conclusionKind === "passed"
                ? "success"
                : needsHumanTest
                  ? "warn"
                  : "info"
            }`}
          >
            <div className="ch-inline-card-head">
              <div className="ch-inline-card-title-row">
                <IconEye size={16} />
                <h3 className="ch-inline-card-title">
                  {activeHumanTest
                    ? "人工测试进行中"
                    : conclusionKind === "passed"
                      ? "人工测试已通过"
                      : conclusionKind === "skipped"
                        ? "人工测试已按策略跳过"
                        : "等待人工测试"}
                </h3>
                <StatusBadge
                  value={conclusionKind ?? activeHumanTest?.state ?? "awaiting_human"}
                />
              </div>
              <button
                type="button"
                className={`ch-btn ch-btn-sm${needsHumanTest ? " ch-btn-primary" : ""}`}
                onClick={onOpenHumanTest}
              >
                <span>
                  {activeHumanTest
                    ? "打开隔离预览 / 提交结论"
                    : needsHumanTest
                      ? "开始人工测试"
                      : "查看人测记录"}
                </span>
              </button>
            </div>
            <p className="ch-inline-card-body">
              {activeHumanTest
                ? "测试预览环境已准备或准备中，请测试人员体验后提交通过或需修改结论。"
                : conclusionKind === "passed"
                  ? `已由 ${latestHumanTest?.concluded_by_display_name || "测试人员"} 确认通过。`
                  : conclusionKind === "skipped"
                    ? "已按项目策略记录跳过结论。"
                    : "当前任务策略要求人工测试，请指定测试人员启动预览并提交结论。"}
            </p>
            {activeHumanTest?.expires_at && (
              <div className="ch-inline-card-meta">
                <span>本轮有效期：<TimeText value={activeHumanTest.expires_at} mode="countdown" /></span>
              </div>
            )}
          </section>
        );
      })()}

      {/* 5. 只读完成报告卡 */}
      {isCompleted && (
        <section className="ch-inline-card success">
          <div className="ch-inline-card-head">
            <div className="ch-inline-card-title-row">
              <IconCheckCircle size={16} />
              <h3 className="ch-inline-card-title">
                {delivery?.release_id ? "任务已完成并生成发布版本" : "任务已完成"}
              </h3>
              <StatusBadge value="completed" domain="task" label="只读完成报告" />
            </div>
            <div className="ch-btn-group">
              <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenCompletionReport}>
                <span>查看完成报告</span>
              </button>
              {delivery?.release_id ? (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-primary"
                  onClick={() => nav.openDeploy()}
                >
                  <IconRocket size={14} />
                  <span>去发布上线</span>
                </button>
              ) : task.delivery_id ? (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-primary"
                  onClick={() => nav.openDelivery(task.delivery_id!)}
                >
                  <span>查看交付进度</span>
                  <IconArrowUpRight size={14} />
                </button>
              ) : null}
            </div>
          </div>
          <p className="ch-inline-card-body">
            任务已生成只读完成报告，后续不会再派发新步骤。可以查看完整审计摘要、推送远端分支或前往部署上线。
          </p>
        </section>
      )}
    </div>
  );
}
