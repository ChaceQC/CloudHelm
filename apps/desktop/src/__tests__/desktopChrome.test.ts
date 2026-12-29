import { describe, expect, it } from "vitest";
import { shouldBlockBrowserShortcut, shouldBlockDesktopContextMenu } from "../lib/desktopChrome";

function makeKey(init: KeyboardEventInit & { key: string }): KeyboardEvent {
  return new KeyboardEvent("keydown", init);
}

describe("desktopChrome 原生桌面端浏览器行为屏蔽", () => {
  it("空白区域与常规按钮屏蔽浏览器默认右键菜单，输入框保留编辑右键菜单", () => {
    const div = document.createElement("div");
    const btn = document.createElement("button");
    const input = document.createElement("input");
    const textarea = document.createElement("textarea");
    document.body.append(div, btn, input, textarea);

    expect(shouldBlockDesktopContextMenu(div)).toBe(true);
    expect(shouldBlockDesktopContextMenu(btn)).toBe(true);
    expect(shouldBlockDesktopContextMenu(input)).toBe(false);
    expect(shouldBlockDesktopContextMenu(textarea)).toBe(false);

    div.remove();
    btn.remove();
    input.remove();
    textarea.remove();
  });

  it("屏蔽浏览器刷新、打印、保存、缩放与历史前进后退，保留应用自身与文本编辑快捷键", () => {
    expect(shouldBlockBrowserShortcut(makeKey({ key: "F5" }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "r", ctrlKey: true }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "p", ctrlKey: true }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "s", ctrlKey: true }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "u", ctrlKey: true }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "=", ctrlKey: true }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "ArrowLeft", altKey: true }), true)).toBe(true);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "F12" }), true)).toBe(true);

    // 保留应用自身与标准编辑快捷键
    expect(shouldBlockBrowserShortcut(makeKey({ key: "c", ctrlKey: true }), true)).toBe(false);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "v", ctrlKey: true }), true)).toBe(false);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "k", ctrlKey: true }), true)).toBe(false);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "n", ctrlKey: true }), true)).toBe(false);
    expect(shouldBlockBrowserShortcut(makeKey({ key: "ArrowLeft", ctrlKey: true, altKey: true }), true)).toBe(false);
  });
});
