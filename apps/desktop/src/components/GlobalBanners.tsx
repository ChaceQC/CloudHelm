import { useEffect, useState, type ReactNode } from "react";
import { describeRouteAction } from "../lib/routeLabels";
import { explainCode } from "../lib/status";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconAlert, IconBell, IconChevronDown, IconClose, IconInfo } from "./Icons";
import { ActionButton } from "./Primitives";

export interface PreviewCloseoutFact {
  closed?: true;
  removed?: boolean;
}

interface BannerEntry {
  key: string;
  tone: "danger" | "warn" | "info";
  role: "alert" | "status";
  pinned: boolean;
  title: string;
  content: ReactNode;
  actions?: ReactNode;
}

function formatDispatchField(value: unknown): string {
  if (value == null) return "未记录";
  const text = String(value).trim();
  return text || "未记录";
}

export function GlobalBanners({
  hub,
  previewCleanup,
  onDismissPreview,
  onOpenConnection,
}: {
  hub: Hub;
  previewCleanup: Map<string, PreviewCloseoutFact>;
  onDismissPreview: (label: string) => void;
  onOpenConnection: () => void;
}) {
  const explainedError = hub.error ? explainCode(hub.error) : null;
  const [dispatchKey, setDispatchKey] = useState<string>();
  const [retryingDispatch, setRetryingDispatch] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const dispatch = dispatchKey && hub.pending.find(item => item.idempotency_key === dispatchKey);

  const items: BannerEntry[] = [];

  if (hub.connection === "revoked") {
    items.push({
      key: "conn:revoked",
      tone: "danger",
      role: "alert",
      pinned: true,
      title: "登录已失效",
      content: <span>当前会话已失效，本地缓存与预览窗口已清理，请重新连接。</span>,
      actions: (
        <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenConnection}>
          重新连接
        </button>
      ),
    });
  }

  if (hub.connection === "forbidden" || hub.projectAccessDenied) {
    items.push({
      key: "conn:forbidden",
      tone: "danger",
      role: "alert",
      pinned: true,
      title: hub.projectAccessError || "当前账号无权查看该项目",
      content: <span>当前项目的本地缓存和事件订阅已断开，可切换其他项目或联系管理员确认权限。</span>,
      actions: (
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          onClick={() => { void hub.refresh(hub.selectedProjectId || undefined, undefined, { forceResubscribe: true }); }}
        >
          重试检查
        </button>
      ),
    });
  }

  if (hub.connection === "incompatible") {
    items.push({
      key: "conn:incompatible",
      tone: "danger",
      role: "alert",
      pinned: true,
      title: "版本不兼容",
      content: <span>当前桌面端与 Hub 服务端协议版本不一致，请更新到同一版本。</span>,
    });
  }

  for (const original of hub.pending) {
    const actionName = describeRouteAction(original.route, original.method);
    const retryLock = `retry:${original.idempotency_key}`;
    const retrying = hub.isBusy(retryLock);
    items.push({
      key: `pending:${original.idempotency_key}`,
      tone: "warn",
      role: "status",
      pinned: true,
      title: `上次「${actionName}」未收到明确响应`,
      content: <span>可核对服务端是否已处理该操作，避免重复提交。</span>,
      actions: (
        <ActionButton
          size="sm"
          disabled={!hub.connectedLive || retrying}
          disabledReason={hub.whyCannot(undefined, retryLock)}
          onClick={() => {
            if (original.route.endsWith("/github-actions/dispatch")) {
              setDispatchKey(original.idempotency_key);
            } else {
              void hub.retry(original);
            }
          }}
        >
          {retrying ? "正在核对…" : "核对结果"}
        </ActionButton>
      ),
    });
  }

  if (hub.connection === "offline") {
    items.push({
      key: "conn:offline",
      tone: "warn",
      role: "status",
      pinned: false,
      title: "离线只读模式",
      content: <span>当前显示上次同步的数据，重连后自动恢复操作。</span>,
      actions: (
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refresh(); }}>
          立即重连
        </button>
      ),
    });
  }

  if (hub.error && explainedError) {
    items.push({
      key: `error:${hub.error}`,
      tone: "danger",
      role: "alert",
      pinned: false,
      title: explainedError.title,
      content: (
        <>
          {explainedError.hint && <span>{explainedError.hint}</span>}
        </>
      ),
      actions: (
        <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" aria-label="关闭错误提示" onClick={hub.clearError}>
          <IconClose size={14} />
        </button>
      ),
    });
  }

  if (hub.identity && hub.stackHealth && !hub.stackHealth.worker.online) {
    items.push({
      key: "worker:offline",
      tone: "warn",
      role: "status",
      pinned: false,
      title: "后台 Worker 当前未在线",
      content: <span>源码导入、Agent 执行和构建任务会暂时排队，请检查服务端 Worker。</span>,
      actions: (
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refreshStackHealth(); }}>
          重新检查
        </button>
      ),
    });
  }

  // 预览窗口正常关闭并清理成功时不再出横幅，仅在清理失败时报警。
  for (const [label, facts] of previewCleanup) {
    if (facts.removed !== false) continue;
    items.push({
      key: `preview:${label}`,
      tone: "danger",
      role: "alert",
      pinned: false,
      title: "预览临时目录清理失败",
      content: (
        <>
          <span className="ch-code-tag">{label}</span>
          <span>预览窗口已关闭，但本机临时目录未能自动清理。</span>
        </>
      ),
      actions: (
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          aria-label={`关闭提示：${label}`}
          onClick={() => onDismissPreview(label)}
        >
          知道了
        </button>
      ),
    });
  }

  const pinnedItems = items.filter(item => item.pinned);
  const normalItems = items.filter(item => !item.pinned);

  // 高风险提醒全部置顶显示，不被折叠；普通提醒在已有置顶提醒或超过 1 条时收入展开抽屉。
  const visibleNormal = pinnedItems.length === 0 ? normalItems.slice(0, 1) : [];
  const collapsible = pinnedItems.length === 0 ? normalItems.slice(1) : normalItems;
  const visibleItems = [...pinnedItems, ...visibleNormal];

  useEffect(() => {
    if (collapsible.length === 0 && expanded) setExpanded(false);
  }, [collapsible.length, expanded]);

  if (items.length === 0 && !dispatch) return null;

  return (
    <div className="ch-banners">
      {visibleItems.map((item, idx) => (
        <div className={`ch-banner ${item.tone}`} key={item.key}>
          <div className="ch-banner-body" role={item.role}>
            {item.tone === "info" ? <IconInfo size={14} /> : <IconAlert size={14} />}
            <strong>{item.title}</strong>
            {item.content}
          </div>
          <div className="ch-banner-actions">
            {item.actions}
            {idx === visibleItems.length - 1 && collapsible.length > 0 && (
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-banner-more-btn"
                aria-expanded={expanded}
                onClick={() => setExpanded(v => !v)}
                title={expanded ? "收起其余提醒" : `展开查看另外 ${collapsible.length} 条提醒`}
              >
                <IconBell size={12} />
                <span>更多提醒 ({collapsible.length})</span>
                <IconChevronDown size={12} style={{ transform: expanded ? "rotate(180deg)" : undefined, transition: "transform var(--transition-fast)" }} />
              </button>
            )}
          </div>
        </div>
      ))}

      {expanded && collapsible.length > 0 && (
        <div className="ch-banner-tray" role="region" aria-label="更多系统提醒">
          {collapsible.map(item => (
            <div className={`ch-banner ${item.tone}`} key={item.key}>
              <div className="ch-banner-body" role={item.role}>
                {item.tone === "info" ? <IconInfo size={14} /> : <IconAlert size={14} />}
                <strong>{item.title}</strong>
                {item.content}
              </div>
              {item.actions && <div className="ch-banner-actions">{item.actions}</div>}
            </div>
          ))}
        </div>
      )}

      {dispatch && (
        <ConfirmDialog
          open={Boolean(dispatch)}
          title="核对 GitHub Actions 触发结果"
          confirmLabel="核对结果"
          busy={retryingDispatch}
          confirmDisabled={!hub.connectedLive}
          confirmDisabledReason={hub.whyCannot()}
          description={
            <div className="ch-section" style={{ overflowWrap: "anywhere" }}>
              <div>
                仓库 <strong>{formatDispatchField(dispatch.body?.repository)}</strong>　工作流 ID{" "}
                <strong>{formatDispatchField(dispatch.body?.workflow_id)}</strong>
              </div>
              <div>提交 SHA <span className="ch-mono">{formatDispatchField(dispatch.body?.commit)}</span></div>
              <div>点击「核对结果」将按原请求查询服务端处理进度，不会重复触发。</div>
            </div>
          }
          onCancel={() => { if (!retryingDispatch) setDispatchKey(undefined); }}
          onConfirm={() => {
            setRetryingDispatch(true);
            void hub.retry(dispatch).then(outcome => {
              setRetryingDispatch(false);
              if (outcome.ok) setDispatchKey(undefined);
            });
          }}
        />
      )}
    </div>
  );
}
