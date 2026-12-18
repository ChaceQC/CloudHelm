const workItemLabels: Record<string, string> = {
  frontend: "前端", backend: "后端", integration: "集成", solo: "单人开发",
  tab: "标签页", heading: "首页标题", model: "数据模型", migration: "迁移脚本",
};
export const workItemName = (key: string) => workItemLabels[key] ?? key;

export function shortenId(value: string, head = 14, tail = 6): string {
  if (value.length <= head + tail + 2) return value;
  if (value.startsWith("sha256:") && value.length > 24) {
    return `${value.slice(0, 15)}…${value.slice(-6)}`;
  }
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function formatLocalTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return iso;
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatUtcTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return iso;
  return new Date(ms).toISOString().replace("T", " ").replace(/\.\d{3}Z$/, " UTC");
}

export interface RelativeTimeInfo {
  text: string;
  tone: "normal" | "urgent" | "expired";
}

export function formatRelativeTime(iso: string | null | undefined, nowMs = Date.now(), mode: "auto" | "countdown" = "auto"): RelativeTimeInfo | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return null;
  const diffSec = Math.round((ms - nowMs) / 1000);
  const abs = Math.abs(diffSec);

  const humanize = (seconds: number): string => {
    if (seconds < 60) return `${seconds} 秒`;
    const mins = Math.floor(seconds / 60);
    if (mins < 60) return `${mins} 分钟`;
    const hours = Math.floor(mins / 60);
    const remMins = mins % 60;
    if (hours < 24) return remMins > 0 ? `${hours} 小时 ${remMins} 分` : `${hours} 小时`;
    const days = Math.floor(hours / 24);
    return `${days} 天`;
  };

  if (diffSec < 0) {
    if (mode === "countdown") {
      return { text: `已超时 ${humanize(abs)}`, tone: "expired" };
    }
    return { text: abs < 15 ? "刚刚" : `${humanize(abs)}前`, tone: "normal" };
  }

  if (abs < 15) {
    return { text: mode === "countdown" ? "即将到期" : "刚刚", tone: mode === "countdown" ? "urgent" : "normal" };
  }
  const urgent = mode === "countdown" && diffSec <= 15 * 60;
  return { text: `剩余 ${humanize(abs)}`, tone: urgent ? "urgent" : "normal" };
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  if (bytes === 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index++;
  }
  return `${value >= 100 || index === 0 ? value.toFixed(0) : value.toFixed(2)} ${units[index]}`;
}

export function formatCpu(millicores: number | null | undefined): string {
  if (millicores == null || !Number.isFinite(millicores)) return "—";
  if (millicores >= 1000) return `${(millicores / 1000).toFixed(millicores % 1000 === 0 ? 0 : 2)} 核`;
  return `${millicores} mCore`;
}

export function parseNumberSafe(value: string | null | undefined): number {
  if (!value) return 0;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : 0;
}

export interface DiffLine {
  kind: "add" | "del" | "ctx" | "hunk" | "meta";
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

export interface ParsedDiff {
  additions: number;
  deletions: number;
  lines: DiffLine[];
}

export function parseUnifiedDiff(patch: string): ParsedDiff {
  const rawLines = patch.split(/\r?\n/);
  const lines: DiffLine[] = [];
  let additions = 0;
  let deletions = 0;
  let oldLn = 0;
  let newLn = 0;
  let inHunk = false;

  for (const raw of rawLines) {
    if (raw.startsWith("@@")) {
      const match = /@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
      if (match) {
        oldLn = Number(match[1]);
        newLn = Number(match[2]);
        inHunk = true;
      }
      lines.push({ kind: "hunk", oldLine: null, newLine: null, text: raw });
    } else if (!inHunk && (raw.startsWith("diff ") || raw.startsWith("index ") || raw.startsWith("--- ") || raw.startsWith("+++ "))) {
      lines.push({ kind: "meta", oldLine: null, newLine: null, text: raw });
    } else if (inHunk && raw.startsWith("+")) {
      additions++;
      lines.push({ kind: "add", oldLine: null, newLine: newLn++, text: raw });
    } else if (inHunk && raw.startsWith("-")) {
      deletions++;
      lines.push({ kind: "del", oldLine: oldLn++, newLine: null, text: raw });
    } else if (raw.startsWith("\\ No newline")) {
      lines.push({ kind: "meta", oldLine: null, newLine: null, text: raw });
    } else if (inHunk) {
      lines.push({ kind: "ctx", oldLine: oldLn++, newLine: newLn++, text: raw });
    } else if (raw.length > 0) {
      lines.push({ kind: "meta", oldLine: null, newLine: null, text: raw });
    }
  }
  return { additions, deletions, lines };
}
