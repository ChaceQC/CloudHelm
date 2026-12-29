import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { CodeBlock, MarkdownView } from "../components/MarkdownView";
import { cloudhelmPrismTheme, normalizeCodeLanguage } from "../components/prismTheme";

const invokeMock = vi.fn<(...args: unknown[]) => Promise<unknown>>(async () => undefined);
const isTauriMock = vi.fn(() => false);

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
  isTauri: () => isTauriMock(),
}));

describe("MarkdownView、CodeBlock 与 prismTheme", () => {
  let windowOpenSpy: MockInstance;

  beforeEach(() => {
    invokeMock.mockReset();
    invokeMock.mockResolvedValue(undefined);
    isTauriMock.mockReset();
    isTauriMock.mockReturnValue(false);
    windowOpenSpy = vi.spyOn(window, "open").mockImplementation(() => null);
  });

  afterEach(() => {
    windowOpenSpy.mockRestore();
    vi.useRealTimers();
  });

  it("完整渲染 GFM 语义元素：h1-h6、行内样式、列表/任务列表、引用、分割线、表格与自动链接", () => {
    const markdown = [
      "# 一级标题",
      "## 二级标题",
      "### 三级标题",
      "#### 四级标题",
      "##### 五级标题",
      "###### 六级标题",
      "",
      "普通段落包含 **加粗文本**、*斜体文本*、~~删除线文本~~ 与 `inlineCode()`。",
      "",
      "> 这是一段引用说明",
      "",
      "---",
      "",
      "- 无序项甲",
      "- 无序项乙",
      "",
      "1. 有序第一步",
      "2. 有序第二步",
      "",
      "- [x] 已完成验收",
      "- [ ] 待补充截图",
      "",
      "| 服务 | 状态 |",
      "| --- | --- |",
      "| api | healthy |",
      "| web | ready |",
      "",
      "自动链接：https://cloudhelm.dev/docs/guide",
    ].join("\n");

    const { container } = render(<MarkdownView content={markdown} className="custom-md" />);

    expect(container.firstElementChild).toHaveClass("ch-md", "custom-md");

    // 语义 h1 - h6
    for (let level = 1; level <= 6; level += 1) {
      const heading = container.querySelector(`h${level}`);
      expect(heading).not.toBeNull();
      expect(heading).toHaveClass("ch-md-h", `ch-md-h${level}`);
    }
    expect(screen.getByRole("heading", { level: 1, name: "一级标题" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 6, name: "六级标题" })).toBeInTheDocument();

    // 加粗、斜体、删除线、行内代码
    expect(container.querySelector("strong")?.textContent).toBe("加粗文本");
    expect(container.querySelector("em")?.textContent).toBe("斜体文本");
    const delEl = container.querySelector("del.ch-md-del");
    expect(delEl?.textContent).toBe("删除线文本");
    expect(container.querySelector("code.ch-code-inline")?.textContent).toBe("inlineCode()");

    // 引用块与分割线
    expect(container.querySelector("blockquote.ch-md-quote")?.textContent).toContain("这是一段引用说明");
    expect(container.querySelector("hr.ch-md-hr")).not.toBeNull();

    // 无序、有序与任务列表
    expect(container.querySelectorAll("ul.ch-md-list").length).toBeGreaterThanOrEqual(2);
    expect(container.querySelector("ol.ch-md-list")).not.toBeNull();
    expect(screen.getByText("无序项甲")).toBeInTheDocument();
    expect(screen.getByText("有序第二步")).toBeInTheDocument();

    const checkboxes = Array.from(container.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'));
    expect(checkboxes).toHaveLength(2);
    expect(checkboxes[0].checked).toBe(true);
    expect(checkboxes[1].checked).toBe(false);

    // GFM 表格
    const table = container.querySelector(".ch-table-wrap table.ch-table");
    expect(table).not.toBeNull();
    expect(screen.getByRole("columnheader", { name: "服务" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "healthy" })).toBeInTheDocument();

    // GFM 自动链接
    const autoLink = screen.getByRole("link", { name: "https://cloudhelm.dev/docs/guide" });
    expect(autoLink).toHaveClass("ch-md-link");
    expect(autoLink).toHaveAttribute("href", "https://cloudhelm.dev/docs/guide");
    expect(autoLink).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("normalizeCodeLanguage 正确归一语言缩写，且 cloudhelmPrismTheme 将语法令牌绑定至 CSS 变量", () => {
    // 主题 CSS 变量映射
    expect(cloudhelmPrismTheme.plain).toEqual({
      color: "var(--syntax-plain)",
      backgroundColor: "var(--bg-pre)",
    });
    const styleColors = cloudhelmPrismTheme.styles.map(item => item.style.color);
    expect(styleColors).toEqual(
      expect.arrayContaining([
        "var(--syntax-comment)",
        "var(--syntax-keyword)",
        "var(--syntax-string)",
        "var(--syntax-number)",
        "var(--syntax-function)",
        "var(--syntax-type)",
        "var(--syntax-attr)",
        "var(--syntax-punctuation)",
        "var(--syntax-deleted)",
        "var(--syntax-inserted)",
      ]),
    );

    // 语言归一化映射
    expect(normalizeCodeLanguage(undefined)).toBe("text");
    expect(normalizeCodeLanguage("   ")).toBe("text");
    expect(normalizeCodeLanguage("plaintext")).toBe("text");
    expect(normalizeCodeLanguage("ts")).toBe("typescript");
    expect(normalizeCodeLanguage("language-mts")).toBe("typescript");
    expect(normalizeCodeLanguage("lang-py3")).toBe("python");
    expect(normalizeCodeLanguage("zsh")).toBe("bash");
    expect(normalizeCodeLanguage("shellsession")).toBe("bash");
    expect(normalizeCodeLanguage("yml")).toBe("yaml");
    expect(normalizeCodeLanguage("c++")).toBe("cpp");
    expect(normalizeCodeLanguage("Dockerfile")).toBe("docker");
    expect(normalizeCodeLanguage("ps1")).toBe("powershell");
    expect(normalizeCodeLanguage("jsonc")).toBe("json");
    expect(normalizeCodeLanguage("patch")).toBe("diff");
    expect(normalizeCodeLanguage(".rs {1,3}")).toBe("rust");
    expect(normalizeCodeLanguage("zig")).toBe("zig");

    // 验证 Highlight 实际渲染出的 pre 与语法 token 使用 CSS 变量
    const md = "```ts\n// 注释\nconst count = 42;\n```";
    const { container } = render(<MarkdownView content={md} />);

    expect(container.querySelector(".ch-md-code-lang")?.textContent).toBe("typescript");
    const pre = container.querySelector("pre.ch-md-code-pre");
    expect(pre).not.toBeNull();
    expect(pre?.getAttribute("style")).toContain("var(--syntax-plain)");
    expect(pre?.getAttribute("style")).toContain("var(--bg-pre)");

    const tokenSpans = Array.from(container.querySelectorAll("pre.ch-md-code-pre span[style]"));
    const stylesJoined = tokenSpans.map(span => span.getAttribute("style") ?? "").join(";");
    expect(stylesJoined).toContain("var(--syntax-comment)");
    expect(stylesJoined).toContain("var(--syntax-keyword)");
    expect(stylesJoined).toContain("var(--syntax-number)");
  });

  it("代码块头部显示语言标识，点击复制按钮调用 clipboard.writeText 并展示「已复制」反馈", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);

    const md = "```py\r\ndef greet():\r\n    return 'hi'\r\n```";
    const { container } = render(<MarkdownView content={md} />);

    expect(container.querySelector(".ch-md-code-lang")?.textContent).toBe("python");
    const copyBtn = screen.getByRole("button", { name: "复制" });
    await user.click(copyBtn);

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText).toHaveBeenCalledWith("def greet():\n    return 'hi'");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "已复制" })).toHaveClass("copied");
    });
  });

  it("maxCodeLines 超行时折叠代码，支持「展开全部 / 收起」切换，并支持行号展示", async () => {
    const user = userEvent.setup();
    const codeLines = [
      "const line1 = 1;",
      "const line2 = 2;",
      "const line3 = 3;",
      "const line4 = 4;",
      "const line5 = 5;",
      "const line6 = 6;",
    ];
    const md = ["```js", ...codeLines, "```"].join("\n");

    const { container, unmount } = render(<MarkdownView content={md} maxCodeLines={3} />);

    // 默认折叠，仅展示前 3 行
    expect(container.textContent).toContain("line1");
    expect(container.textContent).toContain("line3");
    expect(container.textContent).not.toContain("line4");
    const expandBtn = screen.getByRole("button", { name: "展开全部（共 6 行）" });
    expect(expandBtn).toHaveAttribute("aria-expanded", "false");

    // 点击展开后显示全部 6 行
    await user.click(expandBtn);
    expect(container.textContent).toContain("line4");
    expect(container.textContent).toContain("line6");
    const collapseBtn = screen.getByRole("button", { name: "收起" });
    expect(collapseBtn).toHaveAttribute("aria-expanded", "true");

    // 再次点击收起回到 3 行
    await user.click(collapseBtn);
    expect(container.textContent).not.toContain("line6");
    expect(screen.getByRole("button", { name: "展开全部（共 6 行）" })).toHaveAttribute("aria-expanded", "false");

    unmount();

    // 验证独立 CodeBlock 开启行号展示且不超过 maxLines 时不显示折叠按钮
    const { container: blockContainer } = render(
      <CodeBlock code={"a\nb\nc"} language="sh" maxLines={5} showLineNumbers />,
    );
    expect(blockContainer.querySelector(".ch-md-code-lang")?.textContent).toBe("bash");
    expect(Array.from(blockContainer.querySelectorAll(".ch-md-code-ln")).map(el => el.textContent)).toEqual([
      "1",
      "2",
      "3",
    ]);
    expect(blockContainer.querySelector(".ch-md-code-expand")).toBeNull();
  });

  it("streaming={true} 时对未闭合的反引号和波浪线围栏代码块进行容错补全渲染", () => {
    const unclosedBacktick = "正在输出代码：\n```ts\nexport const ready = true;";
    const { container, rerender } = render(<MarkdownView content={unclosedBacktick} streaming />);

    expect(container.querySelector(".ch-md-code-block")).not.toBeNull();
    expect(container.querySelector(".ch-md-code-lang")?.textContent).toBe("typescript");
    expect(container.querySelector("pre.ch-md-code-pre")?.textContent).toContain("export const ready = true;");

    // 未闭合波浪线围栏同样可容错渲染
    const unclosedTilde = "~~~py\nprint('streaming')";
    rerender(<MarkdownView content={unclosedTilde} streaming />);
    expect(container.querySelector(".ch-md-code-lang")?.textContent).toBe("python");
    expect(container.querySelector("pre.ch-md-code-pre")?.textContent).toContain("print('streaming')");

    // 已闭合围栏在 streaming={true} 下不产生多余围栏文本
    const closedFence = "```json\n{\"ok\": true}\n```";
    rerender(<MarkdownView content={closedFence} streaming />);
    expect(container.querySelector(".ch-md-code-lang")?.textContent).toBe("json");
    expect(container.querySelector("pre.ch-md-code-pre")?.textContent).not.toContain("```");
  });

  it("放行 http/https 安全外链（浏览器与 Tauri 双路径），拦截 javascript: 等危险协议且不注入原始 HTML <script>", async () => {
    const user = userEvent.setup();
    const md = [
      "[安全 HTTPS](https://cloudhelm.dev/docs)",
      "[安全 HTTP](http://127.0.0.1:19080/health)",
      "[危险脚本协议](javascript:alert(1))",
      "[危险数据协议](data:text/html,<script>alert(1)</script>)",
      "[危险文件协议](file:///etc/passwd)",
      "",
      "<script>window.__injected = true</script>",
      "<img src=\"x\" onerror=\"alert(1)\" />",
    ].join("\n\n");

    const { container } = render(<MarkdownView content={md} />);

    // 原始 HTML 标签不得被注入为可执行 DOM 元素
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();

    // 危险协议降级为普通 span，不渲染为 <a>
    const jsLabel = screen.getByText("危险脚本协议");
    expect(jsLabel.tagName).toBe("SPAN");
    expect(jsLabel.closest("a")).toBeNull();
    expect(screen.getByText("危险数据协议").closest("a")).toBeNull();
    expect(screen.getByText("危险文件协议").closest("a")).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();

    fireEvent.click(jsLabel);
    expect(windowOpenSpy).not.toHaveBeenCalled();
    expect(invokeMock).not.toHaveBeenCalled();

    // 非 Tauri 环境：点击 https 与 http 链接走 window.open 安全参数
    const httpsLink = screen.getByRole("link", { name: "安全 HTTPS" });
    const httpLink = screen.getByRole("link", { name: "安全 HTTP" });
    await user.click(httpsLink);
    expect(windowOpenSpy).toHaveBeenCalledWith(
      "https://cloudhelm.dev/docs",
      "_blank",
      "noopener,noreferrer",
    );
    await user.click(httpLink);
    expect(windowOpenSpy).toHaveBeenCalledWith(
      "http://127.0.0.1:19080/health",
      "_blank",
      "noopener,noreferrer",
    );
    expect(invokeMock).not.toHaveBeenCalled();

    // Tauri 原生环境：走 open_external_url 原生指令而非 window.open
    windowOpenSpy.mockClear();
    isTauriMock.mockReturnValue(true);
    await user.click(httpsLink);
    expect(invokeMock).toHaveBeenCalledWith("open_external_url", {
      url: "https://cloudhelm.dev/docs",
    });
    expect(windowOpenSpy).not.toHaveBeenCalled();
  });
});
