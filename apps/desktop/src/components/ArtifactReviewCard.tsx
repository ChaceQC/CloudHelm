import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type { HumanTestSession, MergeQueueEntry, MergeQueueView, Task, VerificationView } from "../types";
import type { Hub } from "../useHub";
import { IconCheck, IconCode, IconEye, IconRefresh } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export function ArtifactReviewCard({
  hub,
  task,
  session,
  nav,
}: {
  hub: Hub;
  task: Task;
  session: HumanTestSession;
  nav: AppNavigation;
}) {
  const canReadReport = !!hub.snapshot?.available_actions.includes("operation.query");
  const canReadResource = !!hub.snapshot?.available_actions.includes("resource.read");
  const canOpenDiff = canReadReport && canReadResource;
  const route = taskPath(task.task_id);
  const reportId = session.verification_report_id;
  const buildOpId = session.build_operation_id ?? null;
  const targetKey = `${route}:${reportId ?? ""}:${buildOpId ?? ""}:${session.candidate_id}`;

  const [view, setView] = useState<VerificationView>();
  const [merge, setMerge] = useState<MergeQueueView | null>();
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [reportError, setReportError] = useState("");
  const [mergeError, setMergeError] = useState("");
  const lastTargetKeyRef = useRef(targetKey);

  useEffect(() => {
    if (lastTargetKeyRef.current !== targetKey) {
      lastTargetKeyRef.current = targetKey;
      setView(undefined);
      setMerge(undefined);
    }
    setReportError("");
    setMergeError("");
    if (hub.connection !== "live") {
      setLoading(false);
      return;
    }
    let current = true;
    setLoading(true);
    const tasks: Promise<unknown>[] = [];

    if (canReadReport && reportId) {
      tasks.push(
        hub.query<VerificationView>(`${route}/verifications/${encodeURIComponent(reportId)}`, () => current)
          .then(
            next => { if (current) setView(next); },
            reason => { if (current && !sessionChanged(reason)) setReportError(codeOf(reason)); },
          ),
      );
    } else {
      setView(undefined);
    }

    // 核验的是本轮报告或构建对应的合入结果，当前工作区可能已经在返工。
    tasks.push(
      hub.query<{ entries: MergeQueueEntry[] }>(`${route}/merge-queue`, () => current)
        .then(({ entries }) => {
          const entry = entries.find(item => item.state === "merged" && (
            reportId ? item.verification_report_id === reportId
              : buildOpId ? item.build_operation_id === buildOpId
                : item.candidate.candidate_id === session.candidate_id
          ));
          return entry ? hub.query<MergeQueueView>(`/api/merge-queue/${encodeURIComponent(entry.entry_id)}`, () => current) : null;
        })
        .then(
          next => { if (current) setMerge(next); },
          reason => { if (current && !sessionChanged(reason)) setMergeError(codeOf(reason)); },
        ),
    );

    void Promise.all(tasks).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [route, reportId, buildOpId, session.candidate_id, targetKey, hub.connection, hub.generation, canReadReport, refresh]);

  const attempt = merge?.attempt;
  const artifacts = session.artifact_refs;
  const checks = session.passed_check_ids;

  const resolveDiffWorkItemId = (path: string): string | undefined => {
    if (merge?.composition) {
      const ownerKey = merge.composition.file_owners[path];
      const ownerSource = ownerKey
        ? merge.composition.sources.find(s => s.key === ownerKey)
        : undefined;
      if (ownerSource?.work_item_id) return ownerSource.work_item_id;
    }
    return merge?.entry.candidate.binding.work_item_id
      ?? task.work_items.find(w => w.assignment?.key === "integration")?.work_item_id
      ?? task.work_items[0]?.work_item_id;
  };

  const openFileDiff = (path: string) => {
    const workItemId = resolveDiffWorkItemId(path);
    if (!canOpenDiff || !workItemId) return;
    nav.openDrawer({
      kind: "diff",
      taskId: task.task_id,
      workItemId,
      title: `代码改动 · ${path}`,
    });
  };

  return (
    <div className="ch-card">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h4 className="ch-section-title">产物与验证核验</h4>
          <span className="ch-muted">该项目无在线预览，请核对验证结果、构建产物和代码变更后直接提交结论。</span>
        </div>
        <div className="ch-btn-group">
          <ActionButton size="sm" disabled={hub.connection !== "live" || loading} onClick={() => setRefresh(n => n + 1)}>
            <IconRefresh size={12} />
            <span>{loading ? "刷新中…" : "刷新核验信息"}</span>
          </ActionButton>
          {canReadReport && reportId && (
            <ActionButton size="sm" onClick={() => nav.openVerification(task.task_id, reportId)}>
              <IconEye size={12} />
              <span>查看完整报告</span>
            </ActionButton>
          )}
          {!reportId && buildOpId && (
            <ActionButton
              size="sm"
              onClick={() => nav.openOperation({
                kind: "build",
                ownerId: task.task_id,
                operationId: buildOpId,
                autoQuery: true,
              })}
            >
              <IconEye size={12} />
              <span>查看构建记录</span>
            </ActionButton>
          )}
          {merge && <ActionButton size="sm" onClick={() => nav.openMergeQueue(merge.entry.entry_id, task.task_id)}>
            <IconCode size={12} />
            <span>查看本次合入</span>
          </ActionButton>}
        </div>
      </div>

      <div className="ch-checklist">
        <div className="ch-check-row">
          <span className="ch-muted">候选版本</span>
          <IdChip value={session.candidate_id} />
        </div>
        <div className="ch-check-row">
          <span className="ch-muted">Git 提交</span>
          <div className="ch-btn-group">
            {attempt && <><IdChip label="合入前" value={attempt.base_commit} /> → </>}
            <IdChip label="合入后" value={attempt?.snapshot?.candidate_commit ?? view?.report.source_ref.revision ?? session.candidate_ref.revision} />
          </div>
        </div>
        {reportId ? (
          <div className="ch-check-row">
            <span className="ch-muted">自动验证报告</span>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end", alignItems: "center" }}>
              <IdChip value={reportId} />
              {view && <StatusBadge value={view.report.evidence.result} />}
              {view && <StatusBadge value={view.applicability} />}
            </div>
          </div>
        ) : buildOpId ? (
          <div className="ch-check-row">
            <span className="ch-muted">构建记录（无自动验收）</span>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end", alignItems: "center" }}>
              <IdChip
                value={buildOpId}
                onClick={() => nav.openOperation({
                  kind: "build",
                  ownerId: task.task_id,
                  operationId: buildOpId,
                  autoQuery: true,
                })}
              />
              {session.build_evidence_ref && <IdChip value={session.build_evidence_ref.object_id} label="构建证据" />}
            </div>
          </div>
        ) : null}
        {view && (
          <div className="ch-check-row">
            <span className="ch-muted">验证时间</span>
            <TimeText value={view.report.evidence.observed_at} />
          </div>
        )}
      </div>

      {reportError && <ErrorNotice code={reportError} prefix="读取完整验证报告失败" />}
      {mergeError && <ErrorNotice code={mergeError} prefix="读取代码变更失败" />}

      {!mergeError && (
        attempt ? (
          <div className="ch-field">
            <span className="ch-field-label">
              相对目标分支改动了 {attempt.changed_paths.length} 个文件
              {canOpenDiff && attempt.changed_paths.length > 0 && "（点击文件路径查看 Diff）"}
            </span>
            {attempt.changed_paths.length === 0 ? (
              <div className="ch-card-subtle">
                <span className="ch-muted">本次合入没有改动文件。</span>
              </div>
            ) : (
              <div
                className="ch-card-subtle"
                style={{ maxHeight: 180, overflow: "auto", gap: 4, padding: "8px 12px" }}
              >
                {attempt.changed_paths.map(path => {
                  const targetWorkItemId = resolveDiffWorkItemId(path);
                  return canOpenDiff && targetWorkItemId ? (
                    <button
                      key={path}
                      type="button"
                      className="ch-id-chip-jump ch-mono"
                      style={{
                        justifyContent: "flex-start",
                        textAlign: "left",
                        fontSize: 12,
                        overflowWrap: "anywhere",
                        width: "fit-content",
                      }}
                      title="打开代码 Diff 抽屉"
                      onClick={() => openFileDiff(path)}
                    >
                      <IconCode size={12} style={{ flexShrink: 0 }} />
                      <span>{path}</span>
                    </button>
                  ) : (
                    <div key={path} className="ch-mono" style={{ fontSize: 12, overflowWrap: "anywhere" }}>
                      {path}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        ) : (
          <span className="ch-muted">
            {merge === undefined && hub.connection === "live"
              ? "正在读取合入记录…" : "未查到本轮对应的合入记录。"}
          </span>
        )
      )}

      {checks.length > 0 && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span className="ch-muted" style={{ fontSize: 12 }}>本轮自动检查通过 {checks.length} 项</span>
          {checks.map(id => (
            <span
              key={id}
              className="ch-status success"
              style={{ fontFamily: "var(--font-mono)" }}
            >
              <IconCheck size={11} />
              <span>{id}</span>
            </span>
          ))}
        </div>
      )}

      <div className="ch-field">
        <span className="ch-field-label">构建产物清单（{artifacts.length}）</span>
        {artifacts.length === 0 ? (
          <div className="ch-card-subtle">
            <span className="ch-muted">本轮没有登记构建产物文件。</span>
          </div>
        ) : (
          <div className="ch-checklist">
            {artifacts.map(ref => (
              <div key={`${ref.object_id}:${ref.revision}`} className="ch-check-row">
                <span className="ch-mono" style={{ fontSize: 12, overflowWrap: "anywhere" }}>{ref.object_id}</span>
                <div className="ch-btn-group">
                  <IdChip value={ref.revision} label="版本" />
                  {ref.digest && <IdChip value={ref.digest} label="摘要" />}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
