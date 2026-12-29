import { useEffect, useMemo, useState } from "react";
import { shortenId } from "../../lib/format";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  SourceRevisionView,
  SourceVerificationListView,
  SourceVerificationView,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconEye, IconFileCheck, IconRefresh, IconRocket } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { ModalShell } from "../ModalShell";
import { EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";
import { SOURCE_VERIFICATION_MODE_LABELS } from "./workflowMeta";
import "./flow-launcher.css";

export interface SourceVerificationListProps {
  hub: Hub;
  revisions?: readonly SourceRevisionView[];
  filterSourceRevisionId?: string;
  reloadSignal?: number;
  onPromoteToRelease?: (sourceRevisionId: string, acceptanceId?: string | null) => void;
}

function summarizeRecord(item: SourceVerificationView): string {
  const summary = item.summary ?? {};
  if (item.mode === "commands") {
    const total = typeof summary.total_commands === "number" ? summary.total_commands : item.commands.length;
    const passed = typeof summary.passed_commands === "number" ? summary.passed_commands : null;
    const failed = typeof summary.failed_commands === "number" ? summary.failed_commands : null;
    if (passed !== null && failed !== null) {
      return `共 ${total} 条命令：通过 ${passed}，失败 ${failed}`;
    }
    return `共 ${total} 条自定义命令`;
  }
  if (item.mode === "ai_review") {
    const reviewed = typeof summary.files_reviewed === "number" ? summary.files_reviewed : null;
    const modelName = typeof summary.model_name === "string" ? summary.model_name : null;
    const parts = [
      modelName ? `模型 ${modelName}` : null,
      reviewed !== null ? `审查 ${reviewed} 个文件` : null,
      item.prompt ? `关注点：${item.prompt.slice(0, 40)}` : null,
    ].filter(Boolean);
    return parts.join(" · ") || "AI 只读代码审查";
  }
  const passedChecks = Array.isArray(summary.passed_checks) ? summary.passed_checks.length : null;
  const failedChecks = Array.isArray(summary.failed_checks) ? summary.failed_checks.length : null;
  if (passedChecks !== null || failedChecks !== null) {
    return `项目验收：通过 ${passedChecks ?? 0} 项${failedChecks ? `，失败 ${failedChecks} 项` : ""}`;
  }
  return "项目配置验收检查";
}

function isRunningStatus(status: SourceVerificationView["status"]): boolean {
  return status === "queued" || status === "running";
}

export function SourceVerificationList({
  hub,
  revisions = [],
  filterSourceRevisionId,
  reloadSignal = 0,
  onPromoteToRelease,
}: SourceVerificationListProps) {
  const projectId = hub.project?.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read");
  const route = projectId
    ? filterSourceRevisionId
      ? `/api/projects/${encodeURIComponent(projectId)}/source-verifications?source_revision_id=${encodeURIComponent(filterSourceRevisionId)}&limit=20`
      : `/api/projects/${encodeURIComponent(projectId)}/source-verifications?limit=20`
    : undefined;

  const [selectedId, setSelectedId] = useState<string | null>(null);

  const listQuery = useScopedQuery<SourceVerificationListView>({
    hub,
    route,
    enabled: Boolean(route && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0src-ver-list\0${filterSourceRevisionId ?? ""}`,
    deps: [hub.domainRevs.releases, hub.domainRevs.project, reloadSignal],
  });

  const items = listQuery.data?.items ?? [];
  const hasActive = items.some(item => isRunningStatus(item.status));

  // 有排队中或执行中的测试记录时自动轮询状态
  useEffect(() => {
    if (!hasActive || !route || !canRead) return;
    const timer = window.setTimeout(() => {
      listQuery.reload();
    }, 3000);
    return () => window.clearTimeout(timer);
  }, [hasActive, route, canRead, items, listQuery.reload]);

  const revisionMap = useMemo(
    () => new Map(revisions.map(rev => [rev.source_revision_id, rev])),
    [revisions],
  );

  const activeItem = useMemo(
    () => (selectedId ? items.find(item => item.verification_id === selectedId) ?? null : null),
    [items, selectedId],
  );

  if (!projectId) return null;

  return (
    <section className="ch-srcver-section" aria-label="近期独立测试记录">
      <div className="ch-section-head">
        <div className="ch-row ch-gap-xs">
          <IconFileCheck size={14} />
          <h2 className="ch-section-title" style={{ fontSize: 13 }}>
            近期独立测试记录
            {items.length > 0 && <span className="ch-nav-badge">{items.length}</span>}
          </h2>
          {hasActive && <span className="ch-field-hint">有测试正在执行，自动刷新中…</span>}
        </div>
        <button
          type="button"
          className="ch-btn ch-btn-xs"
          disabled={listQuery.loading || listQuery.refreshing}
          onClick={listQuery.reload}
        >
          <IconRefresh size={12} />
          <span>{listQuery.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>

      {listQuery.error && (
        <ErrorNotice
          code={listQuery.error}
          prefix="读取独立测试记录失败"
          action={<button type="button" className="ch-btn ch-btn-xs" onClick={listQuery.reload}>重试</button>}
        />
      )}

      {listQuery.loading && items.length === 0 ? (
        <span className="ch-muted" style={{ fontSize: 12 }}>正在加载独立测试记录…</span>
      ) : items.length === 0 ? (
        <EmptyState
          title="还没有独立测试记录"
          description="选择上方提交与测试方式并点击「开始测试」，结果和报告会实时展示在这里。"
        />
      ) : (
        <div className="ch-srcver-list" role="list" aria-label="独立测试记录列表">
          {items.map(item => {
            const rev = revisionMap.get(item.source_revision_id);
            const commitShort = rev?.commit_sha.slice(0, 7) ?? shortenId(item.source_revision_id, 10, 4);
            return (
              <div key={item.verification_id} className="ch-srcver-row" role="listitem">
                <div className="ch-srcver-row-head">
                  <div className="ch-row ch-row-wrap ch-gap-xs">
                    <span className="ch-flow-badge neutral">
                      {SOURCE_VERIFICATION_MODE_LABELS[item.mode] ?? item.mode}
                    </span>
                    <StatusBadge value={item.status} />
                    <span className="ch-code-inline">{commitShort}</span>
                    {rev?.commit_summary?.subject && (
                      <span className="ch-muted ch-truncate" style={{ maxWidth: 260, fontSize: 12 }}>
                        {rev.commit_summary.subject}
                      </span>
                    )}
                  </div>
                  <div className="ch-btn-group">
                    <button
                      type="button"
                      className="ch-btn ch-btn-xs"
                      onClick={() => setSelectedId(item.verification_id)}
                    >
                      <IconEye size={12} />
                      <span>查看报告</span>
                    </button>
                    {item.status === "succeeded" && onPromoteToRelease && (
                      <button
                        type="button"
                        className="ch-btn ch-btn-xs ch-btn-primary"
                        onClick={() => onPromoteToRelease(item.source_revision_id, item.acceptance_id)}
                      >
                        <IconRocket size={12} />
                        <span>拿这个提交去发布</span>
                      </button>
                    )}
                  </div>
                </div>
                <div className="ch-srcver-row-meta">
                  <span>{summarizeRecord(item)}</span>
                  <span>·</span>
                  <TimeText value={item.created_at} />
                  {item.error_code && (
                    <>
                      <span>·</span>
                      <span style={{ color: "var(--danger-fg)" }}>{item.error_code}</span>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {activeItem && (
        <ModalShell
          open
          size="lg"
          closeOnBackdrop
          onClose={() => setSelectedId(null)}
          title={`${SOURCE_VERIFICATION_MODE_LABELS[activeItem.mode] ?? activeItem.mode} · 测试报告`}
          footer={requestClose => (
            <>
              {activeItem.status === "succeeded" && onPromoteToRelease && (
                <button
                  type="button"
                  className="ch-btn ch-btn-primary"
                  onClick={() => {
                    const revId = activeItem.source_revision_id;
                    const accId = activeItem.acceptance_id;
                    requestClose();
                    onPromoteToRelease(revId, accId);
                  }}
                >
                  <IconRocket size={13} />
                  <span>拿这个提交去发布</span>
                </button>
              )}
              <button type="button" className="ch-btn" onClick={requestClose}>关闭</button>
            </>
          )}
        >
          <div className="ch-form-stack">
            <KeyValueGrid
              items={[
                { label: "测试记录 ID", value: <IdChip value={activeItem.verification_id} /> },
                { label: "状态", value: <StatusBadge value={activeItem.status} /> },
                { label: "测试方式", value: SOURCE_VERIFICATION_MODE_LABELS[activeItem.mode] ?? activeItem.mode },
                { label: "源码版本", value: <IdChip value={activeItem.source_revision_id} /> },
                { label: "发起时间", value: <TimeText value={activeItem.created_at} /> },
                { label: "结束时间", value: <TimeText value={activeItem.finished_at} fallback="进行中" /> },
                ...(activeItem.acceptance_id
                  ? [{ label: "生成验收记录", value: <IdChip value={activeItem.acceptance_id} /> }]
                  : []),
                ...(activeItem.build_operation_id
                  ? [{ label: "关联构建", value: <IdChip value={activeItem.build_operation_id} /> }]
                  : []),
              ]}
            />

            {activeItem.error_code && (
              <ErrorNotice code={activeItem.error_code} prefix="测试未通过" />
            )}

            {activeItem.commands.length > 0 && (
              <div className="ch-stack-xs">
                <span className="ch-field-label">执行的命令</span>
                <pre className="ch-pre">{activeItem.commands.join("\n")}</pre>
              </div>
            )}

            <div className="ch-stack-xs">
              <span className="ch-field-label">测试摘要与完整输出</span>
              {activeItem.output_markdown ? (
                <div className="ch-srcver-report-box">
                  <MarkdownView content={activeItem.output_markdown} />
                </div>
              ) : (
                <span className="ch-muted" style={{ fontSize: 12 }}>
                  {isRunningStatus(activeItem.status)
                    ? "测试仍在执行中，完成后会在这里展示完整报告。"
                    : summarizeRecord(activeItem)}
                </span>
              )}
            </div>
          </div>
        </ModalShell>
      )}
    </section>
  );
}
