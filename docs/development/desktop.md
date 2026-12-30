# Desktop 客户端与项目同步

Desktop 客户端源码位于 [apps/desktop](../../apps/desktop/README.md)，基于 Tauri 2 + React 19 + TypeScript 开发，与 Hub API 保持同版配对（现行版本与协议基线见[支持矩阵 §1](../acceptance/support-matrix.md#1-当前组件与协议基线)，连接时自动核对协议版本）。全部 TypeScript 接口类型与 Rust 原生路由白名单由 `apps/desktop/scripts/generate-hub-contract.mjs` 从 [hub.json](../../packages/contracts/openapi/hub.json) 统一生成。首页轻量概览协议为 `overview-r1`，增量事件流协议为 `sync-r1`（由后端下发 `affected_domains` 与 `affected_binding_ids`），待办聚合协议为 `inbox-r1`，Agent 会话实时流协议为 `agent-session-stream-r1`。

## 启动、构建、打包与连接 Hub

Desktop 的前端依赖、TypeScript 检查、自动化测试、Rust/Tauri 编译与 Windows 安装包打包直接在 Windows 本机执行（由 `apps/desktop/package-lock.json` 与 `apps/desktop/src-tauri/Cargo.lock` 锁定依赖）：

```powershell
Set-Location E:\Project\CloudHelm\apps\desktop
npm.cmd ci --no-audit --no-fund
npm.cmd run desktop:dev
```

- 构建不含安装器的调试版可执行文件：`npm.cmd run desktop:build -- --debug`（产物位于 `apps/desktop/src-tauri/target/debug/cloudhelm-desktop.exe`）。
- 构建 Windows 正式 NSIS 安装包：`npm.cmd run desktop:package`（产物位于 `apps/desktop/src-tauri/target/release/bundle/nsis/CloudHelm_0.35.0_x64-setup.exe`）。
- 图标源文件为 `apps/desktop/src-tauri/icon.svg`，修改后运行 `npx.cmd tauri icon src-tauri/icon.svg --output src-tauri/icons` 重新生成图标集。

Hub、PostgreSQL 与 Worker 运行在 Linux/WSL 环境。按[Hub 开发与维护](hub.md)初始化或升级数据库、启动服务并建立用户后，在 Desktop 中连接：

1. **账号密码登录与双令牌无感刷新（推荐）**：填写 Hub 根地址（正式环境强制 HTTPS 与系统 TLS 校验），输入用户名与密码即可登录。登录成功后由 Rust 原生层接收短访问令牌（`cha1_`）和长刷新令牌（`chr1_`）并加密写入 Windows 凭据管理器（服务名 `com.cloudhelm.desktop`），不写入前端存储或本地明文文件。短令牌临近过期或请求遇到 `401` 时，原生层自动用长刷新令牌调用 `/api/auth/refresh` 轮换新令牌并重试，整个过程对界面无感。
2. **一次性配对码登录**：管理员运行 `bash scripts/cloudhelm.sh bootstrap-demo`、`modules.identity.cli issue-pairing-code`，或由已登录用户在桌面端生成短配对码（格式 `CH-XXXX-XXXX`，默认 10 分钟内有效、用后即废），在登录页切到「配对码登录」输入即可完成连接。
3. **多账号保存、一键登录与侧边栏快速切换**：客户端支持类似 QQ 的多账号管理，可同时保存多个 Hub 地址与账号（按账号隔离凭据和本地加密对话缓存）。在登录页可直接点击已保存账号一键登录或移除保存记录；进入工作台后，点击左侧任务栏底部的当前账号菜单即可直接切换到其他已保存账号，或退出登录（调用 `/api/auth/logout` 或 `/api/auth/revoke` 吊销服务端会话）。已不再提供旧版会话令牌文件导入入口。
4. 已登录用户可在「设置 → 连接与诊断」修改密码（改密后保留当前会话，同时服务端自动吊销该账号在其他设备上的旧会话）、生成一次性配对码给其他窗口使用，或点击退出登录。断开客户端不会中断 Hub 正在自动推进的任务。

WSL 本机联调时，Hub API 开启 `--dev-loopback-port 19080` 后，客户端可填 `http://127.0.0.1:19080` 并勾选允许本机回环 HTTP 接口。

Desktop 收到项目概览或待办聚合时，结合 Hub 返回的 `captured_at` 与往返耗时在应用内校准相对时间、审批倒计时及审批有效期，日期按 Windows 本地时区展示。

## 界面布局：Apple HIG 对话式工作台

Desktop 全部 5 个界面均按 Apple Human Interface Guidelines 减噪重构。登录后默认直接进入 `tasks` 对话式工作台，由左侧任务与导航边栏（`TaskThreadSidebar`）、中间主对话区（`ConversationalWorkspace`）以及右侧互斥展示的独立多标签子 Agent 侧边栏（`SubagentSidePane`）或功能栏（`TaskContextRail`）组成，配顶部工具栏（`ShellHeader`）、全局右侧抽屉与底部状态栏。顶栏提供 **日常视图 / 专家运维** 双层视图切换（偏好本地记忆，默认日常视图）：

- **日常视图**：围绕「建项目 → 提需求 → 连续对话推进与单一交付进度卡（看进度、预览人测、补配置、批准上线、一键修复故障）」展开。首次接入远端节点默认走一键探测与推荐配置，节点配额自动按单安装节点硬上限预填推荐值。
- **专家运维**：完整展开环境 6 页签运维控制台、右侧功能栏底部的 `ExpertRunInspector`（底层 Run、逐次请求与账单明细、专员审查与资源预留）、逐服务混合版本对比、通知逐次投递与人工核对、回滚、加密备份还原与本机应急管理。
- **顶部栏（`ShellHeader`）**：提供左侧栏折叠按钮、项目切换器（按名称搜索、按项目 ID 直达、分页加载与「新建项目」）、`Ctrl+K` 全局命令面板入口、日常/专家模式切换、Hub 与 Worker/远端节点在线状态胶囊、`system`/`light`/`dark` 三态主题切换、手动刷新按钮以及右侧功能栏折叠按钮。
- **互斥右侧栏、三态主题与窄屏抽屉**：
  - 主题支持 `system`（跟随系统）、`light`（浅色）与 `dark`（深色）三态循环，实时监听系统深浅色切换并同步原生窗口标题栏。
  - 右侧功能栏（`TaskContextRail`）与多标签子 Agent 侧边栏（`SubagentSidePane`）各自独立管理状态且互斥展示：打开子 Agent 侧边栏时自动隐藏右侧功能栏，切回右侧功能栏时自动隐藏子 Agent 侧边栏并保留已打开标签（在功能栏「会话关系」卡和顶部轨道条提供一键恢复入口），隐藏子 Agent 侧边栏后回到宽敞双栏，不再四栏挤在一起；两者均支持拖拽调宽（`ResizablePane`）并记忆宽度。
  - 窗口宽度小于 `1360px` 时右侧功能栏自动收起为浮层；小于 `1120px` 时左侧任务栏、右侧功能栏与子 Agent 侧边栏均以独立浮层抽屉展示，拉宽后自动恢复用户原有的折叠偏好。
  - 全部弹窗、抽屉、命令面板和窄屏浮层抽屉统一接入 `ModalShell` 焦点陷阱（`useFocusTrap`）与全局 `Escape` 栈（`useOverlayLayer`），按 `Escape` 分层关闭最顶层浮层并将焦点归还原触发元素；样式响应系统 `prefers-reduced-motion` 与 `prefers-contrast: more`。
- **原生桌面端浏览器行为屏蔽**：
  - `apps/desktop/src-tauri/tauri.conf.json` 与 `apps/desktop/src-tauri/src/main.rs`（`harden_main_webview`）关闭 WebView2 状态栏、缩放控制、内置错误页、默认脚本弹窗、浏览器扩展与拖拽响应，并在正式包关闭 DevTools。
  - `apps/desktop/src/lib/desktopChrome.ts` 屏蔽空白区浏览器右键菜单（保留输入框菜单、已选中文本复制与自定义右键菜单）、`F5`/`F7`/`Ctrl+R`/`Ctrl+P`/`Ctrl+S`/`Ctrl+U`、缩放快捷键与 `Ctrl+滚轮`、`Alt+←/→` 历史前进后退、正式包 `F12`/`Ctrl+Shift+I`/`Ctrl+Shift+J` 以及拖拽文件/链接跳转。
  - `apps/desktop/src/styles/base.css` 默认关闭整页选择与图片/链接幽灵拖拽，同时保留对话正文、用户气泡、代码块、工具输出、Diff、日志与输入框区域的可划选复制。
- **左侧任务与导航边栏（`TaskThreadSidebar`）**：
  - 顶部提供「新建任务」按钮与任务搜索框（250ms 防抖，支持键盘方向键切换）；列表区置顶优先排序（已置顶任务排在最前，按置顶时间降序；未置顶任务按创建时间降序），展示进行中与待回复任务（置顶标识、状态点——主开发会话已回复完毕停在 `waiting_input` 且无活跃 Run 或后台自动推进任务时显示「等待回复」`awaiting_reply`，不再误标为「自动开发中」、相对耗时、代码改动统计 `+N -M`、子 Agent 数量与运行态徽标）以及默认折叠的「已收尾（数量）」分组（展开按需加载已完成/已取消任务）。
  - 在任务行右键或点击更多按钮，可快捷「置顶任务 / 取消置顶」、「修改标题」（行内编辑，回车保存、`Escape` 取消，调用 `PATCH /api/tasks/{task_id}`）、启动/暂停/继续、取消或删除任务。
  - 底部收拢为 **4 项模块入口**（**工作台** / **发布与环境** / **故障** / **设置**，带实时待办角标）与当前账号快捷入口。折叠后保留图标栏与悬浮提示。
- **全局抽屉、右上角通知与底部状态栏**：全局抽屉统一承载交付进度、操作核对、业务事件流、代码差异、版本详情、部署计划与权限明细。操作提示条停靠在顶栏下方右上角悬浮展示（避免遮挡底部发送与停止按钮）；所有业务报错优先直接展示后端返回的中文原因与排障建议。底部状态栏左侧显示实时同步状态与上次同步时间，右侧显示命令记录中心（`ReceiptCenter`）与当前客户端版本号。

### 常用快捷键

| 快捷键 | 作用 |
| --- | --- |
| `Ctrl+K` | 打开或关闭全局命令面板 |
| `Ctrl+N` | 进入新建任务启动页（无弹层打开时） |
| `Ctrl+B` | 折叠或展开左侧任务栏 |
| `Ctrl+Alt+I` | 折叠或展开右侧任务检查器 |
| `Ctrl+/` | 展开左侧任务栏并聚焦任务搜索框 |
| `Ctrl+Alt+←` / `Ctrl+Alt+→` | 在主会话与子 Agent 会话轨道间切换 |
| `Enter` / `Ctrl+Enter` | 底部输入框发送消息（`Shift+Enter` 换行；空态启动页按 `Ctrl+Enter` 一步创建并启动） |
| `Alt+S` | 会话运行中在「排队（`queue`）」与「引导（`steer`）」模式间切换 |
| `Ctrl+.` | 停止当前运行中的会话 |
| `↑` | 底部输入框为空且存在待发消息时，快速编辑最新一条排队消息 |
| `Escape` | 关闭栈顶弹层或退出行内编辑 |

### 1. 任务与对话式工作台（`tasks`）

登录后默认直接进入 `tasks` 对话式工作台（也可切换至「合并队列」查看各分支排队条目、`IntegrationAttempt` 构建/验收状态、冲突文件与人工审查操作，详见[项目合并队列](merge-queue.md)）：

- **新建任务空态（`NewTaskEmptyStage`）**：点击「新建任务」或当前项目无活跃任务时，中间区居中展示「要在 `<项目名>` 中构建什么？」与大输入框（移除了手动标题栏，并去除输入框内层多余的蓝色聚焦框，统一由外层输入卡片呈现聚焦状态）。提交时先由首条消息清洗 Markdown 后生成占位标题，主会话首次启动时由 AI 并行生成简短任务标题并自动更新（若用户已手动改名则不覆盖）；输入一句话按 `Ctrl+Enter` 即可一步建任务并自动启动主会话。输入框下方提供仓库/版本（含跟踪最新提交）、默认模型、预算以及折叠高级选项（目标分支、人工测试策略、可写路径规则与原始 JSON 声明）。
- **独立多标签子 Agent 侧边栏（`SubagentSidePane`）与顶部轨道条（`SessionTrackBar`）**：主会话派生写代码或只读子 Agent（或存在专员会话）后，可从顶部轨道条、对话内子 Agent 卡片或功能栏「会话关系」卡打开独立的 `SubagentSidePane`，以多标签并行查看各子会话的实时流与完整时间线，并直接在侧边栏中续发消息或停止。打开子 Agent 侧边栏时自动隐藏右侧功能栏，切回右侧功能栏时自动隐藏子 Agent 侧边栏并保留已打开标签（支持一键恢复），关闭或隐藏后回到宽敞双栏；也支持关闭单个标签及使用 `Ctrl+Alt+←/→` 快速切轨。
- **连续对话流、尾部优先加载与折叠式工具汇总组（`AgentThreadFeed` / `ToolActivityGroup`）**：将时间线与实时流合并为单条连续对话，打开旧对话时默认尾部优先加载最新 50 条（`tail=true`），向上滚动接近顶部时优先命中本机加密对话缓存或按 `before` 分页动态加载更早消息，保持可视位置 0 跳动锚定并与折叠工具组无缝拼接；实时流借助每段思考/正文的 `(request_sequence, part_index)` 步骤键与 `/timeline` 返回的 `stream_cursor` 衔接，重连不产生重复消息。用户消息采用右对齐气泡展示，连续的工具调用与思考步骤自动折叠为单行可点击切换的汇总组（`ToolActivityGroup`，按编辑、读取、命令、搜索与子 Agent 汇总动作数与状态）。切换会话自动记忆并恢复滚动位置；正式验收、人工测试、工作区接管/交还、合并队列冲突/待接受与只读完成报告以操作卡片内嵌在对话流底部就近处理。
- **GFM Markdown 与双主题代码高亮（`MarkdownView.tsx`）**：基于 `react-markdown`、`remark-gfm` 与 `prism-react-renderer` 渲染全部对话文本、思考块与子 Agent 摘要，支持表格、任务列表、流式未闭合代码块自动补齐、浅/深双主题 Prism 语法高亮、长代码块折叠、一键复制与安全 `http`/`https` 外链打开。
- **6 类工具完整脱敏 IO 卡片与子 Agent 进度卡（`ToolCallCard` / `SubagentCard`）**：单条工具默认折叠显示动作名、关键参数与耗时；点击后沿左侧细引导线原地展开（不跳宽），按 6 种 `display_kind` 渲染红绿行内 Diff（`diff`）、终端命令与完整 `stdout`/`stderr`（`terminal`）、带行号高亮代码（`code`）、搜索命中（`search`）、子 Agent 进度（`subagent`）或 JSON（`json`），带完整 IO 标记时按需拉取 `GET /api/tasks/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}` 并本地缓存。`SubagentCard` 展示隔离写（含分支名）或只读模式、实时状态、Markdown 摘要、已合并文件与冲突提示，支持一键在侧边栏打开子会话、续发消息或确认停止。
- **常驻底部输入栏（`AgentComposer`）**：
  - 空闲时直接发消息续聊（草稿按会话暂存在 `sessionStorage`），点击左下模型标签可在同一会话内随时切换模型配置、模型名、推理强度与服务档位。
  - 运行中支持在 **排队（`queue`）** 与 **引导（`steer`）** 之间切换（`steer` 模式可勾选「立即打断输出」触发流式打断），并提供一键停止按钮。
  - 输入框上方列出待发消息队列条，支持行内编辑、一键「转引导」（`PATCH`）与撤回排队消息（`DELETE`）。
  - 工具栏常驻当前上下文长度、占比百分比与生成速率（TPS），悬停或聚焦展开明细，将「当前上下文窗口」（最近一次请求的输入、缓存命中、缓存写入、输出 Token、TTFT 与生成耗时）与「本会话累计消耗」（跨 Run 累计请求数与 Token 用量，缺 usage 的请求单独标注）拆开展示。
- **右侧功能栏（`TaskContextRail`）与「会话关系」**：按卡片集中展示任务状态与启停控制、代码改动统计与「查看全部 Diff」/「人工接管」入口（详见[工作区接管与交还](handoffs.md)）、源/目标分支与合并队列入口、四步进度（开发 → 验收 → 合入 → 发布）及验收/人测/返工/交付快捷入口、当前上下文窗口占用与本会话累计 Token 用量、单次生成 TPS/并发子 Agent 数、双色预算进度条（计算费用与待核对预留分开展示，同时列出外部账单），以及「会话关系」分组卡片（`SessionRelationsCard`，分别展示运行中的子 Agent 与默认折叠的「之前的子 Agent」，结束当前轮次的子 Agent 标注绿色「已完成」，点击即可在子 Agent 侧边栏打开或聚焦）。切至「专家运维」时底部展开 `ExpertRunInspector`，可排查底层 Run、逐次模型 HTTP 请求与账单、关联 Operation ID、专员审查与返工面板以及 Runner 物理资源预留。

### 2. 工作台（`inbox`）

点击左侧「工作台」进入减噪重构后的 `InboxPanel`（居中限宽 `960px`），集中查看当前项目需要拍板的事项与后台运行状态：

- **冷启动引导**：项目尚未完成「配置 AI 模型 → 导入代码仓库 → 绑定发布环境」三项准备时，顶部显示分步进度与直达入口。
- **自动流水线进度条**：展示正在后台自动推进的 5 步任务（启动 → 开发 → 验收 → 合入完成 → 准备发布），点击直达对应任务。
- **去重分组待处理列表**：按优先级去重分组展示线上故障处置、待批准上线（含任务目标、改动高亮、涉及路径、受影响服务、数据库迁移摘要、预检状态及代码差异查看按钮）、需补充新配置（仅列缺少的必填参数、密钥或配置文件）、待人工测试与阻塞任务（写明阻塞原因与下一步入口）。

### 3. 发布与环境（`deploy`）

顶部子页签在 **环境列表**、**版本库** 与 **服务器节点** 之间切换：

- **服务器节点**：具备 `project.manage` 权限的用户可通过「接入新节点」向导独立核对 SSH 主机指纹，自动安装并登记 Remote Agent（凭据经 `hub_submit_secret` 不落盘通道提交），也可管理节点隧道重连、重启重新登记与本机应急控制权交还。同一目标机支持绑定多个独立环境（各自独立端口、网络与资源配额）。
- **版本库**：集中查看项目已打包的全部 Release、构建提交、运行配置声明与各环境部署历史，支持选择任意版本发起「部署其他版本」。
- **环境列表与环境详情**：每张环境卡片经减噪重构为单行头部、三格概览条（节点在线状态、当前线上版本、最新可用 Release）与单行已部署应用入口，环境运维控制台默认折叠；展开后的键值网格适配长标题折行，防止溢出重叠。展开运维控制台（或处于专家模式）时包含 **6 个页签**：
  - **状态与部署**：查看逐服务运行状态与实际来源版本（区分已确认线上版本、目标版本及执行器接管等待）、版本核对结果、一键批准待批计划或通过 SSH 隧道「打开已部署应用」。
  - **密钥与配置**：按后端 `adopted_services` / `live_services` 分开展示「最近上传 / 下次选用 / 线上实际生效」（只上传不改线上标记）；支持新增或轮换 Hub 托管的环境变量密钥（提交后立即清空输入不回显）、上传机密文件（≤ 256 KiB）或维护普通配置文件（UTF-8 ≤ 64 KiB），补齐部署缺项时也可在表单行内快捷录入。
  - **服务重启**：按服务核对约束（如数据库服务不直接重启），无故障发起或审批常驻服务重启并查看最近重启记录。
  - **部署记录与回滚**：新建计划弹窗接入 `/config-preview` 与逐服务配置编辑，版本对比按各服务上次确认的线上配置计算差异；查看历史与当前计划、每步进度、回滚与数据库迁移审批信息、失败恢复计划、首装清理确认，以及按历史成功部署或指定 Release 生成回滚计划。
  - **日志与监控**：切换「实时日志」（支持按服务过滤和 SSE 实时跟踪）与「监控探针」（配置多条 HTTP/TCP 命名探针、试跑、管理告警渠道与通知策略；每张探针卡片展示最后观测时间、下次计划采样时间、连续漏采次数与漏采原因，并区分节点失联、采样器异常与业务探测失败）。
  - **数据备份**：管理目标环境的在线加密备份与摘要校验还原（还原强制人工审批）。

### 4. 故障（`incidents`）

左侧故障列表采用二行极简列表卡，按全部、活跃、观察中、已关闭分页筛选并由事件流驱动自动刷新。详情页收敛页头与关联条，已关闭故障自动隐藏恢复横幅与空卡片，诊断证据默认折叠按需展开，选中后分为「诊断与处置」「日志与指标」「通知与探测」「关联与预算」4 个视图（详见[持续运维手册](operations.md)）：

- **诊断与处置**：展示受影响服务、未配置业务探针提示、恢复条件进度、自动处置进度（动作次数、返工与预算消耗、停止原因）以及统一处置时间线（聚合调查、重启、回滚、数据恢复、代码修复与回合并，支持直达对应对象）。支持在原预算内发起多轮只读 AI 调查、按原镜像重启服务、跳转环境回滚，或针对同一故障多次发起/补充代码修复（混合版本环境可按服务勾选目标范围）。
- **通知与探测**：将人工确认状态与业务恢复状态拆开展示，支持事故级或单条确认；展开各通知卡片可查看逐次投递与回查记录，对结果不明（`unknown`）的通知可直接确认已送达、标为发送失败或重新向渠道回查。
- **关联与预算**：将建单时记录的线上来源及触发样本与环境当前实际运行态分开展示，展示复发前后单跳转链接；存在多条修复任务时，可按目标修复任务切换查看和审批优先排队与应急预算。

### 5. 设置（`settings`）

设置中心内容区居中限宽 `860px` 并采用 Apple 分组表单排版，二级侧边栏分为「当前项目」与「全局与诊断」两组：

| 分组 | 页签 | 主要能力 |
| --- | --- | --- |
| 当前项目 | **基本与自动化** | 修改项目名称、默认预算、自动续跑轮次（0～32）、返工上限（0～16）、故障调查预算、允许的故障自动处置动作（调查/重启/回滚/修复）与恢复后自动关闭事故开关、联网查阅开关、默认部署配额、交付目标环境顺序及各环境预授权范围（允许 `deploy`/`restart`/`rollback`/`repair`/`backup`，不含 `restore`） |
| 当前项目 | **代码仓库** | 采用单层对齐布局，集中管理项目 Git 仓库导入与同步、切换默认来源与分支、运行静态部署要求检查、启动只读 AI 部署分析并采纳文件建议，下方折叠区集成 **GitHub Actions**（只读关联运行或触发获批工作流，见[GitHub Actions 集成](github-actions.md)） |
| 当前项目 | **成员与权限** | 查看项目成员，授予或撤销 `developer`、`reviewer`、`tester`、`deployment_approver`（含 `maintenance.request`/`maintenance.approve`）等角色绑定 |
| 全局与诊断 | **模型配置** | 管理全局与项目级 AI 模型配置（无配置时展示单行空态提示，支持 OpenAI Responses、OpenAI Chat Completions、Anthropic Messages 三协议与官方 r2/r3 价格预设）、经加密通道录入/轮换 API Key 及在线连通性测试 |
| 全局与诊断 | **连接与诊断** | 管理 Hub 连接、查看服务健康与控制面独立监测登记状态、快速打开权限明细/操作核对/业务事件流，以及离线导入查看 OCI 镜像归档备份记录（见[备份与恢复](backup.md)） |

## 源码部署检查与 AI 部署分析

在「设置 → 代码仓库」（或新建任务的来源选择器）中，可对已登记仓库提交做两类只读分析：

1. **静态部署要求检查**：无需模型与预算。核对所选提交的 `cloudhelm.project.json`、Compose 文件、Dockerfile 和依赖清单，列出字段路径与平台支持限制；支持指定备选 Compose 路径或粘贴不含凭据的 Compose 草稿试查，不修改原仓库。
2. **只读 AI 部署分析**：选择提交、应用目录、分析原因、独立预算和输出上限（默认 4096 token），可选关联某个环境绑定编号或历史构建/验收/部署结果编号。分析完成后展示带文件行号依据的发现、缺项与文件修改 Diff；勾选允许修改的文件并填写开发目标、验收要求和开发预算后，点「将所选变更交给开发」即可新建开发任务，原仓库保持不变。

## 同步、实时流与断线处理

| 接口 | 协议与机制 |
| --- | --- |
| `GET /api/projects/{project_id}/overview` | `overview-r1`；单个 `REPEATABLE READ` 只读事务返回当前权限动作、项目设置、各类计数、环境引用、`stream_id`、`cursor` 与 `permission_revision` |
| `GET /api/projects/{project_id}/{tasks,releases,deployment-plans,incidents,operations,deliveries}` | 游标分页列表（`limit` + `after`；其中任务列表按置顶优先、置顶/创建时间降序分页），仅按本页 ID 批量加载摘要；点开单条记录再按需查详情，单条详情出错不影响其余列表展示 |
| `GET /api/projects/{project_id}/inbox` | `inbox-r1`；单个 `REPEATABLE READ` 只读事务汇总活跃流水线、待批部署、按未结束交付记录的多版本缺配置待办、故障建议、停滞任务与待人工测试项 |
| `GET /api/projects/{project_id}/events?stream_id=...&after=...&permission_revision=...` | `sync-r1` SSE；走 `normal` 连接池，由 PostgreSQL `LISTEN/NOTIFY` 实时唤醒并配合退避兜底，每次拉取最多 32 条仅含 ID 与版本的轻量元数据事件，空闲不占数据库连接 |
| `GET /api/tasks/{task_id}/agent-sessions/{session_id}/stream?after=...` | 会话级实时流（`agent-session-stream-r1`，取消 4096 硬上限并采用单调会话游标 `session_seq`）；由 Tauri 命令 `hub_subscribe_agent_session` / `hub_unsubscribe_agent_session` 管理，经 `hub-agent-stream` 事件推送至主窗口，Rust 侧单帧缓冲 `512 KiB`、`after` 游标上限 `9_007_199_254_740_991`；服务端单窗最长 25 秒，结束后自动带游标续连，游标因旧分片滚动清理过期时推送 `reset`（`stream_cursor_expired`）；前端对高频文本/思考/指标帧使用 `requestAnimationFrame` 合帧渲染 |
| `GET /api/projects/{project_id}/environments/{binding_id}/services/{service}/logs?follow=true` | 容器实时日志 SSE；单连接最长 300 秒，按服务持续推送脱敏日志行与心跳 |

- 客户端收到 `sync-r1` 事件批次或写命令响应后，直接根据后端下发的 `affected_domains` 与 `affected_binding_ids` 精准刷新受影响查询域，并结合 `queryCache` 短窗去重避免重复拉取；整批处理完成后推进本地游标。
- 所有 SSE 流（项目同步、Agent 会话实时流、容器服务日志）在 Rust 原生层统一复用同一套带单测的帧解析器；主窗口关闭时自动清理所有隔离预览窗口与临时目录。
- API 重启、流 ID 变更或游标过期时收到 `snapshot_required` / `reset`，自动重新拉取 `/overview`（或重载会话时间线）与新游标；项目权限变更或收到 `403` / `access_revoked` 时先通过 `hub_unsubscribe` / `hub_unsubscribe_agent_session` 断开旧订阅、清空本项目本地数据再重建可见范围（仅 `401` 会话失效时退出登录）。

## 未确认写命令与本地命令日志

- 发出写请求（含 `POST`、`PATCH` 与 `DELETE`，例如撤回排队消息）前，Rust 原生层在阻塞线程池通过持久复用的 SQLite 连接将 Hub 地址、用户、路由、请求体与幂等键写入本机 `commands.sqlite3`（最多保留 100 条未确认记录，只存请求元数据，不保存令牌、密码或业务主数据）。
- 原生层直接读取 Hub 统一返回的 `X-CloudHelm-Command-Id` 响应头确认登记并更新本地日志，再把结果与 `affected_domains` 交给前端；HTTP `202` 仅表示请求已受理，最终状态通过任务、部署或原操作查询接口核对。
- 网络中断、写日志失败或响应不明时，命令保留在顶部未确认列表，点击「按原请求核对 / 重试」会沿用原路由、原请求体和原幂等键查询结果。
- 协议校验同步返回的 `403`/`404`/`409`/`422` 规范拒绝（含中文说明与排障提示，不含幂等冲突）展示后自动结清；`401`/`408`/`429`/`5xx`、幂等冲突和网络异常保守留在待核对列表，请勿手工删除本地命令日志库。

## 按账号隔离的本地加密对话缓存

- Rust 原生层（`apps/desktop/src-tauri/src/conv_cache.rs` 与 `conv_crypto.rs`）基于 **Windows CNG AES-256-GCM + DPAPI（当前用户作用域保护设备 KEK）+ HKDF-SHA256 按会话派生密钥 + SQLite**（开启 `secure_delete`，单账号默认上限 256 MiB 并按 LRU 淘汰）为每个「Hub 地址 + 用户账号」单独保存压缩加密的对话记录、连续区间索引与工具完整 IO。
- 通过 `hub_conv_cache_read_tail`、`hub_conv_cache_read_before`、`hub_conv_cache_put_turns`、`hub_conv_cache_read_tool_io`、`hub_conv_cache_put_tool_io` 及按项目/任务/会话清理命令向前端提供，支撑旧对话尾部优先加载与上滑本地命中。
- 普通登出或退出应用时清零内存中的解密密钥并保留磁盘密文，方便同账号再次登录后快速恢复；当用户选择忘记凭据、收到服务端 `401` 会话失效、项目权限被回收或删除任务/会话时，原生层立即彻底销毁对应账号或对象的本地加密缓存，绝不跨账号复用。

## Windows 构建、测试与验证命令

在 Windows 仓库根目录运行契约校验、前端自动化测试、前端构建、Rust 单测与正式安装包构建：

```powershell
# 校验全量 TS 类型（536 个模型 + 3 别名）与 Rust 路由白名单（229 条路由）与 packages/contracts/openapi/hub.json 一致
node apps/desktop/scripts/generate-hub-contract.mjs --check

# 前端单元测试与组件集成测试（Vitest + Testing Library）
npm.cmd --prefix apps/desktop run test

# TypeScript 类型检查与 Vite 生产构建
npm.cmd --prefix apps/desktop run build

# Tauri / Rust 原生层单元测试（锁依赖离线模式）
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline

# 核对正式包内嵌前端资源编译时（须先完成前端 build 生成 apps/desktop/dist）
cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline --features custom-protocol

# 构建 Windows NSIS 正式安装包（产出 CloudHelm_0.35.0_x64-setup.exe，6.09 MiB）
npm.cmd --prefix apps/desktop run desktop:package
```

最新版原生 `cloudhelm-desktop.exe` 已在 Windows 本机完成全 5 个界面在 `1440×900` 浅/深色与 `1100×800` 窄屏的动态真机视觉巡检，`0` 横向溢出，互斥侧边栏、正文选区与浏览器快捷键屏蔽断言全部通过。

在 WSL `Ubuntu-24.04` 仓库根目录验证后端同步协议、登录迁移、连续会话流与自动研发流（自动启停临时 PostgreSQL）：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.sync.snapshot_and_stream
uv run --locked --offline --no-sync python -B -m tests.integration.identity.password_and_pairing_login
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.session_steer_and_queue
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.dynamic_subagents
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.tool_io_and_session_stream
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.stream_context_and_tokens
uv run --locked --offline --no-sync python -B -m tests.integration.queries.task_awaiting_reply
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.autopilot_development
```
