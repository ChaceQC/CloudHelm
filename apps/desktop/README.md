# CloudHelm Desktop 工作台

基于 Tauri 2 + React + TypeScript 开发的 Windows 桌面客户端，直接对接 Hub API。详细的启动配置、同步与操作指引见 [Desktop 开发说明](../../docs/development/desktop.md)。

## 快速启动

在本目录的 Windows PowerShell 中运行：

```powershell
npm.cmd ci --no-audit --no-fund
npm.cmd run desktop:dev
```

打包不含安装器的调试版可执行文件，或构建 Windows 正式 NSIS 安装包：

```powershell
npm.cmd run desktop:build -- --debug
npm.cmd run desktop:package
```

调试版位于 `src-tauri/target/debug/cloudhelm-desktop.exe`，正式安装包位于 `src-tauri/target/release/bundle/nsis/CloudHelm_0.35.0_x64-setup.exe`（`6.09 MiB`）。最新构建已通过 `13` 个 Vitest 测试文件（`96` 条前端用例）、`42` 条 Rust 单元测试与 `539` 模块 Vite 生产构建，并在最新版原生 `cloudhelm-desktop.exe` 上完成全 5 界面在 `1440×900` 浅/深色与 `1100×800` 窄屏的动态真机视觉巡检（`0` 横向溢出，互斥侧边栏、正文选区与快捷键屏蔽断言全过）。直接在浏览器打开前端页面仅用于开发预览，原生凭据存储、安全登录与隔离预览窗口需在桌面客户端运行。

## 协议与连接机制

- 客户端与 Hub API 保持同版配对（现行协议版本见[支持矩阵 §1](../../docs/acceptance/support-matrix.md#1-当前组件与协议基线)），由 `scripts/generate-hub-contract.mjs` 从 `packages/contracts/openapi/hub.json` 全量生成 TypeScript 接口类型（520 个模型 + 3 别名）与 Rust 路由白名单（219 条路由）。
- 支持账号密码登录与一次性配对码（`CH-XXXX-XXXX`）登录，也保留折叠的高级选项导入旧版会话凭据文件；会话令牌由 Rust 原生层加密存入 Windows 凭据管理器。
- 首页使用轻量概览协议 `overview-r1`、待办聚合协议 `inbox-r1` 与游标分页列表；增量事件流 `sync-r1` 与写命令响应头直接返回 `affected_domains` 与 `affected_binding_ids`，客户端按域精准刷新并做短窗去重。
- Agent 会话实时流采用 `agent-session-stream-r1` 协议（取消 4096 硬上限并改用单调会话游标 `session_seq`），由 Rust 原生命令 `hub_subscribe_agent_session` / `hub_unsubscribe_agent_session` 管理（`hub-agent-stream` 事件、512 KiB 帧缓冲、25 秒窗口自动续连，游标过期时收到 `reset` 自动重拉时间线，前端 `rAF` 合帧渲染）。
- Rust 原生层内置按账号隔离的本地加密对话缓存（Windows CNG AES-256-GCM + DPAPI + HKDF-SHA256 + SQLite，单账号上限 256 MiB 按 LRU 淘汰）：普通登出清零内存密钥并保留密文，忘记凭据、`401`、权限回收或删除任务/会话时彻底销毁。
- 写请求（含 `POST`/`PATCH`/`DELETE`）的命令 ID 直接读取后端 `X-CloudHelm-Command-Id` 响应头，经持久 SQLite 连接落盘核对后再交给界面；网络断线后可[按原操作 ID 查询结果或重发](../../docs/development/desktop.md#未确认写命令与本地命令日志)。

## 主要功能概览

- **对话式工作台、互斥右侧栏与原生交互**：全部 5 个界面均按 Apple HIG 完成减噪重构。登录后默认进入任务对话工作台，由左任务栏（支持置顶优先排序、右键/快捷菜单「置顶任务 / 取消置顶」与「修改标题」行内编辑，并将主开发会话停在 `waiting_input` 且无活跃执行时展示为「等待回复」`awaiting_reply`）+ 中主会话 + 右侧互斥的独立多标签子 Agent 侧边栏（`SubagentSidePane`）或功能栏（`TaskContextRail`）组成：打开子 Agent 侧边栏时自动隐藏右侧功能栏，切回右侧功能栏时自动隐藏子 Agent 侧边栏并保留已打开标签（在功能栏「会话关系」卡和轨道条提供一键恢复入口），隐藏子 Agent 侧边栏后回到宽敞双栏，不再四栏挤在一起；窄屏（`< 1120px`）均以独立浮层抽屉展示，`Escape` 分层关闭。支持 `system`/`light`/`dark` 三态主题、日常/专家双层视图与常用快捷键（`Ctrl+K` 命令面板、`Ctrl+N` 新建任务、`Ctrl+B` 任务栏、`Ctrl+Alt+I` 右侧功能栏、`Ctrl+/` 搜索、`Alt+S` 切引导/排队、`Ctrl+.` 停止会话），左侧任务栏底部收拢「工作台」「发布与环境」「故障」「设置」4 项模块入口。原生 WebView2（`tauri.conf.json` 与 `src-tauri/src/main.rs`）与前端（`desktopChrome.ts` 与 `base.css`）关闭状态栏、缩放、内置错误页、扩展与正式包 DevTools，去除输入框内层多余的蓝色聚焦框，并屏蔽空白区浏览器右键菜单及打印/缩放/刷新/保存/拖拽跳转快捷键，同时保留对话正文、气泡、代码与工具输出区域的可划选复制。
- **连续对话、尾部优先加载、折叠工具组与子 Agent 侧边栏**：新建任务空态移除手动标题栏，居中输入框输入一句话即可建任务并启动主会话（先由首条消息生成占位标题，主会话首次启动时由 AI 并行生成简短标题并自动更新，用户已手动改名时不覆盖）；打开旧对话默认尾部优先加载最新 50 条，上滑优先命中本地加密缓存或按 `before` 分页动态加载，支持 0 跳动锚定与折叠工具组无缝拼接，并借助 `(request_sequence, part_index)` 与 `stream_cursor` 消除重连重复消息。对话流采用右对齐用户消息气泡、GFM Markdown + Prism 双主题语法高亮，连续工具与思考步骤自动折叠为可点击切换的汇总行（`ToolActivityGroup`），6 类工具卡片（Diff、终端、代码、搜索、子 Agent、JSON，按需拉取完整 IO）沿左侧细引导线原地展开不跳宽。底部常驻输入栏支持空闲续聊、同会话切模型、运行中 `queue`（可编辑、转引导、撤回）与 `steer`（可选流式打断），清晰拆开展示「当前上下文窗口」与「本会话累计消耗」及实时输出 TPS；右侧功能栏内置「会话关系」分组列表（运行中与默认折叠的「之前的子 Agent」，结束轮次的子 Agent 显示绿色「已完成」），连同四步进度、代码改动与人工接管、合并队列、预算/上下文/累计用量/TPS 监控以及专家模式下的底层 Run 明细集中呈现。
- **工作台**：`InboxPanel` 居中限宽 `960px`，缺少模型、源码或环境时展示冷启动准备清单；顶部提供后台流水线进度条，下方采用去重分组列表按优先级汇总线上故障、待上线部署审批、缺配置补填、待人工测试及阻塞任务。
- **发布与环境（含版本库与服务器节点切换）**：环境卡片采用单行头部、三格概览条（节点在线状态、当前运行版本、最新 Release）与单行已部署应用入口，默认折叠 6 页签运维控制台（状态与部署、密钥与配置、服务重启、部署记录与回滚、日志与监控、数据备份），键值网格适配长标题防止溢出；顶部可切换「版本库」和「服务器节点」，内置 3 步 SSH 接入新节点向导。
- **故障**：左侧采用二行极简列表卡，详情页收敛页头与关联条，已关闭故障自动隐藏恢复横幅与空卡片，诊断证据默认折叠，首屏呈现故障影响、调查结论与「批准重启」「发起自动修复」一步操作；通知策略、探测明细、日志指标与修复进度按分区收拢展示。
- **设置**：内容区居中限宽 `860px` 并采用 Apple 分组表单排版，集中管理「基本与自动化」（含交付目标与逐环境预授权）、「代码仓库」（单层对齐布局，含[源码部署检查与 AI 部署分析](../../docs/development/desktop.md#源码部署检查与-ai-部署分析)与折叠的 GitHub Actions 关联）、「成员权限」、「模型配置」（无配置时展示单行空态提示）以及「连接与诊断」（含操作核对、业务事件与离线备份查看）。

## 隔离预览与人工测试

在任务的人工测试弹窗中选中最新可测轮次并核对环境就绪后，可点击「打开隔离预览」启动独立隔离窗口（原生层打开前会向 Hub 校验测试者权限；历史与已结束轮次只读）。切换轮次、切换项目、离开人测页或收到服务端撤销/停止通知时，旧窗口自动关闭。

原生层分别上报窗口关闭与临时目录清理结果，目录清理失败时保留提示且不复用残留目录；服务端撤销状态与预览代理断开确认同样分别展示。正式版客户端的预览入口默认关闭，配置与说明见[应用预览与人工测试说明](../../docs/development/previews.md)。
