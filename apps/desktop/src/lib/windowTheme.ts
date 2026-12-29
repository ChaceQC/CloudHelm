import { invoke } from "@tauri-apps/api/core";

export type ThemePreference = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

export const THEME_STORAGE_KEY = "cloudhelm-theme";
export const DARK_MEDIA_QUERY = "(prefers-color-scheme: dark)";
export const REDUCED_MOTION_MEDIA_QUERY = "(prefers-reduced-motion: reduce)";

export function preferredScrollBehavior(): ScrollBehavior {
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia(REDUCED_MOTION_MEDIA_QUERY).matches ? "auto" : "smooth";
  }
  return "smooth";
}

export function readThemePreference(): ThemePreference {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "light" || saved === "dark" || saved === "system") {
      return saved;
    }
  } catch {
    // 忽略本地存储读取异常，默认跟随系统主题
  }
  return "system";
}

export function saveThemePreference(pref: ThemePreference): void {
  try {
    localStorage.setItem(THEME_STORAGE_KEY, pref);
  } catch {
    // 忽略本地存储写入异常
  }
}

export function resolveTheme(pref: ThemePreference): ResolvedTheme {
  if (pref === "light" || pref === "dark") return pref;
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia(DARK_MEDIA_QUERY).matches ? "dark" : "light";
  }
  return "light";
}

export function syncWindowTheme(theme: ResolvedTheme): void {
  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.dataset.theme = theme;
    root.style.backgroundColor = "";
    root.style.colorScheme = "";
  }
  try {
    void invoke("set_window_theme", { theme }).catch(() => {});
  } catch {
    // 非 Tauri 预览环境忽略原生窗口主题同步
  }
}
