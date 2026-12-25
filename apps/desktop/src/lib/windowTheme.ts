import { invoke } from "@tauri-apps/api/core";

export function syncWindowTheme(theme: "light" | "dark"): void {
  if (typeof document !== "undefined") {
    document.documentElement.style.backgroundColor = "";
  }
  try {
    void invoke("set_window_theme", { theme }).catch(() => {});
  } catch {
    // 非 Tauri 预览环境忽略原生窗口主题同步
  }
}
