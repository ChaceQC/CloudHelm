# CloudHelm 桌面端 UI 与 UX 设计规范（Apple HIG）

> 修订日期：2026-12-29（Asia/Shanghai）
> 对应版本：`0.35.0` · `hub-api-r40` · `agent-session-stream-r1` · `named-r7`
> 适用范围：`apps/desktop`（Tauri 2 + React 19 + TypeScript，步骤六桌面端重构实现依据）

本文参照 [Apple Human Interface Guidelines](https://developer.apple.com/cn/design/human-interface-guidelines) 制定 CloudHelm 桌面端三栏对话工作台的视觉、布局、组件交互、无障碍与接口映射规范，覆盖浅色和深色双主题，并与步骤四落地的 `hub-api-r40` 协议保持字段一致。

---

## 一、设计原则与现状改造点

### 1.1 核心设计原则

1. **内容优先**：把窗口核心面积留给连续对话流、代码 Diff 和终端输出，去掉多余边框、重复导航和嵌套滚动画布。
2. **清晰的前中后层次**：用画布底色、卡片表面、半透明毛玻璃材质（侧边栏、顶栏、底部浮起输入区）和细分隔线区分区域层级，不堆砌重阴影。
3. **语义化色彩与双信号反馈**：用系统语义色表达运行、成功、警告、错误与子 Agent 状态；每个状态同时配图标或简短中文标签，不只靠颜色区分。
4. **高频直达、低频折叠**：默认日常视图聚焦提问、看代码改动、验收和发版推进；底层 HTTP 请求明细、账单对账、操作 ID、资源预留和原始 JSON 统一收入专家模式。
5. **全键盘与无障碍**：所有文本与语法高亮配色达到 WCAG AA（≥ 4.5:1），焦点样式全应用统一，常用操作支持快捷键，遵循系统减动效偏好。

### 1.2 现有样式与壳层痛点对照

盘点 `apps/desktop/src/styles/`（11 份全局 CSS + 4 份组件 CSS）与壳层组件后，步骤六重构重点解决以下 6 项问题：

| 现状问题 | 改造方案 |
| --- | --- |
| 任务页存在“全局侧边栏（212px）+ 任务列表栏（316px）”双左侧栏，固定占去 `528px` | 合并为单一可折叠左侧任务栏（`268px`），底部承接运维一级入口，把空间还给对话区和右侧检查器 |
| `.ch-conv-scroll-area` 写死 `max-height: 540px`，导致高分屏双层嵌套滚动 | 改为单条撑满主列高度的连续对话滚动流，取消内层固定限高 |
| `--text-faint` 在 `--bg-hover`（浅 4.32:1 / 深 4.43:1）与浅色画布（4.39:1）下低于 WCAG AA | 重新校准浅色/深色全量色板，全部文字、状态徽章与语法高亮色对均 ≥ 4.80:1 |
| 全仓无半透明材质（0 处 `backdrop-filter`）、无过渡动画（0 个 `@keyframes`）与减动效规则 | 顶栏、侧边栏、底部悬浮输入区和浮层启用柔和毛玻璃材质，补齐克制动效与 `prefers-reduced-motion` |
| `index.html` 内联写入 `style.colorScheme` 运行时从未清除，且主题不支持跟随系统 | 主题偏好升级为 `system / light / dark` 三态，监听系统配色变化并同步清除内联残留 |
| 焦点样式分裂（`.ch-palette-input` / `.ch-modal` 隐藏了轮廓），抽屉与命令面板缺少焦点陷阱 | 全局统一 `:focus-visible` 焦点环，为所有弹窗、抽屉和命令面板接入焦点陷阱 |

---

## 二、三栏布局与自适应规则

### 2.1 窗口框架与整体结构

Tauri 主窗口保持系统原生标题栏（默认 `1440×960`，最小 `1024×700`，通过 `set_window_theme` 同步 Windows 原生标题栏深浅色）。窗口内部自上而下分为顶栏、全局横幅区、三栏主工作区与底部状态栏：

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Topbar (44px, 半透明材质)                                                     │
│ [折叠左栏] [项目切换器 ▾]      [搜索或跳转命令  Ctrl+K]    [日常|专家] [状态] [主题] [刷新] [折叠右栏] │
├──────────────────────────────────────────────────────────────────────────────┤
│ GlobalBanners (仅异常/待核对写操作时出现，高风险置顶，其余折叠)                │
├──────────────────┬────────────────────────────────────────┬──────────────────┤
│ TaskThreadSidebar│ Main Stage (flex: 1, min 480px)        │ TaskContextRail  │
│ (268px, 可拖拽   │ ┌────────────────────────────────────┐ │ (320px, 可拖拽   │
│  220–360px,      │ │ SessionTrackBar (有子会话时出现)    │ │  260–420px,      │
│  折叠为 56px)    │ ├────────────────────────────────────┤ │  可完全收起)     │
│                  │ │ AgentThreadFeed (连续滚动对话流)    │ │                  │
│ [+ 新建任务]     │ │   正文居中限宽 760px                │ │ · 状态与快捷控制 │
│ [搜索框]         │ │   代码块/Diff/终端展宽至 960px      │ │ · 代码改动/接管  │
│ · 进行中 / 待输入 │ │                                    │ │ · 分支与合并队列 │
│ · ▸ 已收尾 (N)   │ ├────────────────────────────────────┤ │ · 交付/验收/人测 │
│ ──────────────── │ │ AgentComposer (悬浮毛玻璃输入区)    │ │ · 上下文占比/TPS │
│ 工作台 / 发布    │ │   上方: 待发排队条                  │ │ · 预算与费用条   │
│ 故障   / 设置    │ │   底部: 模型切选 · 上下文/TPS · 发送 │ │                  │
│ [用户账号胶囊]   │ └────────────────────────────────────┘ │                  │
├──────────────────┴────────────────────────────────────────┴──────────────────┤
│ Statusbar (28px)  ● 实时同步 · 刚刚                    [操作记录]   v0.35.0  │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 三栏尺寸与内容宽度

| 区域 | 默认宽度 | 可拖拽范围 | 折叠形态 | 宽度限制与内边距 |
| --- | --- | --- | --- | --- |
| 左侧任务栏（`TaskThreadSidebar`） | `268px` | `220px – 360px` | `56px` 图标窄条 | 宽态左右内边距 `12px`，窄态图标居中 `40×36px` |
| 中间主对话区（Main Stage） | `1fr` | 随左右栏自适应 | 不可折叠 | 最小 `480px`；常规左右内边距 `24px`，窄屏 `16px` |
| 对话正文列（Prose） | 居中自适应 | — | — | `max-width: 760px`（`--content-prose-max`） |
| 代码块 / Diff / 表格 / 终端卡 | 居中展宽 | — | — | `max-width: 960px`（`--content-wide-max`），超出主列宽时贴合内边距 |
| 右侧检查器（`TaskContextRail`） | `320px` | `260px – 420px` | `0px` 完全收起 | 内部卡片间距 `12px`，左右内边距 `14px` |
| 顶栏 / 底部状态栏 | 高度 `44px` / `28px` | 固定高度 | 不可折叠 | 顶栏右侧动作组间距 `8px`，按钮高度 `28px` |

- **空态新建页**：点击「新建任务」或当前无选中任务时，中间主舞台切换为 `NewTaskEmptyStage`，右侧检查器默认自动收起；提交创建后自动展开右侧检查器（前提是视口满足三栏断点且用户未手动锁死折叠）。
- **拖拽与记忆**：左右两栏分隔线复用 `ResizablePane` 交互（拖拽热区 `6px`，视觉细线 `1px`，悬停高亮为 `--accent-border`，键盘焦点支持 `ArrowLeft`/`ArrowRight` 每次 `±16px`、`Home` 复位默认宽度）。状态分别持久化到 `localStorage`：
  - `cloudhelm-sidebar-width`、`cloudhelm-sidebar-collapsed`
  - `cloudhelm-inspector-width`、`cloudhelm-inspector-collapsed`

### 2.3 与其他全局模块的导航衔接

左侧栏底部固定 4 个一级模块入口，取代旧版独立的第二条侧边栏：

1. **工作台（`inbox`）**：带待处理角标（有活跃故障用危险红，其余用警告橙）。
2. **发布与环境（`deploy`）**：带待批计划与缺配置角标；内部保留「环境列表 / 版本库 / 服务器节点」子页签。
3. **故障（`incidents`）**：带活跃故障红标；内部保留「故障列表 + 4 视图详情」双栏。
4. **设置（`settings`）**：未连接 Hub 时也可进入；内部保留「当前项目（基本与自动化、代码仓库、成员与权限） / 全局与诊断（模型配置、连接与诊断）」。

- **合并队列入口**：从右侧检查器「分支与合入」卡片、任务栏头部快捷入口或 `Ctrl+K` 命令面板进入项目合并队列视图，不再在任务对话页顶部占一行二级页签栏。
- **切出与切回任务对话**：切到工作台、发布与环境、故障或设置时，左侧栏保持同一套外壳（顶部「任务」或任意任务行点击即可一键切回对话工作台，已打开的会话滚动位置与输入草稿不丢失），右侧检查器自动隐藏，把全部右侧宽度交还给业务面板。
- **登录页**：未连接或会话失效时隐藏三栏与状态栏，居中显示登录卡片（`min(460px, 100%)`）。

### 2.4 响应式断点

Tauri 最小窗宽为 `1024px`，响应式规则聚焦桌面常见窗口尺寸，全部通过 JS `ResizeObserver` + CSS 类协同生效：

| 窗口宽度 | 左侧任务栏 | 中间主对话区 | 右侧检查器 | 折叠/展开交互 |
| --- | --- | --- | --- | --- |
| `≥ 1360px` | 默认展开（`268px`） | `1fr`（`≥ 772px`） | 默认展开（`320px`） | 左右两栏可独立折叠、拖拽，刷新后恢复用户偏好 |
| `1120px – 1359px` | 默认展开（`268px`） | `1fr`（`≥ 852px`） | **自动收起** | 点顶栏右栏按钮以右侧浮层抽屉拉出（`320px` + 轻遮罩），按 `Esc` 或点击遮罩关闭 |
| `1024px – 1119px` | **自动折叠为 `56px` 窄条** | `1fr`（`≥ 968px`，内边距 `16px`） | **自动收起** | 左右两栏均支持点顶栏按钮以覆盖浮层临时展开，不挤压主对话区 |

- 窗口从窄拉宽跨越断点时，仅恢复“因缩窄而自动收起”的栏位，不覆盖用户主动点击折叠的偏好。

### 2.5 层级（`z-index`）

沿用现有 6 档层级并保持与弹层 `Escape` 栈一致：

| 层级变量 | 数值 | 用途 |
| --- | --- | --- |
| `--z-sticky` | `10` | 顶栏、轨道切换条、悬浮输入区、表格吸顶表头 |
| `--z-popover` | `40` | 项目切换下拉、模型/推理强度菜单、指标悬停详情卡、任务更多菜单 |
| `--z-drawer` | `60` | 右侧通用抽屉（`DrawerHost`）、操作记录中心（`ReceiptCenter`）、窄屏浮层侧栏/检查器 |
| `--z-toast` | `70` | 右下角操作反馈条（`ReceiptToast`，高风险错误走 `calc(var(--z-modal) + 1)`） |
| `--z-modal` | `80` | 确认弹窗、人工接管/部署审批弹窗、`CommandPalette`（放弃修改二次确认走 `+12`） |
| `--z-tooltip` | `9999` | 折叠窄栏图标提示与快捷说明 |

---

## 三、色彩、材质、字体与间距系统

### 3.1 色彩层次与对比度要求

浅色与深色两套配色采用 Apple 系统级中性灰底色配高清晰蓝/绿/橙/红/紫语义色，全部变量见第六章：

- **表面阶梯**：
  - 浅色：画布 `#f5f5f7` → 侧边栏 `#f2f2f7` → 卡片表面 `#ffffff` → 悬停 `#eaeaef`。
  - 深色：画布 `#141416` → 侧边栏 `#18181b` → 卡片表面 `#1c1c1e` → 次级表面 `#232327` → 悬停 `#2c2c30`。
- **强调色与状态色**：
  - 主强调色 / 运行中（`info`）：浅色 `#0066cc` / `#0055b8`，深色 `#006ee6` / `#7cc0ff`。
  - 成功（`success`）：浅色 `#146c36`，深色 `#5ee086`。
  - 警告 / 等待输入（`warn`）：浅色 `#9a4d00`，深色 `#ffc252`。
  - 错误 / 停止 / 删除（`danger`）：浅色 `#b82219`，深色 `#ff857d`。
  - 子 Agent 专属标识（`subagent`）：浅色 `#6d28d9`，深色 `#c4a1ff`。
- **对比度门槛**：
  - 所有正文、次级文本、辅助标签（含 `--text-faint` 在画布/侧栏/悬停态上）、状态徽章、按钮文字、Diff 行文字及 Prism 代码高亮色均实算 ≥ **4.80:1**（高于 WCAG AA 4.5:1 门槛）。
  - 焦点环与非文本状态边界 ≥ **3.0:1**。

### 3.2 材质分层与降级

用 4 层材质建立桌面原生景深感，控制模糊面积避免长列表滚动掉帧：

| 层次 | 作用区域 | 浅色表面 | 深色表面 | 效果与边线 |
| --- | --- | --- | --- | --- |
| L0 画布层 | 窗口底板、对话区背景 | `#f5f5f7` | `#141416` | 纯色，保证滚动性能 |
| L1 分组表面层 | 检查器卡片、工具折叠卡、内联状态卡 | `#ffffff` | `#1c1c1e` | `1px solid var(--border-subtle)` + `--shadow-inset-hairline` |
| L2 毛玻璃材质层 | 顶栏、左侧任务栏、底部浮起输入区、下拉菜单 | `rgba(255,255,255,0.78–0.90)` / 侧栏 `rgba(242,242,247,0.78)` | `rgba(28,28,30,0.78–0.86)` / 侧栏 `rgba(24,24,27,0.78)` / 浮层 `rgba(35,35,39,0.90)` | `backdrop-filter: blur(18px) saturate(160%)` + `1px` 细边 + `--shadow-sm` / `--shadow-md` |
| L3 模态浮层 | 弹窗、命令面板、右侧抽屉 | `#ffffff` + `rgba(29,29,31,0.36)` 遮罩 | `#1c1c1e` + `rgba(0,0,0,0.64)` 遮罩 | 遮罩叠 `blur(6px)`，弹层配 `--shadow-lg` |

- **降级规则**：
  - 不支持 `backdrop-filter` 或开启高对比度模式（`prefers-contrast: more`）时，L2 自动回退为对应不透明底色（`--bg-sidebar` / `--bg-surface`）并将细边提升到 `--border-strong`。
  - 滚动对话流内部卡片禁止使用 `backdrop-filter`，避免 WebView2 合成层过重。

### 3.3 主题切换机制（含现有缺陷修复）

- **三态偏好**：`themePreference` 支持 `"system" | "light" | "dark"`（默认 `"system"`），写入 `localStorage["cloudhelm-theme"]`；若老用户本地已存 `"light"` 或 `"dark"` 直接沿用。顶栏提供「浅色 / 深色 / 跟随系统」切换入口（点击可在三态循环或通过菜单直选）。
- **实时跟随系统**：`system` 模式下监听 `window.matchMedia("(prefers-color-scheme: dark)")` 的 `change` 事件，得出 `resolvedTheme`（`"light" | "dark"`），同步写入 `document.documentElement.dataset.theme = resolvedTheme` 并调用 `syncWindowTheme(resolvedTheme)` 更新 Windows 原生标题栏。
- **修复现有内联样式卡死**：
  - `apps/desktop/index.html` 首屏防白屏底色同步更新为 `#f5f5f7`（浅）与 `#141416`（深）；
  - `windowTheme.ts` 在同步主题时清除 `document.documentElement.style.colorScheme = ""`（与 `backgroundColor = ""` 一同清除），改由 `tokens.css` 中的 `color-scheme: light | dark` 生效，避免切换主题后滚动条和原生表单控件卡在初始主题。

### 3.4 字体、字号、行高与字重

- **字体栈**：
  - 无衬线（`--font-sans`）：`"Segoe UI Variable Text", "Segoe UI", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", sans-serif`
  - 等宽代码（`--font-mono`）：`"Cascadia Code", "JetBrains Mono", "SF Mono", Consolas, monospace`
- **排版阶梯**：

| 角色 | 字号变量 | 尺寸 | 行高变量 | 行高 | 字重 | 使用场景 |
| --- | --- | --- | --- | --- | --- | --- |
| 启动页主标题 | `--text-2xl` | `24px` | `--leading-tight` | `1.25` | `600` | 空态「要在 `<项目名>` 中构建什么？」 |
| 页面 / 弹窗标题 | `--text-xl` | `20px` | `--leading-tight` | `1.25` | `600` | Markdown H1、弹窗与抽屉主标题 |
| 区块标题 | `--text-lg` | `17px` | `--leading-snug` | `1.35` | `600` | Markdown H2、任务标题、空态标题 |
| 小节标题 | `--text-md` | `15px` | `--leading-snug` | `1.35` | `600` | Markdown H3、检查器分组标题 |
| 对话与正文 | `--text-base` | `14px` | `--leading-relaxed` | `1.65` | `400` | 对话正文、用户消息、表单输入、列表主标题（列表行高用 `1.35`） |
| 控件与代码 | `--text-sm` | `13px` | `--leading-code` | `1.55` | `400/500` | 代码块、Diff、终端输出、按钮与侧栏任务行 |
| 辅助标签与指标 | `--text-xs` | `12px` | `--leading-normal` | `1.5` | `400/500` | 状态胶囊、时间戳、上下文与 TPS 状态行、表头 |
| 紧凑角标 | `--text-2xs` | `11px` | `--leading-tight` | `1.25` | `600` | 侧栏未读角标、快捷键帽（`Ctrl K`）、行号 |

- **数字对齐**：上下文 Token 数、占比百分比、TPS、`+N -M` 代码增删行数、耗时（`ms`/`s`）、预算与费用金额一律应用 `font-variant-numeric: tabular-nums`，流式刷新时不横向抖动。
- **Markdown 排版修正**：标题改用语义化 `<h1>`–`<h6>`，正文统一使用 `--text-primary`（旧版用 `--text-secondary` 导致阅读偏淡），段落间距 `10px`，列表项间距 `4px`。

### 3.5 间距、圆角与动效

- **间距网格**：以 `4px` 为基准步进（`--space-1: 4px` 至 `--space-8: 32px`）；组件内边距常用 `8px` / `12px` / `16px`，卡片间隔 `12px`，对话回合间隔 `20px`。
- **圆角阶梯**（前 4 档沿用现有 `4/6/8/12px`，避免影响既有页面卡片比例）：
  - `--radius-xs: 4px`（行内代码、快捷键帽、小角标）
  - `--radius-sm: 6px`（按钮、输入框、列表选中行、轨道胶囊）
  - `--radius-md: 8px`（工具卡、子 Agent 卡、检查器卡片、代码块）
  - `--radius-lg: 12px`（底部悬浮输入区、空态居中输入框、弹窗）
  - `--radius-xl: 16px`（登录主卡片、命令面板）
  - `--radius-full: 9999px`（状态点、状态胶囊、分段切换按钮）
- **动效曲线与节奏**：
  - 统一标准缓动 `--ease-standard: cubic-bezier(0.2, 0, 0, 1)`。
  - 微交互（按钮悬停、菜单项、开关）：`120ms`。
  - 折叠展开（工具卡、思考区、已收尾任务组）：`180ms`。
  - 面板与抽屉滑入/宽度折叠：`220ms`。
  - 运行态动画：仅保留两处轻量循环动画——运行中状态点 `1.8s` 轻呼吸透明度（`1 → 0.45 → 1`），以及流式文本末尾 `1.0s` 细竖线光标闪烁（`2px × 1.1em`，`--accent`）；所有动画在 `prefers-reduced-motion: reduce` 下停止。

---

## 四、核心页面与组件交互规范

### 4.1 空态居中启动页（`NewTaskEmptyStage`）

点左侧栏「新建」或项目尚无选中任务时在主舞台居中呈现（最大宽度 `760px`，垂直视觉重心偏上约 `38%`）：

1. **标题区**：主标题「要在 `<项目名>` 中构建什么？」，下方一行紧凑灰字展示当前默认仓库、分支和生效默认模型名。
2. **居中大输入框**：圆角 `12px`（`--radius-lg`），毛玻璃白/深底 + `1px` 边框 + `--shadow-md`，聚焦态切换为 `--accent-border` + 柔和光晕；
   - 第一行可选单行标题框（不填时提交自动截取正文首行前 60 字作为 `title`），主区域多行 `textarea`（初始 3 行，自动增高至 10 行，占位符「描述目标、改动范围或要排查的问题…」）；
   - 右下角主发送按钮「开始构建」（`Ctrl/Cmd+Enter` 触发，输入为空或缺少一步建任务所需权限 `task.command`、`project.manage`、`workspace.write`、`fact.archive`、`operation.query` 时禁用并提示原因）。
3. **底部轻选条**（紧贴输入卡下方单行换行排列）：
   - **代码来源**：下拉选已登记仓库与分支/基准提交（多仓库时可切换，支持勾选「跟随最新提交」`follow_latest`）；
   - **生效模型**：显示项目当前生效默认模型（来自 `effective_default`）及协议简标；由于 `hub-api-r40` 的 `POST /api/projects/{project_id}/project-tasks`（`CreateProjectTask`）按项目生效默认模型启动且禁止额外字段，点开此胶囊可查看可用模型列表，有管理权限时支持「设为项目默认模型配置」，或在任务启动后直接在底部对话栏用 `model_override` 切换；
   - **预算上限**：显示默认金额与币种（如 `$10 USD`），点击弹出紧凑数值 + 快捷档位（`5 / 10 / 20 / 50`）；
   - **高级选项**（默认折叠胶囊）：展开后配置目标合入分支（`target_branch`）、人工测试策略（`human_test` + `skip_allowed`）、可写路径 Glob（`writable_globs`），以及专家模式下的「导入原始 JSON 声明」弹窗入口（走 `POST /api/projects/{project_id}/tasks`，检查 `task.command` 权限）。
4. **冷启动提示**：若项目尚未配置 AI 模型或未导入代码仓库，在输入框上方展示单行行内引导条（带直达「设置 → 模型配置 / 代码仓库」按钮），避免填完表单提交才报错。

### 4.2 左侧任务栏（`TaskThreadSidebar`）

自上而下分为 4 个区域：

1. **顶部操作栏**：
   - 「+ 新建任务」主按钮（整宽轻强调风格）与紧凑搜索框（`250ms` 防抖，命中 `task_id` 与 `title`，清空按钮在有值时出现）。
2. **进行中 / 等待输入任务组**（对应 `state=active`，即非 `completed`/`cancelled` 的全部任务）：
   - 每条任务行高度自适应两行（内边距 `8px 10px`，圆角 `6px` `--radius-sm`）：
     - **第一行**：左为 `8px` 状态点（进行中 `active` 蓝色呼吸点；草稿 `draft` 中性灰静态点；`waiting_input` 或有 `attention` 琥珀点；`paused` 灰点；`failed` 红点）+ 单行截断标题（`font-weight: 500`）+ 右侧紧凑相对时间（如 `3m`、`2h`）。
     - **第二行**：左侧为状态或 `attention` 简短标签（如「等待回复」「待验收」「冲突」），右侧为等宽轻量统计：有代码改动时显示 `+lines_added -lines_removed`（绿/红），有子 Agent 时显示子 Agent 图标与数量（`active_subagent_count > 0` 时高亮紫色/蓝色计数，如 `2 运行`）。
   - 选中行使用 `--bg-selected` 背景 + 左侧 `3px` 圆角强调条；右键或悬停右侧「…」打开快捷菜单（暂停/继续、取消、删除）。
   - 列表底部有 `next_cursor` 时显示「加载更多」按钮。
3. **折叠「已收尾（N）」任务组**：
   - 默认折叠，标题行显示右向/下向小三角 + 「已收尾」 + `completed` 与 `cancelled` 总数；展开后按需分页加载已收尾任务，视觉字色降一级（`--text-secondary`），状态点区分绿色完成与灰色已取消。
4. **底部运维导航与账号区**（以 `1px` 分隔线固定吸底）：
   - 4 个紧凑单行入口：**工作台**、**发布与环境**、**故障**、**设置**（各自保留实时待办角标）；
   - 最底一行显示当前用户头像与名称（点击查看连接/退出/配对码菜单）。
   - 折叠为 `56px` 窄条时，保留「新建」「搜索」「任务列表」「工作台」「发布与环境」「故障」「设置」与用户头像图标，全部带右侧 Tooltip。

### 4.3 子 Agent 轨道切换条（`SessionTrackBar`）

仅当当前任务存在子会话（`parent_session_id !== null`）或专员会话（`session_kind === "specialist"`）时，吸顶显示在主对话流顶部（高度 `40px`，底部 `1px` 分隔线，横向可滚动不换行）：

- **排序规则**：主会话（`session_kind === "primary"`）始终固定在最左；其后按创建时间列出所有子会话与专员会话。
- **胶囊结构**：状态点 + 类型图标（主会话 / 隔离写分支图标 / 只读放大镜图标 / 专员盾牌图标）+ 会话短标题（无标题时回退角色中文名，超过 `18` 字截断并在 Tooltip 展示完整名）。
- **状态与交互**：
  - 运行中子会话状态点轻呼吸；进入 `waiting_input` 时点亮琥珀点提示有新进展；
  - 点击胶囊立即切换当前主舞台订阅的 `session_id`，自动记住上一个轨道的滚动位置和未发送输入草稿；
  - 切换到子会话时，轨道条右侧显示轻量「返回主会话」快捷按钮；未完结的只读子会话（`subagent_readonly`）支持经 `/messages` 继续追问（只读表示不改工作区代码），已完结会话（`state === "completed"` 或任务终态）底部输入框置为只读提示，禁止发送。

### 4.4 连续对话流（`AgentThreadFeed`）

整列单层纵向滚动，取消一切按 Run 编号切分的“第 1 轮 / 第 2 轮”横条，按时间线顺序无缝拼接持久化历史（`/timeline`）与实时流（`/stream`）：

| 对话项类型 | 视觉样式与布局 | 状态与交互 |
| --- | --- | --- |
| **用户消息**（`user_message`） | 居中限宽 `760px`；浅强调底（`--accent-soft`）+ `1px` 浅蓝边框 + 圆角 `12px`，顶部小标签显示发送人（默认「你」，子会话首条由父会话派发时显示「主会话指派」）与时间，正文完整走 `MarkdownView` | 支持复制全文；长消息不截断 |
| **运行中引导**（`steer_message`） | 同用户消息容器，左上角额外加「引导」胶囊；若 `interrupt_streaming=true` 追加「已打断输出」徽标 | 让用户明确看到纠偏在哪个工具节点后生效 |
| **思考过程**（`thinking` / `thinking_delta`） | 浅灰细左边框（`2px solid var(--border-strong)`）折叠块；流式生成中默认展开并限高 `160px` 自动滚底，生成结束后自动折叠为单行「思考过程 · 约 N 字（点击展开）」 | 展开后使用 `--text-secondary` 与 `MarkdownView` 渲染 |
| **Agent 正文**（`assistant_text` / `text_delta`） | 直接落于画布上（不套多余外框，符合 Apple 内容优先原则），居中限宽 `760px`，代码块/表格自动破栏至 `960px`；流式尾部显示细竖线闪烁光标 | 悬停右上角浮现「复制 Markdown」按钮 |
| **工具调用卡**（`tool_call`） | 见 4.6 节；同一轮连续多个只读工具可紧邻排布，保持清晰单行节奏 | 默认折叠，点击原地展开完整 IO |
| **子 Agent 事件卡**（`subagent_event`） | 见 4.7 节；内嵌在主会话调用处 | 点击直达子轨道 |
| **内联流中动作卡** | 任务产生验收报告、需要人工测试、合并队列待审、需要确认人工交还或生成只读完成报告时，在对话流底部按状态插入一张结构化动作卡（居中 `760px`） | 提供直接操作按钮（查看报告、开启隔离预览、提交人测结论、批准合入、推送远端、展开右侧详情），操作完成后自动转为简洁已处理状态卡 |
| **瞬时重试 / 截断提示** | `request_started` 带 `model_request_retry:...` 时显示柔和单行重试条（原因、第几次、等待毫秒）；遇到 `truncated` 帧提示流事件过多并引导点「重新加载完整时间线」 | 重试恢复后自动收起为次要记录 |

- **自动吸底与滚动控制**：
  - 用户处于底部 `64px` 范围内时，新流式分片经 `requestAnimationFrame` 合帧平滑跟随滚动；
  - 用户向上翻阅历史超过 `64px` 时立刻停止强制拉回，在输入区上方居中浮现半透明胶囊「回到底部」（有新输出时带蓝点提示）。
- **历史分页加载**：后端 `/timeline` 按 `turn_seq > after` 升序分页。首次进入会话从 `after=0` 顺序拉取（若 `has_more === true` 持续按 `after=next_cursor` 追齐尾部）后定位到底部；超长会话在前端通过内存窗口或虚拟列表按需向上展开更早的已缓存片段，滚动时保持可视位置不跳动。

### 4.5 Markdown 与代码语法高亮（`MarkdownView`）

全对话所有文本统一使用重构后的 `MarkdownView`（`react-markdown` + `remark-gfm` + `prism-react-renderer`）：

- **GFM 全支持**：标题（语义 `h1–h6`）、加粗/斜体/删除线、有序/无序/任务列表、引用块、水平分隔线、表格（横向可滚动 + 斑马纹底色）、自动链接。
- **代码块**：
  - 顶部 `32px` 头部栏显示规范语言名（如 `typescript`、`python`、`diff`，缺省显示 `text`）与「复制」按钮（复制后 1.5s 显示绿色勾与「已复制」）；
  - 语法高亮主题直接绑定第六章的 `--syntax-*` CSS 变量，切换浅色/深色主题瞬时生效，不需要重建高亮树；
  - 超出 28 行且非用户手动展开的代码块在工具卡片中可按需切换「展开全部 / 收起」，正文代码块默认完整展示、横向滚动。
- **流式未闭合代码块容错**：检测到奇数个 ```` ``` ```` 围栏且处于流式状态时，在末尾临时补全闭合围栏渲染高亮，避免整段流式代码退化成普通文本闪烁。
- **安全外链**：仅允许打开 `http://` 与 `https://` 协议链接，点击经 Tauri `open_external_url` 唤起系统默认浏览器；禁用 `javascript:` 等危险协议，不启用原始 HTML 注入。

### 4.6 可展开工具卡片（`ToolCallCard`）

每个工具调用占一条紧凑卡片（默认居中 `760px`，展开 `diff` / `terminal` / `code` / `search` 时平滑展宽至 `960px`）：

- **折叠头（单行，高 `36px`）**：
  - 左侧：折叠箭头 + 工具类型图标 + 工具中文动作名 + 单行关键参数摘要（如文件路径 `apps/desktop/src/App.tsx`、命令 `npm run test`、搜索词 `"hub_subscribe"`）；
  - 右侧：执行状态（`streaming`/`executing` 蓝色脉冲点 + 「执行中」；`returned` 且 `ok=true` 绿勾；`ok=false` 红叉；`retry` 橙色重试；`deferred` 灰钟）+ 等宽耗时（如 `1.4s` / `82ms`）。
- **按需加载完整 IO**：
  - 展开时先立即显示时间线/流里已有的脱敏预览（`arguments_summary` / `output_summary`），零白屏等待；
  - 当 `has_full_io === true` 时，自动（或针对超大输出提供「加载完整内容」）请求 `GET /api/tasks/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}` 获取 `AgentToolIoView`（`arguments` 与 `output`），加载中显示局部骨架条，失败展示内联重试按钮；
  - 当 `truncated === true` 时，在展开区底部显示一行淡黄提示：「内容超过单侧 62 KiB（63488 字节）上限，已展示脱敏后的主要部分」。
- **6 种 `display_kind` 专属展开视图**：

| `display_kind` | 适用典型工具 | 展开区排版与交互 |
| --- | --- | --- |
| `diff` | `workspace.apply_patch`、`workspace.create_file`、`workspace.delete_file` | 顶部文件路径 + 操作类型（新建/修改/删除）+ `+N -M` 行统计 + 复制新代码按钮；主体为带行号槽（`--diff-*-gutter`）的红绿行内 Diff |
| `terminal` | `sandbox.exec`、`workspace.run_test`、`workspace.run_lint`、`workspace.environment_logs` | 固定深色终端表面（`--term-bg`），顶部展示完整命令、工作目录、退出码胶囊（`0` 绿 / 非 `0` 红）与耗时，支持「自动换行」切换与一键复制；主体连续呈现完整 `stdout` 与 `stderr`（`stderr` 左侧加淡红边条区分） |
| `code` | `workspace.read_file`、`workspace.diff`、`workspace.repo_map`、`web.fetch` | 顶部文件路径/URL 与行号范围（如 `L1–L120`），主体用 Prism 按文件后缀语法高亮并带左侧行号 |
| `search` | `workspace.search`、`web.search` | 顶部展示查询词、路径过滤与总命中数；按文件分组折叠列出匹配行号与关键词高亮片段（`web.search` 按标题 + 摘要 + 可点击外链卡片展示） |
| `subagent` | `subagent.spawn`、`send`、`status`、`wait`、`integrate`、`cancel` | 展示子 Agent 目标/状态摘要、涉及子会话标签与合并变更文件列表，提供「切换到子会话」跳转按钮 |
| `json` | `task.read`、`workspace.status`、`build.request`、`workspace.submit_candidate` 等 | 上下或双栏展示格式化的脱敏入参（`arguments`）与输出（`output`）高亮 JSON，带「复制 JSON」按钮 |

- **专家补充**：开启专家模式时，工具卡展开区底部多出一行等宽元信息：`tool_call_id`、`action`、`operation_id`（有值时可直接点击打开操作核对抽屉）。

### 4.7 子 Agent 进度卡（`SubagentCard`）

当主会话派发、唤醒或合并子 Agent 时，在主对话流中以独立结构化卡片展示（居中 `760px`，左边框带 `3px` 紫色 `--subagent-dot` 强调标识）：

- **卡片头部**：子 Agent 标题 + 类型徽标（「隔离写」带分支名 / 「只读」）+ 实时状态胶囊（同步自 `TaskAgentSummary.sessions`；前端收到 `display_kind === "subagent"` 的 `tool_result` 或 `sync-r1` 的 `tasks` 事件时静默刷新 `agent-summary` 与 `/timeline`，同时兼容处理预留的 `subagent` 流帧）。
- **卡片主体**：
  - 运行中：展示当前状态、最近活动时间与最新一步工具/进度摘要；
  - 已完成阶段（`waiting_input` / `completed`）：用 `MarkdownView` 渲染简短结果摘要；若已触发 `integrated` 事件，列出合并的改动文件列表与提交短 SHA；若发生冲突，用警告样式标出冲突文件路径。
- **底部动作**：
  - 「查看完整对话」：一键切到该子会话轨道；
  - 「继续发消息」：切到该子会话并自动聚焦底部输入框；
  - 运行中提供「停止子会话」按钮（调用该子会话的 `POST /stop`，带二次确认防误点）。

### 4.8 常驻底部输入框（`AgentComposer`）

吸底悬浮在主对话流底部（居中限宽 `760px`，外边距 `0 24px 16px`，L2 毛玻璃材质 + `12px` 圆角 `--radius-lg` + `--shadow-md`）：

1. **上方待发队列条**（仅当 `pending_inputs.length > 0` 时紧贴输入卡上方展开，最多直接显示 3 条，超出滚动）：
   - 每条待发项显示：模式徽标（「排队」中性灰 / 「引导」强调蓝 / 「引导·打断」琥珀橙）+ 单行截断消息正文 + 可选模型覆盖短标 + 右侧 3 个行内按钮：
     - **编辑**：切为行内文本框或载入编辑框，保存调 `PATCH /messages/{input_id}`；
     - **转引导**（仅 `mode === "queue"` 显示）：一键调 `PATCH` 改为 `mode: "steer"`；
     - **撤回**：调 `DELETE /messages/{input_id}` 移除。
2. **输入正文区**：
   - 自动增高多行文本框（最小 `44px`，最大 `200px`，超出内部滚动）；
   - 空闲态占位符：「继续对话、补充需求或提问…（Enter 发送，Shift+Enter 换行）」；
   - 运行态占位符：「输入消息以加入队列，或切换为「引导」立即纠偏…」。
   - 按会话维度自动把未发送草稿保存在内存/`sessionStorage`，切换子会话或去查发布页回来不会丢字。
3. **底部控制与实时指标栏**（单行左右分布，最小高度 `36px`）：
   - **左侧**：
     - **模型与参数切选胶囊**：显示当前模型名 + 推理强度（如 `gpt-5 · high`），点击弹出轻量菜单选择同会话后续请求的 `model_config_id`、`model_name`、`reasoning_effort` 与 `service_tier`（变更作为下次 `/messages` 的 `model_override` 发送，不需要开新会话）；
     - **实时上下文与速度指标**：等宽紧凑文本，格式如 `42.6k / 128k (33%) · 68.4 tok/s`。无数据时显示 `—`；占用 ≥ `75%` 切换警告色，≥ `90%` 切换危险色。鼠标悬停或键盘聚焦弹出明细卡：输入 Token、缓存命中 Token 与命中率、输出 Token、首字耗时（`ttft_ms`）、生成耗时（`generation_ms`）。
   - **右侧**：
     - **空闲态**（`idle` / `waiting_input` / `paused` / `failed`）：主蓝「发送」按钮；
     - **运行态**（`queued` / `running` / `waiting_external`）：
       - 两段式切换控件：**排队（`queue`）** / **引导（`steer`）**（默认「排队」防误打断）；
       - 选中「引导」时在左侧平滑出现紧凑勾选框 **「立即打断输出」**（`interrupt_streaming: true`，仅 `mode === "steer"` 可勾选，切回 `queue` 自动取消勾选）；
       - 发送按钮文案同步变为「加入队列」或「发送引导」；
       - 最右侧常驻红框「停止」按钮（调 `POST /stop`，提交后变为「正在停止…」禁用防重复点击）。
     - **已完结态**（会话 `completed` 或任务 `completed`/`cancelled`）：输入框置为只读提示条「该任务已收尾，不可继续发送消息」，右侧提供「新建后续任务」按钮。

### 4.9 右侧检查器面板（`TaskContextRail`）

纵向独立滚动，内部用 `6` 组紧凑语义卡片呈现当前任务的全局上下文（顶部到下按关注频率排布）：

1. **任务状态与控制卡**：
   - 展示当前 `stage` 阶段胶囊、`state` 状态点与任务控制按钮（草稿时「启动」，活跃时「暂停 / 取消」，暂停时「继续」，终态可「查看完成报告」）；
   - 若 `attention !== null`，在卡片内用柔和警告/错误条写明 `attention.summary` 并放一步直达按钮（如「去处理合并冲突」「去提交人工测试」「继续运行」）。
2. **代码改动与工作区卡**：
   - 大号等宽数字展示变更统计：`changed_files_count` 个文件、`+lines_added`（绿） / `-lines_removed`（红）；
   - 两个等宽操作钮：**「查看全部 Diff」**（打开现有宽抽屉 `DiffViewer`）与 **「人工接管」**（打开 `WorkspaceControlDrawer`，若当前处于 `human_owned` / `return_pending` 直接高亮状态并提示「交还工作区 / 确认人工改动」）。
3. **分支与合入卡**：
   - 显示来源分支（`source_branch`）→ 目标分支（`target_branch`），以及最新合并队列条目状态（`queued / preparing / awaiting_evidence / applying / merged / conflict / withdrawn`）；
   - 提供「查看合并队列」入口按钮（存在待审查或冲突时直接显示徽标计数与「去审查」按钮）。
4. **交付、验收与人测进度卡**：
   - 紧凑 4 步进度条：**开发 → 验收 → 合入 → 发布**（高亮当前步、绿勾已完成、红叉失败）；
   - 下方快捷行直达：正式验收报告（显示通过/失败项数，点击打开验收抽屉或内联展开）、人工测试（待测试时高亮「开始人测 / 打开隔离预览」）、返工问题（有 `open` 返工时显示数量）、关联交付进度（`delivery_id` 非空时一键打开 `DeliveryProgress` 抽屉）。
5. **上下文与速度卡**：
   - 展示当前选中会话的上下文占比进度条（高 `6px` 圆角条，`<75%` 强调蓝、`75%–<90%` 警告橙、`≥90%` 危险红，右侧等宽显示 `context_tokens / context_window_tokens` 与百分比）；
   - 下方两格小指标：**生成速度**（`hub-api-r40` 仅返回单次请求的 `output_tps`，流式展示实时估算速率、结束后展示该次请求实测速率，不另行估算跨请求均值）与 **并发子 Agent**（`active_subagent_count / subagent_count`）。
6. **预算与费用卡**：
   - 双色进度条：实色段表示已确认消耗（`known_calculated_cost` 或 `known_billed_cost`），斜纹浅橙段表示待核对预留（`unknown_reserved_cost`），右侧显示剩余可用预算（`remaining_budget` / `budget_limit`）；
   - 展开或切入专家模式后展示已知计算费用、外部账单金额与待核对请求笔数（保持计算费用与账单金额分开显示，缺少用量时写「待核对」）。

---

## 五、信息分层、快捷键与无障碍规范

### 5.1 日常视图与专家模式分层

顶栏的「日常 / 专家」开关（`useUxMode()`）控制全工作台的信息密度，默认「日常视图」：

| 信息或操作 | 日常视图（默认） | 专家模式（展开 / 切换后） |
| --- | --- | --- |
| 任务与对象标识 | 仅展示标题、状态、相对时间 | 标题旁追加可复制短 ID 芯片、`version` / `control_revision` / `input_validity_revision` |
| 对话流与工具卡 | 折叠单行摘要，点开看 Diff / 终端 / 代码 / 搜索 | 额外显示 `tool_call_id`、`action`、`operation_id` 跳转链、`request_record_id` 与模型协议标签 |
| 预算与计费 | 双色进度条、已用/剩余、上下文占比与 TPS | 展开单轮模型 HTTP 请求明细表（`TaskAgentRequestSummary`：逐次输入/缓存/输出 Token、耗时、计算费用、账单币种、对账证据） |
| 阻塞与工作区底层 | 中文阻塞说明 + 一步修复按钮 | 显示原始阻塞码、`work_items` 能力矩阵、Runner 物理资源预留账本（`/api/tasks/{task_id}/resource-reservations`）、托管开发环境控制 |
| 同步与运维调试 | 底部状态栏仅显示「实时同步」绿点 | 展开 `sync-r1` 业务事件流与 `affected_domains` 明细、任务原始 JSON 声明创建入口、按 ID 直查对象 |

### 5.2 键盘快捷键规范

保留现有全局及保留页面的全部键盘交互，补充三栏对话工作台高频快捷键（Windows 用 `Ctrl`，macOS 同步兼容 `Cmd`；所有带输入法组合态的按键必须检查 `!e.isComposing`）：

| 范围 | 按键组合 | 触发行为 | 备注 |
| --- | --- | --- | --- |
| 全局 | `Ctrl+K` / `Cmd+K` | 打开 / 关闭全局命令面板 | 沿用现有 |
| 全局 | `Ctrl+N` / `Cmd+N` | 切到空态新建任务页并聚焦主输入框 | 仅在无弹层打开时生效 |
| 全局 | `Ctrl+B` / `Cmd+B` | 折叠 / 展开左侧任务栏 | 对齐主流编辑器与 HIG 习惯 |
| 全局 | `Ctrl+Alt+I` / `Cmd+Option+I` | 折叠 / 展开右侧检查器面板 | 避开 WebView2 DevTools 的 `Ctrl+Shift+I` |
| 全局 | `Ctrl+/` / `Cmd+/` | 聚焦左侧任务搜索框（若折叠先临时展开） | 快速检索任务 |
| 弹层栈 | `Escape` | 关闭栈顶弹窗、抽屉、命令面板或下拉浮层 | 沿用 `ModalShell` 捕获栈 |
| 对话输入区 | `Enter` | 发送消息（空闲续聊 / 运行中按当前模式发送） | 输入法组字中不触发 |
| 对话输入区 | `Shift+Enter` | 输入框内换行 | 符合主流对话输入习惯 |
| 对话输入区 | `Ctrl+Enter` / `Cmd+Enter` | 空态启动页直接创建并启动任务；对话区等同发送 | 兼容旧习惯 |
| 对话输入区 | `Alt+S` | 运行态下快速切换「排队 / 引导」模式 | 仅输入框聚焦且会话运行中生效 |
| 对话输入区 | `Ctrl+.` / `Cmd+.` | 停止当前会话执行（触发 `POST /stop`） | 运行态有效，防误触不使用单键 `Esc` |
| 对话输入区 | `ArrowUp`（框内为空时） | 将最后一条待发排队消息载入编辑 | 快速修正刚排队的指令 |
| 轨道切换条 | `Ctrl+Alt+Left` / `Right` | 在主会话与子 Agent 轨道间前后切换 | 仅存在多轨道时生效 |
| 列表 / 分隔线 / 编辑器 | 沿用现有按键 | 任务/环境/故障列表 `↑/↓/Home/End`；`ResizablePane` `←/→/Home`；`SegmentedControl` `←/→`；`HumanWorkspaceEditor` `Ctrl+S` 与 `Tab`/`Shift+Tab` | 全量保持不变 |

### 5.3 键盘焦点、弹层陷阱与语义标签

- **统一焦点环**：全应用交互元素统一使用 `:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }`，输入框与卡片容器采用 `border-color: var(--accent)` + `box-shadow: 0 0 0 3px var(--accent-ring)`；移除 `.ch-palette-input` 与 `.ch-modal` 的裸 `outline: none`。
- **弹层焦点管理**：将 `ModalShell` 的 `useFocusTrap` 抽为公共 Hook，统一接入 `DrawerHost`、`ReceiptCenter`、`CommandPalette` 和窄屏浮层检查器；关闭弹层后焦点归还触发按钮。
- **语义化与读屏属性**：
  - 三栏分别使用 `<aside aria-label="任务与导航">`、`<main aria-label="对话工作区">`、`<aside aria-label="任务检查器">`；
  - 对话流容器设置 `role="log" aria-live="polite" aria-relevant="additions"`（仅对完整消息和状态变化播报，不把逐字 `text_delta` 直接灌入读屏造成刷屏）；
  - 全局错误与任务失败提示使用 `role="alert"`；
  - 折叠卡片、排队条、上下文进度条全部补齐 `aria-expanded`、`aria-controls`、`role="progressbar"` 与 `aria-valuenow/max`。

### 5.4 加载态、空态、错误态与减动效

- **加载态**：
  - 切任务或首次加载时间线时，对话区显示 3 段柔和骨架占位条，不阻塞左侧栏切任务或打开命令面板；
  - 展开工具卡片拉取 `/tools/{tool_call_id}` 时，仅在卡片内部显示细进度条与局部骨架，不影响其他消息滚动；
  - 写操作（发消息、编辑排队、停止）在按钮上显示轻量加载态并保留幂等保护，不锁死整个输入框。
- **空态**：
  - 无项目时引导新建项目；无任务时直接落入空态居中启动页；搜索无结果时给出「清除搜索条件」一键按钮；右侧检查器某区块暂无数据（如尚未产生代码改动、未进合并队列）时单行淡字说明，不弹报错。
- **错误态**：
  - 业务错误优先直接显示后端 `error_catalog` 返回的中文原因与下一步动作；
  - SSE 遇到 `unavailable` 或网络断开时，在对话区顶部显示淡橙重连条（自动指数退避重连，提供「立即重连」按钮），保留已渲染对话不清空；收到 `access_revoked` 时立刻停止流并提示权限已变更。
- **系统减动效（`prefers-reduced-motion: reduce`）**：
  - 所有过渡时长归零（`0.01ms`），禁用抽屉滑动位移、运行点呼吸脉冲、流式光标闪烁与平滑滚动（`scroll-behavior: auto`），确保对动效敏感的用户无不适体验。

---

## 六、可直接套用的 CSS 变量对照清单

以下变量可直接替换 `apps/desktop/src/styles/tokens.css`，覆盖浅色与深色双主题、半透明材质与高对比度降级、减动效规则、Prism 语法高亮及现有全部活跃变量兼容。

### 6.1 完整 CSS 变量定义

```css
/* CloudHelm Desktop 设计变量：排版、尺寸、层级、动效与亮/暗双主题色板 */

:root {
  /* 字体栈 */
  --font-sans: "Segoe UI Variable Text", "Segoe UI", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei UI", sans-serif;
  --font-mono: "Cascadia Code", "JetBrains Mono", "SF Mono", Consolas, monospace;

  /* 字号（保留 --text-xs 至 --text-xl 原名，补齐两端 --text-2xs 与 --text-2xl） */
  --text-2xs: 11px;
  --text-xs: 12px;
  --text-sm: 13px;
  --text-base: 14px;
  --text-md: 15px;
  --text-lg: 17px;
  --text-xl: 20px;
  --text-2xl: 24px;

  /* 行高 */
  --leading-tight: 1.25;
  --leading-snug: 1.35;
  --leading-normal: 1.5;
  --leading-relaxed: 1.65;
  --leading-code: 1.55;

  /* 字重 */
  --weight-regular: 400;
  --weight-medium: 500;
  --weight-semibold: 600;

  /* 间距标尺（4px 步进） */
  --space-1: 4px;
  --space-2: 8px;
  --space-3: 12px;
  --space-4: 16px;
  --space-5: 20px;
  --space-6: 24px;
  --space-7: 28px;
  --space-8: 32px;

  /* 圆角 */
  --radius-xs: 4px;
  --radius-sm: 6px;
  --radius-md: 8px;
  --radius-lg: 12px;
  --radius-xl: 16px;
  --radius-full: 9999px;

  /* 三栏骨架与内容宽度 */
  --sidebar-width: 268px;
  --sidebar-collapsed-width: 56px;
  --inspector-width: 320px;
  --topbar-height: 44px;
  --statusbar-height: 28px;
  --content-prose-max: 760px;
  --content-wide-max: 960px;
  --list-pane-width: 316px;

  /* 层级 z-index */
  --z-sticky: 10;
  --z-popover: 40;
  --z-drawer: 60;
  --z-toast: 70;
  --z-modal: 80;
  --z-tooltip: 9999;

  /* 动效曲线与时长 */
  --ease-standard: cubic-bezier(0.2, 0, 0, 1);
  --transition-fast: 120ms var(--ease-standard);
  --transition-base: 180ms var(--ease-standard);
  --transition-panel: 220ms var(--ease-standard);

  /* 浅色表面与画布 */
  --bg-canvas: #f5f5f7;
  --bg-sidebar: #f2f2f7;
  --bg-list: #f7f7fa;
  --bg-surface: #ffffff;
  --bg-subtle: #f4f4f7;
  --bg-hover: #eaeaef;
  --bg-selected: rgba(0, 102, 204, 0.10);
  --bg-backdrop: rgba(29, 29, 31, 0.36);
  --bg-code: #f0f1f4;
  --bg-pre: #f6f7f9;
  --fg-pre: #1d1d1f;

  /* 浅色半透明材质 */
  --material-sidebar: rgba(242, 242, 247, 0.78);
  --material-topbar: rgba(255, 255, 255, 0.78);
  --material-composer: rgba(255, 255, 255, 0.86);
  --material-popover: rgba(255, 255, 255, 0.90);
  --material-blur: blur(18px) saturate(160%);

  /* 浅色文字 */
  --text-primary: #1d1d1f;
  --text-secondary: #424245;
  --text-muted: #5a5a60;
  --text-faint: #5f5f65;
  --text-code: #1d1d1f;

  /* 浅色边框与滚动条 */
  --border-subtle: rgba(29, 29, 31, 0.10);
  --border-strong: rgba(29, 29, 31, 0.20);
  --scrollbar-thumb: rgba(29, 29, 31, 0.22);
  --scrollbar-hover: rgba(29, 29, 31, 0.38);

  /* 浅色强调色与焦点环 */
  --accent: #0066cc;
  --accent-hover: #0052a3;
  --accent-fg: #ffffff;
  --accent-text: #005cc5;
  --accent-soft: rgba(0, 113, 227, 0.10);
  --accent-border: rgba(0, 102, 204, 0.30);
  --accent-ring: rgba(0, 102, 204, 0.32);
  --focus-ring: #0066cc;

  /* 步骤徽章反色 */
  --step-badge-dark-fg: #0d0e11;
  --step-badge-danger-bg: #c62820;
  --step-badge-danger-fg: #ffffff;

  /* 浅色语义状态色 */
  --neutral-bg: #f2f2f7;
  --neutral-fg: #3a3a3e;
  --neutral-border: rgba(29, 29, 31, 0.12);
  --neutral-dot: #8e8e93;

  --info-bg: #eef6ff;
  --info-fg: #0055b8;
  --info-border: #b6d8ff;
  --info-dot: #0071e3;

  --success-bg: #eafaf0;
  --success-fg: #146c36;
  --success-border: #a3e6bc;
  --success-dot: #28a745;

  --warn-bg: #fff7e6;
  --warn-fg: #9a4d00;
  --warn-border: #ffd591;
  --warn-dot: #e68a00;

  --danger-bg: #fff0ef;
  --danger-fg: #b82219;
  --danger-border: #ffccc7;
  --danger-dot: #d93025;

  --subagent-bg: #f5f0ff;
  --subagent-fg: #6d28d9;
  --subagent-border: #d8c2ff;
  --subagent-dot: #8944ab;

  /* 浅色代码差异对比色 */
  --diff-add-bg: #eafaf0;
  --diff-add-gutter: #d4f5e0;
  --diff-add-fg: #115e30;
  --diff-del-bg: #fff0ef;
  --diff-del-gutter: #ffe0de;
  --diff-del-fg: #a51c14;
  --diff-hunk-bg: #eef6ff;
  --diff-hunk-fg: #0055b8;

  /* 浅色 Prism 语法高亮（底色 --bg-pre: #f6f7f9） */
  --syntax-plain: #1d1d1f;
  --syntax-comment: #5e6670;
  --syntax-keyword: #9d1d78;
  --syntax-string: #b22218;
  --syntax-number: #0550ae;
  --syntax-function: #6639ba;
  --syntax-type: #0a635c;
  --syntax-attr: #8a4300;
  --syntax-punctuation: #4c545e;
  --syntax-deleted: #b22218;
  --syntax-inserted: #146c36;

  /* 日志与终端深色色板（浅暗主题统一保持深底高对比） */
  --term-bg: #12151c;
  --term-border: #262c3a;
  --term-fg: #e5eaf2;
  --term-muted: #94a1b5;
  --term-badge-bg: #232938;
  --term-badge-fg: #d5dde8;
  --term-info-bg: #162a47;
  --term-info-fg: #8cc4ff;
  --term-warn-bg: #3b2a0a;
  --term-warn-fg: #ffd066;
  --term-danger-bg: #42181c;
  --term-danger-fg: #ff9e99;
  --term-highlight-bg: #7a4508;
  --term-highlight-fg: #fef9c3;

  /* 双层交互表面（主干进度卡、专家运维区） */
  --hero-bg: linear-gradient(180deg, #ffffff 0%, #f5f9ff 100%);
  --hero-border: rgba(0, 102, 204, 0.22);
  --expert-bg: #f4f5f8;
  --expert-border: rgba(29, 29, 31, 0.16);

  /* 浅色阴影 */
  --shadow-inset-hairline: inset 0 1px 0 rgba(29, 29, 31, 0.04);
  --shadow-sm: 0 1px 3px rgba(0, 0, 0, 0.06), 0 1px 2px rgba(0, 0, 0, 0.04);
  --shadow-md: 0 8px 24px -4px rgba(0, 0, 0, 0.10), 0 2px 6px -1px rgba(0, 0, 0, 0.05);
  --shadow-lg: 0 20px 48px -12px rgba(0, 0, 0, 0.20), 0 4px 12px -2px rgba(0, 0, 0, 0.06);

  color-scheme: light;
}

:root[data-theme="dark"] {
  /* 深色表面与画布 */
  --bg-canvas: #141416;
  --bg-sidebar: #18181b;
  --bg-list: #1a1a1e;
  --bg-surface: #1c1c1e;
  --bg-subtle: #232327;
  --bg-hover: #2c2c30;
  --bg-selected: rgba(10, 132, 255, 0.16);
  --bg-backdrop: rgba(0, 0, 0, 0.64);
  --bg-code: #262830;
  --bg-pre: #15171c;
  --fg-pre: #ebeef5;

  /* 深色半透明材质 */
  --material-sidebar: rgba(24, 24, 27, 0.78);
  --material-topbar: rgba(28, 28, 30, 0.78);
  --material-composer: rgba(28, 28, 30, 0.86);
  --material-popover: rgba(35, 35, 39, 0.90);

  /* 深色文字 */
  --text-primary: #f5f5f7;
  --text-secondary: #c7c7cc;
  --text-muted: #a1a1a8;
  --text-faint: #9898a0;
  --text-code: #e5e7ef;

  /* 深色边框与滚动条 */
  --border-subtle: rgba(255, 255, 255, 0.10);
  --border-strong: rgba(255, 255, 255, 0.20);
  --scrollbar-thumb: rgba(255, 255, 255, 0.20);
  --scrollbar-hover: rgba(255, 255, 255, 0.36);

  /* 深色强调色与焦点环 */
  --accent: #006ee6;
  --accent-hover: #005ec4;
  --accent-fg: #ffffff;
  --accent-text: #6eb4ff;
  --accent-soft: rgba(10, 132, 255, 0.16);
  --accent-border: rgba(92, 169, 255, 0.40);
  --accent-ring: rgba(77, 163, 255, 0.40);
  --focus-ring: #4da3ff;

  /* 深色步骤徽章反色 */
  --step-badge-danger-bg: #ff7b72;
  --step-badge-danger-fg: #0d0e11;

  /* 深色语义状态色 */
  --neutral-bg: #28282c;
  --neutral-fg: #d1d1d6;
  --neutral-border: rgba(255, 255, 255, 0.12);
  --neutral-dot: #8e8e93;

  --info-bg: rgba(10, 132, 255, 0.16);
  --info-fg: #7cc0ff;
  --info-border: rgba(10, 132, 255, 0.36);
  --info-dot: #4da3ff;

  --success-bg: rgba(48, 209, 88, 0.16);
  --success-fg: #5ee086;
  --success-border: rgba(48, 209, 88, 0.34);
  --success-dot: #30d158;

  --warn-bg: rgba(255, 159, 10, 0.16);
  --warn-fg: #ffc252;
  --warn-border: rgba(255, 159, 10, 0.36);
  --warn-dot: #ff9f0a;

  --danger-bg: rgba(255, 69, 58, 0.16);
  --danger-fg: #ff857d;
  --danger-border: rgba(255, 69, 58, 0.36);
  --danger-dot: #ff453a;

  --subagent-bg: rgba(191, 90, 242, 0.16);
  --subagent-fg: #c4a1ff;
  --subagent-border: rgba(191, 90, 242, 0.36);
  --subagent-dot: #bf5af2;

  /* 深色代码差异对比色 */
  --diff-add-bg: rgba(48, 209, 88, 0.15);
  --diff-add-gutter: rgba(48, 209, 88, 0.24);
  --diff-add-fg: #78e89a;
  --diff-del-bg: rgba(255, 69, 58, 0.15);
  --diff-del-gutter: rgba(255, 69, 58, 0.24);
  --diff-del-fg: #ff928a;
  --diff-hunk-bg: rgba(10, 132, 255, 0.15);
  --diff-hunk-fg: #82c4ff;

  /* 深色 Prism 语法高亮（底色 --bg-pre: #15171c） */
  --syntax-plain: #ebeef5;
  --syntax-comment: #8e98a8;
  --syntax-keyword: #ff7ab2;
  --syntax-string: #ff8a7a;
  --syntax-number: #79c0ff;
  --syntax-function: #c6a0ff;
  --syntax-type: #5cd6c8;
  --syntax-attr: #f5b867;
  --syntax-punctuation: #a6b0bf;
  --syntax-deleted: #ff857d;
  --syntax-inserted: #5ee086;

  /* 深色双层交互表面 */
  --hero-bg: linear-gradient(180deg, #21252f 0%, #1a1d24 100%);
  --hero-border: rgba(92, 169, 255, 0.32);
  --expert-bg: #18191e;
  --expert-border: rgba(255, 255, 255, 0.14);

  /* 深色阴影 */
  --shadow-inset-hairline: inset 0 1px 0 rgba(255, 255, 255, 0.06);
  --shadow-sm: 0 1px 3px rgba(0, 0, 0, 0.36);
  --shadow-md: 0 10px 28px -4px rgba(0, 0, 0, 0.50);
  --shadow-lg: 0 24px 56px -12px rgba(0, 0, 0, 0.70);

  color-scheme: dark;
}

/* 不支持 backdrop-filter 时回退为对应不透明表面 */
@supports not (backdrop-filter: blur(1px)) {
  :root {
    --material-sidebar: var(--bg-sidebar);
    --material-topbar: var(--bg-surface);
    --material-composer: var(--bg-surface);
    --material-popover: var(--bg-surface);
    --material-blur: none;
  }

  :root[data-theme="dark"] {
    --material-sidebar: var(--bg-sidebar);
    --material-topbar: var(--bg-surface);
    --material-composer: var(--bg-surface);
    --material-popover: var(--bg-subtle);
  }
}

/* 系统开启高对比度时取消半透明并强化边框 */
@media (prefers-contrast: more) {
  :root {
    --material-sidebar: var(--bg-sidebar);
    --material-topbar: var(--bg-surface);
    --material-composer: var(--bg-surface);
    --material-popover: var(--bg-surface);
    --material-blur: none;
    --border-subtle: rgba(29, 29, 31, 0.28);
    --border-strong: rgba(29, 29, 31, 0.45);
  }

  :root[data-theme="dark"] {
    --material-sidebar: var(--bg-sidebar);
    --material-topbar: var(--bg-surface);
    --material-composer: var(--bg-surface);
    --material-popover: var(--bg-subtle);
    --border-subtle: rgba(255, 255, 255, 0.28);
    --border-strong: rgba(255, 255, 255, 0.48);
  }
}

/* 系统开启减弱动态效果时关闭动画与平滑滚动 */
@media (prefers-reduced-motion: reduce) {
  :root {
    --transition-fast: 0ms;
    --transition-base: 0ms;
    --transition-panel: 0ms;
  }

  *,
  *::before,
  *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
```

### 6.2 Prism 语法高亮 Token 对照表

全部语法色对均实算达到 WCAG AA（浅色底 `#f6f7f9`，深色底 `#15171c`）：

| `prism-react-renderer` Token 类型 | CSS 变量 | 浅色值（对比度） | 深色值（对比度） | 附加样式 |
| --- | --- | --- | --- | --- |
| 代码块正文（`plain`） | `--syntax-plain` | `#1d1d1f`（15.70:1） | `#ebeef5`（15.44:1） | — |
| `comment`、`prolog`、`doctype`、`cdata` | `--syntax-comment` | `#5e6670`（5.43:1） | `#8e98a8`（6.15:1） | `fontStyle: "italic"` |
| `keyword`、`operator`、`boolean` | `--syntax-keyword` | `#9d1d78`（6.80:1） | `#ff7ab2`（7.41:1） | — |
| `string`、`char`、`regex`、`url` | `--syntax-string` | `#b22218`（6.25:1） | `#ff8a7a`（7.83:1） | — |
| `number`、`constant`、`symbol` | `--syntax-number` | `#0550ae`（7.08:1） | `#79c0ff`（9.22:1） | — |
| `function`、`class-name` | `--syntax-function` | `#6639ba`（6.85:1） | `#c6a0ff`（8.43:1） | — |
| `builtin`、`namespace`、`type-definition` | `--syntax-type` | `#0a635c`（6.64:1） | `#5cd6c8`（10.17:1） | — |
| `attr-name`、`property`、`tag` | `--syntax-attr` | `#8a4300`（6.79:1） | `#f5b867`（10.19:1） | — |
| `punctuation` | `--syntax-punctuation` | `#4c545e`（7.16:1） | `#a6b0bf`（8.18:1） | — |
| `deleted` | `--syntax-deleted` | `#b22218`（6.25:1） | `#ff857d`（7.60:1） | — |
| `inserted` | `--syntax-inserted` | `#146c36`（6.07:1） | `#5ee086`（10.66:1） | — |

前端维护一份引用 CSS 变量的 `PrismTheme` 对象，切主题时高亮颜色自动切换：

```ts
import type { PrismTheme } from "prism-react-renderer";

export const cloudhelmPrismTheme: PrismTheme = {
  plain: {
    color: "var(--syntax-plain)",
    backgroundColor: "var(--bg-pre)",
  },
  styles: [
    { types: ["comment", "prolog", "doctype", "cdata"], style: { color: "var(--syntax-comment)", fontStyle: "italic" } },
    { types: ["keyword", "operator", "boolean"], style: { color: "var(--syntax-keyword)" } },
    { types: ["string", "char", "regex", "url"], style: { color: "var(--syntax-string)" } },
    { types: ["number", "constant", "symbol"], style: { color: "var(--syntax-number)" } },
    { types: ["function", "class-name"], style: { color: "var(--syntax-function)" } },
    { types: ["builtin", "namespace", "type-definition"], style: { color: "var(--syntax-type)" } },
    { types: ["attr-name", "property", "tag"], style: { color: "var(--syntax-attr)" } },
    { types: ["punctuation"], style: { color: "var(--syntax-punctuation)" } },
    { types: ["deleted"], style: { color: "var(--syntax-deleted)" } },
    { types: ["inserted"], style: { color: "var(--syntax-inserted)" } },
  ],
};
```

### 6.3 现有 `tokens.css` 变量兼容核对

全量扫描 `apps/desktop/src/styles/tokens.css`（原 114 个变量）与全部 TSX/CSS 引用后：

- **保留 113 个活跃变量同名**：确保「发布与环境」「故障」「设置」「登录」及共用弹窗、抽屉正常显示（并按下方同步改动调整 2 处混用 `--bg-pre` 的旧组件）；其中 14 个 `--term-*` 变量被 `ServiceLiveLogs.tsx`、`IncidentEvidenceWindow.tsx` 内联样式直接引用，微调后 8 组前景/背景对比度均在 `5.55:1`–`15.12:1`。
- **删除 1 个废弃变量**：`--bg-active` 在全仓有 0 处引用，直接移除。
- **新增 38 个变量**：覆盖两端字阶、行高、字重、`--space-8`、`--radius-xl`、三栏与阅读区宽度、`--ease-standard`、`--transition-panel`、半透明材质、`--focus-ring`、`--subagent-*` 及 `--syntax-*`，新版 `:root` 共 151 个变量。

| 保留分组 | 数量 | 保留变量名 |
| --- | --- | --- |
| 字体与字号 | 8 | `--font-sans`, `--font-mono`, `--text-xs`, `--text-sm`, `--text-base`, `--text-md`, `--text-lg`, `--text-xl` |
| 间距与圆角 | 12 | `--space-1`..`--space-7`, `--radius-xs`, `--radius-sm`, `--radius-md`, `--radius-lg`, `--radius-full` |
| 骨架尺寸 | 5 | `--sidebar-width`, `--sidebar-collapsed-width`, `--topbar-height`, `--statusbar-height`, `--list-pane-width` |
| 层级与动效 | 8 | `--z-sticky`, `--z-popover`, `--z-drawer`, `--z-toast`, `--z-modal`, `--z-tooltip`, `--transition-fast`, `--transition-base` |
| 表面与文字 | 16 | `--bg-canvas`, `--bg-sidebar`, `--bg-list`, `--bg-surface`, `--bg-subtle`, `--bg-hover`, `--bg-selected`, `--bg-backdrop`, `--bg-code`, `--bg-pre`, `--fg-pre`, `--text-primary`, `--text-secondary`, `--text-muted`, `--text-faint`, `--text-code` |
| 边框、滚动条与强调色 | 11 | `--border-subtle`, `--border-strong`, `--scrollbar-thumb`, `--scrollbar-hover`, `--accent`, `--accent-hover`, `--accent-fg`, `--accent-text`, `--accent-soft`, `--accent-border`, `--accent-ring` |
| 步骤徽章反色 | 3 | `--step-badge-dark-fg`, `--step-badge-danger-bg`, `--step-badge-danger-fg` |
| 语义状态色 | 20 | `--neutral-*`, `--info-*`, `--success-*`, `--warn-*`, `--danger-*`（各含 `-bg`, `-fg`, `-border`, `-dot`） |
| 代码差异对比色 | 8 | `--diff-add-bg`, `--diff-add-gutter`, `--diff-add-fg`, `--diff-del-bg`, `--diff-del-gutter`, `--diff-del-fg`, `--diff-hunk-bg`, `--diff-hunk-fg` |
| 终端深色色板 | 14 | `--term-bg`, `--term-border`, `--term-fg`, `--term-muted`, `--term-badge-bg`, `--term-badge-fg`, `--term-info-bg`, `--term-info-fg`, `--term-warn-bg`, `--term-warn-fg`, `--term-danger-bg`, `--term-danger-fg`, `--term-highlight-bg`, `--term-highlight-fg` |
| 双层交互表面与阴影 | 8 | `--hero-bg`, `--hero-border`, `--expert-bg`, `--expert-border`, `--shadow-inset-hairline`, `--shadow-sm`, `--shadow-md`, `--shadow-lg` |

**替换 `tokens.css` 时的两项同步改动**：
1. 将 `apps/desktop/index.html` 第 25 行的冷启动防白屏底色同步改为 `#141416`（深）与 `#f5f5f7`（浅）。
2. 新版浅色 `--bg-pre` 从旧深底 `#141821` 调整为浅灰 `#f6f7f9`，须同步调整两处混用了 `--bg-pre` 与深色 `--term-border` 的旧样式：`apps/desktop/src/styles/components.css` 中的 `.ch-portal-tooltip`（改用 `--material-popover` / `--border-strong` / `--text-primary` 或统一改为 `--term-bg` / `--term-fg`）以及 `apps/desktop/src/styles/panels.css` 中的 `.ch-md-code-block` / `.ch-md-code-head`。

---

## 七、与 `hub-api-r40` 接口字段和事件类型对齐清单

本章直接对应 `hub-api-r40`（`packages/contracts/openapi/hub.json`）、`agent-session-stream-r1` 与 `sync-r1`，供步骤六逐项照表编码。

### 7.1 核心 UI 模块与 `hub-api-r40` 接口字段对照表

#### 7.1.1 左侧任务栏（`TaskThreadSidebar`）

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 任务列表与搜索（`TaskThreadSidebar`） | `GET /api/projects/{project_id}/tasks` | Query：`limit`（1～100，默认 20）、`after`（`CursorToken`）、`state`（`draft` \| `active` \| `paused` \| `waiting_input` \| `completed` \| `failed` \| `cancelled`）、`search`（最长 80 字符，按 `task_id` 和 `title` 模糊匹配）。<br>响应：`TaskPage`（`items: TaskSummaryItem[]`、`next_cursor: string \| null`、`total_count: number`）。<br>`TaskSummaryItem` 精确字段：`task_id`、`project_id`、`title`、`state`、`version`、`control_revision`、`input_validity_revision`、`input_status`（`valid` \| `needs_review` \| `superseded`）、`ordinary_progress_closed`、`delivery_id`、`source_id`、`source_branch`、`target_branch`、`stage`（`starting` \| `planning` \| `developing` \| `composing` \| `verifying` \| `merging` \| `completing` \| `preparing_release` \| `needs_attention` \| `done` \| `null`）、`attention`（`TaskAttention \| null`，含 `kind`、`code`、`summary`、`next_action`）、`cancellation`（`CancellationIntent \| null`）、`work_item_count`、`subagent_count`、`active_subagent_count`、`changed_files_count`、`lines_added`、`lines_removed`、`created_at`、`updated_at`。 | 1. 服务端 `state=active` 返回全部非 `completed` 且非 `cancelled` 的任务（含 `draft`、`active`、`paused`、`waiting_input`、`failed`），直接作为左侧栏上方主列表。<br>2. `completed` 与 `cancelled` 任务归入下方折叠区「已收尾（数量）」，展开后按需分页加载（搜索时拉全量再按状态分组）。<br>3. 状态点结合 `state`、`stage` 与 `attention.kind` 渲染；存在 `attention` 时高亮提醒并在 Tooltip 展示 `attention.summary`。<br>4. `changed_files_count > 0` 或 `lines_added + lines_removed > 0` 时展示 `+{lines_added} -{lines_removed}`，悬停展示 `{changed_files_count} 个文件`。<br>5. `subagent_count > 0` 时显示子 Agent 数量；`active_subagent_count > 0` 时高亮活跃脉冲数。 |

#### 7.1.2 空态居中启动页（`NewTaskEmptyStage`）

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 项目上下文与默认预算 | `GET /api/projects/{project_id}` | 响应：`ProjectView`（`project_id`、`name`、`revision`、`permission_revision`、`policy_revision`、`automation: ProjectAutomationSettings`）。<br>`automation`：`default_budget_amount`、`default_budget_currency`（`USD` \| `CNY`）、`default_human_test`（`disabled` \| `required`）、`default_human_test_skip_allowed`、`delivery_policy.target_branch`。 | 标题展示「要在 `{name}` 中构建什么？」；预算、人工测试策略和目标分支用 `automation` 初始化，提交时带 `revision` 作为 `expected_project_revision`。 |
| 仓库与分支选择器 | `GET /api/projects/{project_id}/repositories` | 响应：`RepositoryListView`（`items: RepositoryView[]`）。<br>`RepositoryView`：`repository_id`、`kind`（`managed_bare` \| `external`）、`target_branch`、`subdirectory`、`latest_source_revision_id`、`latest_commit`、`source`（`RegisteredGitSource`）、`latest_commit_summary`（`sha`、`subject`、`authored_at`）。 | 列出项目已登记仓库，默认选中首个可用仓库并预填 `target_branch`。 |
| 基准源码版本选择 | `GET /api/projects/{project_id}/source-revisions` | Query：可选 `repository_id`。<br>响应：`SourceRevisionListView`（`items: SourceRevisionView[]`）。<br>`SourceRevisionView`：`source_revision_id`、`repository_id`、`branch`、`commit_sha`、`subdirectory`、`source_ref`（`EngineeringRef`）、`commit_summary`。 | 按选中仓库过滤，默认选中最新 `source_ref`；勾选「跟随最新提交」时设 `follow_latest: true`。 |
| 模型目录与当前默认模型 | `GET /api/projects/{project_id}/model-configs` | 响应：`ModelConfigCatalogView`（`effective_default: EffectiveModelSelection \| null`、`project_configs: ModelConfigView[]`、`global_configs: ModelConfigView[]`、`can_manage_project`、`can_manage_global`、`secret_store_ready`）。<br>`EffectiveModelSelection`：`config_id`、`revision`、`scope_kind`（`global` \| `project`）、`project_id`、`model_name`、`reason`。 | 展示 `effective_default.model_name`；为空时提示先到设置页配置模型。 |
| 一步建任务并启动主会话 | `POST /api/projects/{project_id}/project-tasks`（需 `Idempotency-Key` 头，HTTP 201） | 请求：`CreateProjectTask`（带 `extra="forbid"`，**不接收 `model_override`**）：<br>必填：`expected_project_revision`、`title`、`goal`、`budget`（`TaskBudget`：`amount`、`currency`）、`resource_policy`（`"project-development"`）、`human_test`（`"required" \| "disabled"`）、`source_ref`（`EngineeringRef`）。<br>可选：`skip_allowed`（默认 `false`）、`follow_latest`（默认 `false`）、`writable_globs`（默认 `["**/*"]`）、`target_branch`（`string \| null`）。<br>响应：`ProjectTaskResult`（`task: TaskCommandResult`、`input_set_ref: EngineeringRef`、`delivery_id: string \| null`）。 | 1. 请求体不能附加未定义字段，否则后端返回 422。<br>2. 首轮主会话直接按项目 `effective_default` 起步。若需更改项目默认模型，先调 `POST /api/projects/{project_id}/model-configs/default` 再创建；若只临时切换当前任务模型或推理强度，建好进入会话后经 `/messages` 的 `model_override` 生效。<br>3. 拿到 `task.task_id` 后立即切入任务会话，拉取 `agent-summary`、`/timeline` 并订阅会话流。 |

#### 7.1.3 会话轨道与子 Agent 树（`SessionTrackBar` / `SubagentCard`）

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 顶部轨道条、子会话树与预算汇总 | `GET /api/tasks/{task_id}/agent-summary` | 响应：`TaskAgentSummary`。<br>顶层字段：`task_id`、`project_id`、`state`、`version`、`control_revision`、`input_validity_revision`、`input_status`、`ordinary_progress_closed`、`work_items: TaskAgentWorkItemSummary[]`、`sessions: TaskAgentSessionSummary[]`、`waits: TaskAgentWait[]`、`budget: TaskAgentBudgetSummary`、`fees: TaskAgentFeeSummary`、`truncated`。<br>`TaskAgentSessionSummary`：`session_id`、`version`、`state`（`idle` \| `queued` \| `running` \| `waiting_input` \| `waiting_external` \| `paused` \| `failed` \| `completed`）、`parent_session_id: string \| null`、`session_kind`（`primary` \| `subagent_write` \| `subagent_readonly` \| `specialist`）、`title: string \| null`、`work_item_id: string \| null`、`policy: TaskAgentPolicySummary \| null`、`last_activity_at: string \| null`、`last_context_tokens: number \| null`、`last_context_window_tokens: number \| null`、`last_output_tps: number \| null`、`runs: TaskAgentRunSummary[]`。 | 1. `parent_session_id === null` 为主会话（或专员会话），其余按 `parent_session_id` 挂到父节点下；仅单条主会话时隐藏顶部 `SessionTrackBar`。<br>2. 胶囊标签优先显示 `title`，为空时按 `session_kind` 回退（「主会话」/「写代码子 Agent」/「只读子 Agent」/「专员」）。<br>3. 初始或刷新页面时，用 `last_context_tokens`、`last_context_window_tokens` 与 `last_output_tps` 初始化底部状态行和右侧检查器读数。<br>4. 顶层 `version`、`control_revision`、`input_validity_revision` 与 `TaskView` 取最新值供写操作提交。 |

#### 7.1.4 连续对话时间线（`AgentThreadFeed`）

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 历史对话分页与初始待发队列 | `GET /api/tasks/{task_id}/agent-sessions/{session_id}/timeline` | Query：`after`（`0`～`9007199254740991`，默认 `0`，按 `turn_seq > after` 读取）、`limit`（`1`～`256`，默认 `100`）。<br>响应：`AgentSessionTimelinePage`（`session_id`、`task_id`、`items: AgentSessionTurnItem[]`、`pending_inputs: AgentSessionInputView[]`、`next_cursor: number \| null`、`has_more: boolean`）。<br>`AgentSessionTurnItem`：`session_id`、`turn_seq`、`run_id`、`kind: AgentSessionTurnKind`、`input_id`、`tool_call_id`、`child_session_id`、`payload: Record<string, JsonValue>`、`created_at`。 | 按 `turn_seq` 升序拼成单条连续对话流，不按 `run_id` 切轮次；`has_more === true` 时支持按 `after=next_cursor` 加载更多，同时用 `pending_inputs` 初始化输入框上方待发条。 |

**8 种 `AgentSessionTurnKind` 实际写入的 `payload` 字段与渲染规则**：

| `AgentSessionTurnKind` | 关联外键列 | 后端实际写入的 `payload` 字段 | 前端渲染规则 |
| --- | --- | --- | --- |
| `user_message` | `run_id`、续聊带 `input_id` | 首轮：`{ text, sender_kind: "human" }`；续聊：`{ text, sender_kind, mode }`；子会话初始目标：`{ text, sender_kind: "agent", title }`；`agent_send` 续聊：`{ text, sender_kind: "agent", mode }` | 居中 `760px` 浅强调用户消息卡片，`MarkdownView` 渲染 `text`；`sender_kind === "agent"` 时标注「主会话指派」 |
| `steer_message` | `run_id`、`input_id` | `{ text, sender_kind, interrupt_streaming: boolean }` | 同用户消息卡片，左上角加「引导」徽标；`interrupt_streaming === true` 时追加「已打断输出」 |
| `thinking` | `run_id` | `{ text }` | 默认折叠的思考块，展开用 `MarkdownView` 渲染 `text` |
| `assistant_text` | `run_id` | `{ text }` | 居中 `760px` 直接落于画布的 Agent 正文，`MarkdownView` 渲染完整 GFM 与高亮代码 |
| `tool_call` | `run_id`、`tool_call_id` | `{ tool_call_id, tool_name, action, display_kind, tool_status, operation_id, summary, arguments_summary, output_summary, has_full_io, duration_ms, ok }` | 渲染 `ToolCallCard`；折叠显示动作、关键参数、状态与耗时，展开先显示预览，`has_full_io === true` 时按需拉取 `/tools/{tool_call_id}` |
| `subagent_event` | `run_id`、`child_session_id`、可选 `tool_call_id` | 按 `payload.event` 分 5 组：<br>• `spawned`：`{ event, child_session_id, title, access_mode, state, work_item_id, workspace_id, run_id, branch? }`；<br>• `message_queued` / `message_started`：`{ event, child_session_id, input_id, mode, run_id }`；<br>• `settled`：`{ event, child_session_id, title, access_mode, state, summary }`；<br>• `integrated`：`{ event, child_session_id, title, changed_files, integrated_commit }`；<br>• `cancelled` / `cancel_requested`：`{ event, child_session_id, affected_session_ids, reason }` | 渲染或合并更新内联 `SubagentCard`，点 `child_session_id` 直接切换轨道查看子会话，合并事件展示 `changed_files` |
| `system_notice` | 可选 `run_id` | 表与契约已支持，当前后端暂未主动写入；兼容读取 `{ text?, summary?, code?, message?, detail? }` | 居中浅灰单行系统提示条 |
| `status_card` | 可选 `run_id` | 表与契约已支持，当前后端暂未主动写入；兼容读取 `{ title?, summary?, state?, code?, next_action? }` | 内联状态卡片（验收/人测/合并/人工接管动作卡同时结合 7.1.7 接口数据合成渲染） |

> 注：单条 `payload` 超过 `64512` 字节时后端会按字段优先级裁切并附加 `truncated: true`，前端遇到 `payload.truncated === true` 时展示「内容已截断」提示。

#### 7.1.5 底部输入框与运行控制（`AgentComposer`）

以下 4 个写接口**全部要求 `Idempotency-Key` 请求头**，请求体**全部必须带任务版本三元组**：`expected_version`、`expected_control_revision`、`expected_input_validity_revision`。

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 发送消息（续聊 / 引导 / 排队） | `POST /api/tasks/{task_id}/agent-sessions/{session_id}/messages`（HTTP 202） | 请求：`SendSessionMessageRequest`（版本三元组 + `content`（1～16384 字符）+ `mode?: "steer" \| "queue"`（默认 `"queue"`）+ `interrupt_streaming?: boolean`（默认 `false`）+ `model_override?: SessionModelOverride \| null`）。<br>`SessionModelOverride`：`model_config_id`、`model_name`、`reasoning_effort`（`none` \| `minimal` \| `low` \| `medium` \| `high` \| `xhigh` \| `max`）、`service_tier`、`max_output_tokens`。<br>响应：`AgentSessionMessageResult`（`command_id`、`task_id`、`session_id`、`input_id`、`code`、`state`: `"queued" \| "injected" \| "updated" \| "cancelled" \| "started" \| "rejected"`、`run_id`、`input: AgentSessionInputView \| null`）。 | 1. `interrupt_streaming: true` 仅允许配合 `mode: "steer"` 使用，否则后端返回 422 `session_message_interrupt_requires_steer`。<br>2. 会话空闲时返回 `state: "started"`；运行中返回 `state: "queued"` 并立即进入上方待发条（队列上限 64 条，满时返回 409 `agent_session_input_queue_full`）。<br>3. 仅在用户修改过模型或参数时传 `model_override`，未修改传 `null` 或省略。 |
| 编辑排队消息 / 原地转引导 | `PATCH /api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}`（HTTP 200） | 请求：`UpdateSessionMessageRequest`（版本三元组 + 至少一个变更字段：`content?`、`mode?`、`interrupt_streaming?`、`model_override?`）。<br>响应：`AgentSessionMessageResult`（`state: "updated"`、`input: AgentSessionInputView`）。 | 仅 `state === "pending"` 可编辑或点「转引导」；已被消费时后端返回 409 `agent_session_input_not_pending`，前端提示已生效并移出待发条。 |
| 撤回排队消息 | `DELETE /api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}`（HTTP 200） | 请求：`DeleteSessionMessageRequest`（版本三元组）。<br>响应：`AgentSessionMessageResult`（`state: "cancelled"`、`input: AgentSessionInputView`）。 | **`DELETE` 必须带 JSON Body**（Rust 路由白名单设置 `allows_empty_body: false`，空 Body 会报 `command_body_required`）；成功后移出待发条。 |
| 停止当前会话 | `POST /api/tasks/{task_id}/agent-sessions/{session_id}/stop`（HTTP 200 或 202） | 请求：`StopAgentSessionRequest`（版本三元组 + 可选 `reason`（1～256 字符））。<br>响应：`StopAgentSessionResult`（`command_id`、`task_id`、`session_id`、`code`、`state`: `"stopped" \| "stop_requested" \| "already_idle" \| "rejected"`、`run_id`）。 | 排队中断或仅清理待发项返回 200（`stopped`）；空闲返回 200（`already_idle`）；运行中返回 202（`stop_requested`），按钮切为「正在停止…」直到流状态退出运行态。 |

#### 7.1.6 工具完整 IO 卡片（`ToolCallCard`）

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 按需加载工具完整脱敏 IO | `GET /api/tasks/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}` | 响应：`AgentToolIoView`。<br>精确字段：`session_id`、`run_id`、`tool_call_id`、`tool_name`、`action`、`display_kind`（`diff` \| `terminal` \| `code` \| `search` \| `subagent` \| `json`）、`arguments: Record<string, JsonValue>`、`output: JsonValue \| null`、`ok: boolean \| null`、`duration_ms: number \| null`、`truncated: boolean`、`created_at`、`finished_at: string \| null`。 | 1. 完整入参与输出字段名为 `arguments` 和 `output`（不是数据库列名 `arguments_json` / `output_json`）；工具执行中 `output` 可能为 `null`。<br>2. `truncated === true` 表示超过 63488 字节上限被裁切，在展开区底部提示已按上限截断。<br>3. 按 `display_kind` 分发卡片视图，并在会话内按 `tool_call_id` 缓存结果。 |

**全部工具到 6 种 `display_kind` 的归类表**（核自 `packages/contracts/agent/tool_protocol.py`）：

| `display_kind` | 主会话 `named-r7` 工具（共 34 个：`model_name` / `action`） | 子 Agent 与专员协议增量工具（`model_name` / `action`） | 前端展开模板 |
| --- | --- | --- | --- |
| `diff`（3） | `workspace_create_file`（`workspace.create_file`）、`workspace_apply_patch`（`workspace.apply_patch`）、`workspace_delete_file`（`workspace.delete_file`） | `named-subagent-write-r1` 复用同 3 个工具 | 红绿行内 Diff（读取 `arguments.edits` / `old_text` / `new_text` / `content_utf8` 与 `output.lines_added` / `lines_removed`） |
| `terminal`（4） | `workspace_environment_logs`（`workspace.environment_logs`）、`workspace_run_test`（`workspace.run_test`）、`workspace_run_lint`（`workspace.run_lint`）、`sandbox_exec`（`sandbox.exec`） | `named-verify-r1`：`verification_run_phase`（`verification.run_phase`）；<br>`operations-tools-r2`：`incident_evidence`（`incident.evidence`） | 深色终端块（命令/套件、`exit_code`、耗时、`stdout` 与 `stderr` 分色） |
| `code`（4） | `workspace_read_file`（`workspace.read_file`）、`workspace_diff`（`workspace.diff`）、`workspace_repo_map`（`workspace.repo_map`）、`web_fetch`（`web.fetch`） | `named-subagent-readonly-r1`：`code_read_file`（`code.read_file`）、`code_repo_map`（`code.repo_map`）；<br>`named-review-r1` / `named-verify-r1`：`candidate_read_file`（`candidate.read_file`）、`candidate_diff`（`candidate.diff`） | 文件路径/URL、行号范围与 Prism 语法高亮 |
| `search`（2） | `workspace_search`（`workspace.search`）、`web_search`（`web.search`） | `named-subagent-readonly-r1`：`code_search`（`code.search`） | 按文件分组的命中行号与片段（网页搜索为标题 + 摘要 + 外链） |
| `subagent`（6） | `agent_spawn`（`subagent.spawn`）、`agent_send`（`subagent.send`）、`agent_status`（`subagent.status`）、`agent_wait`（`subagent.wait`）、`agent_integrate`（`subagent.integrate`）、`agent_cancel`（`subagent.cancel`） | 无 | 子 Agent 协作与合并状态卡，点击跳转对应子会话轨道 |
| `json`（15） | `task_read`（`task.read`）、`submit_operation`、`query_operation`、`await_operation`、`workspace_list_directory`（`workspace.list_directory`）、`workspace_status`（`workspace.status`）、`workspace_prepare_environment`（`workspace.prepare_environment`）、`workspace_control_environment`（`workspace.control_environment`）、`workspace_environment_status`（`workspace.environment_status`）、`workspace_http_probe`（`workspace.http_probe`）、`compose_validate`（`compose.validate`）、`workspace_dependency_plan`（`workspace.dependency_plan`）、`workspace_submit_candidate`（`workspace.submit_candidate`）、`build_request`（`build.request`）、`build_result`（`build.result`） | `named-subagent-readonly-r1`：`code_list_files`（`code.list_files`）；<br>`named-review-r1`：`candidate_list_directory`（`candidate.list_directory`）、`review_evidence`（`review.evidence`）；<br>`named-verify-r1`：`candidate_list_directory`、`verification_finalize`（`verification.finalize`）、`verification_result`（`verification.result`）；<br>`deployment-tools-r2`：`deployment_read_source`、`deployment_check_spec`、`deployment_read_target`、`deployment_read_result`；<br>`operations-tools-r2`：`incident_read`、`incident_version` | 紧凑键值摘要 + 可折叠格式化 JSON |

> 注：`named-subagent-write-r1` 包含 `named-r7` 去掉 6 个 `subagent` 工具后的全部 28 个工具。前端按 `display_kind` 选择模板即可。

#### 7.1.7 右侧检查器与专家模式（`TaskContextRail` + 专家区）

| UI 区域 / 组件 | 接口路由与方法 | 关键请求 / 响应类型与精确字段 | 前端渲染与交互规则 |
| --- | --- | --- | --- |
| 任务状态、阶段与阻塞项 | `GET /api/tasks/{task_id}` | 响应：`TaskView`（`task_id`、`project_id`、`delivery_id`、`state`、`version`、`control_revision`、`input_validity_revision`、`declaration`、`latest_composition`、`cancellation`、`completion_report_id`、`input_status`、`ordinary_progress_closed`、`stage`、`attention`、`work_items: WorkItemView[]`、`blockers: TaskBlocker[]`）。 | 驱动检查器顶部状态与控制按钮、阻塞提示及写操作版本号。检查器中的 `changed_files_count`、`lines_added`、`lines_removed` 与 `source_branch` 复用左侧列表当前任务的 `TaskSummaryItem`。 |
| 代码改动与 Diff 抽屉 | `GET /api/tasks/{task_id}/agent-diff/{work_item_id}` | 响应：`TaskAgentDiff`（`workspace_id`、`work_item_id`、`truncated`、`files[]`）。<br>`files[]` 单项字段：`path`、`patch: string \| null`、`binary: boolean`、`truncated: boolean`、`reason_code: string \| null`（最多 16 个文件）。 | 打开宽抽屉 `DiffViewer`；`truncated === true` 时提示截断上限。 |
| 人工接管工作区 | `GET /api/workspaces/{workspace_id}/handoffs/{handoff_id}` | 响应：`WorkspaceHandoffRecord`（`handoff_id`、`workspace_id`、`task_id`、`human_user_id`、`reason`、`state`: `"handoff_pending" \| "human_owned" \| "return_pending" \| "agent_owned"`、`takeover_spec`、`return_spec`、`baseline`、`returned`、`changes: WorkspaceChange[]`、`created_at`）。 | `TaskAgentWorkItemSummary.handoff_id` 非空时拉取；`human_owned` 时提示工作区由人工编辑中并禁止继续向 Agent 发指令，交还后拉取 `/diff` 确认人工改动。 |
| 分支与合并队列 | `GET /api/tasks/{task_id}/merge-queue`；<br>`GET /api/projects/{project_id}/merge-queue` | 任务级：`TaskMergeQueueView`（`entries: MergeQueueEntry[]`、`candidates: CandidateSnapshot[]`、`selected_report_id`、`selected_build_operation_id`、`has_more_entries`、`has_more_candidates`）。<br>项目级：`MergeQueuePage`（`items: MergeQueueEntry[]`、`next_cursor`、`has_more`、`total`）。<br>`MergeQueueEntry`：`entry_id`、`task_id`、`source`、`candidate`、`state`（`queued` \| `preparing` \| `awaiting_evidence` \| `applying` \| `merged` \| `conflict` \| `withdrawn`）、`attempt_id`、`acceptance_mode`、`review_id`、`verification_report_id`、`build_operation_id`、`created_at`。 | 展示分支与当前合入状态；`conflict` 或 `awaiting_evidence` 时给出直达审查与推进按钮。 |
| 正式验收报告 | `GET /api/tasks/{task_id}/verifications` | 响应：`VerificationListView`（`items: VerificationSummaryItem[]`：`report_id`、`candidate_id`、`round_id`、`result`、`applicability`、`usable`、`reason_code`、`evidence_ref`、`passed_count`、`failed_count`、`observed_at`）。 | 展示 `{passed_count} 通过 / {failed_count} 失败` 与可用状态，点击打开报告详情或 Markdown。 |
| 返工问题 | `GET /api/tasks/{task_id}/rework` | 响应：`TaskReworkView`（`task_id`、`issues: ReworkIssueView[]`：`issue_id`、`work_item_id`、`owner_session_id`、`source_kind`、`severity`、`title`、`reason`、`path`、`line`、`check_ids`、`state`、`resolution`）。 | 存在未解 `blocking` 项时在检查器和对话流高亮数量，支持查看路径和原因。 |
| 人工测试轮次 | `GET /api/tasks/{task_id}/human-tests` | 响应：`HumanTestSession[]`（`session_id`、`round_id`、`revision`、`candidate_id`、`verification_mode`、`state`、`tester`、`tester_display_name`、`environment_id`、`ready_at`、`expires_at`、`idle_warning_at`、`feedback`、`conclusion`、`concluded_by_display_name`）。 | 在检查器和对话流内联卡显示状态、倒计时与「打开隔离预览 / 提交结论」入口。 |
| 交付全链路进度 | `GET /api/projects/{project_id}/deliveries/{delivery_id}` | 响应：`DeliveryProgress`（`delivery_id`、`origin`、`source_id`、`source_commit`、`target_branch`、`task_id`、`task_state`、`completion_report_id`、`merge_entry_id`、`merge_state`、`build_operation_id`、`build_step`、`final_check`、`release_check`、`release_id`、`release_valid`、`release_invalid_reasons`、`deployments`、`related`、`actions: DeliveryActionHint[]`、`last_completed`、`current`、`final_result`）。 | 渲染「开发 → 验收 → 合入 → 发布」进度条，并将 `actions[]` 中 `allowed === true` 的项渲染为快捷按钮。 |
| 专家模式：单次 Run 请求与账单明细 | `GET /api/tasks/{task_id}/agent-runs/{run_id}` | 响应：`TaskAgentRunDetail`（含 `requests: TaskAgentRequestSummary[]`、`tool_timeline`、`evidence_refs`、`waits`、`operation_ids`、`handoff`、`truncated`）。<br>`TaskAgentRequestSummary`：`request_record_id`、`state`（`observed` \| `unknown`）、`service_tier`、`reserved_cost`、`calculated_cost`、`billed_amount`、`billed_currency`、`model_name`、`input_tokens`、`cached_input_tokens`、`output_tokens`、`latency_ms`、`created_at`。 | 默认隐藏；专家模式下从 `TaskAgentSessionSummary.runs[]` 选中 `run_id` 加载，展示逐次请求耗时、Token/缓存、计算费用、外部账单与 `operation_ids`。 |

---

### 7.2 `agent-session-stream-r1` 实时流事件与帧处理表

接口入口：`GET /api/tasks/{task_id}/agent-sessions/{session_id}/stream?after={cursor}`（`after` 范围 `0`～`9007199254740991`）。

- **跨 Run 单调游标**：后端按会话下 `agent_runs` 顺序分配 `run_index`（从 0 起），帧序号按 `seq = run_index * 4096 + run_seq` 单调递增；前端只需记录会话级最大 `cursor`，续跑切新 Run 无需重置状态。
- **25 秒窗口自动重连**：服务端单次连接最长保持 `25.0` 秒后正常结束，Tauri 派发 `kind: "end"`（`data: null`），前端立刻带当前 `cursor` 无感续连。

#### 7.2.1 5 类 SSE `event:` 与连接状态处理

| SSE `event:` | 载荷类型 | 终态 | 前端重连与状态处理 |
| --- | --- | --- | --- |
| `chunk` | `AgentSessionStreamFrame`（`schema_revision: "agent-session-stream-r1"`） | 否 | 校验 `session_id` 且 `seq > lastAppliedSeq`，推进 `cursor = Math.max(cursor, frame.seq)` 并按 7.2.2 更新状态机 |
| `status` | `AgentSessionStreamStatus`（`session_id`、`run_id`、`state`、`request_count`、`cursor`、`pending_input_count`、`pending_inputs`、`metrics`） | 否 | 立即刷出 `rAF` 缓冲；推进 `cursor`；更新会话 `state`、`pending_inputs` 与非空 `metrics` |
| `done` | `AgentSessionStreamStatus` | **是** | 会话进入 `completed`（或任务终态）且帧已读完时下发；刷出缓冲、更新终态、停止重连，静默校准 `agent-summary` 与 `/timeline` |
| `access_revoked` | `{ code: "authorization_changed" }` | **是** | 立即断开且不重连，交由 `useHubSync` 重建权限范围 |
| `unavailable` | `{ code: string }` | **是** | 断开连接；会话未终态时按退避（`1500ms → 3000ms → 6000ms`）带 `cursor` 重连，顶部显示轻量重连条 |

> Tauri 本地连接事件：`end`（25 秒到期，立即带 `cursor` 续连）、`offline`（断网退避重连）、`not_found`（404 停止重连）、`reset`（409 停止重连并重拉 `/timeline`）、`incompatible`（协议或帧大小异常，停止重连并提示刷新）。

#### 7.2.2 11 类 `AgentSessionStreamFrame.kind` 帧处理表

**去重与合帧规则**：
1. **与 `/timeline` 去重**：进入会话先拉 `/timeline` 再订阅流。流帧按 `seq > lastAppliedSeq` 去重；`user_message` 按 `input_id`（无则按 `run_id + kind + text`）去重；`tool_call` / `tool_result` 按 `tool_call_id` 原地合并更新；`thinking_delta` / `text_delta` 暂存当前 `(run_id, request_sequence)` 草稿块，待 `/timeline` 同步归档后由归档项替换。
2. **`requestAnimationFrame` 合帧**：`thinking_delta`、`text_delta`、`metrics` 先写入 ref 缓冲，每帧批量提交 React；收到结构化事件（`tool_call`、`tool_result`、`user_message`、`input_queue`、`subagent`、`status`、`done`、`end`）前立即同步刷出，切换 `session_id` 或卸载时取消挂起的 `rAF`。

| `frame.kind` | 实际写入的有效字段 | 前端状态机更新动作 |
| --- | --- | --- |
| `request_started` | 正常：`request_sequence`、`request_record_id`、`model_name`、`api_protocol`、`reasoning_effort`、`service_tier`。<br>重试：仅 `summary`（`model_request_retry:<reason>:<attempt>/<max>:<delay_ms>`） | 记录当前请求模型与推理强度；若为瞬时重试则在运行提示区显示重试次数与等待毫秒，不新建对话气泡 |
| `thinking_delta` | `text` | 追加至当前思考草稿，经 `rAF` 刷新折叠思考块 |
| `text_delta` | `text` | 追加至当前正文草稿，经 `rAF` 刷新 `MarkdownView` |
| `tool_call` | `tool_call_id`、`tool_name`、`action`、`display_kind`、`tool_status`（`streaming` \| `executing`）、`arguments_summary`、`has_full_io` | 先刷出文本草稿；按 `tool_call_id` 创建或更新 `ToolCallCard`，展示预览入参与执行态 |
| `tool_result` | `tool_call_id`、`tool_name`、`action`、`display_kind`、`tool_status`（`returned` \| `retry` \| `deferred`）、`operation_id`、`summary`、`output_summary`、`has_full_io`、`duration_ms`、`ok` | 按 `tool_call_id` 原地更新完成态、耗时、`ok` 与输出预览；`has_full_io === true` 时显示「展开全部」按钮 |
| `user_message` | `text`、`input_id`、`input_mode`（`steer` \| `queue`）、`input_state` | 先刷出缓冲；按 `input_id` 去重插入对话流，并从 `pendingInputs` 移除对应项 |
| `input_queue` | `pending_inputs: AgentSessionInputView[]` | 立即覆盖底部待发消息条，与 `status.pending_inputs` 共用同一份 `pendingInputs` 状态 |
| `subagent` | `child_session_id`、`child_title`、`child_state`、`summary` | 契约与写入器已预留，后端运行时当前不主动发射此帧；前端保留兼容更新逻辑，实际以收到 `display_kind === "subagent"` 的 `tool_result` 或 `sync-r1` 的 `tasks` 事件时静默刷新 `agent-summary` 并按 `after=lastTurnSeq` 增量拉取 `/timeline` 为准 |
| `metrics` | `metrics: AgentSessionMetrics`（流式中每 0.5s 推 `ttft_ms`、`generation_ms`、`context_window_tokens`、`output_tps`；请求结束补全精确 `context_tokens`、`context_usage_ratio`、`input_tokens`、`cached_input_tokens`、`output_tokens`） | 仅合并非空字段（不让流中估算覆盖已有精确 `context_tokens`），经 `rAF` 更新底部状态行与右栏进度条 |
| `status` | `session_state`、`summary`、`text`（`handoff_started` 会归一化为三字段皆空） | 更新会话态或轻量提示；三字段皆空时显示「正在整理本轮结论」，不清空既有对话 |
| `truncated` | `summary`（`"agent_stream_truncated"`） | 单 Run 达 4096 帧上限时触发；提示「本轮实时流已达上限，已切换时间线归档」，按 `after=lastTurnSeq` 拉取 `/timeline` 补齐并保持连接 |

---

### 7.3 `sync-r1` 项目同步与局部刷新域映射

项目同步流 `GET /api/projects/{project_id}/events` 经 `220ms` 防抖汇总 `affected_domains`（写命令响应头 `X-CloudHelm-Affected-Domains` 走同一刷新路径），按域递增 `domainRevs`。三栏工作台各区域只订阅必要域，避免刷新打断流连接或清空草稿：

| 命中 `affected_domains` | 缓存失效前缀与 `domainRevs` | 三栏工作台局部刷新范围 |
| --- | --- | --- |
| `tasks` | 失效 `/api/projects/{id}/tasks`、`/api/tasks/`、`/api/human-tests/`、`/api/workspaces/`；`domainRevs.tasks++` | 1. **左栏**：静默重拉任务列表，更新状态点、改动行数、子 Agent 数与 `attention`，保持搜索词与折叠态。<br>2. **中栏**：静默重拉 `agent-summary` 刷新会话树与版本三元组；**保持会话流不断开、不清空草稿**；Run 结束或子 Agent 变动时按 `after=lastTurnSeq` 增量校准 `/timeline`。<br>3. **右栏**：静默重拉 `TaskView`、Diff、人工接管、验收、返工与人测列表。 |
| `inbox` | 失效 `/api/projects/{id}/inbox`；`domainRevs.inbox++` | 仅更新导航角标与待人工决策/人测提醒，不重渲染对话正文。 |
| `merge_queue` | 失效 `/api/projects/{id}/merge-queue`、`/api/merge-queue/`；`domainRevs.mergeQueue++` | 仅刷新右栏分支与合并队列卡片及合并队列面板。 |
| `deliveries` | 失效 `/api/projects/{id}/deliveries`；`domainRevs.deliveries++` | 若当前任务有 `delivery_id`，静默刷新交付进度条与快捷按钮。 |
| `project` | 失效 `/api/projects`、`/api/model-configs`；`domainRevs.project++` | 更新项目名与 `project.revision`；处于空态启动页或打开模型菜单时局部刷新仓库、源码版本与模型目录。 |

---

### 7.4 步骤六 Tauri 原生流与前端契约类型衔接清单

#### 7.4.1 Tauri 原生流与桥接改动

| 文件 | 改动项 | 具体要求 |
| --- | --- | --- |
| `apps/desktop/src-tauri/src/stream.rs` | 替换订阅 / 退订命令 | 删除 `hub_subscribe_agent_run`、`hub_unsubscribe_agent_run`；新增 `hub_subscribe_agent_session`（`task_id`、`session_id`、`after: u64`、`subscription_id`、`generation`）与 `hub_unsubscribe_agent_session`（`subscription_id: Option<String>`）。 |
| `apps/desktop/src-tauri/src/stream.rs` | 路由、游标与缓冲上限 | URL 改为 `{base}/api/tasks/{task_id}/agent-sessions/{session_id}/stream?after={after}`；校验 `identifier`；`after` 上限从 `4096` 改为 **`9_007_199_254_740_991`**；`AGENT_PROFILE.max_buffer_bytes` 从 `131_072`（128 KiB）提至 **`524_288`**（512 KiB）；保持向 `"main"` 窗口发射 `"hub-agent-stream"` 事件。 |
| `apps/desktop/src-tauri/src/main.rs` | 注册新 IPC 命令 | 在 `tauri::generate_handler![...]` 中替换为 `stream::hub_subscribe_agent_session` 与 `stream::hub_unsubscribe_agent_session`。 |
| `apps/desktop/src-tauri/src/bridge.rs` | 流句柄槽位管理 | 默认沿用单槽 `HubState.agent_stream`，切换主/子会话轨道时 `abort()` 上一条订阅，后台子会话通过 `sync-r1` 的 `tasks` 域事件与 `agent-summary` 更新；若后续需要同时订阅多轨道，改为限额 4 槽 `HashMap` 并在登出/清理时全部 `abort()`。 |
| `apps/desktop/src/hub/useHubSync.ts` | 切项目 / 登出退订 | 将第 88 行 `hub_unsubscribe_agent_run` 替换为 `hub_unsubscribe_agent_session`。 |
| `apps/desktop/src-tauri/src/routes_generated.rs` | 路由白名单核对 | 步骤四已生成至 `hub-api-r40`，已覆盖 `POST/PATCH/DELETE /messages[/{input_id}]`、`POST /stop`、`GET /timeline` 与 `GET /tools/{tool_call_id}`，无需手改。 |

#### 7.4.2 前端 TypeScript 契约类型补齐与清理（`apps/desktop/src/types.ts`）

1. **在 `apps/desktop/src/types.ts` 顶部补充导入与派生别名**（`export * from "./hub-contract.generated"` 只对外重导出，不进入当前文件作用域，需要单独 `import type`）：

```ts
import type {
  AgentSessionInputView,
  AgentSessionTurnItem,
  AgentToolIoView,
  TaskAgentSessionSummary,
} from "./hub-contract.generated";

export type AgentSessionState = TaskAgentSessionSummary["state"];
export type AgentSessionKind = TaskAgentSessionSummary["session_kind"];
export type AgentSessionTurnKind = AgentSessionTurnItem["kind"];
export type AgentSessionInputMode = AgentSessionInputView["mode"];
export type AgentSessionInputState = AgentSessionInputView["state"];
export type ToolDisplayKind = AgentToolIoView["display_kind"];
```

   其余 JSON 契约类型直接从 `hub-contract.generated.ts` 复用：`AgentSessionMessageResult`、`AgentSessionTimelinePage`、`SendSessionMessageRequest`、`UpdateSessionMessageRequest`、`DeleteSessionMessageRequest`、`StopAgentSessionRequest`、`StopAgentSessionResult`、`SessionModelOverride`、`TaskAgentSummary`、`TaskAgentRunDetail`、`TaskSummaryItem`、`TaskPage`、`CreateProjectTask`、`ProjectTaskResult`、`ModelConfigCatalogView`、`EffectiveModelSelection`。

2. **在 `apps/desktop/src/types.ts` 补齐未生成的 SSE 协议类型**（SSE 端点响应为 `text/event-stream`，未导出到 `hub-contract.generated.ts`；`SyncEvent` 已在 `types.ts` 定义，直接沿用即可）：

```ts
export interface AgentSessionMetrics {
  context_tokens?: number | null;
  context_window_tokens?: number | null;
  context_usage_ratio?: number | null;
  input_tokens?: number | null;
  cached_input_tokens?: number | null;
  output_tokens?: number | null;
  ttft_ms?: number | null;
  generation_ms?: number | null;
  output_tps?: number | null;
}

export type AgentSessionStreamFrameKind =
  | "request_started"
  | "thinking_delta"
  | "text_delta"
  | "tool_call"
  | "tool_result"
  | "user_message"
  | "input_queue"
  | "subagent"
  | "metrics"
  | "status"
  | "truncated";

export interface AgentSessionStreamFrame {
  schema_revision: "agent-session-stream-r1";
  session_id: string;
  run_id?: string | null;
  seq: number;
  kind: AgentSessionStreamFrameKind;
  created_at: string;
  request_sequence?: number | null;
  request_record_id?: string | null;
  model_name?: string | null;
  api_protocol?: ApiProtocol | null;
  reasoning_effort?: ReasoningEffort | null;
  service_tier?: string | null;
  text?: string | null;
  input_id?: string | null;
  input_mode?: AgentSessionInputMode | null;
  input_state?: AgentSessionInputState | null;
  pending_inputs?: AgentSessionInputView[] | null;
  tool_call_id?: string | null;
  tool_name?: string | null;
  action?: string | null;
  display_kind?: ToolDisplayKind | null;
  tool_status?: "streaming" | "executing" | "returned" | "retry" | "deferred" | null;
  operation_id?: string | null;
  summary?: string | null;
  arguments_summary?: string | null;
  output_summary?: string | null;
  has_full_io?: boolean | null;
  duration_ms?: number | null;
  ok?: boolean | null;
  child_session_id?: string | null;
  child_title?: string | null;
  child_state?: AgentSessionState | null;
  session_state?: AgentSessionState | null;
  metrics?: AgentSessionMetrics | null;
}

export interface AgentSessionStreamStatus {
  schema_revision: "agent-session-stream-r1";
  session_id: string;
  run_id?: string | null;
  state: AgentSessionState;
  request_count: number;
  cursor: number;
  pending_input_count: number;
  pending_inputs: AgentSessionInputView[];
  metrics?: AgentSessionMetrics | null;
}

export interface AgentSessionStreamNotice {
  subscription_id: string;
  kind:
    | "chunk"
    | "status"
    | "done"
    | "end"
    | "access_revoked"
    | "unavailable"
    | "not_found"
    | "incompatible"
    | "offline"
    | "reset";
  data: unknown;
}

export interface SyncBatch {
  schema_revision: "sync-r1";
  stream_id: string;
  cursor: number;
  events: SyncEvent[];
}

export type Batch = SyncBatch;
```

3. **步骤六同步清理旧单 Run 流与废弃模式类型**：
   - 从 `apps/desktop/src/types.ts` 移除 `CollaborationMode`（`hub-api-r40` 已移除 `TaskView["collaboration_mode"]`）以及旧单 Run 流类型 `AgentRunStreamChunkKind`、`AgentRunStreamChunk`、`AgentRunStreamStatus`、`AgentRunStreamNotice`；
   - 删除 `apps/desktop/src/components/AgentRunLiveStream.tsx` 桶重导出文件及 `apps/desktop/src/components/agent-stream/` 下旧单 Run 流文件，将 `apps/desktop/src/__tests__/hubStreamAndError.test.tsx` 迁移到 `agent-session-stream-r1`。
