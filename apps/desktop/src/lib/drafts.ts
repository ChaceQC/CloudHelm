/**
 * 基于 sessionStorage 的轻量前端草稿工具。
 * 仅用于暂存非敏感的界面输入草稿（如代码编辑内容、表单文字、非敏感引用名），
 * 严禁将任何密钥、密码、私钥或凭据明文写入存储。
 */

const DRAFT_PREFIX = "cloudhelm:draft:";

function getSessionStorage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return null;
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function toStorageKey(key: string): string {
  return key.startsWith(DRAFT_PREFIX) ? key : `${DRAFT_PREFIX}${key}`;
}

/**
 * 将多个业务标识片段拼装为稳定的草稿键。
 * 空值片段会被忽略，非空片段会进行编码以避免分隔符冲突。
 */
export function makeDraftKey(...parts: Array<string | number | null | undefined>): string {
  const normalized: string[] = [];
  for (const part of parts) {
    if (part === null || part === undefined) continue;
    const text = String(part).trim();
    if (!text) continue;
    normalized.push(encodeURIComponent(text));
  }
  return normalized.join(":");
}

/**
 * 从 sessionStorage 读取指定草稿；无记录、存储不可用或解析失败时返回 null。
 */
export function readDraft<T>(key: string): T | null {
  if (!key) return null;
  const storage = getSessionStorage();
  if (!storage) return null;
  const fullKey = toStorageKey(key);
  try {
    const raw = storage.getItem(fullKey);
    if (raw === null) return null;
    return JSON.parse(raw) as T;
  } catch {
    try {
      storage.removeItem(fullKey);
    } catch {
      // 忽略清理异常
    }
    return null;
  }
}

/**
 * 将非敏感草稿写入 sessionStorage；隐私模式、禁用存储或配额不足时静默降级。
 */
export function writeDraft<T>(key: string, value: T): void {
  if (!key) return;
  if (value === undefined) {
    clearDraft(key);
    return;
  }
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    storage.setItem(toStorageKey(key), JSON.stringify(value));
  } catch {
    // 隐私模式或存储配额不足时静默忽略，不影响正常编辑
  }
}

/**
 * 清除指定键对应的本地草稿。
 */
export function clearDraft(key: string): void {
  if (!key) return;
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    storage.removeItem(toStorageKey(key));
  } catch {
    // 忽略存储异常
  }
}
