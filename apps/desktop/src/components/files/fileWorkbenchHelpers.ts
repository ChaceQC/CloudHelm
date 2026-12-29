import { normalizeCodeLanguage } from "../prismTheme";
import type { FileTransferProgress } from "../../api";
import type { FileUploadResult, RepositoryView } from "../../types";

export const MAX_INLINE_EDIT_BYTES = 1024 * 1024;

export type FileWorkbenchMode = "repository" | "workspace";

export interface UploadSummaryNotice {
  uploadedCount: number;
  skippedCount: number;
  totalBytes: number;
  commit?: string | null;
  workspaceRevision?: number | null;
}

export function cleanRelativePath(raw: string): string {
  return raw
    .trim()
    .replace(/\\/g, "/")
    .replace(/^\/+/, "")
    .replace(/\/+$/, "");
}

export function joinRelativePath(parentDir: string, name: string): string {
  const dir = cleanRelativePath(parentDir);
  const child = cleanRelativePath(name);
  if (!dir) return child;
  if (!child) return dir;
  return `${dir}/${child}`;
}

export function parentDirOf(path: string): string {
  const clean = cleanRelativePath(path);
  const idx = clean.lastIndexOf("/");
  return idx >= 0 ? clean.slice(0, idx) : "";
}

export function leafNameOf(path: string): string {
  const clean = cleanRelativePath(path);
  const idx = clean.lastIndexOf("/");
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

export function ancestorDirsOf(path: string): string[] {
  const parts = cleanRelativePath(path).split("/").filter(Boolean);
  const dirs: string[] = [];
  for (let i = 1; i < parts.length; i++) {
    dirs.push(parts.slice(0, i).join("/"));
  }
  return dirs;
}

export function shortBranchLabel(ref?: string | null): string {
  if (!ref) return "main";
  return ref.replace(/^refs\/heads\//, "");
}

export function repoDisplayName(repo: RepositoryView): string {
  if (repo.repository_url) {
    const tail = repo.repository_url.replace(/\.git$/i, "").split("/").slice(-2).join("/");
    if (tail) return tail;
  }
  return repo.repository_id;
}

function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const pairs: string[] = [];
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    pairs.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  }
  return pairs.length > 0 ? `?${pairs.join("&")}` : "";
}

// ── 项目裸仓文件路由构造 ────────────────────────────────────────────────────

export function buildRepoTreeRoute(
  projectId: string,
  sourceId: string,
  options?: { path?: string; ref?: string | null },
): string {
  const base = `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/tree`;
  const cleanPath = options?.path ? cleanRelativePath(options.path) : "";
  const cleanRef = options?.ref?.trim() || "";
  return `${base}${buildQuery({ ref: cleanRef || undefined, path: cleanPath || undefined })}`;
}

export function buildRepoFileRoute(
  projectId: string,
  sourceId: string,
  options: { path: string; ref?: string | null; maxBytes?: number },
): string {
  const base = `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/file`;
  const cleanPath = cleanRelativePath(options.path);
  const cleanRef = options.ref?.trim() || "";
  return `${base}${buildQuery({
    path: cleanPath,
    ref: cleanRef || undefined,
    max_bytes: options.maxBytes,
  })}`;
}

export function buildRepoRawRoute(
  projectId: string,
  sourceId: string,
  options: { path: string; ref?: string | null; download?: boolean },
): string {
  const base = `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/raw`;
  const cleanPath = cleanRelativePath(options.path);
  const cleanRef = options.ref?.trim() || "";
  return `${base}${buildQuery({
    path: cleanPath,
    ref: cleanRef || undefined,
    download: options.download ? 1 : undefined,
  })}`;
}

export function buildRepoArchiveRoute(
  projectId: string,
  sourceId: string,
  options?: { path?: string; ref?: string | null },
): string {
  const base = `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/archive`;
  const cleanPath = options?.path ? cleanRelativePath(options.path) : "";
  const cleanRef = options?.ref?.trim() || "";
  return `${base}${buildQuery({
    ref: cleanRef || undefined,
    path: cleanPath || undefined,
    format: "zip",
  })}`;
}

export function buildRepoChangesRoute(projectId: string, sourceId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/changes`;
}

export function buildRepoUploadRoute(projectId: string, sourceId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/files/upload`;
}

export function buildImportUploadRoute(projectId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/repositories/import-upload`;
}

// ── 任务工作区文件路由构造 ──────────────────────────────────────────────────

export function buildWorkspaceTreeRoute(workspaceId: string, path?: string): string {
  const base = `/api/workspaces/${encodeURIComponent(workspaceId)}/tree`;
  const cleanPath = path ? cleanRelativePath(path) : "";
  return `${base}${buildQuery({ path: cleanPath || undefined })}`;
}

export function buildWorkspaceFileRoute(workspaceId: string, path: string, maxBytes?: number): string {
  const base = `/api/workspaces/${encodeURIComponent(workspaceId)}/file`;
  return `${base}${buildQuery({ path: cleanRelativePath(path), max_bytes: maxBytes })}`;
}

export function buildWorkspaceRawRoute(workspaceId: string, path: string, download?: boolean): string {
  const base = `/api/workspaces/${encodeURIComponent(workspaceId)}/raw`;
  return `${base}${buildQuery({
    path: cleanRelativePath(path),
    download: download ? 1 : undefined,
  })}`;
}

export function buildWorkspaceArchiveRoute(workspaceId: string, path?: string): string {
  const base = `/api/workspaces/${encodeURIComponent(workspaceId)}/archive`;
  const cleanPath = path ? cleanRelativePath(path) : "";
  return `${base}${buildQuery({
    path: cleanPath || undefined,
    format: "zip",
  })}`;
}

export function buildWorkspaceQuickEditRoute(workspaceId: string): string {
  return `/api/workspaces/${encodeURIComponent(workspaceId)}/quick-edit`;
}

export function buildWorkspaceUploadRoute(workspaceId: string): string {
  return `/api/workspaces/${encodeURIComponent(workspaceId)}/files/upload`;
}

// ── 文件扩展名到 Prism 语言映射 ─────────────────────────────────────────────

const SPECIAL_FILENAME_LANG: Record<string, string> = {
  dockerfile: "docker",
  makefile: "makefile",
  gnumakefile: "makefile",
  "docker-compose.yml": "yaml",
  "docker-compose.yaml": "yaml",
  "compose.yml": "yaml",
  "compose.yaml": "yaml",
  "cargo.toml": "toml",
  "pyproject.toml": "toml",
  ".gitignore": "text",
  ".dockerignore": "text",
  ".editorconfig": "ini",
};

export function detectLanguageFromPath(path: string): string {
  const leaf = leafNameOf(path).toLowerCase();
  if (SPECIAL_FILENAME_LANG[leaf]) return SPECIAL_FILENAME_LANG[leaf];
  if (leaf.startsWith("dockerfile.")) return "docker";
  const dotIdx = leaf.lastIndexOf(".");
  if (dotIdx <= 0 || dotIdx === leaf.length - 1) return "text";
  const ext = leaf.slice(dotIdx + 1);
  if (ext === "toml" || ext === "ini" || ext === "conf" || ext === "cfg") return "ini";
  if (ext === "vue") return "markup";
  if (ext === "java") return "java";
  return normalizeCodeLanguage(ext);
}

// ── 传输进度与结果文案 ──────────────────────────────────────────────────────

export function formatTransferPhaseLabel(progress: FileTransferProgress): string {
  switch (progress.phase) {
    case "scanning":
      return "正在扫描本地文件";
    case "preparing":
      return "正在打包上传数据";
    case "uploading":
      return "正在上传到服务端";
    case "downloading":
      return "正在下载到本地";
    case "completed":
      return progress.direction === "upload" ? "上传已完成" : "下载已完成";
    case "failed":
      return progress.direction === "upload" ? "上传失败" : "下载失败";
    default:
      return "正在传输";
  }
}

export function computeTransferPercent(progress: FileTransferProgress): number | null {
  if (!Number.isFinite(progress.total_bytes) || progress.total_bytes <= 0) {
    return progress.phase === "completed" ? 100 : null;
  }
  return Math.max(0, Math.min(100, Math.round((progress.sent_bytes / progress.total_bytes) * 100)));
}

export function summarizeUploadResult(result?: FileUploadResult | null): UploadSummaryNotice | null {
  if (!result) return null;
  return {
    uploadedCount: result.uploaded_paths?.length ?? 0,
    skippedCount: result.skipped_paths?.length ?? 0,
    totalBytes: result.total_bytes ?? 0,
    commit: result.commit ?? null,
    workspaceRevision: result.workspace_revision ?? null,
  };
}

export function explainFileOperationError(code: string): string | null {
  switch (code) {
    case "workspace_agent_running":
      return "Agent 正在修改工作区代码，请等待本轮结束或暂停任务后再试。";
    case "workspace_locked_by_handoff":
      return "当前工作区已被他人接管或正在交接，暂不可直接修改。";
    case "workspace_revision_conflict":
    case "workspace_write_generation_conflict":
      return "工作区内容已被更新，请刷新目录和文件后重新保存。";
    case "repository_commit_conflict":
      return "分支已有新提交，请刷新仓库后重新提交修改。";
    case "workspace_code_secret_path":
      return "此路径属于受保护的敏感文件，不允许在线修改、预览或上传。";
    case "workspace_edit_secret_content":
      return "检测到文本中包含疑似高熵密钥内容，请改在「发布与环境」密钥管理中配置。";
    case "repository_read_only":
      return "当前代码仓库为只读模式，无法在线提交更改。";
    case "upload_no_files_selected":
      return "所选目录中没有可上传的普通文件。";
    case "upload_too_many_files":
    case "upload_file_count_exceeded":
      return "单次上传文件数量超出上限，请分批上传或清理构建产物目录。";
    case "upload_file_too_large":
    case "upload_total_too_large":
    case "upload_size_limit_exceeded":
      return "上传文件体积超过单次大小限制。";
    case "upload_archive_invalid":
      return "压缩包格式无效或已损坏，请确认文件为标准的 ZIP 或 TAR.GZ 归档。";
    default:
      return null;
  }
}
