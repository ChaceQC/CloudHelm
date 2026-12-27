import { formatBytes } from "../../lib/format";
import type { EnvironmentConfigFileView } from "../../types";
import { IconChevronDown } from "../Icons";
import { ActionButton, TimeText } from "../Primitives";
import { VersionStateTags } from "./SecretItemsList";
import type { ConfigFileGroup } from "./useEnvironmentSecrets";

export function ConfigFilesList({
  configGroups,
  totalCount,
  canManage,
  manageDisabledReason,
  onStartUpdate,
}: {
  configGroups: ConfigFileGroup[];
  totalCount: number;
  canManage: boolean;
  manageDisabledReason?: string;
  onStartUpdate: (item: EnvironmentConfigFileView) => void;
}) {
  return (
    <div className="ch-stack-md">
      <div className="ch-section-head">
        <strong>
          环境配置文件（{configGroups.length} 个槽位
          {totalCount !== configGroups.length ? ` · 共 ${totalCount} 个版本` : ""}）
        </strong>
        <span className="ch-muted">非机密 UTF-8 文本，最大 64 KiB，按槽位挂载为只读文件</span>
      </div>

      {configGroups.length === 0 ? (
        <span className="ch-muted">当前环境还没有上传配置文件。</span>
      ) : (
        <div className="ch-stack-sm">
          {configGroups.map(group => {
            const latest = group.latest;
            return (
              <div key={group.slotName} className="ch-secret-group">
                <div className="ch-secret-head">
                  <div className="ch-row ch-row-wrap ch-min-w-0">
                    <strong className="ch-mono">{group.slotName}</strong>
                    <span className="ch-muted">
                      最新 v{latest.version} · 共 {group.featured.length + group.history.length} 个版本
                    </span>
                  </div>
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={!canManage}
                    disabledReason={manageDisabledReason}
                    onClick={() => onStartUpdate(latest)}
                  >
                    编辑新版本
                  </ActionButton>
                </div>

                <div className="ch-stack-xs">
                  {group.featured.map(file => {
                    const isLatest = file.file_version_id === latest.file_version_id;
                    return (
                      <div key={file.file_version_id} className="ch-secret-history-row ch-stack-xs">
                        <div className="ch-stack-xs ch-w-full">
                          <div className="ch-row ch-row-wrap">
                            <span className="ch-code-tag">v{file.version}</span>
                            <VersionStateTags
                              liveServices={file.live_services}
                              adoptedServices={file.adopted_services}
                              isLatest={isLatest}
                            />
                            <span className="ch-muted">{formatBytes(file.size_bytes)}</span>
                            <span className="ch-muted"><TimeText value={file.created_at} /></span>
                          </div>
                          <div className="ch-row ch-row-wrap ch-muted">
                            <span className="ch-mono">{file.file_version_id}</span>
                            <span className="ch-mono">{file.content_sha256.slice(0, 19)}…</span>
                          </div>
                        </div>
                        <details className="ch-disclosure ch-w-full">
                          <summary>
                            <span>查看文件内容（v{file.version}）</span>
                            <IconChevronDown size={14} />
                          </summary>
                          <div className="ch-disclosure-body">
                            <pre className="ch-pre">{file.content_utf8}</pre>
                          </div>
                        </details>
                      </div>
                    );
                  })}
                </div>

                {group.history.length > 0 && (
                  <details className="ch-disclosure">
                    <summary>
                      <span>其他历史版本（{group.history.length}）</span>
                      <IconChevronDown size={14} />
                    </summary>
                    <div className="ch-disclosure-body ch-stack-xs">
                      {group.history.map(oldFile => (
                        <details key={oldFile.file_version_id} className="ch-disclosure">
                          <summary>
                            <span className="ch-row ch-row-wrap">
                              <span className="ch-code-tag">v{oldFile.version}</span>
                              <VersionStateTags
                                liveServices={oldFile.live_services}
                                adoptedServices={oldFile.adopted_services}
                                isLatest={false}
                              />
                              <span className="ch-muted">{formatBytes(oldFile.size_bytes)}</span>
                              <span className="ch-mono ch-muted">{oldFile.content_sha256.slice(0, 14)}…</span>
                              <span className="ch-muted"><TimeText value={oldFile.created_at} /></span>
                            </span>
                            <IconChevronDown size={14} />
                          </summary>
                          <div className="ch-disclosure-body">
                            <pre className="ch-pre">{oldFile.content_utf8}</pre>
                          </div>
                        </details>
                      ))}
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
