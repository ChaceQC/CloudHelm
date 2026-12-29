import { formatLocalTime, shortenId } from "../../lib/format";
import type {
  ReleaseSummaryItem,
  RepositoryView,
  SourceRevisionView,
} from "../../types";
import { IconChevronDown } from "../Icons";
import { IdChip } from "../Primitives";
import { repositoryLabel } from "../ProjectDeliveryFields";

const shortBranch = (ref?: string | null) => ref?.replace(/^refs\/heads\//, "") || "未登记";

function releaseOptionLabel(rel: ReleaseSummaryItem): string {
  const seq = rel.sequence_number != null ? `#${rel.sequence_number} ` : "";
  const title = rel.task_title || (rel.commit_sha ? `提交 ${rel.commit_sha.slice(0, 8)}` : shortenId(rel.object_id, 12, 6));
  const sha = rel.commit_sha ? ` (${rel.commit_sha.slice(0, 7)})` : "";
  return `${seq}${title}${sha}`;
}

export interface ReleaseOriginFieldsProps {
  origin: "source_revision" | "release";
  repos: readonly RepositoryView[];
  activeRepoId: string;
  repoRevisions: readonly SourceRevisionView[];
  selectedRevisionId: string;
  matchedAcceptanceId?: string;
  autoRunAcceptance: boolean;
  buildArgsText: string;
  buildArgsError: string | null;
  deployableReleases: readonly ReleaseSummaryItem[];
  releasesLoading: boolean;
  selectedReleaseId: string;
  onSelectRepo: (repoId: string) => void;
  onSelectRevision: (revId: string) => void;
  onChangeAutoRunAcceptance: (next: boolean) => void;
  onChangeBuildArgsText: (next: string) => void;
  onSelectRelease: (releaseId: string) => void;
}

export function ReleaseOriginFields({
  origin,
  repos,
  activeRepoId,
  repoRevisions,
  selectedRevisionId,
  matchedAcceptanceId,
  autoRunAcceptance,
  buildArgsText,
  buildArgsError,
  deployableReleases,
  releasesLoading,
  selectedReleaseId,
  onSelectRepo,
  onSelectRevision,
  onChangeAutoRunAcceptance,
  onChangeBuildArgsText,
  onSelectRelease,
}: ReleaseOriginFieldsProps) {
  if (origin === "release") {
    return (
      <label className="ch-field">
        <span className="ch-field-label">选择已有发布版本</span>
        <select
          className="ch-select ch-select-sm"
          aria-label="选择已有发布版本"
          value={selectedReleaseId}
          disabled={deployableReleases.length === 0}
          onChange={e => onSelectRelease(e.target.value)}
        >
          {deployableReleases.length === 0 && (
            <option value="">{releasesLoading ? "正在加载版本列表…" : "暂无可部署的有效版本"}</option>
          )}
          {deployableReleases.map(rel => (
            <option key={rel.object_id} value={rel.object_id}>{releaseOptionLabel(rel)}</option>
          ))}
        </select>
      </label>
    );
  }

  return (
    <>
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">代码仓库</span>
          <select
            className="ch-select ch-select-sm"
            aria-label="发布代码仓库"
            value={activeRepoId}
            disabled={repos.length === 0}
            onChange={e => onSelectRepo(e.target.value)}
          >
            {repos.length === 0 && <option value="">暂无已登记仓库</option>}
            {repos.map(repo => (
              <option key={repo.repository_id} value={repo.repository_id}>
                {shortBranch(repo.target_branch)} · {repositoryLabel(repo)}
              </option>
            ))}
          </select>
        </label>

        <label className="ch-field">
          <span className="ch-field-label">源码提交</span>
          <select
            className="ch-select ch-select-sm ch-input-mono"
            aria-label="发布源码提交"
            value={selectedRevisionId}
            disabled={repoRevisions.length === 0}
            onChange={e => onSelectRevision(e.target.value)}
          >
            {repoRevisions.length === 0 && <option value="">暂无已登记源码提交</option>}
            {repoRevisions.map(rev => (
              <option key={rev.source_revision_id} value={rev.source_revision_id}>
                {rev.commit_sha.slice(0, 7)}
                {rev.commit_summary
                  ? ` · ${rev.commit_summary.subject}（${formatLocalTime(rev.commit_summary.authored_at)}）`
                  : ` · ${shortBranch(rev.branch)}`}
              </option>
            ))}
          </select>
        </label>
      </div>

      {matchedAcceptanceId && (
        <div className="ch-row ch-gap-xs" style={{ fontSize: 12 }}>
          <span className="ch-muted">已关联通过的源码验收记录：</span>
          <IdChip value={matchedAcceptanceId} />
        </div>
      )}

      <label className="ch-check" style={{ fontSize: "var(--text-sm)" }}>
        <input
          type="checkbox"
          checked={autoRunAcceptance}
          onChange={e => onChangeAutoRunAcceptance(e.target.checked)}
        />
        <span>缺少验收记录时自动先跑一次测试</span>
      </label>

      <details className="ch-disclosure">
        <summary>
          <span>构建参数（选填）</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body ch-field">
          <textarea
            className="ch-textarea ch-input-mono"
            rows={3}
            spellCheck={false}
            aria-label="构建参数"
            value={buildArgsText}
            placeholder={"NODE_ENV=production\nAPP_CHANNEL=stable"}
            onChange={e => onChangeBuildArgsText(e.target.value)}
          />
          <span className="ch-field-hint">每行一条 KEY=VALUE，仅填写非敏感编译参数。</span>
          {buildArgsError && (
            <span className="ch-field-hint" style={{ color: "var(--danger-fg)" }}>{buildArgsError}</span>
          )}
        </div>
      </details>
    </>
  );
}
