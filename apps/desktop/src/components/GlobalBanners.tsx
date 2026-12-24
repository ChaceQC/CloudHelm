import { useEffect, useState, type ReactNode } from "react";
import { explainCode } from "../lib/status";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconAlert, IconBell, IconChevronDown, IconClose, IconInfo } from "./Icons";
import { ActionButton, IdChip } from "./Primitives";

export interface PreviewCloseoutFact {
  closed?: true;
  removed?: boolean;
}

interface BannerEntry {
  key: string;
  tone: "danger" | "warn" | "info";
  role: "alert" | "status";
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
  const [expanded, setExpanded] = useState(false);
  const dispatch = dispatchKey && hub.pending.find(item => item.idempotency_key === dispatchKey);

  const items: BannerEntry[] = [];

  if (hub.connection === "revoked") {
    items.push({
      key: "conn:revoked",
      tone: "danger",
      role: "alert",
      title: "登录已失效",
      content: <span>会话权限已撤销或失效，本地缓存状态与预览窗口已清理，请重新连接。</span>,
      actions: (
        <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenConnection}>
          前往连接
        </button>
      ),
    });
  }

  if (hub.connection === "incompatible") {
    items.push({
      key: "conn:incompatible",
      tone: "danger",
      role: "alert",
      title: "协议版本不兼容",
      content: <span>当前桌面端与 Hub 服务端版本不兼容，请升级到同一版本。</span>,
    });
  }

  if (hub.connection === "offline") {
    items.push({
      key: "conn:offline",
      tone: "warn",
      role: "status",
      title: "离线只读模式",
      content: <span>当前显示上次同步的数据，重连后恢复编辑。</span>,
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
      title: explainedError.title,
      content: (
        <>
          {explainedError.title !== hub.error && <span className="ch-code-tag">{hub.error}</span>}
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
      title: "后台 Hub Worker 当前未在线",
      content: (
        <>
          <span className="ch-code-tag">{hub.stackHealth.worker.detail}</span>
          <span>后台 Worker 未在线，源码导入、Agent 推进和构建任务会暂时排队；请检查服务端 Worker 是否已启动。</span>
        </>
      ),
      actions: (
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refreshStackHealth(); }}>
          重新检查
        </button>
      ),
    });
  }

  for (const original of hub.pending) {
    items.push({
      key: `pending:${original.idempotency_key}`,
      tone: "warn",
      role: "status",
      title: "上次操作结果待确认",
      content: (
        <>
          <IdChip value={original.idempotency_key} />
          <span className="ch-code-tag">{original.route}</span>
        </>
      ),
      actions: (
        <ActionButton
          size="sm"
          disabled={hub.connection !== "live" || hub.busy}
          disabledReason={hub.whyCannot()}
          onClick={() => original.route.endsWith("/github-actions/dispatch")
            ? setDispatchKey(original.idempotency_key)
            : hub.retry(original)}
        >
          按原请求核对 / 重试
        </ActionButton>
      ),
    });
  }

  for (const [label, facts] of previewCleanup) {
    items.push({
      key: `preview:${label}`,
      tone: facts.removed === false ? "danger" : "info",
      role: facts.removed === false ? "alert" : "status",
      title: "预览本地清理",
      content: (
        <>
          <span className="ch-code-tag">{label}</span>
          <span>
            本机预览窗口：{facts.closed ? "已关闭" : "待确认"}；本地临时目录：
            {facts.removed === undefined ? "待确认" : facts.removed ? "已清理" : "清理失败"}。
          </span>
        </>
      ),
      actions: (
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          aria-label={`关闭提示：${label}`}
          onClick={() => onDismissPreview(label)}
        >
          关闭提示
        </button>
      ),
    });
  }

  useEffect(() => {
    if (items.length <= 1 && expanded) setExpanded(false);
  }, [items.length, expanded]);

  if (items.length === 0 && !dispatch) return null;

  const primary = items[0];
  const rest = items.slice(1);

  return (
    <div className="ch-banners">
      {primary && (
        <div className={`ch-banner ${primary.tone}`} key={primary.key}>
          <div className="ch-banner-body" role={primary.role}>
            {primary.tone === "info" ? <IconInfo size={14} /> : <IconAlert size={14} />}
            <strong>{primary.title}</strong>
            {primary.content}
          </div>
          <div className="ch-banner-actions">
            {primary.actions}
            {rest.length > 0 && (
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-banner-more-btn"
                aria-expanded={expanded}
                onClick={() => setExpanded(v => !v)}
                title={expanded ? "收起其余系统提醒" : `展开查看另外 ${rest.length} 条系统提醒`}
              >
                <IconBell size={12} />
                <span>系统提醒 ({items.length})</span>
                <IconChevronDown size={12} style={{ transform: expanded ? "rotate(180deg)" : undefined, transition: "transform 120ms ease" }} />
              </button>
            )}
          </div>
        </div>
      )}

      {expanded && rest.length > 0 && (
        <div className="ch-banner-tray" role="region" aria-label="更多系统提醒">
          {rest.map(item => (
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
          open={hub.writable}
          title="核对原 GitHub Actions 触发请求"
          confirmLabel="按原请求继续"
          description={
            <div className="ch-section" style={{ overflowWrap: "anywhere" }}>
              <div>原请求 <span className="ch-mono">{dispatch.route}</span></div>
              <div>
                仓库 <strong>{formatDispatchField(dispatch.body?.repository)}</strong>　工作流 ID{" "}
                <strong>{formatDispatchField(dispatch.body?.workflow_id)}</strong>
              </div>
              <div>提交 SHA <span className="ch-mono">{formatDispatchField(dispatch.body?.commit)}</span></div>
              <div>点击继续将核对上次请求进度。</div>
            </div>
          }
          onCancel={() => setDispatchKey(undefined)}
          onConfirm={() => { setDispatchKey(undefined); hub.retry(dispatch); }}
        />
      )}
    </div>
  );
}
