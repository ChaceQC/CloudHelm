/**
 * 桌面端原生交互收口：屏蔽浏览器自带菜单、刷新/打印/保存/缩放/前进后退快捷键以及拖拽跳转，
 * 同时保留输入框编辑菜单、已选中文本复制和自定义右键菜单。
 */

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA") return true;
  if ((target as HTMLElement).isContentEditable) return true;
  return Boolean(target.closest("input, textarea, [contenteditable=''], [contenteditable='true']"));
}

function hasNonEmptyTextSelection(): boolean {
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  return Boolean(selection && !selection.isCollapsed && selection.toString().trim().length > 0);
}

export function shouldBlockDesktopContextMenu(target: EventTarget | null): boolean {
  if (isEditableElement(target)) return false;
  if (hasNonEmptyTextSelection()) return false;
  return true;
}

export function shouldBlockBrowserShortcut(e: KeyboardEvent, isProduction = true): boolean {
  const key = e.key;
  const lower = key.toLowerCase();
  const primary = e.ctrlKey || e.metaKey;

  // F5 / F7（浏览器刷新与光标浏览）
  if (key === "F5" || key === "F7") return true;

  // 生产包禁用 F12 / Ctrl+Shift+I / Ctrl+Shift+J
  if (isProduction) {
    if (key === "F12") return true;
    if (primary && e.shiftKey && (lower === "i" || lower === "j")) return true;
  }

  // Alt+左/右（浏览器历史前进后退；不影响 Ctrl+Alt+左/右 多轨道切换）
  if (e.altKey && !primary && (key === "ArrowLeft" || key === "ArrowRight")) return true;

  if (!primary) return false;

  // 屏蔽浏览器刷新、打印、保存网页、查看源码、查找条
  if (lower === "r" || lower === "p" || lower === "s" || lower === "u") return true;

  // 屏蔽浏览器缩放快捷键
  if (key === "+" || key === "=" || key === "-" || key === "_" || key === "0") return true;

  return false;
}

export function installDesktopChromeGuards(
  isProduction = Boolean((import.meta as { env?: { PROD?: boolean } }).env?.PROD),
): () => void {
  const onContextMenu = (e: MouseEvent) => {
    if (e.defaultPrevented) return;
    if (shouldBlockDesktopContextMenu(e.target)) {
      e.preventDefault();
    }
  };

  const onKeyDown = (e: KeyboardEvent) => {
    if (e.defaultPrevented) return;
    if (shouldBlockBrowserShortcut(e, isProduction)) {
      e.preventDefault();
    }
  };

  const onWheel = (e: WheelEvent) => {
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
    }
  };

  const onDragOver = (e: DragEvent) => {
    e.preventDefault();
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
  };

  document.addEventListener("contextmenu", onContextMenu);
  window.addEventListener("keydown", onKeyDown, true);
  window.addEventListener("wheel", onWheel, { passive: false });
  window.addEventListener("dragover", onDragOver);
  window.addEventListener("drop", onDrop);

  return () => {
    document.removeEventListener("contextmenu", onContextMenu);
    window.removeEventListener("keydown", onKeyDown, true);
    window.removeEventListener("wheel", onWheel);
    window.removeEventListener("dragover", onDragOver);
    window.removeEventListener("drop", onDrop);
  };
}
