import { formatBytes } from "../../lib/format";
import type { EnvironmentSecretView } from "../../types";
import { IconChevronDown, IconRefresh } from "../Icons";
import { ActionButton, StatusBadge, TimeText } from "../Primitives";
import type { SecretGroup } from "./useEnvironmentSecrets";

export function VersionStateTags({
  revokedAt,
  liveServices,
  adoptedServices,
  isLatest,
}: {
  revokedAt?: string | null;
  liveServices?: string[];
  adoptedServices?: string[];
  isLatest: boolean;
}) {
  const live = liveServices ?? [];
  const adopted = adoptedServices ?? [];
  const unused = !revokedAt && live.length === 0 && adopted.length === 0;
  return (
    <>
      {live.length > 0 && <StatusBadge value="current" label={`线上实际生效（${live.join("、")}）`} />}
      {adopted.length > 0 && <StatusBadge value="ready" label={`下次选用（${adopted.join("、")}）`} />}
      {unused && <StatusBadge value="idle" label={isLatest ? "最近上传" : "历史未选用"} />}
      {revokedAt && <StatusBadge value="failed" label="已撤销" />}
    </>
  );
}

export function SecretItemsList({
  bindingId,
  secretGroups,
  totalCount,
  canManage,
  manageDisabledReason,
  isRevokingAny,
  isRevokingId,
  onStartRotate,
  onRequestRevoke,
}: {
  bindingId: string;
  secretGroups: SecretGroup[];
  totalCount: number;
  canManage: boolean;
  manageDisabledReason?: string;
  isRevokingAny: boolean;
  isRevokingId: (key: string) => boolean;
  onStartRotate: (item: EnvironmentSecretView) => void;
  onRequestRevoke: (item: EnvironmentSecretView) => void;
}) {
  return (
    <div className="ch-stack-md">
      <div className="ch-section-head">
        <strong>
          环境密钥（{secretGroups.length} 项{totalCount !== secretGroups.length ? ` · 共 ${totalCount} 个版本` : ""}）
        </strong>
        <span className="ch-muted">
          按服务逐项展示「最近上传 / 下次选用 / 线上实际生效」，未选用历史版本折叠归档
        </span>
      </div>

      {secretGroups.length === 0 ? (
        <span className="ch-muted">当前环境还没有登记密钥。</span>
      ) : (
        <div className="ch-stack-sm">
          {secretGroups.map(group => {
            const latest = group.latest;
            return (
              <div key={group.name} className="ch-secret-group">
                <div className="ch-secret-head">
                  <div className="ch-row ch-row-wrap ch-min-w-0">
                    <strong className="ch-mono">{group.name}</strong>
                    <span className="ch-code-tag">{latest.kind === "env" ? "环境变量" : "机密文件"}</span>
                    <span className="ch-muted">
                      最新 v{latest.version} · 共 {group.featured.length + group.history.length} 个版本
                    </span>
                  </div>
                  <div className="ch-btn-group">
                    <ActionButton
                      type="button"
                      size="sm"
                      disabled={!canManage}
                      disabledReason={manageDisabledReason}
                      onClick={() => onStartRotate(latest)}
                    >
                      <IconRefresh size={12} />
                      <span>{group.hasUnrevoked ? "上传新版本" : "录入新版本"}</span>
                    </ActionButton>
                  </div>
                </div>

                <div className="ch-stack-xs">
                  {group.featured.map(item => {
                    const rowKey = `env:${bindingId}:secret:${item.secret_version_id}:revoke`;
                    const rowRevoking = isRevokingId(rowKey);
                    const isLatest = item.secret_version_id === latest.secret_version_id;
                    return (
                      <div key={item.secret_version_id} className="ch-secret-history-row">
                        <div className="ch-stack-xs ch-min-w-0">
                          <div className="ch-row ch-row-wrap">
                            <span className="ch-code-tag">v{item.version}</span>
                            {item.filename && <span className="ch-mono ch-muted">{item.filename}</span>}
                            <VersionStateTags
                              revokedAt={item.revoked_at}
                              liveServices={item.live_services}
                              adoptedServices={item.adopted_services}
                              isLatest={isLatest}
                            />
                          </div>
                          <div className="ch-row ch-row-wrap ch-muted">
                            <span className="ch-mono">{item.secret_ref}</span>
                            <span>{formatBytes(item.size_bytes)}</span>
                            <span className="ch-mono">{item.content_sha256.slice(0, 19)}…</span>
                            <TimeText value={item.created_at} />
                          </div>
                        </div>
                        {!item.revoked_at && (
                          <ActionButton
                            type="button"
                            size="sm"
                            variant="danger"
                            disabled={!canManage || isRevokingAny}
                            disabledReason={manageDisabledReason}
                            onClick={() => onRequestRevoke(item)}
                          >
                            {rowRevoking ? "撤销中…" : "撤销"}
                          </ActionButton>
                        )}
                      </div>
                    );
                  })}
                </div>

                {group.history.length > 0 && (
                  <details className="ch-disclosure">
                    <summary>
                      <span>其他历史与已撤销版本（{group.history.length}）</span>
                      <IconChevronDown size={14} />
                    </summary>
                    <div className="ch-disclosure-body ch-stack-xs">
                      {group.history.map(oldItem => {
                        const oldKey = `env:${bindingId}:secret:${oldItem.secret_version_id}:revoke`;
                        const oldRevoking = isRevokingId(oldKey);
                        return (
                          <div key={oldItem.secret_version_id} className="ch-secret-history-row">
                            <div className="ch-row ch-row-wrap">
                              <span className="ch-code-tag">v{oldItem.version}</span>
                              <span className="ch-code-tag">{oldItem.kind === "env" ? "环境变量" : "机密文件"}</span>
                              <VersionStateTags
                                revokedAt={oldItem.revoked_at}
                                liveServices={oldItem.live_services}
                                adoptedServices={oldItem.adopted_services}
                                isLatest={false}
                              />
                              <span className="ch-muted">{formatBytes(oldItem.size_bytes)}</span>
                              <span className="ch-mono ch-muted">{oldItem.content_sha256.slice(0, 14)}…</span>
                              <span className="ch-muted"><TimeText value={oldItem.created_at} /></span>
                            </div>
                            {!oldItem.revoked_at && (
                              <ActionButton
                                type="button"
                                size="sm"
                                variant="danger"
                                disabled={!canManage || isRevokingAny}
                                disabledReason={manageDisabledReason}
                                onClick={() => onRequestRevoke(oldItem)}
                              >
                                {oldRevoking ? "撤销中…" : "撤销旧版"}
                              </ActionButton>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </details>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
