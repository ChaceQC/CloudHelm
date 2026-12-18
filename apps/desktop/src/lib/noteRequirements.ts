import type { RequirementChange } from "../types";

type Profile = RequirementChange["profile"];

function search(label: string, match: string, check: string, param = "q") {
  return {
    label, match, check,
    goal: `便签搜索由服务端${match}。页面用 ${param} 传入搜索词，改名或新增后按当前搜索词重查。`,
    contract: `GET /api/notes?${param}=周报，${match}。按子串匹配，英文忽略大小写，% 按字面匹配。${param} 为空或省略时返回全部。返回便签数组，按数字 ID 升序排列，每条只返回一次。`,
  };
}

function copy(revised: boolean) {
  const heading = revised ? "随手记" : "我的便签";
  return {
    label: revised ? "文案 · 追加要求" : "文案 · 初始要求",
    goal: revised ? "只把 frontend/src/App.tsx 的首页一级标题改为「随手记」，保留标签页标题「我的便签」。"
      : "将 frontend/index.html 的浏览器标签页标题和 frontend/src/App.tsx 的首页一级标题都改为「我的便签」。",
    contract: `浏览器标签页标题为「我的便签」，首页只有一个可见的一级标题「${heading}」。保留原有便签功能。`,
    check: "在 Edge 中核对两个标题，新增、改名、刷新和删除便签后再核对标题和列表。",
    developers: [
      { key: "tab", writable_paths: ["frontend/index.html"], deliverable: "浏览器标签页标题",
        goal: revised ? "保留标签页标题「我的便签」。" : "将浏览器标签页标题改为「我的便签」。" },
      { key: "heading", writable_paths: ["frontend/src/App.tsx"], deliverable: "首页一级标题",
        goal: `将首页唯一可见的一级标题改为「${heading}」。` },
    ],
  };
}

function migration(revised: boolean) {
  const index = `在 notes(${revised ? "title, id" : "title"}) 上建立非唯一 B-tree 索引 ix_notes_title`;
  const script = revised ? "修改尚未发布的迁移 0003_notes_title" : "在 0002_add_updated_at_index 后新增线性迁移 0003_notes_title";
  return {
    label: revised ? "数据库迁移 · 追加要求" : "数据库迁移 · 初始要求",
    goal: `${script}，${index}，同步 ORM。只改 backend/app/models.py 和 backend/migrations/versions/0003_notes_title.py。保留 ix_notes_updated_at 和前两份迁移。`,
    contract: `迁移和 ORM 都要${index}。0003_notes_title 是唯一的迁移头，上一版为 0002_add_updated_at_index。保留旧数据和 ix_notes_updated_at。`,
    check: "分别从空库和已有便签的 0002 库升级，核对索引、ORM、旧数据和重启后的读写。每轮使用新库。",
    developers: [
      { key: "model", writable_paths: ["backend/app/models.py"], deliverable: "ORM 索引定义",
        goal: `修改 ORM，${index}，保留 ix_notes_updated_at。` },
      { key: "migration", writable_paths: ["backend/migrations/versions/0003_notes_title.py"], deliverable: "Alembic 迁移脚本",
        goal: `${script}，${index}，保留旧数据和原有索引。` },
    ],
  };
}

export const profiles = {
  title: search("第一轮 · 只搜标题（q）", "只查标题",
    "搜索「周报」只返回「周报草稿」。改名或新增后按当前搜索词重查，清空后显示全部。"),
  body: search("第二轮 · 搜标题和正文（q）", "查标题和正文，任一处命中就返回",
    "搜索「周报」返回「周报草稿」和「会议记录」。改名或新增后按当前搜索词重查，清空后显示全部。"),
  keyword: search("独立演练 · 只搜标题（keyword）", "只查标题",
    "检查页面请求只传 keyword。搜索「周报」只返回「周报草稿」，搜索「无匹配」返回空列表。", "keyword"),
  "copy-initial": copy(false),
  "copy-revised": copy(true),
  "migration-initial": migration(false),
  "migration-revised": migration(true),
} satisfies Record<Profile, { label: string; goal: string; contract: string; check: string }>;

export function availableProfiles(previous?: Profile): Profile[] {
  if (previous === "copy-initial") return ["copy-revised"];
  if (previous === "migration-initial") return ["migration-revised"];
  if (previous === "copy-revised" || previous === "migration-revised") return [];
  const searches: Profile[] = ["title", "body", "keyword"];
  return previous ? searches : [...searches, "copy-initial", "migration-initial"];
}
