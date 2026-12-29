import { useState } from "react";
import { codeOf, taskPath } from "../../api";
import type { AppNavigation } from "../../lib/navigation";
import type {
  AcceptWorkItemResultRequest,
  CompleteTaskRequest,
  EnqueueMergeRequest,
  HumanTestSession,
  MergeQueueEntry,
  Task,
  TaskAgentSummary,
  TaskMergeQueueView,
  VerificationSummaryItem,
  WorkItem,
  WorkspaceEditorView,
} from "../../types";
import type { Hub } from "../../useHub";
import type { DeliveryProgressView } from "../DeliveryProgress";
import { useActiveHub } from "../flow-launcher";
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
import { ActionButton, ErrorNotice, StatusBadge, TimeText } from "../Primitives";

export interface TaskInlineCardsProps {
  hub?: Hub;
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
  hub,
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
  const activeHub = useActiveHub(hub);
  const [keepBusy, setKeepBusy] = useState<"complete" | "merge" | null>(null);
  const [keepError, setKeepError] = useState("");
  const [keepNotice, setKeepNotice] = useState("");

  const workItems = agent?.work_items ?? [];
  const handoffItem = workItems.find(
    item => item.handoff_state && item.handoff_state !== "agent_owned",
  );
  const needsHandoffReview = task.input_status === "needs_review" || Boolean(handoffItem);

  const entries: MergeQueueEntry[] = mergeView?.entries ?? [];
  const candidates = mergeView?.candidates ?? [];
  const conflictEntry = entries.find(e => e.state === "conflict");
  const awaitingEntry = entries.find(e => e.state === "awaiting_evidence");
  const hasActiveMergeEntry = entries.some(e => e.state !== "withdrawn");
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

  const isKeepCandidate = task.declaration.workflow?.after_code === "keep_candidate";
  const hasFrozenCandidate = candidates.length > 0
    || task.work_items.some(w => w.required && (w.state === "submitted" || w.state === "accepted") && Boolean(w.submitted_candidate_id));
  const showKeepCandidateCard = Boolean(
    isKeepCandidate
    && !isCompleted
    && task.state !== "cancelled"
    && hasFrozenCandidate
    && !hasActiveMergeEntry,
  );

  const mergeTargetCandidateId = task.latest_composition?.state === "ready"
    ? task.latest_composition.candidate_id
    : (candidates[0]?.candidate_id
      ?? task.work_items.find(w => w.required && w.submitted_candidate_id)?.submitted_candidate_id
      ?? "");

  const keepActionDisabledReason = !activeHub
    ? "正在同步任务控制句柄，请稍候"
    : activeHub.whyCannot("task.command")
      ?? (task.cancellation || task.ordinary_progress_closed ? "当前任务已暂停或取消，暂不可操作" : undefined);

  const fetchLatestTask = async (client: Hub): Promise<Task> => {
    try {
      const queried = await client.query<Task>(taskPath(task.task_id));
      if (queried && typeof queried.version === "number" && Array.isArray(queried.work_items)) {
        return queried;
      }
    } catch {
      // 查询失败时回退到当前已加载的任务状态
    }
    return task;
  };

  const handleCompleteKeepCandidate = async () => {
    if (!activeHub || keepBusy || keepActionDisabledReason) return;
    setKeepBusy("complete");
    setKeepError("");
    setKeepNotice("");
    try {
      const latest = await fetchLatestTask(activeHub);
      let curVersion = latest.version;
      let curControlRev = latest.control_revision;
      let curInputRev = latest.input_validity_revision;

      const toAccept = latest.work_items.filter(item => item.required && item.state === "submitted");
      for (const wi of toAccept) {
        const matchedCand = candidates.find(c => c.binding.work_item_id === wi.work_item_id) ?? candidates[0];
        const candidateId = wi.submitted_candidate_id
          ?? matchedCand?.candidate_id
          ?? latest.latest_composition?.sources.find(s => s.work_item_id === wi.work_item_id)?.candidate_id
          ?? "";
        if (!candidateId) {
          setKeepError("candidate_not_current");
          return;
        }
        const workspaceId = matchedCand?.binding.workspace_id
          ?? workItems.find(w => w.work_item_id === wi.work_item_id)?.workspace_id
          ?? "";
        let inputSetRef = wi.accepted_input_set_ref ?? entries[0]?.source_input_set_ref ?? null;
        if (!inputSetRef && workspaceId) {
          const editorView = await activeHub.postRead<WorkspaceEditorView>(
            `/api/workspaces/${encodeURIComponent(workspaceId)}/editor`,
            {},
          );
          inputSetRef = editorView?.input_set_ref ?? null;
        }
        if (!inputSetRef) {
          setKeepError("workspace_input_not_current");
          return;
        }

        const acceptBody: AcceptWorkItemResultRequest = {
          expected_version: curVersion,
          expected_control_revision: curControlRev,
          expected_input_validity_revision: curInputRev,
          work_item_id: wi.work_item_id,
          expected_work_item_revision: wi.revision,
          expected_candidate_id: candidateId,
          candidate_only: true,
          input_set_ref: inputSetRef,
        };
        const acceptOutcome = await activeHub.command(
          `${taskPath(task.task_id)}/work-items/accept`,
          acceptBody as unknown as Record<string, unknown>,
          "POST",
          { lockKey: `task:${task.task_id}:keep-complete`, suppressErrorToast: true },
        );
        if (!acceptOutcome.ok) {
          setKeepError(acceptOutcome.error ?? "work_item_acceptance_failed");
          return;
        }
        const res = acceptOutcome.receipt?.result;
        curVersion = typeof res?.version === "number" ? res.version : curVersion + 1;
        curControlRev = typeof res?.control_revision === "number" ? res.control_revision : curControlRev;
        curInputRev = typeof res?.input_validity_revision === "number" ? res.input_validity_revision : curInputRev;
      }

      const completeBody: CompleteTaskRequest = {
        expected_version: curVersion,
        expected_control_revision: curControlRev,
        expected_input_validity_revision: curInputRev,
      };
      const completeOutcome = await activeHub.command(
        `${taskPath(task.task_id)}/complete`,
        completeBody as unknown as Record<string, unknown>,
        "POST",
        { lockKey: `task:${task.task_id}:keep-complete`, suppressErrorToast: true },
      );
      if (!completeOutcome.ok) {
        setKeepError(completeOutcome.error ?? "task_completion_failed");
        return;
      }
      setKeepNotice("任务已完成并保留当前候选改动。");
    } catch (reason) {
      setKeepError(codeOf(reason));
    } finally {
      setKeepBusy(null);
    }
  };

  const handleEnqueueMerge = async () => {
    if (!activeHub || keepBusy || keepActionDisabledReason || !mergeTargetCandidateId) return;
    setKeepBusy("merge");
    setKeepError("");
    setKeepNotice("");
    try {
      const latest = await fetchLatestTask(activeHub);
      const body: EnqueueMergeRequest = {
        expected_version: latest.version,
        expected_control_revision: latest.control_revision,
        expected_input_validity_revision: latest.input_validity_revision,
        candidate_id: mergeTargetCandidateId,
      };
      const outcome = await activeHub.command(
        `${taskPath(task.task_id)}/merge-queue`,
        body as unknown as Record<string, unknown>,
        "POST",
        { lockKey: `task:${task.task_id}:enqueue-merge`, suppressErrorToast: true },
      );
      if (!outcome.ok) {
        setKeepError(outcome.error ?? "merge_enqueue_failed");
        return;
      }
      setKeepNotice("已加入合并队列，正在准备合入目标分支。");
    } catch (reason) {
      setKeepError(codeOf(reason));
    } finally {
      setKeepBusy(null);
    }
  };

  if (
    !needsHandoffReview
    && !showKeepCandidateCard
    && !showMergeCard
    && !showVerificationCard
    && !showHumanTestCard
    && !isCompleted
  ) {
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

      {/* 1.5 仅保留改动模式结单操作卡 */}
      {showKeepCandidateCard && (
        <section className="ch-inline-card info" aria-label="改动已准备好">
          <div className="ch-inline-card-head">
            <div className="ch-inline-card-title-row">
              <IconCheckCircle size={16} />
              <h3 className="ch-inline-card-title">改动已准备好（仅保留改动模式）</h3>
              <span className="ch-flow-badge">只留改动</span>
            </div>
            <div className="ch-btn-group">
              <ActionButton
                type="button"
                size="sm"
                variant="primary"
                disabled={Boolean(keepBusy) || Boolean(keepActionDisabledReason)}
                disabledReason={keepActionDisabledReason}
                onClick={() => void handleCompleteKeepCandidate()}
              >
                <span>{keepBusy === "complete" ? "正在完成任务…" : "确认完成任务"}</span>
              </ActionButton>
              <ActionButton
                type="button"
                size="sm"
                disabled={Boolean(keepBusy) || Boolean(keepActionDisabledReason) || !mergeTargetCandidateId}
                disabledReason={keepActionDisabledReason ?? (!mergeTargetCandidateId ? "当前没有可合入的候选版本" : undefined)}
                onClick={() => void handleEnqueueMerge()}
              >
                <IconGitMerge size={13} />
                <span>{keepBusy === "merge" ? "正在加入队列…" : "改为合入主分支"}</span>
              </ActionButton>
            </div>
          </div>
          <p className="ch-inline-card-body">
            当前代码改动已冻结为候选版本，按本次流程设置未自动合入分支。检查满意后可直接确认完成任务，或改为加入合并队列合入主分支。
          </p>
          {keepNotice && <div className="ch-inline-card-meta">{keepNotice}</div>}
          {keepError && <ErrorNotice code={keepError} prefix="操作未完成" />}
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
                {delivery?.release_id
                  ? "任务已完成并生成发布版本"
                  : isKeepCandidate
                    ? "任务已完成（仅保留改动）"
                    : task.declaration.workflow?.mode === "code_only"
                      ? "任务已完成（代码已合入分支）"
                      : "任务已完成"}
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
            {isKeepCandidate
              ? "已按仅保留改动模式生成完成报告，后续不会再派发新步骤。可在完成报告中查看详情或按需发起测试与发布。"
              : "任务已生成只读完成报告，后续不会再派发新步骤。可以查看完整审计摘要、推送远端分支或前往部署上线。"}
          </p>
        </section>
      )}
    </div>
  );
}
