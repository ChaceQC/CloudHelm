import type { RepositoryView } from "../../types";

export type SourcePanelMode = "closed" | "import" | "fetch" | "push";

export function cleanPrefix(raw: string): string {
  return raw.trim().replace(/^\/+|\/+$/g, "");
}

export function shortBranch(ref?: string): string {
  return ref ? ref.replace(/^refs\/heads\//, "") : "main";
}

export function originLabel(kind: string): string {
  if (kind === "empty_repo") return "空白仓库";
  if (kind === "git_fetch") return "拉取更新";
  if (kind === "merge") return "合入生成";
  return "Git 导入";
}

export function repoName(repo: RepositoryView): string {
  const short = repo.repository_url?.replace(/\.git$/i, "").split("/").slice(-2).join("/");
  return short || repo.repository_id;
}
