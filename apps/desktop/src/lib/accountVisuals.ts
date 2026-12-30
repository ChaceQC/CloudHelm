import type { HubError } from "../api";

const AVATAR_GRADIENTS: readonly string[] = [
  "linear-gradient(135deg, #3b82f6, #1d4ed8)",
  "linear-gradient(135deg, #14b8a6, #0f766e)",
  "linear-gradient(135deg, #8b5cf6, #6d28d9)",
  "linear-gradient(135deg, #f59e0b, #d97706)",
  "linear-gradient(135deg, #10b981, #047857)",
  "linear-gradient(135deg, #f43f5e, #be123c)",
  "linear-gradient(135deg, #0ea5e9, #0369a1)",
  "linear-gradient(135deg, #6366f1, #4338ca)",
];

const SAVED_SESSION_EXPIRED_CODES = new Set([
  "refresh_token_invalid",
  "refresh_token_expired",
  "refresh_token_revoked",
  "refresh_token_reused",
  "saved_session_unavailable",
  "authentication_required",
  "authentication_failed",
]);

function hashSeed(seed: string): number {
  let hash = 2166136261;
  for (let i = 0; i < seed.length; i += 1) {
    hash ^= seed.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

export function accountAvatarBackground(seed: string | null | undefined): string {
  const key = (seed ?? "").trim();
  if (!key) return AVATAR_GRADIENTS[0];
  return AVATAR_GRADIENTS[hashSeed(key) % AVATAR_GRADIENTS.length];
}

export function accountInitial(
  displayName?: string | null,
  username?: string | null,
): string {
  const name = (displayName ?? "").trim() || (username ?? "").trim();
  if (!name) return "用";
  return Array.from(name)[0].toUpperCase();
}

export function formatShortHubHost(baseUrl: string | null | undefined): string {
  const raw = (baseUrl ?? "").trim();
  if (!raw) return "";
  try {
    const parsed = new URL(raw);
    return parsed.host || raw;
  } catch {
    return raw.replace(/^https?:\/\//i, "").replace(/\/.*$/, "");
  }
}

export function isSavedSessionExpiredError(error?: HubError | null): boolean {
  if (!error) return false;
  if (error.status === 401) return true;
  return SAVED_SESSION_EXPIRED_CODES.has(error.code);
}
