import type { AppPage } from "../lib/navigation";
import { explainCode } from "../lib/status";
import type { Hub } from "../useHub";
import { IconAlert, IconClose, IconInfo } from "./Icons";
import { ActionButton, IdChip } from "./Primitives";

export interface PreviewCloseoutFact {
  closed?: true;
  removed?: boolean;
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
  onOpenConnection: (page: AppPage) => void;
}) {
  const explainedError = hub.error ? explainCode(hub.error) : null;

  return (
    <div className="ch-banners">
      {[...previewCleanup].map(([label, facts]) => (
        <div className={`ch-banner ${facts.removed === false ? "danger" : "info"}`} key={label}>
          <div className="ch-banner-body" role={facts.removed === false ? "alert" : "status"}>
            <IconAlert size={14} />
            <strong>预览本机收尾</strong>
            <span className="ch-code-tag">{label}</span>
            <span>
              本机收窗：{facts.closed ? "已确认" : "待确认"}；专用分区删除：
              {facts.removed === undefined ? "待确认" : facts.removed ? "已删除" : "清理失败，分区可能仍留在本机"}。
              全部相关代理断开需查询对应轮次的环境撤销证据。
            </span>
          </div>
          <div className="ch-banner-actions">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              aria-label={`关闭提示：${label}`}
              onClick={() => onDismissPreview(label)}
            >
              关闭提示
            </button>
          </div>
        </div>
      ))}

      {hub.connection === "offline" && (
        <div className="ch-banner warn" role="status">
          <div className="ch-banner-body">
            <IconAlert size={14} />
            <strong>离线只读模式</strong>
            <span>当前显示上次快照；重新连接并取得当前权限前暂停普通写入。</span>
          </div>
          <div className="ch-banner-actions">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refresh(); }}>
              立即重连
            </button>
          </div>
        </div>
      )}

      {hub.connection === "revoked" && (
        <div className="ch-banner danger" role="alert">
          <div className="ch-banner-body">
            <IconAlert size={14} />
            <strong>授权范围已清理</strong>
            <span>会话权限已撤销或失效，本地旧投影与预览窗口已清理，请重新连接。</span>
          </div>
          <div className="ch-banner-actions">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onOpenConnection("connection")}>
              前往连接
            </button>
          </div>
        </div>
      )}

      {hub.connection === "incompatible" && (
        <div className="ch-banner danger" role="alert">
          <div className="ch-banner-body">
            <IconAlert size={14} />
            <strong>协议版本不兼容</strong>
            <span>当前桌面端要求配对 p1-hub-api-r10 / p1-sync-r1，请检查 Hub 与客户端版本。</span>
          </div>
        </div>
      )}

      {hub.identity && hub.stackHealth && !hub.stackHealth.worker.online && (
        <div className="ch-banner warn" role="status">
          <div className="ch-banner-body">
            <IconAlert size={14} />
            <strong>后台 Hub Worker 当前未在线</strong>
            <span className="ch-code-tag">{hub.stackHealth.worker.detail}</span>
            <span>源码导入、Agent 推进与工程构建受理后将停留排队态；请先在 WSL 启动 Worker（如 `./scripts/cloudhelm.sh up`）。</span>
          </div>
          <div className="ch-banner-actions">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refreshStackHealth(); }}>
              重检底座
            </button>
          </div>
        </div>
      )}

      {hub.error && explainedError && (
        <div className="ch-banner danger" role="alert">
          <div className="ch-banner-body">
            <IconAlert size={14} />
            <strong>{explainedError.title}</strong>
            {explainedError.title !== hub.error && <span className="ch-code-tag">{hub.error}</span>}
            {explainedError.hint && <span>{explainedError.hint}</span>}
          </div>
          <div className="ch-banner-actions">
            <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" aria-label="关闭错误提示" onClick={hub.clearError}>
              <IconClose size={14} />
            </button>
          </div>
        </div>
      )}

      {hub.pending.map(original => (
        <div className="ch-banner warn" key={original.idempotency_key} role="status">
          <div className="ch-banner-body">
            <IconInfo size={14} />
            <strong>原命令结果待确认</strong>
            <IdChip value={original.idempotency_key} />
            <span className="ch-code-tag">{original.route}</span>
          </div>
          <div className="ch-banner-actions">
            <ActionButton
              size="sm"
              disabled={hub.connection !== "live" || hub.busy}
              disabledReason={hub.whyCannot()}
              onClick={() => hub.retry(original)}
            >
              使用原身份核对 / 重投
            </ActionButton>
          </div>
        </div>
      ))}
    </div>
  );
}
