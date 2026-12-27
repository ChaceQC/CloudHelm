import type { AppNavigation } from "../../lib/navigation";
import { mergeItemName } from "../../lib/useTaskMergeQueue";
import type { MergeQueueView } from "../../types";
import { IconArrowUpRight, IconCode, IconFileCheck } from "../Icons";
import { ActionButton, Callout } from "../Primitives";

export function MergeQueueHero({
  view,
  taskGoal,
  isMultiDev,
  nav,
  onOpenDiff,
}: {
  view: MergeQueueView;
  taskGoal: string;
  isMultiDev: boolean;
  nav: AppNavigation;
  onOpenDiff: (focusPath?: string) => void;
}) {
  const { entry, attempt, composition } = view;
  const targetBranch = entry.source?.target_branch;
  const sourcePrefix = entry.source?.source_prefix;
  const changedCount = attempt?.changed_paths.length ?? 0;

  return (
    <section className="ch-mq-hero" aria-label="代码改动摘要">
      <div className="ch-mq-hero-top">
        <div className="ch-stack-xs ch-mq-hero-main">
          <strong className="ch-section-title">改动摘要</strong>
          {taskGoal ? (
            <p className="ch-mq-goal" title={taskGoal}>{taskGoal}</p>
          ) : (
            <p className="ch-mq-goal ch-muted">未加载到任务详细目标，点击右侧按钮可直接审阅完整代码差异。</p>
          )}
          <div className="ch-mq-summary-meta">
            <span>
              目标分支：<strong className="ch-mono ch-mq-meta-strong">{targetBranch || "默认分支"}</strong>
              {sourcePrefix ? <span className="ch-mono">（前缀 {sourcePrefix}）</span> : null}
            </span>
            {attempt?.state === "prepared" && (
              <span>改动文件：<strong className="ch-mq-meta-strong">{changedCount} 个</strong></span>
            )}
            {attempt?.state === "conflict" && (
              <span className="ch-mq-conflict-count">
                冲突文件：{attempt.conflict_paths.length} 个
              </span>
            )}
            {isMultiDev && composition && (
              <span>多开发组合：来自 {composition.sources.length} 个开发项</span>
            )}
          </div>
        </div>

        <div className="ch-btn-group">
          <ActionButton
            type="button"
            variant="primary"
            size="sm"
            onClick={() => onOpenDiff()}
          >
            <IconCode size={13} />
            <span>查看代码差异</span>
          </ActionButton>
          {entry.verification_report_id && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
            >
              <IconFileCheck size={13} />
              <span>验收报告</span>
            </button>
          )}
          {!entry.verification_report_id && entry.build_operation_id && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openOperation({
                kind: "build",
                ownerId: entry.task_id,
                operationId: entry.build_operation_id!,
                autoQuery: true,
              })}
            >
              <IconFileCheck size={13} />
              <span>构建记录</span>
            </button>
          )}
        </div>
      </div>

      {!attempt ? (
        <p className="ch-muted">
          {entry.state === "queued"
            ? "正在排队等待前一条处理完成后自动生成集成尝试。"
            : "正在准备集成尝试，请稍后刷新查看改动文件清单。"}
        </p>
      ) : attempt.state === "conflict" ? (
        <Callout tone="danger" title="三方合并发生冲突">
          <div className="ch-stack-sm ch-mt-xs">
            <span>
              目标分支最新提交与当前候选存在冲突，请返工解决冲突后重新提交，或撤回此条目。
            </span>
            {attempt.conflict_paths.length > 0 && (
              <div className="ch-mq-file-list">
                {attempt.conflict_paths.map(path => (
                  <button
                    key={path}
                    type="button"
                    className="ch-mq-file-row"
                    onClick={() => onOpenDiff(path)}
                    title={`在右侧抽屉查看 ${path} 的代码差异`}
                  >
                    <span className="ch-mq-file-path">
                      <IconCode size={12} />
                      <span>{path}</span>
                    </span>
                    <span className="ch-mq-file-right">
                      <span className="ch-mq-file-action">
                        <span>查看差异</span>
                        <IconArrowUpRight size={11} />
                      </span>
                    </span>
                  </button>
                ))}
              </div>
            )}
            {attempt.conflict_paths_truncated && (
              <span className="ch-muted">冲突文件较多，列表已截断。</span>
            )}
          </div>
        </Callout>
      ) : (
        <div className="ch-stack-xs">
          <div className="ch-section-head">
            <span className="ch-field-label">改动文件（{changedCount}）· 点击任意文件定位查看 Diff</span>
          </div>
          {changedCount === 0 ? (
            <p className="ch-muted">相对目标分支暂无文件改动。</p>
          ) : (
            <div className="ch-mq-file-list" role="list" aria-label="相对目标分支改动的文件列表">
              {attempt.changed_paths.map(path => {
                const ownerKey = isMultiDev ? composition?.file_owners[path] : undefined;
                return (
                  <button
                    key={path}
                    type="button"
                    role="listitem"
                    className="ch-mq-file-row"
                    onClick={() => onOpenDiff(path)}
                    title={`打开 ${path} 的代码差异`}
                  >
                    <span className="ch-mq-file-path">
                      <IconCode size={12} />
                      <span>{path}</span>
                    </span>
                    <span className="ch-mq-file-right">
                      {ownerKey && <span className="ch-code-tag">{mergeItemName(ownerKey)}</span>}
                      <span className="ch-mq-file-action">
                        <span>查看 Diff</span>
                        <IconArrowUpRight size={11} />
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
