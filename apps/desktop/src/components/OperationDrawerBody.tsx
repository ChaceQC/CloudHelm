import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation, OperationJumpTarget } from "../lib/navigation";
import { explainCode, STEP_KIND_LABELS } from "../lib/status";
import { usePaginatedQuery } from "../lib/usePaginatedQuery";
import type {
  Deployment, ProjectOperationDetailView, ProjectOperationListView, ProjectOperationSummary,
} from "../types";
import type { Hub } from "../useHub";
import {
  createAiFixTaskForValidationFailure,
  parseReleaseValidationDiagnostic,
  readNonEmptyString,
  retryReleaseValidation,
  type ReleaseValidationDiagnostic,
  type ReleaseValidationServiceDiagnostic,
} from "./flow-launcher";
import { IconAlert, IconCheck, IconCopy, IconRefresh, IconSearch, IconSparkles, IconTerminal } from "./Icons";
import { KIND_LABELS, OperationSummary } from "./OperationSummary";
import { PlanObservation } from "./PlanObservation";
import { PlanStepperSection } from "./PlanReviewSections";
import {
  ActionButton, Callout, EmptyState, ErrorNotice, JsonDrawer, StatusBadge, TimeText,
} from "./Primitives";

export type { ReleaseValidationDiagnostic, ReleaseValidationServiceDiagnostic };

const CONTAINER_STATE_LABELS: Record<string, string> = {
  running: "运行中",
  exited: "已退出",
  restarting: "重启中",
  created: "已创建",
  paused: "已暂停",
  dead: "异常终止",
  removing: "清理中",
  missing: "容器不存在",
};

const HEALTH_STATUS_META: Record<string, { label: string; tone: "success" | "warn" | "danger" | "neutral" }> = {
  healthy: { label: "健康", tone: "success" },
  unhealthy: { label: "不健康", tone: "danger" },
  starting: { label: "启动探测中", tone: "warn" },
  none: { label: "无探针", tone: "neutral" },
};

function ServiceDiagnosticCard({ item }: { item: ReleaseValidationServiceDiagnostic }) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (copyState === "idle") return;
    const timer = setTimeout(() => setCopyState("idle"), copyState === "failed" ? 2000 : 1500);
    return () => clearTimeout(timer);
  }, [copyState]);

  const copyLogs = () => {
    if (!item.logs_tail) return;
    if (!navigator.clipboard?.writeText) {
      setCopyState("failed");
      return;
    }
    void navigator.clipboard.writeText(item.logs_tail)
      .then(() => setCopyState("copied"))
      .catch(() => setCopyState("failed"));
  };

  const stateKey = item.state?.toLowerCase() ?? "";
  const stateTone = stateKey === "running"
    ? "success"
    : stateKey === "exited" || stateKey === "dead"
      ? "danger"
      : stateKey === "restarting" || stateKey === "paused"
        ? "warn"
        : "neutral";
  const healthMeta = item.health_status
    ? (HEALTH_STATUS_META[item.health_status.toLowerCase()] ?? { label: item.health_status, tone: "neutral" as const })
    : null;

  return (
    <div className="ch-rv-service-card">
      <div className="ch-rv-service-head">
        <span className="ch-rv-service-name">{item.service}</span>
        <div className="ch-rv-service-pills">
          {item.state && (
            <span className={`ch-rv-pill ${stateTone}`} title={item.state}>
              状态：{CONTAINER_STATE_LABELS[stateKey] ?? item.state}
            </span>
          )}
          {typeof item.exit_code === "number" && (
            <span className={`ch-rv-pill ${item.exit_code !== 0 ? "danger" : "neutral"}`}>
              退出码 {item.exit_code}
            </span>
          )}
          {item.oom_killed && (
            <span className="ch-rv-pill danger">内存超限 (OOM)</span>
          )}
          {healthMeta && (
            <span className={`ch-rv-pill ${healthMeta.tone}`} title={item.health_status ?? undefined}>
              健康状态：{healthMeta.label}
            </span>
          )}
        </div>
      </div>
      {item.error && <div className="ch-rv-service-error">{item.error}</div>}
      {item.logs_tail && (
        <div className="ch-rv-log-wrap">
          <div className="ch-rv-log-bar">
            <span className="ch-rv-log-label">
              <IconTerminal size={12} />
              <span>容器末尾日志</span>
            </span>
            <button type="button" className="ch-btn ch-btn-xs ch-btn-ghost" onClick={copyLogs}>
              {copyState === "copied" ? <IconCheck size={12} /> : copyState === "failed" ? <IconAlert size={12} /> : <IconCopy size={12} />}
              <span>{copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败" : "复制日志"}</span>
            </button>
          </div>
          <pre className="ch-rv-log-pre">{item.logs_tail}</pre>
        </div>
      )}
    </div>
  );
}

export function ReleaseValidationDiagnosticSection({
  detailView,
  hub,
  nav,
  onRetried,
  onCloseDrawer,
}: {
  detailView: ProjectOperationDetailView;
  hub?: Hub;
  nav?: AppNavigation;
  onRetried?: (newOperationId?: string) => void;
  onCloseDrawer?: () => void;
}) {
  const [recoveryBusy, setRecoveryBusy] = useState<"retry" | "ai_fix" | null>(null);
  const [recoveryError, setRecoveryError] = useState("");
  const [recoveryNotice, setRecoveryNotice] = useState("");

  useEffect(() => {
    setRecoveryError("");
    setRecoveryNotice("");
  }, [detailView.summary.operation_id]);

  const kind = detailView.summary.kind as string;
  if (kind !== "release_check" && kind !== "release_validation") return null;

  const detail = detailView.detail ?? {};
  const detailState = readNonEmptyString(detail.state) ?? detailView.summary.state;
  const diagnostic = parseReleaseValidationDiagnostic(detail.diagnostic);
  const isFailed = detailState === "failed" || detailView.summary.state === "failed";
  const isRevoked = detailState === "revoked" || detailView.summary.state === "revoked";
  if (!isFailed && !isRevoked && !diagnostic) return null;

  const reasonCode =
    diagnostic?.reason_code
    ?? readNonEmptyString(detail.revoked_reason)
    ?? readNonEmptyString(detail.reason_code)
    ?? readNonEmptyString(detailView.summary.code);
  const underlyingCode = diagnostic?.underlying_reason_code ?? null;
  const primaryExplained = reasonCode ? explainCode(reasonCode) : null;
  const underlyingExplained = underlyingCode ? explainCode(underlyingCode) : null;

  const reasonTitle = primaryExplained?.title ?? (isRevoked && !isFailed ? "发布验证已撤销" : "发布验证未通过");
  const summaryText = diagnostic?.summary ?? primaryExplained?.description ?? null;
  const hintText = underlyingExplained?.hint ?? primaryExplained?.hint ?? null;
  const stepName = diagnostic?.step_label
    ?? (diagnostic?.failed_step ? (STEP_KIND_LABELS[diagnostic.failed_step] ?? diagnostic.failed_step) : null);
  const services = diagnostic?.services ?? [];
  const projectId = readNonEmptyString(detail.project_id) ?? hub?.project?.project_id ?? "";

  const handleRetryValidation = async () => {
    if (!hub || recoveryBusy) return;
    setRecoveryBusy("retry");
    setRecoveryError("");
    setRecoveryNotice("");
    try {
      const res = await retryReleaseValidation({
        hub,
        projectId,
        releaseCheckOpId: detailView.summary.operation_id,
        detailView,
      });
      if (res.ok) {
        if (res.operationId) {
          onRetried?.(res.operationId);
        } else {
          setRecoveryNotice("已重新发起发布验证");
          onRetried?.();
        }
      } else if (res.error) {
        setRecoveryError(res.error);
      }
    } finally {
      setRecoveryBusy(null);
    }
  };

  const handleAiFix = async () => {
    if (!hub || recoveryBusy) return;
    setRecoveryBusy("ai_fix");
    setRecoveryError("");
    setRecoveryNotice("");
    try {
      const res = await createAiFixTaskForValidationFailure({
        hub,
        projectId,
        taskTitle: detailView.summary.owner_name,
        taskId: detailView.summary.task_id ?? readNonEmptyString(detail.task_id),
        releaseCheckOpId: detailView.summary.operation_id,
        detailView,
      });
      if (res.ok && res.taskId) {
        nav?.openTask(res.taskId);
        onCloseDrawer?.();
      } else if (res.error) {
        setRecoveryError(res.error);
      }
    } finally {
      setRecoveryBusy(null);
    }
  };

  return (
    <section
      className={`ch-rv-diag ${isRevoked && !isFailed ? "warn" : "danger"}`}
      aria-label="发布验证失败原因"
      role={isFailed ? "alert" : "status"}
    >
      <div className="ch-rv-diag-head">
        <div className="ch-rv-diag-title">
          <IconAlert size={15} />
          <strong>发布验证失败原因</strong>
          {isRevoked && !isFailed && <span className="ch-code-tag">已撤销</span>}
        </div>
        {reasonCode && <span className="ch-code-tag">{reasonCode}</span>}
      </div>

      <div className="ch-rv-diag-summary">
        <div className="ch-rv-diag-reason">{reasonTitle}</div>
        {summaryText && <p className="ch-rv-diag-desc">{summaryText}</p>}
        {hintText && hintText !== summaryText && (
          <p className="ch-rv-diag-hint">排查建议：{hintText}</p>
        )}
      </div>

      {(stepName || underlyingCode) && (
        <div className="ch-rv-diag-meta">
          {stepName && (
            <div className="ch-rv-meta-item">
              <span className="ch-rv-meta-label">失败步骤</span>
              <span className="ch-rv-meta-value">{stepName}</span>
              {diagnostic?.failed_step && diagnostic.failed_step !== stepName && (
                <span className="ch-code-tag">{diagnostic.failed_step}</span>
              )}
            </div>
          )}
          {underlyingCode && (
            <div className="ch-rv-meta-item">
              <span className="ch-rv-meta-label">底层原因</span>
              <span className="ch-rv-meta-value">{underlyingExplained?.title ?? underlyingCode}</span>
              <span className="ch-code-tag">{underlyingCode}</span>
            </div>
          )}
        </div>
      )}

      {services.length > 0 && (
        <div className="ch-rv-services">
          {services.map(svc => (
            <ServiceDiagnosticCard key={svc.service} item={svc} />
          ))}
        </div>
      )}

      {!diagnostic && (
        <div className="ch-rv-legacy-note">
          该记录产生于日志留证升级前，重新发起一次发布验证即可捕获完整容器日志。
        </div>
      )}

      {(isFailed || isRevoked) && hub && (
        <div className="ch-stack-xs" style={{ paddingTop: 4 }}>
          <div className="ch-btn-group">
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={Boolean(recoveryBusy) || !hub.can("project.manage")}
              disabledReason={hub.whyCannot("project.manage")}
              onClick={() => { void handleRetryValidation(); }}
            >
              <IconRefresh size={12} />
              <span>{recoveryBusy === "retry" ? "正在重试…" : "重试发布验证"}</span>
            </ActionButton>
            <ActionButton
              type="button"
              size="sm"
              disabled={Boolean(recoveryBusy) || !hub.can("task.command")}
              disabledReason={hub.whyCannot("task.command")}
              onClick={() => { void handleAiFix(); }}
            >
              <IconSparkles size={12} />
              <span>{recoveryBusy === "ai_fix" ? "正在创建修复任务…" : "带着日志交给 AI 修复"}</span>
            </ActionButton>
          </div>
          {recoveryNotice && (
            <div role="status" style={{ fontSize: 12, color: "var(--success-fg)" }}>
              {recoveryNotice}
            </div>
          )}
          {recoveryError && <ErrorNotice code={recoveryError} prefix="操作未完成" />}
        </div>
      )}
    </section>
  );
}

export function OperationDrawerBody({
  hub,
  target,
  nav,
  onClose,
}: {
  hub: Hub;
  target?: Omit<OperationJumpTarget, "nonce">;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const projectId = hub.project?.project_id ?? "";
  const canQuery = hub.availableActions.includes("resource.read") && hub.availableActions.includes("operation.query");

  const [operationId, setOperationId] = useState(target?.operationId ?? "");
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [directResult, setDirectResult] = useState<ProjectOperationDetailView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const listParams = useMemo(
    () => (kindFilter !== "all" ? { kind: kindFilter } : undefined),
    [kindFilter],
  );

  const listQuery = usePaginatedQuery<ProjectOperationSummary, ProjectOperationListView>({
    hub,
    path: projectId ? `/api/projects/${encodeURIComponent(projectId)}/operations` : "",
    params: listParams,
    limit: 25,
    enabled: Boolean(projectId && canQuery),
    refreshKey: hub.domainRevs.operations,
    getId: item => `${item.kind}:${item.operation_id}`,
  });

  const lookupById = (rawId: string) => {
    const cleanOp = rawId.trim();
    if (!canQuery || !projectId || !cleanOp) return;
    setError("");
    setDirectResult(null);
    setLoading(true);
    void hub.query<ProjectOperationDetailView>(
      `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(cleanOp)}`,
    )
      .then(setDirectResult)
      .catch(reason => {
        if (!sessionChanged(reason)) setError(codeOf(reason));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    setDirectResult(null);
    setError("");
    if (!target?.operationId) return;
    setOperationId(target.operationId);
    if (target.autoQuery !== false) lookupById(target.operationId);
  }, [target?.operationId, target?.autoQuery, projectId, canQuery]);

  if (!projectId) {
    return <EmptyState title="请先选择项目" description="打开项目后即可按操作 ID 查询或浏览最近操作。" />;
  }

  const activeState = directResult?.summary.state ?? "";
  const isUnknown = activeState === "unknown" || activeState === "needs_reconciliation";
  const recentItems = listQuery.items;

  const jumpFromSummary = (summary: ProjectOperationDetailView["summary"]) => {
    if (summary.owner_kind === "task") { nav.openTask(summary.owner_id); onClose(); return; }
    if (summary.kind === "deployment" && summary.object_id) {
      nav.openPlan(summary.object_id);
      return;
    }
    if (summary.owner_kind === "incident") { nav.openIncident(summary.owner_id); onClose(); return; }
    if (summary.owner_kind === "environment") { nav.openDeploy(summary.owner_id); onClose(); return; }
    if (summary.kind === "github_actions") { nav.openActions(summary.operation_id); onClose(); }
  };

  return (
    <div className="ch-form-stack">
      <form
        className="ch-card-subtle ch-form-stack"
        onSubmit={e => {
          e.preventDefault();
          lookupById(operationId);
        }}
      >
        <label className="ch-field">
          <span className="ch-field-label">按操作 ID 查询</span>
          <div style={{ display: "flex", gap: 6 }}>
            <input
              className="ch-input ch-input-sm ch-input-mono"
              value={operationId}
              onChange={e => setOperationId(e.target.value)}
              maxLength={160}
              placeholder="粘贴当前项目的操作 ID 或部署计划 ID…"
            />
            <button
              type="submit"
              className="ch-btn ch-btn-sm ch-btn-primary"
              disabled={!canQuery || loading || !operationId.trim()}
            >
              <IconSearch size={12} />
              <span>{loading ? "查询中…" : "查询"}</span>
            </button>
          </div>
        </label>
      </form>

      {error && <ErrorNotice code={error} prefix="查询失败" />}

      {directResult && (
        <div className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13 }}>
                {KIND_LABELS[directResult.summary.kind] ?? directResult.summary.kind}
                {directResult.summary.owner_name ? ` · ${directResult.summary.owner_name}` : ""}
              </strong>
              <StatusBadge value={directResult.summary.state} domain="operation" />
            </div>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={loading}
              onClick={() => lookupById(directResult.summary.operation_id)}
            >
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          </div>

          {isUnknown && (
            <Callout tone="warn" title="结果尚未确认">
              执行器还没有返回最终状态，请稍后刷新查看，暂勿重复提交。
            </Callout>
          )}

          <ReleaseValidationDiagnosticSection
            detailView={directResult}
            hub={hub}
            nav={nav}
            onRetried={newOpId => {
              listQuery.refresh();
              if (newOpId) {
                setOperationId(newOpId);
                lookupById(newOpId);
              }
            }}
            onCloseDrawer={onClose}
          />

          <OperationSummary
            item={directResult.summary}
            openTask={id => { nav.openTask(id); onClose(); }}
            openDelivery={id => nav.openDelivery(id)}
          />

          <div className="ch-btn-group">
            {(directResult.summary.owner_kind === "task"
              || directResult.summary.owner_kind === "incident"
              || directResult.summary.owner_kind === "environment"
              || directResult.summary.kind === "github_actions"
              || (directResult.summary.kind === "deployment" && Boolean(directResult.summary.object_id))) && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => jumpFromSummary(directResult.summary)}
              >
                打开关联对象
              </button>
            )}
            {directResult.summary.delivery_id && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openDelivery(directResult.summary.delivery_id!)}
              >
                查看所属交付
              </button>
            )}
          </div>

          {directResult.summary.kind === "deployment" && Boolean(directResult.detail?.plan) && (
            <>
              <PlanObservation deployment={directResult.detail as Deployment} nav={nav} />
              <PlanStepperSection deployment={directResult.detail as Deployment} />
            </>
          )}
          <JsonDrawer value={directResult.detail} title="原始详情 JSON" defaultOpen={false} />
        </div>
      )}

      {/* 最近操作列表 */}
      <section className="ch-section">
        <div className="ch-section-head">
          <strong style={{ fontSize: 13 }}>最近操作 ({recentItems.length})</strong>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={listQuery.loading || listQuery.refreshing}
            onClick={listQuery.refresh}
          >
            <IconRefresh size={12} />
            <span>{listQuery.refreshing ? "刷新中…" : "刷新列表"}</span>
          </button>
        </div>

        <div className="ch-filter-chips">
          {Object.entries({ all: "全部", ...KIND_LABELS }).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`ch-filter-chip ${kindFilter === k ? "active" : ""}`}
              onClick={() => setKindFilter(k)}
            >
              {label}
            </button>
          ))}
        </div>

        {listQuery.error && <ErrorNotice code={listQuery.error} prefix="读取操作列表失败" />}

        {recentItems.length === 0 && !listQuery.loading ? (
          <EmptyState title="暂无操作记录" description="当前筛选条件下没有最近操作。" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {recentItems.map(item => {
              const selected = directResult?.summary.operation_id === item.operation_id;
              return (
                <button
                  key={`${item.kind}:${item.operation_id}`}
                  type="button"
                  className="ch-history-item"
                  style={selected ? { borderColor: "var(--accent)", background: "var(--accent-soft)" } : undefined}
                  onClick={() => {
                    setOperationId(item.operation_id);
                    lookupById(item.operation_id);
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <span style={{ fontSize: 12, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {KIND_LABELS[item.kind] ?? item.kind}
                      {item.owner_name ? ` · ${item.owner_name}` : item.object_name ? ` · ${item.object_name}` : ""}
                    </span>
                    <StatusBadge value={item.state} domain="operation" />
                  </div>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span className="ch-mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {shortenId(item.operation_id, 14, 6)}
                    </span>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                      {item.delivery_id && (
                        <span
                          role="button"
                          tabIndex={0}
                          className="ch-code-tag"
                          title="打开交付进度"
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
                          交付
                        </span>
                      )}
                      <TimeText value={item.updated_at ?? item.created_at} relativeOnly />
                    </span>
                  </div>
                </button>
              );
            })}
            {listQuery.nextCursor && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                style={{ width: "100%", marginTop: 4 }}
                disabled={listQuery.loadingMore}
                onClick={() => { void listQuery.loadMore(); }}
              >
                {listQuery.loadingMore ? "加载中…" : "加载更多操作"}
              </button>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
