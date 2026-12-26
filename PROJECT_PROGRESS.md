# CloudHelm 项目进度

本文件记录实际开发、验证与交付状态。设计版本见[详细设计索引](docs/design/README.md#2-版本规则)；开发任务和负责人见[项目计划](PROJECT_PLAN.md)。

## 2026-12-26 更新后端重构文档并新增阶段 3

- **已完成**　整理[后端重构总计划](docs/implementation/backend-refactor/README.md)及各专题文档表述，新增独立阶段 3（[LAY-01～04](docs/implementation/backend-refactor/03-layout.md)，按功能域重整 `scripts/`/`tests/`、`packages/contracts/`、源码与桌面端阶段标识及全仓文档），原阶段 3～7 顺延为阶段 4～8（`04-release.md`～`08-deployment-config.md`），总工作项调整为 42 项。同步清理重构文档中阶段 1～2 已失效的 13 处源码链接和 4 处已修复问题描述，并同步 [PROJECT_PLAN.md](PROJECT_PLAN.md)、[阶段 0 决定](docs/decisions/2026-12-25-backend-phase-0.md) 及阶段 0 基线文档链接。
- **验证**　仅更新文档，未改动业务代码、数据库、接口协议或客户端；已校验改动文档的 UTF-8 编码、相对链接与锚点及 `git diff --check`。
- **进行中与阻塞**　无。下一步从 [LAY-01](docs/implementation/backend-refactor/03-layout.md) 开始拆分运维脚本与测试目录并清理僵尸脚本。

## 2026-12-26 后端重构阶段 2 完成

- **工程操作**　[操作索引](modules/execution/operation_index.py)记录每个操作由谁管理。发布验证按项目申请资源。人工预览使用测试会话，任务完成后打开预览不会启动新的 AgentRun。
- **分析与调查**　[部署分析](modules/projects/deployment_analysis.py)和[故障调查](modules/operations/investigation.py)各自保存输入、授权和预算。桌面端可查每笔模型费用。删除内部任务标记，工作项统一由协作模块写入。
- **宿主与配额**　按项目、安装和平台[绑定 Runner 和归档库](docs/development/p1-independent-runner.md)。[构建与部署](modules/delivery/remote_capacity.py)共用宿主资源池。首次部署没有项目默认值时提示填写，更新时沿用环境配额。
- **验证**　[阶段 2 记录](docs/acceptance/backend-refactor/phase-2.md)列出命令和结果。空库安装、三份 OpenAPI、同机竞争、只读会话、Windows 构建和 8 项 Tauri 路由检查通过。WSL 静态站点部署后首页返回 200，安装剩余一半额度。
- **进行中与阻塞**　无。Hub 接口为 `p1-hub-api-r31`，工作流应用为 `0.18.0`，使用同版组件和新空库。一次会话认证失败在新库复测通过。未测付费模型、跨机断网、独立磁盘硬限和原生窗口。下一步做 [REL-01](docs/implementation/backend-refactor/04-release.md)（后续调整为先执行阶段 3 [LAY-01](docs/implementation/backend-refactor/03-layout.md)）。

## 2026-12-26 后端重构阶段 1 完成

- **开发和恢复**　[开发工作流](modules/collaboration/development_workflow.py)负责派发、暂停和恢复。上游换候选后，下游重新提交。工具结果已到但无法继续时，桌面端显示原因和处理入口。
- **返工和合入**　任务保留开发起点、源码目录和目标分支。人工退回已合入的版本时，从受测提交新建工作区。[合并队列](docs/development/p2-merge-queue.md)按原尝试核对取消结果。任务页推送本次交付的合入提交。
- **预览和交付**　[沙箱模块](modules/sandboxes/)管理开发环境与预览。关闭开发预览后工作区仍可编辑。交付进度显示本次集成提交的配置声明。[发布请求](modules/delivery/release_requests.py)按项目设置等待推送或直接开始发布验证。
- **验证**　[阶段 1 记录](docs/acceptance/backend-refactor/phase-1.md)列出命令和结果。非默认分支的自动返工、两轮人工测试、推送时序、清理恢复、空库安装、接口和桌面构建均通过。使用离线模型响应和模拟构建，未测真实应用容器、公网推送与 Tauri 窗口。
- **进行中与阻塞**　无。恢复检查曾出现一次会话认证失败，新隔离库复测通过。Vite 仍提示两处分块循环依赖。Hub API 使用 `p1-hub-api-r30`，工作流应用为 `0.17.0`。下一步做 [RUN-01](docs/implementation/backend-refactor/02-execution.md)。

## 2026-12-25 后端重构阶段 0 完成

- **PRE-03**　手动启动和 Worker 通过[同一入口](modules/collaboration/agent_start.py)派发 Run。开发模块检查权限、版本和接管状态。[公共工作流](modules/workflow/autopilot.py)负责入队、去重与重放。首次派发前被撤权时，任务显示原因和恢复方法。
- **AUTO-01**　[项目设置](apps/desktop/src/ProjectSettingsPanel.tsx)支持选择交付目标和逐环境预授权。任务详情与项目快照带回 `delivery_id`，[交付进度](modules/projects/delivery_progress.py)分开展示开发结果和部署进度。未选环境时不建计划。
- **验证**　[命令、输入和结果](docs/acceptance/backend-refactor/phase-0.md)覆盖空库初始化、事务回滚、Worker 重启、去重、接管、取消和撤权。WSL 中同一版本在一个环境启动站点并通过 30 秒健康检查，另一个环境等待审批。三份 OpenAPI 和 Windows 桌面构建、路由权限检查通过。
- **版本和限制**　Hub API 为 `p1-hub-api-r29`，工作流应用为 `0.16.0`。使用[新空库](docs/development/p1-hub.md#2-数据库初始化)。站点测试直接加载本机镜像，未测跨机传输、真实模型和原生窗口。Vite 有两处分块循环依赖提示。
- **进行中与阻塞**　无。下一步从 [DEV-01](docs/implementation/backend-refactor/01-development.md) 开始整理工作项写入。

## 2026-12-25 后端重构 PRE-01、PRE-02

- 确定[权限、发布与验收规则](docs/decisions/2026-12-25-backend-phase-0.md)，总体设计更新至 v4.13，详细设计对齐 v4.13.0。按设计索引保留总体设计书原路径。[旧入口清单](docs/acceptance/backend-refactor/legacy.md)列出 14 处跨模块工作项写入和各自替代步骤。
- WSL Ubuntu 用[样本脚本](docs/acceptance/backend-refactor/fixtures.md)重建两次，Git 引用一致，4 版 Compose、项目描述和迁移链检查通过。两个环境都只给 api 绑定证书，缺证书时绑定失败。未构建镜像或连接签章服务。
- 在 b1413f7 的两个隔离空库运行[改前实测](docs/acceptance/backend-refactor/baseline.md)。首页 1 个任务和 8 个任务分别执行 68 和 404 条 SQL。空闲订阅每批执行 19 条 SQL，新增 2 条审计。空目标误选两个环境，均出现缺证书待办。
- 下一步做 PRE-03 的事务与恢复检查，AUTO-01 修正空目标并验证预授权。阻塞项无。查询开销留到 QRY-03 复测。

## 2026-12-25 自动部署的运行配置审查

- **已完成**　按 `dev / f17bdde` 核对 Desktop、Compose、Hub 和 Remote Agent。新增[部署配置专题](docs/implementation/backend-refactor/08-deployment-config.md)，同步[重构总计划](docs/implementation/backend-refactor/README.md)、自动交付、开发、发布、环境和联验章节，以及 [PROJECT_PLAN.md](PROJECT_PLAN.md) 第 168 次修订。沿用 38 个工作项，补充代码写完后再确定配置的验收场景 J。
- **当前限制**　桌面端主要展示缺项，最新上传的密钥可能被误标为已生效。首装可能带入验证参数，节点无法设置文件属主时可能放宽读取权限。已在 [Desktop](docs/development/p1-desktop.md)、[交付](docs/development/p1-delivery.md)和[节点手册](docs/development/p1-remote-agent.md)标明现状。未修改业务代码、实际配置或现行设计规则。
- **定向复现**　在 WSL Ubuntu-24.04 用 `.venv/bin/python -B -`，输入单服务 Compose、合成镜像引用及无默认值的 `SIGN_API_URL`。调用编译、生成验证配置、分析兼容性和绑定运行配置四个函数。无历史配置且请求未填时，返回缺项 0，生成 `http://validation.internal`。传入 `https://sign.example.invalid` 时使用指定地址。仅核对内存中的运行规格，未读取实际密钥。
- **验证**　同环境用 `.venv/bin/python -B -` 检查 9 份重构文档以及计划、进度、3 份手册的改动。UTF-8、382 处相对链接及其锚点、38 个工作项编号和 A～J 场景检查通过。未执行完整部署、数据库、容器与原生界面验收，本次仅审查和修订方案。
- **进行中与风险**　方案尚待评审。D04 所列 Compose 版本、可领取配置的步骤与实现有差异。预览可用凭据和应用变更后新增的密钥读取权限需明确。下一步由 [PRE-01](docs/implementation/backend-refactor/README.md#pre-01) 评审，PRE-02 在隔离环境记录改造前结果。

## 2026-12-25 后端模块重构与全自动交付实施提案

- **已完成**　根据 `dev / 830f893` 的源码和模块依赖整理[重构总计划](docs/implementation/backend-refactor/README.md)及 7 个专题。按 8 个阶段列出 38 个工作项，明确模块归属、实施顺序、需要移除的旧逻辑和同版空库联验方法。同步更新 [PROJECT_PLAN.md](PROJECT_PLAN.md) 第 1 节。
- **产品目标**　[全自动交付](docs/implementation/backend-refactor/00-automation.md)覆盖从一次需求提交到持续监测、故障修复再发布的路径。保留从已有提交、Release 或环境独立开始的能力。切换时直接替换旧实现，不为兼容旧架构增加分支。
- **进行中**　无代码改动。设计评审、重构实施、预授权自动部署与无人值守联验均未开始。
- **阻塞与风险**　文档交付无阻塞。现行部署审批依赖具体计划和用户会话，自动执行范围及撤权机制需先评审。部分旧演练脚本引用已移除的参考项目模块，需独立准备当前接口的验收输入。
- **验证**　在 WSL Ubuntu 用 `.venv/bin/python -B -` 只读核对 8 份专项文档和计划、进度新增段落。UTF-8、相对链接、锚点、38 项编号与前置顺序检查通过，`git diff --cached --check` 通过。业务、数据库、容器、模型和原生客户端验证未执行，本次仅编写文档。
- **下一步**　从 [PRE-01](docs/implementation/backend-refactor/README.md#pre-01) 开始，先审查状态归属、环境授权和交付条件，再准备改造前样本。

## 2026-12-25 Agent 模型请求自动重试、零费用结算、续跑上下文修复与三端同步

- **已完成**：
  - **同 Run 模型请求重试与明确失败 0 费用结算**：
    - 在 [model_usage.py](packages/contracts/p2/model_usage.py) 和 [billing.py](modules/agent_runtime/billing.py) 新增 `no_charge_reason` 及其校验与合并规则：建连前未送达或 HTTP >=400 且无 usage 的失败尝试按 `0` 费用结算并释放预留额度；200 SSE 流中途断开无 usage 仍保持 `unknown`；后续 `reconcile` 补录真实 `usage` 或正数账单时可正常覆写先前推定。
    - 在 [sdk.py](modules/agent_runtime/sdk.py) 与 [anthropic_model.py](modules/agent_runtime/anthropic_model.py) 将 OpenAI Responses、OpenAI Chat 和 Anthropic Messages 的偶发瞬时失败（建连/超时/断流、408/409/429/5xx、空流或未收尾的截断流）统一收口到 `run_turn()` 原地重试（`AsyncOpenAI.max_retries=0`，单步最多 3 次、单轮最多 6 次，指数退避并尊重 `Retry-After`，等待期响应取消信号）；重试仍经 `_AdmittedTransport` 复查权限与预算，并阻断 OpenAI 截断流触发 SDK 内部重复重试。
    - 在 [stream_store.py](modules/agent_runtime/stream_store.py) 复用现有 `request_started` 分块写入 `model_request_retry:<reason>:<attempt>/<max>:<delay_ms>`（无需改动数据库表结构或迁移）。
  - **续跑上下文修复与任务级恢复**：
    - 在 [application.py](modules/agent_runtime/application.py) 与 [context.py](modules/agent_runtime/context.py) 修复 `load_interrupted_tool_results_in_uow` 恢复工具结果后漏设 `resume_sdk_call = True` 的问题；新增 `build_continuation_prompt()` 与 `merge_continuation_into_history()`，非空历史续跑不再重发首轮几十 KB 的初始大 JSON——末尾为未回复原请求且无新补充意见时直接传 `prompt = None` 原样重发，有补充意见或需衔接回复时只发精简增量并在末尾未回复 `user` 消息场景下就地合并，避免连续 `user` 消息被严格协议端点拒收。
    - 在 [autopilot_handlers.py](modules/agent_runtime/autopilot_handlers.py) 支持任务级 `/resume` 恢复因 `model_request_failed`、`turn_timeout`、`task_paused`、`agent_run_cancelled` 等可恢复原因进入 `paused` 的开发和协调会话，同时继续拦截等待人工拍板、预算耗尽、无进展及等待处理的协调返工建议。
  - **Runner 与 Remote Agent 通道重试**：
    - 在 [runner_hub_channel.py](services/dev-runner/runner_hub_channel.py) 和 [channel.py](services/remote-agent/channel.py) 补齐对 Hub HTTP 通道的有限次指数退避重试，严格区分建连前错误与读超时/断连错误：`permit` 和 `restart_permit` 在读超时及 `408/502/504` 下禁止盲目重放，其余已核实幂等的接口支持重试；`upload_artifact` 对可 seek 流每次重试先 `seek(0)`，不可 seek 时仅发一次；`download()` 补齐首包前瞬态状态重试与 `ProxyError` 转换。
  - **桌面端续跑体验与重试提示**：
    - 在 [AgentPanel.tsx](apps/desktop/src/AgentPanel.tsx)、[AgentPlanningTab.tsx](apps/desktop/src/components/AgentPlanningTab.tsx)、[AgentSessionsSplit.tsx](apps/desktop/src/components/AgentSessionsSplit.tsx)、[AgentRunLiveStream.tsx](apps/desktop/src/components/AgentRunLiveStream.tsx) 和 [phase4-task-agent.css](apps/desktop/src/styles/phase4-task-agent.css) 打通协调会话的续跑和补充意见按钮（重新规划时自动复用未完成协调会话、已出计划则开新会话），修复新 Run 过渡重挂载闪烁，区分首轮指令与续跑轮次展示，并在实时流中按进行中/已完成两态展示同 Run 重试提示。
  - **文档同步**：同步更新 [p2-runtime.md](docs/development/p2-runtime.md)。
- **验证结果**：
  - **WSL 后端与契约检查**：全量 Python AST 与 P0 核心模型校验、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 191/231/455、Remote 18、Runner 13 快照一致）、`scripts.p1.check_workspace_git`（40 用例）、`scripts.p1.check_artifact_content` 全部通过。
  - **WSL 定向与联调测试**：三协议 `run_turn()` 同 Run 重试/截断流/取消/0 费用对账与 SQL 预算释放测试、四目标（Responses/Chat/DeepSeek/Anthropic）续跑上下文与连续 `user` 合并测试、临时 PostgreSQL `isolated_hub()` 24 组落盘与单/多/协调 `/resume` 集成测试、A+B 跨轮失败后带补充意见续跑联调测试，以及 `HubChannel`（8 组）和 `Channel`（5 组）`MockTransport` 测试全部通过。
  - **Windows 桌面端检查与打包**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（171 模块，0 错误）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（25/25）、`git diff --check` 与 `npm.cmd --prefix apps/desktop run desktop:build` 全部通过，已更新本机 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`。
  - **三端同步与实机探活**：
    - **Hub（`10.8.0.88`）**：已同步 10 个后端改动文件至 `/opt/cloudhelm-hub`、同步 `runner_hub_channel.py` 至 `/var/lib/chp4-c44b71414efe/l3-80a4d8ac15a8/services/dev-runner/`、同版补齐 `/opt/cloudhelm-remote/b4-notes-7c17f7ae/app` 及 SQLite 账本缺失的两张运维表并核对 SHA-256；重启后 `cloudhelm-prod-hub.service`、`cloudhelm-hub-vpn-proxy.service`、`cloudhelm-l3-80a4d8ac15a8-runner.service`、`cloudhelm-remote-agent-b4-notes-7c17f7ae.service` 均为 `active`，`http://127.0.0.1:19080/health/live` 返回 `{"status":"alive"}`。
    - **远程节点（`10.8.0.4`）**：已同步 `channel.py` 至 `target-s2106-b56b4b2f` 与 `target-s2106-test-59f40025` 并核对 SHA-256，重启后两个 `cloudhelm-remote-agent-*` 服务均为 `active` 且正常打印 `remote_executor_started`。
    - **未执行**：尚未在真实线上模型波动场景和 Windows 原生桌面窗口中做人工实操验收；历史脚本 `scripts/p6_autopilot_resume_check.py` 依赖已移除的 `modules.collaboration.reference_inputs` 模块未运行，已由上述临时 PostgreSQL 集成测试覆盖等价链路。
- **进行中与阻塞**　无。
- **下一步**　在原生桌面端实际跑一轮开发/协调续跑，观察真实模型请求重试与续跑展示效果。

## 2026-12-25 桌面端 UI/UX 改造 Phase 5：视觉系统与桌面原生手感打磨

- **已完成**　按 [桌面端 UI/UX 改造方案](docs/implementation/desktop-ui-ux-overhaul-plan.md) 完成 Phase 5 全部 3 步（纯桌面端前端 + 轻量 Tauri Rust，新增 `windowTheme.ts` 与 `ResizablePane.tsx`）：
  - **Step 5.1 字体排版、对比度与深浅色主题修复**：
    - [index.html](apps/desktop/index.html) 在 `<head>` 加入同步主题初始化脚本，首帧渲染前即设置 `data-theme`、`colorScheme` 和初始背景色，消除暗色冷启动闪白；[bridge.rs](apps/desktop/src-tauri/src/bridge.rs)、[main.rs](apps/desktop/src-tauri/src/main.rs)、[windowTheme.ts](apps/desktop/src/lib/windowTheme.ts) 与 [App.tsx](apps/desktop/src/App.tsx) 新增 `set_window_theme` 命令并随主题切换同步 Windows 原生标题栏深浅色。
    - [tokens.css](apps/desktop/src/styles/tokens.css) 与 [base.css](apps/desktop/src/styles/base.css) 移除 `font-synthesis: none` 修复 Windows 中文粗细塌陷，字号梯度放大至 `12 / 12.5 / 13.5 / 14.5 / 16.5 / 19px`（全站样式与组件内联均清零 `10px`/`11px` 字号），拉开浅色表面层次并提亮 `--text-muted` / `--text-faint`，暗色主按钮切换 `#2563eb` 配纯白字并独立 `--accent-text` 保证暗底蓝色文字对比度；补齐原生下拉选项、禁用/只读输入框、滚动条交角与复选框对齐样式，全站补齐 `:focus-visible` 焦点环；[Icons.tsx](apps/desktop/src/components/Icons.tsx) 收敛到 `14 / 16 / 20` 三档并匹配描边宽度。
  - **Step 5.2 控件去重、去套娃边框与可读细节打磨**：
    - [format.ts](apps/desktop/src/lib/format.ts) 新增 `formatDuration` 与 `formatCompactTime`，`shortenId` 默认收紧到 `8…4`；[Primitives.tsx](apps/desktop/src/components/Primitives.tsx) 将 `<TimeText>` 简化为 24 小时内相对时间 / 跨天 `MM-DD HH:mm`（完整本地与 UTC 时间放进 tooltip），`IdChip` 支持省略截断、扩至 `22×22px` 复制热区与失败反馈，`JsonDrawer` 补「复制 JSON」按钮，`ActionButton` 禁用说明改用 Portal 动态定位避让视口边界并移除原生 `title` 双气泡，`SegmentedControl` 支持左右方向键与 `Home`/`End` 切换。
    - [DiffViewer.tsx](apps/desktop/src/components/DiffViewer.tsx) 取消单文件 440px 内部滚轮截断，新增多文件目录跳转条、自动换行开关和每文件「复制代码」按钮（自动剥离 `+/-`/空格前缀），行号列宽扩至 `min-width: 48px`；[EnvironmentProbes.tsx](apps/desktop/src/components/EnvironmentProbes.tsx)、[IncidentDetailPane.tsx](apps/desktop/src/components/IncidentDetailPane.tsx)、[IncidentEvidenceWindow.tsx](apps/desktop/src/components/IncidentEvidenceWindow.tsx)、[NotificationPolicy.tsx](apps/desktop/src/components/NotificationPolicy.tsx)、[PlanReviewSections.tsx](apps/desktop/src/components/PlanReviewSections.tsx)、[PlanPanel.tsx](apps/desktop/src/PlanPanel.tsx) 与 [GitHubActionsPanel.tsx](apps/desktop/src/GitHubActionsPanel.tsx) 统一改用 `formatDuration`。
    - [components.css](apps/desktop/src/styles/components.css)、[panels.css](apps/desktop/src/styles/panels.css) 及 5 份 `phase4-*.css` 修复亮绿/亮黄/红色步骤球数字对比度，压平卡片/弹窗/折叠区内的多层套娃边框，为可点击步骤胶囊和统计卡片补齐悬停高亮与箭头指示，收束 `.ch-code-tag` 为代码标识，补齐 `.ch-disclosure` 展开箭头旋转、`KeyValueGrid` 改 `auto-fit` 以及表格表头吸顶与长串折行。
  - **Step 5.3 桌面端分栏拖拽与键盘效率补齐**：
    - 新增 [ResizablePane.tsx](apps/desktop/src/components/ResizablePane.tsx)，为任务列表（[ListPanes.tsx](apps/desktop/src/components/ListPanes.tsx)）、环境列表（[DeployHubPanel.tsx](apps/desktop/src/DeployHubPanel.tsx)）、故障列表（[ProjectIncidents.tsx](apps/desktop/src/components/ProjectIncidents.tsx)）与右侧抽屉（[DrawerHost.tsx](apps/desktop/src/components/DrawerHost.tsx)）接入鼠标拖拽和键盘微调宽度，自动存入 `localStorage` 并支持双击恢复默认宽度。
    - 移除 [shell.css](apps/desktop/src/styles/shell.css) 中 `<= 1120px` 强锁侧边栏的 CSS 规则，改为 [App.tsx](apps/desktop/src/App.tsx) 在窗口变窄时建议收起一次且手动展开随时生效；三类列表补齐上下方向键、`Home`/`End` 切换与 `scrollIntoView`，[CommandPalette.tsx](apps/desktop/src/components/CommandPalette.tsx) 方向键切换自动滚入可视区。
  - **维护命令补充**：[identity_requests.py](packages/contracts/p1/identity_requests.py)、[cli.py](modules/identity/cli.py)、[stack_runtime_io.py](scripts/stack_runtime_io.py) 与 [p1-hub.md](docs/development/p1-hub.md) 将 `issue-session` 会话有效期上限由 24 小时（`86400` 秒）放宽至最长 30 天（`2592000` 秒，默认仍为 8 小时），并同步至 Hub（`10.8.0.88`）。
- **验证结果**：
  - **静态核查与前端构建**：全仓 `apps/desktop/src` 下 `10px`/`11px` 字号归零、`git diff --check` 零告警；`node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，171 模块，0 错误）通过；新增与核心改动文件均为 UTF-8 无 BOM、LF 换行。
  - **Windows Tauri 原生测试与本机同步打包**：`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 通过（25/25，含新增 `parse_window_theme_accepts_only_light_and_dark`）；`cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline --features custom-protocol` 通过；`npm.cmd --prefix apps/desktop run desktop:build` 通过，已同步更新本机 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`。
  - **远端实机状态核查**：Phase 5 未改动后端代码；SSH 核查 Hub（`10.8.0.88`）的 `cloudhelm-prod-hub.service`、`cloudhelm-hub-vpn-proxy.service` 为 `active` 且 `/health/live` 返回 `{"status":"alive"}`，远端节点（`10.8.0.4`）两个 `cloudhelm-remote-agent-*` 与 `cloudhelm-remote-docker-*` 服务均为 `active running`，无需重新部署。
  - **未执行**：尚未在 Windows 原生窗口中人工走查浅/深色双主题及 1280×800、1440×960 窗口下的完整端到端流程；Phase 1～5 工作区改动保留待核对后在 `dev` 提交。
- **进行中与阻塞**　无。
- **下一步**　在原生桌面端做一轮浅/深色双主题端到端走查，确认无问题后整理提交到 `dev`。

## 2026-12-24 桌面端 UI/UX 改造 Phase 4：信息架构重组与核心页面重塑

- **已完成**　按 [桌面端 UI/UX 改造方案](docs/implementation/desktop-ui-ux-overhaul-plan.md) 完成 Phase 4 全部 5 步（纯前端，新增 1 个共享弹窗组件和 5 个模块局部样式文件，删除 3 个过时死文件 `ToolboxCenter.tsx`、`ObjectPanel.tsx`、`IncidentDetailsSubsections.tsx`）：
  - **Step 4.1 导航收口与全站抽屉化**：
    - [navigation.ts](apps/desktop/src/lib/navigation.ts)、[Sidebar.tsx](apps/desktop/src/components/Sidebar.tsx) 与 [App.tsx](apps/desktop/src/App.tsx) 将侧边栏收口为 5 项（工作台 / 任务 / 发布与环境 / 故障 / 底部设置），删除独立排障工具箱：`合并队列` 并入任务页顶部切换、`服务器节点` 与 `版本库` 并入发布与环境顶部切换、`GitHub Actions` 作为折叠卡片并入「设置 → 代码仓库」（[SettingsCenter.tsx](apps/desktop/src/components/SettingsCenter.tsx)、[GitHubActionsPanel.tsx](apps/desktop/src/GitHubActionsPanel.tsx)），`操作核对 / 业务事件 / 离线备份` 归入「设置 → 连接与诊断」（[ConnectionPanel.tsx](apps/desktop/src/ConnectionPanel.tsx)）。
    - [DrawerHost.tsx](apps/desktop/src/components/DrawerHost.tsx)、[DrawerContents.tsx](apps/desktop/src/components/DrawerContents.tsx) 与 [DiffViewer.tsx](apps/desktop/src/components/DiffViewer.tsx) 新增 `plan`、`release`、`object` 抽屉及 `focusPath` 文件定位滚动；[OperationDrawerBody.tsx](apps/desktop/src/components/OperationDrawerBody.tsx) 与 [OperationPanel.tsx](apps/desktop/src/OperationPanel.tsx) 接入 Phase 3 项目操作列表与单 ID 直查接口；[ShellHeader.tsx](apps/desktop/src/components/ShellHeader.tsx) 合并项目搜索/按 ID 打开为单框并去掉连接状态双层胶囊；[CommandPalette.tsx](apps/desktop/src/components/CommandPalette.tsx) 更新导航索引、改用可读对象名并补充超 36 条截断提示。
  - **Step 4.2 工作台与冷启动引导重做**：
    - [InboxPanel.tsx](apps/desktop/src/InboxPanel.tsx) 自动检查模型配置、已登记源码和已绑定环境，任一缺失时在顶部渲染 3 步准备清单与直达按钮，不再在空项目显示绿色「全部畅通」；在 `worker.online === false` 时于操作旁就近提示「Worker 离线，提交将排队」。
    - [InboxDeliveryCards.tsx](apps/desktop/src/components/InboxDeliveryCards.tsx)、[InboxActionCard.tsx](apps/desktop/src/components/InboxActionCard.tsx) 与 [PipelineStrip.tsx](apps/desktop/src/components/PipelineStrip.tsx) 瘦身待办卡片为固定结构（最多 2 个头部按钮 + 折叠明细），部署审批卡直接接入共享 [ApproveDeploymentModal.tsx](apps/desktop/src/components/ApproveDeploymentModal.tsx)，查看代码差异改为就地右侧抽屉打开。
  - **Step 4.3 新建需求弹窗彻底瘦身**：
    - [CreateTaskModal.tsx](apps/desktop/src/CreateTaskModal.tsx) 与 [DeploymentFields.tsx](apps/desktop/src/components/DeploymentFields.tsx) 彻底移除内嵌 `SourceImportSelector`：无仓库时直接给出「前往代码仓库设置」引导；前置检查默认模型并自动对齐预算币种；默认仅显示需求标题、需求描述、开发方式和紧凑配置摘要条（读取项目默认人测策略兜底 `"disabled"`，使用 `latest_commit` 展示提交说明），展开「自定义」才显示起点提交、分支、人测、可写范围、预算与 JSON 入口；提交成功直达任务概览。
  - **Step 4.4 任务、Agent 对话流、合并队列与测试验收重做**：
    - [TaskPanel.tsx](apps/desktop/src/TaskPanel.tsx)、[ListPanes.tsx](apps/desktop/src/components/ListPanes.tsx)、[TaskAutoSummary.tsx](apps/desktop/src/components/TaskAutoSummary.tsx) 与 [CompletionReportView.tsx](apps/desktop/src/components/CompletionReportView.tsx) 将「查看代码改动」与「人工接管」提权到右上角，目标说明超 4 行折叠、5 步条与 4 统计卡可点击、完成状态合并为单张交付摘要卡并折叠审计字段、列表补充时间并去 `vN` 噪音、异常卡按 `attention.kind` 精准跳转并清理死代码 `agentTarget` 及无引用列表面板。
    - [AgentPanel.tsx](apps/desktop/src/AgentPanel.tsx)、[AgentPlanningTab.tsx](apps/desktop/src/components/AgentPlanningTab.tsx)、[AgentSessionsSplit.tsx](apps/desktop/src/components/AgentSessionsSplit.tsx)、[AgentBudgetBar.tsx](apps/desktop/src/components/AgentBudgetBar.tsx)、[AgentRunLiveStream.tsx](apps/desktop/src/components/AgentRunLiveStream.tsx)、[AgentFacts.tsx](apps/desktop/src/AgentFacts.tsx) 与 [AgentSessionModal.tsx](apps/desktop/src/AgentSessionModal.tsx) 拍平开发会话结构（单开发直出左右分栏，多开发顶部轻量工具条）、固定左侧会话栏并按「第 N 轮 · 角色 · 耗时」展示、消除多卡蓝色按钮轰炸、合并流式输出与工具时间线为单条对话流并展示脱敏工具摘要与耗时（保留唯一刷新按钮）、模型请求表精简为 5 主列并将技术字段折叠、瘦身新建会话弹窗并修好数字框清空跳 `0`。
    - [AgentSpecialistAndRework.tsx](apps/desktop/src/components/AgentSpecialistAndRework.tsx)、[CompositionPanel.tsx](apps/desktop/src/components/CompositionPanel.tsx) 与 [WorkPlanPanel.tsx](apps/desktop/src/components/WorkPlanPanel.tsx) 将审查/返工关联全面改为服务端下拉（保留手填开关），联调唯一候选默认预选并支持全选，分工依赖改多选框、提供目录快捷提示、按卡片报错高亮并默认展开转交范围。
    - [MergeQueuePanel.tsx](apps/desktop/src/MergeQueuePanel.tsx)、[MergeQueueDetail.tsx](apps/desktop/src/components/MergeQueueDetail.tsx) 与 [MergeReviewSection.tsx](apps/desktop/src/components/MergeReviewSection.tsx) 补齐「已合入 / 已撤回」筛选、首屏需求标题与改动摘要、文件行点击定位 Diff 抽屉、单开发去重工作项芯片、11 个哈希收进技术追踪、单证据改静态 `IdChip`、单选圆点与联动按钮及普通历史审查卡片。
    - [VerificationPanel.tsx](apps/desktop/src/VerificationPanel.tsx)、[VerificationEnvSection.tsx](apps/desktop/src/components/VerificationEnvSection.tsx)、[HumanTestPanel.tsx](apps/desktop/src/HumanTestPanel.tsx)、[HumanTestRound.tsx](apps/desktop/src/HumanTestRound.tsx)、[HumanTestConclusionForm.tsx](apps/desktop/src/components/HumanTestConclusionForm.tsx)、[StandalonePreviewCard.tsx](apps/desktop/src/components/StandalonePreviewCard.tsx) 与 [StandalonePreviewStartForm.tsx](apps/desktop/src/components/StandalonePreviewStartForm.tsx) 将验收环境折叠并删去复制 JSON 主按钮、首屏展开失败检查与日志尾部并翻译英文枚举，人测改为可选测试者下拉与 3 步向导、通过时折叠 Bug 4 框、理顺停止预览/取消人测，临时预览收进底部折叠区且开发预览改下拉选开发环境。
  - **Step 4.5 发布与环境、密钥探针、故障、节点向导与设置页重做**：
    - 新增共享 [ApproveDeploymentModal.tsx](apps/desktop/src/components/ApproveDeploymentModal.tsx) 统一工作台、环境卡与计划抽屉审批（含迁移警示、预检重检与 5 档有效期，去掉手填 ISO 时间）；[DeployHubPanel.tsx](apps/desktop/src/DeployHubPanel.tsx)、[EnvironmentDeployCard.tsx](apps/desktop/src/components/EnvironmentDeployCard.tsx)、[EnvironmentPlansTab.tsx](apps/desktop/src/components/EnvironmentPlansTab.tsx)、[PlanPanel.tsx](apps/desktop/src/PlanPanel.tsx)、[PlanApproval.tsx](apps/desktop/src/components/PlanApproval.tsx)、[PlanReviewSections.tsx](apps/desktop/src/components/PlanReviewSections.tsx)、[CreatePlanModal.tsx](apps/desktop/src/components/CreatePlanModal.tsx)、[CreateDeliveryModal.tsx](apps/desktop/src/components/CreateDeliveryModal.tsx) 与 [DeliveryConfigFields.tsx](apps/desktop/src/components/DeliveryConfigFields.tsx) 统一以环境名/节点名和 `#序号 任务标题` 为主标题、环境详情收敛为 5 Tab、计划抽屉预检与批准提至首屏并删重复表、创建计划后直开抽屉、绑定新环境隐藏无关类型与内部字段并统一配额为核数 + GiB。
    - [EnvironmentSecretsPanel.tsx](apps/desktop/src/components/EnvironmentSecretsPanel.tsx)、[EnvironmentProbes.tsx](apps/desktop/src/components/EnvironmentProbes.tsx) 与 [NotificationPolicy.tsx](apps/desktop/src/components/NotificationPolicy.tsx) 改造为按密钥名分组展示当前生效版与一键轮换、0 字节专属报错、探针拆分基础配置与可视化键值对高级断言、通知接收人改项目成员下拉与分钟/小时时长单位。
    - [ProjectIncidents.tsx](apps/desktop/src/components/ProjectIncidents.tsx)、[IncidentDetailPane.tsx](apps/desktop/src/components/IncidentDetailPane.tsx)、[IncidentInvestigation.tsx](apps/desktop/src/components/IncidentInvestigation.tsx)、[IncidentRestarts.tsx](apps/desktop/src/components/IncidentRestarts.tsx)、[IncidentRepair.tsx](apps/desktop/src/components/IncidentRepair.tsx) 与 [IncidentEvidenceWindow.tsx](apps/desktop/src/components/IncidentEvidenceWindow.tsx) 补齐搜索/筛选/红黄区分/昵称/渠道直达、头部压 2 行与单行探针胶囊、5 Tab 收 4 Tab（重启与修复进首屏）、统一权限与验收规则、通知表显渠道名与昵称、合并探测时间列、监控表高亮异常突刺并新增预设诊断卡片与预算快捷金额。
    - [RemoteSshBootstrapModal.tsx](apps/desktop/src/components/RemoteSshBootstrapModal.tsx) 与 [RemoteReconcileModal.tsx](apps/desktop/src/components/RemoteReconcileModal.tsx) 改为 3 步接入向导（支持本地选私钥文件、磁盘 GiB 与 PIDs 独立标注、改节点名不清空检查）并自动预填主机与端口。
    - [ModelConfigModal.tsx](apps/desktop/src/components/ModelConfigModal.tsx)、[ModelItemEditor.tsx](apps/desktop/src/components/ModelItemEditor.tsx)、[ModelConfigPanel.tsx](apps/desktop/src/ModelConfigPanel.tsx)、[ProjectMembersPanel.tsx](apps/desktop/src/ProjectMembersPanel.tsx)、[ProjectSettingsPanel.tsx](apps/desktop/src/ProjectSettingsPanel.tsx) 与 [ConnectionPanel.tsx](apps/desktop/src/ConnectionPanel.tsx) 完成模型 5 项主屏（厂商预设、自动 `config_id`、编辑态复密文直测连通、折叠 15+ 高级计费参数与模型摘要）、成员取消默认填自己并隐藏英文权限码至 tooltip、项目名称与自动化合并保存及默认人测/币种符号联动、连接页支持本机 HTTP 一键允许并展示当前 Hub 地址与折叠技术详情。
- **验证结果**：
  - **Windows 前端与静态核查**：`git diff --check` 零告警；`node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，168 模块，0 错误）通过；新增 6 个源码与样式文件均为 UTF-8（无 BOM）+ LF。
  - **Windows Tauri 原生测试与本机同步打包**：`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 通过（24/24）；`cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline --features custom-protocol` 通过；`npm.cmd --prefix apps/desktop run desktop:build` 通过，已同步更新本机可执行文件 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`。
  - **远端实机状态核查**：本阶段为纯前端改造，未变更 Hub 与 Remote Agent 后端源码；通过 SSH 核查 Hub（`10.8.0.88`）API（`127.0.0.1:19080` `/health/live` 返回 `{"status":"alive"}`）、TLS `19443`、`services.hub-worker`、L3 资源主机/Runner 及数据库，以及远端节点（`10.8.0.4`）两个 `cloudhelm-remote-agent` 与独立 Docker 进程均正常运行，无需重新部署后端。
  - **未执行**：尚未在 Windows 原生窗口中人工走查浅/深色双主题下的完整业务主链路；工作区改动保留待核对后在 `dev` 提交。
- **进行中与阻塞**　无。
- **下一步**　在原生桌面端走查 Phase 4 新导航与核心页面，随后进入 Phase 5（视觉设计系统与桌面端原生手感打磨）。

## 2026-12-24 桌面端 UI/UX 改造 Phase 3：后端可读字段与接口补齐

- **已完成**　按 [桌面端 UI/UX 改造方案](docs/implementation/desktop-ui-ux-overhaul-plan.md) 完成 Phase 3 全部 8 处后端补齐，并同步更新 OpenAPI 快照、桌面端类型、Tauri 路由白名单与实机环境：
  - **1. 同步快照可读元数据**：在 [sync.py](packages/contracts/p1/sync.py) 的 `SyncObject` 中补充 `environment_id`、`created_at` 和 `task_title`；在 [snapshot.py](modules/sync/snapshot.py) 批量关联 `tasks` / `task_declarations` / `releases` 与环境绑定，覆盖已软删除和内部任务，并做脱敏和长度裁剪。
  - **2. Release 摘要与序号**：在 [delivery_records.py](packages/contracts/p1/delivery_records.py) 新增 `ReleaseView` 与 `ReleaseListView`（不改 `ReleaseManifest` 内部结构，保持摘要校验不变），在 [deployment_queries.py](modules/delivery/deployment_queries.py)、[deployment_application.py](modules/delivery/deployment_application.py) 和 [routes_delivery.py](services/hub-api/routes_delivery.py) 用窗口函数计算项目内递增序号 `sequence_number`，并批量填充 `created_at`、`task_title` 和变更摘要 `change_summary`（优先取最近候选交接摘要，回退到任务目标）。
  - **3. Agent 工具与请求观测字段**：在 [task_agent.py](packages/contracts/p2/task_agent.py) 和 [model_usage.py](packages/contracts/p2/model_usage.py) 补充 `arguments_summary`、`output_summary`、`duration_ms`、`ok` 及请求侧的 `model_name`、`input_tokens`、`cached_input_tokens`、`output_tokens`、`latency_ms`、`created_at`；新增 [tool_summaries.py](modules/agent_runtime/tool_summaries.py) 按白名单生成脱敏参数与输出摘要，并在 [sdk.py](modules/agent_runtime/sdk.py)、[stream_store.py](modules/agent_runtime/stream_store.py)、[task_queries.py](modules/agent_runtime/task_queries.py) 和 [task_run_detail.py](modules/agent_runtime/task_run_detail.py) 完成采集、字节裁剪与查询投影。
  - **4. 项目级操作列表与单 ID 直查**：新增 [packages/contracts/p1/project_operations.py](packages/contracts/p1/project_operations.py)、[modules/operations/project_operations.py](modules/operations/project_operations.py)（及采集/详情子模块），在 [routes_operations.py](services/hub-api/routes_operations.py) 挂出 `GET /api/projects/{project_id}/operations`（支持 `limit` 与 10 类 `kind` 筛选）和 `GET /api/projects/{project_id}/operations/{operation_id}`（按项目归属自动定位并返回摘要与原域详情，保留 `operation.query` 权限校验）；同步在 [security.rs](apps/desktop/src-tauri/src/security.rs) 放行路由与查询参数并补充单元测试。
  - **5. 用户显示名与可选测试者**：在 [grants.py](modules/identity/grants.py) 提供批量查显示名函数，在 [identity_contracts.py](packages/contracts/p1/identity_contracts.py)（`RoleBindingView.display_name`）、[incidents.py](packages/contracts/p1/incidents.py) 与 [modules/operations/queries.py](modules/operations/queries.py)（`Incident.owner_display_name`、`NotificationView.*_display_name`）、[packages/contracts/p2/human_tests.py](packages/contracts/p2/human_tests.py) 与 [modules/integration/human_tests.py](modules/integration/human_tests.py)（`HumanTestSession.tester_display_name` / `concluded_by_display_name`）、[delivery_records.py](packages/contracts/p1/delivery_records.py)（`DeploymentApprovalView.approver_display_name`，保持 `DeploymentApproval` 远端协议不变）补齐显示名；在 [preview_environments.py](packages/contracts/p2/preview_environments.py) 与 [routes_previews.py](services/hub-api/routes_previews.py) 为 `GET /api/tasks/{task_id}/human-test-options` 补充 `available_testers`。
  - **6. 复用已存密文测试模型连通性**：在 [model_configs.py](packages/contracts/p2/model_configs.py) 的 `TestModelConfigRequest` 中补充可选 `config_id` / `secret_version_id`；在 [model_config_application.py](modules/agent_runtime/model_config_application.py)、[modules/agent_runtime/workflows.py](modules/agent_runtime/workflows.py)、[services/hub-worker/runtime.py](services/hub-worker/runtime.py)、[preflight.py](modules/workflow/preflight.py) 与 [services/hub-api/runtime.py](services/hub-api/runtime.py) 中，沿用 `cloudhelm_api` 不可读密文列的安全边界，API 校验作用域、密钥状态与已存 `base_url` 一致后（防止修改地址套取密钥），经独立 `model_probe` 队列委托 `hub-worker` 解密探测。
  - **7. 默认人测策略与源码直出提交**：在 [projects.py](packages/contracts/p1/projects.py)、[modules/projects/tables.py](modules/projects/tables.py)、[hub_baseline.sql](database/migrations/hub_baseline.sql)、[permissions.py](database/permissions.py)、[modules/projects/queries.py](modules/projects/queries.py) 与 [modules/projects/commands.py](modules/projects/commands.py) 新增 `default_human_test` 和 `default_human_test_skip_allowed`；在 [git_objects.py](modules/workspaces/git_objects.py)、[source_requests.py](packages/contracts/p1/source_requests.py)、[source_operations.py](modules/projects/source_operations.py) 与 [source_commands.py](modules/projects/source_commands.py) 为 `SourceImportView` 直出 `latest_commit`（`sha`/`subject`/`authored_at`）与 `registered_source_refs`。
  - **8. 目标节点容量/主机与已部署应用权限**：在 [remote_bootstrap.py](packages/contracts/p1/remote_bootstrap.py)、[ssh_tunnel.py](modules/delivery/ssh_tunnel.py) 和 [deployment_application.py](modules/delivery/deployment_application.py) 为 `TargetListItemView` 补充 `allocated_capacity`、`available_capacity`、`display_host` 和 `ssh_port`；在 [routes_deployed_app.py](services/hub-api/routes_deployed_app.py) 和 [denials.py](services/hub-api/denials.py) 将已部署应用代理访问权限调整为 `resource.read`（保留仅限人工账号访问）。
  - **契约与前端类型同步**：重新导出 [hub-openapi.json](packages/contracts/p1/hub-openapi.json)（191 路径 / 231 操作 / 455 模型；Remote 18 路径与 Runner 13 路径保持不变），重新生成 [agent-contract.generated.ts](apps/desktop/src/agent-contract.generated.ts)，同步更新 [types.ts](apps/desktop/src/types.ts) 和 [incidents.ts](apps/desktop/src/lib/incidents.ts)。
- **验证结果**：
  - **WSL 后端校验与端到端实测**：`scripts.p1.check_public_contracts`、`scripts.p0.check_decisions`、`scripts.p1.check_database`（104 张业务表与 API/Worker 权限边界）、`scripts.p1.check_sync`、`scripts.p1.check_secrets_stage_c`、`scripts.p1.check_web_tools_stage_b` 全部通过；在独立 PostgreSQL + 真实 API/Worker 角色 + 托管 Git 裸仓 + `TestClient` 环境下逐项跑通 Phase 3 全部 8 项功能与安全断言（含 `cloudhelm_api` 无法读取模型密文列、篡改 `base_url` 阻断探测、跨项目操作 404 隔离与工具摘要脱敏）。
  - **Windows 前端与桌面端构建**：`git diff --check` 零告警；`node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；`npm.cmd --prefix apps/desktop run build`（166 模块）通过；`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 通过（24/24）；`cargo check --features custom-protocol` 与 `npm.cmd --prefix apps/desktop run desktop:build` 通过，已同步更新本机 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`。
  - **远端实机同步**：
    - **Hub（`10.8.0.88`）**：已同步 50 个后端改动文件至 `/opt/cloudhelm-hub`，对现有 PostgreSQL 库无损追加 `cloudhelm.projects` 两列、对应 CHECK 约束及 `cloudhelm_api` 列更新权限，重启 `cloudhelm-prod-hub.service` 后服务与 `cloudhelm-hub-vpn-proxy.service` 均为 `active`，`/health/live` 返回 `{"status":"alive"}`。
    - **Remote Agent（`10.8.0.4`）**：本阶段未改动 `services/remote-agent/` 与 `remote-openapi.json`，检查目标机两个 `cloudhelm-remote-agent-*` 服务均处于 `active`，无需重新部署。
  - **未执行**：尚未结合 Phase 4 页面改造在桌面端界面人工走查新增字段展示；历史脚本 `scripts.p6_autopilot_check` 依赖已下线的 `reference_inputs` 模块未执行，已由上述现行回归和 Phase 3 端到端实测覆盖；工作区改动保留待核对后在 `dev` 提交。
- **进行中与阻塞**　无。
- **下一步**　进入 Phase 4（导航重组与核心页面重做）。

## 2026-12-24 桌面端 UI/UX 改造 Phase 2：数据流、流式体验与反馈底座重塑

- **已完成**　按 [桌面端 UI/UX 改造方案](docs/implementation/desktop-ui-ux-overhaul-plan.md) 完成 Phase 2 全部 4 步（前端 + 轻量 Tauri Rust，新增 4 个基础模块并改造全站核心面板）：
  - **Step 2.1 收窄重挂载范围、按域刷新与保旧防闪白**：
    - [App.tsx](apps/desktop/src/App.tsx) 将 `scopeKey` 收窄为 `[generation, project_id]`，去掉 `stream_id` 与 `permission_revision`；[useHub.ts](apps/desktop/src/useHub.ts) 在 SSE `reset`、游标断层和 `permission_revision` 变更时后台拉回新快照原地覆盖，不清屏不丢草稿，同时建立 `domainRevs`（`delivery`/`incidents`/`mergeQueue`/`tasks`/`environments[bindingId]`/`project`/`actions`）按聚合事件细粒度刷新，并用 `useCallback` 稳定 `now`。
    - 新增 [useScopedQuery.ts](apps/desktop/src/lib/useScopedQuery.ts) 统一处理请求防竞态、后台静默刷新保留旧数据与非破坏性 `refreshError` 提示；全站所有数据面板（任务、发布、环境、计划、对象、故障、合并队列、验收、人测、GitHub Actions 等）均移除 `snapshot?.captured_at` / `snapshot?.cursor` 监听，并消除 [IncidentInvestigation.tsx](apps/desktop/src/components/IncidentInvestigation.tsx) 对 `/investigation` 的重复请求与 [HumanTestPanel.tsx](apps/desktop/src/HumanTestPanel.tsx) 的 `freshSessions` 全屏灰锁。
    - 修复 [CreateTaskModal.tsx](apps/desktop/src/CreateTaskModal.tsx) 提交选择被轮询重置、[ProjectSettingsPanel.tsx](apps/desktop/src/ProjectSettingsPanel.tsx) 项目名与自动化草稿被后台覆盖以及 [MergeQueueDetail.tsx](apps/desktop/src/components/MergeQueueDetail.tsx) 审查理由被刷新清空；[hubTime.ts](apps/desktop/src/lib/hubTime.ts) 改为全局单 15 秒定时器驱动所有 `<TimeText>`。
  - **Step 2.2 拆掉全局写锁、统一按钮反馈与底栏/Toast 降噪**：
    - [useHub.ts](apps/desktop/src/useHub.ts) 移除全局 `busy` 写锁，改为按操作键维护 `inFlightKeys: Set<string>`，跨对象写操作可并行；新增 [useCommandAction.ts](apps/desktop/src/lib/useCommandAction.ts) 和 [routeLabels.ts](apps/desktop/src/lib/routeLabels.ts)，全站按钮接入局部 loading、就近报错与未确认操作旁「核对结果」入口，全部确认弹窗改为等待操作返回 `ok: true` 后再关闭。
    - [ReceiptCenter.tsx](apps/desktop/src/components/ReceiptCenter.tsx) 统一消费回执与前置拒绝（修复前置拒绝不弹 Toast）、改用中文动作名、成功/202 轻提示 3.5 秒自动消失、报错移至右上角且当前页已有相同 `<ErrorNotice>` 时不重复弹 Toast，并将 HTTP 状态码、请求 ID、幂等键、路由和原始 JSON 收进「技术详情」折叠区；`DrawerHost` 与 `ReceiptCenter` 打开时互斥。
    - 底栏（[App.tsx](apps/desktop/src/App.tsx)）精简为左侧「实时同步 · 相对时间」与右侧「操作历史」图标（仅异常/待核对亮红黄点）加版本号；[GlobalBanners.tsx](apps/desktop/src/components/GlobalBanners.tsx) 仅在预览清理失败时报警，隐藏待确认操作的原始 `idempotency_key` 和路由，并将登录失效、版本不兼容与待确认操作置顶不被折叠。
  - **Step 2.3 全站 AI Markdown 渲染、流式防抢滚防卡顿与 Rust 精准退订**：
    - [MarkdownView.tsx](apps/desktop/src/components/MarkdownView.tsx) 与 [panels.css](apps/desktop/src/styles/panels.css) 补齐安全外链（仅 `http`/`https`，通过 [bridge.rs](apps/desktop/src-tauri/src/bridge.rs) 新增 `open_external_url` 命令外跳）、斜体/删除线、H1～H6 标题层级、嵌套列表、代码块语言栏与一键复制、流式未闭合围栏自动补全及中英文感知拼接；将流式思考/正文、任务进展、交接结论、Agent 消息、运维建议、故障诊断、分工规划与返工原因等全部 AI 输出切换为 `<MarkdownView>`。
    - 重构 [AgentRunLiveStream.tsx](apps/desktop/src/components/AgentRunLiveStream.tsx)：监听滚动防抢滚并加「回到底部」悬浮按钮，思考区改为受控 `thinkingOpen` 不抢折叠，改用 `useRef` 增量聚合 + `requestAnimationFrame` 节流消除 $O(N^2)$ 卡顿；[AgentPanel.tsx](apps/desktop/src/AgentPanel.tsx) 与 [AgentSessionsSplit.tsx](apps/desktop/src/components/AgentSessionsSplit.tsx) 在新建或继续会话拿到新 `run_id` 后立即切换跟随新 Run。
    - Rust 侧 [bridge.rs](apps/desktop/src-tauri/src/bridge.rs)、[stream.rs](apps/desktop/src-tauri/src/stream.rs)、[main.rs](apps/desktop/src-tauri/src/main.rs) 与前端 [ServiceLiveLogs.tsx](apps/desktop/src/components/ServiceLiveLogs.tsx) 对齐按 `subscription_id` 精准退订，避免卸载旧流误杀新建流。
  - **Step 2.4 草稿保活与活跃态自动轮询**：
    - 新增 [drafts.ts](apps/desktop/src/lib/drafts.ts)，为 [HumanWorkspaceEditor.tsx](apps/desktop/src/components/HumanWorkspaceEditor.tsx)、[HumanTestConclusionForm.tsx](apps/desktop/src/components/HumanTestConclusionForm.tsx) 与 [MissingConfigForm.tsx](apps/desktop/src/components/MissingConfigForm.tsx)（仅存非敏感配置选择，不存密钥明文）接入 `sessionStorage` 草稿持久化并在提交成功后清除。
    - 为 [EnvironmentDeployCard.tsx](apps/desktop/src/components/EnvironmentDeployCard.tsx)（部署中）、[HumanTestRound.tsx](apps/desktop/src/HumanTestRound.tsx)（活跃人测/预览等待与撤销中）和 [RemoteTargetsPanel.tsx](apps/desktop/src/RemoteTargetsPanel.tsx)（节点等待心跳/操作中）增加 3.5～4 秒静默轮询与 `window.focus` 立即刷新，达到终态自动停止。
- **验证结果**：
  - **Windows 前端与静态核查**：全仓零 `hub.busy`、零 `freshSessions`、零 `open={isActive}`、零 `captured_at`/`snapshot.cursor` 监听依赖、`git diff --check` 零告警；`node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，166 模块）通过。
  - **Windows Tauri 原生测试与本机同步打包**：`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 通过（23/23，含新增精准退订与外链校验单测）；`cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline --features custom-protocol` 通过；`npm.cmd --prefix apps/desktop run desktop:build` 通过，已同步更新本机可执行文件 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`。
  - **远端服务**：本阶段仅改动桌面端前端与轻量 Rust 代码，未改动 Hub（`10.8.0.88`）与 Remote Agent（`10.8.0.4`），无需重新部署。
  - **未执行**：尚未在 Windows 原生窗口中人工点击走查浅/深色主题下的流式输出、草稿恢复与并行提交；工作区改动保留待核对后在 `dev` 提交。
- **进行中与阻塞**　无。
- **下一步**　走查 Phase 2 改动，随后推进 Phase 3（后端可读字段补齐）。

## 2026-12-24 桌面端 UI/UX 改造 Phase 1：止血修复

- **已完成**　按 [桌面端 UI/UX 改造方案](docs/implementation/desktop-ui-ux-overhaul-plan.md) 完成 Phase 1 全部 5 步（纯前端，共改 64 个文件、新增 1 个文件）：
  - **Step 1.1 解耦弹窗关闭条件**：在 [useHub.ts](apps/desktop/src/useHub.ts) 拆出 `connectedLive`，删除 [App.tsx](apps/desktop/src/App.tsx) 和 [AgentPanel.tsx](apps/desktop/src/AgentPanel.tsx) 中因 `!writable` / `!canLaunch` 自动关窗的逻辑，提交中、断网重连或接口报错时弹窗内容均保留；[AgentSessionModal.tsx](apps/desktop/src/AgentSessionModal.tsx) 在不可推进时顶部提示并禁用提交；[GlobalBanners.tsx](apps/desktop/src/components/GlobalBanners.tsx) 的核对确认框改为仅禁用确认按钮。
  - **Step 1.2 统一弹层组件 `<ModalShell>`**：新增 [ModalShell.tsx](apps/desktop/src/components/ModalShell.tsx)，在 [components.css](apps/desktop/src/styles/components.css) 建立 `sm/md/lg/xl` 四档宽度；实现按下/松开都在遮罩才关闭（防止拖选文本误关）、表单脏数据挽留确认、全局 Escape 栈隔离与焦点循环；迁移 [ConfirmDialog.tsx](apps/desktop/src/components/ConfirmDialog.tsx)、[DrawerHost.tsx](apps/desktop/src/components/DrawerHost.tsx)、[ReceiptCenter.tsx](apps/desktop/src/components/ReceiptCenter.tsx)、[CommandPalette.tsx](apps/desktop/src/components/CommandPalette.tsx) 及全部 16+ 个业务弹窗，修好 `ModelConfigModal`、`AgentReplyModal`（加 `Ctrl+Enter`、字数统计与禁用原因）、`RequirementRevision` 等弹窗宽度与排版。
  - **Step 1.3 状态分域与交互修复**：
    - [status.ts](apps/desktop/src/lib/status.ts) 与 [Primitives.tsx](apps/desktop/src/components/Primitives.tsx) 按 `common/task/run/operation/deployment/review/incident` 分域查询状态，Run 与操作完成显示「已完成」，仅部署显示「部署成功」、仅审查显示「审查通过」、故障区分「已恢复/已关闭」，`agent_owned` 默认显示「Agent 处理中」；[TaskPanel.tsx](apps/desktop/src/TaskPanel.tsx) 和 [ListPanes.tsx](apps/desktop/src/components/ListPanes.tsx) 不再把已取消/失败任务显示成「已完成」。
    - 修复 [CommandPalette.tsx](apps/desktop/src/components/CommandPalette.tsx) 6 字劫持回车、[NotificationPolicy.tsx](apps/desktop/src/components/NotificationPolicy.tsx) 静默时间 UTC 8 小时错位并补齐渠道编辑（新建替换安全封装）、[WorkspaceControlDrawer.tsx](apps/desktop/src/components/WorkspaceControlDrawer.tsx) 与 [HumanWorkspaceEditor.tsx](apps/desktop/src/components/HumanWorkspaceEditor.tsx) 误喂 glob 问题（改从工作区 diff/变更清单加载真实文件并补 `Ctrl+S`、Tab 缩进、行号和未保存标记）。
    - 修复 [DeployedApp.tsx](apps/desktop/src/components/DeployedApp.tsx) 放宽到 `resource.read`、[RemoteTargetsPanel.tsx](apps/desktop/src/RemoteTargetsPanel.tsx) 区分在线/待绑环境/需排查、[DrawerContents.tsx](apps/desktop/src/components/DrawerContents.tsx) 与 [EventsPanel.tsx](apps/desktop/src/EventsPanel.tsx) 合并聚合字典与不可跳转防死链、[RemoteTunnel.tsx](apps/desktop/src/components/RemoteTunnel.tsx) 出错保留重连按钮、[WorkItemAcceptModal.tsx](apps/desktop/src/components/WorkItemAcceptModal.tsx) 拆开选用与提交状态并翻译错误码、[ArtifactReviewCard.tsx](apps/desktop/src/components/ArtifactReviewCard.tsx) 排版空态与点击看 Diff、[IncidentDetailPane.tsx](apps/desktop/src/components/IncidentDetailPane.tsx) 补错误重试、[ProjectSettingsPanel.tsx](apps/desktop/src/ProjectSettingsPanel.tsx) 移除废弃轮次输入、[BackupViewer.tsx](apps/desktop/src/components/BackupViewer.tsx) 移除手填修订号并修好离线 JSON 导入与截断 SHA-256、[GitHubActionsPanel.tsx](apps/desktop/src/GitHubActionsPanel.tsx) 友好整数提示。
  - **Step 1.4 补齐 6 处高危二次确认**：撤销环境密钥（[EnvironmentSecretsPanel.tsx](apps/desktop/src/components/EnvironmentSecretsPanel.tsx)）、销毁托管开发环境并删掉重复销毁按钮与按状态控制按钮（[WorkspaceControlDrawer.tsx](apps/desktop/src/components/WorkspaceControlDrawer.tsx)）、推送主分支到远端（[TaskAutoSummary.tsx](apps/desktop/src/components/TaskAutoSummary.tsx)）、触发版本回滚（[EnvironmentPlansTab.tsx](apps/desktop/src/components/EnvironmentPlansTab.tsx)）、人测让出资源（[HumanTestRound.tsx](apps/desktop/src/HumanTestRound.tsx)）、撤销独立预览访问（[StandalonePreviewCard.tsx](apps/desktop/src/components/StandalonePreviewCard.tsx)）。
  - **Step 1.5 重写实时日志与清理未定义 CSS 变量**：在 [tokens.css](apps/desktop/src/styles/tokens.css) 补充 `--term-*` 独立暗底日志色阶，清理全仓 10 处未定义的 `--surface-0` / `--surface-2` / `--surface-subtle`（覆盖 [ServiceLiveLogs.tsx](apps/desktop/src/components/ServiceLiveLogs.tsx)、[IncidentEvidenceWindow.tsx](apps/desktop/src/components/IncidentEvidenceWindow.tsx)、[EnvironmentSecretsPanel.tsx](apps/desktop/src/components/EnvironmentSecretsPanel.tsx)、[PlanReviewSections.tsx](apps/desktop/src/components/PlanReviewSections.tsx)、[ObjectDetailViews.tsx](apps/desktop/src/components/ObjectDetailViews.tsx) 同步改 `.ch-disclosure`、[VerificationPanel.tsx](apps/desktop/src/VerificationPanel.tsx)）；重写 [ServiceLiveLogs.tsx](apps/desktop/src/components/ServiceLiveLogs.tsx)，修掉暂停洗日志、满 2000 行滚底失效、上滚抢拉和切服务留旧日志，并合并紧凑工具栏、补齐自动换行、复制日志和搜索高亮。
- **验证结果**：
  - **Windows 前端与静态核查**：全仓零残留手写 `ch-backdrop` 与未定义 `--surface-*`、`git diff --check` 零告警；`node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，162 模块）通过。
  - **Windows Tauri 原生测试与本机同步打包**：`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 通过（20/20）；`npm.cmd --prefix apps/desktop run desktop:build` 通过，已同步更新本机可执行文件 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`。
  - **远端服务**：本阶段为纯前端改动，未变更 Hub（`10.8.0.88`）与 Remote Agent（`10.8.0.4`）代码，无需重新部署。
  - **未执行**：尚未在 Windows 原生窗口中人工点击走查浅/深色双主题及各弹窗交互；工作区改动待确认后在 `dev` 提交。
- **进行中与阻塞**　无。
- **下一步**　在原生桌面端走查 Phase 1 修复项，随后推进 Phase 2（数据流与流式底座重塑）。

## 2026-12-24 通用开发改造 Phase 3～5：通用交付、持续运维与四类项目验收矩阵

- **已完成**　按[通用开发改造执行计划](docs/implementation/universal-development-refactor-plan.md)完成 Phase 3（Step 3.1～3.4）、Phase 4（Step 4.1～4.5）与 Phase 5 四类独立项目端到端验收：
  - **Phase 3 通用发布校验、Compose r3、多环境部署与透明代理**：
    - 升级 [compose_contracts.py](packages/contracts/p1/compose_contracts.py) 至 `cloudhelm.p1.compose-r3`，全面改用 `services: list` 表达多服务共享参数/密钥/配置文件槽位，支持多网络与 `egress: restricted | allowed`、`deploy.resources.limits`、`tmpfs` `mode=`、`service_completed_successfully`、`shm_size`/`extra_hosts`/`labels`/`expose`/`init`/`ulimits`、具名非 root `user`、列表与映射 `environment`、`${VAR:-default}` 与复合插值，放宽敏感环境变量名误判。
    - 重写 [release_validation.py](modules/delivery/release_validation.py)、[services/remote-agent/release_validation.py](services/remote-agent/release_validation.py) 与 [migration.py](services/remote-agent/migration.py)，按项目槽位动态生成校验输入与清理解析，取消 `alembic == 1.20.0` 与 PG 16 版本锁死，支持任意通用命令迁移与可选 `version_command`。
    - 解决非 root 容器挂载机密文件 `EACCES`（解析容器 UID/GID 并优先 `chown` + 非特权环境只读降级）、恢复计划 `recovery_of` 保留 `runtime_input_check` 以重拉加密包、放行多行 PEM `env` 密钥与 4 MiB `bundle-inputs` 上限，新增 `allow_database_restart` 数据库凭据轮换路径。
    - 新增 [packages/contracts/p1/registry.py](packages/contracts/p1/registry.py) 与标准 OCI Distribution v2 客户端 [modules/delivery/registry.py](modules/delivery/registry.py)（删除旧 `ghcr.py`/`ghcr_registry.py`），新增数据库 `registry_credentials` 与 `registry_credential_payloads`（`cloudhelm_api` 禁止读取密文）；支持同目标机多环境按剩余容量叠加部署（[remote_capacity.py](modules/delivery/remote_capacity.py)）与 `linux/arm64` 节点；重写 [loopback.py](services/remote-agent/loopback.py) 支持多环境多端口、移除 `docker exec` 业务健康探测；重写 [routes_deployed_app.py](services/hub-api/routes_deployed_app.py) 与 Tauri [deployed_app.rs](apps/desktop/src-tauri/src/deployed_app.rs) 为通用透明 HTTP 反向代理；同步 16 个 Desktop 发布/部署界面组件。
  - **Phase 4 通用持续运维、多渠道告警、实时日志、在线备份回滚与生产本机应急**：
    - 重写 [probes.py](packages/contracts/p1/probes.py)、[http_probe.py](modules/operations/http_probe.py)、[targets.py](modules/operations/targets.py)、[sampling.py](modules/operations/sampling.py) 与 [incidents.py](modules/operations/incidents.py)，支持多环境多条通用 HTTP/TCP 命名探针（自定义头、状态码区间、正文与 JSON 断言），删除 `CLOUDHELM_NOTES_PROBE_BINDING_ID` 与端口 `58092`，无探针环境下容器停机与计划外漂移照常创建故障单。
    - 新增数据库 `notification_channels` 与 `notification_channel_secret_payloads`（`cloudhelm_api` 禁读密文），在 [webhook.py](modules/operations/webhook.py) 与 [notifications.py](modules/operations/notifications.py) 实现 `webhook`/`slack`/`feishu`/`dingtalk`/`wecom`/`email_smtp` 6 类可配置通知渠道与测试通知接口，删掉 `127.0.0.1:58093` 与演练响应硬编码；同步在 [stack_runtime_io.py](scripts/stack_runtime_io.py) 与 [cloudhelm_stack.py](scripts/cloudhelm_stack.py) 自动生成分发 `CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE`。
    - 重写 [services/remote-agent/evidence.py](services/remote-agent/evidence.py)、[modules/operations/evidence.py](modules/operations/evidence.py) 与 [routes_evidence.py](services/hub-api/routes_evidence.py)，保留真实报错堆栈并脱敏截断、兼容 TTY 容器零丢行，新增 `GET .../services/{service}/logs` 拉取与 SSE 实时日志流，并在 Tauri [stream.rs](apps/desktop/src-tauri/src/stream.rs) 新增 `hub_subscribe_service_logs` / `hub_unsubscribe_service_logs` 原生流式订阅。
    - 通用化多服务重启（独立 SQLite `restart_operations` 表，清除 `NOT LIKE 'restart-%'`，统一 `incident.approve`）、无库与停机现场初诊/修复任务；新增 [modules/operations/backups.py](modules/operations/backups.py)、[services/remote-agent/backups.py](services/remote-agent/backups.py)、[modules/operations/rollback.py](modules/operations/rollback.py) 与 [routes_backups.py](services/hub-api/routes_backups.py)，实现加密在线备份（`backup.enc` + SHA-256 校验还原）与带迁移风险确认的一键版本回滚（并将 `rollback_skip_migrations` 统一收敛到 `deployment_planning.plan_steps`）。
    - 开放生产可用本机应急（`target.emergency_enabled`、非 `/tmp` 路径、`cross_reboot` 离线审批与可配 60 秒时钟漂移容忍），在 [resources.py](services/remote-agent/resources.py) 与 [closeout_daemons.py](services/remote-agent/closeout_daemons.py) 兼容 `nft`/`iptables`、`systemd`/`cgroupfs` 与真实非 loop 块设备，移除空壳 `resource_adjustments` 表与路由；同步全部 Desktop 运维面板与 Tauri 安全路由。
  - **Phase 5 端到端通用性验收矩阵与实测缺陷修复**：
    - 编写并运行 [check_phase5_matrix.py](scripts/p1/check_phase5_matrix.py) 验证 4 类独立非演示真实项目（React+Vite+TS SPA、Go 1.26+Redis+PG 18.7、Node 22+Nginx 交互全栈、5 服务+0 端口 Worker 全运维闭环），归档完整报告至 [universal-dev.md](docs/acceptance/universal-dev.md)。
    - 在端到端实测中顺带定位并修复 3 处生产代码缺陷：① [workspace_development_inputs.py](services/dev-runner/workspace_development_inputs.py) 构建型待机开发容器不再误套生产 HTTP 健康探针导致启动超时；② [workspace_development_docker.py](services/dev-runner/workspace_development_docker.py) 为挂载 `/var/lib/postgresql/data` 的 Postgres 开发服务默认补齐 `PGDATA`，兼容 PostgreSQL 18 非 root 启动；③ [permissions.py](database/permissions.py) 补齐 `cloudhelm_worker` 对 `environment_restores.plan_json` 的 `UPDATE` 列权限，以及 `rollback_skip_migrations` 贯通 Hub 审批（[deployment_control.py](modules/delivery/deployment_control.py)）与 Remote Agent 校验（[services/remote-agent/backend.py](services/remote-agent/backend.py)）。
- **验证结果**：
  - **Phase 5 四类项目全量端到端矩阵（WSL）**：`uv run --frozen python -B -m scripts.p1.check_phase5_matrix --only A,B,C,D`（`run_id=749f3b08`，总耗时 `418.12s`，退出码 `0`）：项目 A（`matrix-spa`，`49.26s`）、项目 B（`matrix-go-stack`，`116.94s`）、项目 C（`matrix-node-collab`，`57.86s`）、项目 D（`matrix-quad-ops`，`164.92s`）全部通过，零残余。
  - **Phase 3 & Phase 4 端到端验证（WSL）**：`scripts.p1.check_phase3_universal`（`70.86s`）、`scripts.p1.check_secrets_stage_c`、`scripts.p1.check_phase4_universal`（`179.54s`）全部通过。
  - **全仓静检与核心回归（WSL）**：630 个 Python 文件 AST 语法与 587 个生产模块导入 0 错误；`uv lock --check --offline`（根工程与示例后端）、`git diff --check`、P0 Schema 与示例 OpenAPI 一致性、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 186 路径 / 224 操作 / 440 模型，Remote 18，Runner 13）、`scripts.p1.check_database`（104 张业务表 + API 15 项/Worker 11 项权限边界）、`scripts.p1.check_deployment_materials`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_deployment_analysis`、`scripts.p1.check_project_writable_paths`、`scripts.p1.check_workspace_git`（40 用例）、`scripts.p1.check_artifact_content`、`scripts.p1.check_sync`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b` 全部通过。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（161 模块）、`cargo test --locked --offline`（20/20）、`cargo check --locked --offline --features custom-protocol` 与 `npm run desktop:build`（生成 Release 可执行文件 `apps/desktop/src-tauri/target/release/cloudhelm-desktop.exe`）全部通过。
  - **跨机实机部署与联调验证**：
    - **Hub（`10.8.0.88`，Debian 13 amd64）**：源码部署于 `/opt/cloudhelm-hub`、数据根目录 `/var/lib/cloudhelm-hub`，运行 L3 实例 `prod-hub`（PostgreSQL `127.0.0.1:55432` 就绪 `0001_hub_baseline`、Hub API `127.0.0.1:19080` `/health/live` 返回 `alive`、Hub Worker 运行中、Remote/Runner HTTPS `0.0.0.0:19443` 含 SAN `IP:10.8.0.88`）；创建管理员 `owner` 与默认项目 `default-project`，受保护会话凭据与 CA 证书已导出至本机 `C:\Users\q-lau\.cloudhelm\prod-hub\`。
    - **Remote Agent（`10.8.0.4`，Ubuntu 24.04 amd64，Linux hybrid cgroup v1/v2）**：发现该机因运行 DOMjudge 使用 hybrid cgroup，补充 [ssh_probe.py](modules/delivery/ssh_probe.py)、[ssh_bootstrap.py](modules/delivery/ssh_bootstrap.py) 与 [resources.py](services/remote-agent/resources.py) 的 cgroup v1/hybrid 双模内核硬限与进程归属校验，并补全 [remote_packager.py](modules/delivery/remote_packager.py) 的 `modules/tool_gateway/url_safety.py` 打包项；随后完成独立 16 GiB ext4 限额挂载、独立 systemd slice（`4096 MiB / 2000m / 512 PIDs`）、专属 `dockerd`（`oci_manifest`）与 `cloudhelm-remote-agent-target-s2106-b56b4b2f.service` 安装并注册至 Hub `default-project`（`target-s2106`），节点直连 `https://10.8.0.88:19443` 认证成功并稳定输出 `{"status": "no_pending_plan"}`，原有 9 个 `domjudge-*`/`mattermost-*` 容器全程未重启保持健康。
  - **未执行**：尚未在 Windows 原生窗口中执行人工点击走查，也尚未提交/推送 `dev` 分支变动（保留在当前工作区供核对）。
- **进行中与阻塞**　无。
- **下一步**　本机运行 `C:\Users\q-lau\.cloudhelm\prod-hub\connect-hub.ps1` 连接已部署的 Hub 并导入会话凭据使用，核对 `git status` 后按需在 `dev` 分支提交。

## 2026-12-24 通用开发改造 Phase 2：通用验收、合并队列与现代预览代理

- **已完成**　按[通用开发改造执行计划](docs/implementation/universal-development-refactor-plan.md)完成 Phase 2（Step 2.1～2.3）与真实容器端到端实测：
  - **Step 2.1 通用正式验收、返工归因与通用需求变更**：
    - 契约层删除 `ProjectDevelopment.acceptance` 旧演示枚举、`HANDBOOK_*`/`NODE_*` 常量、`FailureDetail` 演示正则与 `RequirementRevision` 7 值 `profile` 枚举；[project_descriptor.py](packages/contracts/p1/project_descriptor.py) 为 `ProjectHttpCheck` 补齐 `json_path`/`json_equals`；[verification.py](packages/contracts/p2/verification.py) 升至 `p2-verification-r2`，`Phase` 改为自由阶段标识，阶段上限提至 32，新增 `VerificationCheckResult` 与 `stdout_tail`/`stderr_tail`；[work_plan.py](packages/contracts/p2/work_plan.py) 新增可选 `summary` 与 `affected_paths`；[deployment_requirements.py](packages/contracts/p1/deployment_requirements.py) 在 `DeploymentInventory` 返回 `acceptance`；[hub_baseline.sql](database/migrations/hub_baseline.sql) 与 [execution/tables.py](modules/execution/tables.py) 将 `runner_check_steps.step_key` 扩至 `VARCHAR(160)`。
    - [verification.py](modules/integration/verification.py)、[final_verification.py](modules/integration/final_verification.py)、[reference_acceptance.py](modules/integration/reference_acceptance.py)、[verification_readable.py](modules/integration/verification_readable.py)、[candidate_verification.py](services/dev-runner/candidate_verification.py)、[runner_checks.py](services/dev-runner/runner_checks.py) 全部切到通用 `VerificationSpec`，支持在服务容器或挂载候选源码的临时测试容器（含 Linux Playwright/Chromium 与 `/tmp` tmpfs）执行 `acceptance.commands`，直接执行带 JSON 路径断言的 `acceptance.http_checks`，输出脱敏截断后的日志尾部与逐项 Markdown 报告；删除过时的 `site_acceptance.py`、`node_acceptance.py`、`site_edge.py`。
    - [rework_sources.py](modules/integration/rework_sources.py)、[rework_resolution.py](modules/integration/rework_resolution.py) 与 [autopilot_rework.py](modules/integration/autopilot_rework.py) 清除便签与 `P3-search.` 硬编码，改为按失败检查项的 `paths`/`working_dir`/`service`、候选改动文件和 `writable_globs` 归因；[project_inputs.py](modules/collaboration/project_inputs.py)、[revision_inputs.py](modules/collaboration/revision_inputs.py)、[requirement_change.py](modules/collaboration/requirement_change.py) 和 [deployment_adoption.py](modules/projects/deployment_adoption.py) 全面切换至读取 `cloudhelm.project.json` 与通用需求变更校验。
  - **Step 2.2 合并队列解耦、多分支/Monorepo 与 GitHub Actions 放宽**：
    - [merge_tables.py](modules/integration/merge_tables.py) 与 [hub_baseline.sql](database/migrations/hub_baseline.sql) 为 `merge_queue` 增加 `source_id`/`target_branch` 列与 `(project_id, source_id, target_branch, position)` 索引；[merge_queue.py](modules/integration/merge_queue.py)、[merge_records.py](modules/integration/merge_records.py)、[merge_validity.py](modules/integration/merge_validity.py)、[merge_options.py](modules/integration/merge_options.py)、[merge_execution.py](modules/integration/merge_execution.py) 改为按 `(project_id, source_id, target_branch)` 独立排队与游标分页返回 `MergeQueuePage`，取消 128 条上限报错；[validity.py](modules/integration/validity.py) 改为分批游标失效（去掉 128 条报错上限）。
    - `acceptance.mode == "none"` 下彻底解耦验收报告：合并队列、审查、人工测试（含 `GET /api/tasks/{task_id}/human-test-options`）、工作项接受、任务完成与发布校验直接基于已验证集成构建证据（`build_operation_id`）闭环，不生成任何伪造验收报告。
    - [git_merge.py](modules/integration/git_merge.py)、[git_objects.py](modules/workspaces/git_objects.py) 与 [git_process.py](modules/workspaces/git_process.py) 放宽为支持常规多提交历史与双父合并提交，改用 `git merge-base` 找共同祖先、写入真实操作人身份与 UTC 时间戳，并将 `source_prefix` 外部冲突单独归类为 `git_conflict_outside_prefix`。
    - [github_actions.py](packages/contracts/p1/github_actions.py)、[modules/integration/github_actions.py](modules/integration/github_actions.py) 与 [actions_application.py](modules/integration/actions_application.py) 支持自定义 `api_base_url`（GHE/代理）、自定义 `ref`、自定义 `inputs`/`correlation_input` 与可选 `title_prefix` 时间窗口匹配；`github_actions_operations.record_json` 上限扩至 16 KiB。
  - **Step 2.3 预览容器栈运行时、现代 Web 反向代理与 Desktop/Tauri 适配**：
    - 新建 [candidate_stack.py](services/dev-runner/candidate_stack.py) 抽取公共栈生命周期，彻底解除 `CandidateVerification` 对 `CandidatePreview` 的继承；重写 [candidate_preview_docker.py](services/dev-runner/candidate_preview_docker.py)、[candidate_preview.py](services/dev-runner/candidate_preview.py)、[preview_development.py](services/dev-runner/preview_development.py)、[preview_network.py](services/dev-runner/preview_network.py)、[preview_profiles.py](modules/workspaces/preview_profiles.py) 与 [engineering_previews.py](services/hub-worker/engineering_previews.py)，清理全部 `reference_*`/`DATABASE_DATASET`/固定端口与配额硬编码，支持多入口拓扑、`${PARAM}` 与 Worker 侧 `secret_box` 解密 `env`/`file` 密钥和配置文件（非 root UID 挂载权限适配、内存级使用绝不落库）、有界 `json-file` 日志与可配资源限额。
    - 重构 [preview_environments.py](modules/workspaces/preview_environments.py)、[preview_access.py](modules/workspaces/preview_access.py)、[preview_headers.py](services/hub-api/preview_headers.py)、[preview_transport.py](services/hub-api/preview_transport.py)、[preview_proxy.py](services/hub-api/preview_proxy.py)、[preview_page.py](services/hub-api/preview_page.py)、[preview_server.py](services/hub-api/preview_server.py) 与 [routes_previews.py](services/hub-api/routes_previews.py)：实现无锁只读认证 `authenticate_readonly` + 短 TTL 内存缓存 + 进程内提交后主动撤销失效（删除每连接每秒查库的 `_watch`）；支持 WebSocket 双向透传（含子协议与 `PreviewWSProtocol` 共享 `PreviewTransport` 强断回执）、SSE、流式大请求体（默认 32 MiB，超限 413）、透传 `Authorization` 与写入 `X-Forwarded-*`、保留应用自定义 CSP/`Cache-Control` 与跨源 OAuth 302、支持自定义非 443 端口及本机开发回环 HTTP；复用免系统 CA 扫描的上游 `httpx.AsyncClient` 并分离在途连接与空闲 Keep-Alive 传输追踪，消除 140ms 事件循环阻塞与 Keep-Alive 协程滞留。
    - 同步 [preview_contracts.py](packages/contracts/p0/preview_contracts.py) 与 [decisions-r1.schema.json](packages/contracts/p0/decisions-r1.schema.json)、三份 OpenAPI 快照、[generate-agent-contract.mjs](apps/desktop/scripts/generate-agent-contract.mjs) 及 [agent-contract.generated.ts](apps/desktop/src/agent-contract.generated.ts)；完成 Desktop 前端验收/返工/需求变更/分队列分页合并/Actions/多入口预览适配，更新 Tauri [preview.rs](apps/desktop/src-tauri/src/preview.rs)、[preview_windows.rs](apps/desktop/src-tauri/src/preview_windows.rs) 与 [security.rs](apps/desktop/src-tauri/src/security.rs) 放行非 443 端口、`wss://`、本机回环 `http://`/`ws://`、多入口切换与新增预览列表路由。
- **验证结果**：
  - **全仓语法、导入与核心回归（WSL）**：583 个生产 Python 模块（`packages`/`modules`/`database`/`services`）全部导入 0 错误；`uv lock --check --offline`（根工程与示例后端）、`git diff --check`、P0 Schema 与示例 OpenAPI 一致性、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 172 路径 / 195 操作 / 421 模型，Remote 16，Runner 13）、`scripts.p1.check_database`（99 表 + api/worker 权限隔离）、`scripts.p1.check_workspace_git`（40 用例）、`scripts.p1.check_artifact_content`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_deployment_materials`、`scripts.p1.check_deployment_analysis`、`scripts.p1.check_project_writable_paths`、`scripts.p1.check_sync`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b`、`scripts.p1.check_secrets_stage_c`、`scripts.p5_actions_check` 全部通过。
  - **Phase 2 端到端通用性实测（WSL，真实 PG + DBOS + Git + Docker + Buildx + Uvicorn PreviewServer）**：新建并运行 [check_phase2_universal.py](scripts/p1/check_phase2_universal.py)（总耗时 91.79s，退出码 0），覆盖：① 全新双服务交互应用 `chatboard`（`nginx` + 非 root UID 10001 `api`）Buildx 构建 → 首次验收失败与结构化检查/日志尾部/通用返工归因 → 无 `profile` 通用需求变更 → 修复后临时测试容器 `run_ephemeral_command` 与全部 4 项自定义检查通过并产出 Markdown 报告；② 真实非 443 端口双入口本机回环预览 → URL 票据被拒与 POST 表单兑换 → 24 并发压测 `151.8ms`（缓存命中 DB 查询 `0` 次、`FOR UPDATE` `0` 次、Keep-Alive 滞留连接 `0`）→ Bearer 登录与 `X-Forwarded-*` 透传 → 3 条 SSE 流式推送 → `1,680,008` 字节 PNG 上传 SHA-256 一致与超限 413 → OAuth 302 与自定义 CSP/`Cache-Control` 保留 → 非 root 读取加密 env/file 密钥零明文泄漏 → WebSocket（`chat.v1`）双向收发文本/二进制帧后主动 `revoke` 在 `22.0ms` 强断并落盘物理关闭回执 `revoked` → 真实合入 `main`（真实作者与 UTC 时间戳）；③ `acceptance.mode == "none"` 零伪造报告全闭环（含 `GET /api/tasks/{task_id}/human-test-options` 返回可测候选、`artifact_review`、接受工作项与任务完成）；④ 双分支并发各自队首、3 连多提交、双父合并提交、Monorepo `source_prefix` 合并与内外冲突区分；⑤ 137 条合并队列游标分页 `[50, 50, 37]` 与 135 条依赖分批失效全部归零；临时镜像与容器清理零残留。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（161 模块）、`cargo test --locked --offline`（16/16）与 `cargo check --locked --offline --features custom-protocol` 全部通过。
  - **未执行**：需要 root + systemd slice 配置 iptables 的 `scripts.p1.check_preview_containers` 未在非 root WSL 实跑（已通过语法检查）；未在 Windows 原生 Tauri 窗口执行人工走查；Phase 3～5 改造待后续推进。
- **进行中与阻塞**　无。
- **下一步**　核对工作区改动并按需提交，随后进入 Phase 3（底座三：通用发布校验、Compose 编译与远端部署）。

## 2026-12-24 通用开发改造 Phase 1：通用接入、开发环境与容器构建引擎

- **已完成**　按[通用开发改造执行计划](docs/implementation/universal-development-refactor-plan.md)完成 Phase 1（Step 1.1～1.5）与端到端实测验收：
  - **Step 1.1 通用项目描述符**：重写 [project_descriptor.py](packages/contracts/p1/project_descriptor.py) 为 `p2-project-descriptor-r2`（支持任意服务名、`build`/`image`、多端口、HTTP/TCP/Exec/none 探活、通用 `dev_environment`、`acceptance` 含 `protected_paths`、独立 `migrations`），取消 `database.mode` 与语言/工具白名单；在 [deployment_inventory.py](modules/projects/deployment_inventory.py) 与 [deployment.py](modules/agent_runtime/deployment.py) 接入无配置仓库的自动探测草稿建议并注入 AI 部署分析，修复 `safe_deployment_text` 误杀 `"secrets": []`。
  - **Step 1.2 通用源码接入、工作区与 Glob 可写范围**：支持 `git_url`（HTTPS/SSH 加密凭据隔离存储于 `project_git_credentials`/`project_git_credential_payloads`）、`empty_repo`、`git_fetch` 增量更新、任意目标分支与 `source_prefix`；修复多次 `git_fetch` 后多处 `.one_or_none()` 崩溃及 `producer_id` 不匹配，对已有工作区/合入在途时切换分支返回 `409`；放宽 [git_objects.py](modules/workspaces/git_objects.py) `.gitattributes`、20000 文件 / 256 MiB 上限并保留仓内安全软链与 submodule 指针；全面切换到 `writable_globs` + `protected_globs`（含 `acceptance.protected_paths` 合并、接管编辑与宽 glob 转移），同步 [types.ts](apps/desktop/src/types.ts) 和 [SourceImportSelector.tsx](apps/desktop/src/components/SourceImportSelector.tsx)。
  - **Step 1.3 通用 Agent 运行时与多模型协议**：协调员工具协议升为 `named-coordinator-r2`，配齐 `code.list_files`/`code.read_file`/`code.search`/`code.repo_map` 并加入中断续跑白名单；[context.py](modules/agent_runtime/context.py) 与 [source_context.py](modules/agent_runtime/source_context.py) 按项目描述符动态拼装提示词，解决超过 64 文件仓库漏读配置问题，放行本地开发连接串并收紧 `*secret*.json` 识别；[repo_map.py](modules/agent_runtime/repo_map.py) 补齐 Go/Rust/Java/Kotlin/C/C# 符号提取；新增原生 [anthropic_model.py](modules/agent_runtime/anthropic_model.py) 支持 `anthropic_messages` 协议（修复免密模式不发 `x-api-key`）；更新 [WorkPlanPanel.tsx](apps/desktop/src/components/WorkPlanPanel.tsx) 和 [DeploymentAnalysisPanel.tsx](apps/desktop/src/components/DeploymentAnalysisPanel.tsx)。
  - **Step 1.4 通用开发环境与沙箱执行器**：数据库与契约改用 `compose-dev-r1` / `container-dev-r1`，修复 [development_tables.py](modules/workspaces/development_tables.py) 6 个可空 `JSONB` 列缺 `none_as_null=True` 导致写 `NULL` 违反约束的问题；[workspace_development_inputs.py](services/dev-runner/workspace_development_inputs.py) 与 [workspace_development_docker.py](services/dev-runner/workspace_development_docker.py) 按项目声明起多容器开发栈、修复子目录锁文件/Dockerfile 路径解析、Docker 29 `local` 日志驱动 `compress=false`、缺失 `docker0` 回退 `--network=host` 及工作区容器 `/tmp` 允许 `exec`；沙箱按 `service` 分发至目标容器执行并打通 `allowed_executables` 校验；新增 `GET .../development-environments` 并在 [WorkspaceControlDrawer.tsx](apps/desktop/src/components/WorkspaceControlDrawer.tsx) 自动回填。
  - **Step 1.5 通用容器构建引擎与旧模板退役**：新建 [oci_image_io.py](services/dev-runner/oci_image_io.py)，重写 [buildkit_container.py](services/dev-runner/buildkit_container.py)、[engineering_definition.py](services/dev-runner/engineering_definition.py)、[engineering_build_observation.py](services/dev-runner/engineering_build_observation.py)、[engineering_build_runner.py](services/dev-runner/engineering_build_runner.py) 与 [runner_build.py](services/dev-runner/runner_build.py)，彻底改用 `docker buildx build`（支持任意 1～16 服务、`build:` 与第三方 `image:`、`online_cached`/`strict_offline`、`linux/amd64`/`linux/arm64`、按 `operation_id` 并行构建与日志按真实服务名落盘），删掉 17 个旧模板/伴生文件与 `packages/contracts/p1/npm_cache.py`；同步放行 [compose_compiler.py](modules/delivery/compose_compiler.py) 构建前第三方镜像干跑校验、补齐制品平台校验、[target_build.py](modules/delivery/target_build.py)/[engineering_remote_build.py](services/hub-worker/engineering_remote_build.py) 目标节点接线，并重生成三份 OpenAPI 快照与 [agent-contract.generated.ts](apps/desktop/src/agent-contract.generated.ts)。
- **验证结果**：
  - **全仓语法、导入与 CI 静检（WSL）**：573 个生产 Python 模块导入 0 错误、18 个已删模块残留引用 0 条；`uv lock --check --offline`（根工程与示例后端）、UTF-8/禁用路径/格式检查、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 171 路径 / 194 操作 / 416 模型，Remote 16，Runner 13）、`scripts.p1.check_database`（99 表 + api/worker 隔离）、`scripts.p1.check_workspace_git`（40 用例）、`scripts.p1.check_artifact_content`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_deployment_materials`、`scripts.p1.check_deployment_analysis`、`scripts.p1.check_project_writable_paths`、`scripts.p1.check_sync`、`scripts.static_site.check_inputs`、`scripts.multi_service.check_inputs`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b`、`scripts.p1.check_secrets_stage_c` 全部通过。
  - **Phase 1 全新通用项目端到端实测（WSL，真实 PG + DBOS + Git + Docker 29.1.3 + Buildx 0.30.1）**：新建并运行 [check_phase1_universal.py](scripts/p1/check_phase1_universal.py)（总耗时 123.45s，退出码 0），基于全新四服务多语言项目（Go API `server/` + Node/Web `web/` + Redis 7.4 `cache` + PostgreSQL 18 `db`，带多阶段 Dockerfile、`.dockerignore`、`ARG` 与受保护 `acceptance/`）跑通全部 6 阶段：无配置仓库导入自动探测 → AI 部署分析生成 `cloudhelm.project.json` 与 2 轮 `git_fetch` → `writable_globs` 建任务 → 4 服务开发容器启动与分容器 `go test`/`go vet`/`node test`/`node lint` 及 `allowed_executables` 沙箱拦截 → `AnthropicMessagesModel` 免密无头开发 Run（Go/JS `repo_map` + 受保护路径拦截 + 改代码冻结候选）→ 4 服务全部构建/导出为 OCI 归档并加载核验与按服务名读日志 → 双项目并发 Buildx 构建（重叠 1.40s 无互斥阻塞）；临时容器/网络/镜像/目录全部清理零残留。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（161 模块）、`cargo test --locked --offline`（13/13）与 `cargo check --locked --offline --features custom-protocol` 全部通过。
  - **未执行**：尚未跑 Windows 原生 Tauri 窗口人工走查与独立远端机实机；依赖旧 `reference-tasks` 路由的 P4/P5/P6 历史脚本将在 Phase 2～5 按通用协议替换。
- **进行中与阻塞**　无。
- **下一步**　核对 `git status` 并按需提交，随后进入 Phase 2（底座二：通用验收、预览环境与合并队列）。

## 2026-12-23 通用开发改造 Phase 0：修 7 个必炸 Bug + 清理旧兼容代码

- **已完成**　按[通用开发改造执行计划](docs/implementation/universal-development-refactor-plan.md)完成 Phase 0（Step 0.1～0.3）：
  - **Step 0.1 修复 7 个必炸 Bug**：
    1. [services/remote-agent/release_validation.py](services/remote-agent/release_validation.py) `_LocalBackend._artifacts` 补齐 `*, grant_id=None`，`_WorkArea.step()` 改为返回含 `digest` 键的字典，并删除 [services/remote-agent/backend.py](services/remote-agent/backend.py) 中的 `isinstance(intent, str)` 补丁。
    2. [modules/workspaces/operations.py](modules/workspaces/operations.py) 与 [modules/agent_runtime/work_item_capabilities.py](modules/agent_runtime/work_item_capabilities.py) 查询 `project_source_imports` 补加 `failure_code.is_(None)`，修复失败重试后 `MultipleResultsFound` 崩溃。
    3. [modules/workspaces/file_journal.py](modules/workspaces/file_journal.py) 与 [modules/workspaces/file_operations.py](modules/workspaces/file_operations.py) 将写操作日志按工作区目录隔离并新增 `prune_confirmed` 自动清理早于当前版本的已确认记录，解除全平台 256 次写操作永久锁死。
    4. [packages/contracts/p1/remote_delivery.py](packages/contracts/p1/remote_delivery.py) 将 `RemoteObservationRequest.evidence` `max_length` 从 `3` 提到 `16`。
    5. [services/remote-agent/recovery.py](services/remote-agent/recovery.py) `_live()` 改为按部署计划逐项比对卷/只读配置挂载、命令、用户与资源限额，去掉 `or actual["Mounts"]` 一刀切拦截。
    6. [modules/agent_runtime/operations.py](modules/agent_runtime/operations.py) `_INTERRUPTED_READ_OR_CHECK_ACTIONS` 补入 `web.*`、`deployment.*`、`incident.*`，修复这些工具中断后续跑卡死。
    7. [services/remote-agent/resources.py](services/remote-agent/resources.py) 移除无用 `closeout_*` 参数并新增 `Resources.from_config()`，同步改造 `__main__.py`、`closeout.py`、`emergency.py`、`archive_worker.py` 与 `scripts/p4_restore_compare.py`。
  - **Step 0.2 清理数据库、契约、Remote Agent 与前端旧版死代码**：
    - 删除 `model_config_revisions.key_file_path` 列与 `key_file` 约束；Remote Agent SQLite 账本改为直接建终态表与索引，删除 `closeout_ledger.upgrade()` 和 `user_version == 0` 兼容分支；删除旧 `"maintenance"` 文件锁检查、`--check-executor-generation` 空参数（同步调整 [ssh_executor_switch.py](modules/delivery/ssh_executor_switch.py)）、`_LOOPBACK` 私有常量、`legacy_completion_report_missing`、`hmr` 上游残留、`probe_devmarker`/`probe_notes`/`/devmarker`、`LOCK_COMMENT_VARIANT`、旧 `intent.json` 兼容分支、`parse_compose_source`/`compile_deployment_plan` 零引用别名、Compose 双占位符 `__CH_PARAMETER:`/`__CH_SECRET_REF:`、顶层不分 `env/file` 的 `available_secret_refs` 以及前端旧字段与双 Release 数据源兜底（[ObjectDetailViews.tsx](apps/desktop/src/components/ObjectDetailViews.tsx)、[CreatePlanModal.tsx](apps/desktop/src/components/CreatePlanModal.tsx)、[DeployHubPanel.tsx](apps/desktop/src/DeployHubPanel.tsx)、[DrawerContents.tsx](apps/desktop/src/components/DrawerContents.tsx)、[MissingConfigForm.tsx](apps/desktop/src/components/MissingConfigForm.tsx)）。
  - **Step 0.3 彻底删除早期便签/演示双轨与静默兜底**：
    - 抽离通用 Git 底层与只读安全文件读取至 [modules/workspaces/git_store.py](modules/workspaces/git_store.py)。
    - 直接删除 12 个旧兼容与演示硬编码文件：`packages/contracts/p1/reference_build_scope.py`、`packages/contracts/p1/reference_requests.py`、`packages/contracts/p2/workspace_checks.py`、`modules/agent_runtime/workspace_checks.py`、`services/dev-runner/workspace_checks.py`、`modules/workspaces/reference_seed.py`、`modules/workspaces/source_import.py`、`modules/projects/reference_assets.py`、`modules/collaboration/reference_inputs.py`、`modules/integration/notes_acceptance.py`、`modules/integration/reference_report_words.py`、`apps/desktop/src/lib/noteRequirements.ts`。
    - 移除 `/api/projects/{project_id}/source-imports`（POST）、`/api/projects/{project_id}/reference-tasks`（POST）旧路由与 `project_source_imports` 旧 P0 约束分支；移除 `REFERENCE_NOTES_DESCRIPTOR`、`_BUILTIN_NOTES_COMPOSE`、`workspace.check`、旧直出候选双轨、`REFERENCE_CHAIN`/`REFERENCE_MIGRATION_FILES`/`read_notes_title_revision`、`reference_schema` 便签表特判、`cloudhelm.site` 旧标签、`p4-drill-` 控制面硬编码；将 `ResourcePolicyMetadata` 改为显式 `task_mode` + `writable_paths`；统一 `containers.py` 按不可变摘要引用镜像；同步清理桌面端 [SourceImportSelector.tsx](apps/desktop/src/components/SourceImportSelector.tsx)、[CreateTaskModal.tsx](apps/desktop/src/CreateTaskModal.tsx)、[RequirementRevision.tsx](apps/desktop/src/components/RequirementRevision.tsx)、[WorkPlanPanel.tsx](apps/desktop/src/components/WorkPlanPanel.tsx)、[DeploymentFields.tsx](apps/desktop/src/components/DeploymentFields.tsx)、[incidents.ts](apps/desktop/src/lib/incidents.ts)、[status.ts](apps/desktop/src/lib/status.ts) 及日常检查脚本。
- **验证结果**：
  - **全仓生产模块扫描（WSL）**：601 个生产 Python 模块 AST 语法与 import 扫描，0 个真实错误（仅 `database/migrations/env.py` 依赖 Alembic CLI 运行时）。
  - **7 个 Bug 修复专项实测（WSL）**：7/7 通过，其中 Bug 3 实测单工作区连续 270 次文件写入（超过原 256 上限）全部成功。
  - **WSL 自动化检查**：`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 167 路径 / 189 操作 / 410 模型，Remote 16，Runner 13）、`scripts.p1.check_workspace_git`（22 用例）、`scripts.p1.check_artifact_content`、`scripts.p1.check_database`（97 表）、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_deployment_analysis`、`scripts.p1.check_project_writable_paths`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b`、`scripts.p1.check_secrets_stage_c`、`scripts.p1.check_sync` 全部通过。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `apps/desktop` `npm.cmd run build`（`tsc --noEmit && vite build`，161 模块）全部通过。
  - **未执行**：依赖旧内置便签参考仓库的 P4/P5/P6 旧演练脚本（待 Phase 1～4 按通用协议重构后替换为 Phase 5 通用验收矩阵）；未跑 Windows Tauri 原生窗口和独立远端机实机。
- **进行中与阻塞**　无。
- **下一步**　进入 Phase 1（底座一：重写通用 `cloudhelm.project.json`、通用 Git 接入与 glob 可写范围、通用开发容器/沙箱、通用 Dockerfile/Compose 构建引擎）。

## 2026-12-23 接口同步、全量核对与文档更新（阶段 D）

- **已完成**　按[实施步骤](docs/implementation/agent-web-secrets-preview-plan.md#阶段-d接口同步全量核对与文档更新)完成全量静态检查、回归修复、原生桌面端和远端节点补测，以及文档对齐：
  - **修复纯 API 健康探测与回归脚本**：
    - 修复 [loopback.py](services/remote-agent/loopback.py) 的 `FrontendLoopback.verify` 在检查纯 API 入口时仍固定请求根路径 `/` 并要求 `text/html` 导致 30 秒健康窗失败的问题，改为按计划声明的 `http_probes`（优先 `/` 否则取入口服务的首个探针，常态观测未传 `probes` 时自动回读计划）执行回环探测，并在 [check_secrets_stage_c.py](scripts/p1/check_secrets_stage_c.py) 补充对应回归用例。
    - 同步修复全量回归中发现的 3 处旧测试脚本：[check_migration.py](scripts/multi_service/check_migration.py) 补齐 `application_identity`；[p4_restore_compare_check.py](scripts/p4_restore_compare_check.py) 改为通过 Hub 托管密钥接口登记测试凭据并传 `application_identity`；[p6_autopilot_completion_check.py](scripts/p6_autopilot_completion_check.py) 修正 `FastDevRouter` 在单人全量可写路径下按任务分配独立文件（解决 `p6_autopilot_resume_check` 合并冲突），并等待完成态后置任务结算。
  - **补齐全部文档与手册对齐**：修正 [04-release-deployment.md](docs/design/04-release-deployment.md) §9.5 编号重复和 [p1-delivery.md](docs/development/p1-delivery.md) 接口表格断行；清理 [p1-remote-agent.md](docs/development/p1-remote-agent.md) 中已废弃的 `site_port`、`application_secrets` 和 `remote.json` `secret_files` 示例并补充 `POST /remote/v1/operations/{operation_id}/bundle-inputs`；更新 [p1-desktop.md](docs/development/p1-desktop.md) 的通用 SSH 引导、项目联网开关、环境「密钥与配置文件」标签及多类型预览/产物核验说明；更新 [p5-ghcr.md](docs/development/p5-ghcr.md)、[contracts/p1/README.md](packages/contracts/p1/README.md)、[checks.md](docs/development/checks.md) 与[支持矩阵](docs/acceptance/support-matrix.md)（升至 r40）。
- **验证结果**：
  - **WSL Ubuntu 24.04 CI 与全量回归**：仓库结构/UTF-8/禁用文件检查、`uv lock --check --offline`（根工程与示例后端）、Python AST 语法 + P0 Schema + 示例 OpenAPI 一致性，以及 `scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 168 路径 / 191 操作 / 412 模型，Remote 16，Runner 13）、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_database`（97 表 + 双角色权限）、`scripts.p1.check_sync`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b`、`scripts.p1.check_secrets_stage_c`（含 `loopback_api_health_probe`）、`scripts.p1.check_deployment_materials`、`scripts.p1.check_deployment_analysis`、`scripts.p1.check_project_writable_paths`、`scripts.static_site.check_inputs`、`scripts.multi_service.check_inputs`、`scripts.multi_service.check_migration`、`scripts.p4_archive_check`、`scripts.p4_observation_check`、`scripts.p4_emergency_actions_check`、`scripts.p4_restore_compare_check`、`scripts.p5_ghcr_node_check`、`scripts.p6_autopilot_check`、`scripts.p6_autopilot_release_check`、`scripts.p6_autopilot_operations_check`、`scripts.p6_autopilot_resume_check`、`scripts.p6_autopilot_completion_check` 全部通过。
  - **Windows Desktop 构建与原生 Tauri 窗口实测**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`、`cargo test --locked --offline`（12 项）、`cargo build --locked --offline --features custom-protocol` 全部通过。连接真实 WSL 临时 L3 实例 `staged-live`（含运行中 SearXNG），在原生 Tauri WebView2 窗口中完成：① 项目设置开启 Agent 联网并保存允许域名，重新读取验证落库；② 环境「密钥与配置文件」标签录入 `OPENAI_API_KEY`（页面不出现明文）、通过文件选择器上传 `tls.pem` 和 `app_config.json`；③ 生成部署计划并通过全部 6 项预检后在原生窗口点击「批准部署」→「确认批准」，零页面报错。
  - **独立 Debian 13 节点（`10.8.0.88`）完整 30 秒健康窗与离线重启**：修复 `loopback.py` 后，经真实 SSH 引导安装 `staged-remote-2`（验证 `remote.json` 无 `secret_files`、SSH 隧道为 `permitopen="127.0.0.1:*"`），执行非便签 Python API 部署；`artifact_prepare`、`runtime_input_check`、`service_update`、`health_verify`（完整 30 秒窗口）全部 `succeeded`；通过目标机回环 `http://127.0.0.1:58480/health` 核对 `OPENAI_API_KEY`、`tls.pem`（`0o400`）、`app_config.json`（`0o444`）、内联 `policy.txt`（`0o444`）4 项 SHA-256 精确一致且只读写入被拒；停掉 WSL Hub 断开连接后重启目标机容器，`/health` 仍保持一致。结束后已清除 `staged-remote-2`、临时 `uv.toml`、WSL `staged-live` 与 Windows 临时文件，核实 `10.8.0.88` 原有 `b4-notes-7c17f7ae` 及 L3 Runner 保持运行未受影响。
  - **未执行**：未跑公网 TLS、整机重启与真实付费模型长程任务。
- **进行中与阻塞**　无。
- **下一步**　核对 `git status` / `git diff`，按需在 `dev` 分支提交并推送。

## 2026-12-23 部署密钥、机密文件与外部配置（阶段 C）

- **已完成**　按[实施步骤](docs/implementation/agent-web-secrets-preview-plan.md#阶段-c部署密钥机密文件与外部配置)完成 C1～C6 全部改动与实机联调：
  - **C1 统一 Compose、构建与发布模型**：[compose_contracts.py](packages/contracts/p1/compose_contracts.py)、[compose.py](modules/delivery/compose.py) 和 [compose_compiler.py](modules/delivery/compose_compiler.py) 删掉 `compose-r1` 双轨切换，`ComposeSecretSlot` 要求必填 `kind: "env" | "file"` 并支持 `mode`（`0400`/`0440`），新增 `ComposeEnvConfigFileSlot`、`EnvironmentConfigFileRef` 及 `ComposeDeploymentPlan` 的 `secret_file_mounts` / `config_file_mounts`；[build_requests.py](packages/contracts/p1/build_requests.py)、[delivery_records.py](packages/contracts/p1/delivery_records.py)、[release_recipe.py](modules/delivery/release_recipe.py)、[engineering_definition.py](services/dev-runner/engineering_definition.py)、[site_build_inputs.py](services/dev-runner/site_build_inputs.py) 和 [node_build_inputs.py](services/dev-runner/node_build_inputs.py) 收口为单一变体 `compose-archive-linux-amd64-r1` 和构建定义 `p1-build-definition-r5`，删掉 `archive_runtime()` 和旧三变体映射；[compose_delivery.py](modules/delivery/compose_delivery.py)、[deployment_requirements.py](modules/delivery/deployment_requirements.py) 和 [deployment_planning.py](modules/delivery/deployment_planning.py) 删掉 `_check_notes` 与便签硬编码，改为按声明动态生成启停顺序、数据库身份和健康探测；同步更新 [examples/renamed-notes/compose.yaml](examples/renamed-notes/compose.yaml)、[project_descriptor.py](packages/contracts/p1/project_descriptor.py)、[sampling.py](modules/operations/sampling.py) 和 [repair_live.py](modules/operations/repair_live.py)。
  - **C2 Remote Agent 只读挂载与清理旧本地密钥**：[containers.py](services/remote-agent/containers.py) 新增 `_materialize_readonly_files`，把内联 `configs`、环境配置文件和机密文件按 SHA-256 核对并以 `0400`/`0440`/`0444` 原子落盘只读挂载进容器，写入 `cloudhelm.mounted_config_digest` 标签供 [observations.py](services/remote-agent/observations.py) 核对；删掉 `database_service` 兜底、强加 `backend` 别名、`psql` 硬编码用户/库名和 [migration.py](services/remote-agent/migration.py) 的固定应用角色；删掉 `remote.json` 的 `secret_files`、[delivery_records.py](packages/contracts/p1/delivery_records.py) 的 `TargetObservation.available_secret_refs` 以及 [remote_bootstrap.py](packages/contracts/p1/remote_bootstrap.py)、[ssh_bootstrap.py](modules/delivery/ssh_bootstrap.py) 和 [RemoteSshBootstrapModal.tsx](apps/desktop/src/components/RemoteSshBootstrapModal.tsx) 中的 `REFERENCE_DATABASE_REFS`、`application_secrets`、`site_port`；修复 [loopback.py](services/remote-agent/loopback.py) 对自定义健康路径（如 `/health`）报 `KeyError` 的问题。
  - **C3 通用加密模块与数据库表**：新建 [secret_box.py](modules/secret_box.py) 抽出 HKDF + HMAC-CTR + AAD 原语，[model_secrets.py](modules/agent_runtime/model_secrets.py) 直接复用；新建 [secret_tables.py](modules/delivery/secret_tables.py) 并更新 [hub_baseline.sql](database/migrations/hub_baseline.sql)、[models.py](database/models.py) 和 [permissions.py](database/permissions.py)，新增 `environment_secrets`、`environment_secret_payloads` 和 `environment_config_files` 三张表，`cloudhelm_api` 禁止读取密文表、`cloudhelm_worker` 只在步级许可有效时读取；[stack_runtime_io.py](scripts/stack_runtime_io.py)、[cloudhelm_stack.py](scripts/cloudhelm_stack.py) 和 [.env.example](.env.example) 自动生成并隔离分发 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE`。
  - **C4 Hub 密钥与配置文件接口**：新建 [environment_secrets.py](packages/contracts/p1/environment_secrets.py) 和 [environment_secrets.py](modules/delivery/environment_secrets.py)，在 [routes_delivery.py](services/hub-api/routes_delivery.py) 新增环境密钥新增/列表/撤销和配置文件上传/列表 5 个接口（在 [requests.py](services/hub-api/requests.py) 与 [middleware.py](services/hub-api/middleware.py) 放开 512 KiB / 128 KiB 请求体上限）；更新 [environment_commands.py](modules/delivery/environment_commands.py)、[deployment_prepare.py](modules/delivery/deployment_prepare.py)、[deployment_control.py](modules/delivery/deployment_control.py)、[deployment_readiness.py](modules/delivery/deployment_readiness.py)、[remote_permits.py](modules/delivery/remote_permits.py)、[restart.py](modules/operations/restart.py) 和 [inbox_queries.py](modules/sync/inbox_queries.py) 全部切到 Hub 托管来源，把 `secret_digests` 和 `config_files` 不可变写入部署计划。
  - **C5 远端许可拉取与脚本同步**：在 [remote_delivery.py](packages/contracts/p1/remote_delivery.py)、[remote_http.py](modules/delivery/remote_http.py) 和 [remote_application.py](modules/delivery/remote_application.py) 新增 `POST /remote/v1/operations/{operation_id}/bundle-inputs`（512 KiB 响应上限，校验有效步级许可）；[channel.py](services/remote-agent/channel.py) 和 [backend.py](services/remote-agent/backend.py) 在 `artifact_prepare`/`runtime_input_check` 阶段按需拉取、校验 SHA-256 并以 `0400` 原子落盘到节点私有目录，断网重启直接复用本地落盘版本；同步更新 P4/P5/P6 及多服务测试脚本，新建 [check_secrets_stage_c.py](scripts/p1/check_secrets_stage_c.py)。
  - **C6 桌面端管理界面与类型同步**：新建 [EnvironmentSecretsPanel.tsx](apps/desktop/src/components/EnvironmentSecretsPanel.tsx) 挂载至 [EnvironmentDeployCard.tsx](apps/desktop/src/components/EnvironmentDeployCard.tsx) 的「密钥与配置文件」标签；改造 [DeliveryConfigFields.tsx](apps/desktop/src/components/DeliveryConfigFields.tsx)、[CreateDeliveryModal.tsx](apps/desktop/src/components/CreateDeliveryModal.tsx) 和 [MissingConfigForm.tsx](apps/desktop/src/components/MissingConfigForm.tsx) 按 `env`/`file` 密钥类型和配置文件槽位列出 Hub 托管版本并提供行内快捷录入/上传；同步 [security.rs](apps/desktop/src-tauri/src/security.rs)、[types.ts](apps/desktop/src/types.ts)、[status.ts](apps/desktop/src/lib/status.ts)、三份 OpenAPI 快照、[agent-contract.generated.ts](apps/desktop/src/agent-contract.generated.ts)、设计文档 D04/D05/索引、[交付手册](docs/development/p1-delivery.md)与[支持矩阵](docs/acceptance/support-matrix.md)。
- **验证结果**：
  - **WSL Ubuntu 24.04 自动化检查**：`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 168 路径 / 191 操作 / 412 模型，Remote 16，Runner 13）、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_database`（97 表 + `cloudhelm_api` 拒绝 `SELECT environment_secret_payloads`）、`scripts.static_site.check_inputs`、`scripts.multi_service.check_inputs`、`scripts.p4_archive_check`、`scripts.p4_observation_check`、`scripts.p4_emergency_actions_check`、`scripts.p5_ghcr_node_check`、`scripts.p6_autopilot_release_check`、`scripts.p6_autopilot_operations_check`、`scripts.p6_autopilot_check`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b` 及 `scripts.p1.check_secrets_stage_c`（覆盖 C1～C5 含真实 Docker 只读挂载 `0400`/`0444` 和断网重启）全部通过。
  - **独立 Debian 13 节点（`10.8.0.88`）实机联调**：用临时实例 `stagec-live`（L3）通过真实 SSH 引导安装 `stagec-remote-1`（验证 `remote.json` 无 `secret_files`、SSH 隧道 `permitopen="127.0.0.1:*"`、无 `available_secret_refs`），发布非便签 Python API OCI 归档，通过 Hub API 录入 `OPENAI_API_KEY`、上传 `tls.pem`（`0400`）和 `app_config`（`0444`）并批准部署；实测目标机 Remote Agent 凭许可拉取并 `0400` 原子落盘、启动容器挂载全部文件且只读写入被拒（`Read-only file system`）、容器内 `/health` 返回全部 4 项 SHA-256 和权限精确一致；停掉 WSL Hub 断开连接后重启目标机容器，`/health` 仍完全一致。联调中发现并修复了 `services/remote-agent/loopback.py` 对自定义健康路径报 `KeyError` 的缺陷。结束后已彻底清理 `stagec-remote-1` 与 `stagec-live`，核实既有 `b4-notes` 服务运行未受影响。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（162 模块）、`cargo test --locked --offline`（12 项）及 `cargo check --locked --offline --features custom-protocol` 全部通过。
  - **未执行**：未在 Windows 原生 Tauri 窗口手点完成文件选择器人工走查；`loopback.py` 修复后未在远端节点重跑一整轮 30 秒健康窗。
- **进行中与阻塞**　无。
- **下一步**　核对工作区改动，按需在 `dev` 分支提交。

## 2026-12-23 Agent 联网工具（阶段 B）

- **已完成**　按[实施步骤](docs/implementation/agent-web-secrets-preview-plan.md#阶段-b给-agent-增加联网工具)完成 B1～B6 全部改造与联调验证：
  - **B1 公共 URL/SSRF 安全模块**：新建 [url_safety.py](modules/tool_gateway/url_safety.py)，实现 `validate_outbound_url`（校验 `http`/`https`、禁内嵌凭据、解析全部 IPv4/IPv6 并拦截回环/私网/链路本地/云元数据/保留段、域名白名单与黑名单）和 `safe_http_get`（禁自动重定向、逐跳重验 `Location`、按校验 IP 固定连接配合原 `Host` 与 HTTPS `sni_hostname` 防 DNS 重绑定、流式字节上限截断），以及 `sanitize_url_for_display`。修复 [model_configs.py](packages/contracts/p2/model_configs.py) 中 `::1` 被 `is_reserved` 误判的问题，并删除 [model_config_probe.py](modules/agent_runtime/model_config_probe.py) 的 `_check_probe_target`，改为复用 `url_safety.py`。
  - **B2 协议定义与升级**：新建 [web_tools.py](packages/contracts/p2/web_tools.py) 定义 `WebSearchRequest`、`WebFetchRequest`、`WebSearchHit`、`WebFetchResult`；在 [tool_protocol.py](packages/contracts/p2/tool_protocol.py) 将开发协议直接从 `"named-r4"` 升级为 `"named-r5"`（不留旧版映射），向 `developer`、`coordinator` 和 `deployment_planner` 注册只读工具 `web.search`（`web_search`）与 `web.fetch`（`web_fetch`）；同步更新 [runtime.py](packages/contracts/p2/runtime.py) 的 `tool_names` 上限与可选联网工具校验，在 [task_facts.py](packages/contracts/p1/task_facts.py) 增加 `WEB_READ_CAPABILITY = "web.read"`，并在 [reference_inputs.py](modules/collaboration/reference_inputs.py) 和 [project_inputs.py](modules/collaboration/project_inputs.py) 按项目开关为新建任务写入 `web.read`（按开关区分策略对象 ID，避免切换后建任务报引用冲突）。
  - **B3 SearXNG 适配与网页提取**：新建 [web_search_providers.py](modules/tool_gateway/web_search_providers.py) 对接本机 SearXNG JSON 接口（校验仅指向回环/内网、拼装 `site:` 过滤、URL 去重、上游指定引擎全部被限流时按实例默认引擎兜底重试、403/5xx/超时返回 `web_search_provider_unavailable`）；新建 [web_tools.py](modules/tool_gateway/web_tools.py) 实现 `WebToolGateway`（短事务复查 `current_run`/超时/项目开关/`web.read`、事务外发请求、标准库 HTML 正文提取、单次 10s/512 KiB/24,000 字符限制、单 Run 10 搜索/15 抓取配额、`safe_context_text` 脱敏与 `untrusted_web_content` 来源标记）。
  - **B4 运行时与时间线接入**：更新 [task_entry.py](modules/agent_runtime/task_entry.py)、[specialist_entry.py](modules/agent_runtime/specialist_entry.py)、[context.py](modules/agent_runtime/context.py)、[admission.py](modules/agent_runtime/admission.py)、[application.py](modules/agent_runtime/application.py)、[development.py](modules/agent_runtime/development.py) 和 [task_run_detail.py](modules/agent_runtime/task_run_detail.py)，按项目开关、任务策略与服务端配置过滤联网工具，支持 `admission.tool` 实时复查中途撤权、`asyncio.to_thread` 非阻塞执行、防重复搜索死循环及时间线脱敏摘要。
  - **B5 编排、空库字段与桌面端开关**：在 [compose.yaml](infra/runtime/compose.yaml) 增加 `profiles: ["web-search"]` 的只读 `searxng` 服务（锁定 `docker.io/searxng/searxng:2026.12.22-3d7dbb6a3@sha256:56b2e6d3c3d1ba7dc91d85404a84fadf9138e7ccb88bdd55571f2840390354e6`、仅监听 `127.0.0.1:18080`），新建 [settings.yml](infra/runtime/searxng/settings.yml)，更新 [.env.example](.env.example)、[stack_runtime_io.py](scripts/stack_runtime_io.py)（自动生成私有 `searxng_secret`）与 [cloudhelm_stack.py](scripts/cloudhelm_stack.py)；在 [hub_baseline.sql](database/migrations/hub_baseline.sql)、[tables.py](modules/projects/tables.py)、[permissions.py](database/permissions.py)、[projects.py](packages/contracts/p1/projects.py)、[queries.py](modules/projects/queries.py) 和 [commands.py](modules/projects/commands.py) 新增 `web_access_enabled` 与 `web_allowed_domains`；更新桌面端 [ProjectSettingsPanel.tsx](apps/desktop/src/ProjectSettingsPanel.tsx)、[types.ts](apps/desktop/src/types.ts)、[status.ts](apps/desktop/src/lib/status.ts)、[hub-openapi.json](packages/contracts/p1/hub-openapi.json) 与 [agent-contract.generated.ts](apps/desktop/src/agent-contract.generated.ts)；同步设计文档 D01/D05/索引到 `v4.12.2`，更新 [p2-runtime.md](docs/development/p2-runtime.md)、[p1-hub.md](docs/development/p1-hub.md) 和 [支持矩阵](docs/acceptance/support-matrix.md)。
- **验证结果**：
  - **WSL Ubuntu 24.04 自动化与离线端到端**：`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 165 路径 / 186 操作 / 401 模型，Remote 15，Runner 13）、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_database`（94 表 + 双角色权限）、`scripts.p6_autopilot_check` 以及新增的 [check_web_tools_stage_b.py](scripts/p1/check_web_tools_stage_b.py)（覆盖 B1～B6.1 全部用例：12 组 SSRF 拦截、302 跳内网、截断、白名单/黑名单、`named-r5`、SearXNG 适配、HTML 提取、关闭联网隐藏工具、开启联网完整 `web_search` → `web_fetch` → 改代码 → 提交候选流程、时间线脱敏、配额超限、运行中途撤权、取消中断及防死循环）全部通过。
  - **WSL 真实容器与公网联调（B5/B6.2）**：在临时实例 `stageb-live` 以 `CLOUDHELM_SEARXNG_ENABLED=1` 执行 `bash scripts/cloudhelm.sh up` 成功拉起 PostgreSQL、SearXNG（健康运行且仅监听 `127.0.0.1:18080`）、Hub Worker 和 Hub API；实测真实 HTTP API 开关读写与非法域名 422 校验；经真实 `AgentRuntimeApplication` 调用本机 SearXNG 搜索 `fastapi`（返回 3 条结果）、拦截 `web_fetch("http://127.0.0.1:18080/search?format=json&q=test")`（`url_private_network_forbidden`）、真实 HTTPS 抓取 `https://fastapi.tiangolo.com/ja/`（HTTP 200，DNS pinning + SNI 握手成功）并完成代码修改与候选提交；实测 `Internal: True` 开发容器访问公网与 `127.0.0.1:18080` 全部报 `URLError`；测试结束后已执行 `down --stop-db` 并清除临时容器、卷与 `/tmp/cloudhelm-stageb-live`。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（161 模块）、`cargo test --locked --offline`（12 项）及 `cargo check --locked --offline --features custom-protocol` 全部通过。
  - **未执行**：未调用真实付费大模型做长程任务联调，未在 Windows 原生 Tauri 窗口内手点项目设置页做人工走查。
- **进行中与阻塞**　无。
- **下一步**　按实施步骤进入阶段 C（部署密钥、机密文件与外部配置）。

## 2026-12-23 多类型项目预览与人工测试解耦（阶段 A）

- **已完成**　按[实施步骤](docs/implementation/agent-web-secrets-preview-plan.md#阶段-a多类型项目预览与人工测试解耦)完成 A1～A6 全部改造，删掉便签硬编码、旧兜底拓扑和默认端口猜测：
  - **A1 统一 `preview` 声明**：在 [project_descriptor.py](packages/contracts/p1/project_descriptor.py) 和 [build_requests.py](packages/contracts/p1/build_requests.py) 中把 `preview` 设为统一的 `ProjectPreviewConfig` 字段（默认 `mode="none"`），为 `REFERENCE_NOTES_DESCRIPTOR` 及 `examples/static-site`、`examples/node-pair`、`examples/renamed-notes` 全部写明 `preview`，同步 [engineering_definition.py](services/dev-runner/engineering_definition.py)、[site_build_inputs.py](services/dev-runner/site_build_inputs.py) 和 [node_build_inputs.py](services/dev-runner/node_build_inputs.py)。
  - **A2 放开预览模型与代理**：[previews.py](packages/contracts/p2/previews.py) 和 [preview_environments.py](packages/contracts/p2/preview_environments.py) 去掉固定服务名/端口限制以及 `preview_mode`/`entry_service` 默认值；[preview_proxy.py](services/hub-api/preview_proxy.py) 按 `entry_service` 转发，`api_http` 访问 `/` 时有 `docs_path` 则 302 跳转，否则由 [preview_page.py](services/hub-api/preview_page.py) 返回接口说明页。
  - **A3 参数驱动预览网络**：[preview_network.py](services/dev-runner/preview_network.py) 删除 `_DEVELOPMENT_FALLBACK_TOPOLOGY` 和 `roles=None` 推断逻辑，`decode_topology` 强制要求 `cloudhelm.preview-topology` 标签，[workspace_development_docker.py](services/dev-runner/workspace_development_docker.py) 和 [candidate_preview_docker.py](services/dev-runner/candidate_preview_docker.py) 创建网络时统一写入拓扑标签。
  - **A4 统一候选预览启动**：[preview_profiles.py](modules/workspaces/preview_profiles.py) 删掉 `PROFILE = "notes-fixed-candidate-preview-r1"`、`CONFIG` 和 `is_legacy_notes` 分支，统一按 `definition.preview`、`output_roles`、`database_mode` 解析；[candidate_preview.py](services/dev-runner/candidate_preview.py) 和 [candidate_preview_docker.py](services/dev-runner/candidate_preview_docker.py) 删掉 `NOTES_ROLES` 与双轨启动，改为单一按 Compose 服务、依赖顺序和预览参数启动与探活，同步 [candidate_verification.py](services/dev-runner/candidate_verification.py)、[preview_environments.py](modules/workspaces/preview_environments.py)、[routes_previews.py](services/hub-api/routes_previews.py) 和 [engineering_previews.py](services/hub-worker/engineering_previews.py)。
  - **A5 修复人工测试死锁**：[human_tests.py](packages/contracts/p2/human_tests.py) 把 `verification_mode` 和 `verification_report_ref` 设为必填；[human_tests.py](modules/integration/human_tests.py) 在 `preview.mode == "none"` 时自动走 `artifact_review` 直接进入 `awaiting_human`，预览受阻时按 `skip_allowed` 决定报错或允许跳过；[project_inputs.py](modules/collaboration/project_inputs.py) 支持传入 `skip_allowed`；[human_test_conclusions.py](modules/integration/human_test_conclusions.py) 和 [human_facts.py](modules/collaboration/human_facts.py) 按 `verification_mode` 分别校验在线预览环境和产物/报告引用并生成完成报告。
  - **A6 桌面端适配**：更新 [CreateTaskModal.tsx](apps/desktop/src/CreateTaskModal.tsx)、[HumanTestPanel.tsx](apps/desktop/src/HumanTestPanel.tsx)、[HumanTestRound.tsx](apps/desktop/src/HumanTestRound.tsx)、[ArtifactReviewCard.tsx](apps/desktop/src/components/ArtifactReviewCard.tsx)、[StandalonePreviewCard.tsx](apps/desktop/src/components/StandalonePreviewCard.tsx)、[StandalonePreviewStartForm.tsx](apps/desktop/src/components/StandalonePreviewStartForm.tsx)、[lib/preview.ts](apps/desktop/src/lib/preview.ts) 和 [types.ts](apps/desktop/src/types.ts)，去掉缺失字段的旧默认回退；同步三份 OpenAPI 快照、设计文档 D01/D03/D05、[预览手册](docs/development/p2-previews.md) 与[支持矩阵](docs/acceptance/support-matrix.md)。
- **验证结果**：
  - **WSL Ubuntu 24.04**：`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 165 路径 / 186 操作 / 401 模型，Remote 15，Runner 13）、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content`、`scripts.p1.check_deployment_requirements`、`scripts.static_site.check_inputs`、`scripts.multi_service.check_inputs`、`scripts.p4_emergency_actions_check`、`scripts.p1.check_database`（94 表 + 双角色权限）、`scripts.p6_autopilot_check`、`scripts.p1.check_preview_stage_a`（A1～A5 含真实 PostgreSQL/DBOS/Git 产物核验通过与完成报告）全部通过。
  - **WSL 临时 systemd 容器联验**：`scripts.p1.check_preview_containers` 通过，覆盖 `static-site`（`site:8080`）、`node-pair`（`web:8080`，确认宿主机直连内部 `api:3000` 被 iptables 拦截）和 `fastapi`（`catalog:8765`，`/` 302 跳转 `/docs`、`/openapi.json` 和 `/health` 200）。
  - **Windows Desktop**：`node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；`npm.cmd --prefix apps/desktop run build`（161 模块）通过；`cargo test --locked --offline` 12 项全过；在 Windows 原生 Tauri WebView2 窗口验证 `web_http`、`api_http` 和 `none` 三种模式渲染与交互全部通过，零页面报错。
  - **未执行**：未测公网域名和正式 TLS 证书，未运行独立人工走查。
- **进行中与阻塞**　无。
- **下一步**　按实施步骤进入阶段 B（Agent 联网工具）或阶段 C（部署密钥、机密文件与外部配置）。

## 2026-12-23 桌面端冗余文案与防御式说明清理

- **已完成**　在桌面端一～三阶段整改基础上，对 `apps/desktop/src/` 开展全量文案复审与清理，共修改 56 个源码文件，去掉过度解释、防御式免责尾巴、内部实现泄漏和残留术语：
  - **任务、Agent 与工作区**：精简 [AgentPanel](apps/desktop/src/AgentPanel.tsx)、[TaskPanel](apps/desktop/src/TaskPanel.tsx)、[AgentSessionModal](apps/desktop/src/AgentSessionModal.tsx)、[AgentFacts](apps/desktop/src/AgentFacts.tsx)、[AgentRunLiveStream](apps/desktop/src/components/AgentRunLiveStream.tsx)、[AgentSpecialistAndRework](apps/desktop/src/components/AgentSpecialistAndRework.tsx)、[CreateTaskModal](apps/desktop/src/CreateTaskModal.tsx)、[CreateProjectModal](apps/desktop/src/components/CreateProjectModal.tsx)、[WorkItemAcceptModal](apps/desktop/src/components/WorkItemAcceptModal.tsx)、[WorkPlanPanel](apps/desktop/src/components/WorkPlanPanel.tsx)、[RequirementRevision](apps/desktop/src/components/RequirementRevision.tsx)、[CompositionPanel](apps/desktop/src/components/CompositionPanel.tsx)、[HumanWorkspaceEditor](apps/desktop/src/components/HumanWorkspaceEditor.tsx)、[WorkspaceControlDrawer](apps/desktop/src/components/WorkspaceControlDrawer.tsx) 与 [PipelineStrip](apps/desktop/src/components/PipelineStrip.tsx) 的确认框、表单提示和标题副文，去掉裸字段名（`candidate_id`、`round_id`、`setup`、`source_ref.revision`）及“便签示例路径”等残留表述。
  - **故障、部署、预览与人工测试**：收口 [IncidentRestarts](apps/desktop/src/components/IncidentRestarts.tsx)、[IncidentInvestigation](apps/desktop/src/components/IncidentInvestigation.tsx)、[IncidentResources](apps/desktop/src/components/IncidentResources.tsx)、[IncidentRepair](apps/desktop/src/components/IncidentRepair.tsx)、[IncidentDetailPane](apps/desktop/src/components/IncidentDetailPane.tsx)、[IncidentEvidenceWindow](apps/desktop/src/components/IncidentEvidenceWindow.tsx)、[InboxActionCard](apps/desktop/src/components/InboxActionCard.tsx)、[InboxDeliveryCards](apps/desktop/src/components/InboxDeliveryCards.tsx)、[PlanActions](apps/desktop/src/components/PlanActions.tsx)、[PlanApproval](apps/desktop/src/components/PlanApproval.tsx)、[PlanCloseout](apps/desktop/src/components/PlanCloseout.tsx)、[PlanReviewSections](apps/desktop/src/components/PlanReviewSections.tsx)、[EmergencyMaintenance](apps/desktop/src/components/EmergencyMaintenance.tsx)、[StandalonePreviewCard](apps/desktop/src/components/StandalonePreviewCard.tsx)、[HumanTestRound](apps/desktop/src/HumanTestRound.tsx)、[HumanTestConclusionForm](apps/desktop/src/components/HumanTestConclusionForm.tsx)、[DeploymentAnalysisPanel](apps/desktop/src/components/DeploymentAnalysisPanel.tsx)、[DeploymentRequirementsPanel](apps/desktop/src/components/DeploymentRequirementsPanel.tsx)、[DeploymentReview](apps/desktop/src/components/DeploymentReview.tsx) 与 [GitHubActionsPanel](apps/desktop/src/GitHubActionsPanel.tsx)，去掉“请勿填写凭据”“不会修改线上/改动仓库”“Agent 不会代填”“保留现场”“在线校验许可”等防御式说明，只保留实际操作后果和真实风险。
  - **设置、排障工具与状态映射**：清理 [ModelConfigPanel](apps/desktop/src/ModelConfigPanel.tsx)、[ModelConfigModal](apps/desktop/src/components/ModelConfigModal.tsx)、[ModelItemEditor](apps/desktop/src/components/ModelItemEditor.tsx)、[ConnectionPanel](apps/desktop/src/ConnectionPanel.tsx)、[RemoteSshBootstrapModal](apps/desktop/src/components/RemoteSshBootstrapModal.tsx)、[RemoteTargetsPanel](apps/desktop/src/RemoteTargetsPanel.tsx)、[ProjectMembersPanel](apps/desktop/src/ProjectMembersPanel.tsx)、[SettingsCenter](apps/desktop/src/components/SettingsCenter.tsx)、[MergeQueueDetail](apps/desktop/src/components/MergeQueueDetail.tsx)、[MergeEnqueueModal](apps/desktop/src/components/MergeEnqueueModal.tsx)、[VerificationPanel](apps/desktop/src/VerificationPanel.tsx)、[OperationPanel](apps/desktop/src/OperationPanel.tsx)、[OperationDrawerBody](apps/desktop/src/components/OperationDrawerBody.tsx)、[ObjectPanel](apps/desktop/src/ObjectPanel.tsx)、[GlobalBanners](apps/desktop/src/components/GlobalBanners.tsx)、[TaskResources](apps/desktop/src/components/TaskResources.tsx)、[SourceImportSelector](apps/desktop/src/components/SourceImportSelector.tsx)、[BackupViewer](apps/desktop/src/components/BackupViewer.tsx)、[ReceiptCenter](apps/desktop/src/components/ReceiptCenter.tsx)、[lib/modelOptions](apps/desktop/src/lib/modelOptions.ts) 与 [lib/status](apps/desktop/src/lib/status.ts)，移除 SQLite、HTTP 202、systemd、权限修订号等内部实现细节以及“普通推进”“普通写入”“保持 unknown”“安全停止”“Notes 全栈脚手架”等残留说法。
- **验证结果**　在 Windows 执行：
  - `node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；
  - `npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`）通过，160 个模块打包成功（1.80s），零报错；
  - `git diff --check` 通过；`apps/desktop/src/` 全部 `.ts`/`.tsx` 文件 UTF-8 校验通过（0 个异常）；正则复扫确认无残留目标冗余文案。
  - **未执行**：未修改 Rust 源码（未重跑 Cargo）；未启动运行中的 Hub 与 Windows Tauri 原生窗口做交互人工验收。
- **进行中与阻塞**　进行中：无；阻塞与风险：无。
- **下一步**　在真实 Hub 环境下启动 Windows Desktop 对一～三阶段整改及本轮文案清理做人工走查，确认无误后按需提交。

## 2026-12-23 桌面端全面审查整改第三阶段

- **已完成**　按[桌面端全面审查与整改方案](docs/implementation/desktop-audit-and-redesign.md)完成第三阶段，重塑 7 个核心业务页面（同步更新 [Icons](apps/desktop/src/components/Icons.tsx)、[navigation](apps/desktop/src/lib/navigation.ts)、[types](apps/desktop/src/types.ts)、[components.css](apps/desktop/src/styles/components.css) 和 [panels.css](apps/desktop/src/styles/panels.css)）：
  - **研发任务页**：重构 [TaskPanel](apps/desktop/src/TaskPanel.tsx) 和 [TaskAutoSummary](apps/desktop/src/components/TaskAutoSummary.tsx)。顶部保留主按钮，把刷新、取消、删除收进 `···` 菜单；去掉外层 `<details>`，直接拆为「概览」「开发与会话」「验收与测试」「合入与资源」4 个顶层标签；代码改动改为右侧抽屉打开。
  - **Agent 开发面板**：重构 [AgentPanel](apps/desktop/src/AgentPanel.tsx)，拆出 [AgentBudgetBar](apps/desktop/src/components/AgentBudgetBar.tsx)、[AgentReplyModal](apps/desktop/src/components/AgentReplyModal.tsx)、[AgentSessionsSplit](apps/desktop/src/components/AgentSessionsSplit.tsx) 和 [AgentPlanningTab](apps/desktop/src/components/AgentPlanningTab.tsx)。顶部改为单行预算条（点击看费用明细）和主按钮；非阻断提示合为单条可展开栏；行内回复表单改为弹窗；「会话与运行」改为左侧会话/轮次列表 + 右侧实时流与调用明细。
  - **发布与环境页**：重构 [DeployHubPanel](apps/desktop/src/DeployHubPanel.tsx) 和 [EnvironmentDeployCard](apps/desktop/src/components/EnvironmentDeployCard.tsx)，新增 [EnvironmentPlansTab](apps/desktop/src/components/EnvironmentPlansTab.tsx)。顶部精简为指标条和操作按钮，点击“已打包版本”从右侧打开 Release 抽屉；主区域改为左侧环境列表（支持搜索和“只看待处理”筛选）+ 右侧详情（「当前状态与部署」「历史部署计划」双标签）。
  - **部署计划详情页**：重构 [PlanPanel](apps/desktop/src/PlanPanel.tsx)。顶部固定标题、状态与主操作，下方拆为「执行与观测」「变更与规格」「策略与元数据」3 个标签。
  - **运维与故障页**：将 [ProjectIncidents](apps/desktop/src/components/ProjectIncidents.tsx) 详情拆到 [IncidentDetailPane](apps/desktop/src/components/IncidentDetailPane.tsx)。顶部固定故障标题、快捷处置按钮和恢复/探针吸顶条；去掉 `<details>`，拆为「诊断与调查」「日志与指标」「通知与探测」「重启与修复」「关联与预算」5 个标签。
  - **连接页与项目设置页**：重构 [ConnectionPanel](apps/desktop/src/ConnectionPanel.tsx) 和 [BackupViewer](apps/desktop/src/components/BackupViewer.tsx)，未连接时保持居中引导并把离线备份工具收进弹窗，已连接后主区只保留“当前连接与会话”和“Hub 服务健康状态”两张卡片，修改地址、查看权限和离线备份通过按钮打开弹窗或抽屉。重构 [ProjectSettingsPanel](apps/desktop/src/ProjectSettingsPanel.tsx)，将常规设置拆成基本信息、研发默认策略、自动推进上限、默认发布环境 4 张卡片并配底部保存条。
- **验证结果**　在 Windows 执行：
  - `node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；
  - `npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`）通过，160 个模块打包成功，无类型或构建错误；
  - `git diff --check` 及第三阶段涉及的 21 个文件 UTF-8 编码、文案规范扫描通过。
  - **未执行**：未修改 Rust 后端（未重跑 Cargo）；未连接运行中的 Hub 在 Windows Tauri 原生窗口中做人工交互验收。
- **进行中与阻塞**　进行中：无；阻塞与风险：无。
- **下一步**　在真机 Hub 环境下启动 Windows Desktop 做一～三阶段的端到端人工验收，确认无遗留交互问题后提交合并。

## 2026-12-23 桌面端全面审查整改第二阶段

- **已完成**　按[桌面端全面审查与整改方案](docs/implementation/desktop-audit-and-redesign.md)完成第二阶段（导航树收口、全局抽屉化、顶栏与横幅整合、接口补齐与核心功能闭环）：
  - **导航树收口为 6 个一级入口**：重构 [lib/navigation](apps/desktop/src/lib/navigation.ts)、[Sidebar](apps/desktop/src/components/Sidebar.tsx) 与 [App](apps/desktop/src/App.tsx)，将侧边栏一级入口由 15 个收口为 4 个核心工作区（待办总览、需求与任务、部署与环境、线上故障）+ 2 个聚合中心（设置中心、排障工具箱），移除全局 `ch-underlying-bar`。新建 [SettingsCenter](apps/desktop/src/components/SettingsCenter.tsx)（左侧分组二级导航：当前项目 4 项、全局与连接 2 项）和 [ToolboxCenter](apps/desktop/src/components/ToolboxCenter.tsx)（顶部 6 项切换栏，保留交付对象与部署计划双栏全宽空间）。同步迁移 [AgentPanel](apps/desktop/src/AgentPanel.tsx)、[DeployHubPanel](apps/desktop/src/DeployHubPanel.tsx)、[EventsPanel](apps/desktop/src/EventsPanel.tsx)、[InboxPanel](apps/desktop/src/InboxPanel.tsx) 与 [TaskAutoSummary](apps/desktop/src/components/TaskAutoSummary.tsx) 的跨页跳转与触发入口。
  - **全局右侧抽屉承载器与壳层收口**：新增 [DrawerHost](apps/desktop/src/components/DrawerHost.tsx)、[OperationDrawerBody](apps/desktop/src/components/OperationDrawerBody.tsx)、[DrawerContents](apps/desktop/src/components/DrawerContents.tsx) 及公共解析模块 [lib/operationSummary](apps/desktop/src/lib/operationSummary.ts)，统一承载操作核对、业务事件流、工作区代码差异、已打包版本 (Release) 和当前项目权限 5 类右侧抽屉，支持按需全屏跳转排障工具箱或设置中心；底部状态栏支持点击游标和权限修订直接滑出事件与权限抽屉。合并 [ShellHeader](apps/desktop/src/components/ShellHeader.tsx) 顶栏连接与服务健康双胶囊为单一状态胶囊；重构 [GlobalBanners](apps/desktop/src/components/GlobalBanners.tsx)，顶部最多保留 1 条最高优先级横幅，其余提醒收进可展开的“系统提醒 (N)”列表；升级 [CommandPalette](apps/desktop/src/components/CommandPalette.tsx) 支持层级路径导航与快捷动作（新建任务/项目、刷新、抽屉直达）。同步补充 [shell.css](apps/desktop/src/styles/shell.css)、[components.css](apps/desktop/src/styles/components.css) 和 [panels.css](apps/desktop/src/styles/panels.css) 样式。
  - **Rust 桥接层与前端 `PATCH` / 预览接口补齐**：更新 [security.rs](apps/desktop/src-tauri/src/security.rs)、[bridge.rs](apps/desktop/src-tauri/src/bridge.rs)、[types.ts](apps/desktop/src/types.ts)、[useHub.ts](apps/desktop/src/useHub.ts) 与 [lib/status.ts](apps/desktop/src/lib/status.ts)，放开并持久化记录 `PATCH /api/projects/{project_id}`、`GET /api/preview-environments/{environment_id}/access-request`、`POST /api/tasks/{task_id}/candidate-previews`、`POST /api/tasks/{task_id}/development-previews`、`POST /api/preview-environments/{environment_id}/stop` 以及成员列表游标分页 `GET /api/projects/{project_id}/role-bindings?...`，并补充对应 Rust 单元测试与错误文案。
  - **项目重命名与独立预览启停闭环**：拆分 [ProjectSettingsPanel](apps/desktop/src/ProjectSettingsPanel.tsx) 支持 `general`/`source` 子页并在“项目基本信息与自动化”页接入项目重命名表单（同步更新顶部项目切换器名称）；新增 [lib/preview.ts](apps/desktop/src/lib/preview.ts)、[StandalonePreviewCard](apps/desktop/src/components/StandalonePreviewCard.tsx) 与 [StandalonePreviewStartForm](apps/desktop/src/components/StandalonePreviewStartForm.tsx) 挂载至 [HumanTestPanel](apps/desktop/src/HumanTestPanel.tsx)，支持按需启动候选预览与开发预览、查询/打开/撤销与手动停止预览环境；在 [HumanTestRound](apps/desktop/src/HumanTestRound.tsx) 补充手动停止预览环境按钮；在 [WorkspaceControlDrawer](apps/desktop/src/components/WorkspaceControlDrawer.tsx) 增加开发环境“准备时同时启用独立预览支持”勾选项（未勾选时不发送 `preview` 字段）并展示返回操作 ID。
- **验证结果**　在 Windows 执行：
  - `node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；
  - `npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`）通过，154 个模块零警告、零错误打包完成；
  - `cargo test --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml` 全部 12 项单元测试通过（含新增的 `PATCH` 重命名、预览启停与成员游标分页路由校验测试）；
  - `cargo check --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol` 通过；
  - 静态扫描确认无残留 `ch-underlying-bar`、无旧扁平页面路由引用、新增与修改模块无禁用黑话，68 个改动文件 UTF-8 与 `git diff --check` 通过。
  - **未执行**：未启动真实 Hub + Windows Tauri 原生窗口做项目重命名、独立预览启停与多提醒横幅的端到端交互人工验收。
- **进行中与阻塞**　进行中：无；阻塞与风险：无。
- **下一步**　按方案进入第三阶段（4 个核心业务页面瘦身与工作流重塑：需求与任务详情合并为 3 个标签、部署与环境改为左列表右详情双栏并收敛部署计划面板、线上故障收敛为 5 个一级标签、连接页收敛为纯连接与健康诊断）。

## 2026-12-23 桌面端全面审查整改第一阶段

- **已完成**　按[桌面端全面审查与整改方案](docs/implementation/desktop-audit-and-redesign.md)完成第一阶段（文案大扫除 + API 与类型小修），共修改 `apps/desktop/src/` 下 45 个源码文件：
  - **清理硬编码环境、内部代号与演示项目名**：移除 [ConnectionPanel](apps/desktop/src/ConnectionPanel.tsx)、[GlobalBanners](apps/desktop/src/components/GlobalBanners.tsx)、[BackupViewer](apps/desktop/src/components/BackupViewer.tsx)、[RemoteSshBootstrapModal](apps/desktop/src/components/RemoteSshBootstrapModal.tsx)、[VerificationEnvSection](apps/desktop/src/components/VerificationEnvSection.tsx)、[lib/status](apps/desktop/src/lib/status.ts) 等处的 `WSL`、`Ubuntu`、`./scripts/cloudhelm.sh up`、`p4_backup_drill`、`p1-hub-api-r28`、`p1-sync-r1`、`p0-reference-input-set-r1` 展示文案；将 [InboxDeliveryCards](apps/desktop/src/components/InboxDeliveryCards.tsx)、[PlanApproval](apps/desktop/src/components/PlanApproval.tsx)、[CreatePlanModal](apps/desktop/src/components/CreatePlanModal.tsx)、[EnvironmentDeployCard](apps/desktop/src/components/EnvironmentDeployCard.tsx)、[DeployHubPanel](apps/desktop/src/DeployHubPanel.tsx) 等处的 `L3` 统一改为“部署前预检”或“目标机部署服务”；将 [IncidentRestarts](apps/desktop/src/components/IncidentRestarts.tsx)、[DeployedApp](apps/desktop/src/components/DeployedApp.tsx)、[HumanTestPanel](apps/desktop/src/HumanTestPanel.tsx)、[AgentPanel](apps/desktop/src/AgentPanel.tsx)、[lib/incidents](apps/desktop/src/lib/incidents.ts) 等通用提示中的“便签”“观星手册”改为通用表述（保留内置验收包名称、notes 专用探测路径与需求变更预设组件逻辑不变）。
  - **替换生硬表述与裸露字段/权限码**：将 [HumanTestRound](apps/desktop/src/HumanTestRound.tsx)、[HumanTestConclusionForm](apps/desktop/src/components/HumanTestConclusionForm.tsx) 的“人类活动/人类结论”改为“操作时间/标记仍在测试/人工测试结论”；将 [PlanCloseout](apps/desktop/src/components/PlanCloseout.tsx)、[ReceiptCenter](apps/desktop/src/components/ReceiptCenter.tsx)、[AgentPanel](apps/desktop/src/AgentPanel.tsx)、[lib/status](apps/desktop/src/lib/status.ts) 中的“回执”按具体对象改为“节点上报结果/构建结果/操作结果/准备进度”；清理 [MergeQueueDetail](apps/desktop/src/components/MergeQueueDetail.tsx)、[InboxActionCard](apps/desktop/src/components/InboxActionCard.tsx)、[OperationPanel](apps/desktop/src/OperationPanel.tsx)、[AgentFacts](apps/desktop/src/AgentFacts.tsx)、[VerificationPanel](apps/desktop/src/VerificationPanel.tsx)、[ProductCheck](apps/desktop/src/components/ProductCheck.tsx) 中的“基线”“事实归档”“严格 FIFO”“授权范围已清理”“unknown / 待核对”等表述；移除 [AgentSpecialistAndRework](apps/desktop/src/components/AgentSpecialistAndRework.tsx)、[DeliveryConfigFields](apps/desktop/src/components/DeliveryConfigFields.tsx)、[CreateDeliveryModal](apps/desktop/src/components/CreateDeliveryModal.tsx)、[CreateProjectModal](apps/desktop/src/components/CreateProjectModal.tsx)、[ModelConfigModal](apps/desktop/src/components/ModelConfigModal.tsx)、[ModelConfigPanel](apps/desktop/src/ModelConfigPanel.tsx)、[RemoteTargetsPanel](apps/desktop/src/RemoteTargetsPanel.tsx)、[SourceImportSelector](apps/desktop/src/components/SourceImportSelector.tsx)、[useHub](apps/desktop/src/useHub.ts) 等表单和提示中裸露的反引号字段名与权限码。
  - **类型对齐与成员列表游标分页**：在 [types](apps/desktop/src/types.ts) 补齐 `Project`（`schema_revision`、`owner_user_id`）、`ResourceVector`（`heavy_slots`、`preview_slots`，并在 [TaskResources](apps/desktop/src/components/TaskResources.tsx)、[RemoteTargetsPanel](apps/desktop/src/RemoteTargetsPanel.tsx) 和 [DeliveryConfigFields](apps/desktop/src/components/DeliveryConfigFields.tsx) 同步简化/展示）、`CompositionView`（7 个元信息字段及 `sources[].writable_paths`）、`WorkspaceHandoffRecord`（`CandidateFreezeSpec` 类型的 `takeover_spec`、`return_spec`）；删除未使用的 `DeploymentPreflight`；将快照摘要对象重命名为 `DeliverySummaryItem`，将原 `DomainObject` 对齐为 `DeliveryObject` 并同步 9 个引用组件。为 [ProjectMembersPanel](apps/desktop/src/ProjectMembersPanel.tsx) 补充 `after`/`limit=50` 游标分页、防竞态请求序号与“加载更多成员”按钮。
- **验证结果**　在 Windows 执行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过；在 `apps/desktop` 执行 `npm.cmd run build`（`tsc --noEmit && vite build`）通过，145 个模块无报错打包完成；全量正则复扫确认无残留黑话、反引号字段名、裸露权限码及已删除类型名；`git diff --check` 与 UTF-8 编码检查通过。**未执行**：未运行 Tauri 原生窗口/Rust 编译、后端数据库检查及成员超过 50 人的真机分页人工验收（本阶段仅修改桌面端 TypeScript/React 源码）。
- **进行中与阻塞**　进行中：无；阻塞与风险：无。
- **下一步**　按方案进入第二阶段（导航收口为 6 个一级入口、新增全局右侧抽屉、合并顶栏状态胶囊与横幅、放开 `PATCH` 支持并补齐项目重命名和独立预览控制）。

## 2026-12-22 跨项目交付第五批

- **已完成**　按[设计决定](docs/decisions/2026-12-22-deployment-multi.md)和[执行方案](docs/implementation/ai-deployment-plan.md#第五批验证多服务存量数据和故障恢复)完成 T25～T29。总体设计 v4.12、详细设计 v4.12.0、软件 0.35.0、Hub API r28、工作流 0.15.0、Runner 消息 r3 和 HTTP 0.3.0、Remote 通道 0.13.0。沿用原初装表结构。补充[交付](docs/development/p1-delivery.md)、[桌面](docs/development/p1-desktop.md)、[独立 Runner](docs/development/p1-independent-runner.md)、[远端](docs/development/p1-remote-agent.md)和[支持矩阵](docs/acceptance/support-matrix.md)。
- **T25～T26**　[构建定义](packages/contracts/p1/build_requests.py)按服务键锁定构建目录、配方、依赖和获准的 PostgreSQL 镜像。[编译](modules/delivery/compose_delivery.py)、[计划](modules/delivery/deployment_planning.py)、[执行](services/remote-agent/backend.py)按依赖和就绪条件启动。共享镜像只构建和加载一次，逐项核对身份。桌面展示依赖、更新范围和保留容器。运维按计划的端口和原操作检查。
- **T27～T28**　按声明找数据库与迁移服务，检查安装、卷、实例、目标库和迁移链。[实机记录](docs/acceptance/multi-service-deployment.md)覆盖双目录 Node 前端升级、共享镜像下 API 未就绪阻止入口启动、改名便签丢弃迁移成功响应后查询原操作并在部分更新后只补建入口。迁移一次执行、一次查询，原便签可读。原服务名便签另用 58141 回归，两版各通过 50 项独立检查，正常升级后数据库容器和记录均保留。
- **T29**　WSL Ubuntu 空库启动配套组件，独立 Linux 节点按 `pair`、`renamed`、`notes`、`shared` 分轮运行 `.venv/bin/python -X utf8 -B -u -m scripts.static_site.validate`。四轮业务进程均退出 0。两轮 WSL 清理首次退出 1，核实后卸载 `wsl-pro-service` 所在命名空间保留的对应挂载，用原存储编号确认各回收 9 GiB。已有常驻实例未切换，58080 回环入口复查为 200。
- **定向检查**　WSL 运行 `uv lock --check --offline`、`scripts.p1.check_public_contracts`、`scripts.p1.check_deployment_materials`、`scripts.p1.check_deployment_requirements`、`scripts.p1.check_deployment_analysis`、`scripts.static_site.check_inputs`、`scripts.multi_service.check_inputs`、`scripts.multi_service.check_migration`、`scripts.p4_observation_check`、`scripts.p4_archive_check` 和 `scripts.p4_emergency_actions_check` 通过。后两项补齐测试计划里的更新范围及原数据库容器来源后复查，保留原断言。Windows 的 `generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build` 和 `cargo check --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol` 通过。
- **进行中与阻塞**　无。**限制**　按委托在演练账号下审批，未代填人工测试结果。未重跑 A 的完整实机验收、原生窗口、真实模型、整机重启和公网验证。实机演练后增加的标题索引和正文后置检查已在 WSL 一次性 PostgreSQL 复查。**下一步**　按方案单独评审 T30 队列、在途任务和非 HTTP Worker。

## 2026-12-22 跨项目交付第四批

- **已完成**　按[第四批决定](docs/decisions/2026-12-22-deployment-site.md)和[执行计划](docs/implementation/ai-deployment-plan.md#第四批让静态站点在真实目标机首装和升级)完成 T19～T24。总体设计 v4.11，D01～D06a 与索引 v4.11.0。同步 [Desktop](docs/development/p1-desktop.md)、[交付](docs/development/p1-delivery.md)、[Remote Agent](docs/development/p1-remote-agent.md)、[模型](docs/development/p2-runtime.md)、[观星手册](examples/static-site/README.md)和[支持矩阵](docs/acceptance/support-matrix.md)。
- **T19～T22**　[准备和预检](modules/delivery/deployment_prepare.py)按服务检查凭据与端口。[计划](modules/delivery/deployment_planning.py)和[许可](modules/delivery/remote_permits.py)核对配置修订、目标与起点。站点不需要数据库，执行四步。[远端执行器](services/remote-agent/backend.py)按 Release 规格核实镜像、服务、网络及回环入口，保留原操作查询。Runner 核实已运行站点的归属后，可继续为该环境构建升级版本。
- **T23～T24**　[持续采样](modules/operations/sampling.py)、故障证据、桌面审批和[应用转发](services/hub-api/routes_deployed_app.py)使用实际服务和入口。部署工具与运维工具各升到 r2。[查询工具](modules/agent_runtime/deployment_results.py)仅返回委托选定的目标和记录，失败检查详情随原返工流程送回开发。Hub/客户端 r27、Remote 通道 0.12.0、工作流应用 0.14.0。空库 SQL 与模型把证据表的服务名长度对齐到 63，未升级旧库。
- **实机联验**　见[详细证据](docs/acceptance/static-site-deployment.md)。WSL Ubuntu 临时空库在 `SITE_DESKTOP=1` 下运行 `.venv/bin/python -X utf8 -B -u -m scripts.static_site.validate`。Windows 原生 Tauri 两次受托审批，独立 Linux 节点同项目、同绑定、同配置，第一版 30.118602 秒、第二版 30.118696 秒，各 16 次采样。重启执行器后重新登记并按原部署恢复。两版均在桌面和 Edge 核对页面。错误候选的 `/missing.js` 返回 HTTP 200 和 HTML，被拦在发布前。再次访问仍为第二版。最后一轮退出码 0，10 项节点预留、9 GiB 工作盘及本轮其他临时资源已回收。
- **模型**　`scripts.static_site.model` 和联验脚本使用 DeepSeek 完成实际分析与一次失败诊断。含调试共 12 次请求，计算费用 0.015209100 USD，账单未核实。模型正确定位错误资源，但错误比较了不同类别的摘要。已补充线上提交字段和说明，在实机数据上核对查询结果，未再次调用模型验证修订后的回答。
- **定向检查**　改动前在 `dev / 33090d6` 运行 `scripts.p1.check_public_contracts`，三份接口一致。改动后 WSL 运行该项、`scripts.p1.check_deployment_analysis`、`scripts.p1.check_deployment_requirements`、`scripts.p4_observation_check`、`scripts.p4_archive_check`、`scripts.p4_emergency_actions_check` 通过。Hub 165 条路径、186 个操作，Remote 15 条、Runner 13 条。旧观测夹具缺少 Docker 容器 ID，补齐输入后原断言通过。另用定向断言核对端口冲突、镜像替换、旧许可与原操作恢复。Windows 的 `generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`、`cargo build --locked --offline --features custom-protocol` 和故障路由定向单测通过。
- **交付检查**　`git diff --cached --check` 通过。用 WSL Python 核对 117 个文件的 UTF-8 编码、64 个 Python 文件的语法和新增的 88 个本地文档链接。只提交本批源码、协议、演练及文档，未提交运行数据与凭据。
- **进行中与阻塞**　无。**限制**　重启执行器时依赖其转发的桌面请求可能暂时不可用。只验证当前样例、内网隧道和临时安装，未执行公网验证、整机重启、独立人工验收、自动修复或便签全流程回归。本批未替换既有常驻实例。**下一步**　T25 多服务构建与共享镜像核对。

## 2026-12-22 跨项目交付第三批

- **设计评审**　按[第三批决定](docs/decisions/2026-12-22-deployment-release.md)更新总体设计 v4.10、D03、D04、D06、D06a，索引与各专题对齐 v4.10.0。先支持单站点隔离构建、独立验收与发布，远端首装留到第四批。
- **改动前检查**　WSL Ubuntu 24.04 在 `dev / 89fe27f` 运行 `.venv/bin/python -B -m scripts.p1.check_public_contracts`，Hub r25、Runner 和 Remote 三份 OpenAPI 均匹配。
- **T12～T15 已完成**　[项目描述](packages/contracts/p1/project_descriptor.py)增加交付声明，构建请求和归档记录使用 Compose 服务键。[站点构建输入](services/dev-runner/site_build_inputs.py)核对源码、npm 锁、离线构建文件和镜像。Runner 只生成一个归档，Hub 按原派发核对服务、实际镜像、平台和归档位置。
- **T16～T18 已完成**　[正式验收](modules/integration/final_verification.py)按登记版本运行 [Edge 独立检查](modules/integration/site_acceptance.py)。[站点运行验证](services/dev-runner/site_validation.py)和[发布](modules/delivery/release_commands.py)使用同一批制品与编译规格。Desktop 可显示站点阶段、错误路径和响应类型。Hub 与 Desktop 配对 r26，Runner 消息升至 r2，工作流应用升至 0.13.0。无业务表变更。
- **实测**　[验收记录](docs/acceptance/static-site-release.md)保存输入提交、归档、报告和 Release 编号。在 WSL 临时空库运行 `scripts.static_site.validate`，先本机验证，再通过独立 Linux Runner 跨机验证。每轮两个正常版本均通过，错误版被拦在发布前。补测失败报告、跨提交和跨项目引用均遭拒绝。最后一轮业务进程成功，WSL 清理首次报磁盘仍挂载。按原编号核对并卸载本次残留挂载，已回收 9 GiB。目标机原有服务保持运行。
- **定向检查**　WSL Python 3.12.13 使用 `.venv/bin/python -X utf8 -B -m` 运行 `scripts.static_site.check_inputs`、`scripts.p1.check_deployment_requirements` 和 `scripts.p1.check_public_contracts` 均通过。构建声明检查覆盖便签、站点、输入变化和错误归档。Hub 165 条路径、186 个操作，Remote 15 条、Runner 13 条路径，均匹配。Windows 执行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `npm.cmd --prefix apps/desktop run build` 通过。已更新[手册](docs/development/p1-delivery.md)、[支持矩阵](docs/acceptance/support-matrix.md)、[样例](examples/static-site/README.md)与[计划](PROJECT_PLAN.md)。
- **进行中与阻塞**　无。站点目前要求经过审核的 Dockerfile、Nginx 配置和无外部 npm 依赖的锁文件。未执行真实模型、独立人工测试、原生窗口操作、便签全流程回归或站点上线，本批只验证静态站点到 Release。下一项为 T19，按无库声明检查目标环境。

## 2026-12-22 跨项目交付第二批

- **设计评审**　按[第二批决定](docs/decisions/2026-12-22-deployment-planning.md)区分分析和开发的完成条件。总体设计升至 v4.9，各专题与索引对齐 v4.9.0，同步了仓库入口和 CI 文件清单。
- **验证**　改动前在 WSL Ubuntu 24.04 执行 `.venv/bin/python -B -m scripts.p1.check_public_contracts`，三份 OpenAPI 均匹配，Hub r24 有 161 条路径、181 个操作。
- **T06 初装**　新增 `deployment_analyses` 和 `deployment_adoptions`，同事务可先登记分析再写 Run。更新 `database/` 的初装 SQL、模型与权限，工作流版本升至 `cloudhelm-hub/0.12.0`。WSL Ubuntu 24.04 改动前运行 `uv run --locked --offline --no-sync python -B -m scripts.p1.check_database` 通过。改动后在临时 PostgreSQL 55451 上调用该脚本的维护和运行角色检查，核对新增表、外键、唯一约束、事务回滚与权限，94 张业务表通过，临时库已清理。

### 第二批实现与验证

- **T06～T08 已完成**　[项目分析](modules/projects/deployment_analysis.py)和[采纳](modules/projects/deployment_adoption.py)接入命令去重和事务。协作模块登记六项输入与独立分析证据，沿用任务完成命令生成只读报告。Worker 的 `deployment_planner` 使用 `deployment-tools-r1`，只能在选定提交中读取过滤后的材料、检查草稿。Hub 根据读取记录核对引用并生成文件差异。
- **T09～T10 已完成**　Hub 和 Desktop 同步到 `p1-hub-api-r25`。源码选择器可以发起、查阅、取消分析，查看费用并选择采纳方式。[新建需求](apps/desktop/src/CreateTaskModal.tsx)区分内置便签、外部 Git 和手写声明。外部开发先接入观星手册 v1、v2 的独立验收输入。采纳时只传所选文件，开发任务另算预算。
- **T11 已完成**　[项目文件范围](modules/collaboration/writable_paths.py)用于工作项能力、分工、编辑、新增文件、接管交还、候选组合和合并检查。队列详情列出相对目标分支改动的文件，并关联原工作项和候选。已修复新登记的提交可以建任务却无法打开工作区的问题。
- **文档**　更新[执行方案](docs/implementation/ai-deployment-plan.md)、项目计划、[支持矩阵](docs/acceptance/support-matrix.md)、[工程入口](docs/development/p1-engineering.md#分析部署要求与采纳文件建议)、[桌面操作](docs/development/p1-desktop.md#查看-ai-建议并交给开发)、Hub、运行时、合并队列与[检查入口](docs/development/checks.md)。同步了 OpenAPI、Desktop 生成类型、Tauri 路由和 P6 脚本请求头。

**WSL Ubuntu 24.04 · Python 3.12.13**

在仓库根目录使用 `.venv/bin/python -B -m` 运行下列模块。分析联验使用临时 PostgreSQL、DBOS 入队、托管 Git 和离线模型响应，源码来自独立样例的 `dev`。原提交为 `f8a076f22593f7676637de491aa0f5770b27470f`，切换分支时使用 `e2eb3f6ea0d3e6dec8025ac852897fb09de80123`。

| 检查 | 结果 |
| --- | --- |
| `scripts.p1.check_deployment_materials` | 通过。包含诱导读取凭据的文档、敏感内容过滤、跨目录读取、越权工具、草稿诊断、未读行引用和新增、修改文件的差异。 |
| `scripts.p1.check_deployment_analysis` | 通过。一次完整分析有四笔离线模型请求，查到计算费用和独立完成报告。零预算回滚，撤销发起账户后没有第二次请求。排队时取消得到 `interrupted` 和 `cancelled`。验证同键重试、同键改内容、实际分支变化、只登记来源、重复采纳、六项输入及所选建议进入开发上下文。外部仓库误用便签入口被拒。 |
| `scripts.p1.check_project_writable_paths` | 通过。用户接管时 Agent 续接被拒，交还的 Compose 保留原工作项归属。开发工具在新目录创建 Dockerfile，保护路径、跨项编辑和越权分工被拒。单人和多人合并候选都能核对来源。 |
| `scripts.p4_sessions_workspace` | 便签回归通过。核对 4 个文件的组合结果、接管中断后的归属和用户继续修改。未执行便签发布。 |
| `scripts.p1.check_public_contracts` | 初次发现 OpenAPI 漏了 `file_owners` 和 `changed_paths`。补齐后 Hub 165 条路径、186 个操作、397 个模型，Remote 15 条路径、Runner 13 条路径均一致。 |

**Windows Desktop · 0.34.0**

- `node apps/desktop/scripts/generate-agent-contract.mjs --check` 初次提示类型过期，补入角色和工具协议后通过。`npm.cmd --prefix apps/desktop run build` 通过，Vite 构建 145 个模块。使用 `--manifest-path apps/desktop/src-tauri/Cargo.toml` 运行 `cargo test --locked --offline` 的 `deployment_` 和 `extracts_registered_command_ids_strictly` 两个筛选，共 3 项通过。`cargo build --locked --offline --features custom-protocol` 通过。
- **Edge 组件验证**　Edge 159.0.4402.72、Python 3.12.10、Playwright 1.59.0 离线重放组件输入。检查提交选择、预算格式、历史、费用、差异、采纳与取消请求。分析面板按回车及点击操作均未提交外层表单。
- **原生窗口受托操作**　用 Playwright 驱动 Windows Tauri 的 Edge WebView2，通过系统文件选择器导入临时会话，连接 WSL 回环 Hub。使用真实 HTTP 和数据库，临时程序调用 Worker 分析与取消处理器，使用离线模型响应，没有启动常驻 Worker。首次联调发现原生层不能确认分析命令，且提交和同步会关闭弹窗。修正后用原键取回同一记录，再验证历史、静态检查、文件差异和费用。每次成功分析有两笔请求，各计算 0.0015 USD，账单待核对。
- **原生结果**　3 次分析完成，1 次在排队时取消，取消项模型请求为零。分别采纳 `compose.yaml`、仅登记来源、采纳 `site/Dockerfile`，另从新建需求直接创建 1 个开发任务。清理前查到 3 份完成报告对应的任务、1 个取消任务和 3 个开发任务。初次取消时运行显示失败，修正后原生窗口复查旧记录显示“分析已取消”，新运行的中断状态另由 WSL 联验确认。已删除临时会话凭据并清理临时库、Git 仓库、测试程序与 WebView2 目录。

**交付检查**　`git diff --cached --check` 通过。WSL 用 Python 检查 88 个改动文件的 UTF-8、57 个 Python 文件的语法和文档新增行中的 44 个本地路径。首次把目录链接误按文件判断，改为核对路径存在后通过。

**进行中与阻塞**　第二批无进行中项，无开发阻塞。未执行真实模型效果与账单核对、外部项目正式构建验收、目标分支写入、生产部署或独立人工验收。按[第二批决定](docs/decisions/2026-12-22-deployment-planning.md)保留旧实例和目标机，未修改线上服务。

**下一步**　第三批从 T12 开始，评审按服务键核对制品和无数据库项目的规则。T18 前不登记静态站点可发布，实机首装、升级与真实模型诊断留给 T24。

## 2026-12-22 跨项目交付第一批

- **已完成**　T01 [设计决定](docs/decisions/2026-12-22-deployment-import.md)明确本批只开放源码静态检查与独立样例准备。D04 和索引升至 v4.8.1，仓库版本表、方案与计划已同步。
- **已完成**　T02 的[观星手册样例](examples/static-site/README.md)由独立验收子代理准备。站点仓库只含 `site/`，重建和断言工具保留在 `scripts/static_site/`。
- **T02 验证**　Windows 使用 Node 24.13.0、npm 11.6.2、Edge 159.0.4402.72 执行 `uv run --no-project --python 3.12 --with playwright==1.59.0 python -X utf8 -u -m scripts.static_site.replay`。首版 `e2eb3f6ea0d3` 与升级版 `f8a076f22593` 的首页、入口脚本、实际渲染与帮助页通过。错误版 `e59bae32e6cf` 首页 200，断言准确报告 `site.entry_asset /missing.js HTTP 200 text/html`。WSL Ubuntu 24.04 用 `python3 -m scripts.static_site.prepare` 在新临时目录复建，三个提交 ID 与 Windows 一致。本轮只测本机站点，平台验收包登记、镜像和实机部署未执行。
- **已完成**　T03～T04 在 `modules/projects/` 核对源码登记、提交归属与清单，区分描述缺失、无效和禁止读取。在 `modules/delivery/` 复用 Compose 编译器，修正 `build: .` 误报，按服务和字段指出构建与远端限制。新增[只读查询](docs/development/p1-engineering.md#检查已登记提交的部署要求)。Hub 和 Desktop 升至 `p1-hub-api-r24`，同步 OpenAPI、Tauri 路由、客户端版本提示及 P6 演练脚本的请求头。未改数据库、工作流和执行器协议。
- **T03～T04 验证**　WSL Ubuntu 24.04、Python 3.12.13 运行 `.venv/bin/python -B -m scripts.p1.check_deployment_requirements`。用临时 PostgreSQL、观星手册 Git 仓库和带错误描述的新提交，通过 Hub TestClient 核对 V01、切换提交、未登记提交、项目外用户、路径越界、敏感路径、草稿不写回、宿主挂载和单服务限制。初次测试未设置管理入口，又用 Worker 连接模拟用户操作，修正临时环境和会话所属连接池后通过。使用本地 Git 传输、临时目录和测试身份，未连接真实远端仓库或开发存储池。
- **其他检查**　WSL 定向检查有效描述、缺锁文件、循环依赖、等待就绪但缺健康检查、MySQL/Flyway 和宿主挂载。V12 只验静态提示，未实现保存分析。相同 Python 入口运行 `scripts.p1.check_workspace_git`（22 项）与 `scripts.p1.check_public_contracts`（Hub 161 路径、181 操作、381 模型，Remote 15 路径，Runner 13 路径），均通过。Windows 的 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 及 `cargo test --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml deployment_requirements_only_allow_readonly_post` 通过。
- **已完成**　T05 在 [SourceImportSelector](apps/desktop/src/components/SourceImportSelector.tsx) 接入[部署要求面板](apps/desktop/src/components/DeploymentRequirementsPanel.tsx)，按实际 `source_ref.revision` 显示提交，提供文件依据、服务、阻塞项、手动路径和不落盘的草稿试查。同步 [Desktop 手册](docs/development/p1-desktop.md#导入后检查部署要求)与[支持矩阵](docs/acceptance/support-matrix.md)。
- **T05 验证**　Windows 执行 `npm.cmd --prefix apps/desktop run build` 通过。Playwright CLI 默认禁止打开本地 HTML，改用 Windows Python Playwright 启动 Edge 159.0.4402.72，给实际源码选择器组件重放临时 Hub 的查询响应。验证文件选择、回车试查、端口与问题字段、切换提交后显示旧报告来源、手写草稿和表单零次提交。未走原生窗口与运行中 Hub 的端到端联调，未执行真实模型和目标机部署。
- **进行中**　无。下一步 T06 评审并登记分析和采纳记录。
- **阻塞与风险**　无开发阻塞。模型角色和无库执行步骤仍待后续版本评审，现有交付范围不变。
- **验证**　核对总体设计、D01～D06a、源码登记事件、Runner 构建定义与远端三服务限制。改动前在 WSL Ubuntu 24.04 运行 `.venv/bin/python -B -m scripts.p1.check_public_contracts`，三份 OpenAPI 一致，Hub 为 r23。T01 只改文档，未运行构建、模型或部署。

## 2026-12-22 部署 Agent 与跨项目交付方案（待评审）

- **已完成**　基于 `dev / afcbd8b` 核对外部源码接入、任务输入、构建、验收、发布和远端执行。新增[设计及执行方案](docs/implementation/ai-deployment-plan.md)，在[项目计划](PROJECT_PLAN.md#部署-agent-与跨项目交付)登记 T01～T30。方案给出静态站点和有库升级两个示例及 12 个验收场景。
- **进行中**　无。仅提交文档，未开始功能开发，现行设计和已验证的部署范围不变。
- **阻塞与风险**　文档交付无阻塞。现有发布与远端执行仍依赖便签示例，其他项目不能沿用该项目的实机结论。
- **验证**　Windows 使用 `python -X utf8 -B`、MarkdownIt 和 PyYAML 检查新文档。UTF-8、12 节、20 张表、83 处链接及标题定位、30 项任务的依赖顺序、12 个场景编号、YAML 和 JSON 示例语法及服务名关联均通过。纯文档变更，未运行模型、业务测试、构建或实机部署。
- **下一步**　T01 评审分析任务、按服务构建和无数据库部署规则，T02 准备独立静态站点及错误版本。

## 2026-12-22 桌面自动交付第四批、目标机构建与 Hub 校时

在 WSL Ubuntu 24.04 的独立空库实例 `demo-full-b4`、Windows Tauri 原生窗口和 Debian 目标机上完成受托联验。模型为 `deepseek-flash`。首版从 Hub 传了三份归档，升级版改为只传源码，镜像在目标机上构建、验收和加载。原 `demo-full` 实例未重建。

**本轮改动**

- `scripts/cloudhelm_stack.py`、`stack_runtime_io.py`、`stack_node.py`、`stack_node_services.py`、`p4_build_node.py` 和 `stack_restore.py` 接入独立构建节点。沿用 SSH 隧道，单独登记构建池、控制器及非 root Runner。Remote Agent 只读挂载构建归档，重启时按原操作核对执行器。恢复时按原派发记录识别归档位置。
- `modules/execution/l3_http.py` 让两个通道共用 HTTPS 端口，分别认证并按请求类型记录正文长度。`modules/delivery` 和 `services/hub-worker/engineering_remote_build.py` 在受理、派发、预检和批准时核对项目、构建去向、Runner 和目标安装。缺少目标机配置时拒绝新构建。已有派发继续使用原执行器和去向。
- `packages/contracts/p1`、`modules/delivery/remote_application.py`、`target_facts.py`、`modules/operations/sampling.py` 和 `services/remote-agent` 同步绑定响应、环境上报、探测和部署时间。节点每轮按 Hub 数据库 UTC 和本机单调时钟校准。接收时若仍超前不超过 2 秒，Hub 保留原文和摘要，按首次接收时间核对时效。原部署许可窗口不变。
- `apps/desktop/src` 在首页、环境卡片和部署步骤展示镜像来源，区分归档大小与网络传输。快照和待办的 `captured_at` 用于校准桌面相对时间及批准期限。同步更新[演示流程](docs/development/demo-workflow.md)、[独立 Runner](docs/development/p1-independent-runner.md)、[远端说明](docs/development/p1-remote-agent.md)、Hub 与 Desktop 手册、检查入口和项目计划。

**实机结果**

1. 首版 `552094af` 通过 50 项正式检查和 8 项 L3 预检，环境 `notes-demo` 上线至 r1。此时只装了 Remote Agent，Hub 发出 249,078,272 字节镜像归档。原生窗口打开应用，新增「升级前的便签」并核对正文。
2. 复用目标机已有依赖和缓存，执行 `scripts.cloudhelm_stack --profile L3 connect-runner`，完成工作盘预热、资源登记和同机只读挂载。Runner 一次性安装资料为 1,706,882 字节。重复修改首版标题行的试验遇到 Git 冲突，自动返工中工具调用失败，已在桌面取消并核实状态为 `cancelled`，未触发构建或上线。
3. 将列表上方文案改为「随手记录」的提交 `4abbd6af` 在目标机完成构建、正式验收和发布验证。节点时钟一度比 Hub 快约 2.5 秒，导致上报过期，自动建计划跳过了当时离线的节点。此 Release 未单独部署。更新 Hub 和 Remote Agent 校时协议时另传了 305,942 字节的 Agent 源码，核对执行器后恢复轮询。
4. 在原生窗口提交修改 `frontend/index.html` 窗口标题的需求并关窗。后台合入 `cca060f1`，通过 50 项正式检查和发布验证，沿用原配置自动生成计划。重新打开桌面，待办显示 8/8 项通过，差异为一行，环境卡片和「部署其他版本」均选中最新版本。核对 Runner、目标安装及三份只读归档后，受托在首页批准。
5. 两次节点构建各领取 144,184 字节源码与清单。L3 通道日志合计 288,368 字节，镜像上传和下载均为 0 次、0 字节。升级版三份归档合计 249,077,760 字节，全部保留在节点。统计不包括一次性安装、控制消息、网络协议和公开依赖。
6. 升级途中节点时间仍偶尔略快，Hub 在接收端校正后按原操作继续。记录到一次 22.556 毫秒的修正。五个步骤各签发一次许可并全部成功，健康窗口 32.62741 秒、13 次采样。环境升至 r2，三个服务运行，原生 WebView2 显示窗口标题「我的便签」、列表小标题「随手记录」及原便签正文。重启 L3 后仍读取相同登记，节点继续上报，无在途部署。

**定向验证**

- 第四批前段在 WSL 运行 `scripts.p1.check_database`、`scripts.p6_autopilot_check` 和 `scripts.p6_autopilot_resume_check`。空库、角色和回滚、自动推进、暂停恢复和两种接管交还场景通过。模型流增加 gzip 解码检查。离线脚本中的模拟构建和验收与上述实机结果分开记录。
- WSL 运行 `.venv/bin/python -X utf8 -B -m scripts.p6_autopilot_release_check` 通过。本机 HTTPS 和三份合成 OCI 归档的预检通过。`scripts.p1.check_public_contracts` 核对 Hub、Remote、Runner 三份 OpenAPI 一致。`scripts.p4_permits` 通过，含超前 1 秒的校正、重复上报时间不变、过旧 61 秒和超前 10 秒的拒绝，以及许可失效、撤权、断线核对和恢复审批。另做了缺失 Runner、错误项目、Hub 归档和目标不匹配的定向检查。
- Windows 在 `apps/desktop` 运行 `npm.cmd run build` 和 `cargo.exe build --manifest-path src-tauri/Cargo.toml --locked --offline --features custom-protocol` 通过。通过 Playwright 连接原生 Edge WebView2 完成实际操作。
- 提交前核对四批改动的 189 个文件，全部可以按 UTF-8 读取，WSL 用 `compile()` 检查其中 125 个 Python 文件通过。`git diff --cached --check` 通过，新增行的常见凭据格式检查无匹配。未将本地配置、临时脚本、运行目录或构建产物加入提交。

**进行中、阻塞与下一步**　演示升级无阻塞。当前一套 L3 实例登记一个项目和一个构建节点。目标机工具需预先准备，首次接入需用管理员 SSH 和反向隧道，Runner 凭据有效期 90 天。重新启动整台目标机、长期容量测试、独立人工验收及生产发布未执行。另需跟进同一行连续修改时的冲突返工。后续阶段按项目计划执行。

## 2026-12-22 桌面端全自动流程缺陷修复第三批（3.1～3.5）

按[修复计划](docs/implementation/desktop-automation-fix-plan.md)调整历史演练脚本和使用说明。生产 Worker 仍默认自动推进，没有新增命令行参数或环境变量。

- **3.1、3.2**　`scripts/p4_completed_task.py` 通过 `selected_verification()` 查询已选报告，只在报告不同或尚未选择时提交。演练自行处理发布，完成任务时不再排入新的发布作业，避免在备份后多出一条无法随完成报告补记的工作流。
- **3.2**　`services/hub-worker/runtime.py` 的内部启动函数增加 `enable_autopilot`。`scripts/p4_release.py` 和 `scripts/p4_build_resume.py` 启动的演练 Worker 都关闭四组自动处理器，已入队的自动作业仍能结束。每次创建 Release 都核对模型请求、正式验收和运行验证两份证据、数据库版本及三个服务加载的镜像。第三个任务在备份前保持 `active`。
- **3.3、3.4**　`scripts/p4_switch_check.py` 在正常停机前等待排队和执行中的工作流结束，保留强杀分支。`scripts/p5_repair_inputs.py` 要求普通修复先创建 `draft`，再手动启动并等待初始工作流完成。一键修复仍由 P6 脚本单独验证。
- **3.5**　[演示手册](docs/development/demo-workflow.md)和 [Desktop 手册](docs/development/p1-desktop.md)改为接入节点、绑定环境并等到上报后再提交需求。已生成 Release 后才绑定的环境可用「部署其他版本」手动建计划并预检。直连 HTTPS 可以部署，桌面端打开便签还需要安装时保存的 SSH 隧道配置。同步更新[项目计划](PROJECT_PLAN.md)。

**定向验证**

- WSL Ubuntu 24.04 以 root 运行 `P4_INTERRUPT_BUILD=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host --integrate`。临时项目 `p4-3aa85e746c51` 首版构建写盘后强杀 Worker，同一构建工作流恢复成功，未重复构建。三版分别通过 50、53、51 项正式检查，每版运行验证各有 12 次健康采样，三份 Release 均通过证据核对。构建盘回收 9 GiB。
- 备份后完成第三个任务 `b0a4e1149bb44a328f62af9ec206f2ff`。隔离还原准确识别出 `active` 到 `completed` 的差异，按原命令和原事件补记成功。重启还原库 Worker 后，三份完成报告、任务事件和工作流均未变化。
- 从还原库在本机部署三版。第二版模拟迁移响应丢失、前端创建失败和补建后进程中断，重新登记执行器后恢复成功。第三版显示“我的便签”，保留原数据，新增后共 5 条。另在迁移期间撤销审批，1.534 秒后确认进程退出，2.126 秒后 Hub 收到停止记录。重新审批后只恢复应用服务和健康检查，保留原迁移。整场演练退出码为 0。
- WSL 运行 `.venv/bin/python -X utf8 -B -m scripts.p4_switch_check` 通过。强杀后阻止切换，同版恢复后只有一次工作项就绪事件，正常停机检查通过，旧版排队工作流被拒绝启动。
- WSL 运行临时脚本 `PYTHONPATH=. .venv/bin/python -X utf8 -B -u .thesis-work/batch3_repair_check.py` 通过。使用隔离 PostgreSQL、DBOS 和托管 Git，复用 P6 的模拟构建、四阶段结果及节点上报，调用 P5 普通修复接口和预算演练。重复申请只创建一个草稿，手动启动后为 `active`，预算申请、批准和到期检查通过。维护分支从 A 修复到 C，主线保留 B，回合并草稿基于 B。三个未完成任务分别调用两次 `accept_items()`，每个任务只有一次报告选择事件，第二次调用不改变任务版本。临时脚本已移除。
- 补做 [P5 跨机复验](docs/acceptance/p5/repair.md#2026-12-22-第三批修复复验)。节点已加载同名 AppArmor 配置，`scripts/p4_node_release.py` 改为按演练编号生成专用配置名，并同步替换规则中的 `peer` 引用，结束时仅卸载本轮配置。同步更新 [Runner 手册](docs/development/p1-independent-runner.md#p4-演练的节点工具)。WSL 用临时 Git 索引打包当前源码，保留原暂存区。
- WSL 运行 `.venv/bin/python -X utf8 -B -m scripts.p4_node_tools` 和 `P5_REPAIRS=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host` 均退出 0。独立 Debian 13 节点的 A、B、C 分别通过 52、51、52 项正式检查。后端只重启一次。普通修复从 A 创建草稿，手动启动后合入维护分支并只上线 C，主线保留 B，回合并仍为草稿。两次搜索成功相隔 65.425 秒，两条故障均受托关闭。节点 10 项预留全部释放，WSL 回收 9 GiB，临时目录、服务、端口和挂载均已清理。
- 7 个 Python 文件通过 WSL 的 UTF-8 读取和 `compile()` 语法检查。核对两份桌面手册中的命令、参数、权限、界面名称及 18 个本地链接（含 5 个章节锚点）。`git diff --check` 通过。

**进行中、阻塞与下一步**　第三批五项修复及跨机复验已完成，无正在运行的演练，无已知阻塞。人工操作由代理受托执行。第四批后端补充验证、Windows Tauri 原生首次交付与二次升级实测未执行，下一步按第四批计划推进。

## 2026-12-22 桌面端全自动流程缺陷修复第二批（2.1～2.8）

按[修复计划](docs/implementation/desktop-automation-fix-plan.md)核对工作区已有实现，补齐第二批八项修复并完成定向验证。

- **2.1、2.2**　待办和故障页只在排查中允许快捷重启，进入观察期后说明禁用原因。自动修复在两个阶段均可发起，接口和两处按钮统一要求 `incident.respond`、`incident.request`、`task.command`、`project.manage` 和 `fact.archive`。
- **2.3、2.4**　人工测试打回时，在保存结论的事务中登记问题并安排返工。单开发沿用原会话，多 Agent 按被打回的组合找到来源工作项，清除旧候选选择，按依赖重新提交。保留历史合入，返工进度、未解决的问题和返工超限优先于待人工测试。当前控制版本和输入版本下，较新的成功作业、Run、合并或验收进展会清除旧错误。
- **2.5、2.6**　准备部署计划时用预检规则判断能否复用资源，保留合法的重任务槽和预览槽。点击「查看环境」会滚动到对应绑定并高亮约 2.5 秒，离开页面后清除跳转目标。
- **2.7、2.8**　待办和环境卡片展示脱敏后的目标、各开发项最近一次成功提交候选时的摘要和涉及路径。路径来自工作区操作、人工交还或分工范围。点击「查看代码差异」优先打开组合工作区，无查询权限时说明原因。环境卡片列出失败、部分应用、待首装清理、正在停止或已停止的计划与步骤，优先显示当前操作，成功升级后不再显示旧告警。

**自动验证**

- WSL `Ubuntu-24.04` 下运行 `uv run --locked --offline --no-sync python -B -m scripts.p6_autopilot_operations_check`。首次运行发现演练只注册了开发和合入处理器，修复任务完成后尚未进入发布完成阶段。为修复任务注册发布处理器，等待发布准备结束后重跑通过。观察期禁用重启，开发者和部署审批人均在待办看到修复不可用，直接请求均返回 403。项目负责人发起成功，重复提交返回同一任务，自动验收、合入和发布准备完成。
- 同环境运行 `uv run --locked --offline --no-sync python -B -m scripts.p6_autopilot_release_check` 通过。核对了单开发审批摘要和路径、保留两个为 0 的槽位、内存少 1 MiB 时恢复节点容量及对应预检结果。
- 另用临时脚本 `PYTHONPATH=. .venv/bin/python -B .thesis-work/second_batch_check.py` 和 `PYTHONPATH=. .venv/bin/python -B .thesis-work/second_batch_l3.py` 做专项检查。初次运行分别遇到测试预览记录标识冲突和等待计划超时，区分预览记录并修正临时归档清理权限后重跑通过。使用隔离 PostgreSQL、DBOS、托管 Git 和离线模型，模拟预览就绪、镜像构建与验收执行。单开发和多 Agent 打回各唤醒原会话，四项反馈齐全，重复提交只安排一次返工，旧合入记录保留。上限为 0 时显示 `rework_limit`。通过数据库事务内的失败记录验证，后续成功作业和三类业务进展均会清除旧报错。
- 专项部署检查使用本机真实 HTTPS 通道、`ArtifactStore` 和三份合成 OCI 归档，沿用原 `inspect_delivery()`。首次计划、保留较小槽位和硬配额回退的计划均通过 L3 预检。两条开发摘要及涉及路径与组合工作区 `agent-diff` 返回的实际文件一致。
- WSL 运行 `scripts.p1.check_public_contracts --export` 比对 Hub 定义，再运行 `scripts.p1.check_public_contracts`，Hub、Remote、Runner 均一致。13 个相关 Python 文件通过 UTF-8 语法检查。Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 并比对重新生成的内容，一致。Desktop 执行 `npm.cmd run build` 通过，共 140 个模块。
- Windows 使用 `playwright-cli --browser=msedge` 和模拟 Hub 响应检查实际 React 页面。验证五个环境中定位目标、高亮自动清除、两处审批卡片展开路径和跳转差异、观察期按钮、缺少权限时禁用、失败及未知步骤、部分应用、处理入口请求正确的计划、新操作与成功升级后隐藏旧失败。最终运行无控制台错误。临时检查脚本未入库。已核对工作区及 `git diff --check`。

**涉及文件**　后端涉及 `modules/operations/repair.py`、`modules/sync/inbox_queries.py`、`modules/integration/{human_tests,autopilot_completion,autopilot_rework,rework_sources}.py`、`modules/collaboration/{rework,task_stage}.py`、`modules/agent_runtime/context.py` 和 `modules/delivery/deployment_prepare.py`。协议与客户端涉及 `packages/contracts/p1/{inbox.py,hub-openapi.json}`、Desktop 生成类型、导航、任务页、待办、运维和环境卡片及样式。同步了上述两份 P6 演练脚本、[Desktop 手册](docs/development/p1-desktop.md)和[项目计划](PROJECT_PLAN.md)。

**进行中、阻塞与下一步**　第二批无未完成项或已知阻塞。未运行无关全量回归，未执行第三批历史演练适配和第四批 Windows Tauri 原生首次交付、二次升级实测。下一步按计划进入第三批。

## 2026-12-22 桌面端全自动流程缺陷修复第一批（1.1～1.6）

- **已完成（1.1：给 Hub Worker 补齐 L3 自动预检配置）**　按[桌面端全自动流程缺陷修复与收尾执行步骤](docs/implementation/desktop-automation-fix-plan.md)修改 `scripts/cloudhelm_stack.py` 的 `_start_hub()`：L3 模式下将 `CLOUDHELM_REMOTE_CA_FILE`、`CLOUDHELM_REMOTE_ARTIFACT_ROOT`、`CLOUDHELM_REMOTE_PORT` 写入 `common_runtime_env` 同步透传给 `hub-worker` 与 `hub-api`，并将 `remote-http` 通道启动与就绪等待提前到 `hub-worker` 之前，避免 Worker 启动初期消费历史 `release.prepare_deployments` 时因端口尚未监听而误报预检失败；同步核对 `scripts/p4_desktop.py`、`scripts/p5_desktop.py` 与 `scripts/stack_restore.py` 无额外遗漏。
- **已完成（1.2：任务暂停恢复后重新安排自动推进）**　在 `modules/workflow/autopilot.py` 新增 `task.resume_progress` 动作；在 `modules/collaboration/application.py` 的 `TaskApplication._execute()` 中 `persist_result()` 之后、同一数据库事务提交之前，为成功恢复的非内部任务入队 `task.resume_progress`；在 `modules/agent_runtime/autopilot_handlers.py` 实现并注册 `handle_resume_progress()`（并在 `modules/integration/autopilot_handlers.py` 抽取组合冲突、合并冲突与正式验收结果复用处理），按实时数据库状态续接初始启动（含 `pending` 与 `ready` 初始项）、协调器分工、多 Agent 就绪工作项（修正 `_ready_dev_targets()` 不再在 `require_depends_on=False` 时跳过已有 `idle` 会话的工作项，并按续跑上限控制）、候选组合与合并队列后续阶段，同时避免与已有活跃 Run 或未关闭等待项重复调度。
- **已完成（1.3：工作区人工交还确认后自动继续并解除与暂停状态的互锁）**　将 `modules/workspaces/handoff_input.py` 中 `confirm_handoff_input()` 的任务状态校验放宽为 `{"draft", "active", "paused"}`（`paused` 状态下仅确认输入有效而不擅自切换为 `active`）；为 `WorkspaceHandoffApplication`、`services/hub-api/runtime.py` 与 `services/hub-worker/engineering_runtime.py` 透传 `client`，在 `active` 非内部任务保存确认结果并写事件后的同一事务中入队 `task.resume_progress`；同步在 `apps/desktop/src/components/WorkspaceControlDrawer.tsx` 放开 `paused` 状态下的「确认交还输入」按钮，并在 `apps/desktop/src/components/InboxActionCard.tsx` 与 `apps/desktop/src/components/TaskAutoSummary.tsx` 当 `paused` 且 `input_status !== "valid"` 时禁用恢复按钮并给出操作指引。
- **已完成（1.4 & 1.5：修正最新 Release 排序与按环境修订匹配线上部署计划）**　在 `modules/sync/snapshot.py` 的 `delivery_objects()` 中，将 `releases` 与 `deployment_plans` 改为按 `created_at.desc(), <主键>.desc()` 返回，为 `release` 生成从 1 起递增的展示序号，并关联 `environment_revisions` 为 `plan` 填充执行修订号 `revision`（未登记执行时为 `0`）；在 `apps/desktop/src/types.ts`、`DeployHubPanel.tsx` 与 `components/CreatePlanModal.tsx` 改用服务端按创建时间倒序返回的 `GET /api/projects/{project_id}/releases` 作为最新 Release 来源和默认选中项，展示源提交短号与关联任务短 ID，去掉无意义的 `r0` 标记；在 `apps/desktop/src/components/EnvironmentDeployCard.tsx` 按 `status === "succeeded" && revision === currentEnvRevision` 精确匹配当前线上部署计划，切换计划时清空旧状态并在渲染 `<DeployedApp>` 前校验 `execution_revision === environment_revision`。
- **已完成（1.6：修正合入结果不明和发布步骤跳过时的阶段展示）**　在 `modules/integration/merge_execution.py` 遇到 `prepare`/`apply` 结果为 `unknown` 时，维持原有 `preparing`/`applying` 状态不变并在事务中向 `event_log` 写入 `integration.prepare_unknown` / `integration.apply_unknown` 事件；在 `modules/collaboration/task_stage.py` 识别当前尝试的未确认事件并返回 `needs_attention`（`kind="operation_unknown"`, `code="merge_operation_unknown"`），同时调整 `_completed_stage()` 顺序（先检查是否已存在任务对应 `releases` 记录，无 Release 时对非正常跳过的 `task.after_completed`/`task.after_release_check` 作业返回 `needs_attention`）；在 `apps/desktop/src/components/TaskAutoSummary.tsx` 按任务实际是否已生成 Release 展示“已完成发布打包”或仅展示“研发任务已完成”。
- **自动验证**
  - WSL `Ubuntu-24.04` 运行第一批专项定向验证脚本（隔离 PostgreSQL + 真实最小权限角色 + 真实 DBOS 全队列 + 真实 `serve_https` 与真实 `ArtifactStore` 归档，未替换 `inspect_delivery()`；`2026-12-22T01:10:48Z`～`2026-12-22T01:12:59Z`，2m36s）全部 10 项通过：覆盖 L3 进程启动顺序与 Worker 环境变量、真实 HTTPS+3 份真实 OCI 归档 L3 预检通过与 `/inbox.pending_approvals.readiness_ready=true`、创建后暂停再恢复自动完成、首轮结束后暂停再恢复无重复活跃 Run、运行中接管交还确认自动续推完成、暂停叠加交还先确认输入（保持 `paused` 不提前入队）再恢复完成、字典序更小但更新的 Release 排在 `/releases` 与 `/snapshot` 第 0 位、多版成功部署按 `environment_revision=2` 唯一匹配新计划、合入 `unknown` 记事件并进入 `needs_attention` 且真实 Git 核对后告警清除、发布步骤因 `permission_denied` 跳过且无 Release 时进入 `needs_attention`（正常跳过与已有 Release 时返回 `done`）。
  - WSL 运行 `py_compile`、`scripts.p1.check_public_contracts`（三份 OpenAPI 快照一致）、`scripts.p1.check_sync` 与 `git diff --check` 均通过。
  - Windows 本机运行 `npm run build`（`apps/desktop`，`tsc --noEmit && vite build`，139 模块）零错误、零警告通过。
- **未执行范围**　未开始第二批（2.1～2.8）、第三批（3.1～3.5）修改与第四批 Windows Tauri 原生窗口实机演练；此外运行既有 `scripts.p6_autopilot_check` 时场景 1、2、3a 通过，场景 3b 第 704 行因测试脚本本身在创建任务后未对 `cancel` 做 `resource_revision_conflict` 重试出现竞态报错，与本批改动无关。
- **涉及文件**　`scripts/cloudhelm_stack.py`、`modules/workflow/autopilot.py`、`modules/collaboration/{application,task_stage}.py`、`modules/agent_runtime/autopilot_handlers.py`、`modules/integration/{autopilot_handlers,merge_execution}.py`、`modules/workspaces/{handoff_input,handoffs}.py`、`modules/sync/snapshot.py`、`services/hub-api/runtime.py`、`services/hub-worker/engineering_runtime.py`、`apps/desktop/src/{types.ts,DeployHubPanel.tsx}`、`apps/desktop/src/components/{WorkspaceControlDrawer,InboxActionCard,CreatePlanModal,EnvironmentDeployCard,TaskAutoSummary}.tsx`、`PROJECT_PROGRESS.md`。
- **进行中、风险与下一步**　第一批 6 项修复已全部完成并通过定向自动验证，无阻塞项；下一步按修复计划推进第二批（2.1～2.8）。

## 2026-12-22 全自动流程改造阶段四（4.1～4.3）：后端全自动端到端验证、旧脚本适配与文档重写

- **已完成（4.1：后端全自动端到端验证脚本与基础回归）**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)新增 `scripts/p6_autopilot_check.py`，在单隔离 PostgreSQL + 真实最小权限角色 + 真实 DBOS 全队列 + 真实托管 Git 仓库 + 离线预设模型流 + 轻量构建/验收/发布验证与节点观察桩环境中，完整验证全部 4 个核心端到端场景：
  1. **单 Agent 全自动**：仅发 1 次 `POST /api/projects/{project_id}/reference-tasks`（免选源码与预算），零手动干预自动走完开发、入合并队列、三方集成、正式验收、无审查表直合、接受工作项并生成唯一完成报告进入 `completed`、静默内部发布验证（`is_internal = true`，在 `/snapshot` 隐藏）、生成不可变 `Release`、自动推导兼容配置并生成带 L3 绿灯预检的待批准 `DeploymentPlan`（暴露于 `/inbox.pending_approvals`，且绝不未经人工批准自动部署）。
  2. **多 Agent 协作与自动返工**：发 1 次 `collaboration_mode = "multi"` 需求，自动协调拆出前后端并行开工、自动组合入队，注入第 1 次正式验收失败后自动撤回失效条目并唤醒后端开发返工（`auto_rework_count = 1`），第 2 次通过后自动合入目标分支、接受全部 3 项必需工作项完成任务，并自动打包新 `Release` 与待批准升级计划。
  3. **边界与刹车验证**：验证暂停（`paused`）与取消（`cancellation` + `control_revision` 推进）即时刹停排队中的自动步骤；验证需求歧义（`human_decision`）、预算耗尽（`budget_exhausted`）与连续返工超限（`max_auto_rework_attempts = 1` → `rework_limit`）均自动停下并汇总至 `/inbox.task_attentions`；核对全程绝无未经人工审批的远端部署或服务重启。
  4. **故障自动调查与一键处置**：模拟机外 HTTP 503 触发故障后自动产出预设诊断并自动拉起运维 Agent 完成只读调查产出 `request_restart` 建议（汇总至 `/inbox.incident_actions`，且未自动批准重启）；调用一键重启接口 `restarts/quick-approve` 自动认领、确认通知、批准并经 Remote Agent 轮询签发有效许可；触发第 2 条故障后调用一键修复接口 `repair/quick-start` 自动建维护分支并直启，由后台全自动跑完修复任务至 `completed` 且主分支保持隔离。
- **已完成（4.3：适配旧演练脚本与重写使用说明）**
  - 更新 `scripts/p4_release_project.py`、`scripts/p4_switch_check.py` 与 `scripts/p4_sessions_fixture.py`，改为通过 `ReferenceTaskApplication(..., dbos_client=...)` 同事务直启任务，移除旧的“先建草稿再手动启动”两步调用。
  - 更新 `scripts/p4_release.py`、`scripts/p4_completed_task.py`、`scripts/p4_integrated.py` 与 `scripts/p5_repair_inputs.py`，移除合入前强制手填人工审查表（`ReviewMergeRequest`）步骤、兼容后台自动合入/自动接受工作项/自动完成与自动产出的 `Release`、校验内部发布验证草稿 `is_internal = true`，并简化部署批准调用省略手填 `expires_at`、兼容 `repair/quick-start` 直接启动后的活跃任务。
  - 用自然直白的简体中文重写 `docs/development/p1-desktop.md` 与 `docs/development/demo-workflow.md`，同步更新 `apps/desktop/README.md`、`docs/development/checks.md` 与 `PROJECT_PLAN.md`（修订 155）：协议版本统一更新为 `p1-hub-api-r23`，删除已淘汰的草稿启动、手动组合/销毁开发环境/入队/审查表/零预算草稿验证/手填内部修订号等旧步骤，补充「待办总览 + 4 主页 + 折叠设置与排障」和 `scripts.p6_autopilot_check` 验证入口说明。
- **自动验证**
  - WSL `Ubuntu-24.04` 运行 `uv run --locked --offline --no-sync python -B -m scripts.p6_autopilot_check`（`2026-12-21T22:31:06Z`～`2026-12-21T22:33:22Z`，2m39s）全部 4 个核心场景通过。
  - WSL 运行基础回归全部通过：`uv lock --check --offline`（49 包）、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub `p1-hub-api-r23` 160 路径 / 180 操作 / 377 模型，Remote 15 路径，Runner 13 路径均一致）、`scripts.p1.check_workspace_git`（22 项）、`scripts.p1.check_artifact_content`、`scripts.p1.check_database`（92 张业务表，API/Worker 各 11 项最小权限拒绝）、`scripts.p1.check_sync`（快照、分发回滚、并发去重、游标重置、权限复验与短窗口 SSE），以及全部新增/改动脚本的 `py_compile` 语法检查。
  - Windows 本机运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（139 模块，2.17s，零错误零警告）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（9/9 项单测通过）、全仓库 1115 个跟踪文件 UTF-8 编码校验及 `git diff --check` 均通过。
- **未执行范围**　按本次任务明确要求避免耗时较长的测试，未执行 4.2 的“真实空库 Hub + Worker + Windows Tauri 原生窗口手工走查与真实 Docker 三镜像构建/独立目标机部署实机演练”，也未重跑耗时的 Tauri 调试/安装程序全量编译（`cargo build --features custom-protocol`）；以上实机人工验收留待后续按需安排。
- **涉及文件**　`scripts/{p6_autopilot_check,p4_release_project,p4_release,p4_completed_task,p4_integrated,p4_switch_check,p4_sessions_fixture,p5_repair_inputs}.py`、`docs/development/{p1-desktop,demo-workflow,checks}.md`、`apps/desktop/README.md`、`PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`。
- **进行中、风险与下一步**　全自动流程改造计划（阶段一～四）的代码实现、后端端到端自动验证、桌面端构建与单测、旧脚本适配及文档更新已全部收口，无代码阻塞项；后续可按需提交当前 `dev` 改动，并在有空闲时间时按 [demo-workflow.md](docs/development/demo-workflow.md) 补做一次 Windows 原生桌面端实机走查。

## 2026-12-22 全自动流程改造阶段三（3.1～3.4）：桌面端待办中心与 4 主页重写

- **已完成（3.1：两层侧边导航、待办聚合同步与契约生成修复）**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)完成 3.1：
  - 修复 `apps/desktop/scripts/generate-agent-contract.mjs` 在导出名与 OpenAPI 模型名相同时产生自引用别名 `export type ProjectInbox = ProjectInbox` 的问题，重新生成 `apps/desktop/src/agent-contract.generated.ts`，并在 `apps/desktop/src/types.ts` 补齐 `ProjectInbox` 子项、`PrepareDeploymentResult`、`ProjectAutomationSettingsView` 与 `Deployment.latest_readiness` 类型。
  - 重排侧边导航（`apps/desktop/src/components/Sidebar.tsx`、`apps/desktop/src/lib/navigation.ts`、`apps/desktop/src/App.tsx`、`apps/desktop/src/components/CommandPalette.tsx`）：将原来的 11 个平级菜单收拢为 4 个日常主页（「待办总览」「研发任务」「发布与环境」「运维与故障」，连接后默认进入「待办总览」）与底部默认折叠的「设置与排障」区（项目自动化设置、模型配置、成员权限、GitHub Actions、合并队列与底层对象、操作核对、业务事件、连接与会话）。
  - 在 `apps/desktop/src/useHub.ts` 接入 `GET /api/projects/{project_id}/inbox`，刷新快照、收到 SSE 增量事件以及连接保活周期时自动更新待办与流水线进度，清理 `ReceiptCenter.tsx` 与 `EnvironmentProbes.tsx` 中的“请点刷新查看结果”提示。
- **已完成（3.2：首页「待办总览」）**　新增 `apps/desktop/src/InboxPanel.tsx`、`apps/desktop/src/components/PipelineStrip.tsx`、`apps/desktop/src/components/InboxActionCard.tsx`、`apps/desktop/src/components/InboxDeliveryCards.tsx` 与 `apps/desktop/src/components/MissingConfigForm.tsx`：
  - 顶部提供醒目的「新建需求」按钮与正在自动推进的任务进度条（展示 5 步流水线与实时说明，点击直达对应任务）。
  - 下方按优先级汇总线上故障处置（直接支持一键「批准重启后端」「发起自动修复」）、待批准部署（直接展示改动摘要、服务列表、数据库迁移判断、L3 自动预检结果与「批准部署」）、缺配置环境（仅展示新增必填参数与密钥槽位输入框，提交后直接生成计划）、需人工测试与卡住/暂停的任务卡片；无待办时显示清爽空状态。
- **已完成（3.3：极简「新建需求」与「研发任务」自动进度视图）**　重写 `apps/desktop/src/CreateTaskModal.tsx`、`apps/desktop/src/TaskPanel.tsx`，新增 `apps/desktop/src/components/TaskAutoSummary.tsx`，同步更新 `apps/desktop/src/components/ListPanes.tsx`、`apps/desktop/src/components/ReleasePreparation.tsx` 与 `apps/desktop/src/components/MergeTaskProgress.tsx`：
  - 「新建需求」弹窗主界面收拢为需求标题、目标说明和协作方式（单开发自动 / 多 Agent 自动协作）3 项，源码选择、预算修改与 JSON 声明折叠进「高级选项」，提交按钮改为「提交并开始开发」，未指定源码与预算时直接沿用项目默认配置并立即启动；若新项目尚未导入源码，给出快捷导入提示。
  - 「研发任务」主视图改为顶部 5 步横向进度条（启动 → 开发 → 验收 → 合入完成 → 准备发布），主体区优先展示停机提示条、需求目标、实时执行流/最新进展摘要、代码改动 Diff 预览、正式验收结论、费用进度与完成报告；将逐轮会话、工作区接管、全部报告、资源与底层排障收拢到底部可展开的「执行明细与人工干预」抽屉中，移除主路径上的旧手动按钮与“新建零预算草稿”暴露。
- **已完成（3.4：「发布与环境」「运维与故障」「项目自动化设置」、文案通顺化与前端分包）**　新增 `apps/desktop/src/DeployHubPanel.tsx`、`apps/desktop/src/components/EnvironmentDeployCard.tsx`、`apps/desktop/src/ProjectSettingsPanel.tsx` 与 `apps/desktop/src/components/IncidentDetailsSubsections.tsx`，重构 `apps/desktop/src/components/PlanApproval.tsx`、`apps/desktop/src/components/CreatePlanModal.tsx`、`apps/desktop/src/components/CreateDeliveryModal.tsx`、`apps/desktop/src/components/ProjectIncidents.tsx`、`apps/desktop/src/EventsPanel.tsx` 与 `apps/desktop/src/lib/status.ts`，并配置 `apps/desktop/vite.config.ts`：
  - 「发布与环境」以环境卡片为核心，集中展示节点在线状态、线上运行版本、最新 Release、健康探测和一键「打开已部署应用」；存在待批准计划时直接在卡片内展开变更对比和 L3 自动预检结果，选择快捷有效期（默认自动取 30 分钟内安全窗口，不暴露 ISO UTC 字符串）即可一键批准；「部署其他版本」改走 `prepare-deployment`，隐藏 `expected_environment_revision`、`expected_state_digest`、`config_revision_id` 等内部字段，缺配置时仅补填新增项；提供「接入新节点」与「绑定新环境」快捷入口。
  - 「运维与故障」独立为主页，第一屏直接呈现故障影响、预设诊断与运维 Agent 自动调查结论，并提供「批准重启后端」（`restarts/quick-approve`）与「发起自动修复」（`repair/quick-start`）两个主操作按钮，将原有 6 个子页签折叠进下方「排查详情与历史记录」。
  - 新增「项目自动化设置」页，支持读写项目默认协作方式、默认预算与币种、自动续跑上限、自动返工上限、故障自动调查预算、默认部署环境列表及项目默认源码。
  - 通顺改写 `lib/status.ts` 状态标签与错误说明，补充 `TASK_STAGE_LABELS`、`TASK_ATTENTION_LABELS` 与新阶段错误码；通过 `React.lazy` 与 `vite.config.ts` `manualChunks` 拆分前端代码包，消除主包超过 500 kB 的构建警告。
- **自动验证**
  - Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 通过。
  - Windows 运行 `npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，139 模块，1.72s）零错误、零警告通过；最大分包 `feature-delivery` 为 `187.61 kB`（gzip `55.36 kB`），主入口包 `116.75 kB`（gzip `35.59 kB`），已无 >500 kB 警告。
  - Windows 运行 `git diff --check` 通过。
- **未执行范围**　按本次任务要求未运行耗时较长的 Tauri 全量 Rust 构建（`cargo build --features custom-protocol`，本步未改动 `apps/desktop/src-tauri/` 源码）、原生桌面端实机交互联调或 WSL 端到端全自动演练（留待阶段四）。
- **涉及文件**　`apps/desktop/vite.config.ts`、`apps/desktop/scripts/generate-agent-contract.mjs`、`apps/desktop/src/{agent-contract.generated.ts,types.ts,useHub.ts,App.tsx,InboxPanel.tsx,CreateTaskModal.tsx,TaskPanel.tsx,DeployHubPanel.tsx,ProjectSettingsPanel.tsx,EventsPanel.tsx,ConnectionPanel.tsx}`、`apps/desktop/src/lib/{navigation.ts,status.ts}`、`apps/desktop/src/components/{Icons,Sidebar,CommandPalette,ListPanes,PipelineStrip,InboxActionCard,InboxDeliveryCards,MissingConfigForm,TaskAutoSummary,EnvironmentDeployCard,PlanApproval,CreatePlanModal,CreateDeliveryModal,ProjectIncidents,IncidentDetailsSubsections,ReleasePreparation,MergeTaskProgress,ReceiptCenter,EnvironmentProbes}.tsx`、`apps/desktop/src/styles/{shell,panels}.css`。
- **进行中、风险与下一步**　阶段三（3.1～3.4）已全部完成且无剩余阻塞；下一步按改造计划进入阶段四（端到端全自动验证、Windows 原生桌面端实测、旧演练脚本适配与手册更新）。

## 2026-12-22 全自动流程改造阶段二（2.1～2.3）：自动打包 Release、部署准备与「待我处理」聚合接口

- **已完成（2.1：隐藏内部发布验证任务与自动打包 Release）**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)完成 2.1：
  - `modules/integration/product_checks.py` 中的 `_resource_draft` 创建的发布验证资源草稿统一标记 `is_internal = true`，在 `modules/sync/snapshot.py` 的用户任务列表查询中自动隐藏；同步在 `modules/identity/authorization.py` 增加仅针对当前用户会话所建 `release-draft-*` 内部资源任务的受限作用域核对。
  - `modules/collaboration/application.py` 在 `CompleteTaskRequest` 将非内部且已有已合入记录的任务标为 `completed` 的同一事务内入队 `task.after_completed`；`modules/integration/check_execution.py` 在 `release_check` 落库 `succeeded` 的同一事务内入队 `task.after_release_check`（绑定项目级原命令 `command_id + "-project"`）。
  - 新增 `modules/delivery/autopilot_handlers.py` 并在 `services/hub-worker/runtime.py` 注册：`task.after_completed` 自动核对已合入的正式验收报告并启动 `release_check`；`task.after_release_check` 拿到核对好的构建、变体摘要、验收证据和运行配置自动调用 `create_release` 产出不可变 `Release`。同步在 `modules/collaboration/task_stage.py` 补齐任务完成后的发布准备阶段（`preparing_release`）及异常提示。
- **已完成（2.2：兼容配置推导、自动生成部署计划与简化批准）**　按改造计划完成 2.2：
  - 新增 `packages/contracts/p1/deployment_prepare.py` 与 `modules/delivery/deployment_prepare.py`，并在 `services/hub-api/routes_delivery.py` 开放 `POST /api/projects/{project_id}/environments/{binding_id}/prepare-deployment`：自动读取环境最新节点观察、上一版配置修订（首次部署时复用 Release 验证参数默认值与节点可用密钥引用）并比对新 Release 的 `parameter_contract` 与 `secret_reference_contract`；兼容时复用或新建配置修订、设置默认执行截止时间 `+4 小时`、生成或复用 `approval_pending` 计划并立刻执行且持久化只读 L3 预检结果（`deployment.readiness_checked`，同步在 `DeploymentView.latest_readiness` 暴露）；缺少新增必填参数或密钥槽位时不猜测，直接返回 `outcome = "config_needed"` 及精确的 `missing_parameters` / `missing_secret_slots` 供补充后重试。
  - `modules/delivery/deployment_application.py` 在新建 `Release` 成功的同一事务内入队 `release.prepare_deployments`；Worker 处理该步骤时遍历项目默认部署环境（未指定时覆盖项目下全部已绑定环境），对节点在线且空闲的环境自动准备待批准计划并保存 L3 预检结果。同步在 `database/permissions.py` 为 `cloudhelm_worker` 补齐 `environment_bindings.config_revision` 的最小更新权限。
  - 简化 `POST /api/projects/{project_id}/deployment-plans/{plan_id}/approvals`：`ApproveDeploymentPlanRequest.expires_at` 改为可选，未传时由 `modules/delivery/deployment_control.py` 自动计算为 `min(plan.start_before, now + 30 分钟, 当前审批人会话到期前 1 分钟)`。
- **已完成（2.3：「待我处理」聚合查询接口与契约同步）**　按改造计划完成 2.3：
  - 新增 `packages/contracts/p1/inbox.py`、`modules/sync/inbox_queries.py`，并在 `modules/sync/application.py` 与 `services/hub-api/routes_sync.py` 新增 `GET /api/projects/{project_id}/inbox`：在单个 `REPEATABLE READ` 只读事务内汇总 `running_pipelines`、`pending_approvals`（含改动摘要、服务列表、数据库迁移判断与最新预检结论）、`config_needed`、`incident_actions`、`task_attentions`、`human_tests` 与待办总数 `action_required_count`。
  - 同步更新 `packages/contracts/p1/hub-openapi.json`（`p1-hub-api-r23`，160 路径 / 180 操作 / 377 模型）、`apps/desktop/src-tauri/src/security.rs` 路由白名单及单测，以及 `apps/desktop/scripts/generate-agent-contract.mjs` 与 `apps/desktop/src/agent-contract.generated.ts`（新增 `ProjectInbox` 类型导出）。
- **自动验证**
  - WSL Ubuntu 24.04 运行新增定向脚本 `scripts.p6_autopilot_release_check`（单隔离 PostgreSQL + 真实最小权限角色 + 真实 DBOS 队列 + 轻量构建/发布验证与节点观察桩，无 Docker 构建与远端 SSH）通过：验证内部发布验证草稿标为 `is_internal = true` 且不出现在 `/snapshot`、单次提需求后零手工干预自动走到 `Release` 与在线环境的 `DeploymentPlan` + `latest_readiness.ready = true`（自动跳过离线环境）、不传 `expires_at` 一键批准部署且有效期受安全上界约束、不兼容升级准确返回 `config_needed` 缺失参数与缺失密钥槽位并进入 `/inbox.config_needed`、仅补填缺失项后生成计划并转入 `/inbox.pending_approvals`，以及 `/inbox` 聚合暂停任务与线上故障并拦截外部用户（HTTP 403）。
  - WSL 运行 `scripts.p1.check_database`（92 张业务表，API/Worker 各 11 项最小权限拒绝）、`scripts.p1.check_sync`、`scripts.p1.check_public_contracts`（三份 OpenAPI 均一致）及全部改动 Python 文件 `py_compile` 均通过。
  - Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check`、`cargo test --locked --offline`（9 项 Rust 路由与桥接单测）及 `git diff --check` 均通过。
- **未执行范围**　按本次任务要求未运行耗时较长的真实 Docker 三镜像构建、真实四阶段容器验收、独立目标机 Remote Agent 实机部署、Desktop 前端全量构建或原生桌面端实测，也尚未开始阶段三（3.1～3.4）的桌面端页面重写。
- **涉及文件**　`database/permissions.py`、`modules/identity/authorization.py`、`modules/collaboration/{application,task_stage}.py`、`modules/integration/{product_checks,check_execution}.py`、`modules/delivery/{autopilot_handlers,deployment_prepare,deployment_control,deployment_queries,deployment_application}.py`、`modules/sync/{inbox_queries,application}.py`、`packages/contracts/p1/{delivery_requests,delivery_records,deployment_prepare,inbox,hub-openapi.json}`、`services/hub-api/{routes_delivery,routes_sync,runtime}.py`、`services/hub-worker/runtime.py`、`apps/desktop/src-tauri/src/security.rs`、`apps/desktop/scripts/generate-agent-contract.mjs`、`apps/desktop/src/agent-contract.generated.ts`、`scripts/p6_autopilot_release_check.py`。
- **进行中、风险与下一步**　阶段二（2.1～2.3）已全部完成且无剩余阻塞；下一步按改造计划进入阶段三（3.1～3.4，重写桌面端导航、首页待办总览、研发任务、发布与环境及运维故障主视图）。

## 2026-12-21 全自动流程改造 1.4 与 1.5：自动合入完成、故障自动只读调查与一键处置接口

- **已完成（1.4：验收全过自动合入与自动完成任务）**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)完成 1.4：
  - 移除合入前的强制人工审查限制：更新 `modules/integration/merge_queue.py`、`modules/integration/merge_execution.py` 和 `modules/integration/merge_validity.py`，只要队首集成提交对应的正式验收报告有效且失败数为 `0`（`view.usable` 且 `len(failed_check_ids) == 0`），即可直接合入并在后续完成与发布流程中通过校验；若有人主动提交了 `changes_requested` 审查意见，仍继续阻止合入。
  - 接通正式验收通过自动合入与合入后自动完成：新增 `modules/integration/autopilot_completion.py` 并在 `modules/integration/autopilot_handlers.py` 接线：
    - `task.after_final_check` 在正式验收全项通过后自动调用 `MergeQueueApplication.advance(action="merge", verification_report_id=...)` 合入目标分支。
    - `_finish_apply` 确认 `outcome == "merged"` 后在同一事务内入队 `task.after_merge_applied`，依次自动选中验收报告、逐项接受本次合入覆盖的全部必需工作项，并在不要求人工测试且无未结束写操作时调用 `complete_task` 生成唯一只读完成报告，把任务标为 `completed`。
    - 若任务策略明确要求人工测试，合入并接受工作项后自动停住等待测试人员提交结论；在 `HumanTestApplication.conclude` 提交 `passed`/`skipped` 及 `services/hub-worker/engineering_previews.py` 确认隔离预览停止释放资源后，同事务入队 `task.after_human_test` 自动完成任务。
  - 完善 `modules/collaboration/task_stage.py`：补齐 `human_test_gate_unresolved` / `human_test_not_current`、`writes_unsettled` 和 `rework_unresolved` 的阶段与停机提示，避免合入后被阻塞时仍一直显示“正在完成”。
- **已完成（1.5：故障自动只读调查与一键处置接口）**　按改造计划完成 1.5：
  - 故障建单自动只读调查：在 `modules/operations/incident_store.py`、`incidents.py`、`sampling.py`、`drift.py`、`workflows.py`、`modules/delivery/target_facts.py`、`remote_application.py` 与 `remote_http.py` 透传只做事务内入队的 `DBOSClient`，新故障写 `opened` 落库并保存预设诊断后，在同一事务内入队 `incident.auto_investigate`。新增 `modules/operations/autopilot_handlers.py` 并在 `services/hub-worker/runtime.py` 注册，自动核对故障关联的线上版本、项目 `incident_investigation_budget_amount > 0` 和可用默认模型后拉起运维 Agent 做一轮只读调查。同步补齐 `database/permissions.py` 中 `cloudhelm_worker` 所需最小权限、`modules/operations/investigation.py` 的运行角色核对，以及 `modules/identity/authorization.py` 仅针对当前故障命令绑定的专属调查任务的受限作用域核对。
  - 一键批准重启后端（`POST /api/projects/{project_id}/incidents/{incident_id}/restarts/quick-approve`）：在 `modules/operations/application.py` 新增事务内辅助 `ensure_claimed_and_acknowledged_in_uow`，在 `modules/operations/restart.py` 和 `services/hub-api/routes_restart.py` 实现单事务自动补齐故障认领、确认已送达的未确认通知、创建并批准后端重启请求（统一校验人工会话、`incident.respond` 和 `deployment.approve`），并在 `modules/operations/restart_remote.py` 的许可签发复核中同步校验 `incident.respond` 与 `deployment.approve`。
  - 一键发起线上修复（`POST /api/projects/{project_id}/incidents/{incident_id}/repair/quick-start`）：在 `modules/operations/repair.py`、`repair_source.py` 和 `services/hub-api/routes_repair.py` 实现单次请求自动补齐故障认领与通知确认、核对线上运行版本与构建提交、使用项目默认预算与协作方式创建修复任务、建立维护分支并在同一事务内直接启动任务交给阶段一自动流水线。
  - 同步更新 `packages/contracts/p1/{restart,repair,hub-openapi.json}`（Hub `p1-hub-api-r23`，158 路径 / 178 操作 / 366 模型）与 `apps/desktop/src-tauri/src/security.rs` 路由白名单及单测。
- **自动验证**
  - WSL Ubuntu 24.04 运行新增定向脚本 `scripts.p6_autopilot_completion_check`（单隔离 PostgreSQL + 真实最小权限角色 + 真实 Git 目标分支更新 + 真实 DBOS 队列 + 轻量构建/验收桩，无 Docker 构建）全部通过，覆盖 5 项场景：单开发零人工干预全自动合入并生成唯一完成报告（`review_id=null`）、多工作项自动协调组合合入并接受全部 3 个必需工作项完成、显式人工测试门禁合入后准确停住并在测试人员提交 `skipped` 后自动完成、显式 `changes_requested` 审查仍拒绝合入（`integration_review_required`），以及存在未结束写操作意图时准确拒绝自动完成（`writes_unsettled`）。
  - WSL 运行新增定向脚本 `scripts.p6_autopilot_operations_check`（同上轻量隔离环境，无 Docker 构建）全部通过，覆盖 4 项场景：机外 HTTP 503 自动建单并自动拉起运维 Agent 完成只读调查产出 `request_restart` 建议、项目自动调查预算设为 `0` 时准确跳过（`incident_auto_investigation_disabled`）、一键批准重启后端拦截无 `deployment.approve` 的开发者（403）并由 `deployment_approver` 一次完成认领/确认通知/批准且通过 Remote Agent 许可签发复核，以及一键发起线上修复自动认领/确认通知/建维护分支并由阶段一自动流水线跑完修复任务至 `completed`。
  - WSL 运行 `scripts.p1.check_database`（92 张业务表，API/Worker 各 11 项最小权限拒绝）、`scripts.p1.check_public_contracts`（三份 OpenAPI 均一致）与全部改动 Python 文件 `py_compile` 均通过。
  - Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check`、`cargo test --locked --offline`（9 项 Rust 路由与桥接单测）及 `git diff --check` 均通过。
- **未执行范围**　按本次任务要求未运行耗时较长的真实 Docker 三镜像构建、真实四阶段容器验收、独立节点部署演练、Tauri 客户端打包或原生桌面端实测，也尚未开始阶段二（2.1～2.3）的发布准备自动化与 `/inbox` 聚合接口。
- **涉及文件**　`database/permissions.py`、`modules/identity/authorization.py`、`modules/collaboration/task_stage.py`、`modules/integration/{merge_validity,merge_queue,merge_execution,autopilot_completion,autopilot_handlers,human_tests,human_test_wiring}.py`、`modules/operations/{incident_store,incidents,sampling,drift,investigation,workflows,application,restart,restart_remote,repair,repair_source,autopilot_handlers}.py`、`modules/delivery/{target_facts,remote_application,remote_http}.py`、`packages/contracts/p1/{restart,repair,hub-openapi.json}`、`services/hub-api/{runtime,routes_restart,routes_repair}.py`、`services/hub-worker/{runtime,engineering_previews}.py`、`apps/desktop/src-tauri/src/security.rs`、`scripts/{p6_autopilot_completion_check,p6_autopilot_operations_check}.py`。
- **进行中、风险与下一步**　阶段一（1.1～1.5）已全部完成且无剩余阻塞；下一步按改造计划进入阶段二 2.1（隐藏内部发布验证任务并自动打包不可变 Release）。

## 2026-12-21 全自动流程改造 1.3：自动组合、自动清开发环境、自动入队、自动构建验收与自动返工

- **已完成**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)完成 1.3：
  - 接入 4 处同事务自动推进触发点：
    - `modules/integration/composition_runtime.py`：`execute_composition` 在落库 `ready` 或 `blocked` 组合结果的同一事务中入队 `task.after_composition`。
    - `modules/integration/merge_queue.py` 与 `modules/integration/merge_execution.py`：`MergeQueueApplication` 接入 `DBOSClient`，`_finish_prepare` 在落库 `awaiting_evidence` 或 `conflict` 的同一事务中入队 `task.after_merge_prepared`。
    - `modules/workspaces/development_application.py` 与 `modules/workspaces/development_receipts.py`：新增 `notify_disposed` 回调，在开发环境确认 `disposed` 落库的同一事务中入队 `task.after_dev_env_disposed`。
    - `modules/integration/product_checks.py` 与 `modules/integration/check_execution.py`：`start_check` 支持 Worker 端传入同发起人的项目级授权身份 `project_actor`；`_report_result` 将 `unknown` / `not_run` 验收报告准确标为 `unknown`；`execute_check` 在 `final_check` 落库终态的同一事务中入队 `task.after_final_check`。
  - 新增 `modules/integration/autopilot_rework.py` 与 `modules/integration/autopilot_handlers.py`，并在 `services/hub-worker/runtime.py`、`services/hub-worker/engineering_runtime.py` 与 `modules/agent_runtime/autopilot_handlers.py` 完成接线：
    - 候选交齐后自动流转：单开发交出有效候选后自动入合并队列；多工作项模式在 `integration` 依赖全齐后自动发起组合，组合 `ready` 后自动入合并队列；若上游返工更新了候选导致下游已提交项依赖过时，自动刷新依赖并唤醒下游核对重提。
    - 队首清理空闲开发环境与启动正式验收：队首进入 `awaiting_evidence` 后检查任务关联的未销毁开发环境；无人工接管且无未完成操作时自动发起 `dispose`，确认销毁后再自动调用 `start_check(..., FinalCheckRequest)`；若存在人工接管或 `unknown` 开发操作则立即停住。
    - 冲突与验收失败自动返工：组合冲突（`candidate_file_conflict` / `candidate_path_not_allowed`）、合并队列 `conflict`、`final_check` 有失败用例或构建失败（`final_build_failed`）时，在项目 `max_auto_rework_attempts` 上限内自动撤回失效队列条目、定位责任开发工作项并携带结构化冲突路径或失败检查项唤醒对应开发 Session；达到返工上限时撤回失效队列条目并停住；遇到任何 `unknown` 结果时保持现场不撤回、不返工并停住通知用户。
  - 完善 `modules/collaboration/task_stage.py`：排除正常流水线依赖/组合等待状态不被误判为阻塞，补充 `auto_rework_limit_reached`（`rework_limit`）、开发环境或验收 `unknown`（`operation_unknown`）和权限不匹配等停机提示，避免正在自动返工或排队处理时被旧失败记录误覆盖。
- **自动验证**
  - WSL Ubuntu 24.04 运行新增定向脚本 `scripts.p6_autopilot_integration_check`（单隔离 PostgreSQL + 真实最小权限角色 + 真实 Git 组合/三方合并/冲突 + 真实 DBOS 队列 + 轻量构建/验收桩）全部通过，覆盖 7 项场景：单开发自动入队并在清理空闲开发环境后完成正式验收（走完 5 条真实 DBOS 队列）、人工接管期间保护开发环境不销毁、多工作项自动组合并在首次验收失败后精准返工修复通过、多工作项组合冲突自动唤醒越界开发修复、真实 Git 三方合并冲突自动撤回并带冲突路径返工修复、连续失败达到 `max_auto_rework_attempts` 上限后撤回条目并准确停住（`rework_limit`），以及验收结果 `unknown` 保持现场不撤回不返工（`operation_unknown`）。
  - WSL 运行 `scripts.p1.check_public_contracts`（三份 OpenAPI 均一致，Hub `p1-hub-api-r23`）和全部改动 Python 文件 `py_compile` 语法检查通过。
  - Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `git diff --check` 均通过。
- **未执行范围**　本步聚焦 1.3 集成编排与返工链路，未接入 1.4 的验收全过自动合入与自动完成任务，也未在本次定向检查中执行耗时较长的真实 Docker 三镜像构建、真实四阶段容器验收或桌面端窗口实测。
- **涉及文件**　`modules/integration/{autopilot_rework,autopilot_handlers,composition_runtime,merge_queue,merge_execution,product_checks,check_execution}.py`、`modules/workspaces/{development_application,development_receipts}.py`、`modules/agent_runtime/autopilot_handlers.py`、`modules/workflow/autopilot.py`、`modules/collaboration/task_stage.py`、`services/hub-worker/{engineering_runtime,runtime}.py`、`scripts/p6_autopilot_integration_check.py`。
- **进行中、风险与下一步**　1.3 无剩余阻塞，下一步按改造计划进入 1.4（移除合入前强制人工审查限制、验收全过自动合入与自动完成任务）。

## 2026-12-21 全自动流程改造 1.2：建任务直启、自动分工开工与跨轮自动续跑

- **已完成**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)完成 1.2：
  - 改造 `POST /api/projects/{project_id}/reference-tasks` 与 `ReferenceTaskApplication`：`source_operation_id`、`budget`、`collaboration_mode` 均改为可选，未传时在同一数据库事务中自动取项目最新有效源码、默认预算和默认协作方式；注册输入、创建任务、绑定初始输入后直接调用 `start_task_in_uow` 启动，任务建完即进入 `active` 并入队初始工作流（保留同键幂等重放）。
  - 改造 `advance_initial`：初始工作项更新为 `ready` 时（排除内部资源任务与故障调查任务），在同一事务中入队 `task.start_initial`。
  - 新增 `modules/agent_runtime/autopilot_handlers.py` 并在 Hub Worker 注册 `task.start_initial` 与 `task.after_agent_run` 处理器：
    - `task.start_initial`：`single` 模式自动用项目默认模型配置创建开发 Session 并启动首轮 Run，`multi` 模式自动启动协调 Agent；同步为 `cloudhelm_worker` 补齐 `workspaces` 插入权限，并在 `TaskAgentApplication` 支持按 `worker` 角色核对数据库就绪状态。
    - `task.after_agent_run`（由 `AgentRuntimeApplication._finish()` 与候选冻结完成 `finish_candidate` 在各自数据库事务末尾触发）：
      - 协调 Agent 返回 `agent_plan_ready` 时，自动调用 `set_work_plan` 校验并保存分工，紧接着一次性启动全部无前置依赖阻塞的开发工作项；返回 `agent_human_decision_required` 时停止自动推进，在 `TaskView.attention` 中完整展示协调选项（上限 512 字符）。
      - 开发 Agent 遇到 `agent_continue_required`、`turn_limit_reached` 或 `agent_run_deadline_exceeded` 时，在未取消、无预算不足、无连续无进展且未超过项目 `max_auto_continue_rounds` 上限时，自动排队下一轮开发 Run。
      - 上游开发项交出有效候选并解除下游依赖等待时，自动唤醒已变为 `ready` 的下游开发工作项开工。
  - 完善 `modules/collaboration/task_stage.py`：补齐 `model_budget_exhausted` 等预算停止码识别，并结合最新有效 `autopilot_jobs` 终态准确生成续跑超限、预算不足、未配默认模型、分工校验未通过和权限变更的 `needs_attention` 提示；同步更新 `packages/contracts/p1/hub-openapi.json`。
- **自动验证**
  - WSL Ubuntu 24.04 运行 `scripts.p1.check_database`（92 表，API/Worker 各 11 项最小权限拒绝）、`scripts.p1.check_public_contracts`（三份 OpenAPI 一致，Hub `p1-hub-api-r23`）和 `scripts.p6_autopilot_foundation_check` 全部通过。
  - WSL 运行新增定向脚本 `scripts.p6_autopilot_dev_check`（单隔离 PostgreSQL + 真实 DBOS 队列 + 离线预设模型流）全部通过，覆盖 9 项场景：免选源码/预算直接启动与幂等重放、单人直跑跨轮续跑至交出有效候选、双人有依赖分工并由上游候选自动解锁下游交付双候选、双人无依赖分工一次性并发开工交付双候选，以及需求歧义、连续无进展、预算耗尽、连续续跑超上限、手动暂停与取消的即时刹停。
  - Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `git diff --check` 均通过。
- **未执行范围**　本步聚焦 1.2 自动开发与刹停链路，未接入 1.3～1.5 的自动组合、自动清理开发环境、自动入合并队列、自动验收/返工与合入完成，也未执行真实外网模型调用或桌面端窗口实测。
- **涉及文件**　`database/permissions.py`、`packages/contracts/p1/{reference_requests.py,hub-openapi.json}`、`modules/projects/source_commands.py`、`modules/collaboration/{lifecycle_commands,reference_inputs,step_commands,application,task_stage}.py`、`modules/agent_runtime/{task_entry,application,autopilot_handlers}.py`、`modules/workspaces/application.py`、`services/hub-api/{runtime,routes_engineering}.py`、`services/hub-worker/{runtime,engineering_runtime}.py`、`scripts/{p6_autopilot_foundation_check,p6_autopilot_dev_check}.py`。
- **进行中、风险与下一步**　1.2 无剩余阻塞，下一步按改造计划进入 1.3（自动组合、自动清理开发环境、自动入合并队列、自动构建验收与自动返工）。

## 2026-12-21 全自动流程改造 1.1：项目默认配置与自动推进底座

- **已完成**　按[桌面端与后台全自动流程改造计划](docs/implementation/desktop-automation-plan.md)完成 1.1：
  - 在 `projects` 表补齐 7 项默认自动化配置字段（默认预算 `10`、币种 `USD`、默认协作方式 `single`、自动续跑上限 `8`、自动返工上限 `3`、故障自动调查预算 `2`、默认部署环境列表 `[]`），在 `ProjectView` 中暴露 `automation`，并新增读写接口 `GET/POST /api/projects/{project_id}/automation-settings`（含版本号冲突、环境绑定归属和 `project.manage` 权限校验）。
  - 在 `tasks` 表增加 `is_internal` 与 `collaboration_mode` 字段，`SyncSnapshot` 默认过滤 `is_internal = true` 的内部资源任务；新增 `modules/collaboration/task_stage.py`，在 `TaskView` 中补齐用户可读的当前阶段 `stage` 与等待/卡住提示 `attention`。
  - 新增 `cloudhelm.autopilot_jobs` 表与 `modules/workflow/autopilot.py`，提供事务内幂等入队函数 `enqueue_autopilot(uow, client, action, subject_id, source_command_id, dedupe_key)` 与统一入口检查（核对任务状态、暂停/取消标志、人工接管状态、原触发者当前权限、权限版本和输入有效性，不满足时静默跳过），并在 Hub Worker 注册独立 `autopilot` 队列的 `workflow.autopilot.v1` 工作流。
  - 同步更新 `database/migrations/hub_baseline.sql`（92 张业务表）、`database/permissions.py`、工作流应用版本 `cloudhelm-hub/0.11.0`、Hub 接口协议 `p1-hub-api-r23`、Hub OpenAPI 快照（156 路径 / 176 操作 / 364 模型）以及 Desktop Rust 路由白名单和前端类型。
- **自动验证**
  - WSL Ubuntu 24.04（Python 3.12.13、PostgreSQL 16.13、Docker 29.1.3）运行 `uv lock --check --offline`、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（三份 OpenAPI 均匹配）、`scripts.p1.check_workspace_git`（22 项）、`scripts.p1.check_artifact_content`、`scripts.p1.check_database`（92 表，API/Worker 各 11 项最小权限拒绝）、`scripts.p1.check_sync` 全部通过。
  - WSL 运行定向脚本 `scripts.p6_autopilot_foundation_check` 通过：核对项目自动化配置读写与权限/冲突拒绝、内部任务快照过滤、任务 `stage`/`attention` 推导、`workflow_inventory` 启动预检兼容、真实 DBOS 队列执行且同 `dedupe_key` 严格只执行一次、同键异参冲突拒绝，以及暂停、人工接管、取消、角色撤销（权限版本变化）、账号禁用、输入失效 6 种刹停路径均静默跳过。
  - Windows 运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`、`cargo test --locked --offline`（9 项）与 `cargo build --locked --offline --features custom-protocol` 全部通过。
- **未执行范围**　本步仅完成 1.1 底座与接口契约，未接入 1.2～1.5 具体业务自动触发器，也未执行桌面端原生窗口联调或端到端模型实测。
- **涉及文件**　`database/migrations/hub_baseline.sql`、`database/permissions.py`、`modules/projects/{tables,commands,queries}.py`、`modules/collaboration/{tables,lifecycle_commands,queries,task_stage}.py`、`modules/sync/snapshot.py`、`modules/workflow/{tables,version,preflight,autopilot}.py`、`packages/contracts/p1/{projects,identity_contracts,identity_requests,identity_results,task_requests,task_results,commands,hub-openapi.json}`、`services/hub-api/{contracts,routes_projects}.py`、`services/hub-worker/runtime.py`、`apps/desktop/`、`docs/development/p1-hub.md`、`scripts/p6_autopilot_foundation_check.py`。
- **进行中、风险与下一步**　1.1 无剩余阻塞，下一步按改造计划进入 1.2（创建任务直接启动、自动分工开工与跨轮自动续跑）。

## 2026-12-21 P5-13～15 外部集成、独立 Runner 交接、原生窗口联验与阶段总结

- **已完成**　软件升至 `0.34.0`，Hub 接口 `p1-hub-api-r22`，Remote 接口与 DBOS 应用均为 `0.10.0`，沿用 `0001_hub_baseline`（91 张表）从空库安装。接通 GHCR 节点按摘要拉取与双模式容器核对、GitHub Actions 关联/触发/恢复盘点及 Desktop 面板、双机独立 Runner 断线核对与跨机重建工作区、P5 原生窗口联验及阶段报告。同步更新[支持矩阵](docs/acceptance/support-matrix.md)、[P5 执行计划](docs/implementation/p5-operations-plan.md)和[项目计划第 154 版](PROJECT_PLAN.md#p5-持续运维)。
- **问题修复**　同步修复审查与实测发现的 5 处问题：
  - GHCR 下载异常和进程强杀后残留 `.part` 临时文件未清理的问题；
  - GitHub Actions 单次触发重复写审计及角色权限复用问题；
  - `SyncSnapshot.available_actions` 上限从 20 提高到 32，解决同时兼任项目负责人与 `developer`（共 21 项权限）拉取快照报 HTTP 500；
  - Actions 弹窗在断网或失权时防卡死，以及提交时的界面防闪现处理；
  - SSH 子进程设置 `stdin=DEVNULL` 防止无输入挂起，并补齐 `check_sync` 的预览测试运行时。
- **GHCR 验证**　私有测试仓库 `ChaceQC/cloudhelm-p5-lab-20261221` 实网运行 `50736019272` 与 `50747251827` 均通过推送和只读拉取核对。WSL Ubuntu 24.04 运行 `scripts.p5_ghcr_check`、`scripts.p5_ghcr_node_check`、`scripts.p4_archive_check` 全部通过。真实 Docker 检查 `scripts.p5_ghcr_docker_check` 在 WSL `29.1.3`（`oci_manifest`）和独立 Debian 13 `26.1.5+dfsg1`（`oci_config`）双端通过，详见[外部集成验收](docs/acceptance/p5/integrations.md)。
- **GitHub Actions 验证**　独立 Debian 13 节点直连实网完成 P5-14a 只读关联（`50736019272` 匹配、`50735694252` 与 `50731201607` 拒绝）和 P5-14b 触发反查（`actions-62c0d8c410ca47a38373d406790c52dc` 查回 `50747251827` 成功）。WSL 运行 `scripts.p5_actions_check` 与 `scripts.p5_actions_hub_check` 均通过。Windows 原生窗口 `0.34.0`（Edge WebView2 `159.0.4402.72`）走通关联、断网模拟、反查刷新和退登联调，见[外部集成验收](docs/acceptance/p5/integrations.md)。
- **独立 Runner 验证**　Debian 13 与 WSL 双机运行 `scripts.p5_runner_trial` 退出 `0`，核对拒绝超限申请、强杀控制器后查回原容器与序号 `3`、停止回收及跨机按锁定提交重建工作区并拒绝旧写入版本，详见[双机 Runner 演练](docs/acceptance/p5/runner.md)。
- **原生窗口与数据库增长**　在真实空库 PostgreSQL 16.13、`0.34.0` Hub API、真实 HTTPS 接收端与 Windows 原生窗口走通第一场（认领、确认收到、恢复后关闭、核对 4 条真实通知）与第二场（停机预设诊断、容器日志与指标、窗口内申请并批准重启、搜索故障修复、排队与预算页签），详见[原生窗口记录](docs/acceptance/p5/desktop.md)。Hub 数据库由初始化 `12,909,591` 字节增至 `13,982,743` 字节（+`1,073,152` 字节），控制台错误、警告与本轮本地命令暂存表均为 `0`。另记录一次 `0.34.0` 跨机复跑第一场在 `unlink` 时因 SSH 标准输入阻塞超时中止，修复 `stdin=DEVNULL` 后已完成临时环境清理。
- **基础回归**　WSL 运行 `uv lock --check --offline`、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 155 路径 / 174 操作 / 360 模型、Remote 15、Runner 13）、`scripts.p1.check_workspace_git`（22 项）、`scripts.p1.check_artifact_content`、`scripts.p1.check_database`（91 表）与 `scripts.p1.check_sync` 全部通过。Windows 运行 `node scripts/generate-agent-contract.mjs --check`、`npm.cmd run build`、`cargo test --locked --offline`（9 项）与 `cargo build --locked --offline --features custom-protocol` 全部通过。
- **涉及文件**　`modules/delivery/`、`modules/integration/`、`modules/identity/policy.py`、`modules/workflow/`、`database/`、`packages/contracts/`、`services/hub-api/`、`services/remote-agent/`、`apps/desktop/`、`scripts/p5_*.py`、`scripts/p4_*.py`、`scripts/p1/check_sync.py`、相关开发手册、四份 P5 验收记录、[支持矩阵](docs/acceptance/support-matrix.md)及计划。
- **进行中、风险与下一步**　P5-01～15 阶段开发与受托验收无剩余阻塞。本阶段审批与窗口步骤由代理受托执行，独立人工验收、生产通知渠道、真实模型扣费、节点直连真实 GHCR 部署完整便签应用、`runner/v1` 断网、双端安装包、24 小时容量测试及最终研究报告均未执行，留待 P6，详见[P5 阶段报告](docs/acceptance/p5/README.md)。下一步待项目所有者确认后转入 P6。

## 2026-12-21 P5-13a 核对 GHCR 返回的上传路径

- **已完成**　独立私有仓库用分开的发布和核对作业测试 20,480 字节合成 OCI 归档。第一次发布在创建会话后报 `ghcr_location_rejected`。第二次只记录地址格式，确认 GHCR 返回同仓库的 `blobs/upload/`。已更新 [Registry 客户端](modules/delivery/ghcr_registry.py)、[离线检查](scripts/p5_ghcr_check.py)和[使用说明](docs/development/p5-ghcr.md)。
- **验证与下一步**　WSL Ubuntu 的 `.venv/bin/python -B -m scripts.p5_ghcr_check` 通过，覆盖单复数路径和跨仓库拒绝。前两次实网运行均未上传镜像层。下一步用修订后的客户端实测推送和只读下载。尚未验证实网下载和独立节点使用情况。

## 2026-12-21 P5-13、14 接入两种外部服务的客户端

- **已完成**　从 `dev / 7739169` 接续[第 153 版计划](PROJECT_PLAN.md#p5-持续运维)。[GHCR 客户端](docs/development/p5-ghcr.md)只向批准的仓库上传指定制品，按平台清单摘要查回配置和层，再核对完整 OCI 归档。[GitHub Actions 客户端](docs/development/p5-actions.md)核对仓库、工作流、提交和运行编号。触发请求的响应丢失后只查询原编号。
- **定向验证**　WSL Ubuntu 24.04 的 `.venv` 执行 `python -B -m scripts.p5_actions_check` 和 `python -m scripts.p5_ghcr_check` 均通过。使用合成归档和模拟 HTTP，覆盖越权、超额、摘要不符、响应丢失、证据缺失和重复匹配。独立 Debian 13 节点的 `scripts.p4_node_tools` 预检通过。另行确认 `7739169` 的仓库验证成功。
- **进行中与风险**　受托创建独立私有测试仓库，只用于合成输入。现有 GitHub CLI 会话没有写包权限，计划用不同作业分别授予推送和拉取权限。此步未执行实网上传、触发、部署与原生窗口验收。下一步在计划审批、Remote Agent、项目权限和操作记录中接入客户端。
- **涉及文件**　`packages/contracts/p1/{ghcr,github_actions}.py`、`modules/delivery/ghcr*.py`、`modules/integration/github_actions.py`、上述两份定向检查与手册、[执行计划](docs/implementation/p5-operations-plan.md)。

## 2026-12-21 同步 Desktop 的运维 Agent 工具协议类型

- **已完成**　[`472277a` 的仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/50731201607)在构建 Desktop 前发现 Agent 类型过期。按 Hub OpenAPI 的生成结果更新 `apps/desktop/src/agent-contract.generated.ts`，让运行详情和摘要的 `tool_protocol_revision` 都包括 `p5-operations-tools-r1`。同步[检查说明](docs/development/checks.md#windows-desktop)。
- **验证**　Windows Node 24.13.0 在 `apps/desktop/` 依次执行 `node scripts/generate-agent-contract.mjs --check`、`npm.cmd ci --no-audit --no-fund` 和 `npm.cmd run build`，均通过。Vite 仍提示主包超过 500 kB。仅同步 TypeScript 类型，未重复跨机部署。
- **进行中与风险**　无本地阻塞。下一步核对 GitHub Actions 使用 Node 22.23.2 的结果，开发入口仍为 P5-13a。

## 2026-12-21 P5-06～12 从故障现场重启后端或只发布线上修复

- **已完成**　按[计划第 152 版](PROJECT_PLAN.md#p5-持续运维)接续 `dev` 上已有的 P5 改动。节点上报脱敏日志和资源指标，Hub 提供预设诊断、运维角色、审批重启、线上来源核对、维护分支、优先排队、应急预算和回合并草稿。Desktop 在同一故障页显示这些记录。运维 Agent 可随调查结果提出重启或修复申请，用户另行核实与审批。修复和回合并草稿分别登记自己的需求正文。
- **跨机业务验证**　WSL Ubuntu 24.04 运行 `P5_REPAIRS=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host`，独立 Debian 13 节点构建 A、B、C，正式验收分别通过 52、51、52 项。丢弃首次 Docker 重启响应后按原操作确认后端只重启一次，成功读取间隔 71.431 秒。搜索漏查时 HTTP 200 仍触发故障。主线保留 B，从 A 修复并只上线 C，便签可读写，两次搜索通过相隔 66.692 秒。两条故障均受托关闭，回合并保持草稿。见[第二场联合演练](docs/acceptance/p5/repair.md)。
- **中断与清理**　接手时上一轮临时库已退出，按节点账本清理了遗留的演练环境。首次复跑期间后端代码发生变更，载入修复路由时出现 `ImportError`，从空库完整重跑。业务子进程退出 0，远端 10 项预留均已释放，原有 18 个运行容器 ID 集合未变。外层命令因 `wsl-pro.service` 保留 WSL 开发盘挂载而退出 1。按原实例单独卸载该挂载，维护工具确认 loop 已分离、回收 9,663,676,416 字节、剩余占用 0，临时目录已清理。
- **定向验证**　[检查记录](docs/acceptance/p5/checks.md)和[重启演练](docs/acceptance/p5/restart.md)覆盖空库和权限、还原隔离、停机诊断、重启拒绝条件、版本不符、需求引用、队列顺序、预算到期和迟到账单。WSL 依赖锁、7 组 P0 规则、三份 OpenAPI 和 22 项 Git 检查通过。Windows 前端构建、两项 Rust 故障路由与审批检查、Tauri 离线构建通过。Vite 提示主包超过 500 kB。
- **涉及文件**　`modules/operations/`、Agent 运行时、工作区、合并、交付、权限与恢复盘点，数据库模型、权限和初装 SQL，`packages/contracts/`，Hub API、Worker、Runner、Remote Agent、Desktop，`scripts/p4_*.py` 和 `scripts/p5_*.py` 的独立节点演练入口，及[使用手册](docs/development/p5-operations.md)、执行计划和[支持矩阵](docs/acceptance/support-matrix.md)。软件 `0.33.0`，Hub `p1-hub-api-r21`，Remote 和 DBOS 应用均为 `0.9.0`，同版组件按 `0001_hub_baseline` 从空库安装。
- **提交检查**　WSL 使用仓库所属账号检查 149 个改动文件的 UTF-8、110 份 Python 源码语法、6 份 JSON、4 份 TOML 或锁文件以及改动行中的 50 处本地链接，均通过。第二场记录中的 38 处编号和摘要均能在原始输出中查到。`git diff --cached --check` 通过。
- **进行中与风险**　P5-06～12 当前无阻塞。WSL 其他挂载命名空间持有演练盘时仍需人工核对。运维角色的响应、HTTP 429 和账单使用本地模拟。未连接生产渠道、未用真实模型扣费、未执行回合并或生产发布。审批由代理受托完成，未做独立人工验收。按范围未运行本地全量 CI，Windows 原生窗口联验留到 P5-15b。
- **下一步**　P5-13a 核对 GHCR 的测试制品、仓库和推拉权限，继续保留本地归档交付方式。

## 2026-12-21 共享主机按开发盘镜像的实际占用确认回收

- **问题**　独立节点卸载并删除 9 GiB 开发盘后，宿主空闲空间当时净增 9663655936 字节，比预留的 9663676416 字节少 20480 字节。旧逻辑据此误报 `resource_storage_reclamation_unconfirmed`。
- **已完成**　Runner 持有排他锁，卸载并分离 loop 设备后核对原镜像的设备号、inode、硬链接数和容量。用同一文件描述符截断镜像并执行 `fsync`，确认文件大小和已分配块数都归零，再删除文件和实例目录，按原预留容量记录回收。宿主空闲空间变化仅供排查。
- **本机验证**　在 WSL Ubuntu 24.04 的独立目录和私有挂载命名空间内使用真实 ext4 和 SQLite。32 MiB 开发盘的 `verify_fixture` 全部通过。另用已停止的 64 MiB 开发盘验证其他进程同时分配或释放空间时的回收判断。
  - 模拟 `ftruncate` 未释放空间，同时让另一进程释放 192 MiB。宿主空闲空间增加 201330688 字节，原镜像仍占 67112960 字节。Runner 拒绝删除，保留 67108864 字节预留。
  - 另一进程分配 192 MiB，宿主空闲空间减少 134209536 字节。原镜像实际占用从 67112960 字节降至 0，Runner 在原预留上记录回收 67108864 字节，上报序号从 4 增至 5。
  - 镜像被锁定时拒绝删除，重复 `remove`、重开账本和 `reconcile_host` 核对均通过。将报告中的残余占用改为 4096 字节后，即使宿主空闲空间增加，Runner 也拒绝确认回收。
- **涉及文件**　`services/dev-runner/` 下的 `development_storage_maintenance.py`、`development_storage_pin.py`、`resource_storage.py`，以及 `scripts/p1/probe_development_storage.py`。同步更新 `scripts/p4_release_host.py`、`scripts/p4_remote_runner.py`、`scripts/p4_runner_live.py` 的回收字节数输出和[开发盘回收说明](docs/development/p4-runner.md#回收开发盘)。
- **进行中与风险**　跨机复核进行中。旧报告缺少镜像的已分配块数，无法据此确认旧盘已回收。下一步核对独立节点的新报告和 Hub 对原预留的释放结果。

## 2026-12-21 P5-02～05 关窗后发现机外读取故障、通知并确认恢复

- **已完成**　按[计划第 151 版](PROJECT_PLAN.md#p5-持续运维)接入机内、机外只读探测，保存策略、试跑、正式样本和版本核对结果。项目故障可从事件页打开，支持认领、确认通知、查看持续恢复进度和关闭。Worker 负责机外采样、通知投递、查收和升级。独立进程在 Hub 停机时直接发出告警。
- **跨机实测**　WSL Ubuntu 24.04 运行 `P5_OPERATIONS=1 P5_EXTERNAL=1 P5_INCIDENTS=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host`，退出 0。独立节点构建并验收三版，第三版部署五步成功。关窗后机内正常、机外两次 503，仅建一条故障。首报和升级各收到一次。恢复中再次 503 后继续排查，随后前三次成功只覆盖 117.907 秒，第四次才恢复。受托关闭后核对四条通知各发送一次。另断管理通道再重连，原部署结果未变。节点原有 18 个运行容器 ID 集合不变。详见[输入、时刻和清理结果](docs/acceptance/p5/incidents.md)。
- **权限和中断**　临时 PostgreSQL、FastAPI 与真实数据库角色验证 7 条拒绝审计、撤权后旧命令失效、重复及旧策略样本。临时 HTTPS 接收端验证投递进程退出后只查原 ID，恢复隔离时未发出请求。单独停止测试 API 和临时库，重启监测进程不重复通知，恢复 API 后收到一次恢复通知。未重启完整 DBOS Worker 或进行物理备份还原。
- **Windows 验证**　`npm.cmd --prefix apps/desktop run build`、Cargo 路由测试和 `cargo build --locked --offline --features custom-protocol --manifest-path apps/desktop/src-tauri/Cargo.toml` 通过。Playwright CLI 连接 Edge WebView2，验证合成故障、两种策略保存、重开窗口、独立监测提示。在跨机演练的同一个 Hub 确认升级通知，看到观察、复发与关闭。审查、批准及窗口操作由代理受托完成，未开展独立人工验收。
- **配套改动**　`modules/operations/`、交付模块和身份权限、工作流登记与恢复盘点、初装 SQL 和数据库权限、Hub API 与 Worker、Remote Agent、Desktop、P0 Schema、Hub 和 Remote OpenAPI、启动脚本及 `scripts/p5_*.py`。软件 `0.32.0`、Hub `p1-hub-api-r20`、Remote `0.8.0`、DBOS 应用 `0.8.0`。沿用 `0001_hub_baseline` 新空库安装。同步[手册](docs/development/p5-operations.md)、[支持矩阵](docs/acceptance/support-matrix.md)和计划。
- **定向复核**　WSL 的 `uv lock --check --offline`、`.venv/bin/python -B -X utf8 -m scripts.p0.check_decisions` 和 `.venv/bin/python -B -X utf8 -m scripts.p1.check_public_contracts` 通过，三份 OpenAPI 均一致。跨机演练后补启动配置传递、机外试跑重复请求查原结果和观察中失败原因改变时退回排查。分别用合成配置、临时 PostgreSQL 和模拟连续失败复核，未重复三版构建。
- **提交检查**　读取 81 个变更文件的 UTF-8 文本，检查 45 个 Python 文件的语法、6 份 JSON 和改动行中的 28 条本地文件链接，均通过。`git diff --cached --check` 通过。
- **进行中与风险**　P5-06 尚未开始，当前无阻塞。机外入口仅登记一个便签环境，测试接收端使用主备演练 ID，未接生产联系人。Hub 独立监测与 API 同机分进程，未测整机断电。Vite 提示主包 800.16 kB。本轮按改动范围验证，未运行本地全量 CI 或生产发布。
- **下一步**　P5-06a 根据登记的服务和时段查询容器状态、脱敏日志，在相同权限下评估 HolmesGPT 的补充价值。

## 2026-12-21 P5-01 从部署查看环境，复现机内能读、机外 503

- **已完成**　按[计划第 150 版](PROJECT_PLAN.md#p5-持续运维)完成 P5-01a～c。复用已有环境列表和详情，增加近 60 秒上报情况和三类探测覆盖。Desktop 从部署跳转到环境，显示上报时间、逐服务版本与镜像、数据库修订和过期状态。软件更新为 `0.31.0`，Hub 与 Desktop 配对 `p1-hub-api-r19`。没有改数据库、DBOS、Remote 和 Runner 协议。
- **独立节点**　WSL Ubuntu 24.04 运行 `P5_OPERATIONS=1 P5_EXTERNAL=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host`，退出 0。三版分别通过 50、53、51 项正式检查。只在新环境部署第三版，机内读 3 成功，缺失 ID 返回 404。机外读 3 两次返回 503，期间机内正常，移除故障后机外返回 200。单独断管理通道后上报过期，机外仍可读。重连后收到新上报，原部署结果不变。详见[各项输入、时刻和清理结果](docs/acceptance/p5/environment.md)。
- **权限和客户端**　临时 PostgreSQL 与 FastAPI TestClient 验证负责人查列表、详情均为 200，项目外用户均为 403，拒绝审计两条。Windows 执行 `npm.cmd --prefix apps/desktop run build`、Cargo 离线路由测试和原生构建通过。Playwright CLI 连接 Edge WebView2 核对跳转、刷新、过期和暂无数据。审批和窗口操作均为代理受托执行，未开展独立人工验收。
- **其他验证**　WSL 的 `uv lock --check --offline` 和 `.venv/bin/python -B -X utf8 -m scripts.p1.check_public_contracts` 通过，Hub、Remote、Runner 三份 OpenAPI 均一致。另用两个独立 HTTPS 接收进程先后打开同一临时目录，验证合成通知去重、内容冲突、错误不回显和重启后查询。演练后发现空的 systemd 资源组，已清除并补充脚本，另用临时空组验证，未重复三版构建。
- **涉及文件**　`scripts/p5_*.py`、P4 节点演练入口、`modules/delivery/deployment_application.py`、Hub 拒绝审计、环境响应和 OpenAPI、Desktop 的部署和交付对象页、版本清单及锁文件。[操作手册](docs/development/p5-operations.md)和[支持矩阵](docs/acceptance/support-matrix.md)已同步。
- **提交检查**　核对 38 份改动文件的 UTF-8 编码、11 份 Python 源码的语法、变更 JSON 和新增行中的 27 个本地链接，`git diff --cached --check` 通过。
- **进行中与风险**　P5-02a 尚未开始，无阻塞。HTTP 结果仍来自演练脚本。WSL Worker 访问机外入口、正式通知渠道和独立 Hub 监测均未验证。前端主包 779.25 kB，Vite 提示超过 500 kB。本轮只做定向检查，未运行全库测试或生产部署。
- **下一步**　给环境登记只读探测入口，由管理员在 Desktop 试跑并保存 `ProbePolicyRevision`，再接入持续采样。

## 2026-12-21 P4 完成，安排 P5 持续运维

- **已完成**　按项目所有者确认转入 P5。从 `dev / 5b7fba0` 核对[独立节点交付](docs/acceptance/p4/node-release.md)、环境上报、Desktop 同步、Worker 调度、修复来源和合并队列。更新[项目计划第 149 版](PROJECT_PLAN.md#p5-持续运维)，新增 [P5 执行计划](docs/implementation/p5-operations-plan.md)。本次只调整计划，未实现 P5 功能。
- **执行顺序**　先验证机内正常、机外读便签失败时的通知、确认、升级和持续恢复。再做运维 Agent 调查、获批重启和维护分支修复。GHCR、GitHub Actions 与独立 Runner 分项验证。
- **验证**　Windows PowerShell 按 UTF-8 严格读取三份改动文档，核对新增和改写行的 85 个本地链接（含 18 个章节链接），P5-01～15 共 34 个步骤，编号完整且无重复。`git diff --cached --check` 通过。仅改文档，未执行应用测试、部署或故障演练。
- **进行中与风险**　当前没有阻塞 P5-01a 的问题。机外入口、独立 Hub 监测、可查询的 webhook 接收端及外部集成权限待准备。保留 [P4 报告](docs/acceptance/p4/README.md)的实测范围，生产本机应急保持关闭，生产备份仍未保护。
- **下一步**　P5-01a 在隔离环境准备数据库修订为 `0003_notes_title` 的便签应用和测试数据，分别记录首页、进程存活、数据库就绪和单条便签读取结果。

## 2026-12-20 P4-12 销毁临时原库后重新交还

- **已完成**　修改 `modules/delivery/emergency_{application,evidence,recovery}.py`、`modules/identity/bootstrap.py`、`modules/workflow/recovery*.py` 和 `scripts/p4_{emergency_restart,emergency_restore,handback_channel,live_emergency_hub}.py`。在隔离库重新核对、审批、签名交还并盘点。核对时按本次恢复审计查验新审批命令和三条交还事件，其余内容与停写记录比较。同步[演练记录](docs/acceptance/p4/emergency.md)、恢复与交还手册、计划、阶段报告及支持矩阵。
- **验证**　WSL Ubuntu 24.04 的 `cloudhelm` 账号运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restore`，最终退出 0。最初普通通道另建身份，账本拒绝许可。沿用还原时新身份后通过。增加销毁原库的检查时遇到剩余维护连接，已先关闭连接池。一次因 `emergency_clock_untrusted` 中止，核对 WSL 校时后重跑。恢复编号 `2db384a608e34528b991b11008621d7e`，旧决定和错误停写记录均被拒绝。交还后复查有效会话和通道凭据均为零，授权启动后用新凭据部署，五步成功，环境修订升到 3。临时数据库套接字目录、容器和监听已清理。
- **交付检查**　相对 `1c9461f`，WSL 用 Python `ast.parse` 检查 26 个改动的 Python 文件，UTF-8 读取和解析均通过。Windows 核对新增和改写段落中的 39 个本地文件链接，目标文件均存在。`git diff --cached --check 1c9461f` 通过。未在本地执行全量 CI，本轮按恢复范围定向验证。
- **进行中与风险**　隔离期间使用进程内演练通道，业务容器、两个管理员及入队由脚本模拟。生产应急保持关闭。下一步验证跨机交还与独立管理员操作。

## 2026-12-20 P4-13～15 三版交付和同机新安装恢复读写

- **已完成**　使用 `c57d2f4` 的同机恢复流程，项目 `p4-1d44014a4ae6`，实测见[节点记录](docs/acceptance/p4/node-release.md#同机新安装恢复便签)。同步项目计划、后续实施计划、阶段报告和支持矩阵。
- **验证**　WSL Ubuntu 24.04 以 root 运行 `P4_NODE_RECOVERY=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host`，通过 Windows OpenSSH 接入 Debian 13，退出 0。节点从本机缓存准备公开依赖，三版分别通过 50、53、51 项正式检查。源码领取 3 次，项目镜像上传、下载均为 0 字节。7 份归档在目标机加密，SFTP 只取回 782 字节便签密文。清理原安装和构建盘后，49.302 秒核对完归档，152.931 秒部署健康，157.422 秒读回原三条便签并新增第四条。
- **清理与限制**　复查远端原有容器 ID 集合一致，仍有 18 个运行。本轮专用挂载、服务、容器、镜像标签、卷、网桥和临时密文等已清理。WSL 构建盘回收，节点工具检查重新通过。保留原有工具和公开缓存。未重启共享宿主或 Docker，未实测空缓存下载，原 Hub 在线。下一步用可重启的独立测试宿主验证接管。生产备份仍未保护。

## 2026-12-20 P4-11、P4-12 补记旧备份缺少的交还审批

- **已完成**　`modules/delivery/emergency_evidence.py` 和 `emergency_recovery.py` 负责导出、复核和补记审批。`modules/workflow/recovery*.py`、`scripts/p4_recovery.py` 和 `p4_restore_compare.py` 接入停写记录、未解锁的维护编号与目标机报告摘要。授权审计由 `modules/identity/audit.py` 和 `modules/collaboration/recovery.py` 共用。同步[手册](docs/development/p4-backup.md#仅补记一份待本机确认的交还审批)、计划、[交还记录](docs/acceptance/p4/emergency.md)、阶段报告和支持矩阵。
- **验证**　WSL Ubuntu 24.04 以 `cloudhelm` 运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restore`。旧备份补记原审批后，三组差异消失，原会话和通道凭据保持撤销。错误的审批事件、旧核对摘要和维护期间申请启动均被拒绝。第二轮加测目标机版本已更新且自报空闲，Hub 缺少解锁记录仍返回 `handback_unconfirmed`。原库重新交还后五步部署成功。差异格式检查通过。
- **进行中与风险**　下一步在还原库建立新身份并重新取得双方确认。未执行独立管理员验收，当前使用同一 WSL 账号模拟双方，业务容器使用模拟响应。生产应急保持关闭。

## 2026-12-20 P4-15 便签镜像留在目标机

- **已完成**　更新 `scripts/p4_backup.py`、`p4_oci_backup.py`、`p4_node*.py`、`p4_release_host.py` 及[备份手册](docs/development/p4-backup.md#8-从独立副本恢复便签应用)、[节点工具](docs/development/p1-independent-runner.md#p4-演练的节点工具)和项目计划。按三版 Release 选取项目归档，在目标机加密和解密，WSL 只下载便签密文。新安装从独立目录只读挂载已核对的归档。
- **定向验证**　WSL Ubuntu 24.04 运行 `.venv/bin/python -X utf8 -B -m scripts.p4_oci_selection_check` 通过。检查指定范围、重复编号、共享成员、遗漏归档和逐字节还原。上一轮进程中断后，原临时 Hub 已退出，Debian 13 节点的三个构建操作均有结果。用节点原代码包的 `scripts.p4_node_seal save` 加密 7 份归档，调用 `retrieve_backup` 和 `p4_backup restore` 解密还原，`diff -qr` 无差异。归档 426,908,160 字节，密文 284,331,992 字节，清单 SHA-256 为 `ee69ffbaf2bbc5ba0009b79f4a445ce8c92c7e32a820afd537bfc4b7344b49fb`。没有传回镜像。
- **清理**　核对两端账本，WSL 没有预留，节点 10 项执行资源均已停止，按原预留停止并回收节点构建盘。节点和 WSL 分别确认回收 9,663,692,800 和 9,663,688,704 字节。复查挂载、进程后移除本轮临时文件和专用 AppArmor 配置，节点原有容器 ID 集合未变。
- **进行中与风险**　第一次重开临时项目时收到 `authentication_failed`，已确认构建盘回收。再次启动后首版完成，第二版在构建。两端均已核对 `age` 与 `age-keygen`，运行中复查工具时专用盘已占用 9 GiB，不满足再开一轮所需的 18 GiB 空闲空间。下一步验证同机新安装恢复读写。未测试整机丢失后找回镜像，按本项目选择，丢失整机需重新构建、验收和发布。

## 2026-12-20 P4-12 还原交还审批前的备份

- **已完成**　增加 `scripts/p4_emergency_restore.py`，复用 `scripts/p4_emergency_restart.py` 的审批和重新部署流程。同步[交还记录](docs/acceptance/p4/emergency.md)、阶段报告、支持矩阵和[后续计划](docs/implementation/p4-recovery-plan.md)。
- **验证**　WSL Ubuntu 24.04 以 `cloudhelm` 运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restore`，两次退出 0。还原库缺少原审批，命令、事件、目标机登记不一致，维护锁尚在。授权返回 `recovery_unresolved`，API 和 Worker 无连接权限。保留的原库更换通道后，旧决定及摘要失效。双方重新确认，五步均用新许可，部署后环境修订为 3。
- **进行中与风险**　仅剩这份旧备份时仍无法交还。下一步为停写记录补充可核实的审批与目标机依据。此次模拟业务容器和双方管理员，未执行独立人工验收。生产应急继续关闭。

## 2026-12-20 P4 节点自行准备公开依赖

- **已完成**　修改 `scripts/p4_node_tools.py`、`p4_build_node.py`、`p4_node_ssh.py`、`p4_node_hub.py`、`p4_node_release.py`、`p4_node_redeploy.py`、`p4_node_recovery.py`、`p4_release_host.py`。移除基础镜像和工具包上传、Python 依赖打包及旧续传开关。独立模式不再复制 Hub 的示例依赖。同步[节点说明](docs/development/p1-independent-runner.md#p4-演练的节点工具)、恢复手册、计划和[实测记录](docs/acceptance/p4/node-release.md#公开依赖传输记录)。
- **节点检查**　WSL Ubuntu 24.04 运行 `P4_NODE_RECOVERY=1 python -X utf8 -B -u -m scripts.p4_node_tools`，通过 Windows OpenSSH 只读核对 Debian 13。已有 Docker 29.1.3、containerd 2.2.1、Python 3.12.10、age、Playwright 及五处缓存。前次中断的节点服务已停止，原有 18 个容器的 ID 集合未变。前一会话已回收 WSL 的 9 GiB 构建盘，本轮核对原账本无预留、无挂载、无关联容器或监听后，清理该次剩余临时目录。
- **定向验证**　WSL Python 3.12.13 用 `python -X utf8 -B -u -c` 检查两个实际生成的源码包，分别含 644、552 个文件，未包含第三方包、工具或镜像。uv 离线导出 22,679 字节的版本和哈希清单。禁用联网和 Docker 调用后，已有 npm、Python、Node.js、Nginx 缓存核对通过。模拟缺少工具、首次拉取和再次导入均符合预期。`git diff --check` 通过。
- **进行中与风险**　下一步核对反向备份中的公开镜像层。未执行节点冷启动下载、Python 安装和三版重跑，保留现有工具缓存。原节点丢失后的业务恢复待验证。

## 2026-12-20 P4-15 异机备份传输中断处理

- **已完成**　接续 `89ac36b` 后的审查。修改 `scripts/p4_node_recovery.py`、`p4_release_host.py`、`p4_offsite.py`、`p4_release_backup.py`、`p4_restore_resume.py` 和 `p4_notes_data.py`。日常 Hub 和节点备份在传输中断时保留私有目录、解密身份、已有密文和校验值。同步[手册](docs/development/p4-backup.md#7-取回演练用的加密副本)及计划。
- **定向验证**　WSL Ubuntu 24.04、Python 3.12.13 使用 `python -X utf8 -B -u -c` 调用节点 `capture` 和日常恢复 `main`，模拟 SSH、SFTP、数据库及 Hub 备份解包。节点侧分别模拟镜像和便签下载中断、原安装不符、成功清理，Hub 侧分别模拟下载中断、停写记录摘要不符、安装不符、成功清理。8 项通过，Hub 停写记录使用真实 age 加解密。
- **进行中与风险**　下一步取消跨机演练的公开依赖上传。未重跑三版交付，原节点丢失后的业务恢复仍待验证。中断时如尚未生成全部副本，保留下来的文件只能用于排查。

## 2026-12-20 P4-15 新节点恢复便签的演练入口

- **已完成**　增加 `scripts/p4_node_recovery.py`、`p4_node_seal.py`、`p4_notes_data.py`，接入 `p4_node*.py`、`p4_release_host.py` 和 `p4_encrypted_backup.py`。原节点分开加密镜像和便签。新节点对照原 Release 核对镜像，使用新安装和审批恢复读写。同步[使用说明](docs/development/p4-backup.md#8-从独立副本恢复便签应用)及计划。
- **定向验证**　WSL 运行 `scripts.p4_node_artifact_check` 通过。两个临时 PostgreSQL 16.13 容器之间核对特殊字符、微秒时间、下一编号、重复导入拒绝和事务回滚。临时 OCI、JSON 经公钥加密后可用独立身份取回，原身份文件加密方式仍可用。另将发布记录的归档长度增加 512 字节，清单和密文核对通过后仍因与发布记录不符而中止。Windows OpenSSH 和 Debian 13 间完成小文件 SFTP 加密往返。
- **进行中与风险**　准备跨机实测。仅针对临时便签项目和原 Hub 仍在线的场景。生产备份仍未保护。

## 2026-12-20 P4-15 日常 Hub 备份异机取回

- **已完成**　修改 `scripts/p4_restore_resume.py` 和 `scripts/p4_release_backup.py`，日常备份只保存 Hub 数据库、Git 和制品索引，停写记录单独加密。同步[使用说明](docs/development/p4-backup.md)、[验收记录](docs/acceptance/p4/restore-resume.md)、阶段报告、支持矩阵和计划。
- **验证**　WSL Ubuntu 24.04 用 Python 3.12.13 运行 `scripts.p4_restore_resume`，经 Windows OpenSSH 在 Debian 13 上保存两份密文，共 626,596 字节。销毁演练原库后 2.649 秒取回并核对日常备份，14.086 秒后新会话查到原工作项，39.118 秒后复核两次 Worker 启动只执行一个初始步骤。退出 0，远端目录和临时实例均已清理。
- **进行中与风险**　接下来在原节点不可用时恢复镜像和业务。此次 Hub 任务尚未构建，索引为空。未演练独立托管身份的找回，生产备份仍未保护。

## 2026-12-20 P4-13、P4-14 目标机构建、正式验收与同机交付

- **已完成**　接续 `dev / 86561a9` 的未提交改动，与分开备份的 `a54b7ac` 配套。修改 `modules/delivery`、`modules/execution`、`modules/integration`、Hub Worker、开发 Runner、Remote Agent、Desktop、数据库初装和三份接口定义。独立构建默认在原节点保留镜像。Hub 负责检查权限、记录验收结果和生成发布版本。目标机按已审批的制品编号从只读目录取得归档。同步[操作说明](docs/development/p1-independent-runner.md)、[计划](PROJECT_PLAN.md)、[支持矩阵](docs/acceptance/support-matrix.md)和[实机记录](docs/acceptance/p4/node-release.md)。
- **实机排查**　WSL Ubuntu 24.04 用离线 Python 3.12.13，目标机为 Debian 13。调整了演练盘容量测量、独立账号权限、构建专用引擎与客户端、rootlesskit 的 AppArmor 规则及工作盘路径。公开构建依赖经 SSH 中断后按已传部分摘要续传。宿主已有 Docker 未重启。
- **首轮三版交付**　目标机的三版正式验收分别通过 50、53、51 项，发布前验证均通过。首次安装因默认 Docker 地址池用尽中断，原迁移保持 `unknown`。核对没有数据库容器、网络和卷后，使用 `scripts.p4_node_redeploy` 在同一 Hub 另建审批环境，沿用三个 Release。断线、重新登记、迁移中撤权和补做服务更新均通过，原数据库保留三条便签，重新部署脚本退出 0。随后中止仍在等待首次安装的原命令，退出 1，节点和本机均完成清理。三版镜像共 7 份不同归档，另行加密取回后逐字节核对成功。
- **定向检查**　WSL 运行 `scripts.p1.check_public_contracts`，Hub、Remote Agent、Runner 的 OpenAPI 均与代码一致。`scripts.p4_node_artifact_check` 核对只读交接、镜像复用和未配置目录、损坏、缺失时拒绝下载。数据库容器不存在时，查询原迁移返回 `unknown` 且不启动新查询容器。另用模拟通道和 SQLite 检查断线补报、重复派发、重启只清理和停止记录。Windows 的 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 和 `npm.cmd --prefix apps/desktop run build` 均通过。Vite 提示主包 777.15 kB，未重做 Tauri 原生人工验收。
- **完整复跑**　WSL 以 root 运行 `python -X utf8 -B -u -m scripts.p4_release_host`，指定 `P4_NODE_TOOLS` 与 `P4_NODE_SUBNET`，从空库生成新项目 `p4-7392628844bd`，退出 0。源码领取 3 次，项目镜像上传和下载各 0 次、0 字节。正式验收 50、53、51 项通过，发布前健康采样 11、12、12 次。跨机断线、重连、重启后登记和迁移中撤权均已核对。撤权后 2.685 秒确认进程退出，13.943 秒确认 Hub 收到停止记录。恢复计划未重跑迁移，第三版读回三条便签，版本行和索引保持不变。
- **清理与交付**　目标机 11 份资源预留均已释放。核对并清理本轮服务、容器、镜像标签、工作盘、挂载、卷、网桥、AppArmor 规则和工具目录，原有 18 个容器仍在运行。WSL 临时盘已卸载删除，未发现关联 loop 设备，清理时宿主可用空间即时增量仅为 4,096 字节。对本次 79 份改动文件核对 UTF-8，60 份 Python 源码通过语法检查，三份接口 JSON 未发现重复键，`git diff --check` 通过。
- **进行中、风险与下一步**　本轮跨机交付无阻塞。待在独立测试宿主验证编译期间重启，以及原节点丢失后在异机恢复业务。未重启共享宿主或全局 Docker，未开启生产应急，生产备份仍未保护。

## 2026-12-20 P4-15 分开备份 Hub 与节点镜像

- **已完成**　更新 `scripts/p4_backup*.py`、`scripts/p4_oci_backup*.py`、`scripts/p4_node_oci_check.py` 和 `scripts/p4_offsite.py`。Hub 默认保存数据库、托管 Git 和制品索引。节点单独保存 OCI 归档，同一备份内复用内容相同的成员。Desktop 的 `BackupViewer.tsx` 支持查看镜像副本。同步[操作说明](docs/development/p4-backup.md)、[Desktop 手册](docs/development/p1-desktop.md)和[计划](PROJECT_PLAN.md)。
- **自动验证**　WSL Ubuntu 24.04、Python 3.12 运行 `scripts.p4_backup_drill` 用时 32.428 秒，Hub、项目、账本分别在模拟故障后 10.264、13.360、10.264 秒完成核对。`scripts.p4_oci_backup_check` 还原两份合成归档，共 8 份去重成员，损坏共享层时拒绝还原。临时 PostgreSQL 另核对含制品登记的日常备份和迁移整包。Windows 运行 `npm.cmd --prefix apps/desktop run build` 通过，Vite 提示主包 777.15 kB。未另做原生窗口验收。
- **实机验证**　在 Debian 13 目标机使用专用账号运行 `scripts.p4_node_oci_check`。首版验收期间构建已结束，三份归档共 249,078,272 字节。备份用时 2.898 秒，密文 249,251,432 字节。取回、解密、还原和逐字节比对用时 15.275 秒，清单 SHA-256 为 `30b545dd71c540a75cbbcd1680ba1905d5a8c213d6e470ebb11d8eb374f29860`。临时包第一次缺少两个公开价格文件，补齐后通过。
- **进行中与风险**　正在核对三版跨机交付。上面的镜像还原使用同机隔离目录。SFTP 断点续传只在本地模拟通道验证，未用生产数据或原有整包。下一步核对节点丢失后在另一台机器取回制品，生产备份仍未保护。

## 2026-12-20 远端构建与镜像备份设计

- **已完成**　总体设计升至 v4.8，更新 [D03～D06a 和索引](docs/design/README.md)、仓库导航、CI 文件检查和 [P4 计划](docs/implementation/p4-recovery-plan.md)。远程交付在目标机上分开运行构建 Runner 和 Remote Agent，日常 Hub 备份分离镜像。
- **检查**　核对独立 Runner 交接、制品登记、正式验收、部署与备份调用关系。旧路径还会将镜像传回 Hub，正式验收从 Hub 读取归档。WSL Ubuntu 24.04 下核对 8 份专题及索引的版本、总体设计文件路径，运行 `scripts.p1.check_public_contracts`，三份接口定义与改动前代码一致。`git diff --check` 通过。此步未运行构建和跨机演练。
- **进行中与风险**　接下来修改构建回报、部署读取和备份。节点验收接通前，缺少原镜像的构建不能继续发布。保留上一轮六个文件的未提交改动与原有备份。

## 2026-12-20 P4 后续恢复、交还与连续发布

- **已完成**　接续 `dev / 35ad797` 已有工作区，更新 D04 至 `v4.7.9`、D05 至 `v4.7.5`、索引至 `v4.7.17`，同步计划、[阶段报告](docs/acceptance/p4/README.md)、支持矩阵和恢复手册。主要改动在 `modules/workflow`、`modules/collaboration`、`modules/delivery`、`services`、`packages/contracts/p1`、`apps/desktop` 及 `scripts/p4_*`。
- **还原与差异**　停写后导出任务、原命令和完成报告，单独核对账号和权限版本、模型配置命令、执行器登记与业务操作。WSL Ubuntu 24.04 运行 `scripts.p4_restore_resume` 和 `scripts.p4_restore_compare_check` 均通过。原库销毁后已启动新 API 和两个先后运行的 Worker，待办只有一条就绪事件。停用用户、任务状态或远端迁移变化会阻止授权，详见[恢复记录](docs/acceptance/p4/restore-resume.md)。
- **连续发布和 Worker**　[三版发布](docs/acceptance/p4/release-resume.md)分别通过 50、53、51 项正式检查。核对并补记最后一次完成后，重新授权再部署。迁移响应丢失、前端失败、补建后中断，再升级第三版，五条便签均可读写。另一次撤权后 1.826 秒确认迁移进程退出，2.396 秒确认 Hub 收到停止记录。[构建中断](docs/acceptance/p4/build-resume.md)和[回复续接](docs/acceptance/p4/worker-replies.md)均核对了重新启动后的单次业务结果。
- **独立主机与备份**　通过 SSH 在 Debian 13 临时 systemd 单元运行 [`scripts.p4_remote_runner`](docs/acceptance/p4/remote-runner.md)，原容器被接管，64 MiB 盘实际回收后才可换绑。运行 [`scripts.p4_encrypted_backup`](docs/acceptance/p4/encrypted-backup.md)，单项目和账本在另一台主机取回，故障后分别用 8.219 秒和 13.529 秒核对成功。
- **桌面端和交还**　Windows 运行 `npm.cmd --prefix apps/desktop run build` 和带 `custom-protocol` 的离线 Cargo 构建成功，Vite 提示主包 776.70 kB。WSL 运行 `scripts.p1.check_public_contracts`，三份 OpenAPI 均一致。按用户委托，在 Edge WebView2 原生窗口操作真实 Hub。检查工作盘回收、审批和审计，换账号复查 2/2 成功。另运行 `scripts.p4_emergency_restart --desktop`，重开账本并更换 Hub 身份，原审批失效，重新确认后交还并部署到修订 3。详见[桌面记录](docs/acceptance/p4/desktop.md)。交还场景使用模拟容器，未做独立人工验收。
- **中断和处理**　首轮发布最后的桌面审计脚本读错字段，退出 1。另一次构建启动时旧演练容器未清理，Runner 拒绝启动并回收构建盘。第二轮上传完整 Hub 密文时断网，原命令退出 1。保留原备份和停写记录。修正取回时漏带工作盘目录的问题后，从本地密文运行 `scripts.p4_release_retry`，验收与清理退出 0。交还首次等待窗口审批后时钟校验失败，改为审批后按原授权重新签名，未降低时钟检查。
- **交付前检查**　WSL Python 3.12 对本次 46 个 Python 文件执行语法检查。Windows 核对 78 个文件的 UTF-8 和 `git diff --cached --check` 均通过。文档链接检查仅发现旧进度记录中的三条历史路径，均不在新增内容内。清理本轮首个失败实例、Windows 测试档案和凭据。仅保留第二轮断网的源资料用于续传。
- **进行中、风险与下一步**　独立主机离线，Hub 密文只上传了部分内容。待恢复后续传同一副本，核验、取回，再用 `--node` 检查跨机交付、断线、systemd 重启和重新登记。未重启有其他业务的共享宿主或 Docker，未动原演示环境。备份后新增合入或迁移的补记、两个独立管理员和整机重启仍未完成。生产备份未保护，生产应急关闭。

## 2026-12-20 P4 后续工作安排

- **已完成**　核对 `dev / 433d414` 的阶段报告、支持矩阵、恢复与交还实现。新增 [P4 后续实施计划](docs/implementation/p4-recovery-plan.md)，在 [PROJECT_PLAN.md](PROJECT_PLAN.md) 登记 P4-11～P4-17 的执行入口。保留首轮分析和各项原始验收记录。
- **进行中和下一步**　从 P4-11 的还原库启动 API 和 Worker 开始，核对授权前隔离与授权后单次执行。原库不可用、差异处理和独立节点验证仍待完成。
- **风险与验证**　生产备份仍为未保护，生产应急保持关闭。本步只调整文档，核对了引用的设计、验收记录和工作区差异，未运行后端测试。

## 2026-12-20 P4 本机发布、执行器重新登记和阶段核对

- **已完成**　接续 `ac46e59` 和 `52ea15d` 工作区。更新 D04 至 `v4.7.8`、索引至 `v4.7.16`，同步 `AGENTS.md`、计划、[阶段报告](docs/acceptance/p4/README.md)、[恢复手册](docs/development/p4-recovery.md)和[支持矩阵](docs/acceptance/support-matrix.md)。十项工作均已记录本机结果和验证范围。
- **节点恢复**　修改 `modules/delivery`、Remote Agent、Desktop 和 `packages/contracts/p1`。许可响应丢失时按请求摘要和签发编号核对。重启后，维护进程可以按原操作与计划摘要查询停止请求。Hub 和 SSH 脚本核对已停止的操作，重新登记时保留环境占用。新执行器上报一致的现场后，才允许重新审批恢复。
- **正式发布与部署**　WSL Ubuntu-24.04 以 root 运行 `/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -B -u -m scripts.p4_release_host --integrate`。便签候选通过 53 项正式检查，受托合入临时项目，归档验证后创建 Release。正常升级、迁移响应丢失和前端创建失败、补建前端后中断进程、重新登记再审批、迁移中撤权均通过。两组升级各读回四条便签。撤权后 1.574 秒确认迁移进程已退出，2.116 秒确认 Hub 收到停止记录。详见[本次操作编号与实测结果](docs/acceptance/p4/release.md#重新发布与进程中断演练)。
- **资源清理**　宿主命令退出码为 0，四组执行资源均已释放，构建盘卸载并删除。按本次项目和环境标识复查，未发现容器、卷、网桥、镜像标签或临时目录残留。`55521`、`58080`、`55448` 均可重新绑定。
- **定向检查**　WSL 同一离线 Python 环境运行 `-B -X utf8 -u -m scripts.p4_permits` 和 `-m scripts.p1.check_public_contracts` 均通过。早期一次许可演练出现 `target_observation_stale`，未确定原因，随后两轮均通过，见[许可专项](docs/acceptance/p4/permits.md)。三份 OpenAPI 一致，26 个 Python 文件语法检查通过。Windows 运行 `npm.cmd --prefix apps/desktop run build` 通过，Vite 提示主包 776.41 kB。仅调整提示，未再操作原生窗口。
- **限制与下一步**　上次会话中断前未取得整场退出码，以上数据来自重新创建的临时项目。首装 `0002`、SSH 启动信息和桌面端响应使用演练资料，真实执行了容器操作、进程中断、Hub 事务和账本核对。按本机范围暂未执行独立主机、不同正式 Release 连续升级、整机重启及独立人工验收。生产应急未开放，P09 研究未使用本轮数据。

## 2026-12-20 P4-10 任务资源与桌面端恢复操作

- **已完成**　接续 `dev / ac46e59` 工作区。Hub 的 `GET /api/tasks/{task_id}/resource-reservations` 按项目权限查询预留，优先显示尚未释放的记录。任务详情显示来源操作、Runner 和当前占用，分开列出已经停止但仍保留磁盘的记录。更新 `modules/execution`、Hub 路由与审计、接口定义、桌面端和[查询说明](docs/development/p1-hub.md)。
- **已验证**　WSL Ubuntu-24.04 运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_resource_access`，临时 PostgreSQL 中负责人查到未上报的预留，项目外用户收到 403，拒绝原因写入审计。运行 `.venv/bin/python -X utf8 -B -m scripts.p1.check_public_contracts`，三份 OpenAPI 一致。Windows 运行 `cargo test --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml security::tests`，1 项通过。
- **限制和下一步**　[Windows 原生窗口](docs/acceptance/p4/desktop.md)使用模拟 Hub 检查资源、恢复审批、交还与离线备份。实际接口权限单独验证，未在同一窗口执行真实部署。资源查询无剩余阻塞。继续核对节点重启后的原操作及部署联调。

## 2026-12-20 P4-02、P4-07、P4-09 归档清理、应急交还和工作流恢复

- **已完成**　接续 `0cadf96` 工作区。修正 `services/remote-agent/recovery.py` 对 Docker 29 默认用户的比较。镜像省略用户、容器返回空字符串时允许继续核对，仍检查非默认用户、命令和入口。新增归档、应急和工作流演练脚本及记录。
- **容器实测**　WSL Ubuntu-24.04 分别用 `unshare --mount --propagation private /home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -u -B -m` 运行 `scripts.p4_archive_live` 与 `scripts.p4_live_emergency`，均通过。[首装中断](docs/acceptance/p4/archive.md)确认空环境后能重新安装，升级中断时原容器和数据未变。[断开 Hub 通道后](docs/acceptance/p4/emergency.md)按本机签名命令重启后端、切回兼容的旧前端，两次都完成双方确认，数据库未降级。
- **进程实测**　同一 WSL 运行 `.venv/bin/python -B -X utf8 -u -m scripts.p4_parallel_resume` 和 `.venv/bin/python -B -m scripts.p4_switch_check` 均通过。[构建探针中断](docs/acceptance/p4/parallel-resume.md)没有打断前端开发，重复上报只续接一次。[同版 Worker 重启](docs/acceptance/p4/switch.md)只产生一条工作项就绪事件，标记为旧版的工作流没有出队。复核了相关脚本、文档链接和改动格式。
- **限制和后续**　以上结果来自本机临时项目，演练资料包含模拟的发布依据、构建进程或旧版本标记。应急只供隔离演练，未开放生产入口。专用 Docker 及挂载演练要错开运行。继续复核正式发布、部署恢复和桌面端。

## 2026-12-20 P4-06、P4-08、P4-09 运行现场核对

- **已完成**　更新 `modules/workflow/recovery*`、`scripts/p4_recovery.py`、[备份手册](docs/development/p4-backup.md)和 [Worker 说明](services/hub-worker/README.md)。恢复前比对停写后的最新任务记录及各台目标机的现场。缺资料、操作未核清、任务或环境有变化时继续隔离。
- **实测**　WSL Ubuntu-24.04 使用 `unshare --mount --propagation private .venv/bin/python -B -X utf8 -u -m scripts.p4_runner_live` 验证同池三个 Runner。杀掉控制器后，缺损或过旧账本均被拒，恢复原账本后接管同一容器。进程停止后保留的 64 MiB 工作盘继续计入额度。见[接管记录](docs/acceptance/p4/runner.md)。
- **实测**　同一 WSL 运行 `.venv/bin/python -B -m scripts.p4_restore_compare_check` 和 `uv run --locked --offline --no-sync python -B -m scripts.p4_git_recovery` 通过。[旧备份演练](docs/acceptance/p4/restore-compare.md)中，较新任务和迁移分别阻止授权，4 个工作流未出队，状态一致的对照组恢复为 ready。[Git 演练](docs/acceptance/p4/git-recovery.md)在更新临时分支后杀进程，再核对原提交，重投没有重写分支，只有一条合入事件。
- **限制与后续**　没有重启整机。完成报告索引和合入前置状态来自临时夹具，未做生产切换。目标机盘点需经可信渠道传递，缺失最新任务资料时不开放还原库。继续验证发布、应急与桌面端。

## 2026-12-20 P4 部署恢复与撤权联调

- **已完成**　接续 12 月 19 日的工作区。更新 `modules/delivery`、Hub、Remote Agent、Desktop 和 `packages/contracts/p1`。升级归档中断时核对并保留旧服务。撤权后仍接收原操作结果，部分更新经停止确认和重新审批后，只修复缺失或不匹配的应用。桌面端增加恢复审批、取消、维护交还和离线查看备份。应急入口限隔离演练。
- **已验证**　WSL Ubuntu-24.04 运行 `uv run --locked --offline --no-sync python -B -m scripts.p1.check_public_contracts`，Hub r17、Remote、Runner 三份定义一致。运行 `.venv/bin/python -B -u -m scripts.p4_permits` 通过，撤权后拒绝迁移，确认停止后仍需核对清理。该脚本使用模拟容器结果。另见 12 月 19 日的[真实容器升级](docs/acceptance/p4/local-delivery.md)、[许可演练](docs/acceptance/p4/permits.md)和[会话中断](docs/acceptance/p4/sessions.md)。
- **进行中与风险**　上述演练分开执行，尚未验证正式发布与部署的完整流程。下一步继续本机综合验证和桌面原生检查。依用户安排，独立主机与独立人工验收未执行。P09 研究状态不变。

## 2026-12-19 P4-08 分级还原与 P4-09 启动检查

- **已完成**　新增[备份与隔离还原工具](docs/development/p4-backup.md)、[离线核对及授权入口](services/hub-worker/README.md)。还原新库时先禁止运行账号连接，写入 `recovery_required`、撤销旧会话和执行器凭据、更新同步流。核对版本、备份摘要、工作流、等待和在途操作，授权后才恢复连接。更新 `database/readiness.py`、`modules/workflow`、`services/hub-worker` 和换绑后旧预留的核对。
- **实际还原**　WSL Ubuntu-24.04、PostgreSQL 16.13 运行 `.venv/bin/python -B -m scripts.p4_backup_drill` 通过。Hub、项目、执行器从故障到隔离验数分别用 18.429、22.995、18.429 秒，达到本次小样本目标。详见[备份演练结果](docs/development/p4-backup.md#4-重复演练)。
- **工作流核对**　另用 `scripts.p1.database_fixture` 临时库、DBOS SDK 和实际 Worker 验证隔离拒启、缺清单、错误核对摘要、漏列工作流和不完整换绑均被拒绝。授权后原定时工作流到达 `SUCCESS`，标记旧版本 `0.6.0` 的工作流保留 `ENQUEUED`，Worker 拒绝自动执行。设备会话撤销、事件流更新和一个池内两项 Runner 换绑通过。
- **风险与后续**　仅演练本机隔离恢复，不含正式流量切换、生产密钥、异地取回或完整项目规模。未查清的外部操作仍会阻止整库开放。远端现场由维护人员逐项核对。下一步验证多 Agent 等待与恢复。

## 2026-12-19 P4-06 Runner 账本

- **已完成**　更新 `services/dev-runner` 与 `modules/execution`。初装单独建账，日常启动核对 SQLite 完整性、预留、进程和工作盘。同机控制器比对 Hub 记录，独立控制器重新请求启动时核对原结果。更换 Hub 登记须先确认旧预留全部释放。操作见[资源账本手册](docs/development/p4-runner.md)。
- **自动验证**　WSL Ubuntu-24.04 运行 `.venv/bin/python -B -m scripts.p4_runner_check` 通过，临时 SQLite 覆盖多 Runner、丢失、损坏、重复启动、保留磁盘和换绑。Docker、内核读数和 Hub 查询使用模拟输入。定向差异格式检查通过。
- **风险与后续**　旧安装没有 `configuration.allocation_count`，直接启动将被拒绝。保留原安装核对并按手册切换，未动本机演示数据。尚未执行真实共享宿主重启和跨机断线。下一步联调还原后的 Hub 登记与工作流。

## 2026-12-19 P4 启动与分工

- **已完成**　从干净的 `dev / 8220234` 开始。核对阶段分析、D04、D05 和现有实现，在[项目计划](PROJECT_PLAN.md#p4-可靠性与恢复)登记十项任务。更新 D04、设计索引和仓库版本表，明确恢复审批、停止确认和原结果上报。
- **检查**　修改接口前，在 WSL Ubuntu-24.04 运行 `uv run --locked --offline --no-sync python -B -m scripts.p1.check_public_contracts`，三份接口定义一致。Docker 和 PostgreSQL 工具可用。
- **进行中**　并行开发归档清理、远端观测、取消、Runner 账本、分级备份和还原隔离。下一步接通恢复计划及桌面操作，在本机隔离环境验证。
- **范围与风险**　按项目所有者安排先在本机演练，受托操作单列。未执行独立目标机部署或独立人工验收。P09 正式研究继续单独准备，未通过专项验证前不开放本机应急。

## 2026-12-19 保存 P4 阶段分析与实施建议

- **已完成**　保存基于 `dev / 9a51e0c` 的[阶段分析与实施建议](docs/implementation/p4-analysis.md)。P4-01～P4-10 供后续评审，现行计划和 P3 进度保持不变。
- **核对结果**　对照原文确认八节内容完整，35 处文件引用在该提交中均能定位到对应行。本次只保存文档，未运行产品测试或复现故障。
- **后续**　文档保存无阻塞。P09 仍在准备，独立目标机的首次部署和连续升级仍待验证。

## 2026-12-18 P09 文案和迁移接入正式验收

- **已完成**　从 `dev / b8c1df9` 开始。更新协作模块、集成模块、Runner、桌面端、Hub OpenAPI 和使用手册。文案与迁移各有初版、追加版，两组共用同一套验收文件。Hub 与桌面端配对 `p1-hub-api-r16`。默认便签构建可新增 `0003_notes_title.py`，原两份迁移和 `env.py` 仍按摘要保护。
- **自动验证**　[执行记录](docs/acceptance/research/p09-platform.md)列出命令、输入和报告。WSL 临时项目在两份初版候选交齐后变更要求，再组合入队。文案保留标签页候选，队首 `4b675ea` 通过 51/51 项，含 Windows Edge 操作。迁移队首 `6d26f24` 通过 53/53 项，含空库、带两条旧便签升级、旧版就绪响应、重启读写和 ORM 核对。四份执行资源已释放。
- **定向检查**　单人文案追加、迁移先选题再分工、拒绝跳过初版和跨题均通过。WSL 三份 OpenAPI、15 份准备文件摘要、Windows 前端构建与 Tauri 路由检查通过。Vite 提示主包 742.74 kB。独立开发环境与预览的版本检查使用模拟 Docker 和 SQL 返回值，未实跑这两类实例或 Tauri 窗口全流程。
- **进行中与下一步**　[准备稿 r2](docs/acceptance/research/p09-protocol.md)沿用同一便签起点、题面和变更时机。两次均使用已知代码，未调用开发模型、未审批或合入隔离项目，未发布部署。汇总脚本返回未采样。正式对照前还需统一同题可写范围，核对实际版本和资源，确认预算及独立判定分工。

## 2026-12-18 P09 单人改需求和三道题的准备检查

- **P09.1～P09.2**　从 `dev / a6ab220` 开始，更新 `modules/collaboration/requirement_change.py`、桌面端需求表单、使用手册和支持矩阵。单人搜索任务通过现有接口用 `solo / modify` 切换要求，保留原开发项、会话、工作区和四份文件，不允许旧候选入队。Windows Tauri 实际查回输入版本 2。临时数据库验证了新一轮读取正文搜索的 52 项检查要求，本轮没有执行这 52 项正式验收。
- **独立检查**　[准备记录](docs/acceptance/research/p09-readiness.md)和[方案 r1](docs/acceptance/research/p09-protocol.md)已保存。Windows Edge 验证两版文案和新增、编辑、刷新、删除，变更版检查拒绝旧标题。WSL 用 PostgreSQL 和 Alembic 分别跑两版索引的空库和带数据升级，四项通过，变更版检查拒绝旧列序。临时资源已清理。
- **P09.3～P09.4**　用四条已知事件试跑决策回放，版本检查拒绝三份过期依据并允许原后端候选。运行汇总覆盖失败、超时、零分母、费用未知和补跑，正式运行表仍为空。九份准备文件的 SHA-256 核对通过。Windows 前端及 Tauri 构建通过，Vite 仍提示主包超过 500 kB。没有新增模型请求。
- **阻塞与下一步**　文案和迁移题还需要登记独立验收资产。迁移题仍受默认文件范围及验收实例的 0002 版本限制，须核对新候选的迁移、就绪和重启结果。实验判定分工、总预算和实际版本尚未冻结，未启动正式采样。P09.5 暂无数据支持默认选择。

## 2026-12-18 P08 工作项进度、原生接手与联合交付

- **P08.1～P08.2**　从 `dev / e006eb1` 开始。修改 Agent 摘要和桌面端任务首页、分工与会话详情。按工作项显示等待对象、计算费用、账单金额和接管状态，点开后查看工具、请求和文件差异。Hub 与桌面端同步为 `p1-hub-api-r15`，数据库和工作流格式不变。
- **P08.3～P08.4**　工作区增加只读编辑查询和交还快照差异。原生客户端接手前端、关窗、重开后改一行提示，原后端会话在此期间完成正文查询。旧写入版本返回 409，原前端会话读到新提示。另在临时库原样交还，旧前端候选被拒，新前端与原后端成功组合。
- **P08.5～P08.6**　[实跑记录](docs/acceptance/p3/p08.md)保留独立故障复现、协调意见、模型费用和两项提交。35 次模型请求已知计算费用合计 0.127756248 美元，上限 0.50 美元，实际账单未知。原生端选择双方候选并提交组合，队首版本[正式验收 52/52](docs/acceptance/p3/p08-report.md)。测试账号在理由中注明模拟审查，合入隔离便签提交 `5359df6`，三项均已接受。复核 Git 文件、唯一报告和完成事件，通过补丁重建 32 个文件，摘要一致。
- **发现与复查**　后端首次准备遇到存储锁占用，按原操作核对后继续。另记录一次工作区读取失败和一次未发请求的前端运行失败。工程存储现仅在操作开始前等锁，WSL 实测等待成功及超时拒绝。临时设备会话已撤销，两个执行资源释放，挂载恢复。三份 OpenAPI、Windows 生成类型、前端和原生程序构建及 Tauri 路由测试通过。Vite 提示主包超过 500 kB。未重跑无变动的验收场景。
- **下一步**　推进 P09 实验准备。P08 演示无剩余阻塞，独立人工审批与人工测试未执行。未发布或部署。

## 2026-12-18 P07 原隔离便签任务已合入并完成

- **委托范围**　从 `dev / 680145f` 开始，按项目所有者委托处理[原演示任务](docs/acceptance/p3/p07.md#原任务的合入与完成)。沿用测试账号 `p02-owner`，审查理由写明决定由 Codex 受托作出。没有修改权限或产品代码，独立人工审批未验收。
- **执行结果**　WSL Ubuntu 恢复原存档后核对目标、32 个文件和 52 项报告。DBOS Worker 按原队列把隔离便签项目从 `7ec1ab8` 更新至 `fb7268f`。错误前端候选返回 409，三项正确候选全部确认。两个并发请求只生成一份完成报告 `4fda9213ea63496bac907015f026ec40`，任务为 `completed`。
- **复核与下一步**　完成存档在另一份空库复查通过，临时会话已撤销，挂载已恢复，未产生模型请求。更新 P07 记录、支持矩阵和两份计划。提交及报告均未改变，未重跑构建和 52 项验收。演示无阻塞，按安排在 P07 暂停，未进入 P08，未改 CloudHelm 主分支，未发布或部署。

## 2026-12-18 P07.4～P07.7 独立项目的合入演练、逐项确认与并发完成

- **改动**　从 `dev / 7f5d1f1` 开始，更新工作项确认请求、Hub 处理器、桌面端确认弹窗和错误提示，同步 OpenAPI、使用手册和支持矩阵。请求 `p2-work-item-accept-r2` 新增必填的 `expected_candidate_id`。Hub 根据已合入的记录核对用户看到的本项候选，桌面端和 Hub 需一起更新到 `p1-hub-api-r14`。数据库、证据及工作流格式不变。
- **独立验证**　[演练记录](docs/acceptance/p3/p07-exercise.md)中的测试账号模拟两次批准。目标前进后旧尝试停止，旧报告不能复用。两次重新从队首提交构建并验收，分别通过 52 项。新版本缺少本次审查时合入被拒，第二次模拟批准后合入 `fa3f734`，保留外部说明文件。第一轮前端候选申请确认返回 409，正确的三项共用一份报告。两个并发完成请求只生成一份报告和一条完成事件。
- **环境和检查**　WSL Ubuntu 24.04 临时 PostgreSQL 与 DBOS Worker、Windows Edge 页面检查、三份 OpenAPI、Windows 桌面前端构建和 Tauri 路由测试通过。Vite 提示主包超过 500 kB。四份执行资源已释放，临时库已清理，存储挂载恢复。未请求模型，未跑 P08 的 Tauri 原生全流程。
- **阻塞与下一步**　原项目的 [`fb7268f`](docs/acceptance/p3/p07.md) 技术审查意见为建议合入。复查 Git 和存档，目标仍为 `7ec1ab8`，原操作未开始，三项均不能提前确认。正式审批和目标变化后的人工重审仍需有权限的用户提交。原任务待批准后按原队列合入、确认和完成。本轮止于 P07，未发布或部署。

## 2026-12-18 P07.4 隔离便签项目技术审查

- **技术意见**　建议合入 `fb7268f`。复核了[四份文件的改动](docs/acceptance/p3/p07-reviewed.patch)、[52 项验收报告](docs/acceptance/p3/p07-report.md)和搜索操作约定。WSL Ubuntu 在内存中从 P01 种子重建差异，逐行一致，32 个文件的清单摘要与队首提交匹配。未重复执行构建和验收。
- **审批状态**　[审查意见](docs/acceptance/p3/p07.md#p074-技术审查意见)已记录。Hub 的 Agent 委托权限不含 `review.submit`，须由有权限的用户在设备会话中提交决定。隔离项目仍待审批，未合入，后续确认与任务完成继续等待。

## 2026-12-18 P07 组合入队、正式验收和定向返工

- **P07.1～P07.2**　从 `dev / 50979cf` 开始，修改 `modules/integration/`、`modules/agent_runtime/verification.py`、`modules/collaboration/`、Runner 验收实例和离线前端配方、队列接口和桌面端。解决产物清单顺序不一致和验收库预填样例的问题。实际 DBOS 工作流对便签项目队首提交 `fb7268f` 构建三份 OCI 归档并核对，独立 HTTP、Windows Edge、重启和故障检查 [52/52 通过](docs/acceptance/p3/p07-report.md)。
- **P07.3**　另一项目刻意让页面漏掉正文命中。51/52 的失败报告指向前端。修复 `modules/workspaces/commands.py` 中刷新依赖的任务编号错误，保留后端、替换前端、重新组合、排队和构建，新报告 52/52，通过后关闭原问题。
- **P07.4～P07.7**　[待审查改动、操作编号及复验步骤](docs/acceptance/p3/p07.md)已保存。在独立空库恢复了待审批记录。未批准时合入、三项提前确认和两次并发完成都被拒绝。Git 层的目标分支推进和写入成功后丢响应、数据库中的取消与回复两种顺序均已复查。三份 OpenAPI、Windows 前端类型与构建通过，Vite 提示主包超过 500 kB。执行资源已释放。
- **阻塞与下一步**　等待有权限的用户审查隔离便签项目的最终提交。尚未执行批准后的写入、目标变化后重新审批、三项正式确认和成功完成的并发验证。按项目所有者安排，本轮止于 P07，不启动 P08 或 P09。未代填人工决定，未发布或部署。

## 2026-12-18 P06 选定候选、组合和两轮联调

- **P06.1～P06.3**　从 `dev / 9f645fb` 开始，修改 `modules/integration/`、协作和工作区命令、Agent 同事候选只读工具、工程队列、同版 API 与桌面端。每轮从同一份起始代码生成两份开发候选和一份集成候选，逐一核对 32 个文件。第二轮首笔写入后模拟中断，续跑仍使用原选择。
- **P06.4～P06.5**　每轮 WSL HTTP 查询通过 9 项，Windows Edge 真实页面从搜索、改名、新增到清空均符合样例。独立 Git 检查识别了冲突文件、参与人和越界改动。[组合记录](docs/acceptance/p3/p06.md)保留提交、命令、版本及实际结果。临时环境已清理，目标分支未合入。
- **验证与下一步**　三份 OpenAPI、Windows 前端类型和构建、Tauri 路由测试通过，Vite 有包大小提示。组合测试直接调用已入队的处理函数，未做原生窗口验收。下一步 P07 只排组合版本，核对最终验收和工作项归属。批准合入须由有权限的用户决定。

## 2026-12-18 P05 需求版本和分工变更

- **P05.1～P05.5**　从 `dev / 6ed01d1` 开始，修改协作、运行时、工作区与返工处理、Hub 接口和桌面端。新输入保留旧记录与实际文件，未查清的写入会拦住切换。临时 PostgreSQL 验证原会话读新要求、无关项跨两版继续写和整项暂停。正文搜索独立 HTTP 9 项和补充 3 项通过。Windows Edge 查出旧页面误发 `q`，改用 `keyword` 后命中和空列表均通过。
- **P05.6～P05.7**　单人开发可按已写文件和剩余预算增派同事，也可保存双方差异后交给一人。两种调整都用临时库和实体目录验证。开发工具统一为 `named-r4`，只有已分工会话能收发消息。同步 D01 v4.7.6、设计索引 v4.7.14、同版协议、手册和[检查记录](docs/acceptance/p3/p05.md)。
- **检查和下一步**　WSL 三份 OpenAPI 一致，Windows 生成类型、桌面构建及一项 Tauri 路由测试通过，Vite 有包大小提示。未新增付费请求，未跑正式合入和原生全程演示。尚需将两轮新增检查接入最终验收。下一步 P06 保存选定的候选并组合联调。

## 2026-12-18 P04 会话间提问、等待和恢复

- **P04.1～P04.3**　从 `dev / f236d70` 开始，修改 `modules/collaboration/`、`modules/agent_runtime/`、空库脚本和权限、Hub API、Worker、同版协议与桌面端。两条问题和两条回复均已处理，实测回复先到、后到、重复到达、暂停时到达以及超时只提醒一次。恢复后按原会话只排队一轮。
- **P04.4～P04.5**　三次启动独立 Hub Worker，两次中断后 DBOS 找回原工作流，等待续接沿用原历史。另用真实工作区验证更换工具编号不会重复写入。互相等待时暂停后端并保留前端原问题。重复返工的分项检查使用合成反馈和数据库记录。输入、命令和限制见 [P04 记录](docs/acceptance/p3/p04.md)。
- **验证与下一步**　WSL 空库、三份 OpenAPI、Windows 类型生成和桌面构建、Tauri 路由测试通过，Vite 提示主包超过 500 kB。没有新增付费请求，未做原生客户端人工验收或完整审查。当前无开发阻塞，下一步 P05 需求变更和已有代码复核。

## 2026-12-18 P03 协调分工和双开发会话

- **P03.1～P03.4**　从 `dev / 2524f6d` 开始，运行时和工作区负责人在同一任务为两个开发项分别登记会话、工作区和 DBOS 工作流。独立检查覆盖后端 9 次查询、Windows Edge 的 7 次实际页面请求、写入中断后按原操作核对、重复提交与过期摘要拒绝。[执行记录](docs/acceptance/p3/p03.md)按版本分别保存补丁和验证范围。
- **P03.5～P03.7**　修改 `modules/agent_runtime/`、`modules/collaboration/work_item_run.py`、`modules/integration/rework_sources.py`、`services/hub-worker/`、协议和桌面端。协调者只给建议，保存后前后端分别改两份文件。首笔开发请求重叠 13.143634 秒。按登记单价计算共 0.082272192 美元，另两次失败预留 0.090132 美元待核。审查和验证按所属工作项检查候选及预算，修复审查结果转返工时读取返回值的错误。
- **检查和下一步**　WSL 临时 PostgreSQL 验证预算 5 美元下两笔各预留 4 美元只能先受理一笔、缺用量后补录、未定价模型启动遭拒。模拟候选构建检查跨项拒绝。两套补丁可分别应用，三份 OpenAPI、Windows 桌面类型和构建通过，Vite 提示主包超过 500 kB。未做双构建容量测试、正式审查返工、原生人工验收或供应商账单核对。当前无开发阻塞，下一步 P04 收件箱与等待恢复。

## 2026-12-17 P02 保存分工、隔离工作区和转交文件

- **完成 P02.1～P02.2**　基于 `dev / 69beaf1`，在 `modules/collaboration/` 保存接口约定、负责人、文件和依赖。集成复用任务的默认项。真实临时库验证两项就绪、集成等待、迟到启动不覆盖分工、重放、依赖环和范围冲突。已提交候选的依赖另外用隔离的数据库记录核对。
- **完成 P02.3～P02.5**　`modules/agent_runtime/` 和 `modules/workspaces/` 按分工检查写入。前端改动后后端的 32 个文件不变，跨项改写遭拒且未新增操作。转交更新双方分工，旧版本和旧负责人不能再写。同步 `packages/contracts/`、Hub 路由、桌面分工与转交操作。实际输入和复现方法见 [P02 记录](docs/acceptance/p3/p02.md)。
- **验证与下一步**　WSL 临时 PostgreSQL、Git 工作区、三份 OpenAPI 校验通过。Windows 的类型生成检查、桌面构建和一项 Tauri 路由测试通过，Vite 有包大小提示。没有执行原生人工操作或正式合入。当前无开发阻塞，下一步 P03 独立会话和实际并行请求。

## 2026-12-17 P01 确定便签起点和独立检查

- **完成 P01.1～P01.2**　从 `dev / 6edda41` 开始，由项目负责人、示例维护者和独立验收人员分别[复查 P2、导入和运行示例](docs/acceptance/p3/README.md)。导入提交 `7ec1ab8`，32 个文件与种子树一致。WSL Ubuntu 上从空库迁移并启动，原有 HTTP 检查默认阶段 43/43 通过。联网安装未完成，使用锁文件校验通过的 20 个 wheel 离线构建后端。
- **完成 P01.3～P01.5**　新增 `docs/acceptance/p3/` 下的两轮样例和独立 HTTP、Edge 检查。修改 `packages/contracts/p1/reference_build_scope.py` 并更新运行手册。Runner 实测四份文件可单独或一起改，锁文件和构建脚本仍受保护。调整只影响 CloudHelm，起始便签代码没有试改内容。
- **验证和限制**　[命令与原始返回](docs/acceptance/p3/p01-baseline.md)表明，改动前搜索“周报”得到 HTTP 200 和三条记录，第一轮只应返回一条。Windows Edge 缺搜索框，两条新检查均按预期失败，数据已清理。尚未执行候选版本的正式验收。P01 无阻塞，P2 缺项另记。下一步按 P02 落实分工、工作区和文件权限。

## 2026-12-17 开发前复查已有改动

- **已完成**　复查 `dev / 6edda41` 的 91 个本地文件和 5 个未推送提交。在原有删除功能上修正四处问题。删除会话后仍统计它的费用，旧会话不能沿用已删除的模型配置，删除非默认配置时保留实际默认项，删除任务前核对未结束的写入和资源。涉及 `modules/agent_runtime/{admission,model_config_application}.py`、`modules/collaboration/delete_commands.py`、桌面端提示和运行手册。其余原有改动范围见 12 月 14～15 日的记录。
- **验证**　WSL Ubuntu-24.04 的 `.venv/bin/python -B -m scripts.p1.check_public_contracts` 核对三份 OpenAPI 一致。用内存 SQLite 和模拟执行上下文复现并拦截了 8 个已删除会话费用或配置相关场景。模拟数据库返回的操作记录，确认待核对的写入阻止删除，已查清的旧操作不阻止删除。Windows 上 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 和 `npm.cmd --prefix apps/desktop run build` 通过，Vite 提示主包超过 500 kB。检查待推送路径与新增行，未发现私密文件或常见凭据格式。
- **限制和下一步**　删除非默认配置的返回值经代码核对，未重跑完整数据库、模型服务或原生窗口验收。继续便签项目的 P01 准备工作。

## 2026-12-15 重写核心设计文档与开发手册写作风格

- **已完成**：
  - 修订 `AGENTS.md §7`，补充面向人读的写作检查规则（明确把[摘要必要性评审](docs/architecture/2026-11-28-hash-necessity-review.md)和[多 Agent 协作执行计划](docs/implementation/p3-multi-agent-plan.md)作为范例，禁换皮黑话、“有权人类”腔调、压缩电报体和段尾堆砌免责套话），并清理 `AGENTS.md` 自身措辞。
  - 重写整套 `v4.7` 设计文档：[云舵 CloudHelm 毕设设计书（现行版）](云舵%20CloudHelm%20毕设设计书%20v4.10.md)、[docs/design/README.md](docs/design/README.md) 以及 `D01`～`D06a`（`docs/design/01-domain-collaboration.md` 至 `06a-workpackages.md`），保留全部版本号、字段名、状态枚举、协议参数与现有未提交改动事实（含 2026-12-14 移除外部时钟证明与单轮时长/单次预留上限），拆短长段并改为直白工程表述。
  - 重写常用开发与维护手册：`docs/development/{demo-workflow,p1-hub,p1-desktop,p1-delivery,p1-remote-agent,p1-engineering,p1-resources,p1-independent-runner,p2-runtime,p2-previews,p2-candidates,p2-verification,p2-handoffs,p2-merge-queue,p2-review,p2-rework}.md`。
  - 清理活跃文档与入口：[docs/acceptance/support-matrix.md](docs/acceptance/support-matrix.md)、[README.md](README.md)、[apps/desktop/README.md](apps/desktop/README.md) 及 [PROJECT_PLAN.md](PROJECT_PLAN.md) 的当前入口与 P2 出口～P6/未决项/交付流程，顺带修复 16 处历史失效章节锚点。早期 P0/P1/P2 验收归档与历史流水日志保持原貌。
- **核验（UTC `2026-12-15T12:31Z～12:32Z`）**：
  - 30 份改动文档及全仓库追踪文件 UTF-8 编码、仓库必需文件、相对路径与章节锚点、全库反向锚点引用及 `git diff --check` 全部通过（30 份文档 0 坏链、失效锚点 16→0，0 新增跨文档断链，0 格式告警）。
  - 28 份核心重写文档统计（相对 `HEAD`，不含 `AGENTS.md §7` 示例词）：总行数从 4270 行精简至 3878 行（-9.2%），典型黑话/生硬换皮表达从 216 处降至 12 处（-94.4%，剩余为“准入”、显式缓存/显式 `null`、现有 UI 按钮名或历史锚点），防御式免责句式从 146 处降至 63 处（-56.8%），220 字以上长段从 241 段降至 96 段（-60.2%）。
- **未执行与下一步**：本次仅改文档，未运行后端数据库、构建、模型或桌面端测试；当前无阻塞，改动保留在本地 `dev` 工作区。

## 2026-12-14 新增任务/会话/模型配置删除并移除单轮时长与单次预留上限

- **已完成**：
  - **新增软删除与墓碑同步**：
    - 在 `cloudhelm.tasks`、`cloudhelm.agent_sessions`、`cloudhelm.model_config_revisions` 增加 `deleted_at` 列（同步 `database/migrations/hub_baseline.sql` 与 ORM 表定义），为 `cloudhelm_api` 补齐 `agent_sessions(deleted_at)` 更新权限。
    - 新增 `POST /api/tasks/{task_id}/delete`（[delete_commands.py](modules/collaboration/delete_commands.py)）：删除前拦截活跃 Agent Run、未销毁开发环境、运行中预览、进行中人工测试、活跃合并队列条目、未释放资源占用以及被 Release 引用的任务；删除后级联软删除下属 Session、发出 `task.deleted` 事件并在 `SyncSnapshot.tombstones` 中返回已删任务 ID。
    - 新增 `POST /api/tasks/{task_id}/agent-sessions/{session_id}/delete`（[session_delete.py](modules/agent_runtime/session_delete.py)）：拦截有活跃 Run 或未闭合等待操作的 Session；删除后清除 `work_items.owner_session_id`、发出 `task.agent_session_deleted` 事件，摘要/明细/流接口不再返回已删 Session。
    - 新增 `POST /api/model-configs/{config_id}/delete` 与 `POST /api/projects/{project_id}/model-configs/{config_id}/delete`（[model_config_application.py](modules/agent_runtime/model_config_application.py)）：拦截正被活跃 Run 使用的配置；删除后追加带 `deleted_at` 的新修订、吊销关联加密密钥、清理默认指针，同时保留历史已固定修订可读，且允许同 `config_id` 重建。
  - **移除单轮时长上限与单次请求预留上限**：
    - 从开发/审查/验证启动请求与 `TaskAgentPolicySummary` 移除 `max_duration_seconds` 与 `per_request_cost_upper_bound`（`RunPolicy` 保留可选字段以兼容历史已存记录），不再设置 `deadline_at` 与单轮超时中断，不再在单次请求前强制预留或因超单次预留阻断任务；Task 总预算、币种核对与单模型 `max_output_tokens` 继续生效。
  - **协议与桌面端联动**：
    - Hub API 协议升至 `p1-hub-api-r12`（120 路径 / 131 操作 / 276 Schema），刷新 `packages/contracts/p1/hub-openapi.json`、`apps/desktop/src/agent-contract.generated.ts` 及 `apps/desktop/src-tauri/src/security.rs` 路由白名单。
    - 桌面端在任务详情、Agent Session 卡片与模型配置卡片补齐带二次确认的删除按钮，`useHub.ts` 接入 `task.deleted` / `task.agent_session_deleted` 同步处理；移除新开开发与专家 Run 表单中的时长/单次预留输入框，并在 Run 行与详情中隐藏 0 预留与空截止时间。
    - 同步更新 `apps/desktop/README.md`、`docs/development/{p1-hub,p1-desktop,p2-runtime,demo-workflow}.md` 及 `docs/acceptance/support-matrix.md`。
- **演示库对齐与验证（UTC `2026-12-14T14:22Z～14:48Z`）**：
  - **WSL 演示库对齐**：对现有 `demo-full` PostgreSQL 幂等补加三张表的 `deleted_at` 列并重刷角色权限，保留原有数据。
  - **WSL（Ubuntu 24.04 / Python 3.12.13 / Docker PostgreSQL 16.13）**：
    - `scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub/Remote/Runner 三份快照一致）、`scripts.p1.check_database`（72 张业务表与最小角色权限）及改动 Python 文件 `py_compile` 全部通过。
    - 隔离真库 + FastAPI 端到端集成验证通过：覆盖无时长/单次预留启动 Run、`deadline_at=None`、`reserved_cost=0`、总预算耗尽拦截 `model_budget_exhausted`、模型配置活跃拦截/删除/吊销密钥/历史修订可读/同 ID 重建、Session 活跃 Run 与未闭合等待拦截/删除/幂等重放/清理 `owner_session_id`/明细与流 404、Task 活跃 Run 与 Release 引用拦截/删除/幂等重放/快照移除与墓碑写入（验证中一并发现并修复了 `session_delete.py` `request_digest` 传参类型错误与 `DeleteTaskRequest` 继承 `StartTaskRequest` 导致分发冲突两处问题）。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（5/5 通过）及 `git diff --check` 全部通过。
- **未执行与下一步**：未重启用户前台终端中正在运行的 `demo-full` Hub 与 Windows Desktop 进程，也未在 Tauri 原生窗口手工点按删除按钮；重启演示后端和桌面端即可生效。当前无阻塞。

## 2026-12-14 修复 Responses SSE 安全缓冲空事件导致模型请求失败

- **已完成**：排查并修复 `gpt-6.3-astra` 在 Responses API 下启用安全缓冲（`safety_buffering: true`）时触发 `model_request_failed` 的问题。上游在工具调用参数缓冲期间发送只含 `event:` 与注释行、无 `data:` 的占位块，`openai` Python SDK `3.29.0` 的 `SSEDecoder` 会将其派发为 `data=""` 导致 `JSONDecodeError`。
  - 在 `modules/agent_runtime/sse_parser.py` 新增按 WHATWG SSE 规则工作的 `SSEFrameNormalizer`（丢弃无有效 `data:` 的空事件块，并对超大块保持 2 MiB 内存上限），在 `modules/agent_runtime/sdk.py` 的 `_ObservedSSEStream` 中接入过滤。
  - 在 `modules/agent_runtime/sdk.py` 捕获意外模型请求异常时向 `stderr` 输出脱敏 JSON 诊断行（只记录异常类名、原因类型、HTTP 状态码、SSE 观测标志和最深栈帧位置，不记录密钥、请求头或响应正文）。
- **验证（UTC `2026-12-14T13:57Z～13:58Z`）**：
  - WSL（Ubuntu 24.04 / Python 3.12.13）：`SSEFrameNormalizer` 与脱敏诊断日志定向单测通过（覆盖安全缓冲占位块、多余空行、`id:` 后空块、多 `event:` 覆盖、超 2 MiB 合法帧透传及超大注释块丢弃）；`py_compile` 与 `git diff --check` 通过。
  - WSL 实机直连 `demo-full` 当前项目配置调用正式 `modules.agent_runtime.sdk.run_turn`（工具桩拦截、不写库不扣预算）：`gpt-6.3-astra` 完整通过流式工具调用 `workspace.repo_map`（`streaming` → `executing` → `returned`），并准确记录 `service_tier: priority` 与 `usage`（3758 input / 39 output）。
- **未执行与下一步**：未重启当前正在前台运行的 `demo-full` Worker，也未在 Desktop 页面重跑完整任务；当前无阻塞，重启演示后端并新建开发 Session 后即可生效。

## 2026-12-14 多 Agent 协作执行计划

- **已完成**　新增[多 Agent 协作分步计划](docs/implementation/p3-multi-agent-plan.md)，在 [PROJECT_PLAN.md 第 6 节](PROJECT_PLAN.md#6-p3-多-agent-协作)加入入口。按 P01～P09 拆成 52 步，列出负责人、要改的代码和每阶段可以核对的结果。
- **进行中与限制**　当前仍在核对 G01f 的独立目标机交付。计划编写无阻塞。P3 尚未开工，正式开发仍等待 P2 完成。便签示例默认的前端构建范围不含搜索页源码，P01.4 要先解决这个问题。
- **验证**　Windows 下用 Node.js 逐项核对 UTF-8、阶段和步骤编号、完成标志及计划正文的 53 个链接，均通过。Git 差异格式检查通过。本次只改文档，未运行模型、构建或业务验收。
- **下一步**　按 P01.1 核对 P2 剩余工作，准备两轮搜索样例和独立检查方法。

## 2026-12-14：移除预览访问与代理控制的外部时钟证明

- **已完成**：按项目所有者要求，将预览访问撤销与代理控制计时与普通远端部署（`8b72cb7`）对齐，彻底移除外部硬件时钟证明要求（`PreviewClockSupport` 与 `cloudhelm_preview_clock` 依赖）及 `PreviewAuthorizationRecord.revocation_clock_evidence_digest` 字段。
  - 源码改动：`modules/workspaces/preview_timing.py` 改为直接使用当前 Linux 进程的 `CLOCK_BOOTTIME` 单调时钟与默认策略误差余量（读写余量各 1 µs、相对速率余量 2,000 ppm），保留跨进程重启 `pending_time_unknown` 与单调回拨永久失信封闭入口规则；同步更新 `modules/workspaces/{preview_access,preview_environments}.py`、`packages/contracts/p2/previews.py`、`services/hub-api/{app,preview_proxy,preview_server,preview_transport}.py` 及 `apps/desktop/src/HumanTestPanel.tsx`。
  - 契约与文档同步：刷新 `packages/contracts/p1/hub-openapi.json`（仍为 `p1-hub-api-r11`，Hub 116 路径 / 127 操作 / 272 Schema）；升级设计文档至 D05 `v4.7.4`、D06/D06a `v4.7.5`、索引 `v4.7.13` 并同步 `AGENTS.md`、`docs/decisions/p0/preview-access.md`、`docs/development/{demo-workflow,p2-previews}.md`、`PROJECT_PLAN.md`（修订 127）及 `docs/acceptance/support-matrix.md`（r19）。
- **自动验证（UTC `2026-12-13T22:05Z～22:21Z`）**：
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：定向脚本验证 6 项全部通过（默认无外部证明读取真实 `CLOCK_BOOTTIME`、保守 `upper_ms` 余量计算、同纪元撤销待确认→超时与跨纪元重启转 `pending_time_unknown`、时钟回拨永久失信、`PreviewProxy` 3 秒控制间隔超时封闭、`create_app`/`preview_server` 去除外部提供方且仅在 `CLOCK_BOOTTIME` 不可用时拒启）；`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub/Remote/Runner 三份快照匹配）及受管 Python 源码 UTF-8/AST 检查全部通过。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（Vite 仍有主包 >500 kB 提示）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（5/5 通过）及 `git diff --check` 全部通过。
- **未执行与下一步**：未执行带独立域名与真实 TLS 证书的正式预览代理实机联调（E07e），正式客户端预览在满足域名/TLS/隔离条件前仍保持关闭。当前无阻塞，改动保留在本地 `dev` 工作区待确认提交。

## 2026-12-13 桌面操作与演示环境恢复

- **已完成**　补齐[桌面交付流程](docs/development/demo-workflow.md)所列入口。涉及 Desktop、Hub API 和 Worker、Agent、合并验收、交付、预览、执行器、恢复脚本及同版接口。Hub API 更新为 `p1-hub-api-r11`。保留用户已有的文案和验收资料改动。
- **现场核对**　WSL Ubuntu 24.04 原 `demo-full`，PostgreSQL 端口 55437，原 16 GiB 工作盘、账本和三份归档均匹配。使用 WSL 管理入口按原登记挂盘并启动 ResourceHost，使用 `bash scripts/cloudhelm.sh --profile L2 restore --start --foreground` 恢复 Hub 和 Worker。会话过期后另行续签。Windows 访问 19082 返回 200。任务合入历史、可用的 50/50 报告和完成报告均可查回，本轮未重新执行历史验收。
- **实际运行**　通过 Hub 提交本机发布验证 `16ba63d36d9f405cb0ee971c4fcaa69d`，复用最终构建 `build-operation-31c9e61b0c6c46af813af50fd43d01b4`，资源草稿为 `d24e60c6e0f54b22a478e24a455f34a5`。三份镜像运行，迁移到 `0002_add_updated_at_index`，三项后置检查通过。健康观察 35.21 秒共 12 次，核对到两份证据、资源已释放、原任务仍为 completed 版本 27。随后补充的目标机回环和断线核对只做了定向模拟。
- **自动检查**　Windows `npm.cmd --prefix apps/desktop run build` 通过，Vite 提示主包超过 500 kB。Agent 类型生成核对、Cargo 离线检查与 5 项原生测试通过。WSL `scripts.p1.check_public_contracts` 核对 Hub 116 条路径及 Remote、Runner 快照一致。定向检查覆盖准备等待、合入筛选、四阶段顺序与异常清理、SSH 环境检查、L3 阻断、回执补报、回环访问和预览准入。
- **进行中与限制**　未执行新任务的完整模型及四阶段联调、创建 Release、实际远端部署或原生开窗。当前 L2 没有正式预览安装和可信时钟证明，未提交人测。下一步用独立测试目标核对 L3、真实 SSH、WebView2 和有权人类的结论。原有待核对部署未改动。

## 2026-12-10：完整演示环境的便签验收

- **已完成**：按授权核对并删除旧宿主账本和两块已卸载的 16 GiB 旧盘，WSL 确认回收 32 GiB。`demo-simple` 和原任务保留。另起同版 `demo-full`（WSL Ubuntu 24.04、本机 Hub `19082`），核对 PostgreSQL 当前初装基线、Worker 和构建服务就绪。
- **已验证**：对队首集成提交 `82842eb837ba17b961716e5a3083a494e0c83899` 的构建 `build-operation-31c9e61b0c6c46af813af50fd43d01b4`，读取并核对同一构建的前端、后端和 PostgreSQL 三份 OCI 制品。用本机操作入口 `.thesis-work/demo_full_verify.py` 启动隔离实例，运行未改动的 `docs/acceptance/reference/r1/verify_http.py`。首轮基线 43 项通过，登记第二阶段准备记录时因编号冲突中断；修正编号后在新实例重跑，四阶段分别通过 43、3、2、2 项。报告 `verification-df83e9ecdef5438c9ec300c438f77337` 经 Hub 回查为可用，50/50 通过。测试实例已清理，未发现仍在运行的测试资源组。
- **已完成**：操作者在桌面端批准并执行合入，选用正式报告、接受工作项并完成任务。经 Hub 复查，队列已合入、工作项已接受、任务无剩余阻塞；可查询完成报告 `7bdfced4bf864b5785a0bd49e36e0957`。
- **演示环境清理与占用**：按授权停机并移除旧 `demo-simple`（`19081`）、其独立 PostgreSQL 卷和 1 GiB 工作盘。`demo-full`（`19082`）正常，完成报告仍返回 HTTP 200。清理后在 WSL 采样约 3 秒，Hub API、Worker、构建管理进程及 PostgreSQL 合计约 690 MiB、0.13 个逻辑核；没有活动构建或预览资源组，本次未做负载测试。
- **待办与限制**：未执行远端发布和正式人测。桌面端仍缺发起最终构建和准备正式验收环境的入口，本次用本机维护步骤完成。现场演示可用新任务展示 Agent 实际推进，并用这条已完成任务讲解验收、合入和完成证据。

## 2026-12-10：开发版只保留当前实现

- **已完成**：开发环境改用同版组件和独立空库。Hub 由 `database/migrations/hub_baseline.sql` 和唯一初装修订 `0001_hub_baseline` 建立当前结构；删除 27 个旧修订、旧库升级命令和旧快照专用收尾入口。保留当前部署收尾及按原 ID 核对结果的能力。修正 `scripts/cloudhelm.sh` 的模块导入。
- **已完成**：移除 Agent 旧工具策略、旧摘要及压缩检查点回退、旧 Runner 启动退路、旧 npm 种子导入和旧价目表；保留现用开发、审查、验证协议及两组现用价格预设。Hub 与 Desktop 配对更新为 `p1-hub-api-r10`。删除 `docs/archive/` 下 46 个旧版设计副本和旧隔离 Compose 配置，同步开发手册及设计索引。
- **已验证**：WSL Ubuntu 24.04 / PostgreSQL 16.13 隔离空库初始化、同版重入、维护锁、事务回滚与两类运行角色各 11 项权限拒绝通过；测试库设为不匹配的修订后，初始化返回 `database_baseline_incompatible`。首次对照发现 PostgreSQL 重新输出部分 CHECK 的类型转换和括号，改为核对实际库的对象及权限。
- **已验证**：UTC `2026-12-10T06:54:46Z` 至 `06:55:51Z`，独立 L1 实例经 `bash scripts/cloudhelm.sh up/status/down` 建出 72 张业务表、18 个显式索引与 2 条身份序列，`/health/live` 返回 HTTP 200，Worker 在运行；临时实例和卷已清除。WSL 的三份 OpenAPI 契约检查与 Agent 当前策略定向验证、Windows 的 Agent 类型生成核对和 `npm.cmd --prefix apps/desktop run build` 通过。
- **下一步**：用独立 L2 开发环境彩排真实模型、工作区自测和候选构建。本轮未用真实模型、原生桌面交互或独立目标部署，也未清理已有运行数据。

## 2026-12-10：单 Agent 演示前核查

- **范围**：`dev / 2102850` 及当前工作区，保留既有未提交改动。本轮复查了 [Hub 一键入口](scripts/cloudhelm.sh)、[桌面端](apps/desktop/README.md)和 [P2 验收记录](docs/acceptance/g01.md)。核查记录时间为 `2026-12-10T06:21:50Z`。
- **已验证**：Windows 在 `apps/desktop` 运行 `npm.cmd run build` 通过，仅有前端包体大小提示。WSL Ubuntu 24.04 在仓库根目录运行 `uv run --locked --offline --no-sync python -B -m scripts.p1.check_public_contracts`，Hub `p1-hub-api-r9`、Remote 和 Runner 的 OpenAPI 均匹配。
- **当前阻塞**：WSL 从仓库根目录执行 `bash scripts/cloudhelm.sh doctor` 和 `bash scripts/cloudhelm.sh status`，均报 `ModuleNotFoundError: No module named 'database'`。加 `PYTHONPATH=.` 后两条命令成功，默认 `L1` 配置的 PostgreSQL、Hub API、Worker 均未运行，资源执行进程不可达，工程登记文件未配置。
- **未执行与下一步**：本轮没有启动或升级现有数据库，也没有运行真实模型、原生 Tauri 操作或远端部署。演示前修正一键入口、配齐本机开发环境，并用同版 Windows Desktop 和固定便签项目彩排真实模型流式输出、改代码、容器自测与生成候选；P2 正式验收仍按计划推进。

## 2026-12-07：G01f 配套修复（Git 导入、SSH 初装与独立交付）

- **起点**：从 `dev / 0c92de9` 和已有未提交源码接续；在[项目计划](PROJECT_PLAN.md#g01f-配套修复git-导入ssh-初装与独立交付)登记 8 个工作包。保留任务开始前的工作树改动。原 G01f 中断部署保持待核对，本轮未连接原目标、未向其发起部署。
- **已实现并定向核对 G01f-1、2**：Windows 原生 `bridge.rs` 校验在 SQLite 准备前拒绝含凭据和非 HTTPS 地址；Hub ASGI 拒绝 20 种非法 URL，真实 Git 禁止 `file://`。WSL Ubuntu 24.04 / PostgreSQL 16.13：`0026_git_source_imports` 空库初始化通过，7 种缺字段或错绑写入被拒绝，占位凭据不在导入、命令、事件或工作流记录。UTC `14:33:08Z–14:33:32Z`，实际 Hub 请求返回 202，原 Worker 登记 HTTPS 测试仓库 `refs/heads/master`，SHA `7fd1a60b01f91b314f59955a4e4d4e80d8edf11d` 与独立查询一致。带参照记录的 `0025` 升级后原记录逐字段相同，UTC `14:36:34Z` 原参照操作实际登记。Windows Rust 定向测试通过，未对已有应用 SQLite 做写入式测试。
- **已实现并定向核对 G01f-3**：隔离 Hub API、Worker 和 `0027` PostgreSQL 于 UTC `14:54:16Z` 通过缺失分支确认失败、原键返回同一 202、更正后新键登记正确 SHA 的验证；原失败可查。独立注入超时后状态维持 `accepted`，Worker 未重启 fetch，同项目也不能更换操作。隔离数据库与工程卷已清理。
- **已实现并定向核对 G01f-4、5**：真实 OpenSSH/sudo 验证禁用时间戳缓存时正确密码、`NOPASSWD` 与错误密码隔离，错误密码路径未启动脚本。临时 KVM Ubuntu 24.04（Linux `6.8.0-151-generic`、systemd 255、Docker 29.1.3）经 SSH 初装并登记 `g01f-resource-check`；修复独立包的 PyYAML 依赖后，目标实际 Agent 和专属 `dockerd` 位于同一嵌套 slice。目标机 `Resources.verify()` 核对 `cpu.max=150000 100000`、`memory.max=1744830464`、`pids.max=256` 和独立 ext4 字节上限通过。此证据覆盖真实初装与资源准入，未执行一整笔 Release 部署。
- **已实现并定向核对 G01f-6**：用同一 KVM、正式 `0027`、新目标 `g01f-generation-final` 和独立 HTTPS 通道。真实 SSH 将 Agent 换为第二代；激活的 Hub 绑定或未收尾的远端账本分别拒绝换代且两端身份与 systemd 进程未动。远端写入 `0600` 配置并运行第二代后，注入 Hub 最后一笔事务回滚；Hub 保留原代次及换代门禁。以同一请求恢复，当前 systemd MainPID 和 InvocationID 未变，Hub 登记第二代后实际认证轮询正常；已完成请求在 SSH 不可达时仍能返回原结果。在途用例以隔离记录验证，未启动实际冲突部署、未领取真实部署许可。虚拟机、隔离凭据及专用镜像已定向清理。
- **已实现并定向核对 G01f-7、8**：有固定链声明的 BuildDefinition、Hub 规划/批准及远端迁移以同一线性链核对；历史固定参照摘要保持一致。WSL 隔离 PostgreSQL 16.13/Alembic 1.20.0 实际执行 `0002 → 0003 → 0004`，错误起点、多头、断链被拒绝，原业务数据保留。Runner 使用锁定离线输入构建了真实 `0004` 后端 OCI（归档 SHA-256 `ca1d2f28adf26d329da05a3fc22f87dec9de489349422790a9f3276b6096f639`），独立运行核对迁移头，未形成 Release。真实 HTTP 断流与 Docker 29.1.3 核对 Range 从 `17321`、`34642` 字节续传，摘要和镜像加载通过；程序在完成回执落盘后终止时可读回原结果。跨操作以同一绑定最近成功回执和归档复用；缺失证据则重新下载、校验、加载。归档核对未使用独立目标的 Hub 许可实流。
- **集成检查**：Hub/Desktop 配对 `p1-hub-api-r9`，D04 `v4.7.6`。`scripts.p1.check_public_contracts` 三份 OpenAPI 匹配（Hub 108 路径、118 操作）；`scripts.p1.check_database` 在 UTC `14:54:06Z–14:54:18Z` 通过 `0027` 空库、运行角色及维护锁检查。Windows 的 Agent 契约核对、Desktop 构建及 `cargo test --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml bridge::tests` 通过，`git diff --check` 通过。SSH 引导文件保留既有安装脚本，换代脚本单独维护；目标事实模块的门禁与登记仍由同一所有者持有。
- **未完成与下一步**：`0002 → 0003 → 0004` 两次完整远端 Release 部署和健康窗口未执行。交付验证负责人须先为 `0003`、`0004` 固定同一隔离环境适用的完整制品、BuildRun 和独立验证证据，再逐次批准计划和执行；原 G01f 目标仍只核对原操作。既有未提交 `0025` 与 Git/SSH 源码是本轮依赖，未暂存、提交或推送混合差异。

## 2026-12-07：Hub 运行栈自动化、Remote Agent SSH 自动引导、交付/导入修复与 Desktop 闭环（升 `p1-hub-api-r8` / D04 `v4.7.5` / D05 `v4.7.2`）

- **起点与范围。** 接续本地 `dev` 工作区未提交改动（完整保留单 Agent 流式改造 `0025_p2_agent_run_stream` 与未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），系统修复参考排查中暴露的 **3 项核心体验痛点（本地多服务冷启动编排、Remote Agent 远端手工部署、Desktop 漏掉多处闭环交互）与 10 类真实源码缺陷（共 12 项）**。同步升级设计文档至 D04 `v4.7.5`、D05 `v4.7.2`、索引 `v4.7.10` 及 `AGENTS.md §2`，将 Hub/Desktop 配对协议升至 `p1-hub-api-r8`；保持总体设计 v4.7 三端信任边界、业务迁移基线 `0025_p2_agent_run_stream` 与全部 `AGENTS.md §8` 安全不变量不变，未新增任何 Python、npm 或 Cargo 外部依赖。
- **已完成（底座缺陷修复与受控升级：缺陷 #1～#5）。**
  - **#1 受控数据库线性升级与活跃连接门禁**（`database/maintenance.py`、`database/manage.py`）：新增 `upgrade_database` 与 `python -m database.manage upgrade`，校验 `recovery_required` / 活跃 `cloudhelm_worker` / `cloudhelm_api` 会话后按线型 Alembic 链执行迁移、重授对象权限、校验并升级角色连接配额，最后刷新 `runtime_baseline` 写回当前 `BUSINESS_REVISION` 与 `WORKFLOW_APP_VERSION`。
  - **#2 PostgreSQL 16.13+ 补丁范围兼容**（`database/readiness.py`、`services/remote-agent/migration.py`）：将硬编码 `16.13` 放宽为同大版本安全范围 `160013 <= server_version_num < 170000`。
  - **#3 Worker 连接配额与 `remote_http` 单连接池收敛**（`database/readiness.py`、`modules/delivery/remote_http.py`）：`cloudhelm_worker` 新库配额提升至 `16`（同时向下兼容旧库 `10` 不误判就绪失败），`remote_http` 仅创建单一 `control` 池消除额外 `normal` 池开销。
  - **#4 `hub-api` 安全启动诊断输出**（`services/hub-api/server.py`、`services/hub-api/app.py`）：启动就绪/配置异常以固定脱敏错误码 `{"error": code}` 输出至 stderr 并以非零码退出，绝不打印连接串或密钥。
  - **#5 全仓消除 `/home/cloudhelm` / `UID 1000` / 固定 Socket 硬编码**（新增 `modules/platform_paths.py`（108 行），同步 20 余处 `services/dev-runner/`、`services/hub-worker/`、`packages/contracts/p1/development_storage.py`、`scripts/p1/database_fixture.py`）：支持按当前非 root 账号或 `CLOUDHELM_STATE_ROOT` / `CLOUDHELM_RUNTIME_UID` / `CLOUDHELM_RUNTIME_GID` / `CLOUDHELM_RESOURCE_CONTROL_SOCKET` 适配（同时拒绝 Windows `/mnt/[a-z]` 挂载路径作为 Linux 私有根目录）。
- **已完成（一键运行栈与演示引导：痛点 #1）。**
  - 新增 `infra/runtime/compose.yaml`（持久化卷 `postgres-data`、`restart: unless-stopped`、`max_connections=48`、受控 `bootstrap_password` secret）、`.env.example`、`scripts/cloudhelm.sh`（纯 LF 入口）、`scripts/cloudhelm_stack.py`（532 行）与 `scripts/stack_runtime_io.py`（426 行）：支持 L1（PG + 自动 `init`/`upgrade` + Worker + Hub API）/ L2（+ 本地工程底座检查）/ L3（+ 自动按最新本机/WSL IP 签发续签 SAN 证书的 `remote_http` HTTPS 通道）三档一键管理（`doctor`/`up`/`down`/`status`/`logs`/`bootstrap-demo`），凭据仅落地于 Linux 原生 `0700` 私有目录下的 `0600` 文件。
- **已完成（Hub 管理接口补全与通用 Git 导入：痛点 #3 + 缺陷 #10～#12）。**
  - 新增 `packages/contracts/p1/stack_health.py`、`services/hub-api/stack_health.py`（140 行），更新 `services/hub-api/{contracts,errors,runtime,routes_projects,routes_engineering,routes_delivery}.py`、`modules/projects/{commands,source_commands,source_operations,source_receipts}.py`、`modules/integration/{candidates,verification}.py`、`packages/contracts/p1/{identity_requests,identity_results,source_requests,delivery_records}.py`、`packages/contracts/p2/{candidates,verification}.py`：
    - 开放 `GET /api/health/stack`（数据库/Worker/远端目标在线与工程存储健康聚合）；
    - 开放 `POST /api/projects` 受控建项目并默认在同一事务为创建人授予 `developer`（实机回归中同步修正 `expected_resource_revision=1` 与 `actor.principal.subject_id`）；
    - 开放项目源码导入列表（`GET .../source-imports`）、项目验证环境登记/列表（`POST/GET .../verification-environments`，实机回归中同步修正 `actor.principal.subject_id`、`TaskFactSource.method_ref` 与 `registered_at` 排序）、任务验收报告列表（`GET /api/tasks/{id}/verifications`）、交付对象只读列表（`GET .../targets|releases|environments|deployment-plans`）与已批准部署计划只读预检（`POST .../deployment-plans/{plan_id}/preflight`）；
    - 新增 `modules/workspaces/git_url_import.py`（200 行）与 `POST /api/projects/{id}/git-source-imports`，使用 `initialize_bare` + `git fetch --no-tags --no-recurse-submodules`（隔离全局/系统 Git 配置、`core.hooksPath=/dev/null`、`umask=0o077`，清除 `FETCH_HEAD`）将任意外部或本地 Git 仓库安全导入为完全通过 `validate_bare_metadata` 的受控裸库。
- **已完成（Remote Agent 打包、SSH 自动引导、换代与大归档/收尾/动态迁移修复：痛点 #2 + 缺陷 #6～#10）。**
  - 新增 `packages/contracts/p1/remote_bootstrap.py`、`modules/delivery/remote_packager.py`（135 行）、`modules/delivery/remote_cli.py`（94 行）、`modules/delivery/ssh_transport.py`（264 行）、`modules/delivery/ssh_bootstrap.py`（734 行），更新 `modules/delivery/target_facts.py` 与 `services/hub-api/routes_delivery.py`：
    - 支持确定性打包最小自包含 `remote-agent` 分发包（`build-bundle` 实测 166 文件 / 209,527 字节）；
    - 经系统 `ssh`/`scp` 强制先探测并由调用方显式确认 SHA-256 主机指纹，支持直连 HTTPS 与 SSH 反向隧道（`ssh -N -R` systemd 服务）双模式自动初始化远端有界存储、systemd `.slice`、专属 `dockerd`、`0600` 凭据、systemd 常驻进程与物理目标自动登记入库，且全部密码/私钥绝不落盘、不入库、不进日志与 DBOS 状态；
    - 新增 `reconcile_target_executor` 与 `POST .../targets/{target_id}/reconcile-executor`：Remote Agent 重启触发 `remote_executor_stale` 时，在强制校验同 `installation_id` 且无在途 `active_operation_id` 约束下原子递增 `generation` 并完成换代核对（存在在途未收尾操作时严格返回 409 拒绝）。
  - **归档断点续传、本地镜像复用、非首次收尾与动态迁移/服务集**（`modules/delivery/{remote_http,remote_application,closeout_application,deployment_planning,deployment_application}.py`、`services/remote-agent/{channel,archives,closeout,backend,migration}.py`）：
    - `GET /remote/v1/artifacts/{operation}/{storage_id}` 支持标准 HTTP `Range`（`206 Partial Content` / `416` 越界拒绝）；Remote Agent 端先查本地 `dockerd` 是否已存在目标摘要镜像直接 `tag` 复用，否则支持 `.tar.part` 断点续传与下载完成后 SHA-256 全量校验；
    - `remote-agent/closeout.py` 与 `closeout_application.py` 支持非首次安装（`environment_revision >= 1`）在仅 `artifact_prepare` 阶段中断超时时的受控收尾，保留既有运行基线不破坏现网容器；
    - `deployment_planning.py` 与 `remote-agent/migration.py`、`remote-agent/backend.py` 解除参照项目三服务与 `0002` 迁移硬编码，支持动态推导服务启动顺序与任意合法线性 Alembic 迁移链（含 `0003_*` 及以上自定义修订）及后置完整性校验。
- **已完成（OpenAPI 快照、Desktop 原生桥与全套交互页面闭环、文档同步）。**
  - 刷新 `packages/contracts/p1/{hub-openapi.json,remote-openapi.json}`（`p1-hub-api-r8`，Hub 108 paths / 118 ops / 256 schemas、Remote 8 paths、Runner 10 paths 均 `snapshot_match: true`），同步更新 `docs/design/{04-release-deployment,05-security-sync-operations,README}.md`、`AGENTS.md`、`packages/contracts/p1/README.md`、`apps/desktop/README.md` 及 `docs/development/{p1-hub,p1-remote-agent,p1-desktop,p2-runtime}.md`。
  - Desktop Rust 原生层（`apps/desktop/src-tauri/src/{security,bridge}.rs`）：升级 `API_SCHEMA = "p1-hub-api-r8"`；将 `ssh-probe`/`bootstrap-ssh`/`reconcile-executor` 纳入不落 `commands.sqlite3` 的独立秘密通道 `hub_submit_secret`（64 KiB 载荷、60s/300s 专用长超时客户端，普通路由白名单显式拒绝）；新增 `is_readonly_post` 放行只读 `preflight` 不写命令日志，补齐全部新查询/创建路由放行与单测。
  - Desktop 前端新增 `CreateProjectModal.tsx`（135 行）、`VerificationEnvSection.tsx`（166 行）、`RemoteTargetsPanel.tsx`（207 行）、`SourceImportSelector.tsx`（231 行）、`ProjectMembersPanel.tsx`（252 行）、`RemoteReconcileModal.tsx`（253 行）、`RemoteSshBootstrapModal.tsx`（385 行），改造 `App.tsx`、`api.ts`、`types.ts`、`useHub.ts`、`ConnectionPanel.tsx`、`CreateTaskModal.tsx`、`PlanPanel.tsx`、`VerificationPanel.tsx`、`lib/{navigation,status}.ts` 及 `components/{Icons,Sidebar,ShellHeader,GlobalBanners,CommandPalette,CreateDeliveryModal,WorkspaceControlDrawer}.tsx`：覆盖顶栏栈健康态势、连接偏好本机持久化、新建项目、成员角色授权/撤销、源码下拉与内置/外部 Git URL 一键导入、验证环境登记与验收报告列表、远端节点 SSH 自动引导（指纹先探后装 + 双连接模式）与重启换代、交付对象下拉关联与构建前销毁开发环境提示、部署预检与受控收尾完整闭环。
- **代码规模评估。** 新增模块绝大多数控制在 400 行评估线内：`remote_cli.py`（94）、`platform_paths.py`（108）、`remote_packager.py`（135）、`stack_health.py`（140）、`git_url_import.py`（200）、`ssh_transport.py`（264）、`CreateProjectModal.tsx`（135）、`VerificationEnvSection.tsx`（166）、`RemoteTargetsPanel.tsx`（207）、`SourceImportSelector.tsx`（231）、`ProjectMembersPanel.tsx`（252）、`RemoteReconcileModal.tsx`（253）、`PlanPanel.tsx`（381）、`RemoteSshBootstrapModal.tsx`（385）。超出 400 行评估线的模块为 `stack_runtime_io.py`（426）、`cloudhelm_stack.py`（532）、`ssh_bootstrap.py`（734，含远端嵌入式引导与换代 Python 脚本模板）、`VerificationPanel.tsx`（477）与 `CreateDeliveryModal.tsx`（477），职责边界清晰；后续迭代可将 `ssh_bootstrap.py` 的嵌入式远端脚本拆分为独立模板文件。
- **自动验证（UTC `2026-12-07T10:10Z～11:09Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13 / Docker 29.1.3 / 真实 PostgreSQL 16.13）**：
    - 全仓 CI 等价检查全部通过：490 份 Python 源码 UTF-8/AST 语法校验、参照后端 `uv lock --check --offline` 与 OpenAPI 一致性、仓库结构/UTF-8/禁止入库检查、`git grep '/home/cloudhelm'` 零源码硬编码、`bash -n scripts/cloudhelm.sh` 纯 LF 校验、`git diff --check` 零告警、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（`p1-hub-api-r8`，108 paths / 118 ops / 256 schemas、Remote 8 paths、Runner 10 paths 全部 `snapshot_match: true`）、`scripts.p1.check_workspace_git`（22 cases）、`scripts.p1.check_artifact_content`（`p1-artifact-content-r2`）、`scripts.p1.check_database`（真实 PG 16.13、`0025_p2_agent_run_stream`、73 张业务表、`api`/`worker` 11/11 拒绝、DBOS 3.2.0、完整清理）与 `modules.delivery.remote_cli build-bundle` 打包实测。
    - 专项实机与端到端自动化验证全部通过：
      - `verify_step1.py`：真实 PG 16.13 上验证 `database.manage upgrade`（`0024 -> 0025` 线性升级 + 活跃 worker 连接阻断拒绝）与 `hub-api` 启动脱敏错误码退出；
      - `verify_step3.py`：WSL 实机跑通 `./scripts/cloudhelm.sh` L3 全链路（`doctor` → `up` 自动起库/迁移/Worker/API/带最新 WSL IP SAN 的 `remote_http` HTTPS → `status` → `bootstrap-demo` 两次执行幂等 → `down --stop-db` 干净停机）；
      - `verify_step45.py`：验证最小打包归档离线零外网依赖解压导入及嵌入式远端引导/换代脚本 AST 合法性；
      - `verify_step6_and_api.py`（`ALL_STEP6_AND_API_VERIFICATIONS_PASSED`）：真实 PG 16.13 上完整通过 Part G（490 `.py` AST/UTF-8）、Part A（`GET /api/health/stack`、`POST /api/projects` 201/409、`POST/GET /verification-environments`、`GET /source-imports`、`GET /targets|releases|environments|deployment-plans`、`GET /tasks/{id}/verifications`）、Part B（`reconcile_target_executor` 重启换代 `generation 1 -> 2` 与在途未收尾操作拒绝）、Part C（`GET /remote/v1/artifacts/...` HTTP `Range` 206/416、`.tar.part` 断点续传与本地 `dockerd` 镜像摘要直接复用）、Part D（非首次 `environment_revision=1` 归档超时受控收尾保留既有运行基线、`derive_service_order` 与 `derive_target_migration_revision`）、Part E（真实 PG 16.13 动态执行 `0001 -> 0002 -> 0003_add_demo_tag` 线性迁移与 `query` 后置校验）及 Part F（`ExternalGitSourceImporter` 真实本地 Git 仓库导入并通过 `validate_bare_metadata`）。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，92 modules，`dist/assets/index-BAwLA-Sg.css` 43.41 kB、`dist/assets/index-rZ59nX5b.js` 632.98 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）、`cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline` 及 `esbuild` + `react-dom/server` 针对全部 13 个新增/改造组件的 SSR 渲染冒烟（`DESKTOP_SSR_SMOKE_PASSED: 13 components`）全部通过。
- **未执行范围、既有观察项与阻塞。**
  - 本轮未连接外部真实独立 Linux 主机执行 SSH 远端 `remote-agent` 实机部署与反向隧道跨机联调；未在 `examples/standalone-project/frontend` 安装依赖构建（本任务未改动该目录）；未在 Windows 原生 Tauri 窗口开展人工点击验收。上述 WSL 真实 PostgreSQL 16.13、实机 L3 运行栈、Mock 传输、契约快照、编译与 SSR 冒烟结果不替代独立远端主机交付与原生桌面端人工验收。
  - 既有观察项（非本任务引入）：旧脚本 `scripts/p1/check_sync.py` 第 91～92 行访问 `/snapshot` 未携带 `X-CloudHelm-Api-Schema` 头，触发 `SafeHttpBoundary` 提前拦截导致该历史脚本报 `anonymous_snapshot_allowed`。
  - 当前无阻塞；全部改动保留在本地 `dev` 工作区等待用户审阅确认后提交推送。

## 2026-12-07：单 Agent 12 类功能与安全问题全面修复及真实 PostgreSQL 16.13 回归验证

- **起点与范围。** 接续本地 `dev` 工作区未提交的流式改造（`0025_p2_agent_run_stream` / `p1-hub-api-r7`，保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），依据只读缺陷审计对已完成的单 Agent 全链路全部 12 类问题（P0 阻断 4 项、P1 运行时/流式/桌面端断链 4 项、P2 安全/计费/工具/沙箱 3 项、P3 Desktop 专家与模型配置交互 1 项）实施系统修复与真实 PostgreSQL 16.13 + WSL + Windows 回归验证。保持 `BUSINESS_REVISION = "0025_p2_agent_run_stream"`、`API_SCHEMA_REVISION = "p1-hub-api-r7"` 及全部 `AGENTS.md §8` 业务与安全不变量不变，未新增任何 Python、npm 或 Cargo 依赖。
- **已完成（P0 阻断缺陷修复：#1～#4）。**
  - **#1 & #5 单 Run 取消权限、两阶段停止与历史/请求记录保留**（`database/permissions.py`、`database/migrations/versions/0025_p2_agent_run_stream.py`、`modules/agent_runtime/{tables,specialist_entry,admission,application,sdk}.py`、`packages/contracts/p2/task_agent.py`、`services/hub-worker/runtime.py`）：为 `cloudhelm_api` 补授最小列级 `UPDATE (state, version)`（`agent_sessions`）与 `UPDATE (state, result_json, cancel_requested_at, cancel_reason)`（`agent_runs`）；新增 `agent_runs.cancel_requested_at`/`cancel_reason` 持久取消意图列；`queued` Run 立即取消（HTTP 200）并尽力取消 DBOS workflow，`running` Run 仅写持久取消意图并返回 `cancel_requested`（HTTP 202），保持 `uq_agent_runs_active_session` 排他锁直至在途 Worker 通过 `_watch_cancellation` / `cancel_event` / `current_run` 物理中止当前流式请求并经 `_finish` 完整提交已完成工具历史与全部 `request_records`。
  - **#2 历史压缩原子配对保留与大体积参数/思考裁剪**（`modules/agent_runtime/compaction.py`、`modules/agent_runtime/application.py`、`modules/agent_runtime/task_queries.py`）：以 `_group_atomic_steps` 跨 `history`/`new_messages` 边界保持 `ToolCallPart` 与 `ToolReturnPart` 原子成组，杜绝孤立 `ToolReturnPart` 损毁 Session；在保留未返回 `pending` 工具调用参数原文的前提下，对已返回大体积 `ToolCallPart.args`、`ToolReturnPart.content` 与 `ThinkingPart`（含 `signature`/`provider_details`）分层裁剪至 256 KiB 硬上限内，并在检查点记录 `kept_previous_message_count` 修复压缩后时间线归属失真（#11）。
  - **#3 展示流按 UTF-8 JSON 字节切分**（`modules/agent_runtime/stream_store.py`）：改按 `payload_json::text` 实际 UTF-8 字节预算（`<= 4096B`）切分长中文/转义文本与紧凑化载荷，避免触发 `0025` 表 `CHECK` 约束导致帧静默丢失或 `seq` 跳号；新增 `handoff_started` 帧类型并同步表约束与契约。
  - **#4 中断工具恢复补齐 `build.request` 与 `verification.*`**（`modules/agent_runtime/{operations,workspace_builds,verification}.py`）：放宽 `load_interrupted_build_result_in_uow` 源 Run 状态至 `failed`/`interrupted`/`succeeded`（覆盖超时与取消）；新增 `load_interrupted_verification_result_in_uow` 覆盖 `verification.run_phase`（已记录 `phase_started` 意图但无 `phase_finished` 时保守返回 `verification_phase_outcome_unknown`，否则可安全重试）与 `verification.finalize`（按幂等键回查），并在真实 PostgreSQL 回归中同步修正 `event_log` 按 `(created_at, event_id)` 倒序查询（消除误用不存在的 `cursor` 列）。
- **已完成（P1 实时流、并发性能与桌面端同步修复：#6～#8）。**
  - **#6 Desktop 展开实时流稳定挂载与自动续接刷新**（`apps/desktop/src/AgentPanel.tsx`、`modules/agent_runtime/registration.py`）：将 `AgentPanel` 的 `scope` 依赖收敛至 `[generation, projectId, permissionRevision, taskId]`，避免普通同步快照刷新反复卸载 `<AgentRunLiveStream>` 并强拆 SSE；服务端 `enqueue_wait_continuation_in_uow` 同步追加 `task.agent_run_queued` 事件，桌面端事件监听据此及时刷新自动续接 Run（`agent-cont-*`）。
  - **#7 实时流工具动作名映射、`reasoning.summary` 与多轮/交接流式呈现**（`modules/agent_runtime/sdk.py`、`apps/desktop/src/components/AgentRunLiveStream.tsx`）：将 `named-*` 下划线工具名与 `dispatch_tool` 内层动作统一映射至点号业务动作名，恢复实时流中的 `operation_id` 跳转与构建预检码透出；`OpenAIResponsesModel` 在 `reasoning_effort != "none"` 时自动附带 `openai_reasoning_summary="auto"`；`reduceAgentStreamChunks` 为多轮请求插入轮次分隔并识别 `handoff_started` 状态。
  - **#8 消除 `GET /stream` 轮询元数据风暴与事件循环/取消协程问题**（`modules/agent_runtime/stream_store.py`、`modules/agent_runtime/sdk.py`）：移除 `read_run_stream_batch` 高频轮询中的全量 `assert_runtime_ready` 检查（与 `SyncApplication.poll` 一致）；将 `AgentRunStreamWriter` 数据库写入移至 `asyncio.to_thread` 并使用 Worker `control_engine` 避免阻塞事件循环及争用 `normal` 池；重写 `_ObservedSSEStream._finalize(strict=False)` 确保超时/取消时 `CancelledError` 不遗留游离任务。
- **已完成（P2 安全、计费、事务边界与沙箱细节修复：#9～#11）。**
  - **#9 模型连通性探针加固**（`packages/contracts/p2/model_configs.py`、`modules/agent_runtime/{sse_parser,model_config_probe,model_config_application}.py`）：在 `SSEUsageAccumulator` 显式识别 `response.failed`/`error`/`status=failed` 与 `event: error` 帧避免误判成功；对 `GET /models` 施加 1 MiB 流式读取上限（超限返回 `model_probe_response_too_large`）；永久拦截云元数据/链路本地/保留网段并对项目级探测默认禁止本机/内网地址（可由 `CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1` 显式开启）；统一 `store` 省略语义与 `sdk.py` 一致。
  - **#10 收窄敏感词脱敏与路径过滤误杀**（`modules/agent_runtime/source_context.py`）：区分真实密钥赋值与类型注解、标识符表达式、元字段后缀（`_tokens`/`_id` 等）及代码源码扩展名，确保 `password: str`、`tokens.py`、`password_reset.py`、`styles/tokens.css` 正常可读写且 Markdown 列表不误触发 YAML 块标量脱敏，同时继续严格拦截硬编码密钥、私钥块、URL 凭据、裸 Token 与 `.env`/密钥文件。
  - **#11 投影、事务锁、网关异常与沙箱修复**（`modules/agent_runtime/{task_summary,specialist_entry,work_item_capabilities,task_entry,task_files,workspace_edits,workspace_tools,workspace_builds,workspace_checks,workspace_environment,workspace_sandbox,compose_tools,review,verification}.py`、`modules/tool_gateway/gateway.py`、`packages/contracts/p2/workspace_sandbox.py`、`services/dev-runner/workspace_sandbox.py`、`services/hub-api/runtime.py`）：`task_summary._read_fees` 补齐 `known_billed_cost`/`effective_budget_cost` 与 `billing.py` 扣账口径一致；专家续接拦截 `max_duration_seconds`/`max_output_tokens`/`per_request_cost_upper_bound` 变更；`work_item_capabilities` 在事务外读取工作区实际 `cloudhelm.project.json`；将 `WorkspaceEditGateway` 的 `prepare_edit`/`stage_content` 移出 DB 行锁事务；`current_run` 失活抛出 `RunDisqualified` 透传 `ToolGateway` 立即终止轮次；沙箱新增容器内进程组超时强杀（`_TIMED_EXEC_SCRIPT`）、`workspace.http_probe` 重算 `evidence_digest` 并清空重复 `stdout`、`mypy` 改用 `-B -E -s`、`python_unittest` 嵌套目录走 `discover`、`SandboxExec` 收紧 `node` 参数与 `python -c` 校验。
- **已完成（P3 Desktop 专家链路与模型配置体验补齐：#12）。**
  - `apps/desktop/src/{AgentPanel.tsx,agent-contract.generated.ts,lib/status.ts}`、`apps/desktop/src/components/{AgentSpecialistAndRework,ModelConfigModal}.tsx`、`packages/contracts/p1/hub-openapi.json`、`docs/development/p2-runtime.md`：刷新 OpenAPI 快照（`p1-hub-api-r7`，99 paths / 104 ops / 229 schemas）与前端契约；专家面板支持选择已有 Reviewer/Verifier Session 续接、填写完整 `VerificationSetup`（`phase`/`base_url`/`setup_evidence_ref` 含环回与 sha256 校验）以及币种和最大输出上限前置校验；`ModelConfigModal` 缓存 `stagedSecret` 避免 `upsert` 失败丢失已建密钥并产生孤立密钥行，留空 Key 点击测试时给出清晰前置提示；同步错误码说明与开发文档。
- **代码规模评估。** 后端核心模块如 `workspace_edits.py`（106 行）、`source_context.py`（248 行）、`sse_parser.py`（253 行）、`verification.py`（328 行）、`model_config_probe.py`（336 行）、`services/dev-runner/workspace_sandbox.py`（347 行）、`stream_store.py`（357 行）、`compaction.py`（389 行）均控制在 400 行评估线内；`specialist_entry.py`（467 行）、`sdk.py`（530 行）、`application.py`（545 行）与前端 `ModelConfigModal.tsx`（656 行）、`AgentPanel.tsx`（718 行）、`AgentSpecialistAndRework.tsx`（787 行）超出 400 行评估线，后续迭代可优先将专家面板中的 Verifier 准备表单与返工面板拆为独立子组件；`AgentRunLiveStream.tsx`（357 行）保持在评估线内。
- **自动验证（UTC `2026-12-07T08:50Z～09:15Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13 / Docker 29.1.3 / 真实 PostgreSQL 16.13）**：
    - 全仓 CI 等价检查全部通过：479 份 Python 源码 UTF-8/AST 语法与参照 OpenAPI 一致性、仓库结构与 `.thesis-work` 忽略、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（`p1-hub-api-r7`，Hub 99 paths / 104 ops / 229 schemas、Remote 8 paths、Runner 10 paths 全部 `snapshot_match: true`）、`scripts.p1.check_workspace_git`（22 cases）、`scripts.p1.check_artifact_content`、`uv lock --check --offline --directory examples/standalone-project/backend`、`git diff --check` 及 `scripts.p1.check_database`（真实 PostgreSQL 16.13、`0025_p2_agent_run_stream`、73 张业务表、`api`/`worker` 11/11 拒绝、DBOS 3.2.0、完整清理）。
    - 专项自动化回归（Part 1：`T2`/`T5`/`T6`/`T7`；Part 2：`T8` + 真实 PostgreSQL 16.13 端到端用例 `PG_PERMS_OK`/`PG_FEES_OK`/`PG_CAPABILITIES_DESCRIPTOR_OK`/`PG_SPECIALIST_POLICY_OK`/`PG_CANCEL_AND_FINISH_OK`/`PG_INTERRUPTED_RECOVERY_OK`/`T_REAL_PG_OK`）全部通过（`ALL_PART1_PASSED`、`ALL_BACKEND_AND_REAL_PG_PASSED`），覆盖 `cloudhelm_api` 最小列权限与 `42501` 拒绝、两阶段取消与活动锁/历史/请求记录保留、原子压缩与时间线归属、中断 `build.request`/`verification.*` 恢复、长中文 UTF-8 字节切分落库 `0025`（3 帧连续 `seq=1..3`、零 `assert_runtime_ready` 查询）、`sdk` 流式映射/`reasoning.summary`/零游离取消任务、探针 SSRF/SSE 错误/1 MiB 上限、敏感词零误杀、沙箱进程组超时强杀及 `http_probe` 摘要重算。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，85 modules，`dist/assets/index-BAwLA-Sg.css` 43.41 kB、`dist/assets/index-BLQiKgEa.js` 570.96 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）、`cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline` 及 `esbuild` + `react-dom/server` 针对 `reduceAgentStreamChunks`、`AgentRunLiveStream`、`AgentPanel`、`AgentSpecialistAndRework`、`ModelConfigModal` 的纯逻辑与 SSR 冒烟全部通过（`ALL_DESKTOP_SSR_FIX_CHECKS_PASSED`）。
- **未执行范围与阻塞。** 本轮未向外部真实模型端点发起在线 SSE 推理，未在运行中的 Docker 开发沙箱容器内执行真实 `docker exec` 联调，也未在 Windows 原生 Tauri 窗口开展人工交互验收；上述真实 PostgreSQL 16.13 自动化回归、Mock 异步流断言、契约快照、编译与 SSR 冒烟结论不替代实机模型/容器端到端与原生桌面端人工验收。当前无阻塞；改动保留在本地 `dev` 工作区待用户确认后提交推送。

## 2026-12-07：单 Agent 全链路流式改造（上游严格 SSE 流式 + 下游 `0025` 展示流与 Desktop 实时渲染，升 `p1-hub-api-r7`）

- **起点与范围。** 接续 `dev / 0c92de9`（保留未跟踪用户文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），按用户要求将单 Agent 上游模型调用、模型推理探针及下游 Desktop 观察链路全部由同步改为流式（不保留非流式回退兼容）：升级 Hub/Desktop 配对协议至 `p1-hub-api-r7`，新增业务迁移 `0025_p2_agent_run_stream`（`cloudhelm.agent_run_stream_chunks`）与有限展示 SSE 协议 `p2-agent-stream-r1`，严格遵守 D01 §263（流中断半截输出不进入已提交历史）、D02 §12.2（展示流不驱动业务状态）与 D05 §6（短期展示通道独立于业务事件游标）。未新增任何 Python、npm 或 Cargo 依赖。
- **已完成（共享 SSE 解析与上游严格流式模型调用/探测）。**
  - `modules/agent_runtime/sse_parser.py`（新增，214 行）：实现基于增量 UTF-8 解码与单帧 2 MiB 上限的 `SSEUsageAccumulator`，无全量正文缓冲地实时提取 OpenAI Responses SSE（`response.created`/`completed`/`incomplete`/`failed`）与 Chat Completions SSE（`chat.completion.chunk` + `usage` + `[DONE]`）的 `provider_response_id`、`provider_request_id`、`response_model`、`service_tier` 与 `usage`，并标记终帧 `saw_terminal`。
  - `modules/agent_runtime/sdk.py`（426 行）：`_AdmittedTransport` 改为强制要求 `stream=true` 且响应为 `text/event-stream`（拒绝非流式 200 响应、后台模式、缓存期限与非函数托管工具）；使用 `_ObservedSSEStream` 零缓冲逐块透传 SSE，在终帧或 EOF 前严格落账 `record_response`（中途异常关闭则尽力记录部分观测并保留保守 `unknown` 预留）；`run_turn` 通过 PydanticAI `event_stream_handler` 驱动双协议真流式并输出脱敏流式事件（绝不泄露原始工具参数或大对象结果）；新增 `_committed_messages` 过滤所有 `state != "complete"` 的中断半截 `ModelResponse`，防止半截消息或残缺工具调用进入已提交历史。
  - `modules/agent_runtime/model_config_probe.py`（231 行）：在线推理探测改为强制 `stream=true`（Chat Completions 附带 `stream_options.include_usage=true`），经 `client.stream("POST", ...)` 与 `SSEUsageAccumulator` 校验真实 SSE 响应并回传 `resolved_model` 与 `observed_service_tier`；对非流式 200 端点返回 `model_probe_streaming_unsupported`。
- **已完成（`0025` 短期有界展示流通道与 Hub API 有限 SSE 路由）。**
  - `database/migrations/versions/0025_p2_agent_run_stream.py`、`database/tables.py`、`database/permissions.py`、`modules/agent_runtime/tables.py`、`packages/contracts/p2/task_agent.py`、`services/hub-api/contracts.py`：推进 `BUSINESS_REVISION = "0025_p2_agent_run_stream"`、`API_SCHEMA_REVISION = "p1-hub-api-r7"`；新增受控表 `cloudhelm.agent_run_stream_chunks`（每轮上限 512 帧、单帧 `payload_json <= 4096` 字节；仅授予 `cloudhelm_worker` `INSERT`，`cloudhelm_api` 只读）；定义 `AgentRunStreamChunk` 与 `AgentRunStreamStatus` 契约。
  - `modules/agent_runtime/stream_store.py`（新增，307 行）、`modules/agent_runtime/application.py`（453 行）、`modules/agent_runtime/task_entry.py`、`services/hub-api/routes_agent.py`（187 行）：`AgentRunStreamWriter` 对连续思考/文本增量做 150ms/240 字合并与凭据/令牌脱敏（超 512 帧写 `truncated` 截断标记，写失败不中断权威 Run）；在每次模型请求准入后即时写入 `request_started` 帧；Hub API 开放 `GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=0`，采用与 `/events` 一致的 25 秒有限 SSE 窗口、每 250ms 在控制池短事务重新核验当前 `resource.read` + `operation.query` 权限（不跨等待持锁或持连接）、终态排干后发送 `done`，权限撤销即时发送 `access_revoked` 并关闭。
- **已完成（OpenAPI 快照、Desktop Rust 流式桥接、实时 UI 与文档同步）。**
  - 刷新 `packages/contracts/p1/hub-openapi.json`（`p1-hub-api-r7`，99 paths / 104 ops / 229 schemas）；核对 `apps/desktop/src/agent-contract.generated.ts` 一致。
  - `apps/desktop/src-tauri/src/{security,bridge,stream,main}.rs`：升级 `API_SCHEMA = "p1-hub-api-r7"`；在 `HubState` 增加独立 `agent_stream` 句柄与 `hub_subscribe_agent_run` / `hub_unsubscribe_agent_run` 原生命令（独立于项目同步流，切项目/断线/收起时立即终止），优化 `consume` 区分终态帧关闭与有限窗口 `end`。
  - 新增 `apps/desktop/src/components/AgentRunLiveStream.tsx`（337 行）并更新 `apps/desktop/src/{AgentPanel.tsx,types.ts,useHub.ts,ConnectionPanel.tsx,lib/status.ts,components/GlobalBanners.tsx,components/ModelConfigModal.tsx,styles/panels.css}`：展开 Run 行时实时展示流式请求元数据、可折叠思考摘要、带实时光标的输出增量及工具调用步骤（含可跳转 `operation_id`），明示仅用于实时观察、结束时自动刷新权威摘要与明细，并同步消除页面旧协议号残留；同步更新 `apps/desktop/README.md`、`packages/contracts/p1/README.md` 与 `docs/development/{p1-hub,p2-runtime,p1-desktop}.md`。
- **代码规模评估。** 新增模块均控制在评估线或接近评估线（`sse_parser.py` 214 行、`stream_store.py` 307 行、`AgentRunLiveStream.tsx` 337 行）；`sdk.py`（426 行）、`application.py`（453 行）与 `AgentPanel.tsx`（656 行）略超 400 行评估线但职责边界清晰（已将 SSE 解析、展示流存储与实时流 UI 独立拆分）。
- **自动验证（UTC `2026-12-06T17:38Z～20:02Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：全仓 Python UTF-8/AST 语法与参照 OpenAPI 一致性、`uv lock --check --directory examples/standalone-project/backend`、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（`p1-hub-api-r7`，Hub 99 paths / 104 ops / 229 schemas、Remote 8 paths、Runner 10 paths 均 `snapshot_match: true`）、`scripts.p1.check_workspace_git`（22 cases）、`scripts.p1.check_artifact_content`、仓库结构与 `.thesis-work` 忽略检查及 `git diff --check` 全部通过；7 组流式专项测试（`T1` 跨块 UTF-8/CRLF SSE 解析、`T2` 门控异步流证明首块增量送达严格早于上游第二块生成及双协议实时计费落账与敏感数据零泄露、`T3` 严格拒绝非 SSE 200 响应且中途断流剔除 `state='interrupted'` 半截响应并尽力记录部分观测、`T4` 双协议流式探测与非流式拒绝、`T5` `0025` 元数据/迁移链与密钥脱敏、`T6` FastAPI 全栈中间件下 `GET /stream` SSE 帧序列/旧协议拒绝/权限撤销 `access_revoked`、`T7` `AgentRunStreamWriter` 合并/脱敏/512 帧截断上限）全部通过（`ALL_STREAMING_CHECKS_PASSED`）。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，85 modules，`dist/assets/index-BAwLA-Sg.css` 43.41 kB、`dist/assets/index-DCNLl2FK.js` 559.44 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）、`cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline` 及 `esbuild` + `react-dom/server` 针对 `AgentRunLiveStream` 与 `reduceAgentStreamChunks` 的 SSR 渲染冒烟与纯逻辑测试全部通过（`ALL_DESKTOP_STREAM_CHECKS_PASSED`）。
- **未执行范围与阻塞。** 本轮未连接运行中的 PostgreSQL 实例执行真实 `0025_p2_agent_run_stream` 迁移与 `scripts.p1.check_database`、未向外部真实模型端点发起在线 SSE 推理，也未在 Windows 原生 Tauri 窗口进行实机人工交互验收；以上离线专项测试、Mock 异步流断言、契约快照、编译与 SSR 冒烟结论不替代实机联调与原生桌面端人工验收。当前无阻塞；代码保留在本地 `dev` 工作区待用户确认后提交推送。

## 2026-12-07：单 Agent 推理强度与服务档位全链路补齐（升 `p1-hub-api-r6` / `p2-model-config-r2`，移除旧兼容）

- **起点与范围。** 接续工作树既有未提交 `dev` 改动（保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），针对单 Agent 缺少推理强度（`reasoning_effort`）与服务档位（`service_tier`）两项缺口完成全链路补齐，并按用户要求彻底移除模型/推理/档位路径上的全部旧兼容代码：升级 Hub/Desktop 配对协议至 `p1-hub-api-r6`、模型目录契约至 `p2-model-config-r2`，移除旧环境变量回退（`provider.py`、`environment_fallback`、`key_file`、`default-responses` 及双轨计费路径）、移除旧 `expected_service_tier` 字段并统一收口至 `service_tier_multipliers`、移除 `RunPolicy` 条件隐藏摘要兼容与 `task_summary.py` 旧 Session 回填兼容，统一字段名为 `service_tier`。保持业务迁移 `0024_p2_model_configs`（表结构不变）、DBOS 工作流应用版本与全部 `AGENTS.md §8` 安全/计费不变量不变。
- **已完成（契约、三级解析、出站执行与推理探针）。**
  - `services/hub-api/contracts.py`、`apps/desktop/src-tauri/src/security.rs`、`packages/contracts/p2/{model_configs,runtime,task_agent}.py`：将 `API_SCHEMA_REVISION` 与 Rust `API_SCHEMA` 同步升级至 `p1-hub-api-r6`，`MODEL_CONFIG_SCHEMA_REVISION` 升级至 `p2-model-config-r2`；`ReasoningEffort` 扩展至 OpenAI SDK 3.29.0 完整 7 档（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）；`ModelRequestOptions` 统一采用 `reasoning_effort` 与 `service_tier`；`CustomModelSpec` 新增单模型默认 `default_reasoning_effort` 与 `default_service_tier`；`CustomModelPricing` 删除 `expected_service_tier`，以 `service_tier_multipliers` 作为唯一服务档位定价表；`AuthMode`、`ModelConfigView`、`EffectiveModelSelection` 与 `ModelConfigCatalogView` 移除 `key_file`/`source`/`fallback_config`/`environment_fallback`；为 `StartTaskAgentRequest`、`StartReviewAgentRequest`、`StartVerificationAgentRequest` 与 `RunPolicy` 新增显式一等字段 `reasoning_effort`、`service_tier`；`TaskAgentPolicySummary` 的 `api_protocol`/`pricing_basis`/`pricing_currency`/`reasoning_effort`/`service_tier` 与 `TaskAgentRequestSummary.service_tier` 改为无旧兼容默认值的显式必填字段；`ModelConfigTestResult` 新增 `observed_service_tier`。
  - `modules/agent_runtime/{model_config_store,model_config_presets,model_config_application,task_entry,specialist_entry,registration,application,sdk,model_config_probe}.py`、`services/hub-api/runtime.py`、`services/hub-worker/runtime.py`：删除旧 `modules/agent_runtime/provider.py` 与全部环境变量回退链路，所有模型配置统一来自数据库（项目级优先于全局，无已启用配置时拒绝 `agent_model_configuration_not_configured`）；实现单一权威的三级解析 `resolve_effective_run_options` / `effective_request_options`（**单 Agent 启动显式指定 > 单模型默认 > Provider 配置默认**，支持显式 `none` 覆盖配置默认值）并不可变固定于 `RunPolicy`；同一 Session 续接拒绝变更 `reasoning_effort`/`service_tier`（`agent_epoch_policy_change_requires_new_session`），等待自动续接沿用原策略；`sdk.py` 移除 `options is None` 硬编码默认分支，按 `request_options` 如实发送双协议载荷；官方预设 `gpt-6-luna` 内置 `{"standard": "1"}`、`gpt-6.2-sol` 内置 `{"standard": "1", "ultrafast": "3"}`；`model_config_probe.py` 推理探测透传 `reasoning_effort`/`service_tier`/`temperature`/`store` 并返回实测 `observed_service_tier`。
- **已完成（档位感知预留计费与查询投影）。**
  - `modules/agent_runtime/{billing,admission,task_summary,task_run_detail}.py`：`billing.py` 移除旧官方表 fallback 双轨计费代码与 `expected_service_tier` 双分支，统一由 `minimum_reservation(model_spec, ...)` 与 `_calculate_custom(...)` 基于 `service_tier_multipliers` 执行保守预留与精确十进制计费（空表按 1×；非空表仅表内档位自动计费，显式 `auto` 按表内最高倍率保守预留，未收录档位交由 `per_request_cost_upper_bound` 占账且计算费用保持 `unknown`）；`task_summary.py` 直接权威投影 `RunPolicy` 中的 `reasoning_effort` 与 `service_tier`（无旧 Session 回查兜底）；`task_run_detail.py` 投影每笔请求实际观察到的 `service_tier`。
- **已完成（OpenAPI/TS 契约刷新与 Desktop 全套交互）。**
  - 刷新 `packages/contracts/p1/hub-openapi.json`（`p1-hub-api-r6`，98 paths / 103 ops / 229 schemas）与 `apps/desktop/src/agent-contract.generated.ts`。
  - 新增共享纯逻辑与受控组件 `apps/desktop/src/lib/modelOptions.ts`（103 行）与 `apps/desktop/src/components/ServiceTierField.tsx`（105 行）；更新 `apps/desktop/src/{AgentSessionModal,AgentPanel,AgentFacts,ModelConfigPanel,types,lib/status}.ts(x)` 与 `apps/desktop/src/components/{AgentSpecialistAndRework,ModelConfigModal,ModelItemEditor}.tsx`：移除全部 `fallback_config`/`environment_fallback`/`key_file`/`expected_service_tier` 旧分支与界面；在开发/审查/验证单 Agent 启动入口提供推理强度（7 档）与服务档位（标准下拉 + 自定义）选择器、实时倍率/未定价/协议兼容性提示与无配置引导；在 Session 策略标签与 Run 模型请求明细表展示生效推理强度、服务档位与实测响应档位；同步更新 `docs/development/{p2-runtime,p1-desktop}.md`。
- **代码规模评估。** 清除旧兼容后后端核心模块明显收敛：`provider.py` 已删除（-91 行）、`model_config_presets.py` 降至 56 行、`billing.py` 降至 319 行、`sdk.py` 303 行、`task_summary.py` 191 行、`model_config_store.py` 409 行、`model_config_application.py` 422 行、`model_configs.py` 395 行；前端新增共享工具/选择器组件 `modelOptions.ts`（103 行）与 `ServiceTierField.tsx`（105 行），`ModelConfigPanel.tsx` 降至 356 行，`AgentSessionModal.tsx`（466 行）、`ModelItemEditor.tsx`（489 行）、`AgentSpecialistAndRework.tsx`（551 行）、`ModelConfigModal.tsx`（611 行）、`AgentPanel.tsx`（632 行）高于 400 行评估线但职责边界清晰；未新增任何 Python、npm 或 Cargo 依赖。
- **自动验证（UTC `2026-12-06T16:42Z～16:45Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：全仓 465 份 Python 源码 UTF-8 与 AST 语法检查通过；隔离专项测试（覆盖 `p2-model-config-r2` 严格拒绝旧字段 `openai_service_tier`/`expected_service_tier`、7 档 `ReasoningEffort` 与多 `ServiceTier`、`RunPolicy` 显式序列化、三级优先级与显式 `none` 覆盖、官方预设与自定义档位倍率预留及 G01 r3 精确金额 `0.261246 USD` 复算、`httpx.MockTransport` 驱动 `sdk.run_turn` 在 Responses 与 Chat Completions 双协议下的真实出站 JSON 载荷与无字段污染断言，以及 `model_config_probe` 透传与 `observed_service_tier` 回显）全部通过；`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（`p1-hub-api-r6`，Hub 98 paths / 103 ops / 229 schemas、Remote 8 paths、Runner 10 paths 全部 `snapshot_match: true`）、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content` 与 `git diff --check` 全部通过。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，84 modules，`dist/assets/index-DFvOReWf.js` 551.81 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）、`cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline` 及 `esbuild` + `react-dom/server` 针对核心组件的 SSR 渲染冒烟与纯逻辑测试全部通过。
- **未执行范围与阻塞。** 本轮未连接运行中的 PostgreSQL 实例、外部真实模型端点或 Windows 原生 Tauri 窗口执行端到端实机调用验收；离线单测、Mock 传输载荷断言、契约快照校验、编译与 SSR 冒烟结论不替代真实外部端点与原生桌面端人工交互验收。当前无阻塞。

## 2026-12-07：单 Agent 实机全栈开发端到端验证与 5 处运行缺陷定向修复

- **起点与范围。** 接续工作树既有未提交 `dev` 改动（保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），在 WSL `Ubuntu-24.04` 搭建全新独立隔离安装 `sa-verify`（不改动既有 `a00a`/`g01` 安装及共享宿主资源账本结构），使用真实外部模型端点驱动单 Agent（`named-r3`）端到端开发一个简单全栈功能（「轻量便签与标签统计看板」），完整串联数据库初始化、加密模型配置与双协议连通测试、项目授权与源码导入、单 Agent 开发与隔离容器自测、物理候选冻结、离线三角色 BuildKit 构建、OCI 产物实机运行测试、固定候选与原生只读专家审查（`named-review-r1`），并对实机暴露的 5 处真实缺陷执行最小化定向修复与回归验证。
- **已完成（实机全链路验证，UTC `2026-12-06T15:10Z～16:09Z`）。**
  - **数据库与全新隔离栈**：`scripts.p1.check_database` 实机通过（PostgreSQL `16.13`、`0024_p2_model_configs`、72 张业务表、`api`/`worker` 11/11 权限拒绝、DBOS `3.2.0`）。在 `/home/cloudhelm/.local/state/cloudhelm/sa-verify` 完成受控初始化（`installation_id=5f72c97d23a24d998e500cbf7af21f46`、`cloudhelm-hub/0.7.0`、`p1-hub-api-r5`、独立加密主密钥 `0600`、端口 `127.0.0.1:55841` 与 `127.0.0.1:19380`，复用受管卷 `dev-storage-27700e1c7dbc41f8a19e99d1415377df` 与宿主执行器注册 `runner_count=4`）。
  - **加密自定义模型与双协议连通测试**：`POST /api/model-configs/test`（`verify_inference=true`）对兼容端点 `openai_responses`（`4513ms`）与 `openai_chat_completions`（`3219ms`）均返回 `model_probe_inference_ok`；通过专用写密钥路由入库 `secret_version_id=model-secret-61b41be3f12b4c65b3f60d488490f243` 并创建全局默认配置 `sa-verify-primary`（`gpt-6.2-sol`，项目生效解析 `global_explicit_default`）。
  - **单 Agent 全栈开发与容器内全套自测**：在 `sa-notes-demo` 受控导入参照脚手架（基线 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`）并启动任务 `e4fd8646a0b7457d85233e4c81326f5d`（预算 `5 USD`）。单 Agent（`agent-session-86cbc0725a574f758cf7da289f55d068`，`named-r3` 27 工具，自动解析全局默认 `sa-verify-primary / gpt-6.2-sol`）自主完成工作区物化、8 路并发只读批调用、10 份代码/配置/测试/前端文件落盘（含 `create_parents=true` 创建 `backend/tests/test_analytics.py`，工作区 rev/gen 14，manifest `sha256:04ab4b01e9c51970b73cdcee079f2c94de3bf6096ad7847f16822a6ca5e7e13e`）、隔离容器 `dev-env-cb7d89231cb54b82ae779a9b64ddf144` DBOS 可靠等待自动续接、中断工具泛化恢复及依据字段级诊断自主修正 `cloudhelm.project.json`；在容器内依次通过 `workspace_check`（`backend.syntax` + `backend.http`）、`workspace_run_lint`（`backend.syntax`）、`workspace_run_test`（`backend.unittest`，5/5 通过）、`workspace_http_probe`（实测 `GET /api/stats` 与带 `q`/`tag` 筛选的 `GET /api/notes` 返回 200）及 `sandbox_exec`（校验 `backend/openapi.json == app.openapi()`）。经用户授权由代理代为下发人类决策推进后，冻结物理候选 `candidate-d27db78f6a4049e68d34411e2094071e`（commit `4e6621436ff6be8bac167419d49d8813aa45dd6b`）。
  - **离线三角色构建与 OCI 产物实机运行验证**：释放遗留开发环境单槽重任务资源组后，对上述候选提交三角色离线 BuildKit 构建 `build-operation-b4a76f731e36413d8ad59df69fc468f2` 一次成功（`state=succeeded`、`content_verified=true`、`closure=ended_reconciled`、`exit_code=0`），产出 `linux/amd64` 归档 `backend`（`oci-8cca148d...`）、`frontend`（`oci-baee8580...`，离线通过 `npm ci + tsc --noEmit + vite build`）与 `postgres`（`oci-583c7eca...`）。在隔离临时 Docker 网络加载并拉起三容器，执行 `alembic upgrade head` 后经前端 Nginx 入口实测首页标题与 Vite 打包资源（200）、`/health`、`/ready`、空库与增删便签后的 `/api/stats` 聚合、字面 `%` 搜索、大小写与 `#` 标签筛选及组合筛选全部通过，并随即清理全部临时容器、网络及本次新加载镜像。
  - **固定候选与原生只读专家审查**：受控登记验证环境引用后经 `POST /api/tasks/{id}/candidates` 固定为 `fixed-candidate-f20918a36abb4cfc9f1b052d0a4d9bc7`（3 条 `EvidenceApplicability` 全部 `valid`）；经 `POST /api/tasks/{id}/review-runs` 启动只读专家 Reviewer Agent（`agent-reviewer-b063a067e03443e68151dfca1e57142c`，`named-review-r1`，6 次模型请求），通读全量 10 个变更文件与构建事实，提出 2 条关于前端表单提交解耦与搜索防抖/取消的真实 `advisory` 建议，严守边界指出构建成功不等于运行/独立验收并返回 `agent_review_continue_required`；`GET /api/tasks/{id}/rework` 正常返回。全程累计费用 `0.8849848 USD`，未知请求 `0`。
- **已完成（实机验证暴露的 5 处定向修复与前端提示同步）。**
  - `packages/contracts/p1/project_descriptor.py`：新增脱敏字段级诊断函数 `diagnose_project_descriptor_bytes`（不回显原始输入、最多 8 条）与 `PROJECT_DESCRIPTOR_SCHEMA_HINT`。
  - `modules/agent_runtime/compose_tools.py`：捕获 `parse_project_descriptor_bytes` 抛出的 `ValueError`，返回携带 `diagnostics` 与 `schema_hint` 的结构化拒绝 `workspace_project_descriptor_invalid`，避免非法 `cloudhelm.project.json` 以未捕获异常中断整轮 Run。
  - `services/dev-runner/workspace_sandbox.py`：将 `workspace_run_test`（`pytest`/`python_unittest`）与 `sandbox_exec`（`python`/`python3`/`pytest`/`ruff`/`mypy`/`alembic`）的 Python 标志由 `-B -I` 改为 `-B -E -s`，修复 `-I` 隐含 `-P` 剥离当前工作目录导致无法导入 `app.*` 模块的问题（内置安全脚本 `python_syntax` 与 `_HTTP_PROBE_SCRIPT` 保持 `-I`）。
  - `services/dev-runner/backend_build_service.py`：`_verify_image` 改为按 `source.receipt["files"]` 动态收集 `app/**`、`migrations/**` 与基础控制文件进行 OCI 镜像内容哈希核验，支持 `ProjectDescriptor` 下新增或调整后端 `app/*.py` 模块。
  - `modules/agent_runtime/workspace_builds.py`、`modules/agent_runtime/context.py`、`apps/desktop/src/lib/status.ts`：在 `WorkspaceBuildGateway.submit` 受理 `build.request` 前检查同工作区是否存在未 `disposed` 的开发环境并同步拒绝 `workspace_development_environment_must_be_disposed_before_build`（避免仅 `suspend` 占用共享宿主单槽 `heavy_slots=1` 导致后续构建进入 DBOS `ERROR` 并阻塞等待）；同步更新 `NAMED_FULL_INSTRUCTIONS` 与桌面端错误码中文说明。
- **自动与回归验证（UTC `2026-12-06T16:02Z～16:09Z`）。**
  - **WSL**：针对上述 5 处修复的定向回归校验（5/5 PASS）、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（`p1-hub-api-r5`，Hub 98 paths / 103 ops / 229 schemas、Remote 8 paths、Runner 10 paths 全部 `snapshot_match: true`）、`scripts.p1.check_workspace_git`（22 cases）、`scripts.p1.check_artifact_content` 及 `git diff --check` 全部通过；临时 `sa-verify` 进程与 PostgreSQL 容器已优雅停止，受管卷 `dev-storage-27700e1c7dbc41f8a19e99d1415377df` 已干净卸载（`loop_detached=true`，`backing_file_retained=true`），全部脱敏证据归档在 `.thesis-work/sa-verify/`（已忽略不入库）。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，82 modules，`dist/assets/index-CzyYRBIs.js` 541.29 kB）全部通过。
- **未执行范围、边界说明与阻塞。** 本次实机验证未执行独立正式验收（Verifier Agent / 独立验收资产）、合并队列合入、人工测试（`HumanTestSession`）与 Task 最终完成；流程中的人类决策节点经用户明确授权由代理代为下发，不冒充所有者亲测或正式人工验收结论；未执行 Windows 原生 Tauri 窗口交互实测。当前无阻塞；下一步可审查并提交当前 `dev` 分支改动，或继续补齐独立正式验收、合并队列及 Desktop 原生窗口实测。

## 2026-12-06：单 Agent 全链路能力补齐（三批：准入/人机闭环、工具/并发/恢复/压缩、专家接口与 Desktop 完整交互）

- **起点与范围。** 接续工作树既有未提交 `dev` 改动（保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），系统完成对单 Agent 能力的全部三批 12 项短板补齐：修复 `RuntimeAdmission` 沙箱工具准入遗漏与事务边界、打通人类↔Agent 双向交互闭环、增强工作区工具与只读并发调用、泛化中断恢复与确定性历史压缩/Epoch 递进、开放专家角色（Reviewer/Verifier）/返工/单 Run 取消/模型连通性测试 HTTP 路由、接入 `ProjectDescriptor` 构建预检与 Compose 源编译链，并补全 Desktop 原生白名单与全套交互界面。保持 `API_SCHEMA_REVISION = "p1-hub-api-r5"`、`0024_p2_model_configs`（无新增迁移）、历史 `dispatch-r1`/`named-r1`/`named-r2`、`cloudhelm.p1.compose-r1` 与全部 `AGENTS.md §8` 业务与安全不变量不变。
- **已完成（第一批：阻断级修复、事务隔离与人机双向闭环）。**
  - `modules/agent_runtime/admission.py`：在 `RuntimeAdmission.tool` 白名单补齐 `WORKSPACE_SANDBOX_SCHEMAS` 与 `WORKSPACE_INSPECT_SCHEMAS`，修复 `named-r3` 新增沙箱与 Compose 预检工具运行时必然被拒的阻断缺陷。
  - `modules/agent_runtime/{workspace_tools,compose_tools}.py`：将工作区代码读取与 Compose/依赖预检的磁盘 I/O 移出数据库 `UnitOfWork`，改为「短 UoW 取 spec → 事务外读磁盘 → 短 UoW 复核 `current_run` 与 spec」。
  - `services/dev-runner/workspace_sandbox.py`、`packages/contracts/p1/project_descriptor.py`：为只读容器挂载的 `pytest` 自动注入 `-p no:cacheprovider -o cache_dir=/tmp/.pytest_cache`，为默认 `REFERENCE_NOTES_DESCRIPTOR` 补充零依赖 `backend.unittest` 套件，并在容器缺命令或缺失 Python 模块时输出 `diagnostic_hint`。
  - `packages/contracts/p2/{runtime,task_agent}.py`、`modules/agent_runtime/{task_entry,context,registration,task_run_detail,task_summary}.py`：为 `StartTaskAgentRequest`/`ContextPackage` 新增可选 `human_message`（作为数据字段 `human_guidance` 注入上下文并在等待续接时清空），为 `TaskAgentRunDetail` 新增结构化 `handoff`（含摘要、下一步、候选/报告引用与审查 findings/uncovered）、为 `TaskAgentRunSummary` 新增 `handoff_summary` 预览，并补齐 `"passed": "check_passed"` 摘要映射。
- **已完成（第二批：工作区工具升级、只读并发调用、泛化中断恢复与确定性历史压缩）。**
  - `packages/contracts/p1/{workspace_git,workspace_requests}.py`、`modules/workspaces/{operations,workspace_views,file_journal,file_operations}.py`：为文件写入新增可选 `create_parents: bool = False`（默认不序列化以 100% 保持历史请求摘要兼容），增加祖先路径冲突检测、`file_state(..., missing_parent_ok=...)` 与 `file_parent(..., create=...)`。
  - `packages/contracts/p2/{workspace_tools,workspace_edits,tool_protocol}.py`、`modules/agent_runtime/{code_reading,code_editing,workspace_edits}.py`、`services/hub-worker/engineering_runtime.py`：新增 `workspace.status` 工具（复用 `WorkspaceFileService.status` 并按 `secret_context_path` 过滤敏感路径，`named-r3` 增至 27 工具）；增强 `workspace.search` 支持 `case_sensitive`、`glob` 与受限 `regex`（契约层内置 ReDoS 嵌套量词拦截）；单文件读/补丁上限升至 256 KiB、创建上限升至 128 KiB；`workspace.create_file` 透传 `create_parents`。
  - `packages/contracts/p2/model_configs.py`、`modules/agent_runtime/sdk.py`、`modules/tool_gateway/gateway.py`：新增 `reasoning_effort` 与 `temperature` 模型请求选项；对非 `dispatch-r1`（`named-*`）协议开启 `parallel_tool_calls=True`，网关仍强约束 `sequential=True`、纯只读批次 ≤ 8 及写/提交/等待必须独立成批。
  - `modules/agent_runtime/compaction.py`（新增）、`modules/agent_runtime/{application,registration,task_queries}.py`：实现确定性、引用保留的历史压缩（软阈值 196 KiB / 硬上限 256 KiB，零额外模型调用）与自动 Epoch 递进（`epoch_family`/`next_epoch_id`），并让时间线查询兼容以 `cloudhelm_history_compaction_v1` 开头的压缩历史。
  - `modules/agent_runtime/operations.py`、`modules/agent_runtime/application.py`：将中断工具恢复泛化至 `load_interrupted_tool_results_in_uow`，统一覆盖 `build.request`、全部受控写命令幂等前缀回查、只读/检查工具及未登记的 `await_operation`。
- **已完成（第三批：专家角色与返工 HTTP 入口、单 Run 取消、模型连通性探针、工程描述符接线与 Desktop 全套 UI）。**
  - `modules/agent_runtime/{specialist_entry,model_config_probe}.py`（新增）、`modules/agent_runtime/{model_config_application,task_entry,verification,review,context}.py`、`services/hub-api/{runtime,routes_agent,routes_models}.py`、`packages/contracts/p2/{task_agent,rework,model_configs,tool_protocol}.py`：新增原生专家工具协议 `named-review-r1`（5 工具）与 `named-verify-r1`（6 工具），挂载 `ReworkApplication`，开放 8 条新 HTTP 路由：`POST /api/tasks/{id}/agent-runs/{run_id}/cancel`、`POST /api/tasks/{id}/{review-runs,verification-runs}`、`GET /api/tasks/{id}/rework`、`POST /api/tasks/{id}/rework/{receive,resolve}`、`POST /api/(projects/{id}/)model-configs/test`（只读探测不跟随重定向、支持 `GET /models` 与可选 1-token 推理探测、永不回显或记录密钥）。
  - `services/dev-runner/{backend_build_inputs,frontend_build_inputs,engineering_definition}.py`、`modules/delivery/release_recipe.py`、`packages/contracts/p2/work_item_capabilities.py`、`modules/agent_runtime/work_item_capabilities.py`：将可选 `cloudhelm.project.json`（`ProjectDescriptor`）接入前后端构建输入可变路径核验（默认及无描述符时维持 G01b 9 文件严格边界，锁文件/Dockerfile 始终强制保护）与 `WorkItemCapabilities` 投影；在 `release_recipe.py` 接入 `compile_release_runtime` 调用 `compile_source_compose_to_release`。
  - `packages/contracts/p1/hub-openapi.json`、`apps/desktop/src/agent-contract.generated.ts`、`apps/desktop/src-tauri/src/{security,bridge}.rs`：刷新 OpenAPI 快照（Hub 98 paths / 103 ops / 229 schemas，`p1-hub-api-r5`）与前端生成类型；扩展 Rust 路由白名单，将 `/model-configs/test` 归入 `is_secret_route` 确保探测 Key 不入 `commands.sqlite3`，并将 `hub_submit_secret` 超时调整至 20 秒。
  - `apps/desktop/src/{types.ts,lib/status.ts,components/ModelConfigModal.tsx,AgentFacts.tsx,AgentSessionModal.tsx,AgentPanel.tsx}` 及新增 `apps/desktop/src/components/{AgentSpecialistAndRework,WorkspaceControlDrawer}.tsx`：补全模型配置 `reasoning_effort`/`temperature` 与在线连通性测试卡片、工作项 `ProjectDescriptor` 测试/Lint 标签、Run 折叠态 `handoff_summary` 预览与展开态结构化交接/审查发现卡片、人类附言启动与回复续接、单 Run 二次确认取消（不取消 Task）、专家 Reviewer/Verifier 启动与返工追踪/接收/关闭面板，以及工作区接管/受控单文件写入/归还确认与开发环境生命周期面板；同步更新 `docs/development/{p2-runtime,p1-desktop,p2-review,p2-rework}.md`。
- **代码规模评估。** 后端新增核心模块保持紧凑（`compaction.py` 202 行、`model_config_probe.py` 195 行、`specialist_entry.py` 407 行、`compose_tools.py` 138 行、`workspace_tools.py` 49 行、`admission.py` 180 行、`release_recipe.py` 75 行、`routes_agent.py` 98 行、`routes_models.py` 121 行）；`application.py`（436 行）与 `model_config_application.py`（434 行）略超 400 行评估线但职责边界清晰。前端因补齐完整专家 Agent/返工、工作区接管/开发环境及模型连通性测试交互，`AgentPanel.tsx`（622 行）、`ModelConfigModal.tsx`（582 行）、`WorkspaceControlDrawer.tsx`（525 行）、`AgentSpecialistAndRework.tsx`（520 行）与 `AgentFacts.tsx`（486 行）高于 400 行评估线（已按子业务域拆出独立组件，后续如继续扩展可进一步将返工列表/接管文件写入抽为子组件）；未新增任何 Python、npm 或 Cargo 依赖。
- **自动验证（UTC `2026-12-06T12:10Z～12:28Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：全仓 466 份 Python 文件 UTF-8（无 BOM）与 AST 语法、参照后端 `openapi.json` 一致性及 `uv lock --check --directory examples/standalone-project/backend` 全部通过；11 套隔离专项测试（覆盖 `RuntimeAdmission` 全量工具白名单与角色协议绑定、事务外文件读取两阶段复检、Linux 临时目录 256 KiB 读/增强搜索/ReDoS 契约拦截/`create_parents`、沙箱 `pytest` 只读缓存参数与 `backend.unittest`、确定性历史压缩/Epoch 递进及时间线兼容、`sdk.run_turn` 真实 HTTP 载荷 `parallel_tool_calls=True`/`reasoning.effort`/`temperature` 与 `ToolGateway` 混合写批拦截、`model_config_probe` 4 组传输测试、自定义 `ProjectDescriptor` 构建输入扩展与锁保护及 `compile_release_runtime`、`handoff` 投影与 4 项新契约、泛化中断工具恢复）全部通过；`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 98 paths / 103 ops / 229 schemas、Remote 8 paths、Runner 10 paths 全部 `snapshot_match: true`）、`scripts.p1.check_workspace_git`（22 cases）与 `scripts.p1.check_artifact_content` 全部通过。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，82 modules，`dist/assets/index-ChAjhsJD.js` 540.81 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）、`cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline`、7 个新老 React 核心组件（`AgentPanel`、`AgentWorkItemCard`、`AgentRunDetailView`、`AgentSessionModal`、`AgentSpecialistAndRework`、`WorkspaceControlDrawer`、`ModelConfigModal`）`esbuild` + `react-dom/server` SSR 渲染冒烟、全工作树 112 份改动文件 UTF-8（无 BOM）核对、`.thesis-work` 忽略规则及 `git diff --check` 全部通过。
- **未执行范围与阻塞。** 本机 WSL PostgreSQL 服务当前未启动（`pg_isready` 返回无响应），故未执行运行中 PostgreSQL 迁移/联调、Docker 开发容器内 `workspace_run_test`/`sandbox_exec` 实机执行、外部真实模型端点连通性联调，或 Windows 原生 Tauri 窗口人工交互验收；以上离线单测、Mock HTTP 传输测试、静态契约校验、编译与 SSR 冒烟结论不替代实机容器/数据库联调与人工产品验收。当前无阻塞；下一步可在启动 PostgreSQL、Hub API/Worker 与开发容器后按既定验收方法开展实机端到端验证。

## 2026-12-06：Agent 受控沙箱执行、全量记名工具（`named-r3`）与 Compose 安全子集及源编译层升级

- **起点与范围。** 接续工作树既有未提交的 `dev` 改动（保留未跟踪用户文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），按用户要求系统性优化「无自由 Shell」与「无任意 Compose」两类能力边界。保持三端信任隔离、危险 Compose 黑名单、既有 `cloudhelm.p1.compose-r1` 历史摘要、既有 `dispatch-r1`/`named-r1`/`named-r2` 会话、软件版本、数据库迁移（`0024_p2_model_configs`）、DBOS 工作流应用版本与 Hub HTTP 协议修订（`p1-hub-api-r5`）全部兼容不变。
- **已完成（权威设计同步）。**
  - 将 [D01](docs/design/01-domain-collaboration.md)、[D03](docs/design/03-workspace-build-resources.md)、[D04](docs/design/04-release-deployment.md) 递增至 `v4.7.4`，[详细设计索引](docs/design/README.md) 递增至 `v4.7.9`，并同步 [AGENTS.md](AGENTS.md) 版本基线；明确开发沙箱内受控命令与正式验收严格分离、声明式 `ProjectDescriptor` 与扩充后的 Compose r2 安全子集及源编译层边界。
- **已完成（Compose 安全子集、类型化参数、受控 `${VAR}` 与源编译层）。**
  - `packages/contracts/p1/compose_contracts.py`、`modules/delivery/compose_fields.py`、`modules/delivery/compose.py`：保留原有 `cloudhelm.p1.compose-r1` / `p1-compose-parser-r1` 序列化与摘要 100% 向后兼容；在 `cloudhelm.p1.compose-r2` / `p1-compose-parser-r2` 补齐 14 个高频安全字段（`depends_on`、`read_only`、`tmpfs` 强制带 `size`、`mem_limit`、`cpus`、`pids_limit`、非 root 数字 `user`、`working_dir`、`entrypoint`、`dns_opt`、`stop_grace_period`、`stop_signal`、有界 `json-file` `logging`、顶层内联只读 `configs` 替代宿主 bind mount）；将 `x-cloudhelm.parameters` 从单一 `enum` 升级为五类类型化契约（`enum`/`string`/`integer`/`boolean`/`url` 及非敏感字段 `default` 自动回填）；支持显式同服务声明的受控 `${VAR}` 绑定（严格拒绝未声明变量、跨服务引用与 `${VAR:-...}` 宿主回退）；永久危险红线（`privileged`、`devices`、`docker.sock`、bind mount、`network_mode: host`、root 用户、`env_file`、外部文件）保持拒绝。
  - `modules/delivery/compose_compiler.py`：新增结构化只读预检 `validate_compose_source`（返回字段路径、原因与可执行受控改写建议）和第一阶段受控编译器 `compile_source_compose_to_release`（解析受控 `build` 声明并替换为 BuildKit 固定 `@sha256:` 镜像摘要，自动补齐内部桥接网络 `internal: true` 与受管命名卷长语法）。
- **已完成（声明式项目配置、代码编辑/地图增强与受控沙箱执行）。**
  - `packages/contracts/p1/project_descriptor.py`：新增 `ProjectDescriptor`（支持工作区 `cloudhelm.project.json` 声明可改路径 glob、保护路径优先规则、测试套件、Lint 目标、容器内 HTTP 探针服务白名单与依赖清单，默认回退 `REFERENCE_NOTES_DESCRIPTOR`，不破坏 G01b 既定参照构建 9 文件预检）。
  - `packages/contracts/p2/workspace_edits.py`、`modules/agent_runtime/code_editing.py`、`modules/agent_runtime/workspace_edits.py`：新增 `workspace.delete_file`（复用底层 `MutateWorkspaceFileRequest(action="delete")` 与同事务队列）；升级 `workspace.apply_patch` 支持最多 16 处顺序原子补丁（`edits`）并完全兼容旧单处参数。
  - `packages/contracts/p2/workspace_tools.py`、`modules/agent_runtime/repo_map.py`、`modules/agent_runtime/code_reading.py`：新增轻量仓库符号地图 `workspace.repo_map`（基于 Python AST 与 TS/JS 导出扫描，过滤敏感路径并分页有界）。
  - `packages/contracts/p2/workspace_sandbox.py`、`services/dev-runner/workspace_sandbox.py`、`modules/agent_runtime/workspace_sandbox.py`、`modules/agent_runtime/compose_tools.py`、`services/hub-worker/{engineering_development,engineering_runtime,runtime}.py`：实现 `workspace.run_test`、`workspace.run_lint`、`workspace.http_probe`、`sandbox.exec`（仅限已隔离 `ready` 开发容器内直传白名单 argv，严格拦截 `sh`/`bash`/`curl`/`docker`/`sudo`、路径穿越、秘密路径与联网装包，执行前后核验 `manifest_digest` 未变，输出截断至 8 KiB 并做裸 Token/凭据脱敏，结果标注 `developer_self_check_only`），以及只读 `compose.validate` 与 `workspace.dependency_plan`。
- **已完成（全量记名工具 `named-r3`、契约快照与桌面端表单适配）。**
  - `packages/contracts/p2/{tool_protocol,runtime,task_agent}.py`、`modules/tool_gateway/gateway.py`、`modules/agent_runtime/{application,task_entry,registration,context,development,task_run_detail}.py`：新增全套 26 个开发记名工具协议 `named-r3` 并作为新建开发 Session 默认协议（保留旧 `dispatch-r1`/`named-r1`/`named-r2` 会话兼容，非开发角色继续禁止访问开发/沙箱工具，`DevelopmentLoop` 对新沙箱自测工具去时间戳判重）。
  - 同步刷新 `packages/contracts/p1/{hub,remote}-openapi.json`（Hub 90 paths / 95 ops / 214 schemas、Remote 8 paths、Runner 10 paths）与 `apps/desktop/src/agent-contract.generated.ts`；更新 `apps/desktop/src/components/{DeliveryConfigFields,CreateDeliveryModal}.tsx` 与 `apps/desktop/src/lib/status.ts` 支持五类类型化 Compose 参数控件、默认值回填与新增错误码中文解释；同步更新 `docs/development/p2-runtime.md`。
- **代码规模评估。** 本次新增模块均控制在 82～359 行评估线内（`compose_contracts.py` 257 行、`compose_fields.py` 309 行、`compose_compiler.py` 359 行、`project_descriptor.py` 190 行、`workspace_sandbox.py` 契约 232 行 / Runner 269 行 / Gateway 93 行、`compose_tools.py` 130 行、`repo_map.py` 101 行、`DeliveryConfigFields.tsx` 283 行）；既有的 `modules/delivery/compose.py` 因承接两阶段解析与 r1/r2 双版本兼容升至 728 行（已拆出字段校验与编译器模块，后续迭代可再将二阶段绑定与校验独立拆分）；未新增任何 Python、npm 或 Cargo 依赖。
- **自动验证（UTC `2026-12-06T11:25Z～11:31Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：全仓 Python AST 语法通过；`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（三份 OpenAPI 快照均 `snapshot_match: true`）、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content` 全部通过；隔离专项测试覆盖 Compose r1 兼容/r2 子集/类型化参数/受控 `${VAR}`/危险红线/源编译与诊断、多处补丁/删除/仓库地图/`ProjectDescriptor`、沙箱 exec/测试/Lint/HTTP 探针安全红线与裸 Token 脱敏，以及 `named-r3` 全套 26 工具 Gateway/角色隔离/无进展循环/时间线投影，4 组 50+ 断言全部通过。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，80 modules，`dist/assets/index-DwFKQJFJ.js` 498.88 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）与 `git diff --check` 全部通过。
- **未执行范围与阻塞。** 未在运行中的 Docker 开发沙箱容器、PostgreSQL 或外部真实模型端点上执行 `sandbox_exec`/`workspace_http_probe`/`workspace_run_test` 实机联调，未执行 Windows 原生 Tauri 窗口人工验收；上述离线单元测试、静态检查与编译结论不替代实机容器与端到端人工验收。当前无阻塞。

## 2026-12-06：自定义模型配置（全局与项目级、双协议兼容及自定义定价）

- **起点与范围。** 接续工作树既有 `dev` 改动（保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），按用户确认实施选项 A（数据库版本化配置 + 加密密钥存储 + Hub API + Desktop 配置界面）、同时支持 OpenAI Responses 与 Chat Completions 兼容协议，以及全局与项目级双作用域且项目配置优先级高于全局。业务迁移推进至 `0024_p2_model_configs`，Hub/Desktop HTTP 协议配对升级至 `p1-hub-api-r5`，软件版本、DBOS 工作流应用版本与历史 r1/r2/r3 官方价格文件保持不变；保留原环境变量 `CLOUDHELM_AGENT_MODEL_*` 作为数据库尚无配置时的兼容回退。
- **已完成（契约、加密与数据库迁移）。**
  - `packages/contracts/p2/model_configs.py`、`packages/contracts/p2/task_agent.py`：定义版本化自定义模型配置、模型条目（自定义上下文窗口、最大输出上限至 1,000,000、响应模型名 `exact`/`prefix`/`any` 匹配）、定价（`custom`/`official_snapshot`/`free`/`unpriced`、USD/CNY、可选缓存读/写与长上下文阶梯、缺失缓存策略 `strict`/`flat_input_rate`）、受限请求选项及全局/项目生效目录契约；扩展 `StartTaskAgentRequest`（可选 `model_config_id`/`model_name`）与 `TaskAgentPolicySummary`（回显 `model_config_id`、`model_config_revision`、`model_name`、`api_protocol`、`pricing_basis`、`pricing_currency`）。
  - `modules/agent_runtime/model_secrets.py`：零新增依赖，基于标准库实现 `hkdf-hmac-sha256-ctr-v1` Encrypt-then-MAC（按 `(scope_kind, project_id, config_id, secret_version_id)` 绑定 AAD，主密钥取自 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 私有 `0600` 文件）与脱敏掩码生成。
  - `modules/agent_runtime/model_config_tables.py`、`database/migrations/versions/0024_p2_model_configs.py`、`database/models.py`、`database/tables.py`、`database/permissions.py`：新增 `model_config_secrets`、`model_config_revisions`（不可变修订）、`model_config_defaults` 与 `model_config_commands` 四张表；对 `cloudhelm_api` 撤销 `model_config_secrets` 全表读权并仅授予非密文列 `SELECT` + `INSERT` + `UPDATE(status)`，解密仅由 `cloudhelm_worker` 执行。
- **已完成（全局/项目优先级解析、双协议出站、动态计费与 Hub API）。**
  - `modules/agent_runtime/model_config_presets.py`、`modules/agent_runtime/model_config_store.py`、`modules/agent_runtime/model_config_application.py`：实现五级默认生效优先级（`project_explicit_default > project_latest_enabled > global_explicit_default > global_latest_enabled > environment_fallback`）、跨项目隔离校验、内置官方 r2 预设、全局（要求至少拥有一个项目所有者身份）与项目级（`project.manage`）权限校验、独立密钥写入接口及修订幂等命令。
  - `modules/agent_runtime/sdk.py`、`modules/agent_runtime/billing.py`、`modules/agent_runtime/admission.py`、`modules/agent_runtime/application.py`、`modules/agent_runtime/task_entry.py`、`modules/agent_runtime/task_summary.py`：支持 `OpenAIResponsesModel` 与 `OpenAIChatModel` 双协议及两套 usage 字段提取（兼容 `prompt_tokens`/`completion_tokens`/`prompt_cache_hit_tokens`/`cache_creation_input_tokens`）；按 Run 绑定的不可变配置修订执行动态预留与自定义计费，全面打通 `USD`/`CNY` 币种与 `free` 零费率模型，并兼容历史 `default-responses/1` 及 r1/r2/r3 记录。
  - `services/hub-api/routes_models.py`、`services/hub-api/runtime.py`、`services/hub-api/app.py`、`services/hub-api/contracts.py`、`packages/contracts/p1/hub-openapi.json`：接入 8 条全局/项目级模型配置与专用密钥路由，更新 `API_SCHEMA_REVISION = "p1-hub-api-r5"` 与 OpenAPI 快照（Hub 90 paths / 95 ops / 209 schemas）。
- **已完成（Desktop 原生安全桥与配置/选模型界面）。**
  - `apps/desktop/src-tauri/src/{security,bridge,main}.rs`：对齐 `p1-hub-api-r5`，白名单放行模型配置非秘密路由，新增独立不落 `commands.sqlite3` 的受限命令 `hub_submit_secret` 专用于 `/secrets` 路由并补充 Rust 单元测试（确认普通 `route_allowed` 拒绝 `/secrets`）。
  - `apps/desktop/src/{ModelConfigPanel.tsx,components/ModelConfigModal.tsx,components/ModelItemEditor.tsx,AgentSessionModal.tsx,AgentPanel.tsx,CreateTaskModal.tsx,App.tsx,types.ts,api.ts,useHub.ts,lib/navigation.ts,lib/status.ts,components/Sidebar.tsx,components/CommandPalette.tsx,components/Icons.tsx,agent-contract.generated.ts}`：新增「模型配置」工作台（展示生效优先级、项目级优先与全局配置、一键官方预设与常用模板、自定义 URL/协议/加密 Key 或免密/多模型与价格）；启动新 Session 弹窗支持下拉选择项目级或全局模型、实时校验币种与动态最大输出上限；解除 `AgentPanel` 对非 USD 任务的硬禁用并在 Session 卡片展示实际模型与协议；同步更新 `docs/development/{p1-hub,p2-runtime,p1-desktop}.md`。
- **代码规模评估。** 后端全部新增/改动模块均控制在评估线内（`model_config_store.py` 拆出 `model_config_presets.py` 127 行后降至 380 行、`model_config_application.py` 392 行、`billing.py` 309 行、`sdk.py` 270 行、`model_configs.py` 255 行、`model_secrets.py` 147 行、`routes_models.py` 82 行）；前端 `ModelConfigPanel.tsx`（330 行）、`ModelItemEditor.tsx`（372 行）、`AgentSessionModal.tsx`（352 行）、`AgentPanel.tsx`（384 行）均在 400 行内，`ModelConfigModal.tsx`（439 行，含快捷模板与完整表单状态）略超 400 行但职责清晰内聚；未新增任何 Python、npm 或 Cargo 依赖。
- **自动验证（UTC `2026-12-06T10:47Z～10:52Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：全仓 Python AST 语法与 `load_business_metadata()`（含 4 张新表）通过；工作区外定向单元测试（AEAD 加解密与篡改/跨作用域 AAD 拒绝、URL 与请求头校验、CNY 自定义单价/prefix 匹配/长上下文/free 费率/币种不匹配拒绝、五级全局-项目优先级链，以及 `httpx.MockTransport` 驱动 `OpenAIChatModel` 与 `OpenAIResponsesModel` 双协议请求与 usage 提取）全部通过；`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（三份快照 `snapshot_match: true`，`p1-hub-api-r5`）、`scripts.p1.check_workspace_git`（22 cases）与 `scripts.p1.check_artifact_content` 全部通过。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`（`tsc --noEmit && vite build`，80 modules，`dist/assets/index-BZg2G7UO.js` 497.14 kB）、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过）、`cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline` 与 `git diff --check` 全部通过。
- **未执行范围与阻塞。** 未对运行中的 PostgreSQL 实例执行真实 `0024_p2_model_configs` 迁移升级、`hub-api` + `hub-worker` + 外部模型端点实机联调，或 Windows 原生 Tauri 窗口人工交互验收；上述静态校验、编译、单元测试与 Mock 传输断言不替代实机数据库迁移与端到端联调验收。当前无阻塞；实机启用在线加密密钥前须为 Hub API 与 Worker 配置 `CLOUDHELM_MODEL_SECRET_KEY_FILE`。

## 2026-12-06：前后端契约与桌面端一致性修复（高/中严重度 10 项）

- **起点与范围。** 接续工作树内 Phase 1～3 成果（`dev / a34cf65`，保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`），系统修复桌面端（前端与 Rust 原生桥）和 Hub 后端之间的全部 10 项高/中严重度不一致问题（不含尚未规划接入的 32 个扩展端点）。保持 `p1-hub-api-r4`、`p1-sync-r1`、软件版本、DBOS 工作流版本及数据库迁移不变。
- **已完成（后端同步投影与 Agent 运行事件）。**
  - `packages/contracts/p1/delivery_records.py`、`packages/contracts/p1/sync.py`、`modules/delivery/deployment_application.py`、`modules/sync/snapshot.py`：抽取唯一权威的部署状态投影函数 `project_deployment_status`；为 `SyncObject` 新增向后兼容可选字段 `binding_id` 与 `status`，在项目快照中为 `plan` 投影真实部署状态与绑定标识、为 `configuration` 投影 `binding_id` 与对应 `target_id`、为 `environment` 投影 `binding_id`；同步更新 `packages/contracts/p1/hub-openapi.json`。
  - `packages/contracts/p2/task_agent.py`、`modules/agent_runtime/admission.py`、`modules/agent_runtime/application.py`：新增仅含元数据的 `AgentRunEventPayload`，在 Run 启动（`agent_run.started`，v1）、每次模型请求准入（`agent_run.model_request_admitted`，v=1+seq）和 Run 结束（`agent_run.finished`，v=request_count+2）的既有同库事务内发布 `aggregate_kind="agent_run"` 增量事件，打通桌面端实时刷新订阅。
- **已完成（桌面端 Rust 原生桥与路由白名单）。**
  - `apps/desktop/src-tauri/src/bridge.rs`、`apps/desktop/src-tauri/src/journal.rs`：保留 `registered_command_id` 严格语义；新增 `confirmed_rejection_code` 与 `journal::record_rejection`，仅对通过 `X-CloudHelm-Api-Schema: p1-hub-api-r4` 校验、同步返回的 `403`/`404`/`409`/`422` 规范 `ApiErrorResponse`（排除 `idempotency_digest_conflict` / `idempotency_scope_mismatch` / `command_conflict`）返回 `HubReply::Rejected` 并在前端呈现后经 `hub_ack` 结算，解决无 `command_id` 4xx 永久锁死 `commands.sqlite3` 与对应路由的问题；`401`/`408`/`429`/`5xx`/传输失败/幂等冲突仍保守保留待核对。
  - `apps/desktop/src-tauri/src/security.rs`：保持其余路径禁止 `?` 不变，仅对 `GET /api/projects` 白名单放行合法 `after` 与 `limit` (`1..=100`) 游标分页查询，并补充 Rust 单元测试覆盖合法分页、非法参数与拒绝码边界。
- **已完成（桌面端前端契约对齐与交互修复）。**
  - **高危字段与校验修复**：`ObjectDetailViews.tsx` 改读 OCI 制品真实字段 `archive_bytes`；`CreateTaskModal.tsx` 修正完整 `TaskDeclaration` 骨架模板（`resource_scope_ref.kind: "policy"`、40 位小写十六进制 `source_ref.revision` 占位）并补强前端实时契约校验。
  - **原操作查询与防 404 跳查**：`OperationPanel.tsx` 抽取 `parseOperationSummary` 按后端 5 类响应视图（`WorkspaceDevelopmentOperationView.operation_state`、`BuildView.record/execution.observation`、`WorkspaceOperationView`、`SourceImportView`、`DeploymentView`）精准解析嵌套字段与状态，修复 `operation_state="unknown"` 误落绿色的问题；`lib/navigation.ts` 优先识别 `workspace-dev-env-` 并新增 `buildOperationJump` 防错填 `ownerId`；`ObjectPanel.tsx`、`ObjectDetailViews.tsx`、`ReceiptCenter.tsx`、`CommandPalette.tsx`、`OperationPanel.tsx` 与 `EventsPanel.tsx` 对 `deployment-*` 统一按快照匹配 `plan_id` 防 404；`lib/status.ts` 补齐 `registered` 等状态标签、`tester`/`deployment_approver` 角色字典与常见错误码中文解释。
  - **同步、部署、人测与 Agent 对齐**：`useHub.ts` 与 `ShellHeader.tsx` 接入 `HubReply::Rejected` 渲染后 `hub_ack` 结算、`p2-workspace-handoff-input-r1` 增量刷新与项目列表游标分页；`ListPanes.tsx` 与 `CommandPalette.tsx` 优先展示快照真实部署 `status`；`CreatePlanModal.tsx` 按 `binding_id` 筛选当前环境的配置修订；`HumanTestConclusionForm.tsx` 放开 `preparing` 态跳过；`HumanTestPanel.tsx` 改为按后端仅校验 `task.command` 开启人测并支持指定本人或其他活跃 `tester_id`；`AgentPanel.tsx` 与 `AgentFacts.tsx` 过滤非 `developer`/终态 Session 续推、收到 `agent_run` 事件同时刷新 Summary 与展开中的 Run 详情、截断时标明预算进度口径，并将 `verification_report_id` 联动至 `nav.openVerification`。
- **代码规模评估。** 改动后 `useHub.ts`（484 行，集中承载连接代次/同步流/命令回执与分页生命周期）、`OperationPanel.tsx`（418 行，含导出的 5 视图纯解析函数 `parseOperationSummary`）略超 400 行评估线但职责内聚清晰，其余改动文件均在评估线内（`AgentPanel.tsx` 398 行、`AgentFacts.tsx` 368 行、`bridge.rs` 317 行、`security.rs` 183 行、`journal.rs` 119 行、`snapshot.py` 94 行、`deployment_application.py` 217 行）；未新增任何 npm、Cargo 或 Python 依赖。
- **自动验证（UTC `2026-12-06T10:08Z～10:20Z`）。**
  - **WSL（Ubuntu 24.04 / Python 3.12.13）**：全仓 Python AST 语法与 `SyncObject`/`AgentRunEventPayload`/`project_deployment_status` 定向断言通过；`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 84 paths / 87 ops、Remote 8 paths、Runner 10 paths 全部 `snapshot_match: true`）、`scripts.p1.check_workspace_git`（22 cases）及 `scripts.p1.check_artifact_content` 全部通过。
  - **Windows**：`node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `npm.cmd run build`（`tsc --noEmit && vite build`，77 modules，`dist/assets/index-BBDV05id.css` 42.15 kB、`dist/assets/index-D0f1rTJp.js` 456.48 kB）通过；`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline`（3/3 通过：`extracts_registered_command_ids_strictly`、`recognizes_only_bounded_api_error_rejections`、`allows_p3_routes_and_rejects_traversal_or_unknown`）与 `cargo build --features custom-protocol --locked --offline` 编译链接通过；工作区外脚本用 `esbuild` + `react-dom/server` 完成 8 组前端契约修复点断言与 SSR 冒烟全部通过；`git diff --check` 与 UTF-8 读取通过。
- **未执行范围与阻塞。** 未连接运行中的 PostgreSQL / Hub API / Worker 执行实机 `scripts.p1.check_sync` 或 Windows 原生 Tauri 窗口端到端交互联调与人工产品验收；以上静态契约核对、单元测试、编译与 SSR 断言不替代实机联调与人工验收。当前无阻塞。

## 2026-12-03：Desktop 前端业务链路补齐（Phase 3）

- **起点与范围。** 接续工作树内 Phase 1 + Phase 2 重构成果（`dev / a34cf65`），保留未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`。本轮补齐桌面端已存在于 `hub-openapi.json`（`p1-hub-api-r4`）但缺少 UI 入口的核心业务链路：合并队列、正式验收报告查看（含可读 Markdown）与选用、工作项结果接受、Task 完成与唯一完成报告查看，以及创建 Release / 绑定环境 / 创建配置修订 / 创建固定部署计划。不改动任何 Hub 后端源码、OpenAPI 快照、`agent-contract.generated.ts` 生成机制、软件版本或数据库迁移；保留所有权限门禁、幂等键日志、`hub_ack` 确认与 `202`/`unknown` 边界。
- **已完成（Rust 受限桥接与白名单）。**
  - `apps/desktop/src-tauri/src/security.rs`：增量放行既有 `p1-hub-api-r4` 路由（`GET /api/projects/{project_id}/merge-queue`、`GET /api/merge-queue/{entry_id}`、`POST /api/tasks/{task_id}/{complete,merge-queue,verification-selection}`、`POST /api/tasks/{task_id}/work-items/accept`、`POST /api/merge-queue/{entry_id}/{review,advance}`、`GET /api/tasks/{task_id}/{completion-report,verifications/{id},verifications/{id}/markdown,candidates/{id}}`），新增 `is_markdown_route` 精确判定与白名单单元测试。
  - `apps/desktop/src-tauri/src/bridge.rs`：对受限白名单 `/verifications/{report_id}/markdown` 的 `200 text/markdown` 响应按同 2 MiB 上限与协议头校验封装为 `{ "markdown": ... }`；在 `registered_command_id` 中针对 `201 IntegrationReview` 精确提取 `review_id`（去掉 `merge-review-` 前缀）作为已登记命令身份，避免人工审查回执滞留 `pending_commands`，并补充单元测试。
- **已完成（前端业务闭环 UI）。**
  - **任务完成、工作项接受与正式验证报告**：新增 `VerificationPanel.tsx`、`components/MarkdownView.tsx`（纯 React 安全渲染，无 `dangerouslySetInnerHTML`）、`components/CompletionReportView.tsx`、`components/WorkItemAcceptModal.tsx`，并更新 `TaskPanel.tsx` 与 `types.ts`（补全 `WorkItemView` 字段）；支持按报告 ID 查看结构化事实与权威 Markdown、核对固定候选、选用正式报告、自动带入报告 `input_set_ref` 接受 `submitted` 工作项、二次确认提交 Task 完成并展开不可变完成报告。
  - **项目合并队列与人工审查**：新增 `MergeQueuePanel.tsx`、`components/MergeQueueDetail.tsx`、`components/MergeReviewSection.tsx`、`components/MergeEnqueueModal.tsx`；侧边栏「研发协作」新增「合并队列」工作区，支持 FIFO 列表、按历史 Entry ID 核对、原始候选入队、`IntegrationAttempt`（含冲突路径）展示、人类独立审查提交及队首合入/重试/核对/撤回操作。
  - **交付对象与部署计划创建入口**：新增 `components/CreateDeliveryModal.tsx`、`components/DeliveryConfigFields.tsx`、`components/CreatePlanModal.tsx`，接入 `ListPanes.tsx` 与 `ObjectPanel.tsx`；支持创建 Release、绑定目标环境、基于所选 Release 参数/Secret 契约与目标观察自动辅助填写环境配置修订、基于最新目标观察与 24 小时双时区校验创建固定部署计划。
  - **全站联动与状态字典**：更新 `App.tsx`、`Sidebar.tsx`、`CommandPalette.tsx`、`ReceiptCenter.tsx`、`EventsPanel.tsx`、`lib/navigation.ts`、`lib/status.ts`、`components/Icons.tsx` 与 `styles/panels.css`，同步更新 `apps/desktop/README.md` 与 `docs/development/p1-desktop.md`。
- **代码规模评估。** 拆分 `DeliveryConfigFields.tsx`（222 行）与 `MergeReviewSection.tsx`（160 行）后，本轮新增组件均控制在 121～408 行（`CreateDeliveryModal.tsx` 360 行、`MergeQueueDetail.tsx` 360 行、`VerificationPanel.tsx` 408 行、`TaskPanel.tsx` 432 行），未新增任何 npm 或 Cargo 依赖。
- **自动验证（Windows，UTC `2026-12-03T12:30:36Z` 前后）。**
  - `node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `npm.cmd run build`（`tsc --noEmit && vite build`）全部通过（77 modules，`dist/assets/index-BBDV05id.css` 42.15 kB，`dist/assets/index-BRmVAc_M.js` 443.94 kB）。
  - `cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 通过（2 passed: `bridge::tests::extracts_registered_command_ids_strictly`、`security::tests::allows_p3_routes_and_rejects_traversal_or_unknown`）。
  - `cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --features custom-protocol --locked --offline` 编译链接通过（`dev` 调试产物完成）。
  - 工作区外临时脚本用 `esbuild` + `react-dom/server` 完成 14 项 P3 组件及状态/错误辅助函数的 SSR 冒烟检查，全部通过；全部 57 份桌面源码文件 UTF-8 解码检查与 `git diff --check` 通过。
- **未执行范围与阻塞。** 未在运行中的 Hub/PostgreSQL 上执行 Tauri 原生窗口端到端交互联调、浏览器截图或人工产品验收；以上静态编译、Rust 单元测试与 SSR 冒烟结果不替代 Windows 原生实机联调与人工验收。当前无阻塞。

## 2026-12-03：Desktop 前端 UI/UX 重构（Phase 1 + Phase 2）

- **重构起点与边界。** 从 `dev / a34cf65` 起步，保留既有未跟踪文档 `docs/architecture/2026-11-28-hash-necessity-review.md`。原因：原 `apps/desktop/src/` 以平铺字段与原始 JSON 折叠为主，存在裸 ID 不可交互、单体 1221 行样式与双层滚动、中英状态混杂、回执挤占页面顶部、核心审阅（Agent 推进/部署批准/人工测试）信息主次倒置等问题。本轮范围仅限纯前端 `apps/desktop/src/` 及使用说明同步，不改后端 API、OpenAPI 快照、`agent-contract.generated.ts` 生成逻辑、Rust 桥接/路由白名单、`package.json` 依赖锁或软件/协议版本；保留 `hub_ack` 渲染确认、幂等键与未确认命令核对、本机 HTTP 显式勾选、预览窗口离页/切轮收尾、撤销确认区分及 `202`/`unknown` 语义边界。
- **已完成（Phase 1：骨架与设计系统）。**
  - 拆分原 `styles.css` 为五份无裸标签污染的模块化样式（`src/styles/{tokens,base,shell,components,panels}.css`），采用克制灰阶分层与低噪暗色体系、内联零外部依赖 SVG 图标集（`src/components/Icons.tsx`）。
  - 补齐 `src/lib/{status,format,navigation}.ts` 与 `src/components/{Primitives,ConfirmDialog}.tsx`：全领域状态中文徽标 `StatusBadge`、缩略/复制/可跳转 `IdChip`、本地+相对/倒计时+UTC 提示 `TimeText`、常见错误/阻塞码中文解释 `ErrorNotice`、高危操作二次确认弹窗与禁用原因提示 `ActionButton`；删除废弃的 `src/ui.tsx`。
  - 重构 `App.tsx` 与 `src/components/{Sidebar,ShellHeader,GlobalBanners,ListPanes,ReceiptCenter,CommandPalette}.tsx`：三栏独立滚动应用壳层、按研发协作/发布交付/诊断核对分组的可折叠侧栏及阻塞/待批角标、顶栏项目切换器内置“按项目 ID 打开”、`Ctrl+K` 快速跳转与直达原操作查询、仅阻塞/安全问题展示顶部横幅、底部状态栏与可关闭回执抽屉（`useHub.ts` 新增命令结果返回与当次会话内回执历史，切范围或断线时清空）。
- **已完成（Phase 2：核心页面深度重构）。**
  - **任务与创建（`TaskPanel.tsx` / `CreateTaskModal.tsx`）**：概览页聚焦目标、统计条、可点击跳转原操作的阻塞卡片、工作项列表与折叠取消危险区（配二次确认）；建任务弹窗提交期间保持加载态，仅确认成功回执后关闭，失败保留已填内容并内联回显原因，完整声明模式提供骨架模板与实时 JSON 校验。
  - **Agent 推进（`AgentPanel.tsx` / `AgentFacts.tsx` / `AgentSessionModal.tsx` / `components/DiffViewer.tsx`）**：首屏置顶已知费用/未知预留分离进度条及快捷续推/启动按钮，将启动新 Session 收进带预设档位的弹窗；工作项能力投影改为四格矩阵并保留参照构建可改路径折叠清单；Run 详情按 `tool_call_id` 呈现竖向时间线（Operation ID 可点击跳查）与对齐模型费用表；工作区 Diff 支持行级增删着色、hunk 高亮与增删统计。
  - **部署批准与人工测试（`PlanPanel.tsx` / `components/PlanReviewSections.tsx` / `HumanTestPanel.tsx` / `HumanTestRound.tsx` / `components/HumanTestConclusionForm.tsx`）**：结构化展示起始基线/版本漂移/数据库迁移高亮、目标服务表与资源配额、有序执行步骤与停止核对策略、完整摘要复制条及 `+15 分钟/+30 分钟/至截止` 双时区实时校验；人工测试采用轮次标签条与进度倒计时/环境撤销核对/折叠固定输入基线三层布局，取消人测增加二次确认，结论改用单选卡片并动态提示必填项。
  - **原操作查询、交付对象、事件与连接（`OperationPanel.tsx` / `ObjectPanel.tsx` / `components/ObjectDetailViews.tsx` / `EventsPanel.tsx` / `ConnectionPanel.tsx`）**：原操作查询支持全站带参跳查与当次会话查询历史；交付对象支持按类型筛选及 Release/配置修订/环境结构化视图；业务事件改为可筛选表格并支持对象直达；连接页未连接时展示居中引导、自动识别本机回环 HTTP 并引导显式勾选、仅记忆最近 Hub 地址（不存凭据）、连接后分组可视化展示当前项目已获授权限且删除本机凭据配二次确认。
- **代码规模评估。** 按 `AGENTS.md §5` 核对拆分后源码：`App.tsx` 273 行，各主要面板均控制在 117～402 行（`useHub.ts` 421 行、`HumanTestRound.tsx` 402 行、其余均 ≤ 385 行），职责清晰且未新增外部依赖。
- **自动验证（Windows，UTC `2026-12-03T11:55:22Z` 前后）。**
  - 改造前后均执行 `node scripts/generate-agent-contract.mjs --check` 与 `npm.cmd run build`（`tsc --noEmit && vite build`），全部通过（66 modules，`dist/assets/index-CmhAIoSK.css` 41.36 kB，`dist/assets/index-Dwlagbau.js` 364.70 kB）。
  - 在工作区外临时脚本用 `esbuild` + `react-dom/server` 执行 14 项纯函数与核心组件 SSR 冒烟渲染检查（覆盖状态/错误解释、Diff 解析、Task/Agent/Plan/HumanTest/Receipt/Connection/Operation/Events/CommandPalette），全部通过。
  - 变更与新增文件均通过 UTF-8 解码检查与 `git diff --check`。
- **未执行范围与阻塞。** 本轮未修改 Rust 代码，未执行 `cargo build` / Tauri 原生窗口实机启动、未连真实 Hub/数据库/模型、未执行浏览器交互截图或人工产品验收；以上静态构建与 SSR 冒烟结论不替代 Windows 原生 Desktop 与人工验收。当前无阻塞；下一项仍按 G01f 主线由交付负责人准备稳定归档通道，或在本地按需运行 `npm.cmd run desktop:dev` 实测新界面。

## 2026-12-03：G01f 独立目标批准与归档中断

- **已完成。** 在 A00c 独立 Debian 开发机建立 8 GiB 专属 ext4 和单独的 Docker/containerd 资源组。原 8 GiB 卷仍挂载并保留原账本。以原固定三份归档在 G01c WSL 环境实测归档配方，迁移、三角色启动和连续健康观察完成；`09:54:43Z` Hub 创建 Release `release-a11a04cfbb9bfe740912229a21fa93a2091b73884d7daa1f7476aaf2a87eadee`。
- **已完成。** 目标首次遇过期观察后退出；在专属引擎为空且未生成计划时，经 `5e6c108` 按原绑定登记执行器代次 2，恢复了在线观察。核对 UTF-8 与 Python 语法；首次计划前的代次重登、TLS 及当前空环境观察均在实际安装通过。Hub 固定计划摘要 `sha256:4849dd805aef65b023f00705277b7188bec900fbad1ea998b352bf7c80766f68`；用户针对这份计划委托 Codex 代办，`10:04:09Z` 原设备会话提交批准，目标以新时域获得并接受首个归档许可。
- **阻塞与下一项。** 归档传输期间 SSH 反向转发断开。恢复原通道后，`10:12:28Z` 目标仍只有归档意图，部分归档约 24.7 MiB，归档子进程、镜像、容器和业务卷均为 0；`10:12:31Z` Hub 仍为 `needs_reconciliation`。迁移、服务更新和远端健康均未执行。保留原 Operation 及占用，继续按原身份核对。再试前由交付负责人准备能在 600 秒内稳定完成三份归档传输和加载的通道，再处理原操作的受控收尾与下一轮输入。[实际取证](docs/acceptance/g01.md#g01f独立存储release-与准确计划)

## 2026-12-03：G01f 部署计时调整与目标复核

- **起点。** 从 `dev / 86fbd73` 续接，保留既有未跟踪文档。项目所有者明确要求移除普通步骤的外部时钟证明门槛及旧格式代码。调整范围为 Hub 和 Remote Agent 的部署许可计时；保留计划审批、认证在线样本、当前授权、步骤账本、期限和首次接受窗口。现有预览撤销计时不纳入本轮。
- **目标复核。** Windows 原严格 SSH 探针在目标 UTC `09:10:25Z` 成功。旧 8 GiB backing 保持挂载且有一个 loop 引用，专属 daemon 为 `inactive/disabled`；受管位置无第二个独立挂载及 `a00c-delivery` 安装条目。原 G01 PostgreSQL 容器为 `exited`，原持久卷仍在。
- **实现。** 按 [D04 §8.2.1](docs/design/04-release-deployment.md#821-许可时间协议)切换为 `hub-monotonic-us-v2` 与 Linux `CLOCK_BOOTTIME`。Hub 和 Remote Agent 默认使用当前在线样本、完整往返及固定计时余量。删除旧时域、证明字段、硬件/宿主见证实现和对应启动门禁。两端须同版配对；没有数据库迁移或 DBOS 应用版本变化。
- **定向验证。** WSL Ubuntu 24.04、锁定依赖中，P0 决定检查通过（计时组 4 项，含过期等号、超窗、旧纪元和旧字段拒绝），Hub、Remote、Runner OpenAPI 快照均一致。默认计时定向探针核对实际 BOOTTIME 读数、并发 Hub 读数、样本映射及固定参数、回拨后拒绝。未运行独立认证实链或实际步骤，本地探针不作为部署证据。
- **交付阻塞与下一项。** `09:21:55Z` 发现目标存储父位置可用约 33.3 GiB，尚未建立专属盘或预留；`09:21:56Z` 原库只读确认 Task 仍完成，但项目缺 `artifact_runtime` 证据，Release、目标登记、绑定、计划及许可均为 0。原库查询后停止，未启动 API/Worker 或改变远端存储。下一项是由受控验证方补齐原制品运行证据，并由交付负责人准备专属受管存储和目标绑定；计划确定后才进入批准。详见 [G01f 实际记录](docs/acceptance/g01.md#g01f独立交付资格复核)。

## 2026-12-03：完成 G01e 原队列合入与 Task 收尾

- **已完成。** 从 `dev / 578f258` 续接原隔离安装，以原集成源码 `1cb5ea4`、WSL Ubuntu 24.04、PostgreSQL 16.13 和单 DBOS worker 复查原批准、报告及受管 Git。`09:02:45Z` 原尝试的合入命令受理；`09:02:46Z` 查询为 `merged`，Git 也确认便签项目目标从 `7ec1ab8` 更新为 `c5ff9e1`。选用原 50/50 报告，接受唯一必需工作项，Task 无在途写入或其他完成阻塞。`09:03:09Z` 完成报告 `a99e0b2cb0534206ab70705aac2fa179` 已生成，原正文和同一幂等键重投返回同一回执及报告。[命令与证据](docs/acceptance/g01.md#g01e合入和-task-完成)。
- **收尾、风险与下一步。** 本轮启动的 API、Worker 和 PostgreSQL 已停止，`09:04:00Z` 确认原受管卷已解挂、backing 和数据库卷仍保留。未创建 Release 或部署。G01f 尚缺已核验的独立目标绑定、专属存储和获批部署计划，下一项是核对目标与存储；G01e 的 Git 合入及 Task 报告不扩大独立交付支持范围。

## 2026-12-03：登记 G01e 原尝试批准

- **已完成。** 按用户明确委托，在原隔离安装仅启动回环 Hub API 和 PostgreSQL。通过当前 HTTP 视图复核有效输入 3、原尝试、三份已核验制品及正式报告，仍指向 `c5ff9e1`，报告仍为 `valid`、50/50 通过。`08:50:28Z` 受控批准入口返回 HTTP 201；按原条目查询确认 `merge-review-dc86a12cde3a4efbbcd65578d57d8828`、`approved`。审批理由记录用户委托和 Codex 实际操作，未登记正式人测。见 [G01e 回执](docs/acceptance/g01.md#g01e原尝试的批准回执)。
- **范围与下一步。** 队列仍为 `awaiting_evidence`，没有合入命令；Task 完成和部署均未执行。`08:50:56Z` 核实 API 已退出、数据库容器 `exited`、原卷保留。当前待按原尝试复核目标 tip 与证据，之后才可推进合入和工作项接受。没有重跑 G01c 的制品验收，原输入与制品未变；G01f 风险仍为独立目标绑定和存储待核对。

## 2026-12-03：恢复 G01c 原构建

- **起点与预期边界。** `dev / fdccc30`，保留既有未跟踪文档。修复限于在同一宿主池追加专用受管构建存储，以及在原窗口内按 `build-operation-b173c08682164333ba68a5cd5f019b6f` 登记一次恢复调度。候选 `c5ff9e1`、队列尝试、原 BuildRun 和原 DBOS 失败继续可查；E07d 账本及其物理占用保持原状。
- **原环境与资格。** WSL Ubuntu 24.04 / PostgreSQL 16.13。`08:06:31Z` 查询原安装：Task `active`、输入 `valid`、构建 `accepted`，候选和当前授权门禁通过。未见该 Operation 的 Hub 预留、Runner 交接或原宿主回执。原时窗至 `09:45:41.236162Z`。同池 64 GiB 预算中原 backing 保留 16 GiB，未知上界约 24 GiB；原 mount 已通过受控维护方法恢复以读取 G01 固定源码。
- **存储准备。** `08:08:14Z` 创建 16 GiB 新受管 r3 卷 `dev-storage-27700e1c7dbc41f8a19e99d1415377df`，原卷及两条旧构建意图未修改。锁定 WSL 环境的 `engineering_seed_maintenance verify` 与 `verify-frontend-images` 通过。`add-build-storage` 在定向夹具中拒绝容量/旧登记篡改，并模拟 SQLite 先提交时按原配置续接；`f19c27b` 上在原安装登记同池容量修订 4。三份固定公开镜像的原始索引及 amd64 内容经摘要校验导入新卷受控引擎，`08:18:09Z` 读取实际引擎描述符通过。第一轮预热因套接字路径错误未导入，第二轮导入后的 Go 模板检查失败；三轮预热组均各按原身份收尾，只有新 backing 持久占账，未启动原 Build。
- **恢复入口。** WSL 锁定 SDK 对原库只读核对确认 DBOS 3.2.0 的原 `ERROR`、异常类别、固定输入与原安装相符；同池的新 Runner 已登记并可核对凭据期限，旧卷无原 Build 意图，新卷无构建意图。`build_recovery` 经原命令主体作授权决定并在同库事务登记一次恢复调度，保留原业务身份与期限。定向编译和 CLI 装载通过；实际调度另记。
- **原构建完成。** 从同版 `1cb5ea4` 的唯一 Worker 以原身份调度恢复，未换 Build Operation。`08:22:24Z` Runner 观察 `ended_reconciled` / 退出码 0；`08:24:27Z` Hub 查询到 `succeeded` / `content_verified=true`。原 DBOS 保留 `ERROR`，恢复调度为 `SUCCESS`；唯一构建预留序号 4 确认组及瞬态存储停止后释放。旧 E07d 构建账本保留；同一池仅保留两份 backing 各 16 GiB 的磁盘占账。
- **同制品验收。** 固定候选 `fixed-candidate-47739d1eda434fb29324de302a9ad45d`。参照 r1 四阶段实际执行，报告 `verification-bac7ec6b725946e9b989a2d4149b70a0` 50/50 通过、`valid` 且可用。A00c 独立空库的字面过滤、大小写和顺序断言通过。Windows Edge 标题相符，代操作者从列表新增一条隔离便签并确认刷新后仍在。两轮都核对实际镜像、迁移与原停止回执；正式报告、浏览器代测及只读审查分别记录。完整输入、制品摘要、轮次和方法见 [G01c 续接证据](docs/acceptance/g01.md#g01c-续接正式验证edge-代测和审查)。
- **阻塞与下一项。** G01e 等待有权人类对 `c5ff9e1` 和同次报告作出批准；未合入、未完成 Task 或部署。原 Task `active`、队列 `awaiting_evidence`、正式人测轮次 0。30 笔模型请求的已知计算费用仍为 USD 0.507426，未知请求 0，账单未核实。`08:35:52Z` 核实本轮服务停止、数据库容器退出、原卷保留；G01f 独立目标与许可另行处理。

## 2026-12-03：按架构细化方案 §10.6 续跑原 G01 Task

- **起点与范围。** 基线 `dev / 6caa232`，保留既有未跟踪用户文档。原隔离检出由 `2790152` 更新至该提交；继续使用 G01a 的安装、持久卷、Task、Session 和 5 USD 总预算。原任务未选人测；用户委托的操作和正式人类结论分别留证。
- **接缝与预期边界。** 原开发环境占账仍为 `running / seq=3`；重挂受管卷被 `storage_managed_execution_requires_reconciliation` 拒绝。须按原身份核实物理停止和磁盘去向。另发现交还会把当前输入置为 `needs_review`，而启动新 Run 只接受 `valid`；补齐对准确交还与当前修订的显式复核，不恢复旧报告、修改预算或放宽普通推进。最终构建、独立断言、审查、合入和独立交付分别取证。
- **停机接缝。** 原预留在 `07:06:40Z` 查询得到 unknown/4，`07:07:11Z` 的停止回执确认组移除、瞬态磁盘归零、backing owner 保留（stopped/5）。原卷于 `07:08:05Z` 重挂。原环境 suspend 已受理，但 Worker 返回 `workspace_development_filenotfounderror`：DBOS 步骤已返回，业务操作仍待核对。仅在同一宿主预留、实际资源组和停机回执能够绑定原环境与该次操作时才可补登停止；不补写无依据的环境结果。
- **交还输入复核已实现。** [确认入口](docs/development/p2-handoffs.md#差异与继续推进)只处理确由本次交还使原有效输入失效的情况，同事务保留来源。WSL / Python 3.12.13 / 隔离 PostgreSQL 16.13（UTC `07:13:56Z`）定向核对：正确快照可确认，同键重投返回原回执；错快照、过期修订、错误身份、后续另有失效均拒绝；旧输入不能推进，旧人测选择未继承。首次夹具误用 worker 数据库角色执行设备会话查询，修正夹具后通过。三份 OpenAPI 快照经 `scripts.p1.check_public_contracts` 核对一致；Hub HTTP 修订维持 r4，新增兼容入口，数据库、DBOS 工作流版本未变。
- **暂停恢复已实现。** `resource_context.py`、`workspace_development_lifecycle.py` 及 Worker 接线比对原暂停意图、受管资源组和两侧停机回执；符合后经既有日志及业务登记入口收尾，保留开发数据。同一 WSL 锁定环境的定向离线核对覆盖正确回执与停机后 reader、错身份/摘要、缺资源事实以及在途操作已变更的拒绝；此处不把离线结果当作原操作完成。既有大型生命周期和运行时模块本轮只调整暂停及相应 reader/句柄收尾，不迁移其他生命周期行为。
- **原安装实跑。** 在 `66ea313` 上，Worker 于 `07:24:30Z` 按原暂停操作登记成功。执行器确认交权后，旧代次 3 的编辑以 409 拒绝且 binding 未变。经受控入口代用户修改标题，原交还确认只有 `frontend/index.html` 的 352→360 字节差异，返回快照 `4fd559f59fbc7b1b72bb72a1e1ae985a1c462881`。输入复核后，原 Session 的新 Run `agent-run-4a39289e7a9a4056b199f1393a9684d2` 在模型出站前真实失败：`deferred_results_required`，请求数为零。需要核对持久消息中的未闭工具身份及其权威结果，不丢弃原历史或伪造工具回执。
- **固定策略与目标。** 本 Task 的政策为 `is_completion_gate=false / skip_allowed=false`，三次输入修订无人测结论，正式轮次 0。独立目标严格 SSH 可达，原 8 GiB 存储仍挂载，新环境绑定和专属存储尚未就绪。详见 [G01 操作与证据](docs/acceptance/g01.md)。
- **续接修复。** 原历史中两个等待均有回执，唯一未闭合项是构建调用 `call_4ef93e20bc0749789789441dea330d9a`；查询原稳定身份，命令行数为 0。运行时仅对此类已失败、能按原历史和主体核实的构建调用返回实际失败或已有回执，保留原消息前缀并交付新上下文。WSL 对原库只读回放 `_advance`，在 SDK 传输桩核对原 59 条消息、两个已闭等待、单个失败工具结果和当前交还提示的次序；无模型出站。语法与差异格式核对通过。
- **实际出站与价格适用性。** `d6a8b1a` 上原 Session 的 Run `agent-run-6f96bf94d6394e8580370c50ec91c0b7` 经预算准入发送一次请求，返回超出旧 r2 适用范围的 `ultrafast`，usage 为输入 43426、输出 23、缓存读写 0；随后因业务 SDK 历史 256 KiB 上限收束。原记录 `request-d2b266d43db740f6970c4785b0ca5ded` 仅保留一次请求。须用适用日期的官方费率另记计算金额，供应商账单保持独立；不为继续验证而另开收费会话或提高原 4 USD 单次上限。
- **费用已核对。** 新增仅用于核对已观察响应的官方价格附件 r3，不更改 SDK 默认请求档位或准入预留。WSL 离线核对 r2 原记录保留、授权追加、幂等、档位/促销时窗和 token 阈值；07:52:21 通过 `RuntimeBilling.reconcile` 给原请求追加 USD 0.261246。原 Task 累计已知计算费用 USD 0.507426、未知请求 0，账单仍未知。
- **当前阻塞及下一项。** 在相同交还 manifest 上通过操作者入口冻结开发候选，队列已准备最终提交 `c5ff9e1`。实际 Build `build-operation-b173c08682164333ba68a5cd5f019b6f` 在申请宿主资源前被两条 E07d 旧格式意图拦住（`engineering_build_journal_requires_original_installation`）。Hub 业务仍是 accepted，未产出三角色制品或正式报告；G01e 未合入/完成，G01f 未部署。详见 [G01c 原请求](docs/acceptance/g01.md#g01c已固定的提交与未启动的构建)。下一项是由安装负责人提供符合 §1.1 的执行存储或已登记独立 Runner，不换 ID 重发同一构建。G01f 另缺新交付绑定和独立存储。
- **按用户要求暂停。** 原工作流已是 DBOS `ERROR`，SDK 不通过 `resume` 恢复它；下次先评审原业务 Operation 的受控恢复/未启动收尾。07:57:08Z 前已核实本轮启动的 G01 服务停止、数据库容器退出、持久卷保留；Task 业务仍为 active。模型请求已停止，旧安装数据及用户原有未跟踪文档保持不动。[下次入口](docs/acceptance/g01.md#暂停交接)

## 2026-12-03：G01b 构建配方范围与预检反馈

- **起点与范围。** 从 `dev / 9fd1dd9` 修复 G01a 冻结候选的构建预检：仅扩大便签参照配方对既有 OpenAPI 快照和前端首页的支持，并向工作项面板和开发 Agent 公布同一份可改路径。候选身份、权限、依赖锁、迁移、受控配方及正式验收资产保持原边界。原 Task 的交权、返工和实际构建另行取证。
- **已实现。** 前后端候选读取、工作项能力投影和 `build.request` 工具说明共用[九个可改路径](packages/contracts/p1/reference_build_scope.py)。面板区分配方已登记和候选预检；已知预检失败在入队前返回 `rejected` 与固定原因码，Run 时间线也显示该码，不转发异常详情。Hub 摘要新增可选字段 `build_candidate_mutable_paths`，缺省为空；HTTP 修订仍为 `p1-hub-api-r4`，请求参数、数据库与工作流不变。[运行说明](docs/development/p2-runtime.md)
- **WSL 定向验证。** Ubuntu 24.04 / Python 3.12.13，UTC `2026-12-03T06:47:54Z`。从 A00c 的 `reference-base.bundle` 和 G01a 保存的两份未截断差异重建文件与冻结提交，重算的 Git 身份与原候选 `c417e0c5b712198354850f05183da1928ea8d40d` 完全一致。该候选通过实际 `prepare_build`；在内存中把首页标题改成「便签交付 · A00c」也通过，前端清单摘要随之变化，后端及受控配方不变。改动后的文件作为固定参照读取仍被拒绝。分别改后端锁、迁移、前端锁、前端应用、前端 Dockerfile 或新增后端文件，Worker 预检逐一返回预期拒绝码。另经隔离的 Worker/Gateway 调用核对已知拒绝未受理构建、未知异常仍屏蔽；单轮时间线只投影约定的原因码。离线回放方法：`PYTHONPATH=. .venv/bin/python -B .thesis-work/g01b-build-scope.py`（SHA-256 `3df8ee58fef68a966199958d15ceef393eb103815d830027868f1cd5a48acae5`）。
- **契约与界面。** WSL 的 `scripts.p1.check_public_contracts` 核对三份 OpenAPI 快照通过；Windows 的 Agent 类型生成核对、`npm.cmd run build` 通过。用 G01a 工作项摘要在 Windows 渲染 React 组件，确认已登记时显示路径和预检提示，旧摘要或不可用时不显示清单。跨端定向验证不包含原生 Tauri 人工验收。
- **阻塞与下一项。** 本次源码修复无阻塞；未更新 G01a 原安装、续跑 Task、请求模型或启动 BuildKit。继续 G01b 时，在原安装使用同版修复，沿原操作核对保留的开发环境占账，再进行人工交权、交还和返工。

## 2026-11-28：G01a 同版集成安装与原生 Desktop 启动单 Agent 任务

- **起点与范围。** 固定同版提交 `dev / 27901520f2aa1db32d3d33b775855dbb6ec91773`（软件 `0.30.0`、工作流 `cloudhelm-hub/0.7.0`、迁移 `0023_d04_runner_channel`、Hub HTTP `p1-hub-api-r4`），工作树原有未跟踪的用户文档 `docs/architecture/2026-11-28-hash-necessity-review.md` 保持不动。本轮完成 G01a 剩余两步：WSL 隔离空库与宿主/模型集成安装、同提交 Windows 原生 Desktop 构建与经实际原生窗口提交并启动 A00c Task 与首轮 Agent Run。
- **已完成（G01a 交付）。**
  - **WSL 同版集成安装。** 在 `/home/cloudhelm/.local/state/cloudhelm/g01/source` 独立检出 `2790152`，锁定 Python `3.12.13` / DBOS `3.2.0` / PydanticAI `2.55.0`；新建空库 `cloudhelm-g01`（PostgreSQL `16.13`，`127.0.0.1:55831`）并受控初始化为 `installation_id=c2761f3979a84f8a80c45baba84a8459` / `0023_d04_runner_channel`。共享宿主沿用既有资源池 `p14-d86ce88d099c-pool`、双 Runner（`e07d-p14-storage`、`e07d-p14-build`）及原存储占账 `e07d-p14-owner`（未改写旧占账）。API 与 worker 统一启用 `CLOUDHELM_AGENT_MODEL_NAME=gpt-6.2-sol`，worker 读取受保护密钥文件并于 UTC `08:01:23.098042Z` 报告 `ready`。创建用户 `g01-owner`、项目 `g01-notes-r4`（原 `g01-notes` 在共享存储已有旧安装导入登记，按保护规则拒绝覆写）、授予开发角色并完成受管便签源码导入 `source-import-ddf5546f4ef745fabf3497c9393add16`（基准提交 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`，与 A00c 固定输入一致）。
  - **Windows 同版原生构建与操作。** 同提交通过 `generate-agent-contract.mjs --check`、`npm.cmd run build` 与 `cargo build --features custom-protocol --locked --offline`（Tauri `2.12.5`、WebView2 `154.0.4258.62`）。UTC `08:08:48Z～08:09:52Z`，经真实原生窗口（`.thesis-work/g01a/desktop_start_task.py`）连接 `http://127.0.0.1:19280`，按用户确认预算（Task 上限 **5 USD**，Session 时长 **300 秒**、输出上限 **128000 token**、单次预留上限 **4.0 USD**）创建并启动 Task `52f9b256e2464fc0b09ea72581585805`（对应 A00c 零预算草稿 `f573e978047e415ea084e25c3de0d720`），固定工作项 `30e371430b1c4c03bea09b64a0a7fbb8`、Session `agent-session-41d0b0c054f54005839b9866114557c7` 与首轮 Run `agent-run-41d0b0c054f54005839b9866114557c7`。原生面板实测展示预算、8 项阻塞、工作项能力投影、15 次累计请求（验证已移除旧固定限次）、实时计算费用（`0.018392 → 0.0748996 USD`）及待续接等待。
  - **自动续接链实测。** 桌面退出后 worker 在 `08:09:52Z～08:12:17Z` 经原等待自动完成两轮续接：开发环境就绪（`dev-env-5b31362ba66846e894a3437d5ab9852b`）、修改 `backend/app/routes.py` 与 `backend/openapi.json`、刷新环境并完成两项开发自测 `workspace.check`、冻结首个物理候选 `candidate-846e78e5fe224f3a84e6d23fb48f8c74`（提交 `c417e0c5b712198354850f05183da1928ea8d40d`）。三轮共 29 次真实 `gpt-6.2-sol` 请求，按 r2 价格合计计算费用 **USD `0.24618`**（未知请求 `0`，账单金额待核对）。`08:18:45Z～08:18:49Z` 已正常停止 API、worker、resource_host 与 PostgreSQL，数据卷及开发环境资源占账 `engineering-resource-99c0523f603de57ae82f64eced13c07713a53a1a` 按原状保留。完整记录见 [G01a 定向记录](docs/acceptance/g01a.md)。
- **验证。** 已完成 G01a 同版集成安装、真实模型出站与原生 Desktop 建任务/启任务/启 Run 实测；改动文档（`docs/acceptance/g01a.md`、`PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`）均通过 UTF-8 与 `git diff --check` 核对。未执行人工交权/交还（G01b）、最终构建与独立验收（G01c）、人测（G01d，本任务未启用）、合入与完成（G01e）或独立远端交付（G01f）。
- **阻塞与风险（交接给 G01b/G01c）。**
  - Run 3 冻结候选后调用 `build.request` 触发 `ProbeFailure("backend_fixed_source_digest_mismatch")`（未在 `WorkspaceBuildGateway.submit` 捕获而记为 `tool_execution_failed`，Session 暂停于版本 3）：原因是受控构建配方 `services/dev-runner/backend_build_inputs.py` / `frontend_build_inputs.py` 当前只允许候选修改 `backend/app/*.py`，未放行 A00c 要求的 `backend/openapi.json`（契约快照）和 `frontend/index.html`（人工交权改 `<title>`）。进入 G01b/G01c 构建前需先评审并调整允许候选修改的受控文件边界，同时把 `ProbeFailure` 映射为结构化工具拒绝码。
  - 宿主账本保留活动开发环境预留 `engineering-resource-99c0523f603de57ae82f64eced13c07713a53a1a`（`e07d-p14-build`），G01b 续跑时应先沿原操作核对或释放该开发环境再触发重型构建。
- **主要文件。** `docs/acceptance/g01a.md`、`PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`（本机隔离方法与脱敏结果存于 `.thesis-work/g01a/`，未入库）。
- **下一项。** 评审并修正受控构建配方对 `backend/openapi.json`、`frontend/index.html` 的候选允许范围及 `ProbeFailure` 工具拒绝映射；随后沿同一安装与 Task `52f9b256e2464fc0b09ea72581585805` 开展 **G01b**（人工交权修改 `frontend/index.html`、旧代次写入拒绝、交还快照与新 Run 消费、返工对照）。

## 2026-11-28：同步过时文档口径与 Desktop 页脚版本

- **起点与范围。** `dev / a999305`，工作树原有未跟踪的用户文档 `docs/architecture/2026-11-28-hash-necessity-review.md` 保持不动。对照当前源码基线（软件 `0.30.0`、迁移 `0023_d04_runner_channel`、工作流 `cloudhelm-hub/0.7.0`、Hub API `p1-hub-api-r4`）修正核查发现的现行文档失配、历史文档现时态边界及 Desktop 页脚硬编码。不改 P0 历史决定原文，不改变业务行为、数据库结构或公开契约。
- **已完成。**
  - 清理 `a999305` 移除请求次数上限后的两处残留说明：`README.md`（同步每轮运行约束与当前 Agent 源码接入范围）、`docs/development/p2-runtime.md`（去除旧请求次数限制残留、旧聚合路由与旧 `0.27.0`/`0.24.1`/`0019` 现时态版本表述，并补全工具能力表）。
  - 修正现行开发与契约入口中的参数/清单失配：`docs/development/p1-hub.md` 与 `infra/p1/README.md`（`cloudhelm_worker` 连接上限 `8 → 10`，后者同步标注 `0001_p1_1 / 0.1.0` 为 P1.1 首版基线并指向当前初始化说明）、`services/hub-worker/README.md`（补 `maintenance` 队列与预览定时任务）、`AGENTS.md`（更新仓库现状与 CI 步骤列表）、`docs/development/checks.md`（`check_public_contracts` 覆盖 Hub/Remote/Runner 三份 OpenAPI 快照）、`packages/contracts/p1/README.md`（工作区单文件上传上限 `32KiB → 48KiB`）、`docs/acceptance/support-matrix.md`（修订日期更新为 `2026-11-28` 并同步 Windows Desktop `0.30.0` 当前范围，不扩大正式验收结论）。
  - 为历史现时态文档标明边界：`docs/implementation/p2-agent.md`、`docs/development/p1-engineering.md`、`docs/development/p2-rework.md`、`examples/desktop-examples.md`、`docs/development/a00-isolated-install.md`、`docs/architecture/2026-11-19-agent-architecture-detailed-design.md`（顶部补注改造前快照性质与 2026-11-28 落地/未开始状态）、`PROJECT_PLAN.md`（底部旧 P1/P2 汇总表注明 2026-10-28 历史快照口径）。
  - 修正 `apps/desktop/src/App.tsx` 页脚硬编码版本号 `CloudHelm 0.8.0 → CloudHelm 0.30.0`。
- **验证。** 已在 Windows 执行定向核对：18 份改动文件 UTF-8 解码检查与 `git diff --check` 均通过；在 `apps/desktop` 执行 `node scripts/generate-agent-contract.mjs --check` 与 `npm.cmd run build`（`tsc --noEmit && vite build`，43 modules，`dist/assets/index-BuvrosCE.js`）均通过。未执行数据库、模型请求、容器构建、Tauri 原生构建或人工验收（本轮仅修正文档口径及前端页脚静态版本字符串）。
- **阻塞与风险。** 无。
- **下一项。** 维持主线入口：G01a 按包含最新提交的同版源码重新固定集成安装，再以用户确认的预算参数从 Desktop 启动 A00c Task。

## 2026-11-28：G01a 移除 Run 的固定请求次数限制

- **起点与范围。** `dev / 707b7b6`。按用户确认调整 [D01 §6](docs/design/01-domain-collaboration.md#6-启动上下文与实际请求) 的 Run 结束条件。当前 G01a 已有安装准备记录，尚未从 Desktop 创建 Task。影响范围为 Run 注册输入、SDK 和服务端限次、公开摘要以及 Desktop 表单与 Hub 配对；逐次准入、计数与费用占账、时限、输出额度、无进展交接继续适用。
- **已实现。** `RunPolicy`、任务启动、摘要及 Desktop 删除次数配置；传输与持久准入去掉限次判断，显式关闭 PydanticAI 的默认请求上限。计数和费用仍来自逐笔账本，摘要和明细的累计计数可超过旧上限；单轮明细和 DBOS 结果各保留最近至多 12 笔引用。Hub/原生 Desktop 配对升为 `p1-hub-api-r4`，Agent 启动命令输入升为 `r2`。软件、业务迁移和 DBOS 工作流应用版本未变。本轮按同版新安装切换；旧 Run、未确认命令和验收证据绑定原版本。
- **定向验证。** WSL Ubuntu 24.04、已锁定 Python 3.12.13/PydanticAI 2.55.0 与临时 PostgreSQL 16.13，运行 `.thesis-work/g01a/request_count_probe.py`（SHA-256 `ff9fb25c1f1dbf7c0e0c172bf7565f2d0786c9280bb4c8b6547bc0b1052c3641`）。用本地 HTTP 夹具与固定上下文、实际 SDK 和数据库准入、费用与收尾路径，同一个 Run 登记并记录 52 笔请求；第 53 次因预留占账触发 `model_budget_exhausted`，没有发送或新登记，Session 保存为 paused。统计为 52 笔未知费用，预留为 52 USD；DBOS 结果及详情各保留 12 笔近期引用，详情标记截断。临时 PostgreSQL 已移除。`scripts.p1.check_public_contracts` 与 Windows `node scripts/generate-agent-contract.mjs --check`、`npm run build`、`cargo check --locked` 均通过。
- **主要文件。** `modules/agent_runtime/{admission,application,context,sdk,task_entry,task_summary}.py`、`packages/contracts/p2/{runtime,task_agent}.py`、Hub OpenAPI、原生契约及 Desktop Agent 面板。规则见 [D01 §6](docs/design/01-domain-collaboration.md#6-启动上下文与实际请求)，操作见 [Runtime 说明](docs/development/p2-runtime.md#task-页面与-http-入口)。
- **未完成与下一项。** 本轮未发真实收费请求，未执行正式 Desktop 原生交互或 A00c Task。G01a 先按包含此变更的提交固定同版安装，再以用户确认的 Task 预算和单次预留上限从 Desktop 启动；未确认的费用参数和原生首轮证据仍待补齐。其他阻塞与风险：无。

## 2026-11-28：G01a 模型安装设置与价格修订 r2

- **起点与范围。** 基线为 `dev / ffc959c`，工作树只有用户未跟踪的 `docs/architecture/2026-11-28-hash-necessity-review.md`，本轮不改动、不提交。G01a 开工核对发现，`key.txt` 配置的模型为 `gpt-6.2-sol`，而 worker 和 Task 启动入口把模型名写死为 `gpt-6-luna`，最小预留也写死了 Luna 的费率。按用户要求先把模型改为安装设置并更新价格表。端点和密钥文件原本已由 worker 环境提供，本轮不改它们的读取方式。未设置模型名时，策略内容、预留下限和计算费用与原实现相同。
- **已实现。** `CLOUDHELM_AGENT_MODEL_NAME` 由 API 和 worker 共同读取，默认 `gpt-6-luna`。API 把它固定进新 Session，续接时发现安装模型已更换则要求新建 Session。worker 在 `ready` 状态输出 `agent_model`，名称不合规时拒绝启动。预留下限改为从价格表读取该模型的长上下文费率。新增[价格修订 r2](packages/contracts/p0/official-model-prices-r2.json)，收录 `gpt-6-luna`（费率与 r1 相同）和 `gpt-6.2-sol`，r1 保留给历史记录。带后台模式或缓存期限选项的请求在准入前拒绝，以保持计价条件成立。价格表未收录的模型没有官方下限，计算费用保持未知。HTTP 契约、数据库迁移、工作流应用版本和软件版本未变。[设置说明](docs/development/p2-runtime.md#启动与上下文) · [P0 决定补充](docs/decisions/p0/admitted-runtime.md)
- **价格来源。** 2026-11-28 读取官方定价页、两个模型页和提示缓存指南。`gpt-6.2-sol` Standard 每百万 token：输入 2.00、缓存读取 0.10、30 分钟缓存写入 2.50、输出 10.00 USD；输入超过 272K 时输入与缓存费率乘 2、输出乘 1.5，按整次请求计。两个模型的上下文窗口均为 1,050,000，最大输出 128,000。Luna 的官方数值与 r1 一致。
- **自动验证。** WSL Ubuntu 24.04、Python 3.12.13 锁定环境执行 `.thesis-work/g01a/model_settings_probe.py`，29 项断言通过：默认值与原公式逐值相同，自定义模型被两端一致采用，不匹配和不合规的名称被拒绝，Sol 的短/长上下文费用和阈值边界与官方费率相符，未收录模型保持未知，六种超出计价条件的请求在准入和发送前被拒绝。该方法不连数据库、不发模型请求，方法 SHA-256 为 `7f95c6df95287ed1f0d2a5807355d0f8a9f0812c8ef29a5244c4fe26441f62c7`。`scripts.p1.check_public_contracts` 和 `scripts.p0.check_decisions` 通过。
- **端点兼容。** UTC `2026-11-28T02:59:04.267128Z` 至 `02:59:09.240085Z`，`.thesis-work/g01a/endpoint_probe.py` 以 worker 的 `run_turn`、同一传输拦截和结构化交接输出，向 `key.txt` 的端点发出 1 次真实请求。请求体 1031 字节，返回模型 `gpt-6.2-sol`、档位 `default`，usage 为输入 251、缓存读取 0、缓存写入 0、输出 29，按 r2 计算为 USD `0.000792`。响应和请求标识齐全，结构化交接解析成功。这次请求在产品预算门禁之外，账单金额未知。密钥只写入 WSL `g01/model/key`（`0600`，67 字节），未显示。
- **未完成。** 自定义模型下的 API 启动、Session 登记和 worker 推进尚未经数据库和 DBOS 实跑，由 G01a 的集成安装取证。Desktop 未涉及。
- **阻塞与风险。** Sol 的预留下限按请求字节计，256 KiB 历史加 64 KiB prompt、输出上限 4096 时约 USD 1.74，单次预留上限须按此填写。兼容端点的实际账单与官方价格计算金额是两项事实。
- **主要文件。** `modules/agent_runtime/provider.py`、`task_entry.py`、`admission.py`、`billing.py`、`sdk.py`；`services/hub-api/runtime.py`、`services/hub-worker/runtime.py`；`packages/contracts/p0/official-model-prices-r2.json`。
- **下一项。** G01a 集成安装：在 WSL 建立空库和单 worker，登记 Runner 宿主与工程存储，从同一提交构建 Windows Desktop。Task 预算和单次预留上限待用户确认。

## 2026-11-28：记录本机模型配置入口

- **已完成。** [仓库开发规范](AGENTS.md#85-秘密费用与持续运维)记录了本机配置文件的位置、三行格式和 WSL Worker 的接入方式。本次只更新开发规范与进度。
- **验证。** 使用 Windows PowerShell 的 `Test-Path`、`git ls-files` 和 `git check-ignore`，确认 `school-docs/key.txt` 存在、未被跟踪且命中 `/school-docs/` 忽略规则。两份文档通过 UTF-8 解码和 `git diff --check`。未读取凭据文件、配置 Worker 或发送模型请求。
- **下一项。** 本次文档变更无阻塞。G01a 仍需在启动前确认实际预算，并核对配置的端点和模型与 Worker 兼容。

## 2026-11-28：D04 接独立 Runner

- **重构起点。** 基线为 `dev / b5f41e2ac5d4303a0596ec8de8aa87fb3be01969`。开工时工作树只有一份未跟踪的用户文档 `docs/architecture/2026-11-28-hash-necessity-review.md`，本轮不改动、不提交。本机构建由 Worker 在同一进程调用 Runner 代码，root 资源控制器直接使用 Hub 的 worker 数据库角色。D04 为独立宿主增加出站执行器通道和不持数据库凭据的本机控制器，只承接固定便签参照的构建。本机同步构建、资源账本规则、构建身份和登记门禁保持原行为。
- **已实现。** 新增执行器通道 `runner/v1`（十个入口）、`chru1_` 宿主池凭据和登记命令、迁移 `0023_d04_runner_channel` 的三张表及 worker 授权。Runner 主机增加不连数据库的 root 资源控制器（`serve-independent`）和出站常驻进程 `runner_agent`。Worker 对交给独立 Runner 的构建只预留和交接，等 Runner 上报后在 Hub 制品库重开三份归档再登记；停止请求写入交接并把原预留置为 `releasing`。已有预留的构建按预留的执行器决定走向，新构建由 `CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID` 决定。构建事实只由 Worker 登记，未新增 DBOS 工作流，工作流应用版本和软件版本未变。
- **分工。** 主会话写三方共用的合约、表、迁移、认证和交接存取以及说明文档，再把 Hub 通道、Runner 宿主、Worker 三块和集成核对分派给四个 Fable 5.2 子代理，文件互不重叠。集成时主会话把已有预留的走向改为按本机登记判断，子代理补了 Runner 在交接关闭前的最后一次上报。
- **自动验证。** 在 WSL Ubuntu 24.04、PostgreSQL 16.13、DBOS 3.2.0 上，通道、控制器和常驻进程以独立进程经回环 HTTP 和 Unix socket 运行。2026-11-27 19:59:34 至 20:00:32 UTC 的线路核对通过正常交接、同身份重投与异摘要/异代次/越池拒绝、运行中停止、受理前停止、受理后重启和通道中断五组。20:17:23 至 20:19:37 UTC 完成一次真实 BuildKit 构建：`ended_reconciled`、退出码 0，三份归档在两端的 SHA-256、manifest 和 config 摘要一致，Worker 登记 `succeeded`，原预留由序号 4 的停止回执释放。三处单方核对、契约快照检查和 D02 停止方法在最终代码上重跑通过。观测值和摘要见 [D04 定向记录](docs/acceptance/d04.md)。
- **未完成。** D04c 未执行。实际独立主机、TLS 和证书校验、`serve-independent` 命令入口、Worker 等待中重启、等待超期、集成候选的源码暂存、真实构建过程中的停止和重启均未验证。人工验收未进行。
- **阻塞与风险。** D04c 需要用户提供实际独立 Linux 主机、它到 Hub 的 TLS 网络路径和安装授权。认证为不透明 token 加服务端 TLS，受控环境决定中的 mTLS 叶子证书未实现。Runner 主机须先按工程说明导入固定基础镜像，常驻进程不代做；未导入时的构建结果未测。Worker 等待期间占用 `engineering` 唯一槽位，最长到原预留期限。`engineering_remote_build.py` 为 322 行，超过 300 行评估线：预留交接、登记和停止三段共用同一组交接读取，本轮不拆。
- **主要文件。** `packages/contracts/p1/runner_channel.py`、`runner-openapi.json`；`modules/execution/runner_auth.py`、`runner_application.py`、`runner_http.py`、`runner_cli.py`；`modules/delivery/runner_tables.py`、`runner_dispatch.py`；`services/dev-runner/resource_host_independent.py`、`runner_host_channel.py`、`runner_hub_channel.py`、`runner_sessions.py`、`runner_build.py`、`runner_agent.py`；`services/hub-worker/engineering_remote_build.py`、`runner_spool.py`；`database/migrations/versions/0023_d04_runner_channel.py`。
- **下一项。** D04c：主机就绪后补 TLS、`serve-independent` 入口和构建过程中重启的核对，再跑一次实际独立构建并在受理后重启执行端。本机主线下一项仍为 G01a。

## 2026-11-20：D03 远端错误处置与原操作重连

- **重构起点。** 开工时工作树干净，基线为 `dev / 4e60ae72f2d6038fadf0fc6220614ae4ed3e728d`。远端客户端将非成功 POST 归为等待许可，轮询和原操作补报还会折叠通道异常。D03 沿用八个 HTTP 操作、原许可及本地和数据库账本，为维护者提供可执行的处置结果。
- **D03a 已实现并验证。** Remote Agent 从有界响应提取固定维护动作，HTTP 200 的等待继续轮询，写入确认核对原消息。Hub 在发送归档前进入已校验的文件上下文，原批准人失权时返回计划核对原因。WSL 回环 HTTP、归档子进程、首装轮询与公开契约快照均通过了定向验证。方法和实际结果见 [D03 定向记录](docs/acceptance/d03.md)，维护入口见[处置说明](docs/development/p1-remote-agent.md#11-根据远端响应处置)。
- **D03b 已实现并验证。** 常驻进程在结果确认断线后，下一轮先按原操作补报 SQLite 账本。在真实 Hub 和两个隔离 PostgreSQL 16.13 实例中，迁移执行 1 次、取许可 1 次，原数据库查询 2 次。暂时移走索引时 Hub 保留未知与绑定，后续步骤和竞争计划启动均为 0。恢复索引并截断一次成功回执后，同实例只补报已有结果，计划及审批数量未变。另用真实 SQLite 和受控 Hub 响应验证了最后一步连续两次丢确认后仍能封账。[方法、时间与输入](docs/acceptance/d03.md#d03b-同一迁移操作在回执丢失后重连)
- **交接。** D03 进行中任务与交付阻塞均无。七份变更 Python 源文件通过 WSL UTF-8/AST 检查。该轮覆盖 WSL 开发组合，正式独立目标交付和整机重启仍按各自环境取证。下一项为 G01a，由单 Agent 闭环负责人用 A00c 输入和已确认预算固定首轮任务。

## 2026-11-20：D02 本机构建的提交、反查与停止

- **重构起点。** `dev / 1f880270c37a1ffbb3f1343f803a9d16bebe4d43`，开工时工作树干净。原 Worker 通过文件是否存在选择执行或恢复，Runner 的构建观察使用固定代次。本轮将原操作、固定输入与实际资源绑定接进本机同步调用，沿用既有业务完成、物理收尾和磁盘占账规则。
- **D02a 已实现并验证。** Worker 以原构建 Operation 找预留，Runner 持久保存固定输入、规范摘要、资源绑定与代次，再同步启动。WSL 中使提交进程在接收后中断，同身份重投累计只调用启动一次。异摘要、异代次及同存储冲突均被拒绝。预留后、启动前收到取消时，取得原资源的未启动回执再登记终态。
- **D02b 已实现并验证。** 本机构建可与控制队列共享存储生命周期锁，按原身份查询或停止。一次实际 BuildKit 构建退出 0，在新进程内复核前端、后端和 PostgreSQL 三份 OCI 归档。另一轮使用真实 Hub、DBOS、PostgreSQL、Runner 账本和 Linux 子进程。停止回执丢失时保留完整占账，另一 Task 两次因冲突被拒。重连后原进程退出，原预留归零、持久存储继续占账，Task 进入取消终态。另验证取消早于预留时物理启动次数为零。固定输入、时间、方法、故障修复及适用边界见 [D02 定向记录](docs/acceptance/d02.md)。
- **代码与检查。** Worker 接线、Task 控制及归档使用既有队列和权限。Runner 执行入口由 402 行调整为 345 行，私有尝试日志 131 行、观察核验 113 行，按实际职责分开。Worker 工程入口 339 行，保留组合职责。13 份变更 Python 文件通过 WSL UTF-8 和 AST 检查。构建的磁盘和进程验证只使用本轮专属资源，原安装的在途操作按原安装核对。[使用说明](docs/development/p1-engineering.md#4-工程入口与本机注册)
- **交接。** D02 进行中任务与交付阻塞均无。真实构建使用独立验证账本，正式宿主登记、独立 Runner、容量及单 Agent 整链分别按相应工作包取证。下一项为 D03a，由交付负责人接入远端错误码及处置动作。增量投入待估。

## 2026-11-20：D01 共享宿主资源准入

- **重构起点。** `dev / 90b95efdb886ae30f090b7927e1f3ab882c09a0b`，开工时工作树干净。原资源命令在池锁内加载全部历史分配，申请存储时还逐笔读取执行器登记。
- **D01a 已实现。** `modules/execution/commands.py` 保留命令重投与池行锁。新命令通过现有唯一键核对原 Operation 和预留身份，只解析本池未释放的 `allocation_json`。存储冲突按占有磁盘的分配关联 Runner 登记，同时匹配后端和完整存储引用。WSL 已核对生成的 PostgreSQL 查询形状。
- **已验证 D01a 查询。** WSL PostgreSQL 16.13 在 6 条有效分配上加入 2048 条已释放历史。新容量查询两次均返回 6 行，原查询返回 6 / 2054 行。异 Runner 同一存储被拒，不同实例修订可预留。已有内存占账 1500 MiB，新申请 2000 MiB，容量 3600 MiB 时准入。加入 200 MiB 未知上界后拒绝。输入预期见 [A00c 操作账本断言](docs/acceptance/a00c/independent-assertions.md)。
- **已验证 D01a 身份。** 在 `0021` 隔离库通过 `ResourceApplication.reserve` 取得原回执，释放前后用同一命令重投均返回原回执。同键修改期限、用新命令重用已释放的 Operation 或预留 ID 均被拒绝，命令、预留、事件和 outbox 计数均未增加。该次 `released` 由带原身份的合成 `closed_unstarted` 回执通过 `ResourceDispatcher.reconcile` 投影。方法为本机 `.thesis-work/d01/identity_probe.py`。
- **D01b 已实现并验证。** `0022_d01_live_reservations` 增加一个未释放预留的宿主池索引。在同一批数据上，容量查询的实际扫描从 2054 行降至 6 行。存储关联改用计数后，同一存储和不同实例修订两组都只扫描有效分配。最终 11 个准入断言通过，同时用正式初始化的 `0022` 新库复核了原回执重投和释放后身份拒绝。方法、执行计划读数、源码与回执摘要见 [D01 定向记录](docs/acceptance/d01.md)。
- **交接。** 进行中任务与 D01 交付阻塞均无。本轮证据覆盖 WSL Hub 和隔离 PostgreSQL 的准入行为，整机容量按 G02 实测。下一项为 D02a，由 Worker/Runner 负责人接入绑定原 Operation 和资源预留的本机构建提交。增量投入待估。

## 2026-11-20：C06 预览入口

- **重构范围。** 以干净的 `dev / cc8bd48d652669f7e77ae8b5c08cf2ceee84823e` 为基线。旧候选表单拼接最近一轮的管理地址。本轮将候选选择与进入已选轮次分开，沿用既有的人测、预览访问和撤销权威。
- **已实现 C06a。** `p1-hub-api-r3` 选项返回符合最终合并、验证和预览配方要求的候选，以及当前账户可用的测试者标识。只有读取权限时该标识为 `null`。Windows 的自助开启入口同时检查启动与进入权限。[选项契约](packages/contracts/p2/preview_environments.py)
- **已实现 C06b。** 指定测试者选定轮次后，原生层在当前 Hub 按准确环境重新核验资格。切轮、离开或撤权时关闭旧窗，迟到的结果按原窗口标识收尾。同一轮从准备进入测试、记录活动或续期都保留原窗。本机关闭、专用分区删除与相关代理断开分别展示。[预览与人测说明](docs/development/p2-previews.md#desktop-与-http-api)
- **代码审查与规模。** 恢复后由 GPT-6.2 Sol（max）核对权限、候选资格、轮次推进与撤销时基，修正了自助指定无资格测试者、列出未合入候选、仅凭可读环境开窗和准备转就绪误关窗等问题。按含空行的物理行计，`useHub.ts` 382 行，预览环境服务 394 行，访问授权服务 420 行。本次复用原服务的事务和授权判定，保持查询、授权与原生生命周期各自的归属。
- **已验证。** WSL Hub/Remote 公开契约快照、Windows 生成类型与内嵌前端的原生构建均通过。实际 WebView2 对两轮候选共开窗 5 次，观察到 5 次关闭及 5 个专用分区删除。见[定向记录](docs/acceptance/c06.md)。
- **同版配对与权限。** 同一份 EXE 从连接页接入 WSL 隔离 Hub，选中历史轮次后只读取该轮环境。实库核对确认未合并候选不出现在选项中，当前指定测试者开窗预检返回 200，历史轮次或非指定测试者返回 409，撤权后返回 403。受控时钟核对确认原截止之后显示超时，换纪元显示时间未知。
- **进行中：** 无。**阻塞与风险：** C06 无交付阻塞。Windows 真实开窗使用固定 HTTPS 输入，独立代理物理断开、可信宿主计时和人工验收仍待正式安装取证。**下一项：** D01a，按 A00c 样例收窄共享宿主锁内查询。增量投入待估。

## 2026-11-19：C05 同步去重

- **重构范围。** 以 `dev / 0373727` 为基线。旧实现每次收到普通批次、回执或手动刷新就启动全项目快照，序号只能丢弃晚回包。本轮合并实际取数，保留现有命令、授权、流和预览边界，按已知影响范围缩小失效范围。
- **已实现 C05a。** [同步入口](apps/desktop/src/useHub.ts)按连接代次及项目合并快照请求，切换流或授权时清空旧投影；Task、Run 和预览状态按通知范围失效。从一次完整快照的游标开始新范围，同范围刷新不推进消费游标。主 Hook 为 381 物理行，仍由同一处协调连接代次、快照、订阅和原生回执；本轮不拆分这些共同状态。用户操作见[客户端说明](docs/development/p1-desktop.md#快照sse-与断线)。
- **C05b 定向验证通过。** [Windows Tauri/WebView2 记录](docs/acceptance/c05.md)绑定前端和原生构建、固定 HTTP/SSE 输入与实际结果。旧峰值 2，新峰值 1；确认一次尾随、消费游标 2 的重连、Task/Run 定向重查、旧范围防回填及原生收窗调用顺序。未重跑 Hub 同步探针（服务端未改），未进行真实预览窗和代理断开验收。
- **进行中：** 无。**阻塞与风险：** 无新增；Run 定向通知的验证使用固定输入，未取得 Hub 产出证据。**下一项：** C06a 固定人测选项合约。增量投入待估。

## 2026-11-19：提交 C05 开工前基线

- 汇集工作树已有的架构文档、`0.30.0` 版本元数据、冷迁移引用注册和预览槽维护入口，作为 C05 开工前基线；将 Playwright CLI 的本机产物加入忽略规则。
- WSL Ubuntu-24.04 的 Python AST 检查覆盖三份改动源码；Windows 核对版本元数据、架构文档 UTF-8 和 Git 差异空白。未执行数据库迁移或预览槽实际维护。下一项：C05a。

## 2026-11-19：替换 Desktop 界面与样式

- **已完成。** 按用户提供的三份文件更新 [App.tsx](apps/desktop/src/App.tsx)、[TaskPanel.tsx](apps/desktop/src/TaskPanel.tsx) 和 [styles.css](apps/desktop/src/styles.css)：工作台支持深浅色切换，任务详情分为概览与控制、Agent 推进和人工测试。样式表 1,221 物理行，保留附件按主题、布局、组件和响应式规则划分的结构。
- **定向验证。** Windows PowerShell 上以现有依赖运行 `npm.cmd run build`，TypeScript 与 Vite 构建通过。逐份核对附件内容，目标文件仅补齐末尾换行；源码差异空白检查通过。未执行 Tauri 原生交互或 Hub 联动验证。
- **原生启动核对。** `2026-11-19T08:22:41Z` 在 Windows 从 `dev / 9a47831` 工作树以 `npm.cmd run desktop:dev` 启动 Desktop（包版本 `0.30.0`），Vite 就绪且 Tauri 调试构建完成，原生窗口显示浅色任务首页。未连接 Hub；未验证任务详情与产品交互。
- **本机 Hub 联调启动。** 在 WSL Ubuntu 24.04 从同一工作树用 `.thesis-work/desktop-hub/serve.py` 启动 API、单 worker 和独立临时 PostgreSQL `16.13 / 0021_p2_work_item_run`（`cloudhelm-p1-d4a701a62b0c`），在该库创建联调项目和会话。Worker 于 `2026-11-19T08:26:07.378027Z` 报告 `ready`；Windows 于 `2026-11-19T08:26:38.268107Z` 从 `http://127.0.0.1:19080` 取得健康响应 `200 alive` 与 OpenAPI 修订 `p1-hub-api-r2`。旧安装未启动或迁移；未执行桌面登录、任务或模型调用。
- **进行中：** 无。**阻塞与风险：** 无新增构建阻塞。**下一项：** 按现行计划推进 C05a。

## 2026-11-19：C04 命令回执

- **重构范围。** 从 `dev / 3ec8f57` 承接 C03。改造前，原生桥和界面各自从 HTTP 正文推断命令是否登记。本轮以原生持久化后的显式 IPC 回执作为展示和清理依据，沿用 Hub 授权、请求摘要、原命令登记及同步边界。
- **已实现 C04a/C04b。** [Rust 桥](apps/desktop/src-tauri/src/bridge.rs)在 [SQLite 日志](apps/desktop/src-tauri/src/journal.rs)提交后发布回执，[界面](apps/desktop/src/useHub.ts)在展示后确认其原键，无回执时继续保留原请求。`useHub.ts` 为 309 物理行，保持连接控制职责，快照合并留 C05。使用方式见[未确认命令](docs/development/p1-desktop.md#未确认命令)。
- **定向验证通过。** [Windows 原生和 WSL 隔离 Hub](docs/acceptance/c04.md)构建并实测：已登记拒绝返回同一回执；撤权和未登记 `422` 无回执，不清原请求；同键异正文拒绝。`202` 回包丢失后重启，原键同正文重投只对应一条 Hub 命令和执行绑定，界面显示“已接收”后才清理。不含业务 worker、物理取消、断电恢复、部署或人工验收。
- **进行中：** 无。**阻塞与风险：** 无新增实施阻塞。**下一项：** C05a 合并同范围的在途快照，撤权先关闭旧范围；增量投入待估。

## 2026-11-19：C03 切换 Desktop 查询

- **重构范围。** 从 `dev / 6a00233` 承接 C02。Desktop 列表只取摘要，打开 Run 时按当前范围请求单轮，删除原生桥和 Hub 的旧聚合入口。保留 Run 启动与续接、工作区差异、查询授权、同步协议及预览隔离边界；版本以配对的 HTTP schema 辨识。
- **已实现 C03a/C03b。** 从固定 OpenAPI [生成 TypeScript](apps/desktop/scripts/generate-agent-contract.mjs)，[Rust 白名单](apps/desktop/src-tauri/src/security.rs)与 [Hub](services/hub-api/routes_agent.py)切到 `p1-hub-api-r2`。删除旧聚合投影、接口与类型。[Agent 面板](apps/desktop/src/AgentPanel.tsx)仅在展开 Run 时查询明细，按当前范围识别迟到响应；展示工作项能力、费用、等待和单轮证据。面板和事实组件为 154 与 75 物理行；现有连接控制只补范围判断，刷新合并留 C05。
- **C03c 定向验证通过。** [Windows 原生与 WSL 隔离核对](docs/acceptance/c03.md)：生成一致、前端与含前端的 Tauri 构建通过，Hub/Remote OpenAPI 快照一致。主窗口折叠时仅发摘要，展开 Run 才取得明细，换 Task 后旧回包不回填；旧路径、旧修订和跨 Task 查询均拒绝。独立 WebView2 无管理 IPC，收窗后专用分区删除。未运行正式预览、真实模型、worker、部署或人工验收。
- **进行中：** 无。**阻塞与风险：** C03 无剩余阻塞。**下一项：** C04a 接入原生持久回执。增量投入待估。

## 2026-11-19：C02 固定 Hub 查询契约

- **重构范围。** 从 `dev / 6162d0a` 承接 B04，保留已有工作树改动。旧 Agent 面板查询在列举 Run 时加载 SDK 历史；本轮拆为不读 SDK 历史的摘要与按归属读取的单轮明细。沿用现有读授权、启动命令、工作区差异、持久历史与费用权威。旧聚合入口保留到 C03 同版切换。
- **已实现 C02a/C02b。** [Hub](services/hub-api/routes_agent.py)提供 `agent-summary` 与 `agent-runs/{run_id}`，使用[固定响应](packages/contracts/p2/task_agent.py)。[摘要](modules/agent_runtime/task_summary.py)读取有界领域投影及费用账本，批量复用 B00 能力事实；[明细](modules/agent_runtime/task_run_detail.py)复用 B01 调用归属，只返回限长摘要及引用。只新增公开读能力，不变更迁移、DBOS 应用或 Desktop；变更普通源码最大 293 物理行。
- **C02c 定向验证通过。** [WSL 隔离 PostgreSQL 和 ASGI 核对](docs/acceptance/c02.md)：摘要读取 SDK 历史 0 次；单轮只取两个固定历史键，保留原调用与 Operation。跨 Task 404、仅 Task 读权限 403，均未读取历史；Hub/Remote 快照一致。未执行原生 Desktop、实际模型、构建或部署。
- **进行中：** 无。**阻塞与风险：** 无新增。**下一项：** C03a 从固定 OpenAPI 生成 Desktop 类型并接入受限原生路由。增量投入待估。

## 2026-11-19：B04 关闭无进展循环

- **重构范围。** 从 `dev / 22808d3` 承接 B03，保留已有本地改动。开发循环此前把每次重新生成的查询时刻计入反馈判重；本轮只修正 `query_operation` 的比较，沿用原 Operation、回执内容、停止规则和预算准入。
- **已实现 B04a。** [Runtime](modules/agent_runtime/development.py)按 Operation 身份、业务状态、执行状态和登记结果比较，排除外层 `observed_at`；完整回执和反馈摘要保留。使用方式见[有界开发循环](docs/development/p2-runtime.md#有界开发循环)。
- **B04b 定向验证通过。** [记录](docs/acceptance/b04.md)绑定 WSL 隔离 PostgreSQL、固定 SDK 响应和实际物化登记。原操作由未知变为已登记时可继续；同结果重复两次后 `agent_no_progress`。费用不足时 `model_budget_exhausted`，没有额外出站、预留或 Run，未知操作仍可按原身份核对。
- **进行中：** 无。**阻塞与风险：** 无新增；未执行真实供应商模型、DBOS worker 循环、公开 HTTP 或原生 Desktop。**下一项：** C02a 定义 Hub 摘要和单轮详情；增量投入待估。

## 2026-11-19：B03 接记名写入和延期

- **已实现 B03a～B03c。** 从 `dev / 93ef5c6` 承接 B02。受控入口按工作项登记 `named-r2`，由[工具声明](packages/contracts/p2/tool_protocol.py)提供 SDK 参数、批次和展示动作；[Runtime](modules/agent_runtime/application.py)复用原文件权限与写入代次、Operation/DBOS 原身份和等待事务。B02 只读与普通 HTTP 启动范围保持原样。Runtime 装配和上下文共分别为 367、312 行（含空行）；新增接线仍归现有职责，未拆分模块。
- **定向验证通过。** [B03 记录](docs/acceptance/b03.md)绑定隔离 PostgreSQL、受管文件、固定 SDK 输入与实际回执。旧代次和非法混批无写入；同提交只登记一次，受理后可继续独立读取。未知不续接，确定结果只续接一次并保留原调用；取消后的回执只归档。B01 固定历史及 Hub/Remote OpenAPI 快照一致。
- **进行中：** 无。**阻塞与风险：** 无新增；真实供应商模型、worker 循环、公开 HTTP、原生 Desktop 未执行。**下一项：** B04a 按原 Operation 的业务状态与证据比较进展，待安排；增量投入待估。

## 2026-11-19：B02 接记名只读工具

- **重构范围。** `dev / d160e03` 只为受控试用 Session 接入已有的 `workspace.read_file`。原分发入口、工作区文件权限和结果语义沿用；不得通过试用入口写入、提交长操作或等待。
- **已实现 B02a。** [工具声明](packages/contracts/p2/tool_protocol.py)为[网关](modules/tool_gateway/gateway.py)、上下文和既有时间线提供参数类型、模型名和展示动作。`named-r1` 固定在 Run 策略中，Session 不可切换协议；SDK 校验后的参数直接进入现有工作区读取。仅内部受控入口可新建试用 Session；普通新 Session、数据库迁移、DBOS 应用与公开契约不变。
- **B02b 定向验证通过。** [隔离 PostgreSQL 与本机 Responses](docs/acceptance/b02.md)实测合法 8 项读 8 次，9 项读 0 次，模型出站后撤权的读为 0 次；工具调用与返回按原 ID 展示，校验重试隐藏原输入。B01 的固定跨轮历史和 Hub/Remote OpenAPI 快照检查通过。实际方法和限制见记录。
- **规模评估。** `application.py` 354 行，仍负责 Run 生命周期及装配；工具参数、协议声明和工作区授权分别在原边界维护，本次不拆生命周期逻辑。
- **进行中：** 无。**阻塞与风险：** B02 无剩余阻塞；真实模型、worker 循环、正式应用或原生客户端未执行。**下一项：** B03a 带写入代次的记名文件命令，待安排；增量投入待估。

## 2026-11-19：B01 接工具时间线

- **范围。** 从 `dev / 3cd93c3` 承接 C01。现有查询只识别 `dispatch_tool`；本轮让查询按 Run 工具协议识别记名动作并保留续接归属。继续使用当前权限、SDK 历史边界和原 Operation，不开启新的执行入口。
- **已实现 B01a。** [Runtime 查询](modules/agent_runtime/task_queries.py)按 Run 的工具协议和[动作声明](packages/contracts/p2/tool_protocol.py)投影调用、返回和重试。续接返回关联原 Run、工具调用 ID 和持久等待中的 Operation；不显示记名调用参数或原始重试内容。现有 `dispatch-r1` 工具结果、数据库迁移、DBOS 应用版本及公开 OpenAPI 保持原样。
- **B01b 定向验证通过。** [固定 SDK 历史和隔离 PostgreSQL 记录](docs/acceptance/b01.md)核对了同轮返回、校验重试、续接归属、原 Run 超出显示范围和历史不变。Hub 82 条、Remote 8 条 OpenAPI 路径与快照一致。
- **进行中：** 无。**阻塞与风险：** 无新增；未执行记名工具注册、真实模型或原生 Desktop。**下一项：** B02a 使用同一声明接记名只读工具，B01 字段交接 C02a。增量投入待估。

## 2026-11-19：C01 拆上下文事务

- **重构范围。** 从 `dev / a5c0c79` 接手；已有本地文件与未提交差异保留。改造前，Runtime 装配期间持有 Task、身份及 Run 相关锁，源码、交还快照与验证资产读取会延长事务。本次只改变上下文的读取和准入边界；原角色权限、SDK 历史及上下文限额、请求计费和恢复身份继续生效。
- **已实现 C01a/C01b。** [上下文读规格](modules/agent_runtime/context.py)固定工作项、登记输入、历史引用、Git 来源和交还/候选读规格。Runtime 在业务事务外读取历史和固定内容，再装配 prompt。[实际请求准入](modules/agent_runtime/admission.py)增加初始装配绑定的复核；后续请求保留逐次授权、版本和预算，并继续核对固定候选。未变更公开 HTTP、数据库迁移或 DBOS 应用版本。
- **定向验证通过。** [C01 记录](docs/acceptance/c01.md)包含 WSL 隔离 PostgreSQL、固定 Git 和实际本机 HTTP 请求。读取时竞争同一 Task 行锁由旧路径的拒绝变为可取得；同一规格重复装配一致。正常场景实际出站 1 次；读规格固定后变更工作项修订或撤权，两种场景的 HTTP、请求账本和预留均不增加。另用隔离夹具核对固定交还差异、后续编辑隔离及脱敏。
- **规模评估。** Runtime 应用 343 行、Worker 工程组装 328 行，继续分别承担 Run 生命周期和 Worker 接线；Context 288 行，读取与装配分别归原模块中的两个入口，组装函数保留同一份 prompt 结构。
- **进行中：** 无。**阻塞与风险：** 无；本轮未执行真实模型、正式应用验收、原生 Desktop 或独立部署。**下一项：** B01a 工具时间线投影。增量投入待估。

## 2026-11-19：B00 固定工作项入口

- **已实现 B00a。** 从 `dev / 1a6a901` 承接 A02。固定新开发 Run 的工作项目标、需求/验收与输入、四类依赖、工作区及写入代次和交还引用；[迁移 0021](database/migrations/versions/0021_p2_work_item_run.py)增加 WorkItem 依赖声明。Task 初始输入与候选、构建、报告的原绑定各自保持。
- **已实现 B00b/B00c。** [启动及续接](modules/agent_runtime/registration.py)使用当前授权、工作项版本、前置证据和剩余费用额度，保留原 Operation 及同事务入队。内部[能力投影](modules/agent_runtime/work_item_capabilities.py)区分可选支持、必需启动条件与人测完成门槛，供 C02 使用。本轮不改公开 HTTP 或 DBOS 应用版本。注册模块 286 行，集中在 Run 准入和登记；Runtime 应用 344 行及预览应用 387 行本轮仅接续接与环境读检查，职责沿用原拆分。
- **定向验证通过。** [记录](docs/acceptance/b00.md)包含隔离 WSL 的空库初始化与真实 DBOS 入队、回滚、重投、权限和依赖拒绝、可选预览及单次续接。Hub/Remote OpenAPI 快照未变。副本已清理；没有真实模型、构建、预览人测、原生客户端或独立交付证据。
- **进行中：** 无。**阻塞与风险：** B00 无剩余阻塞；上述未执行能力留对应工作包。**下一项：** 按[计划](PROJECT_PLAN.md#agent-与跨端架构重构b00-固定工作项入口)执行 C01a，提取 Runtime 的上下文读规格。增量投入待估。

## 2026-11-19：A02 接通固定候选工具

- **已实现 A02a～A02c。** 从 `dev / 4ed1131` 接续 A01。冻结工作区或准备最终集成候选时留存规范清单；[候选 Git 视图](modules/workspaces/candidate_view.py)按登记来源、准确提交、第一父提交和摘要打开，供 [Worker](services/hub-worker/engineering_verification.py)按清单列目录、限长读文本，以及只展开当前差异页。目录和差异页位置与候选和查询绑定。原构建读取保持独立。
- **已实现 A02d。** [验证](modules/agent_runtime/verification.py)与[审查](modules/agent_runtime/review.py)短事务固定 Run 的候选读规格，事务外读取，响应前再核对当前绑定；初始候选目录使用同一读链。未改变公开 HTTP、数据库迁移、工作流版本及报告采纳门禁。Git 对象模块 308 行，新增树遍历与原裸对象读同属一个职责；留存与页视图独立在 116 行的模块。Runtime 应用 337 行，本轮只改候选上下文接线。
- **A02e 已定向验证。** [隔离证据](docs/acceptance/a02e.md)记录 A00b 两份冻结恢复、真实 Gateway 与 Git、四层 InputSet、错误范围，以及目标移动和读中换轮的拒绝。WSL Python 导入和 Git/安全路径 22 项通过，定向分页、内容上限与安全展示检查通过。副本已清理；夹具报告仅用于证明适用性，不登记为产品验收。
- **进行中：** 无。**阻塞与风险：** A02 无剩余阻塞；本轮未执行物理构建、真实应用验收、模型调用、Desktop、部署或旧安装退役。**下一步：** 按[计划](PROJECT_PLAN.md#agent-与跨端架构重构a02-接通候选工具)执行 B00a。增量投入待估。

## 2026-11-19：A01 固定候选读规格

- **已完成。** 从 `dev / 7ef26ff` 承接验证与审查只读工作区候选的接缝。A01a [列清两种来源的权威字段与各层 InputSet](docs/implementation/a01-candidate-read-spec.md)；A01b 在[候选解析](modules/integration/candidate_read.py)按原冻结回执或准确集成尝试返回固定规格。[集成构建](modules/integration/merge_builds.py)复用绑定和登记检查，保留独立的推进准入和原整树读取。改动限于候选来源、尝试和输入绑定。
- **定向开发验证。** 在 WSL Ubuntu-24.04 / Python `3.12.13`，连 [A00b](docs/acceptance/a00b/README.md) 所用的隔离 PostgreSQL `16.13 / 0020_p2_previews`（安装 `69e168a64fe64110a66c4c0d78e7a143`），以只读事务执行 `bash /mnt/e/Project/CloudHelm/.thesis-work/a01/verify.sh`；探针 `verify_candidate_read.py` 的 SHA-256 为 `5be1f250e1d56e4e9b8eaa6fabed29529cff99017f84b220448e51ce1ae8973c`。核对两份 A00b 固定记录摘要；UTC `2026-11-19T05:32:06.290702+00:00` 确认 D1/B0 和 M2/T2 的提交、基线、清单、Git 登记与输入身份准确。旧 M1、错 Task、缺尝试、快照不符均拒绝；用只读查询屏蔽登记结果模拟来源缺失，读侧返回明确错误。原构建输入与冻结记录一致，旧 M1 仍返回 `integration_attempt_not_current`。探针结束关闭本次启动的隔离 PostgreSQL，持久卷保留。
- **进行中：** 无。**阻塞与风险：** A01 无剩余阻塞；尚未接通目录、文件和差异工具，也未执行物理构建、报告采纳或产品验收。**下一步：** Worker 与 Runtime 按[固定规格交接](docs/implementation/a01-candidate-read-spec.md#交给-a02)执行 A02a，按准确 Git 对象列目录页。增量投入待估。

## 2026-11-19：明确 Agent 架构全新安装与退役范围

- **已完成。** [Agent 架构细化方案](docs/architecture/2026-11-19-agent-architecture-detailed-design.md) §1.1、工具和客户端契约及 G03 已统一为全新安装：移除被替换的旧实现，核对停机后清理旧程序和运行数据，不迁移旧数据，不提供旧版兼容。
- **定向核对。** Windows PowerShell 严格 UTF-8 解码、旧版过渡条款检查及 Git 差异空白检查无异常。未执行代码改造、停机、数据清理、部署或业务测试。
- **进行中：** 无。**阻塞与风险：** 无新增。**下一步：** 按现行计划执行 A01a；实际退役由 G03 核对范围后执行。

## 2026-11-19：A00c 固定单 Agent 任务与操作账本样例

- **已完成。** 在 A00a 的 WSL Ubuntu-24.04 / PostgreSQL 16.13 隔离安装 `69e168a64fe64110a66c4c0d78e7a143` 建立项目 `a00c-notes` 和零预算草稿 `f573e978047e415ea084e25c3de0d720`，绑定原便签基准和参照 InputSet。独立验收方先写定成功与失败预期。[固定输入表](docs/acceptance/a00c/README.md)记录交权改动、返工对照、源码和版本、三种操作观察及目标；[独立断言](docs/acceptance/a00c/independent-assertions.md)交接给 D01/D02 和 G01。只读核对 E07d 原构建成功以及 E07c 同一操作的未知和确认停止两个时点；原历史未重放或写入新草稿。
- **定向核对。** WSL 在 A00a 锁定 Python `3.12.13` 上运行 `python -B /mnt/e/Project/CloudHelm/.thesis-work/a00c/freeze_task.py <原存储标识> reconcile`，最终方法 SHA-256 `b0c446728f345588c97dc913635c43611663be4fcbd195728d4687b3fbc490b5`。首次存储只登记工作区用途，原 DBOS 工作流在物理导入前以 `engineering_storage_scope_unsupported` 终止；换为完整用途的专属存储后，受控执行器沿原导入 ID 完成并登记真实 Git 来源，保留原工作流错误。采集探针首次误读未安装为分发包的 Hub 版本，后按原 Task、原来源与原 Git bundle 回读，未新建导入或 Task。UTC `2026-11-19T05:09:49.193215+00:00` 核对草稿 `draft`、修订 `2/0/1`、输入 `valid`、无 WorkItem，确认 Git 目标 SHA、B0 标题、bundle 完整性及断言摘要。单 worker 和隔离数据库已停，持久卷保留。仅清理本次不合格的空存储 `dev-storage-2bf7d4a0f5eb4359850326ce24d08ad1`，实测宿主空闲增加 `536883200` 字节。5 份交付文档的 UTF-8、17 条本地链接、7 份固定资产摘要和 Git 差异格式核对通过。
- **交付目标。** `py -3 -B .thesis-work/a00c/probe_target.py`（SHA-256 `fa3a7ab1bbda27108b428b41ab2f38a15846a289d6ec22a0f4484083cc47b752`）通过原严格 SSH 入口只读核对独立目标的 OS、架构、工具链及原安装身份。UTC `2026-11-19T05:11:28.058536+00:00` 补核原专用 daemon 已停用、旧 mount unit 未启用但当前仍挂载，8 GiB backing 内原 SQLite 主文件与 WAL 仍在。A00c 只选定物理目标；原备份、挂载、数据和运行配置未改动。G01f 须由交付负责人核对旧安装的引用、登记新边界并取得计划批准后再运行。
- **进行中：** 无。**阻塞与风险：** A00 输入已齐；实际模型额度、原生 Desktop、构建资源以及独立交付新绑定和在线许可尚未验证，只阻塞对应验证。未运行模型、人工交权/返工、构建、原生验证或部署。**下一步：** 集成负责人从 A01a 开始，使用 A00b 的固定候选列出两种读取来源的权威字段；D01/D02 与 G01 使用 A00c 的对应输入，增量投入待估。

## 2026-11-19：A00b 固定候选读取样例

- **已完成。** 在 A00a 的 WSL Ubuntu-24.04 安装 `69e168a64fe64110a66c4c0d78e7a143`，使用独立项目 `a00b-notes`、新建 512 MiB 本地 Git 存储和单 DBOS worker，从固定便签参照导入 B0。受控修改并冻结 D1；目标先前移到 T1，实际队列准备 M1。UTC `2026-11-19T04:51:36.665134+00:00` 只追加目标提交 T2，原开发候选和 Task 输入保持不变；同一条目 `retry` 后准备 M2。[输入与预期表](docs/acceptance/a00b/README.md)记录六个提交、实际清单、候选/尝试、构建输入及两阶段检查点；独立验收负责人先冻结[六条断言](docs/acceptance/a00b/candidate-read-assertions.md)，包括同项目错 Task 的拒绝条件。
- **定向核对。** 在 A00a 锁定 Python `3.12.13` 的独立源码检出运行 `python -B /mnt/e/Project/CloudHelm/.thesis-work/a00b/prepare.py <存储标识>`，然后按 T2 的准确 SHA 用 `seal-second` 收集原尝试。方法最终 SHA-256 `6595596051f2c2eb9e5aac4aaf60bab96db99657ccebc408899f91df840c4c09`，仅本机保留。用 `git ls-tree`、`git cat-file`、`git rev-list` 和 `git diff --name-status` 核对实际字节、清单与父提交：D1 无目标文件，M1 有 T1 独有文件；相对 T1、T2 的最终差异均只有同一处排序修改。只读装配两轮构建 InputSet；M2 当前时，旧 M1 构建输入返回 `integration_attempt_not_current`，原尝试及清单保持原值。两轮 Git bundle 和数据库快照已保存，已核对摘要及 bundle 目标引用；数据库恢复未执行。M2 回执于 UTC `2026-11-19T04:53:29.865354+00:00` 归档。
- **过程与边界。** 首次启动时 WSL 时间回拨至原会话签发前，鉴权拒绝；待 PostgreSQL 时钟到达签发时间后复用原会话。第一次 M2 取证未等到队列与尝试均满足预期，后续按原尝试查询终态并续收检查点，没有再提交队列命令或修改产品门禁。单 worker 和隔离 PostgreSQL 容器均已正常退出，保留持久卷。交付核对五份 Markdown 的 UTF-8、差异格式、样例本地链接及记录与回执的一致性。候选 Gateway、报告采纳、错 Task 运行、物理构建、模型请求或原生/人工验收均未执行。
- **进行中：** 无。**阻塞与风险：** A00b 无阻塞；真实构建 Runner、原生联调及独立交付目标仍待对应工作包。**下一步：** 执行 A00c，固定单 Agent 任务、人工交权及返工、成功/停止/结果未知操作和实际可交付目标；A01a 等待 A00c 完成，增量投入待估。

## 2026-11-19：A00a 记录基线、建立隔离安装

- **基线。** 开发分支 `dev`；起点、原 `origin/dev` 均为 `b226022483fcc3c4c98f22c3a8faba1fb0b4c696`。执行依据为本机架构细化方案 §10.1，文件 SHA-256 `7078d0c9c8548e2ebd8f76adf74d678df352280635022fe0746107287b283370`。开始时已有计划表格排版、Hub/Windows Desktop 与锁文件的 `0.30.0` 调整、`0020` 冷启动导入、Runner 预览登记及配套说明，以及未跟踪的两份架构稿和 Playwright 本地目录。原改动保留；独立检出使用 `0.29.0` 和原 `uv.lock`，只复用两行已存在的冷启动导入（`0020_p2_previews.py` 的 Git blob `866cc2065ac991fdee55f75bdaf282a61f47f76b`）。
- **新安装。** 源码、Git 和运行状态在 WSL Ubuntu-24.04（Linux `6.18.33.2-microsoft-standard-WSL2`、Git `2.43.0`、Python `3.12.13`、uv `0.11.29`）。通过本机 Docker `29.1.3` 和 Compose `2.40.3` 在独立项目 `cloudhelm-a00a` 启动 PostgreSQL `16.13`；固定镜像继承 [P1 Compose](infra/p1/compose.yaml)，新增[持久卷覆盖](infra/p1/compose.isolated.yaml)。连接配置只引用 WSL 私有目录中的 `0600` 文件。Windows 已核对 Node `24.13.0`、npm `11.6.2`、Cargo `1.97.1`、WebView2 `154.0.4258.62`；本步未构建或运行原生 Desktop。
- **定向验证。** WSL 独立检出执行 `uv sync --locked --offline --python 3.12.13`。用本机忽略目录 `.thesis-work/a00a/prepare.py` 配置角色；`database.manage status` 先返回 `not_initialized`，`initialize --operation-id a00a-initialize-b226022483fc` 在 UTC `2026-11-19T04:37:24+00:00` 前返回 `ready`，安装 `69e168a64fe64110a66c4c0d78e7a143`、迁移 `0020_p2_previews`、工作流 `cloudhelm-hub/0.7.0`、DBOS SDK `3.2.0`。Compose 停启后状态及安装身份相同，实际库中 Task 和项目均为 0；持久卷为 `cloudhelm-a00a_postgres-data`。跨 WSL 会话首次启动因数据库容器已退出返回 `database_unavailable`；改在同一 WSL 会话先启动 Compose 并等待健康，再运行 `.thesis-work/a00a/smoke.py`，UTC `2026-11-19T04:39:31.120576+00:00` 获得同一安装的单 worker `ready`，API `GET /health/live` 返回 `200` 和 `alive`。随后两进程退出，API 端口关闭，保留新库和持久卷。后续启动见[隔离安装说明](docs/development/a00-isolated-install.md)。
- **旧安装清理。** 按用户授权，确认旧容器已退出、对应端口无监听且网络无端点后，于 UTC `2026-11-19T04:39:00+00:00` 定向移除 Compose 项目 `cloudhelm-p1-b18622aa0ebd`、`cloudhelm-p1-e083a074a0d0`、`cloudhelm-p1-04fbf3c95167` 的三个容器、三个空网络，以及 `p1-fixtures` 下 `instance-ni1ope1q`、`instance-bq60y_sz` 的临时材料。`instance-cgn51uei` 仅清理连接配置、会话文件和闲置 socket，保留七份 E07d 证据。核查旧容器和网络已不存在；仍引用的制品 backing、旧资源账本、未确认归属的数据及外部交付目标均保留。
- **文档检查。** 四个交付文件均为有效 UTF-8，新说明引用的六个本地文件均存在。本机安装和旧实例清理脚本保持在忽略目录。
- **进行中：** 无。**阻塞与风险：** A00a 无阻塞。Runner/受管 Git 存储、原生联调和实际独立目标尚未配置或验收；无模型请求、真实构建、预览、远端部署或业务验收。**下一步：** 集成与独立验收负责人执行 A00b，使用隔离库和新 Git 来源固定目标独有文件与目标再次移动的样例；A00c 和 A01a 未执行，增量投入待估。

## 2026-11-19：R04 与 R05b 出口核对

- 已实现：[工作区](modules/workspaces/operations.py)、[构建](modules/delivery/queries.py)、[资源](modules/collaboration/resource_facts.py)先用原回执认定收尾，只有未收尾操作计入上限；[远端轮询](modules/delivery/remote_application.py)先筛当前目标、绑定和适用批准，保留原在途操作的核对路径。无新迁移、依赖、HTTP 路由或工作流版本。远端轮询仍在同一函数内管理候选筛选和原预检，避免拆开当前事务的读取逻辑。
- 定向开发验证：[出口记录](docs/acceptance/p2/p2-r05b.md)保存 WSL Ubuntu-24.04、Python 3.12.13、PostgreSQL 16.13 的固定方法与输入。四项查询用超过 128 条收尾或无关历史和当前操作核对通过，缺失、冲突或过时事实仍按各自门禁处理。真实 Hub ASGI 先返回 `writes_unsettled`；补入同身份停止夹具后，Task 版本 `12 → 13`、控制修订 `0 → 1`，只生成一份完成报告。回执重投与完成后拒绝新构建均通过。未改写 E07d 原 Task，隔离实例已清理。本次 8 个文件的 UTF-8、4 个 Python 模块的 AST、28 个改动涉及的本地链接及差异格式核对通过。
- 进行中：无。阻塞与风险：正式 P2 出口未通过，P3 保持等待。E07e/E04b 未执行；真实全链、批准部署和两档容量证据仍有缺项。现有分项及用途见[出口核对](docs/acceptance/p2/p2-r05b.md#阶段出口核对)和[支持矩阵](docs/acceptance/support-matrix.md)。未重跑构建、模型、正式预览、真实部署、容量或历史套件。下一项由基础设施与独立验收负责人确认合格预览安装及固定输入，再执行 E07e 和 E04b；其余缺项按出口记录责任推进，投入待估。

## 2026-11-19：R05a 工作项接受入口

- 已实现：[工作项接受命令](modules/collaboration/work_item_acceptance.py)和 [Hub HTTP 入口](docs/development/p2-verification.md#查询与选择)。在现有授权和 Task 事务内核对 Task、控制、输入及工作项修订，消费准确的已选、已合入正式报告和最终 InputSet；接受证据、工作项、Task 新版本、命令与事件同事务提交。完成检查继续逐项重查证据与剩余门槛。数据库迁移、工作流应用和旧报告引用保持原样。
- 定向开发验证：WSL Ubuntu-24.04、Python 3.12.13、业务迁移 `0020_p2_previews`。从 [E07d 原库](docs/acceptance/p2/p2-4-02-e07d.md#有权审查与合入)只读导出逻辑副本，用实际 Hub ASGI 和 PostgreSQL API 角色执行 `PYTHONUTF8=1 PYTHONPATH=. .venv/bin/python -B .thesis-work/r05a/verify.py`（SHA-256 `0302dc333afd4f9b89dce4cc9cb2fe81a039cfd6d676927746d0cf9277878a29`）。沿现有 HTTP 先选用原通过报告 `verification-c715717fc94048cea6771ed96695de9e`，再接受真实合入 `59e331eb19417ccf02f47d093e9ed99b36370f32` 的工作项：`submitted/r7 → accepted/r8`，Task 版本 `18 → 19`。原命令 `5465c98b43ad4e0c8dd638955f5466af` 同键重投返回同一结果，事件与 Outbox 各一条；同键异文、无认证、过时工作项修订、未提交项、错误报告/输入和失效输入均拒绝。失效后保留历史接受，旧证据再次阻止完成。副本于 UTC `2026-11-18T16:49:51+00:00` 前已清理，原 Task 未写入。
- 完成门槛：E07d 另一必需项 `a6e8d035a6f54ce59d3daadd50cffc08` 仍为 `blocked / capability_not_enabled`；Task 继续 `active`，未生成完成报告。Hub 82 条路径及 Remote 8 条路径的 OpenAPI 快照核对通过。本步未重跑构建、正式验收、原生预览、部署或容量测试。
- 进行中：无。阻塞与风险：R05a 无剩余阻塞；P2 出口未验证。下一项按[计划修订 92](PROJECT_PLAN.md#p2-退出前处理的门禁与历史查询)处理 R05b 所需的 R04 和 E04b，E07e 仍须满足预览准入后取证。增量投入与剩余工作量待估。

## 2026-11-19：移除 E06c 当前宿主补证任务

- 已完成：按用户决定移除本机 WSL/Windows 的可信计时补证任务。[计划修订 91](PROJECT_PLAN.md#两轮审计后的执行顺序)将 E06c 收口为已交付的计时接线与定向开发验证，并同步[开发记录](docs/acceptance/p2/p2-4-02-e06c.md)、[开发说明](docs/development/p2-previews.md)和[支持矩阵](docs/acceptance/support-matrix.md)。
- 进行中：无。阻塞与风险：无阻塞下一项。本机组合不列入本轮正式预览支持，E07e 未执行，现行产品准入规则继续适用。下一项为 R05a 工作项接受入口。
- 验证：五份文档的 UTF-8、21 处改动涉及的本地链接及 `git diff --check` 均通过。本次未改产品代码，宿主正式取证、原生或业务验证未执行。

## 2026-11-19：E07d 人工批准及项目内合入完成

- 已完成：[E07d 审查与合入](docs/acceptance/p2/p2-4-02-e07d.md#有权审查与合入)。UTC `2026-11-18T16:07:49.308553Z`，授权审查人的本地交互确认生成 `merge-review-0dcd1a8d493b45c2b99dbd1a5d660f27`，精确批准最终集成提交 `59e331eb19417ccf02f47d093e9ed99b36370f32`、原尝试及通过报告 `verification-c715717fc94048cea6771ed96695de9e`。当前输入、目标旧 SHA 和同一报告核对通过后，走项目合并队列执行有条件的 Git 更新。
- 验证和实际结果：WSL Ubuntu-24.04 的同一取证安装，使用实际队列 API 和受管 Git 查询核对原合入命令 `08627367fe3c44d8a2247993ed79de5f`。UTC `2026-11-18T16:09:17.925767+00:00` 已确认队首 `merged`、Git 尝试 `applied`、目标引用等于上述精确提交；合入后原报告仍可用。主要文件为[计划修订 90](PROJECT_PLAN.md#两轮审计后的执行顺序)和 E07d 证据记录；本步未重跑构建、独立验收、原生客户端或远端部署。
- 进行中：无。阻塞与风险：E07d 无剩余阻塞，E07e 未执行。当前安排见[计划修订 91](PROJECT_PLAN.md#两轮审计后的执行顺序)。

## 2026-11-19：正式验收生成中文可读报告

- 已实现：[正式生成入口](modules/integration/verification.py)自动产出中文结论和完整 Markdown；[中文检查说明](modules/integration/reference_report_words.py)逐项对应冻结的 50 个 HTTP 断言。显示场景、判定和通过标准，分别说明失败、缺项及完整性问题；对已失效报告保留原结论并提示复核。验证角色输出中文结论和可读版路径，报告的原 JSON、证据和批准门禁保持原契约。生成和读取入口见[验收说明](docs/development/p2-verification.md#查询与选择)。
- 定向验证：WSL Ubuntu-24.04 的 E07d 隔离 Hub 实际读取原通过和缺项报告。新 Markdown 接口未认证返回 401，有权限时返回 UTF-8 Markdown；原通过轮展示 50 项中文判定，缺项轮展示 46 项通过和 4 项缺少结果。原 JSON 与既有导出一致。按原命令及摘要重投正式生成，返回同一份证据和同样的 Markdown，未重跑验收。单项失败和历史通过但需复核的展示用在内存中调整的报告视图核对，不改业务记录。`scripts.p1.check_public_contracts` 核对 Hub 81 条及 Remote 8 条路径的 OpenAPI 快照一致。
- 进行中：无；同一取证安装已加载更新的 API，空闲 Worker 于 UTC `2026-11-18T15:58:44.914989+00:00` 确认就绪。阻塞与风险：E07d 仍待人类审查，尚未合入。下一项仍是取得对同一报告的批准后重查输入和目标引用。此次变更未重跑模型、容器构建或业务验收，也未改写用户先前打开的报告文件。

## 2026-11-18：E07d 固定最终集成提交并完成正式验收

- 按用户授权移除 E07c 旧受管存储及其中的失败构建数据。原构建保持 `failed`，原 `seq=4 / stopped` 回执保留；UTC `2026-11-18T14:35:25.259421+00:00` 确认实际回收 16 GiB，旧存储预留 `seq=5 / stopped`，剩余占账为零。旧 Hub 库未恢复，未迁入旧业务事实；新取证库和新存储通过正常入口建档，仍使用同一实际宿主池。
- 已实现：[后端基础镜像读取](services/dev-runner/offline_images.py)支持固定 Python OCI 原索引离线核对，缺失沿用原查询，存在但不安全或摘要不符时拒绝。冷启动首次构建在工具链拉取阶段超时，已沿原操作确认停机及 `failed`；准备本机固定 BuildKit、Python 和 PostgreSQL 后，实际构建最终集成提交 `59e331eb19417ccf02f47d093e9ed99b36370f32` 成功，前后端和 PostgreSQL 的制品内容及加载身份核验通过。固定候选 `fixed-candidate-957ae7aceeea4a5cab4b2b31d8fd8912` 的来源、执行和内容证据都仍适用。
- 已验证：第一轮独立验收因 WSL UTC 回拨，顺序门禁拒绝登记后续阶段，保留 46 项通过的缺项报告和原清理回执。新轮次在真实时间顺序满足后，用同一制品和原独立资产完成四阶段 50 项，含实际重启后端与停止候选 PostgreSQL；后端 `/devmarker` 实测 HTTP 200 和 `{"marker":"p2-a11-r1"}`。UTC `2026-11-18T15:11:12.404687Z` 归档 `verification-c715717fc94048cea6771ed96695de9e`，当前 `valid / usable=true`。验收实例已清理，两端仅剩新受管存储的 16 GiB 保留占账。
- 进行中：E07d 等待有权人类对原队首、最终提交和同一报告提交审查；隔离 Hub、Worker 和制品仍可查询。阻塞与风险：批准尚未取得，受管 Git 合入未执行；E06c 的宿主可信证明仍缺。下一项是取得批准后重查队首、当前输入和目标 SHA，再按原身份合入并核对目标。E07e、正式预览、原生与部署未执行。
- 主要文件、方法和证据：[计划修订 88](PROJECT_PLAN.md#两轮审计后的执行顺序)、[镜像准备说明](docs/development/p1-engineering.md#43-固定前端基础镜像)、[E07d 记录](docs/acceptance/p2/p2-4-02-e07d.md)。验证使用 WSL Ubuntu-24.04 的新隔离 PostgreSQL、受管 Git/容器和固定独立 HTTP 资产；另以禁用 Registry 的定向检查确认本地 Python 索引和原 amd64 摘要。Windows 检查六份交付文件的 UTF-8、改动 Python 的 AST、新记录的本地链接、暂存范围和 `git diff --cached --check`，均通过；私有方法和运行数据未入库。投入与剩余工作量待估。

## 2026-11-18：E06c 预览可信计时接线

- 已实现：[BOOTTIME 证明与上界](modules/workspaces/preview_timing.py)核对 Linux 启动、时钟源、休眠计数及可信根的实时连续性。Hub 的手动撤销和 API 环境停止使用同一计时纪元，按原提交前锚点和确认接收读数核对 10 秒；[代理](services/hub-api/preview_proxy.py)独立按剩余控制间隔限时轮询，先封入口再关两端流，回执保留首次失败及关闭上界。失信后拒绝新签发和转发，旧撤销保留原截止。HTTP 契约、迁移和工作流版本未变；[安装说明](docs/development/p2-previews.md#可信计时)已同步。
- 定向开发验证：UTC `2026-11-18T14:01:03.451387+00:00`～`14:01:41.482975+00:00`，在 WSL Ubuntu-24.04 运行 `PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/e06c/verify.py`。隔离 PostgreSQL、真实 TLS 和三条 SSE，时钟证明及候选准入为夹具。控制查询超时后，封入口和首次失败至关流的夹具上界为 2504/2 ms；Hub 按 958 ms 确认为 `effective`，故意迟收的一组按 11758 ms 确认为 `effective_late`。证据失效的一组两端关闭且有物理确认，保留 `pending_time_unknown` 和原截止。Hub 80 条及 Remote 8 条路径的 OpenAPI 快照一致。环境、输入摘要和限制见 [E06c 记录](docs/acceptance/p2/p2-4-02-e06c.md)。
- 范围评估：代理 483 行，控制计时、封入口和登记连接共享单个监听事件循环，本轮保持在原模块；物理观测仍归传输模块。授权与环境模块分别为 417、368 行，仅调整计时及失信门禁。
- 进行中：当轮无在运行的验证。实际限制：本机 Windows 会话无权读取 HCS 生命周期及 Hyper-V Compute 事件，且未取得当前 BOOTTIME 误差、速率及暂停连续性依据；当轮未执行宿主暂停、正式候选、原生客户端或六组验收。后续按计划修订 91 移除本机补证任务。

## 2026-11-18：R03e 人测续期使用同一就绪基准

- 已实现：[人测命令](modules/integration/human_tests.py)和[预览环境](modules/workspaces/preview_environments.py)在服务与访问授权均就绪、指定测试者确认时使用同一个数据库 UTC 时间。会话初始期限为确认后 4 小时；环境上限取确认后 6 小时与原有效租约截止中较早者。剩余租约不足 4 小时不能开始，能覆盖完整 6 小时才可续期一次。拒绝续期不改变原会话期限，原租约及已签发授权不刷新。已同步[预览与人测说明](docs/development/p2-previews.md#使用入口)。两模块分别为 331、365 个物理行，本次调整集中于就绪和续期，不拆分其他职责。
- 定向开发验证：WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`），隔离 PostgreSQL `16.13 / 0020_p2_previews`。运行 `PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/r03e/verify.py`，加 `--baseline` 加载 `2559235` 的人测和环境模块，方法 SHA-256 `1115c1ab4d1776504cba786d088c72b2f9f9359a73f0ade1a85c151f93123156`。复用 [P2.4-01](docs/acceptance/p2/p2-4-01.md) 的候选与正式报告准备，运行实际人测、授权和资源预留命令；候选来源、合并准入和 Runner 就绪事实为夹具。首次准备因夹具缺少资源申请权限在续期前退出；补齐仅限夹具的授权后完成两轮。
- 结果：基线于 UTC `2026-11-18T12:23:58.670532+00:00` 复现，先就绪、再签发授权、后确认时，原租约足够而较早的环境截止导致误拒绝。修复轮于 UTC `2026-11-18T12:24:26.733772+00:00` 通过：足额组期限从 `16:24:24.655782Z` 延至 `18:24:24.655782Z`，再续被拒绝；原租约到 `18:29:24.085559Z`。不足组原租约到 `17:29:25.144852Z`，无法覆盖就绪后 6 小时，续期被拒绝且保留会话原期限 `16:24:25.348562Z`。两组原预留记录前后一致，隔离库已清理。
- 交付检查：R03e 文件 UTF-8、Python AST 和本次差异格式通过；WSL `.venv/bin/python -X utf8 -B -m scripts.p1.check_public_contracts` 核对 Hub 80 条路径和 Remote 8 条路径的 OpenAPI 快照一致。无需更改 HTTP 契约、数据库迁移或工作流版本。
- 进行中：无。阻塞与风险：本轮未运行实际 Runner、原生客户端、可信计时或六组正式验收；E07d 的取证安装前置仍待核对。计划修订 86，下一项为 [E06c](PROJECT_PLAN.md#两轮审计后的执行顺序)，E07d 可独立准备取证安装前置。

## 2026-11-18：R03d 撤销确认逐项推进

- 已实现：[Hub 预览代理](services/hub-api/preview_proxy.py)先封闭待撤销授权，再由单个后台任务逐条上报本轮已关流的授权。每条失败或超时后继续处理下一条，控制轮询不等上报；下一轮沿原授权及代理启动身份重投同一物理回执，不延长原截止。已同步[预览说明](docs/development/p2-previews.md#受保护访问)。代理共 430 个物理行，本次只调整同一职责内的上报调度。HTTP 契约、数据库迁移和工作流版本不变。
- 定向开发验证：WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、Uvicorn `0.54.0`、httpx `0.28.1`），隔离 PostgreSQL `16.13 / 0020_p2_previews`、实际回环 TLS 和两个 SSE 流。运行 `PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/r03d/verify.py`，基线加 `--baseline` 加载 `97f8f1d` 的代理。方法 SHA-256 `492b4e123c7eb298b41b2cec245dc179c8f3f5f1dd4309832091acbb375ea19a`，复用 [E06b 的隔离准备](docs/acceptance/p2/p2-4-02-followup.md#方法与清理)，候选和准入仍为夹具。早期两次准备分别因夹具请求头和中间件定位问题退出，未进入撤销故障场景；以下为修正后同一方法的结果。
- 结果：基线于 `2026-11-18T12:07:47.033464+00:00` 复现，两条 SSE 均观察到客户端断流和上游关闭，登记均归零；第一条上报失败三次，第二条零次尝试。修复轮于 `2026-11-18T12:08:24.333294+00:00` 通过，关流结果相同；第一条回执连续失败（含一次调用超时），保留本机关闭事实及待确认，第二条已写入该代理的独立确认。解除故障后，第一条用同一物理回执完成第 4 次尝试；两条各有一个确认，原绑定、撤销修订、代理启动身份和截止均不变。缺可信计时，两条仍为 `revoking/pending_time_unknown`。两轮隔离库和监听均已清理。
- 交付检查：四份变更文件 UTF-8、代理 Python AST 和本次差异格式核对通过。
- 进行中：无。阻塞与风险：本轮未测可信计时、独立代理组合、Windows 原生链或六组正式验收；E07d 的取证安装前置仍待核对。计划修订 85，下一项为 [R03e](PROJECT_PLAN.md#两轮审计后的执行顺序)；E06c 可独立准备。

## 2026-11-18：R03c 管理入口与预览查询分流

- 已实现：[Hub 预览代理](services/hub-api/preview_proxy.py)先按启动时已登记的管理 origin 和预览域分流。管理请求和域外未知 Host 进入原管理 Host 门禁；只有预览子域查询环境，继续执行原预览门禁。未配置时保留原路由行为。已同步[预览说明](docs/development/p2-previews.md#受保护访问)。代理共 428 个物理行，本次仅调整入口分流，连接和撤销职责不作拆分。
- 定向开发验证：WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、FastAPI `0.143.0`、httpx `0.28.1`）。`PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/r03c/verify.py` 使用实际 Hub ASGI 中间件和路由，注入预览查询超时及合成环境响应；`--baseline` 加载 `9d47318` 的原代理。方法 SHA-256 `4fcf03c5eedcb576441cd233799b69b3bddc9eab827ed991bcfc30fd75a9626c`。
- 结果：基线（UTC `2026-11-18T11:51:32.379676+00:00`）管理存活请求做一次预览查询并返回 `503`。修复后（UTC `2026-11-18T11:53:09.713968+00:00`），管理 `/health/live` 和票据交付页均返回 `200`，无预览查询；近似域名带转发头、预览域根和错误管理端口均返回 `404`，也无查询。预览子域查询失败返回 `503`，恢复后不存在的实例返回 `404`、已登记实例缺授权返回 `403`。无描述时回环存活及已登记预览的原结果保持。Python AST、交付文件 UTF-8 编码及 `git diff --cached --check` 核对通过。
- 进行中：无。阻塞与风险：本轮未执行真实 TLS、数据库联调或六组正式验收；E07d 的取证安装前置仍待核对。计划修订 84，下一项为 [R03d](PROJECT_PLAN.md#两轮审计后的执行顺序)；E06c 可独立准备。

## 2026-11-18：R03b 显示分区清理结果

- 已实现：[Desktop 主窗口](apps/desktop/src/App.tsx)监听原生 `preview-cleanup`，按窗口标识分别显示分区已删除或清理失败，可逐条关闭提示。提示独立于项目和 Hub 连接，其他窗口的成功不覆盖失败。原生回执、HTTP 契约、数据库及版本元数据未改动；已同步[客户端说明](apps/desktop/README.md)和[预览说明](docs/development/p2-previews.md#api-与安装边界)。
- 定向开发验证：Windows 11 `10.0.26200.9168`、rustc `1.97.1`、Tauri `2.12.5`、Wry `0.57.1`、WebView2 `154.0.4258.62`，沿用工作树现有 Desktop 清单 `0.30.0`。以隔离应用标识 `com.cloudhelm.desktop.r03b` 执行 `cargo build --locked --offline`，Node `24.13.0` 下执行 `npm.cmd run build -- --outDir ../../.thesis-work/r03b/dist`；两项均通过。原生调试程序 SHA-256 `4b2f1f2608f0bdb1622adc1a0242a6cbc2462daa4611621185f949225f9c8b5f`，前端包 SHA-256 `e2ce1d84c57cf06cc732294d109a26259485c80aa8dc7353f76c7b71376b510a`。
- 结果：UTC `2026-11-18T11:41:55+00:00`，`python -X utf8 .thesis-work/r03b/verify.py` 通过，方法 SHA-256 `e2c4a9ac6bf7e8011bb3598e6a4535ddc2602e592cbe990a52c246afc8a4e281`。回环夹具只提供身份和预览公开元数据，窗口、专用分区、删除及事件均由真实 Tauri/WebView2 产生。先以 Windows 独占文件占用第一个分区：窗口已消失，目录仍在，原生回执 `removed: false`，主窗口显示失败；释放占用并清理夹具。第二个窗口关闭后目录实际消失，原生回执 `removed: true`，主窗口显示已删除。开启时两条均未提前显示结果；后一次成功未覆盖失败，关闭失败提示后成功提示仍在。
- 进行中：无。阻塞与风险：本轮未使用真实 Hub 撤销、TLS 预览或固定候选，未执行六组正式验收。E07d 的取证安装前置核对仍待办。计划修订 83，下一项为 [R03c](PROJECT_PLAN.md#两轮审计后的执行顺序)；E06c 可独立准备。

## 2026-11-18：R03a 修复 Desktop 撤销送达

- 已实现：[项目同步](apps/desktop/src/useHub.ts)将快照游标与本机已消费的事件游标分开，普通刷新保留同范围订阅，续订从已消费位置继续。切换项目、流或权限修订变化、订阅需重建或不兼容、授权被拒时请求原生收窗；[人测入口](apps/desktop/src/HumanTestPanel.tsx)在旧打开请求晚到时按窗口标识补发关闭。同步 Hook 310 个物理行，订阅、快照和预览关闭共享连接范围，留在同一模块。HTTP、原生 IPC 和版本元数据未改动；[预览说明](docs/development/p2-previews.md#api-与安装边界)已同步。
- 定向开发验证：Windows `10.0.26200.0`、Node `24.13.0`、Vite `6.4.4`、Edge `155.0.4283.45`，使用工作树现有 Desktop 清单 `0.30.0`。在 `.thesis-work` 执行 `playwright-cli -s=cloudhelm-r03a run-code --filename r03a/verify.js`：以真实 Desktop React UI 驱动合成的双项目快照、`hub-sync` 与预览 IPC，检查实际前端事件列表和发出的关闭命令。夹具 SHA-256 `08c9a202865d00f2e3311314e43141afd5754a8e3952cc85f85784eb789b024e3`；基线用同目录 `vite-baseline.config.mjs` 从 `04c246d` 加载两份旧客户端源码，复现刷新期间撤销 11 被跳过，未发关闭命令且续订从快照 12 开始。
- 结果：修复轮于 `2026-11-18T07:06:32.366Z` 通过。快照请求未返回时已处理撤销 11 并请求关窗，返回快照 12 后续订仍从 11 开始；A → B → A 不保留旧窗，晚到请求收到按标识关闭；同项目权限修订变为 2 时请求收窗并从新范围快照 13 重建。Windows `apps/desktop` 的 `npm.cmd run build`（TypeScript 和 Vite）及交付差异格式检查通过。
- 进行中：无。阻塞与风险：这次确认前端消费与 IPC 请求，未启动实际 Hub/Tauri/WebView2，原生关窗、专用分区删除及六组正式验收未执行；E07d 的取证安装前置核对仍待办。计划修订 82，下一项为 [R03b](PROJECT_PLAN.md#两轮审计后的执行顺序)；E06c 可独立准备。

## 2026-11-18：R02b 封闭失效合入的队首

- 已实现：[合入 Worker](modules/integration/merge_execution.py)持项目锁完成实时证据核对和有界 Git 引用写入。证据失效或 Task 关闭推进时，[Git 尝试记录](modules/integration/git_merge.py)在原启动锁与同一只写一次的引用上持久封闭已确认未启动的尝试，之后才撤回并同事务派发下一条。既有 `reconcile` 可收尾此前卡住的条目；已合入或未知的写入保留原身份。Git 模块 361 个物理行，仍只管理受管 Git 尝试、引用和条件更新，封闭与启动共用记录，保留同一模块。HTTP 契约、迁移及工作流版本未变，[操作说明](docs/development/p2-merge-queue.md#竞争返工与核对)已同步。
- 定向开发验证：在 WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、Git `2.43.0`）执行 `PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/r02b/verify.py`。复用 [P2.3-02 夹具](docs/acceptance/p2/p2-3-02.md#固定输入与方法)，使用 PostgreSQL `16.13 / 0020_p2_previews` 隔离库、真实权限/事务/入队、报告归档与失效、bare Git 及分支条件更新。上游 Workspace 候选回执、构建结果和 HTTP 采集为合成输入，故障点由夹具注入。方法 SHA-256 `55a8679319d3d6b1a3464324971996d6fb8518c710d51334b28d49c98861c594`；`--baseline` 加载 `77410d8` 的两个合入模块，两轮隔离库均已清理。
- 结果：基线在 UTC `2026-11-18T06:44:23.987110+00:00` 复现失效在分支写入前提交、旧流程仍写目标。修复轮于 UTC `2026-11-18T06:46:39.435333+00:00` 通过三组核对：同一时序目标 SHA 不变，未确认封闭继续阻塞；原身份核对封闭并撤回后，迟到的旧模块和新模块均不能重启，下一条独立 Task 实际生成候选；已启动未知保留阻塞，已写入结果可在证据失效后按原身份确认，报告仍不可用。一次夹具初始化鉴权失败未进入合入验证，以最终隔离运行作为证据。
- 交付检查：五份文件 UTF-8、两份 Python 模块语法及差异格式核对通过。
- 进行中：无。阻塞与风险：E07d 仍缺取证安装的当前 Task、队首、候选及资源前置核对。未执行真实构建、完整 Worker 循环、正式验收或部署。计划修订 81，下一项为 [R03a](PROJECT_PLAN.md#两轮审计后的执行顺序)；E06c 可独立准备。

## 2026-11-18：R02a 修正晚到报告的适用性

- 已实现：[报告归档](modules/integration/verification.py)在原项目锁和事务内，用报告依赖及原始 `InputSet` 的完整引用核对同项目已登记的失效事件。命中旧引用时，依赖初始为 `needs_review`，报告及原始结果照常保存。先归档后失效继续走[既有传播](modules/integration/validity.py)，接口和迁移不变。[使用说明](docs/development/p2-verification.md#变化与消费)已同步。
- 定向开发验证：在 WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`）使用现有夹具创建 PostgreSQL `16.13` 隔离库，业务迁移 `0020_p2_previews`。执行 `PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/r02a/verify.py`，`--baseline` 加载 `9e245ac` 的归档模块。使用真实权限、事务、报告归档和选择入口，固定候选上游构建、准备及 HTTP 采集使用合成输入。方法 SHA-256 `382b5812191dd3f79bcc91d95e99df554910b2d22c7aa1791e80f984c719a527`，复用 [P2.2-02 夹具](docs/acceptance/p2/p2-2-02.md#方法与实际结果)。两次隔离库均已清理。
- 结果：基线在 UTC `2026-11-18T06:13:24.917816+00:00` 复现先失效后归档仍可用；改后在 UTC `2026-11-18T06:14:23.872997+00:00` 核对两种顺序均为 `needs_review`，原 `passed` 报告不变。准确新引用仍可选择，同修订不同内容摘要的影响不误伤；晚到归档不推进 Task 输入修订，既有失效传播按原规则推进一次，重投返回原回执。四份交付文件的 UTF-8、Python 语法及差异格式核对通过。
- 进行中：无。阻塞与风险：未回填修复前可能已漏标的报告，未核对既有安装是否存在此类记录。未执行真实构建、正式验收及部署；E07d 的取证安装前置仍待核对。计划修订 80，下一项为 [R02b](PROJECT_PLAN.md#两轮审计后的执行顺序)：核对并封闭失效证据拦下的队首原启动路径。

## 2026-11-18：R01d 提前准备固定前端基础镜像

- 已实现：[可信种子维护入口](docs/development/p1-engineering.md#43-固定前端基础镜像)从 Docker Hub 获取固定 Node/Nginx 原始索引，结合维护 daemon 已预置的镜像，核对并发布只读 OCI 布局。按固定摘要直达，校验唯一 `linux/amd64` 清单、实际配置平台及逐层摘要。[Worker](services/hub-worker/engineering_build.py)在资源组启动前只读复核；前端使用同一回执和固定挂载按 amd64 清单摘要构建。原构建按原意图核对，基础镜像引用、配方和业务契约未变；新观察方法为 `p1-fixed-reference-build-r3`。
- WSL 定向验证：Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、Docker `29.1.3`（overlayfs）。`.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance prepare-frontend-images` 用两份现有本地镜像取得并保存真实 OCI 内容。Node 索引 5,218 字节、清单 `sha256:43aeff40f4afc22e83f7589a2f37e111cff5ca84529571f1c8415bcc5fcc21b2`、5 层；Nginx 索引 10,333 字节、清单 `sha256:3bcf852aed06467cf075c6105892e4d5a6ebbbafa0ce22d35062db9e90ddef4c`、8 层。两份布局在本机可信种子根保留，逻辑字节共 105,921,452，`du -B1 -s` 实测占用 106,016,768 字节；未启动构建或操作原取证存储。
- UTC `2026-11-18T05:58:56.873615+00:00`，在独立 `unshare --net` 命名空间以 UID 1000 执行 `.venv/bin/python -B .thesis-work/r01d/verify.py`，出站路由报 `ENETUNREACH`，探针同时禁止调用 Docker 和 Registry。真实 `verify-frontend-images` 核对两份布局；损坏的原始索引、同大小的坏清单及没有 amd64 描述符的输入均拒绝。用探针授权、候选和资源绑定核对坏索引未进入新资源组，有原意图时仍进入只读核对；前端挂载检查打开了真实只读布局。方法 SHA-256 `7c652c4d27442ad74fb41b080af8b2590889902ed30a5993fea015dc0e283039`，脱敏结果见本机 `.thesis-work/r01d/result.json`。7 份修改源码 UTF-8 编译与 `git diff --check` 通过。
- 进行中：无。阻塞与风险：R01d 无新增阻塞；取证安装仍须核对两端占账、可查询的队列及固定输入。完整 Docker 构建、正式验收、部署未执行，完整构建在 E07d 一次执行。[镜像模块](services/dev-runner/frontend_images.py)略超 300 行，现保留两个前端 OCI 边界在同文件，未迁移原输出核对；原 Runner 文件仍超 300 行，本次只换接缝。下一项为 [R02a](PROJECT_PLAN.md#两轮审计后的执行顺序)。

## 2026-11-18：R01c 将固定候选和配方预检移到资源组启动前

- 已实现：[Worker](services/hub-worker/engineering_build.py) 在同一次存储准入内，通过余量、授权及旧操作检查后，先读取固定候选并与原构建定义比对，再进入资源组。[Runner](services/dev-runner/engineering_build_runner.py) 将[预检取得的源码和两份 Dockerfile](services/dev-runner/engineering_definition.py)直接交给前后端。已有意图仍按原身份核对。验证中复现 Linux 正常读取更新访问时间被误判为文件变化，已复用现有文件身份、大小及纳秒修改/状态变更时间比较；原文件种类、链接及长度门槛保留。使用方法见[固定候选说明](docs/development/p2-candidates.md#使用顺序)。
- WSL 定向验证：UTC `2026-11-18T05:35:41.275268+00:00`，Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`。`.venv/bin/python -B .thesis-work/r01c/verify.py` 分别检出 `bae453f` 与暂存源码树 `8ff394c6ec24534af614232607df82a35084113c`，在隔离的受管 bare Git 中读取 32 文件的参照候选 `7c30a02699cce986926a4ab05cc7a592bb0d35ae`。存储准入、业务授权与资源绑定使用探针输入；在 Runner 接收处调用真实前后端上下文写入，旧观察登记使用隔离 SQLite。方法 SHA-256 `a1513b939a118744b26da0208c8bb1406b0532285f700059a01fe89143546be7`，脱敏结果在本机 `.thesis-work/r01c/result.json`。
- 结果：基线对缺失候选和变动配方均先进入启动绑定；改后，候选 Git 对象缺失、后端配方摘要变化、前端 npm 安装选项不受支持三种输入均在绑定前拒绝，未创建构建日志。有效候选只读取一次；在绑定入口移走临时 Git 仓库和两份配方后，两端写入的源码及 Dockerfile 仍与预检一致。冷读不再误报。只有 1 字节可分配余量时，沿原意图查询两次均为 `failed`、`content_verified=false`，只登记一条原观察；没有重读候选或新启动。
- R01c 已完成，无新增阻塞。原 Runner 文件仍超过普通源码评估线，本步移出预检职责并减少其代码，未拆动停机核对。下一项为 [R01d](PROJECT_PLAN.md#两轮审计后的执行顺序)。本轮未执行 Docker 完整构建、正式验收或部署；E07d 仍需可查询的安装基线及两端占账。

## 2026-11-18：R01b 补齐构建日志缺失时的停机核对

- 已实现：[Runner](services/dev-runner/engineering_build_runner.py) 先核对原意图，再用同一预留、请求摘要和进程组的停机、组移除及临时磁盘回收回执收尾。[Worker](services/hub-worker/engineering_build.py) 将该回执交给[资源登记](modules/execution/dispatch.py) 核销原预留，按当前 Hub 观察链登记一次 `safely_stopped`。退出码和制品仍未知，不能用于固定候选。后续构建在启动资源组前核对未完整收尾的旧日志及其 Hub 观察。保留原日志、持久存储占账、外部契约和迁移版本；[使用说明](docs/development/p2-candidates.md#使用顺序)已同步。
- 定向开发验证：UTC `2026-11-18T05:17:12.283983+00:00`，在 WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`，Python `3.12.13`）的私有挂载命名空间执行 `PYTHONPATH=. .venv/bin/python -B .thesis-work/r01b/verify.py --index`，读取暂存的 Runner、Worker 和资源登记源码。原 [E07c1](docs/acceptance/p2/p2-4-02-closeout.md#构建超时与停止核对) 停机回执来自只读 Runner 账本（`seq=4`），原日志由只读挂载取得并核对摘要，随后卸载。缺页输入只在副本制造；SQLite 隔离 Hub 事件、Outbox 和预留投影，原授权及 Runner 通道使用探针输入。方法 SHA-256 为 `6beb04211073890890e87db67f892c008330e7bb8395d5668ca62aff5b918fd1`，脱敏结果在本机 `.thesis-work/r01b/result.json`。
- 结果：分别缺 `result`、缺 `observation`、两者都缺时均收尾为 `failed`、`content_verified=false`；含原前驱的观察总数分别为 2、1、2，重投未追加记录，保留文件字节不变。模拟本地写入后归档中断时，Hub 登记前仍拒绝新的资源组入口；补登记后才通过预检。缺回执保持未知；请求摘要、进程组或同序号回执冲突均不登记闭合，重复核对也不能放行。历史完整日志的原闭合观察可回读。探针未启动构建或发送停止命令。
- 实施规模与下一项：Runner 超过普通源码评估线，已把回执核对和恢复分成独立函数，均围绕同一构建日志，暂不拆模块。R01b 已完成，无新增阻塞；下一项为 [R01c](PROJECT_PLAN.md#两轮审计后的执行顺序)。本轮未执行完整构建、正式验收或部署；E07d 仍需可查询的安装基线及两端占账，预览人测入口继续关闭，投入与剩余工作量待估。

## 2026-11-18：R01a 分开原构建核对和新启动的存储门槛

- 已完成：[构建 Worker](services/hub-worker/engineering_build.py) 在一次持锁的受管存储准入中按原命令的意图日志区分核对与启动；[资源绑定](services/hub-worker/engineering_resources.py) 和 Runner 共用这个决定。旧操作继续校验原授权、存储和回执，新构建不足 2 GiB 时在创建资源组和操作目录前拒绝。已更新[使用说明](docs/development/p2-candidates.md#使用顺序)与[计划入口](PROJECT_PLAN.md#两轮审计后的执行顺序)。
- 定向开发验证：UTC `2026-11-18T04:59:34.100340+00:00`，在 WSL Ubuntu-24.04（内核 `6.18.33.2-microsoft-standard-WSL2`，Python `3.12.13`）的独立挂载命名空间，用 `PYTHONPATH=. .venv/bin/python -B .thesis-work/r01a/verify.py --index` 核对暂存源码。32 MiB 临时 ext4 池实际可分配 `25477120` 字节，输入是同一固定候选的一份 `unknown` 日志和一个无日志的新操作。用 SQLite 隔离事件与 Outbox，原命令授权及 Runner 物理读取使用探针输入。
- 结果：`0bc4da2` 的 Worker 对旧操作返回 `storage_capacity_unavailable`；改后可读日志，重投仍仅登记一条原观察并维持 `unknown`。新操作仍返回同一容量错误，未创建新操作目录、资源绑定或进程。临时池已卸载和移除，`git diff --cached --check` 通过。未运行真实容器、Hub PostgreSQL 或正式验收。
- 下一项及阻塞：R01b 用独立输入验证缺 `result` 或 `observation` 时按原回执核对停机；E07d 仍缺可查询的原安装基线与两端占账。正式客户端入口继续关闭，剩余投入待估。

## 2026-11-18：R00 核对 P2.4-02 执行基线

- 已完成：对照 `dev / 00ba220` 与审计基线 `4649c2f`，分类现有未提交改动和 R01 剩余路径。只读核对确认最终集成提交 `5cbf446` 仍在、项目目标仍是 `7ec1ab8`，原资源池、存储 owner 和原构建的 `seq=4 / stopped` 回执仍可在本地账本核验。原构建沿用 `failed`、制品未验证的历史结论。
- 进行中及阻塞：取证安装的原临时 PostgreSQL 未恢复；无法在线重查原 Task、队首和 Hub 账本，原环境不能直接续跑 E07d。可信计时、正式候选及六组预览隔离证据仍待取得，正式客户端入口仍关闭。
- 下一项：先用独立开发输入执行 R01a，核对低余量时原操作仍可核对且新构建仍被拒绝。E07d 前由集成与资源维护负责人恢复可查询的当前基线，或经正常产品入口重建候选和队列并核对两端占账。投入和剩余工作量待估。
- 主要文件与验证：见[计划入口](PROJECT_PLAN.md#两轮审计后的执行顺序)和 [R00 证据](docs/acceptance/p2/p2-4-02-r00.md)。Windows 核对 Git 差异及远端 `dev`；WSL 使用 SQLite 只读查询和隔离的只读 ext4 挂载核对 Git 对象、目标引用和四份日志摘要，均匹配原记录。未运行新构建、数据库写入、原生客户端或正式验收。

## 2026-11-18：两轮审计后的整改计划

- 已完成：读取两轮基于 `dev / 4649c2f` 的只读审计，对照当前未提交改动、设计约束及 11 月 1 日的实际记录，形成 [计划修订 74](PROJECT_PLAN.md#两轮审计后的执行顺序)。本次交付为排期和工作包定义，未启动源码整改。
- 进行中：P2.4-02 仍在准备正式候选。阻塞与风险：最终集成提交尚待构建、固定、正式验证和批准；可信计时、同一候选在 Windows 的撤销及原生清理证据仍缺。原构建 E07c1 已收尾，其结论不覆盖日志不完整的其他操作。正式客户端入口继续关闭。
- 下一项：构建和集成负责人先完成 R00 基线核对，再执行 R01a，区分低余量下的旧构建核对和新构建准入；证据适用性、预览端和时钟负责人按各自前置并行准备。投入和剩余工作量待估。
- 主要文件与验证：在 Windows 使用 Python 严格 UTF-8 读取，核对执行计划新增的 6 处链接和锚点、3 张表及 30 个无重复步骤；`git diff --check -- PROJECT_PLAN.md` 通过。未执行数据库、容器、模型或原生验证，本次仅更新计划与进度。

## 2026-11-18：整理计划、使用指南和验收记录

- 已完成：统一新库初始化说明，区分指南的历史版本和当前版本；计划和支持矩阵已按 11 月 1 日记录更新。D03、D06 和索引只澄清现有规则及其适用范围。
- 进行中：P2.4-02 仍在准备正式候选。阻塞与风险及下一项见下节；本轮文档维护无新增阻塞。
- 主要文件：[项目计划](PROJECT_PLAN.md)、[Hub 初始化](docs/development/p1-hub.md#2-受控数据库初始化)、[支持矩阵](docs/acceptance/support-matrix.md)及各专题说明。在 Windows 检查了 26 份暂存 Markdown 的 UTF-8、86 处本地链接和锚点、迁移与设计版本及 `git diff --cached --check`，均通过。本轮未运行任何业务或原生测试。

## 2026-11-01：P2.4-02 本机登记与集成准备

- 已完成：沿用原资源账本、预览代理和候选流程。从 `dev / 90b2ed1` 开始验证的本机 `0.30.0` 开发工作树，在原资源池和开发 Runner 登记一个预览槽，容量修订为 2。原持久存储占用 16 GiB、未知磁盘上界 24 GiB 均保留；两端的未释放占账已核对一致。受控代理的 HTTP 和本机 TLS 健康查询返回 200，同 UID 普通进程无法加入代理 cgroup。
- 已完成：补齐迁移所需的外键目标元数据后，新隔离 PostgreSQL 初始化到 `0020_p2_previews`。重建 Task 并冻结候选，32 文件清单与原 A11 一致；项目队列生成最终集成提交 `5cbf446b7ca15c4a21a76b349c0d3200f9696517`，外部静态核对通过。正式候选还需实际构建和登记。
- 构建结果：后端核对通过，前端读取固定 Nginx 基础镜像清单时超时。按原身份确认资源已停止，Hub 的临时资源占账归零、持久存储保留；追加观察后原构建记为 `failed`。只读核对时，Docker CLI 在 18.034 秒内未返回；直接读取固定 Registry 索引在 3.988 秒完成，摘要与已冻结的根索引一致。原超时原因未定位，最终集成提交的完整构建仍待执行。
- 已验证与未验证：Windows `0.30.0` 调试构建通过。此次原生操作在 Esc 后中断，尚无服务端撤销到原生窗口关闭及分区清理的结果。WSL 启动时无运行容器，Linux 根盘可用约 914 GiB，内存可用约 6755 MiB；容量验收未执行。各项操作、环境和证据见[本机记录](docs/acceptance/p2/p2-4-02-closeout.md)。
- 进行中与风险：正式 `FixedCandidateRecord`、正式验证和审查仍缺；当前宿主缺适用的 `ClockSupport`，撤销仍为 `pending_time_unknown`。正式客户端预览入口继续关闭。
- 下一项：构建与集成负责人构建并固定最终提交，由独立验收和审查负责人复核。基础设施负责人并行补可信计时证据，客户端负责人使用同一正式候选核对撤销收窗、分区清理及旧轮次、重建和重连。

## 2026-11-01：真实 WSL 制品核对与撤销收窗接线，整体仍未放行

- 授权与范围：用户要求直接启动 WSL 并真实推进 P2.4-02；先删除两个无容器附着的旧 CloudHelm Compose 网络，保留 `.thesis-work` 历史方法/证据和用户已有 `PROJECT_PLAN.md` 未提交改动。未执行全局 Docker prune。
- 已实现：Desktop 主窗口在项目同步流收到 `preview.revocation_requested` 或 `preview.stop_requested` 时调用新增的 `preview_close_all` 原生命令；Rust 复用已有窗口销毁、WebView 数据清理和分区删除回执，不增加新的预览协议或常驻线程。连接被拒绝、切换会话和主动断开也会收窗。
- 真实验证：WSL `2026-11-01T04:04:46Z`～`04:05:17Z` 实际读取受管存储，A11 候选 32 文件/139151 bytes 及三份 OCI 内容通过；pool/Runner `preview_slots=0`。`2026-11-01T04:05:00Z` 的候选库存核对显示 `fixed_record_paths=[]`。随后实际 `candidate/physical.py` 两轮 OCI 启动/探活/停止/重建通过，`resource_cleanup_confirmed=true`、`original_storage_mount_restored=true`；`04:06:42Z` finalize 核对 probe service 已停止、临时目录已清理。Windows `npm.cmd run build`、`cargo check --locked --offline` 及相关 Python 编译检查通过。
- 未满足与影响：真实注册仍为零预览槽，不能从产品入口申请 `preview_slots=1`；A11 仍只有 Snapshot/构建/运行事实，没有适用 `FixedCandidateRecord`、独立验证/审查及最终集成依据；默认 `PreviewClock` 没有受审 `ClockSupport`，时间门禁继续 fail-closed；新增 Desktop 收窗接线尚未获得服务端撤销到真实原生分区删除的端到端证据。同一正式候选的旧轮次、重建和重连组合也未取证，正式路线保持关闭。
- 下一项：由资源/安装负责人在同一物理账本登记并证明预览槽和受控代理，再用既有候选/构建/验证/审查/集成命令生成正式 `FixedCandidateRecord`；由时间基础设施负责人提供当前宿主适用的 `ClockSupport`；随后在真实 Hub TLS、Windows Desktop 和同一正式候选上重跑撤销收窗及旧轮次组合。当前不进入 P3，不把本轮物理 OCI 结果写成业务预览通过。

## 2026-10-30：P2.4-02 剩余源码与定向证据交付，整体未放行

- 授权与入口：用户要求依据文档快速完成 P2.4-02 剩余项，避免过度设计、非必要代码和无用测试；入口 `dev / 96d267c`。已读取引用只读聊天及本轮计划/验收记录，保留用户已有计划表格排版与 `.playwright-cli/`。
- 原因、影响与预期边界：上轮已证实原始端口旁路、回压下游未关闭，以及独立原生预览容器缺失。本轮仅处理这些既有退出条件及必要的确认/计时与真实候选接线，复用授权、Runner、候选和人测链，不引入新产品路线或通用测试框架。
- 计划与协作：PLAN修订71；新的 `gpt-6.1-sol / max` 小任务分别交付Runner网络、物理关流、Windows原生和真实OCI物理范围，另一个只读小任务审查关闭/计时边界；主会话完成回执/计时、公开目标/界面接线、实库TLS及进程恢复、收尾问题修正和交付。未新增常驻测试或第二套运行时。
- 已实现：实例级宿主/转发ACL按root控制的代理cgroup放行，静态角色IPv4并禁用IPv6；受控Uvicorn传输以实际两端关闭才移登记/确认，回压用TCP reset；原receipt摘要/完整proxy boot绑定、丢响应幂等和未知计时阻止重新签发；Windows独立无Tauri IPC的Wry容器、新分区、载入前导航/请求/弹窗/文件边界及正常关闭后实际清理。环境查询增加可选公开目标/路线，Task页仅在已登记Windows路线显示打开操作。
- 网络证据：UTC `2026-10-30T09:52:03Z`，两个生产Docker配置接缝、真实容器/内核的84项定向矩阵通过，覆盖同UID宿主、代理cgroup、内部必要方向、跨实例、端口、IPv6、停止和service重启旧网络；应用为明确监听夹具，不冒充产品候选预览准入。
- 物理关流：UTC `2026-10-30T09:48:15.737779+00:00`～`09:48:20.777723+00:00`，525216bytes回压下封入口至外部客户端reset为5.977ms；控制失联最后有效控制至封入口2501.281ms，随后客户端6.366ms观察reset。上/下游实际关闭及登记保留均核对；这些是本机观察，无可信误差承诺。只读集成审查另发现有限响应收尾被撤销取消会留下活动登记，已用收尾标记修正；UTC `2026-10-30T10:12:23.397599+00:00`～`2026-10-30T10:12:24.966818+00:00`的一次真实TLS/受控关闭延迟核对通过，登记归零。
- 实库与原生：UTC `2026-10-30T10:00:17.509278+00:00`～`10:07:58.466364+00:00`，隔离PostgreSQL/TLS方法15项通过，各实际listener关闭回执1份；提交后丢响应重投2次receipt不变，真实代理子进程重启后旧Cookie403，原截止/代理集合不变。无ClockSupport仍revoking/pending_time_unknown且新签发拒绝。Windows合成原生9项及真实管理认证/POST兑换/Strict Cookie/项目GET200的11项通过，实际WebView2 154.0.4258.62，正常退出分区删除、剩余进程0。元数据驱动/候选准入是夹具，真实原生exe为0.29.0，摘要见[记录](docs/acceptance/p2/p2-4-02-followup.md)。
- 真实制品范围：UTC `2026-10-30T09:57:00.156947+00:00`～`09:57:40.081522+00:00`，原A11三OCI/32文件重新核对、实际CandidatePreviewDocker两轮ready/HTTP200/停止与不同物理身份重建通过，最终原资源stopped/disk_reclaimed。使用合法普通资源preview_slots=0，物理方法显式装ACL，不构成产品预览准入。Docker复用IPv4，不声称旧raw地址永久失效。公开输入、原始允许字段与方法摘要见[证据JSON](docs/acceptance/p2/p2-4-02-followup-evidence.json)，各组不拼成同一正式候选全链。
- 版本与必要检查：Python/npm/Cargo八处同步0.29.0；数据库0020、DBOS cloudhelm-hub/0.7.0、D01～D06与P0决定版本不变。Windows TypeScript/Vite构建和最终Cargo锁定离线构建通过；仅增加同锁Wry/WebView2 COM直接引用及现有Tauri纯Window feature，没有包版本升级。WSL uv离线锁检查49包通过；38份交付文本UTF-8、14份Python AST、8处版本、31个新增本地链接、28个源码及15个方法摘要通过；Hub80 paths/83 operations/182 schemas、Remote8 paths快照一致，git diff --check通过。
- 规模评估：UTF-8物理行，新网络147、传输136、计时49、原生100/198；授权应用413、代理427、既有Docker开发适配492。前两者集中原子授权/确认及连接生命周期，后者只增加必要网络接缝；保持职责，不为行数拆单次helper。锁/生成快照/文档/一次性方法不按普通源码评估。
- 清理与未执行：临时DB/TLS/私有证书、原生分区/进程、方法容器/网络/专属规则和探测service清理，原永久存储恢复未挂载。镜像精确核对删除0、保留3个原A11身份，缺加载前私有缓存清单不能认定本轮新增，原OCI及基础镜像保留，无prune。没有收费模型、现有worker、正式部署、整机重启、容量或人工产品验收，未重跑历史全套。
- 进行中：无本轮方法仍运行，源码和分组证据已交付。阻塞与风险：P2.4-02整体仍未完成；真实pool/Runner预览槽为0，无适用正式FixedCandidateRecord及最终验证/审查/集成依据，无受审当前ClockSupport；服务端撤销主动收窗/清分区和同一正式候选旧轮次/重建组合尚无证据。正式路线、完整P2及P3继续关闭，投入和剩余待估。
- 当时的下一项：沿原账本登记预览槽、启动代理，并准备正式候选和可信计时证据。后续结果见 11 月 1 日记录。
- Git：隔离、物理关流和原生容器改动见 `b03b1ba`。

## 2026-10-30：P2.4-02 本机预览隔离取证与必要修复

- 授权与入口：用户要求按文档快速完成 P2.4-02、避免过度设计和无用测试，并明确选择先用本机隔离环境取证。入口 `dev / b9ab660`；保留用户已有 PROJECT_PLAN.md 表格排版与 `.playwright-cli/`。
- 原因、范围与预期边界：P2.4-01 只取得实库/ASGI 开发门禁证据，没有实际 TLS、客户端、原始端口和撤销计时。本轮按 PLAN 修订 70 的 E01～E04 取证；必要修复只针对实际发现的边界，沿用原授权/撤销与资源链，不增加第二套运行时或通用验收框架。
- 分工：新的 `gpt-6.1-terra / max` 分别完成 E01 原生边界、E02 代理/实际 socket 小任务；主会话完成 E03 实库/TLS/Edge/网络及 E04 集成。每个代理负责自己的小任务，没有新增并行产品执行器。
- 已实现：仅三项必要修复。管理页 HTML 改原始字符串，保留 JS 换行转义；可信管理交付页用 strict-origin，避免 Edge 顶层 POST 的 Origin:null，兑换仍精确核验管理来源，完成/预览页保持 no-referrer；控制轮询查询超时由 2 秒改 1.5 秒，其余调用不变。P0 预览决定 r2 先行澄清，公开 schema、迁移和工作流版本不变。
- 实际浏览器：Windows Edge `155.0.4283.45`，UTC `2026-10-29T16:40:54.530Z`～`16:41:04.199Z`，19 项核对完成。真实 HTTPS 表单、Strict/HttpOnly Cookie、管理材料/上游隔离、跨源写拒绝、Worker 拒绝、重放/保留路径、SSE 撤销及 URL/Web Storage 保护有记录；SSE 从发起管理撤销至错误观察 `1118.679 ms`。未存含凭据截图/HAR/请求体日志。
- 实际实库/TLS：独立 PostgreSQL 16.13、WSL/Python 3.12.13、实际 Uvicorn TLS 和回环上游，最终 12 项完成；两次提前 BOOTTIME 采样至客户端 EOF `727.824/773.303 ms`，上游活动归零，原票据重投/已停止实例拒绝。独立确认数 0，仍 `revoking/pending_time_unknown`，未写全局生效时间；方法于 UTC `2026-10-29T16:41:29.621350+00:00` 完成清理，精确输入见 [原始记录](docs/acceptance/p2/p2-4-02-evidence.json)。
- 实际原生：Windows `25H2/26200.9168`、WebView2 `154.0.4258.62`、Tauri 2.12.5/Wry 0.57.1；修改前 0.28.0 的 `cargo build --locked --offline` 和主窗口一个命令实测完成，可信调用成功、跨源调用拒绝，外源导航实际成功。缺少独立预览容器/分区/导航封锁，不构成原生预览通过；原生临时进程/分区已回收。
- 实际代理：初测控制挂起至封闭 `3002 ms`，缩短控制调用后复测 `2502 ms`；普通 HTTP/SSE 模拟撤销至真实 socket 两侧 EOF `899 ms`，封入口后 `1 ms`。合成确认响应丢失原事实重投两次，新 boot 拒绝旧授权且未替旧 boot 报告。回压场景封闭 `2100 ms` 后下游仍暂停写、缓冲 98549 bytes，连接仍登记且无关闭报告，明确不满足 2 秒。
- 实际网络：自建 Docker internal/IPv6 关闭/无端口发布的 64 MiB、0.25 CPU、32 PID 夹具中，非特权 WSL 宿主仍可直连容器 IPv4 的 80/8000/5173/5432。证明这组网络选项不足以提供按调用方隔离；未运行或冒充已登记 Runner。自建容器/网络清理完成，没有新增或删除镜像。
- 证据与边界：见 [本包记录](docs/acceptance/p2/p2-4-02.md)及允许字段 JSON，包含版本、源码/方法摘要和固定夹具引用。真实 TLS 仅本机进程内域名映射与单 SPKI 信任，未改系统 DNS/信任库；候选/构建/制品/正式报告/资源及六组准入为明确夹具，临时准备观察行及方法读取/导航问题已修正，不列作产品修复。未调用收费模型、现有 worker、正式部署、整机重启、容量或人工产品验收，没有新增常驻测试。
- 版本与规模：Python/npm/Cargo 八处软件值同步 `0.28.1`；DBOS `cloudhelm-hub/0.7.0`、业务 head `0020_p2_previews` 不变。产品仅修改现有 HTML 字符串/响应头和控制轮询上限，未新增 helper、模块、依赖或表；一次性证据方法留忽略目录，集中声明/原始 JSON 不按普通源码拆分。
- 必要静态检查：17 份交付文本严格 UTF-8、2 份改动 Python AST、8 处版本、28 个新增本地链接与 21 个源码/方法摘要通过；`uv lock --check --offline` 通过（49 包），Windows `cargo metadata --no-deps --locked --offline` 确认 0.28.1；HTTP 快照 Hub 80 paths/83 operations/182 schemas、Remote 8 paths 一致，`git diff --check` 通过。未重跑历史业务、人测/返工和全量构建。
- 进行中与阻塞：本机取证子包已交付，**P2.4-02 全部退出条件仍未满足**。下一项为 PLAN70 E05～E07：实际按调用方端口隔离、回压/失联下外部关流和独立确认/可信计时，以及独立原生预览与真实候选/旧轮次/重建组合；对应网络/Runner、预览入口、客户端/集成负责人。所有正式路线继续关闭，完整 P2 未放行；投入与剩余待估。
- Git：fetch 后入口 HEAD 与 origin/dev 同步；本包按明确路径提交推送 dev，用户原 PROJECT_PLAN.md 表格排版与 `.playwright-cli/` 不入包；实际提交/推送结果在最终交付核实，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.4-01 预览与可选人测

- 授权与入口：用户要求根据文档快速完成 P2.4-01，避免过度设计、非必要代码及无用测试；入口 `dev / a3d8000`。保留用户已有 PROJECT_PLAN.md 表格排版与 `.playwright-cli/`，不纳入本包。
- 原因、范围与行为边界：现有固定候选、开发/制品环境、资源占账、授权及业务等待尚未形成预览和可选人测入口。本轮按 PLAN 修订 69 的 H01/H02/P01/P02/U01/I01 补齐；优先复用现有链路，不增加第二套执行器或工作流底座，不代填人类结论。P2.4-02 六组隔离实证、实际 DNS/TLS 与原生支持仍独立取证；未支持路线保持关闭。
- 已实现：显式关闭不建会话/等待/通过；固定已验证候选与正式报告、实际制品/配置/数据集、指定测试者及新轮次。人类真实结论、策略跳过、活动/一次续期、到期/空闲提醒、让出/取消及持久返工复用现有事实和工作项。完成后独立人测不改 Task 原报告，反馈生成同固定 SHA 的关联草稿；Release 读取最新有效人类结论。
- 已实现：沿原开发准备命令的 `preview=true` 及固定 notes 制品环境，共享资源向量/占账/硬上限预览槽；原 DBOS 同事务交接、每分钟有界维护、未知停止保留占账及独立磁盘事实。新增受保护管理文档、单次票据/会话摘要与原子兑换、当前授权/输入/轮次门禁、HTTP/SSE 代理与撤销意图/确认；基础 Desktop 显式展示人测及环境查询，不向主 WebView/日志交付票据。
- 必要实库核对：UTC `2026-10-29T14:59:59.162047+00:00`～`15:00:02.165511+00:00` 两组 PostgreSQL 断言通过，覆盖关闭、指定人/Agent 拒绝、幂等、4h/单次+2h、跳过/旧轮次/到期/反馈，以及票据并发唯一消费、重放、撤销、当前权限/候选/环境。初次发现字典摘要调用和 API 结论关联列权限缺口，分别修为 canonical_digest 与单列 UPDATE 后补验；没有放宽 InputSet 内容或 worker 写权限。
- HTTP/交接核对：UTC `2026-10-29T15:12:00.613007+00:00`～`15:12:24.480556+00:00`，ASGI 的表单兑换/安全 Cookie/平台保留路径/头过滤/撤销后拒绝与中间件收尾通过；真实 DBOSClient 无 worker 的完成后准备、公开查询及受管资源身份准入通过。后续反馈发现来源 record identity 冲突，改为固定来源身份并复用不可变注册；仅补验受影响组。
- 补验：UTC `2026-10-29T15:15:58.863152+00:00`～`15:16:19.626723+00:00`，`followup.py repair-only` 通过，单调耗时 20.766 秒；完成后两轮反馈生成固定 SHA 草稿、来源复用、Release pending/真实 skip 投影、三次 stop/DBOS 绑定及原完成版本/报告不变。临时 PostgreSQL 均 `cleanup=complete`。一次性方法、来源和早期失败/方法收尾修正的边界见 [记录](docs/acceptance/p2/p2-4-01.md)，不增加常驻测试。
- 静态/构建：Windows `npm.cmd run build` 的 TypeScript/Vite、`cargo check --locked --offline` 通过；WSL 70 份改动文本 UTF-8、52 份 Python AST、6 项实际导入及四张新表声明通过；`/home/cloudhelm/.local/bin/uv lock --check --offline` 通过（49 包）。Hub 80 paths/83 operations/182 schemas 与 Remote 8 paths 快照一致，`git diff --check` 通过。Python/npm/Cargo 八处版本同步 `0.28.0`，新库 `0020_p2_previews`；工作流应用及权威设计版本不变。
- 规模评估：人测命令、授权、环境编排、Runner 和代理按已有边界分文件；环境/worker/代理服务约 350～400 行，部分原子命令/流处理超过 60 行，保持单事务或连接生命周期的集中职责，不为机械行数再加抽象。口径排除锁、生成快照和一次性方法；没有新增依赖或开发镜像，未清理其他项目资源。
- 未执行与支持边界：构建/正式阶段/已合入状态/物理就绪和六组路线引用为明确夹具。没有启动真实 Runner/worker、收费模型、真实 DNS/TLS、Edge/Tauri/WebView 原生、人工、正式部署、重启或容量验收；未重跑历史套件。路线默认关闭，首批仅 notes 固定候选和后端增量 HTTP；已有零槽环境须先停止，预览物理额度保守保留，停止未知仍占账。ASGI 本机关闭不证明外部 TLS 入口关闭；独立确认或可信计时缺失时仍 revoking/pending_time_unknown，未测量 3s/2s/10s 承诺。
- 进行中：无，H01～I01 源码及定向开发核对已交付。阻塞与风险：无新增源码阻塞；实际安装登记、六组独立证据及上述支持限制继续由 P2.4-02/相应验收入口核对。下一项拟为 P2.4-02，本次不启动；投入与剩余总量待估。
- Git：按明确路径提交推送 dev；用户原表格排版与 `.playwright-cli/` 不入本包，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.5-02 单 Agent 早期基线汇总

- 授权与入口：用户要求依据文档快速完成 P2.5-02，避免过度设计、非必要代码和无用测试；入口 `dev / e4ca8d6`。保留用户原计划表格排版和 `.playwright-cli/`。
- 范围与计划：PLAN 修订 68，B01/B02 分别由新的 `gpt-6.1-terra / max` 小任务整理已有脱敏原始数据、只读核对时间与人工采集边界；主会话负责 B03 数据复算、说明及交付。复用 A11 真实记录，不新增产品表、框架、依赖或模型请求；失败和未知保留，不把早期工程探索写成 P3.4 正式实验。
- 已交付：公开[早期基线说明](docs/acceptance/p2/p2-5-02.md)与[脱敏原始记录](docs/acceptance/p2/p2-5-02-baseline.json)，包含 16 个会话（含 2 份中断）、60 Run、275 个去重请求和 43 份来源 SHA-256。保留当轮固定输入、两个候选/真实构建及阶段事实、各 Run 的安全模型/角色/限制策略与原始 UTC 时间，不复制 prompt、源码、完整工具参数或秘密。
- 实际账目：273/275 请求有完整原记录 usage 和计算费用，已知小计 USD `0.168554980000`；两条 `response_record_failed` 的 usage/费用仍未知，原预留合计 USD `0.200000000000`。实际账单已知 0/275，完整总费用及单位独立交付成本未知。usage 与费用覆盖分别复算；已观测输入 `4663221`（其中缓存输入 `3443968`）、缓存写入 `0`、输出 `24380`。
- 来源与时间边界：274/275 请求能关联响应旁录，另 1 条缺旁录；两条无请求身份的 ProbeFailure 不计入请求。原请求 state 全 unknown 与已有费用结果并存。供应商实际身份未保存，不按模型名推断；2 份中断原因与继续次数未保存。墙钟回拨且无已保存的可比较单调区间，增量循环/构建联调/队列/控制响应耗时、人工主动/等待时间均为 null；`manual_continuations` 仅为方法分支计数，不能冒充人类操作分钟。
- 必要核对：归档代理逐条对照原始 Run/请求及模型策略字段，275 条 usage/费用/占账/价格修订与 43 份来源摘要无差异。主会话于 UTC `2026-10-29T12:47:02.499370+00:00` 在 WSL Ubuntu-24.04 使用现有 `.venv` 执行 `PYTHONUTF8=1 .venv/bin/python -B .thesis-work/p2-5-02/verify.py`：请求/会话/Run 身份关联、Decimal 分项与小计、usage、响应原行身份/时间、未知保留、来源摘要、允许字段/秘密模式、UTF-8 及 22 个当前相关本地链接通过；`git diff --check` 通过。未重跑历史业务套件。
- 归档摘要：数据 `613007` 字节，SHA-256 `489e38418b5492113420c2f63fd7d5337db0b88e41284ea12a6fae35ab6464d3`；一次性白名单采集方法 SHA-256 `f64f1788f952536ad059dc6c1d21fcf6d227eaf9b844464d4cb8fb6d47d2a85f`，核对方法 SHA-256 `e6bde04e5047296ca84a0298b5474fec1364ec97d39a4336c1da300375eac4a3`。方法留在忽略目录，不新增常驻测试或产品抽象；自然结构的原始证据不按普通源码行数拆分。
- 版本与未执行：产品源码保持 `0.27.0`，数据库 head、DBOS 应用、依赖、HTTP 契约及设计版本不变。本轮未调用模型、运行工程/数据库/容器、构建 Desktop 或进行原生/人工、部署、恢复与容量验收，没有新增镜像。P2.5-01/03/04 夹具证据独立引用，不混入真实请求或修复耗时；未取得 P3.4 冻结后对照或完整 P2 出口。
- 进行中：无，B01～B03 已交付。阻塞与风险：无新增实施阻塞；历史来源覆盖与时间/人工采集缺口按原事实保留，后续正式研究须先冻结条件并实际采集，不补算旧结论。下一项拟为 P2.4-01，本次不启动；投入与剩余总量待估。
- Git：本包按明确路径提交推送 dev；用户原计划表格排版与 `.playwright-cli/` 不入本包，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.5-01 反馈返工链

- 授权与入口：用户要求依据文档快速完成 P2.5-01，避免过度设计、非必要代码和无用测试；入口 `dev / 8610397`。保留原计划表格排版与 `.playwright-cli/`，只处理本包。
- 原因、影响与预期边界：P2.5-03/04 已保存独立验证及只读审查，但尚未关联开发返工与关闭依据。复用现有工作项、事件/outbox、Session/Run、固定候选及正式验证；不新增数据库、调度器或任意执行工具，不代填人工批准/人测结论。
- 计划：修订 67 的 F01～F04；来源/契约和关闭依据分别交给新的 `gpt-6.1-terra / max` 小任务，主会话实现同事务返工交接、上下文/完成门禁、定向核对及交付。
- 已实现：F01～F03。Runtime 交接与问题/outbox 同事务；审查/验证来源绑定准确候选、原证据和原开发工作项。阻塞反馈推进工作项修订并清除旧接受依据，原 Session 显式继续时收到 Context 通知，沿既有工具生成候选/构建。来源条目身份去重，指纹关联原问题与复发，不维护第二套问题状态表。
- 已实现：关闭要求同工作项的新候选 ID/SHA、当前完整正式报告覆盖全部必需与受影响检查；审查来源另需新候选的独立只读复查，无阻塞、同指纹复发或未覆盖项。关闭事件保存报告/复查引用，完成事实重读当前适用性；未关闭或关闭失效的 blocking 问题产生 `rework_unresolved`。原未知写收尾、人测政策/真实结论及最终集成门禁保留，问题关闭不接受工作项或代填人类批准。
- 定向结果：UTC `2026-10-29T12:16:02.103754+00:00`～`12:16:16.366278+00:00`，WSL/Python 3.12.13 的独立临时 PostgreSQL 方法三组通过，单调耗时 14.263 秒，`cleanup=complete`。覆盖实际 Run 收件/outbox、来源及命令幂等、原 Session 显式继续/上下文、旧 SHA/失败/缺复查拒绝、新候选报告/复查关闭、复发、反向依赖失效和取消；Task 仍 active 时问题可关闭，无人工审查事件。空阶段准确保留 50 项 missing 和一项 not_run，详细方法/夹具边界见 [P2.5-01](docs/acceptance/p2/p2-5-01.md)。
- 版本与静态核对：Python/npm/Cargo 八处清单及锁同步 `0.27.0`；数据库 head、DBOS 应用、权威设计与 HTTP 契约不变，依赖未增加。UTC `2026-10-29T12:25:38.262714+00:00`，25 份文本严格 UTF-8、8 份 Python AST/实际导入、50 个本地链接和八处版本通过；`uv lock --check --offline` 通过，49 包。Python 路径→SHA-256 映射摘要 `fd8397dc4bad141d34de983b3b6e317c2e51c2538cd15ffdb0366c33b9cff4f1`；一次性方法 SHA-256 `32ee8c51382c564b1bf3e7ecaeebb74e46b4885d6c88eaf4100e8d1ce9599e0b`。差异格式通过。
- 规模评估：UTF-8 逻辑行，新契约 88、来源 196、关闭依据 127、领域命令 147、事件读取 47 行；现有 Runtime 应用 329、上下文 207、完成事实 182 行。应用保持同一 Run 提交事务；上下文加载及关闭裁决超过函数 60 行评估线，分别集中一次上下文组装和同一关闭判断，不为行数拆分单次 helper。口径排除依赖、锁、生成物与一次性方法。
- 未执行与限制：上游冻结/构建、物理 Operation 查询与正式阶段结果为明确夹具，未调用收费模型或运行真实物理修复全链，未执行 50 项真实 HTTP 验收、历史完成/失效竞争实验、Desktop 构建/原生/人工、部署、恢复或容量。完成竞争沿原 Task 行锁；旧输入使关闭依据失效已定向验证。没有本包新镜像；合并候选返工仍拒绝，单 Task 最多 128 条问题，advisory 不阻断完成。
- 进行中：无，F01～F04 源码与定向开发核对已交付。阻塞与风险：无新增实施阻塞；真实模型修复全链、并发/人测产品验收及最终集成支持限制保留。下一项拟为 P2.5-02，待后续授权，本次不启动；投入与剩余总量待估。
- Git：按明确路径提交推送 dev；用户原计划表格排版与 `.playwright-cli/` 不入本包，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.5-04 只读审查角色

- 授权与范围：依据用户要求快速完成 P2.5-04；入口 `dev / 955ae4d`，保留用户已有计划表格排版与 `.playwright-cli/`。不扩大到 P2.5-01 或完整 P2 验收。
- 原因、影响与预期边界：既有 reviewer 只有角色模板，缺少固定差异和结构化反馈。沿原 Runtime、冻结候选、Git 与构建/验证事实接入只读审查；不改写候选、正式资产或人类批准，不新增状态机、数据库和依赖。
- 计划与协作：PLAN 修订 66；R01/R02 分别由新的 `gpt-6.1-terra / max` 小任务负责不重叠契约/SDK与物理差异读取，主会话负责 R03 接线和 R04 定向验证、说明与 Git。
- 已实现：R01～R03。新增 ReviewContext/ReviewHandoff、只读工具集、固定 parent→candidate 差异与构建/验证事实查询；每项反馈有位置、理由、blocking/advisory 和原事实证据引用。服务端重查候选/报告及当前门禁后保存原 Run 和 `agent-review-r1` delivery 引用，既有 Task 查询可读回；无问题反馈也不生成 approved、合入或 Task 完成。
- 兼容与范围：验证/审查绑定互斥，同一 Session 固定候选及报告；候选读取不依赖可变工作区写入权。旧无绑定角色、缺少新增字段的上下文摘要及原身份重投继续兼容。输出整体 8KiB，沿用原 16KiB Run 结果列和 256KiB 完整历史，不扩表、不新增依赖或恢复链。
- 定向结果：实际 SDK 输出和有界反馈、真实临时 bare Git 新增/删除/修改、固定差异分页、秘密过滤及 manifest 变化拒绝通过；UTC `2026-10-29T11:14:42.696606+00:00`～`11:14:54.127479+00:00` 真实隔离 PostgreSQL 与实际 SDK→Gateway→Run 交接通过，两条模型请求为固定供应商回复。50 项未执行准确保留 not_run/missing，伪造证据拒绝，重复结果与旧摘要/身份兼容；Task 仍 active，无人工审查事件，`cleanup=complete`。方法 SHA-256 `665ec7268fe764cd004f2e1270497db0ff579d876190dd1ac1abeacc64be6340`，夹具错误与支持边界见 [P2.5-04](docs/acceptance/p2/p2-5-04.md)。
- 版本与静态核对：八处 Python/npm/Cargo 清单及锁同步 `0.26.0`，数据库 head、DBOS 应用和权威设计不变。UTC `2026-10-29T11:17:44.880685+00:00`，26 份文本严格 UTF-8、10 份 Python AST、39 个新增本地链接、八处版本及差异格式通过；最终 Python 路径→SHA-256 映射摘要 `af2861322c607ec47e363bbee09ace007708ae9738cde40dd0f47141de0a2770`，实际导入通过。非登录 WSL 未将 uv 加入 PATH，改用既有登录环境后 `uv lock --check --offline` 通过，49 包、依赖未变。
- 规模评估：UTF-8 逻辑行，新增审查 Gateway/契约 120/70 行，固定读取适配 99 行，应用 323 行。应用保持既有统一 Run 事务和工具组装职责；固定差异单函数略超 60 行，承担同一有界比较/分页，不为行数提前拆分单次 helper。口径排除锁、依赖、生成物和一次性方法。
- 未执行与限制：未调用收费模型、运行完整候选正式验收或自动返工；上游构建/物理冻结/存储适配及供应商回复为明确夹具，真实文件/Git/数据库与 SDK 接线分别记录。未重跑历史套件、Desktop 构建/原生/人工、部署、恢复或容量，无本包新镜像；合并候选读取仍拒绝，截断/二进制差异明确未覆盖。
- 进行中：无，R01～R04 已交付。阻塞与风险：无新增实施阻塞；上述真实构建/验收、合并候选读取与人工批准支持限制保留。下一项拟为 P2.5-01，待后续授权，本次不启动；投入与剩余总量待估。
- Git：按明确路径提交推送 dev；用户原计划表格排版与 `.playwright-cli/` 不入本包，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.5-03 独立验证角色

- 授权与范围：用户要求按文档快速完成 P2.5-03，避免过度设计、非必要代码和无用测试。入口 dev；用户已有 PROJECT_PLAN.md 表格排版与 `.playwright-cli/` 保留，不入本包提交。
- 原因、影响与预期边界：既有 verifier 只有角色模板，尚无固定候选读取及正式验收工具。沿用现有 Session/Run、Gateway 和正式验收应用，增加准确候选绑定、受控阶段执行和带真实报告引用的交接；不改变正式资产、批准、Task 完成或交付语义，不新增状态机、数据库和实例调度器。
- 计划与协作：PLAN 修订 65，V01/V02 分别由新的 `gpt-6.1-terra / max` 小任务维护不重叠文件，主会话集成 V03/V04。已只读核实原 P2.2 准备/完整采集方法为合成夹具，现有开发环境不是固定候选正式验收实例；完整真实准备仍由受控执行方提供，不能沿用夹具结果。
- 已实现：V01～V03。新增验证角色专用参数及 VerificationHandoff；上下文加载固定候选/原需求/受控资产/方法/环境，worker 从原冻结目录读取有界代码，模型仅能选择当下准备的阶段、汇总和查询。当前权限/输入/控制/预算门禁保留，旧无绑定请求及旧摘要兼容，验证不取得活动工作区工具。
- 已实现事实链：沿原正式验收应用保存阶段意图/结果及不可变报告；Gateway 核对前序阶段、重启/故障准备时间，未知原意图不重放且纳入 unknown 汇总；子进程限时取 Run 剩余时间和原 300 秒上限的较小值。服务端重新读取准确候选/轮次及适用报告才生成持久交接，模型不能自填通过、人工批准或 Task 完成。
- 定向结果：实际 SDK 的固定供应商回复与真实本机 not-ready HTTP 两项通过；UTC `2026-10-29T10:44:54.333113+00:00`～`10:45:18.801050+00:00`，真实隔离 PostgreSQL 的注册、阶段顺序、原身份重投、50 项夹具报告/Run 交接、缺项/未知与错误轮次拒绝两组通过。UTC `10:46:39.596305+00:00`～`10:46:39.794383+00:00`，实际临时冻结文件读取/过滤/摘要拒绝及真实子进程超时 unknown 两组通过，详见 [P2.5-03](docs/acceptance/p2/p2-5-03.md)。初始夹具的权限与来源错误只修正方法，没有放宽产品门禁。
- 版本与静态核对：八处 Python/npm/Cargo 清单及锁为 `0.25.0`，数据库 head `0019_p2_history_limit`、DBOS 应用和权威设计不变；28 份文本严格 UTF-8、14 份 Python AST/实际导入、八处版本及 `uv lock --check --offline`（49 包）通过，依赖未变。交付审阅补正资产异常的固定拒绝码后，仅重核 AST；最终 Python 路径→SHA-256 映射摘要 `9564951d273b1f957b9ab7d3d60ad6557060086e6c0edd4cd4925b12499f2a4a`。
- 规模评估：UTF-8 逻辑行，新增验证 Gateway/契约/物理读取为 203/100/34 行；应用 307、工程 runtime 312 行，分别维持统一 Run 提交与既有工程适配职责，未为行数拆分单次 helper。Gateway 单入口超过函数 60 行评估线，集中当前准入和原事实分派；不引入第二套状态或事务框架。口径排除依赖、锁、生成物与一次性方法。
- 未执行与限制：未调用收费模型，未对真实完整候选完成 50 项；完整采集/构建/准备为夹具，不能扩展为真实验收。固定候选运行、重启和故障仍由受控方准备；当前读取不支持合并候选，验收来源不能冒用其他主体。未跑历史全套、Desktop 构建/原生/人工、部署、恢复或容量；无本包新增镜像，隔离数据库/容器按原夹具清理。
- 进行中：无源码实施剩余项，V01～V04 已交付。阻塞与风险：无新增实施阻塞；上述真实准备及支持限制保留。投入和剩余总量待估。下一项：P2.5-04 只读审查，待后续授权，本次不启动。
- 交付核对：UTC `2026-10-29T10:53:38.424002+00:00`，29 份暂存文本严格 UTF-8、14 份 Python AST、243 个本地 Markdown 链接与暂存差异格式通过。fetch 后 dev 与 origin/dev 无分歧；用户原表格排版保持独立的 10 行新增/10 行删除未暂存差异，已有 `.playwright-cli/` 不入库。源码冻结后仅补记本条与文档结果。
- Git：本包按明确路径提交推送 dev；保留用户原计划排版与 `.playwright-cli/`，不创建 main PR、tag 或 Release。最终状态以实际引用核对为准。

## 2026-10-29：P2.1-A11 真实单 Agent 工程循环证据

- 授权与范围：依据用户要求完成 A11；入口 `dev / c5b5208`，已有 `.playwright-cli/` 保留且不入库。PLAN 修订 64，仅承接受控 notes 单 Agent 工程循环及其实际阻塞接缝，不启动 P2.5/P2.3 或重跑无关历史方法。
- 已取得真实闭环：UTC `2026-10-29T09:22:16Z`～`09:29:34Z`，Task `a4519fe8564b42298c3e6978f9649f7a`、Session `agent-session-5f6a5ec6d32a42859ba6669be950f733`；5 个有界 Run、26 条真实供应商请求、25 次工具调用，无普通人工继续或原操作补报，最终 `submitted / agent_candidate_ready`。模型自行物化、定位、精确修改、运行、按真实 404 修复、必要自测、dispose、固定候选及构建；正式验收和 Task 完成未代填。
- 实际功能证据：探针 `devmarker_status=404 → 200`，200 的正文摘要匹配精确 JSON `{"marker":"p2-a11-r1"}`；语法 exit 0，diff 仅 `backend/app/main.py`。候选 `candidate-3fc6edadfc0e4dedb68f1854920c8af2`、commit `b471238458bd4f062987c97cdf9c98d2a7956b59`；构建 `build-operation-0ed07c4457dd4fc49e9ff479aaea4336` 为 succeeded、exit 0、content_verified true，三角色 OCI 制品和实际停止证据齐全。详见 [A11 记录](docs/acceptance/p2/p2-1-a11.md)。
- 实际接缝修复：重复 x-request-id 取首标识；worker 两表 INSERT/一列 UPDATE；删除已失效 runtime.observations 赋值；重复维护另存证据；已停 PID0/无自动重启记录保留磁盘占账、不再冒充活动执行；开发检查 r2 外显原探针状态/摘要；候选 app 源码按实际字节构建及核验。仅既有 app/*.py 可变，其它固定文件、锁、迁移、成员/字节上限不变。
- 制品边界：后端配方 r3 在独立 runtime-check 阶段导入应用，最终镜像从未执行候选的层继承，仅复制检查 JSON；静态复核及最终真实构建通过。没有新增服务、依赖或执行框架。
- 固定历史预算：完整工程历史实测超过原 128KiB，最终保留完整 SDK 消息/结果，将源码与数据库固定为 256KiB；撤回临时 instructions、上下文和回执裁剪。最终最大规范历史 `180822` 字节，旧历史前缀/工具配对均核对；请求数、输出、时间、费用和 16KiB Run 结果门禁不变，无运行时扩额/自动摘要。
- 版本与输入：八处 Python/npm/Cargo 清单及锁为 `0.24.1`，依赖未变；迁移 `0018_p2_agent_environment`、`0019_p2_history_limit` 从 0017 线性前进；DBOS 应用仍 `cloudhelm-hub/0.7.0`，权威设计不变。最终 26 份代码/元数据/配方字节由 `.thesis-work/p2-1-a11/source-freeze-final.json` 固定，交付前复核 SHA-256 `599d88604558bf0b0c33bc8bd3235402f2d151c327fff8abb405ae9270c833d6`。
- 费用：最终 26 条请求均有供应商 usage 和精确计算费用，合计 USD `0.017348980000`；全轮方法按 request_record_id 去重 275 次，已知计算费用 USD `0.168554980000`，另两次未知各保留 USD 0.10。兼容供应商实际账单未知；准入总预算 USD 5、最终方法声明 USD 3.60，无自动扩额。
- 必要窄核对：重复/合并/单/缺失响应头四例；固定参照、可变 app 摘要及锁/迁移/新增成员拒绝；同一真实隔离库 worker 下 150KB 历史可写、超过 256KiB CHECK 拒绝，探针全部回滚。最终源码冻结、18 份 Python AST、八处版本通过，uv lock --check --offline（49 包）及差异检查通过。临时裁剪试验不作为最终实现或通过结论。
- 证据：最终原始安全报告 SHA-256 `c2bb229866a9e8a0be99bdc41781979f07e6467911f88c8094ef150b37a7f06a`；主方法 `run.py` 最终实际 SHA-256 `e914680a02520e6baf8e36dc540b84d0b9bd746c06ca428cf3b1b2dada2618c5`，后处理于 UTC `2026-10-29T09:33:45.557076+00:00` 核对精确正文摘要及全部退出事实 passed。方法/请求/原始失败保留于忽略目录，未加入公开提交。
- 收尾：最终两个原资源预留均 released，CPU/内存/PID/瞬态磁盘/重槽占账为 0；真实 daemon/后代及组停止、loop 分离。原 16GiB backing/owner 和用户原 8GiB 保留占账不释放。经用户明确授权只移除退出的 C08 容器，两处宿主来源和原 closeout 摘要不变；未全局 prune。一个已结束隔离方法的原 unknown 构建报告在物理停止后归档，四份原始记录摘要未变，不作为产品恢复能力。
- 限制与风险：WSL 观测到墙钟回拨，未调整时间/放宽认证，不给出性能或可信时间结论；共享历史 journal 的 worker 关闭仍可能 cleanup_unconfirmed，本轮另按原资源身份确认物理收束。该项不证明完整 worker 退出/恢复、独立验证/审查、部署、容量、Native 或人类验收。
- 规模评估：UTF-8 逻辑行计数，Runtime 应用 289、历史表 77、后端输入 126、后端构建服务 182、共用构建边界 288 行；两个迁移按声明式自然结构维护。原生命周期 1037 行，本包仅删一行残留缓存赋值；撤回临时投影，保留现有职责，不为行数机械重构无关代码。
- 交付核对：UTC `2026-10-29T09:42:25.730303+00:00`，34 份暂存文本严格 UTF-8、16 份改动 Python AST、28 个新增本地链接及暂存差异格式通过；改动 Python 路径→SHA-256 映射摘要 `a77b5e850f8e5e410fcb1fe03dafafbd859b570a87f6ff860f44cb916bee6495`。源码未再变化，本条仅补记已发生结果。
- 进行中：无 A11 实现或验证剩余项。无 A11 实施阻塞；完整 P2 及上述支持限制保留，投入与剩余总量待估。下一项：P2.5-03 独立验证角色，待后续授权，本次不启动。
- Git：本包源码、说明和记录一并提交推送 dev；保留已有未跟踪目录，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.1-A10 Task 入口接线

- 原因与授权：用户要求依据文档快速完成 A10，避免过度设计、非必要代码和无用测试。入口 `dev / 1b51fa0`；已有 `.playwright-cli/` 保留且不入库。
- 影响与预期边界：复用现有 Task 命令/取消/核对、Session/Run、SDK/Gateway 和文件 diff；补服务端当前上下文装配、同事务启动/显式继续和既有 Task 页的真实结果读取，不新增数据库、依赖或平行执行链。
- 计划与协作：PLAN 修订 62；T02 由新的 `gpt-6.1-terra / max` 小任务仅负责 Desktop 页面/类型/Rust 路由，主会话负责不重叠的 API/领域接线和最终文档/Git。
- 已实现：`POST /api/tasks/{task_id}/agent-runs` 由服务端读取当前 InputSet/声明/工作项/权限装配开发上下文和有界策略；缺失工作区沿原创建服务绑定同一工作项。命令、工作项/工作区、Session/Run、WorkflowBinding 与原 DBOSClient 入队同事务提交，失败回滚，原命令主体可恢复；同键重投保留原回执，异正文拒绝。
- 已实现继续与控制：显式继续按原 Session 版本/归属、已提交历史及原策略创建新 Run；活动 Run、旧版本、未结束的原等待与 Task 关闭不能绕过。初始旧工作流仍受 Task 原版本限制。取消与控制核对沿已有命令，不新增暂停、轮询、重试或执行状态机。
- 已实现展示：既有 Task 页可发起/继续并查询 Session/Run、实际工具结果/交接、已知/未知费用及等待原因；diff 按该 Session 的明确工作项读取，前后复核权限/binding。操作查询/工作区写入权限不足时 UI 禁用对应入口，防止合法只读角色因额外 403 丢失当前范围。结果有界，过滤完整历史/prompt/参数及敏感路径；识别到秘密的补丁整体遮罩。
- 自动开发核对：UTC `2026-10-28T17:25:41.874353+00:00`～`17:25:58.923559+00:00` 五组真实隔离 PostgreSQL/HTTP/DBOSClient 方法通过，覆盖来源导入、权限/幂等/工作项、历史继续、等待、入队回滚和取消。首次两次方法准备的修订/调用参数错误已纠正，未据此调整产品；最终方法 SHA-256 `82e6ec3cecc90e724018c9f1f3ae47441d5c6a7ba4afe96a90c145cb7a5da15a`。每次临时数据库和私有目录均已正常清理，最终 `cleanup=complete`。
- 差异核对：UTC `2026-10-28T17:28:56.253950+00:00`～`17:28:56.423695+00:00` 真实 Linux 临时 Git/files 方法通过：文本差异、工作项/binding、多行敏感内容遮罩及敏感路径排除；方法 SHA-256 `c86d894ffd14d5201665abab40fb3b3ee5dd7f0601757fa42a8084268b92c53a`。来源行和 Registry 为夹具，完整范围见 [A10 记录](docs/acceptance/p2/p2-1-a10.md)。
- 必要检查：Windows `npm.cmd run build`（TypeScript/Vite，41 模块）和 `cargo check --locked --offline` 最终 `0.24.0` 通过；WSL `uv lock --check --offline`（49 包）、12 份本包 Python AST 通过。公开契约核对通过，Hub 63 路径/65 操作/160 schema，Hub/Remote 快照一致；只新增本包三路由/schema，保留旧契约。
- 版本与主要文件：Python/npm/Cargo 清单及锁八处同步 `0.24.0`，依赖不变；新迁移 `0017_p2_agent_entry` 线性承接 0016，仅赋予 API 登记所需的 Session/Run INSERT 及 Session state UPDATE。DBOS 应用仍为 `cloudhelm-hub/0.7.0`，权威设计不变。主要为 Task 入口/投影/文件读取、原注册/工作区创建、Hub 路由/运行时、Desktop AgentPanel/TaskPanel/原生白名单、契约快照及 Runtime/Desktop/实施映射 r10/README/AGENTS。
- 规模评估：UTF-8 逻辑行计数，新入口/投影/差异模块 208/205/60 行，原注册 190 行，AgentPanel 138 行，公共契约 41 行。入口上下文装配和聚合投影超过函数 60 行评估线，分别集中一次启动装配和有界批量读取，保留现有职责，不为行数抽取单次 helper。生成的 OpenAPI 和版本化清单不按普通源码统计。
- 交付核对：UTC `2026-10-28T17:36:31.006982+00:00`，本包 33 份文本严格 UTF-8、12 份 Python AST、44 个新增本地链接及八处版本字段通过。17 份产品源码路径→SHA-256 映射摘要为 `55cdc5d5b289275c300d2f2855e1f1d9d8f034f195dd9829b38eed516d582856`；`git diff --cached --check` 通过，fetch 后 HEAD 与 origin/dev 无分歧。该核对后仅追加本条证据和对应验收记录，不改变源码或既有通过方法输入。
- 未执行：真实模型/收费请求、模型自主工程修复、受管应用容器/物理构建/候选冻结、正式验收、部署/容量、Desktop 原生连接/交互及人工验收。没有创建开发镜像，仅使用既有固定 PostgreSQL 镜像建立唯一临时库，无本包替代镜像待清理；A06 原归档资源核对前置保留。
- 进行中：无，T01～T03 源码与定向开发核对已交付。阻塞与风险：无新增实施阻塞；A06 与真实模型工程、原生/人工验收限制见上。投入及剩余总量待估。下一项：P2.1-A11 真实单 Agent 工程循环证据，本次不启动。
- Git 交付：本节与本包源码/说明一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.1-A09 有界开发循环

- 原因与授权：用户要求依据文档快速完成 A09，避免过度设计、非必要代码和无用测试。入口 `dev / b4f99cd`；已有 `.playwright-cli/` 保留且不入库。
- 影响与预期边界：复用现有 SDK/Gateway 及 A03～A08，只补实际反馈循环、结构化交接和停止时的历史保存；不新增状态机、数据库或依赖，不自动启动 A10/A11、收费模型或部署。
- 计划与协作：PLAN 修订 61，L01 由新的 `gpt-6.1-terra / max` 小任务只负责 SDK；主会话负责不重叠的契约/反馈/应用接线，另一个新小任务只读核对集成。
- 已实现：L01/L02。r2 开发指令沿既有 SDK/Gateway 串起读取/定位、最小修改/diff、环境刷新、必要检查及失败修复、固定候选构建/交接。新增结构化 DevelopmentHandoff；当前实际候选注册、工作区 binding、InputSet/控制/输入修订核对后才生成 submitted/delivery 引用。该引用指向持久 Run 交接，不代表正式验收、人工审查或 Task 完成。
- 已实现停止：单 Run 可配置无进展阈值默认 2 次重复已见反馈，判重排除开发检查本次时间及派生 evidence_digest，保留完整实际摘要；同轮请求上限同时触发时记录无进展。人类问题、无进展、预算/权限、超时/未知保存明确原因与下一步并暂停；请求到限沿 continue_required 交接，不自动扩额或入队普通继续 Run。长工具仍用原 Operation/WaitCondition 续接，崩溃及未知结果按原身份核对。
- 已实现兼容及历史：保留 SDK 实际新消息，包括边界停止和未知错误前的工具反馈，不补造模型或工具结果。旧 r1 文本协议保持，停止原因同样归档；旧存储正文缺新增策略字段时原请求重投仍返回原身份，异正文拒绝。同一 Session 不自动切换指令修订，既有历史/结果上限不变。
- 定向结果：首次 `2026-10-28T16:49:37.270266+00:00`～`16:49:37.929796+00:00` 五组 passed；只读集成核对发现检查时间戳影响判重、无进展与请求上限竞争、非 r2 原因丢失、候选旧输入及新增默认字段影响原摘要，均作必要修正。仅补验受影响方法后，最终 `2026-10-28T16:57:12.060105+00:00`～`16:57:12.752735+00:00` 六组 passed。方法 SHA-256 `ffdb74d9baecb5a0abfda70c546874086bf42401e858ac6626ef420760a104b8`，详见 [A09 记录](docs/acceptance/p2/p2-1-a09.md)。
- 证据边界：实际 PydanticAI/Responses/ToolGateway、异步超时、Linux 临时源码和 compile；供应商回复/准入回调、文件与候选路由、UoW/授权/领域记录为夹具。未调用真实模型、受管 Runner、物理构建/冻结、数据库或 DBOS worker，不把固定回复的修复链写成模型自主工程验收。
- 版本与主要文件：Python/npm/Cargo 清单及锁八处同步 `0.23.0`，依赖不变；数据库 head `0016_p2_merge_queue`、DBOS 应用 `cloudhelm-hub/0.7.0` 及权威设计版本不变。主要为 `development.py`、SDK/应用/上下文/原注册及 P2 内部契约，Runtime、实施映射 r9、README、AGENTS、计划和本包记录同步。
- 规模评估：按 UTF-8 逻辑行统计，新开发交接模块 66 行，应用/上下文/注册/SDK/契约分别 289/155/185/214/150 行；应用 advance/finish 和 SDK turn 超过函数 60 行评估线，分别集中单 Run 接线、统一提交事务及 SDK 出站/历史边界，保留既有职责，不为行数抽取单次 helper。口径排除依赖、锁、生成物和一次性方法。
- 交付核对：`2026-10-28T17:01:21.246530+00:00` 20 份文本严格 UTF-8、6 份 Python AST、231 个本地链接及八处版本字段通过；产品源码摘要映射 SHA-256 `a6fcbc7a42f6a3e929974487561869b640197c6aa5f81ea57f8579138fea9104`。WSL `uv lock --check --offline` 通过（49 包），`git diff --check` 通过；fetch 后本地 dev 与 origin/dev 无分歧。
- 未执行：真实受管容器、物理构建/候选冻结、Hub 数据库/DBOS 持久链、收费模型、正式验收、部署/容量、Desktop 构建/原生及人工验收。无 HTTP、数据库、依赖或工作流步骤变化，不重复 OpenAPI、前端构建或历史套件；未创建镜像，无本包替代镜像待清理。A06 原归档执行核对前置保留。
- 进行中：无，L01～L03 源码和定向开发核对已交付。阻塞与风险：无新增实施阻塞；真实受管环境证据仍受 A06 前置限制。投入及剩余总量待估。下一项：P2.1-A10 Task 入口接线，本次不启动。
- Git 交付：本节与本包源码/说明一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.1-A08 项目自测、静态检查及结果反馈

- 原因与授权：用户要求依据文档快速完成 A08，避免过度设计、非必要代码和无用测试。入口 `dev / 762ead2`；已有 `.playwright-cli/` 保留且不入库。
- 影响与预期边界：复用 notes 开发环境、受管只读探针及现有工作区/Run 门禁，增加固定后端语法与 API 自测工具；结果绑定工作区版本/代次、源码摘要和检查方法。短时只读检查不新增长操作、数据库、依赖或执行框架，独立正式验收资产及报告保持原门禁。
- 计划与协作：PLAN 修订 60；K01 由新的 `gpt-6.1-terra / max` 小任务维护两份参数/Gateway 文件；主会话负责 K02 Runner、Runtime 接线和文档；K03 由另一小任务定向核对 Gateway，主会话完成实际方法与交付检查。
- 已实现：`workspace.check` 接入开发角色白名单、上下文参数及 worker；固定 `backend.syntax` 编译检查 app/migrations、`backend.http` 复用 notes 只读 GET 探针。检查在事务外执行，前后核对当前 Run/权限、Task/WorkItem、工作区版本/代次、环境修订和未收尾操作；Runner 复核实际源码摘要及登记容器，返回真实退出码、失败详情、方法/输入与证据摘要、UTC 时间。超时保留 unknown；编辑后须先用原 resume 刷新环境绑定。
- 自动开发核对：`2026-10-28T16:29:31.112348+00:00`～`16:29:32.004621+00:00`，真实 Python 子进程/临时文件和本机 HTTP 服务验证语法/API 成功与失败、ready 503/退出码 84、超时 unknown、源码变化拒绝及无 pyc。`16:31:09.901976+00:00`～`16:31:09.941818+00:00`，Gateway 参数/四种非开发角色/当前归属/旧版本/待处理/事务外执行/结果回查通过；Runtime 接线静态核对通过。命令、方法 SHA-256 与限制见 [A08 记录](docs/acceptance/p2/p2-1-a08.md)。Gateway 方法首次导入路径缺失，修正方法后通过，产品未改。
- 证据限制：controller、Docker 登记/调用、环境 spec、UoW、权限、记录及 Runner/SDK 接缝使用夹具；实际运行的是映射到临时源码根/端口的固定 Python 检查和合成 HTTP 服务，不是实际 notes/FastAPI、数据库或受管容器证据。方法分别覆盖产品边界，不新增常驻测试。正式验收资产、入口、断言及报告未改，开发反馈不形成 VerificationRun 或 Task 完成事实。
- 版本与说明：Python/npm/Cargo 元数据及锁同步 `0.22.0`，八处字段一致；依赖、数据库 head `0016_p2_merge_queue`、DBOS 应用 `cloudhelm-hub/0.7.0` 与权威设计版本不变。Runtime、实施映射 r8、README、AGENTS、计划及本包记录同步。主要新增文件为两份参数/Gateway 和 `services/dev-runner/workspace_checks.py`，其余仅接线/版本/说明。
- 规模评估：按 UTF-8 逻辑行统计，新参数/Gateway/Runner 为 20/88/121 行；Gateway 查询和 Runner 单次检查约 65～70 行，分别集中于一次检查的当前门禁和物理反馈，不为行数拆单次 helper。其余本包改动 Python 均不超过 300 行，最大 252 行；不扩展或重构既有生命周期。
- 交付检查：`2026-10-28T16:33:58.082570+00:00` 本次 24 份文本严格 UTF-8、10 份 Python AST、223 个本地链接和八处版本字段通过；产品源码摘要映射 SHA-256 为 `8ca6facf20fd46775f65e636432bb3cade08c4843ea1ff1123420e209c90d586`。WSL `uv lock --check --offline` 通过（49 包），`git diff --check` 通过；fetch 后 HEAD 与 origin/dev 无分歧。
- 未执行：真实受管容器、Hub 数据库/DBOS 持久链、收费模型、正式验收、部署/容量、Desktop 构建/原生及人工验收。无 HTTP、数据库、依赖或工作流步骤变化，不重复 OpenAPI、前端构建或历史套件；未创建镜像，无本包替代镜像需要清理。A06 原归档对象未读取或处置，不绕过资源门禁。
- 进行中：无，K01～K03 已交付源码与定向开发核对。阻塞与风险：无新增实施阻塞；真实受管环境证据仍受 A06 原归档核对前置限制。投入及剩余总量待估。下一项：P2.1-A09 有界开发循环，本次不启动。
- Git 交付：本节与本包源码/说明一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-29：P2.1-A07 固定候选构建及结果读取

- 原因与授权：用户要求依据文档快速完成 A07，避免过度设计、非必要代码和无用测试。入口 `dev / 71f7606`；已有 `.playwright-cli/` 保留且不入库。
- 影响与预期边界：复用既有候选冻结、BuildRun、固定 notes 构建声明、受管 Runner 和可靠等待；只补薄工具与准确日志/失败读取，不新增依赖、数据库或执行框架，不启动 A08、收费模型或部署。
- 计划与协作：PLAN 修订 59；B01 由新的 `gpt-6.1-terra / max` 小任务负责参数/Gateway；主会话负责 B02 Runtime、原结果等待/通知、worker 与输出接线；B03 由另一个新的同配置小任务定向核对，主会话同步文档与 Git。
- 已实现：`workspace.submit_candidate`、`build.request`、`build.result` 接入开发角色、当前 Task/WorkItem、原候选冻结和 BuildRun。构建声明由服务端从独立候选真实字节计算，模型不能传命令或构建定义；事务外读取后在原短事务重查 Run 并同事务入队。同参重投返回原操作，异参/跨工具身份冲突拒绝。结果绑定固定输入、原主体与查询权限，读取后复核 Run。
- 等待与输出：候选和构建结果沿原 `query_operation/await_operation`，终态登记与通知在同一 UoW；accepted/running/unknown 保留等待。后端构建/依赖检查和前端命令在实际返回后保存经秘密筛选的最多末尾 64KiB，保留实际退出码、UTC 与截断标记；返回最多 8192 UTF-8 字节并提供续读偏移。结果查询只读原 journal，核对准确 BuildRun，不创建 Runner、执行命令或补造旧日志。正式验证环境及事实仍由原固定候选领域登记。
- 定向结果：WSL Ubuntu-24.04 / Python 3.12.13，首次 `2026-10-28T16:10:16.695122+00:00`～`16:10:16.960972+00:00` 的 Gateway、Runtime、等待/通知三组 passed；真实私有目录组发现 `exists_at` 不支持多级路径而 failed。主会话改为逐级打开原目录，仅对受影响组补验，`2026-10-28T16:13:14.674556+00:00`～`16:13:15.027921+00:00` passed；秘密筛选、64KiB 截断、UTF-8 分页、退出码 17、失败原因、记录不匹配和旧/缺失日志均覆盖，读取前后无新增目录。方法摘要及命令见 [A07 记录](docs/acceptance/p2/p2-1-a07.md)。
- 证据限制：UoW、授权/记录、领域接收/入队、模型 SDK 与操作观察使用夹具；通知核对调用顺序及同一 UoW。真实 Linux 临时目录读写结合内存 CompletedProcess 样例，不是实际 BuildKit 构建。补验 18 份源码运行前后摘要一致；与首轮相比仅 `engineering_build.py` 的结果读取函数修复，其余 17 份相同，因此未重跑原三组。没有新增常驻测试。
- 版本与说明：源码及 Python/npm/Cargo 元数据和锁同步 `0.21.0`，八处字段一致；依赖、数据库 head `0016_p2_merge_queue`、DBOS 应用 `cloudhelm-hub/0.7.0` 与权威设计版本不变。Runtime、实施映射 r7、README、AGENTS、计划和本包记录同步。主要文件为新构建参数/Gateway、`services/dev-runner/build_logs.py`、原 Runtime/操作及 worker 构建接线。
- 规模评估：按 UTF-8 逻辑行统计，新参数/Gateway/日志保存为 41/177/20 行，worker 构建为 157 行；原 engineering_runtime 增至 307 行，仍是现有物理适配的组合入口，本次只增加两个短适配及 client 引用，不为行数拆新层。Gateway 提交函数 62 行，集中处理原候选/构建命令，沿原边界保持局部实现。
- 交付核对：`2026-10-28T16:12:53.092438+00:00` 本次 30 份文本严格 UTF-8、16 份 Python AST 和八处版本字段通过；`uv lock --check --offline` 通过（49 包），`git diff --check` 通过。未改 HTTP、数据库或工作流步骤，不重复 OpenAPI、前端构建或历史套件；最终文档链接与 Git 结果在收尾核对。
- 未执行：收费模型、真实 Hub 数据库/DBOS worker 持久恢复、BuildKit 完整构建、部署/容量、Desktop 构建/原生及人工验收。未创建新镜像，无本包替代镜像需要清理；A06 旧归档对象未读取或处置，原资源门禁保留。
- 进行中：无，B01～B03 已交付源码及定向开发核对。阻塞与风险：无新增实施阻塞；真实物理支持须另取证，A06 原归档仍须按原身份核对。投入与剩余总量待估。下一项：P2.1-A08 项目自测、静态检查及结果反馈，本次不启动。
- 最终收尾：`2026-10-28T16:16:32.087293+00:00` 本次 30 份文本严格 UTF-8、16 份 Python AST、219 个本地文件链接通过；补验方法 SHA-256 及 worker 源码 SHA-256 与上述证据一致。Git fetch 后开发分支与 origin/dev 无分歧；本包之外仅保留原 `.playwright-cli/`。
- Git 交付：本节与本包代码/说明一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-28：P2.1-A06 依赖准备与开发环境工具

- 原因与授权：用户要求依据文档快速完成 A06，避免过度设计、非必要代码及无用测试。入口 `dev / e3e9f37`；已有 `.playwright-cli/` 保留且不入库。
- 影响与预期边界：复用已有 notes 后端依赖准备、环境启停/状态、Runner 资源和原操作等待，只增加薄 Gateway 及受限日志读取；不新增依赖、数据库、执行框架或任意 shell，不启动 A07/A08。
- 计划与协作：PLAN 修订 58；N01/N02 由两个新的 `gpt-6.1-terra / max` 小任务分别负责 Runner 日志及参数/Gateway；主会话负责 N03 注册、领域准入、原等待和结果通知、worker、必要核对及文档/Git。
- 已完成实现：`workspace.prepare_environment/control_environment/environment_status/environment_logs` 已接入原 Runtime、Context schema、开发角色及当前工作项门禁。准备/控制沿 P1.2 原依赖与环境规格、稳定调用及规范参数摘要、原事务/DBOS 入队执行；规格读取后重查当前 Run。环境操作复用原 query/await、最终 observation 和同事务等待通知，pending/unknown 不伪装成功；同次调用跨编辑/物化/环境工具冲突明确拒绝。
- 日志范围：只读附着准确登记的 backend/postgres 运行中非 TTY 容器约一秒，内存捕获最多 64KiB/160 行，筛选后回传最多 8192 UTF-8 字节，保留容器身份、UTC 窗口及截断标记。沿用 Docker none 驱动，不新增持久日志；空窗口与无历史准确标记，关闭连接不停止容器。秘密筛选沿 A03 范围，不保证任意未知格式；原操作主体撤权仍按原控制器拒绝。
- 定向 Gateway 结果：WSL Ubuntu-24.04 / Python 3.12.13 / uv 0.11.29，`2026-10-28T15:02:48.032430+00:00`～`15:02:48.199665+00:00` 六组 passed，13 份产品输入前后一致。覆盖准备/三种控制、同参重投/异参及双向跨工具冲突、作用域/过期 Run、状态/日志后置准入、同事务准入/入队/通知、原操作查询/等待及 Runtime 角色/批次。UoW、授权、持久记录、观察和 SDK 为夹具，没有真实模型或数据库/worker 持久流程结论。
- 真实日志结果：Docker 29.1.3，`2026-10-28T15:05:16.468187+00:00`～`15:05:20.995702+00:00` 一次 passed，四份产品输入前后一致。固定 Python 镜像临时容器的真实 stdout、内存秘密样例筛选及行/字节截断通过；关闭附着后容器仍运行，随后准确停止并删除该临时对象。未新增镜像或改动已有容器；Runner 另有一次合成 Unix socket 窄核对，真实日志方法已覆盖最终产品源码。
- 实际环境尝试与阻塞：一次固定 notes 生命周期方法于 `2026-10-28T15:01:50.694515+00:00` 开始，8GiB 专用受管存储与隔离 Runner 账本创建后，在原资源 accept 阶段拒绝，整体 failed，尚未启动 notes 或安装项目依赖。临时 backing 删除、loop 分离和真实回收均确认，剩余占账 0。随后只读清单发现原归档容器 `f9d72ae5d507` 带 CloudHelm 标签，匹配旧执行核对前置；保留原对象，不绕过 `resource_legacy_execution_requires_reconciliation`。原归档操作负责人须先按原身份核对并安排获准处置，再补本候选真实环境证据。
- 版本与说明：软件及 Python/npm/Cargo 元数据/锁同步 `0.20.0`；依赖、数据库 head `0016_p2_merge_queue`、DBOS 应用 `cloudhelm-hub/0.7.0` 和权威设计版本不变。PLAN 修订 58、实施映射 r6、Runtime、README、AGENTS 及 [A06 记录](docs/acceptance/p2/p2-1-a06.md) 已同步，方法 SHA-256/命令及夹具边界见记录。
- 规模评估：按 UTF-8 逻辑行统计本次改动 Python，新参数/Gateway/实时日志为 52/156/121 行；Gateway 提交 68 行、日志单次流处理 101 行，分别集中于一次提交和一次 socket/帧处理，不为行数额外拆 helper。既有 Docker 477 行、生命周期 1038 行仅增加 TTY 事实和登记日志入口，未扩展或重构既有生命周期；其它改动模块均不超过 300 行，原长函数按原职责保留。
- 交付检查：`2026-10-28T15:14:33.879048+00:00` 严格 UTF-8 32 份文本、18 份 Python AST、209 个本地链接、8 处版本字段通过；产品输入映射聚合 SHA-256 `8eb4510e3dc1459b39ea005fce3090e70abc26e96845384dcb16cc9b594a5f03`。`uv lock --check --offline` 通过（49 包），`git diff --check` 通过。无 HTTP/schema 变化，不重复 OpenAPI、前端构建或历史套件。
- 未执行：收费模型、真实 Hub 数据库/DBOS worker 持久链、构建/自测、部署/容量、Desktop 构建/原生及人工验收；本包未扩展 A07/A08，无新增常驻测试、依赖、数据库或开发镜像。
- 当前状态：N01/N02 及 N03 源码、定向核对和说明已交付；真实 notes 启动物理出口待原归档对象核对，不能宣称该出口或完整工程循环已通过。投入及剩余总量待估。下一项拟安排 P2.1-A07 固定候选构建，本次不启动；物理证据按上述前置另补。
- Git 交付：本节与本包源码/说明一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，忽略目录方法不入库，不创建 main PR、tag 或 Release。

## 2026-10-28：P2.1-A05 文件创建、补丁修改与差异工具

- 原因与授权：用户要求依据文档快速完成 A05，避免过度设计、非必要代码及无用测试。入口 `dev / 7327877`；已有 `.playwright-cli/` 保留。
- 影响与预期边界：沿既有 Gateway、工作区变更/内容暂存、稳定操作、写入权及候选链，新增开发角色的创建、精确文本补丁及差异工具；不新增依赖、数据库或通用执行框架，不启动 A06。
- 协作与主要文件：PLAN 修订 57；E01 由新的 `gpt-6.1-terra / max` 小任务维护 `packages/contracts/p2/workspace_edits.py`、`modules/agent_runtime/code_editing.py`；主会话负责 E02 的编辑 Gateway、Runtime/worker、文件 diff 与原回执通知接线；E03 两个新的小任务分别核对物理链及 Gateway，主会话维护说明与 Git。
- 已完成实现：`workspace.create_file/apply_patch/diff` 限当前开发角色的 Task/工作项，准确匹配工作区版本/写入代次、manifest 及旧文件摘要。补丁只替换唯一旧文本，保留 mode；正文限 64KiB，秘密路径/明显秘密正文及不变修改拒绝。内容暂存在短命令事务外，命令及 DBOS 入队仍同事务；稳定 Run/tool-call 身份与规范参数摘要去重，原 Operation 可查询/等待，变更登记同事务唤醒原等待。真实文件修改沿既有候选链固定，不新增数据库或另一套状态/执行框架。
- 规模评估：新增编辑参数、准备器及 Gateway 分别 74/74/80 行；改动 Python 模块最大为既有 engineering_runtime 的 291 行，均不超过 300 行。编辑准备函数 65 行，集中负责一次有界变更准备；既有单轮推进、提交、声明式上下文和 worker 启动仍为单一职责，未为行数拆出无意义 helper。
- 版本与同步：源码及 Python/npm/Cargo 元数据/锁同步 `0.19.0`，依赖不变；数据库 head 保留 `0016_p2_merge_queue`，DBOS 应用保留 `cloudhelm-hub/0.7.0`，权威设计版本不变。PLAN 修订 57 标记 A05 交付、下一项 A06；实施映射 r5、Runtime 使用说明、README、AGENTS 与 [A05 记录](docs/acceptance/p2/p2-1-a05.md) 同步。
- 实际物理结果：WSL Ubuntu-24.04 / Python 3.12.13 / uv 0.11.29，`2026-10-28T14:35:34.373927+00:00`～`14:35:35.706932+00:00` 三组 passed。真实 bare Git、WorkfileStore 和文件服务完成普通/可执行文件创建、精确补丁、diff、物理操作重投及旧版本/代次等拒绝；真实 CandidateStore.capture/query/open_candidate 的三份候选字节与修改一致。冻结控制器仅沿原实现读取 Docker 只读清单及按需受限 inspect，没有启动/停止容器；临时对象自动清理。binding/操作 resolver 为夹具，旧代次核对不冒充完整人工接管流程。
- 实际 Gateway 结果：同环境，最终 `2026-10-28T14:38:51.855554+00:00`～`14:38:52.026236+00:00` 四组 passed。真实编辑 Gateway 请求构造/同参数重投/异参数冲突、归属与权限/旧 Run/接管及暂存后的新门禁、真实 current_run、操作查询/等待/结果通知、注册白名单/上下文/准入/实际 Runtime 路由及非开发角色拒绝通过。首轮四组已通过，补充真实注册白名单调用后重跑该方法，产品输入未变。UoW、数据库记录、身份授权、物理准备、回执登记及 SDK 推进为受控夹具，不宣称数据库、真实模型或 DBOS 恢复通过。
- 输入及交付核对：两份方法各核对 17 份产品输入运行前后不变，方法 SHA-256 和运行命令见 A05 记录。`2026-10-28T14:41:10.555661+00:00` 再次核对方法/产品输入，物理输入映射聚合 SHA-256 `c98f19e44f841bd05096afabbfffb11639c4e8e766a0112a3edfe27d2479927b`、Gateway 映射 `97ae207b7f0dc5c5e37b00ef4bfb537264c739fe6ae156ee743eb8aec42912a7`；30 份文本严格 UTF-8、16 份 Python AST、202 个本地链接、8 处版本字段通过。`uv lock --check --offline` passed（49 包），`git diff --check` 通过；没有 HTTP/数据库契约或工作流步骤变化，不重复 OpenAPI 与历史全流程。
- 未执行与支持限制：无新增常驻测试、依赖、数据库表或开发镜像。未执行收费模型、真实数据库/worker 持久流程、故障、工程运行/构建/自测、部署/容量、Desktop 构建/原生或人工验收；本包只接通 A05，不提前执行后续包。创建要求父目录存在，补丁仅单个精确替换；秘密筛选可能拒绝含敏感字段名的普通源码，且不保证识别任意未知格式。当前 diff 为观察，正式证据仍绑定固定候选。
- 进行中：无，E01～E03 已收尾。阻塞与风险：无新增实施阻塞；完整工程循环和真实模型证据仍待后续包，投入与剩余总量待估。下一项：P2.1-A06 依赖准备与开发环境工具，待用户安排，本次不启动。
- 收尾文本：`2026-10-28T14:42:32.231626+00:00` 在最终说明及进度同步后核对 7 份 Markdown 严格 UTF-8、203 个本地链接及 `git diff --check`，均通过；产品源码及七组方法的输入未变化。
- Git 交付：本节与本包代码/文档一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-28：P2.1-A04 目录、读取与搜索工具

- 原因与授权：用户要求依据文档快速完成 A04，避免过度设计、非必要代码及无用测试。入口 `dev / 1b9ab3d`；已有 `.playwright-cli/` 保留。
- 影响与预期边界：复用既有 Run/Task/权限、工作区读取 spec、受管文件视图和秘密筛选，仅增加开发角色的目录、读取及字面搜索工具；结果绑定工作区版本、manifest 和文件摘要并支持续读，不接通写入、环境执行或固定候选审查。
- 协作与主要文件：PLAN 修订 56 的 Q01 由新的 `gpt-6.1-terra / max` 小任务维护两份读取器/契约文件；主会话负责 Q02 Gateway/worker 接线；Q03 使用新的小任务做必要定向核对，主会话同步说明与 Git。
- 已完成实现：`workspace.list_directory/read_file/search` 接入原 ToolGateway；参数在 Gateway 边界一次解析，随后复用当前 Run、Task/WorkItem 归属及 resource.read 查询，worker 在原存储准入/读锁中观察真实文件。结果保留 binding、manifest、文件摘要及截断/续读位置；搜索先筛选秘密，明确跳过过大/非文本文件。新增读取器、参数契约和 Gateway 均少于 200 行，改动 Python 模块均不超过 300 行；超过 60 行的既有 Run/上下文/worker 函数仍分别负责单轮推进、提交、声明式装配和启动，未为行数增加 helper。
- 版本与同步：源码及 Python/npm/Cargo 元数据/锁同步 `0.18.0`，依赖不变；数据库 head 仍 `0016_p2_merge_queue`，DBOS 应用仍 `cloudhelm-hub/0.7.0`，权威设计版本不变。PLAN 修订 56 标记 A04 交付、下一项 A05；实施映射 r4、Runtime 使用说明、README、AGENTS 与 [A04 记录](docs/acceptance/p2/p2-1-a04.md) 同步。
- 实际定向结果：WSL Ubuntu-24.04 / Python 3.12.13 / uv 0.11.29，`2026-10-28T14:10:00.197230+00:00`～`14:10:01.512942+00:00` 四组 passed。真实 bare Git/WorkfileStore/open_read、目录/搜索分页及 40,001 字符长行续读、路径/限额/秘密/manifest 拒绝、工作项归属/读取权限及实际 Runtime/SDK/Gateway 路由均覆盖。当前 Run、身份/权限和数据库记录、上下文装配、请求预算与费用为受控夹具，SDK 使用本地合成 HTTP 响应；未冒充真实模型或数据库权限。首轮验证方法异步夹具未 await，修正方法后通过，产品代码未改；具体方法、SHA-256 和证据边界见 A04 记录。
- 输入与文本核对：20 份实际产品源码输入运行前后及后续复核一致，方法映射摘要见 A04 记录。最终以入口提交及 18 份非 Markdown 变更文件的 RFC8785 `{base_commit, files}` 路径→`sha256:` 摘要映射绑定本包输入，摘要 `sha256:d985c2e54a352ebdb759df4c03da476bddb14d9cf6f00dcc7aa833c25aa070a0`。`uv lock --check --offline` passed（49 包）；`2026-10-28T14:16:12.953234+00:00` 核对 25 份 UTF-8 文本、11 份 Python AST、199 个本地链接、92 张表、8 处版本字段通过。首轮内存文本核对受 WSL 命令行转义影响，改为 UTF-8 标准输入后通过，未修改产品；`git diff --check` 通过。
- 收尾文本：`2026-10-28T14:17:38.4093611Z` 在最终记录同步后核对 7 份 Markdown 严格 UTF-8、200 个本地链接及 `git diff --check`，均通过；产品源码与四组方法的输入未变化。
- 未执行与支持限制：没有新增常驻测试、数据库表、依赖或开发镜像。未执行收费模型、真实数据库/worker 持久流程、故障、容器/构建、部署/容量、Desktop 构建/原生或人工验收；本次无 HTTP 变更，不重复 OpenAPI 及历史全流程。当前 manifest 不覆盖空目录增删，秘密筛选不保证未知格式；固定候选读取、后续写入/执行及完整 Agent 循环仍待对应工作包。
- 进行中：无，Q01～Q03 已收尾。阻塞与风险：无新增实施阻塞，完整工程 Agent 仍待后续包和真实证据，投入与剩余总量待估。下一项：P2.1-A05 文件创建、补丁修改和差异工具，待用户安排，本次不启动。
- Git 交付：本节与本包代码/文档一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-28：P2.1-A03 工程上下文加载

- 原因与授权：用户要求依据文档快速完成 A03，避免过度设计、非必要代码及无用测试。入口 `dev / e625b90`；已有 `.playwright-cli/` 保留。
- 影响与预期边界：复用现有 ContextPackage、InputSet、注册引用、受管 Git 与人工交还记录，将引用解析成有界可读正文；角色指令与项目文本分开，当前权限和输入继续由现有门禁裁决。不实现 A04～A11 的工程工具或完整循环。
- 执行安排：PLAN 修订 55 的 C01 由新的 `gpt-6.1-terra / max` 小任务只负责单文件固定源码读取；主会话负责内部契约、上下文/worker 接线、一次集中定向方法和交付同步。
- 已完成：需求 statement、验收 check IDs 与方法正文按已登记 InputSet 解析；固定 Git 的继承 AGENTS.md、选定源码/契约/决定/未决项按摘要与行范围读取，返回来源、截断及续读位置；原人工交还快照生成真实差异。共同/五角色 r1 指令通过真实 SDK instructions 装配，项目文本保持数据语义。
- 门禁与规模：读取前检查当前 resource.read，权限修订改变时阻止旧 Run；非开发角色拒绝当前写工具，同一 Session 的模型/角色/指令/工具变化拒绝混用历史。有限路径及正文秘密过滤、32KiB 源码正文/64KiB prompt 等上限见 [Runtime 说明](docs/development/p2-runtime.md#工程上下文加载)。只复用既有 Git、工作区和原操作，没有新增表、服务、依赖、压缩模型或常驻测试。新增装配/源码/人工差异模块分别 130/133/52 行；装配函数超过 60 行，主体为集中声明式上下文，职责单一，未为行数拆分无意义 helper；其余变更源码模块均不超过 300 行。
- 版本与主要文件：源码及 Python/npm/Cargo 元数据/锁同步 `0.17.0`，依赖未变；数据库 head 仍 `0016_p2_merge_queue`，DBOS 应用仍 `cloudhelm-hub/0.7.0`，权威设计版本不变。主要为 `packages/contracts/p2/runtime.py`、`modules/agent_runtime/{context,source_context,application,registration,admission,sdk}.py`、worker 两条内容加载接线及人工交还投影；PLAN、实施映射 r3、Runtime 使用说明、README 和 AGENTS 同步。
- 实际定向结果：WSL Ubuntu-24.04 / Python 3.12.13 / uv 0.11.29，七组 passed，最终时间 `2026-10-28T13:45:58.339314+00:00`～`13:45:59.599038+00:00`。包括真实 bare Git/继承规范/契约及续读、摘要/路径/二进制/限额拒绝、合成敏感文本过滤、授权先于读取、只读角色及引用绑定、实际 PydanticAI 的本地合成 HTTP 传输、真实临时文件的人工差异。授权/登记记录和候选回执为受控夹具；没有冒充真实模型、数据库或完整交还流程。方法 SHA-256 及首轮模板标识修复见 [A03 记录](docs/acceptance/p2/p2-1-a03.md)。
- 契约与文本核对：`uv lock --check --offline` passed（49 包）；Hub OpenAPI 60 paths / 62 operations / 155 schemas、Remote 8 paths 均匹配原快照，无 HTTP 新增。`2026-10-28T13:49:55.687874+00:00` 最终核对 25 份文本 UTF-8、11 份 Python AST、198 个本地链接、90 张表、8 处版本字段及 `git diff --check` 通过。以入口提交加 18 份非 Markdown 文件的 RFC8785 路径→摘要映射绑定产品输入，摘要 `sha256:c8e7d224018583b4b731589f9d2694c5da446eb6a8ef77a168ff2bf494a3fa66`。
- 未执行与支持限制：未调用收费模型，未运行数据库/worker 持久流程、容器/构建、故障、部署/容量或 Desktop 构建/原生/人工验收；原因是本包仅改变内容装配，现有持久/执行边界未扩展。非空 source_prefix 明确拒绝；筛选不保证识别任意未知秘密格式，来源仍须受控；角色实际循环、自动 Epoch/压缩与 A04～A11 后续能力未开放。临时文件已由方法清理，未创建开发镜像；历史结论不扩大适用性。
- 进行中：无，C01～C03 已收尾。阻塞与风险：无新增实施阻塞，完整工程 Agent 仍待后续包及真实证据，投入与剩余总量待估。下一项：P2.1-A04 目录、读取与搜索工具，待用户安排，本次不启动。
- Git 交付：本节与本包代码/文档一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-28：P2.1-A02 成熟方案复用决定

- 原因与授权：用户要求依据文档快速完成 A02，避免过度设计、非必要代码及无用测试。入口 `dev / 1410787`；已有 `.playwright-cli/` 保留。
- 影响与边界：只评估固定 OpenHands SDK `1.58.2 / d2ee0cdea60825608c2f8906eb54e1d4d264fb42` 的逐次出站、Gateway 工具委托和中断恢复三项接缝；不替换现有 PydanticAI/DBOS，不新增产品工具或依赖。
- 评估边界：PLAN 修订 54 在评估前固定候选、0 模型请求/费用预算、25 分钟总时限和停止条件；只读检出放 `.thesis-work/p2-1-a02/software-agent-sdk`，已核对忽略及无源码改动。固定提交的 MIT 许可与 SDK 清单已读取；没有安装候选依赖或创建一次性测试方法。
- 协作：新的 `gpt-6.1-terra / max` 小任务只读核对工具/恢复与许可，主会话核对模型调用路径、现有准入及集成文档；各自按边界完成，没有多引擎并行接入。
- 已完成决定：[复用决定](docs/decisions/p2/agent-reuse.md) 固定来源/版本/commit/许可及三项源码证据，决定保留现有 PydanticAI/Gateway/DBOS，OpenHands 仅参考工程循环、动作/观察和上下文分层。工具 executor/ClientTool ACK 仍需业务身份及可靠等待适配；未配对观察的动作在恢复时存在重执行路径；Chat/Responses、同步/异步和独立摘要 LLM 的出站不能只靠一个外层 listener 保证覆盖。达到预定停止条件后不扩展集成实验，不维护框架分叉。
- 文档与估算：实施映射升至 r2，PLAN 修订 54 标记 A02 决定交付并将当前入口/状态表/末尾下一项同步至 A03。不新增引擎迁移工作包；后续各项及剩余总量依据不足，继续待估。仅改本轮 4 份 Markdown，软件 `0.16.0`、数据库 head `0016_p2_merge_queue`、DBOS 应用与权威设计版本不变。
- 实际定向核对：Windows PowerShell / .NET 严格 UTF-8 解码 4 份文档，85 张 Markdown 表格列数、12 个固定 upstream 源码链接的文件及行号存在性、A02 声明唯一性、修订号和 A03 下一项核对通过；`git diff --check` 通过。首轮时间 `2026-10-28T13:19:20.8492756Z`；补齐进度链接后于 `2026-10-28T13:20:45.5396294Z` 复核 UTF-8 和最终 143 个本地链接通过。公开 GitHub REST 元数据曾遇匿名限流，已改由公开 Git tag/PyPI 固定版本及实际检出交叉核对，不读取凭据。
- 未执行与支持限制：三项 SDK 运行兼容性、整组依赖求解/第三方许可审查、模型/usage、崩溃注入、DBOS 组合、数据库/容器、构建、部署及人工验收均未执行；原因是固定源码已显示整体接入需要超出必要范围的身份/恢复适配，本包形成保留现有 Runtime 的决定即可。源码静态核对和文档通过不构成 SDK 集成、工程工具或完整 P2 验收通过。
- 进行中：无，R01～R03 已收尾。阻塞与风险：无新增实施阻塞；候选整体集成未验证，不开放其产品运行。下一项：P2.1-A03 工程上下文加载，待用户安排，本次不启动。
- Git 交付：本节与本轮 4 份文档一并提交推送 dev，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。

## 2026-10-28：P2.1-A01 Agent 结构与角色策略

- 原因与授权：用户要求依据文档快速完成 A01，避免过度设计、非必要代码及无用测试。入口 `dev / 4c5310c`；已有 `.playwright-cli/` 保留。
- 影响与预期边界：仅补齐 D01 的角色策略、开发循环与交接，以及 `docs/implementation/p2-agent.md` 的现有入口/后续工作映射；不改变状态所有权、执行协议或三端边界，不新增产品代码或占位服务。
- 协作：S01 由新的 `gpt-6.1-terra / max` 小任务仅维护 D01；主会话负责实施映射、版本引用、计划/进度和必要文档核对。
- 已完成设计：D01 §4.1～4.2 补齐协调、开发、验证、审查、运维五角色的输入、工具上限、交付和结束/升级边界，以及真实工程循环。实施说明补齐共同/角色指令模板 r1、模型配置引用、ContextPackage 装配、现有源码与后续 A03～A11 工具接缝及交接；当前仅四条 Runtime 路由、审查建议与人类批准分别标明。
- 版本与同步：PLAN 修订 53，A01 标为设计已交付，下一项改为 A02；D01 升至 v4.7.2、索引升至 v4.7.5，同步 AGENTS、总体设计页首及计划/进度引用。总体设计仍为 v4.7，软件 0.16.0、数据库 head 0016 和工作流应用版本均未变；旧实现和历史证据不自动获得新增支持。
- 实际定向核对：Windows PowerShell / .NET 严格 UTF-8 解码 7 份文档通过，105 张 Markdown 表格列数、187 个本地链接存在性、A01 任务声明唯一性、下一项/计划修订号及改动范围核对通过；`git diff --check` 通过。核对时间为 `2026-10-28T13:07:46+00:00`，源码入口按入口提交静态阅读核对，无新增持久测试脚本。
- 未执行：业务测试、模型调用、SDK 接缝实验、构建、部署和人工验收；原因是 A01 仅为设计工作包。文档核对不证明工程工具、完整 Agent 循环或 P2 产品验收通过，成熟 SDK 采用由 A02 决定。
- 进行中：无，S01～S03 文档交付已收尾。阻塞与风险：无新增阻塞；后续工程能力仍需按计划实现与取证。
- Git 交付：本节与本次 7 份文档一并提交推送 dev，结果以实际本地/远端引用为准；不创建 main PR、tag 或 Release。
- 下一项：P2.1-A02 成熟方案复用决定，待用户安排；本次不启动后续工作包。

## 2026-10-28：Agent 主线计划补齐

- 原因与授权：用户指出 PLAN 缺少 Agent 本身的设计，以及编程、运行、构建、测试和运维的具体任务；经成熟方案只读调查与拟稿后，用户明确要求“直接写入 PLAN”。入口为 `dev / 93c4ec2`，已有 `.playwright-cli/` 保留。
- 已完成文档：`PROJECT_PLAN.md` 修订至 52，增加 P2.1-A01～A11，覆盖角色设计、复用决定、工程上下文、文件读写、环境运行、构建、自测、修复循环、Task 入口及真实单 Agent 证据；追加验证/审查、协调、运维查询/调查及修复交接任务，明确依赖、交付物和退出条件。
- 复用安排：OpenHands 为工程结构参考及唯一优先作有界接缝评估的 SDK；其余候选分别用于角色、交互、上下文或运维查询参考/复用。排除 Pydantic AI Coder，保留现有 PydanticAI/DBOS 设计；实际采用及选型变化须由后续任务形成决定，未声明已锁定版本或兼容。
- 状态与估算：新增任务全部待安排，下一项拟为 P2.1-A01；既有六项 P2 交付及其证据保持原适用性，完整 P2 仍未完成。新增增量和修订后剩余总量待估，原人日基线不自动覆盖本轮范围。P2.2/P2.3/P2.4 的依赖明确指向已交付基础子包，避免整包引用形成循环或无关阻塞。
- 协作：新的 `gpt-6.1-terra / max` 小任务仅审查 PLAN 差异的依赖、状态和设计边界；主会话修改计划及本记录。主要文件仅为 `PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`；未修改代码、权威设计、软件/数据库/工作流版本或创建占位实施资产。
- 实际定向检查：Windows PowerShell / .NET 严格 UTF-8 解码与只读文本核对通过，覆盖 2 份文件、17 个新增任务声明唯一性、PLAN 全部 76 张表格列宽、7 个新增 HTTPS 链接结构（未重新联网检查）、修订号/下一项及仅两份文档的改动范围；`git diff --check -- PROJECT_PLAN.md PROJECT_PROGRESS.md` 通过。检查收尾参照时间为 `2026-10-28T12:47:47+00:00`。独立静态审查指出的整包依赖歧义已修正为具体已交付子包，其他核对无实质发现；初次任务号检查未兼容表格空格，修正检查表达式后通过，文档任务内容不受影响。
- 未执行：业务测试、模型调用、SDK 接缝实验、构建、部署和人工验收；原因是本次仅授权文档修订。设计与软件版本未变，文档检查不构成新增 Agent 功能或兼容验证。
- 进行中：无新增实现任务；计划修订及必要文档检查已完成。阻塞与风险：无新增实施阻塞；OpenHands 关键接缝及其他候选实际复用范围尚未验证，由对应待办解决。
- Git 交付：本节随本次 dev 提交推送，结果以实际本地/远端引用为准；不创建 main PR、tag 或 Release。
- 下一项：P2.1-A01 Agent 结构与角色策略，实施待安排；本次文档交付后结束，不启动新增工作包。

## 2026-10-28：P2.3-02 项目合并队列

- 原因与授权：用户要求依据文档快速完成本包，避免过度设计、非必要代码及无用测试。当前 `dev`，既有 `.playwright-cli/` 保留；只承接 D03 §7。
- 影响与预期边界：增加持久项目队列及不可变集成尝试；复用受控 Git、真实构建和正式验收，最终提交单独验证/审查后按旧 SHA 条件更新。外部提交竞争生成新尝试，旧候选证据不能冒充最终版本；不引入新的调度器、微服务或通用插件层。
- 协作实际：M01 由新的 `gpt-6.1-terra / max` 小任务负责 Git 接缝；另一独立同配置任务只读核对证据消费点；第三个小任务仅负责最终提交构建/候选的四处接缝。主会话负责队列、Hub/DBOS/权限/迁移接线及最终必要验证，没有替代理重做其负责文件。
- 已实现：项目 FIFO、不可变 IntegrationAttempt 和独立人类审查；真实三方合并固定当前基线及最终提交。最终候选进入既有 BuildRun 和正式验收，worker 从最终 Git 对象读取真实字节；完整报告与 approved 审查绑定同一 SHA/InputSet 后才允许目标旧 SHA 条件更新。外部提交竞争生成新尝试，旧报告及审查不再准入；合入或撤回后同事务派发下一条。
- 已实现门禁：每次新构建副作用核对当前尝试，Runtime/交接原边界保持；Task 完成、Release 形成及部署重验核对最终已合入事实，应用中的未知分支写入参与 Task 工程阻断。reconcile 只查询原身份，结果未知不重建、不覆盖外部工作；取消后可核对封闭已证明未启动的合入。
- 版本与主要文件：软件及 Python/npm/Cargo 清单和锁同步 `0.16.0`，新增线性迁移 `0016_p2_merge_queue`；DBOS 应用仍 `cloudhelm-hub/0.7.0`。新增一张 FIFO 表，尝试/审查复用事件；构建候选从单一 Workspace 扩为两种受控生产者，移除旧单一生产者外键，保留项目/Task/输入外键并在命令入口核对归属。主要为 `modules/integration/merge_*`、`git_merge.py`、最终构建接缝、Hub 五个接口、integration 自有工作流及三个最终消费者；说明见[集成说明](docs/development/p2-merge-queue.md)。
- 实际定向结果：WSL Ubuntu-24.04 / Python 3.12.13 / PostgreSQL 16.13 / DBOS 3.2.0；`.thesis-work/p2-3-02/verify.py` 于 `2026-10-28T11:46:54.900924+00:00`～`11:47:28.488058+00:00` 最终 passed。覆盖真实 DB FIFO/幂等/DBOS 事务入队、实际 Git 集成/冲突/CAS、真实最终构建请求与文件字节、准确正式报告与审查绑定、外部竞争后重集成及旧证据拒绝、重新取证后合入和下一队首派发、原身份查询/重复 apply。上游 Workspace 回执、构建成功/OCI、运行准备和 HTTP 采集输出为夹具；没有执行物理构建或 HTTP 验收。见[本包记录](docs/acceptance/p2/p2-3-02.md)。
- 验证中修正：补齐新表限定写权限及专用序列权限；worker 在重新排队后返回本事务的最新 preparing 状态。一次性方法的导入路径、嵌套控制连接和编码链接解析问题仅修正夹具；没有放宽产品门禁。最终报告明确保留合成生产者范围，不把夹具的 50 项检查写成真实 HTTP 通过。
- 必要核对：Hub 60 paths / 62 operations / 155 schemas、Remote 8 paths，双快照匹配；原路径语义全部不变，原 schema 仅 GrantProjectRoleRequest 增加显式 review.submit。锁定依赖核对通过（49 包），既有 Git 边界 22 项通过；50 份 UTF-8 文件、35 份 Python AST、168 个本地链接、八处版本根及差异格式核对通过。产品输入由入口提交加 43 份非 Markdown 文件的 RFC8785 路径→SHA-256 映射固定，摘要 `sha256:e597376820bf47a38eb4576e830f314515f6808f709e8fab990e0e1b2ac38471`；方法 SHA-256 为 `68281dd0dacddf7df969fba6bfaad2bd1f298f5b1141e4b0013f9a58fdd2dba9`。
- 规模评估：新队列应用 236 行、执行 154 行、构建接缝 100 行，其他新模块不超过 100 行；Git 接缝 327 行超出普通 300 行评估线，集中处理固定 Git 准备、条件更新和原身份恢复，没有通用执行器职责，保留集中结构。prepare/advance 等长函数分别持有一次物理流程或命令事务，不机械拆 helper。口径为物理行，排除迁移、契约快照、依赖和构建产物。
- 未执行与支持边界：仅可写受管 bare、空 source_prefix；没有外部 GitHub/PR 适配、真实 worker 崩溃或丢回执注入、入队失败注入、完整物理构建/HTTP/交付、收费模型、容量、Desktop 构建/原生/人工产品验收。原 Task 必需 WorkItem 验收及人测要求继续保留，合入不单独宣称 Task 完成。临时实例和本轮数据已回收，没有新开发镜像；一次性方法不入库。
- Git 交付：本节随本次 dev 提交推送，结果以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 main PR、tag 或 Release。
- 进行中：无新增实现任务，M01～M03 当前源码与必要开发验证已交付。阻塞与风险：无新增实施阻塞；实际投入待估。下一项：P2.4 预览、人测与隔离证据，待用户安排；本次交付后结束，不自动开放后续工作包。

## 2026-10-28：P2.3-01 人工接管与显式交还

- 原因与授权：用户要求依据文档快速完成 P2.3-01，避免过度设计、非必要代码和测试；入口 `dev / 6bfde10`，已有 `.playwright-cli/` 保留。
- 范围与预期行为：复用同根文件锁、真实写入者核对、不可变候选和现有 DBOS 工作区执行；新增交接控制记录、单次入口版本校验及旧写入门禁。执行器确认后才交权，断线不自动交还，显式交还固定差异并使旧输入待复核；不开放合并队列或任意宿主写入。
- 执行安排：H01/H02 分别交给新的 `gpt-6.1-terra / max` 小任务，只负责固定契约和单文件执行接缝；主会话集成应用、门禁、迁移和一次集中必要验证。
- 已完成：H01～H04。新增一张交接控制表、接管/交还命令与查询；复用真实 CandidateStore 的同根排他锁、写入者盘点及原身份恢复，固定前后内容及完整文件级差异。执行器确认才转 human_owned/agent_owned，未知保留 pending，断线不自动交还。旧操作未核对时请求明确拒绝，先处理原身份。
- 已完成门禁：当前写入权在命令和实际执行边界检查；human_owned 仅限该人类设备会话的受控编辑，Runtime 沿用 recorded human 命令不能伪装人类写入；版本不符拒绝覆盖。开发 prepare/resume/reset、Run 启动/真实出站及结果提交读取本工作区门禁，suspend/dispose 保留收束入口。交接参与 Task 工程阻断；交还推进 Workspace 修订/代次及 Task 输入修订，工作项回到 ready，正式报告消费待复核。后续 Run 接收固定快照及差异引用，不自动推进。
- 版本与主要文件：源码/Python/npm/Cargo 及锁同步 `0.15.0`，依赖不变；迁移 head `0015_p2_handoffs` 线性承接 `0014_p2_verification`，DBOS 应用仍 `cloudhelm-hub/0.7.0`。主要为 Workspace 交接应用/表/门禁、P2 契约、worker 接缝、Hub 两个接口及现有 Runtime/工程消费点；计划、README、AGENTS 和[使用说明](docs/development/p2-handoffs.md)同步。
- 实际定向结果：WSL Ubuntu-24.04 / Python 3.12.13 / PostgreSQL 16.13，`.thesis-work/p2-3-01/verify.py` 最终于 `2026-10-28T11:06:26.160298+00:00`～`11:07:09.909785+00:00` 五组 passed（含实库/真实工程准备和清理）。覆盖接管确认、旧实际入口及 recorded human 编辑拒绝、人工文件写入与版本冲突、交还物理回执丢失后不重采恢复、固定差异/输入失效/完成阻断及重投。实际 DBOS 事务入队但不运行 worker loop；存储准入和空只读 Runner 登记为夹具，Git、写锁、文件操作、候选及 Docker 盘点真实。详见[本包记录](docs/acceptance/p2/p2-3-01.md)。
- 必要核对：Hub 55 paths / 57 operations / 148 schemas、Remote 8 paths 与快照一致，原 path/schema 内容不变；`uv lock --check --offline` passed（49 包，无新增依赖）。产品输入由 `6bfde102cd238e77dee027c0b1a9b71562749319` 加 28 份非 Markdown 文件的 RFC8785 路径→摘要映射绑定，摘要 `sha256:0db5ce457123701d511a11f8a46664507b17193b5ddc349198569d3a3a3cea23`；文本 UTF-8、Python AST 及差异格式核对通过。
- 验证中修正：首次交接登记把新记录交给只接受旧 GitMetadata 的摘要函数，已改用既有通用 Contract 摘要。前两次失败被夹具删除只读候选目录的权限错误掩盖；修正夹具诊断及清理后定位并修复，最终结果如上。两个残留仅含本轮交接的 fixture 已核对绝对路径并定向清理，没有放宽产品只读保护。
- 规模评估：普通新模块为交接应用 241 行、门禁 74 行、worker 接缝 83 行，契约 54 行，表声明 25 行；迁移 32 行属声明式。只增加本包所需控制数据和业务接线，没有新服务、调度器、通用插件或常驻测试。一次性方法保留于忽略目录。
- 未执行与支持限制：没有真实网络断线注入、可写 Runner、真实 Agent/worker 崩溃、入队失败故障注入、收费模型、完整部署/容量或 Desktop 编译/原生/人工验收。人类只经服务端编辑；已有只读容器须与当前 binding 匹配，否则先停止原环境再核对。隔离数据库和本次运行数据已清理，未构建新开发镜像。
- Git 交付：本节随同一次 dev 提交推送，提交和同步状态以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 PR、tag 或 Release。
- 进行中：无新增实现任务。阻塞与风险：无新增实施阻塞；未知操作和不受支持写入者保持待核对，实际投入待估。下一项：P2.3-02 项目合并队列，待用户安排；本次交付后结束。

## 2026-10-28：P2.2-02 受控正式验收与消费者门禁

- 原因与授权：用户要求依据文档快速完成 P2.2-02，避免过度设计、非必要代码和无用测试。入口 `dev / b384513`；已有 `.playwright-cli/` 保留。
- 范围与预期边界：只补受控资产执行、不可变完整性报告、必要影响索引和当前有效性消费门禁，复用已有候选、工程引用、命令事务及输入失效；不扩展人工接管、合并队列或预览/人测。
- 执行安排：按计划 V01～V04，两个新的 `gpt-6.1-terra / max` 小任务分别负责单文件采集器和只读消费接缝核对；主会话集成持久化、门禁和一次集中定向验证。
- 已完成：受控四阶段 HTTP 采集、必需检查集合/数量与输出来源核对、不可变完整性报告及 passed/failed/unknown/not_run 保存；原身份意图无结果时不盲目重执行。报告准确绑定最终 commit、原固定候选/完整构建/制品/环境及阶段准备证据；原源 InputSet 不被覆盖。
- 已完成消费：显式选择通过报告与 Task 版本、命令、事件同事务；Task 完成投影读取受控完整输入，保留工作项未接受状态。Release 仍另需 artifact_runtime，部署预检和每次新步骤许可检查报告当前适用性；旧 grant 查询和已启动收束保持原协议。唯一新增反向依赖表原子标记 needs_review，推进适用的未终态输入修订，闭合对象的历史事实保持不变。
- 版本与主要文件：源码/Python/npm/Cargo 元数据及锁同步 `0.14.0`，依赖不变；新库 head `0014_p2_verification` 线性承接 `0013_p2_usage_waits`，DBOS 应用仍 `cloudhelm-hub/0.7.0`。主要为 `modules/integration/`、P2 verification 契约、Task/Release/部署消费接线、迁移/权限及 3 个 Hub 接口；计划、使用说明、README 和 AGENTS 同步。
- 实际定向结果：WSL Ubuntu-24.04 / Python 3.12.13，真实本机无数据库参照 HTTP 的 not-ready 两项及缺项/改入口拒绝三组 passed（`2026-10-28T09:54:37.107884+00:00`～`09:54:42.171775+00:00`）；真实 PostgreSQL 16.13 的七组持久化/选择/消费/失效检查最终 passed（`2026-10-28T10:23:29.216887+00:00`～`2026-10-28T10:23:50.688376+00:00`）。构建/冻结/准备和完整 50 项采集结果为合成事实，没有冒充物理验收。方法、首次同名导入问题及复核范围见[本包记录](docs/acceptance/p2/p2-2-02.md)。
- 必要契约核对：Hub 53 paths / 55 operations / 143 schemas，Remote 8 paths，均与 OpenAPI 一致；旧 path/schema 内容不变。`uv lock --check --offline` passed（49 包）；37 份文本 UTF-8、16 份 Python AST、204 个本地链接、8 处版本字段及 `git diff --check` 通过。产品输入由 `b384513` 加 24 份非 Markdown 文件的 RFC8785 路径→摘要映射绑定，摘要 `sha256:11ee8889e6c3eb01b5b179167bc324e782d9ed766fdacfcffaf0e770917e7d0b`。
- 规模评估：新增产品模块 verification 252 行、validity 160 行、固定采集器 163 行、索引声明 16 行，契约 115 行；finalize 75 行、采集入口 114 行，分别承担一次事实归档事务和固定方法执行/核对，不为建议线拆单次 helper。没有新增依赖、调度器、插件层或常驻测试；一次性方法不入库。
- 未执行与支持限制：未运行真实完整候选的全部 50 项、真实重启/故障准备、全量、收费模型、worker 恢复、真实部署/容量、Desktop 编译/原生或人工验收；本包提供内部受信生产者入口，未增加 Runtime/Gateway 自动调度工具。原证据不扩展。隔离 fixture 已清理，Docker 当前无运行容器，无新增或待清理开发镜像。
- Git 交付：本节随同一次 dev 提交推送，最终提交与同步状态以本地/远端引用为准；原有 `.playwright-cli/` 保留且不入库，不创建 PR、tag 或 Release。
- 进行中：无新增实现任务。阻塞与风险：无新增实施阻塞；正式资产/真实环境准备仍由受控执行方提供，影响范围超过 128 条时明确不支持该整笔变更。实际投入待估。下一项具体任务：本包交付后结束，P2.3 及后续待用户安排。

## 2026-10-28：P2.2-01 固定候选与输入证据

- 原因与授权：用户要求依据文档快速完成 P2.2-01，避免过度设计、非必要代码与无用测试。入口 `dev / 88030b3`；已有 `.playwright-cli/` 保留。
- 影响范围与预期边界：复用既有物理冻结、候选存储、构建固定输入及受信制品核对，补齐不可变最终候选/InputSet 和分范围证据关联。不执行 P2.2-02 的正式验收，不改变完成/交付门禁，不增加调度器或通用插件层。
- 执行安排：按 PROJECT_PLAN.md 的 F01～F04，三个新的 `gpt-6.1-terra / max` 小任务分别只读核对物理边界、编写固定契约、编写忽略目录中的定向持久化方法；代理不运行测试、不提交。主会话完成持久关联、API 接线与集中验证，没有替换物理实现或重跑历史全流程。
- 已完成：固定/查询接口、不可变候选/InputSet、原采集/构建/制品回执链接与分范围适用性。固定时检查当前权限、控制/输入修订和三类原回执适用性；命令、Task 版本、事件及 Outbox 同事务保存。同键同摘要返回原结果，异摘要拒绝。后续开发不改变原候选；构建参数、资产、制品和环境引用进入准确输入，不仅比较 commit。
- 版本与主要文件：源码及 Python/npm/Cargo 元数据和锁同步 `0.13.0`，依赖不变；迁移仍为 `0013_p2_usage_waits`、DBOS 应用仍为 `cloudhelm-hub/0.7.0`。主要新增 `modules/integration/candidates.py`、`packages/contracts/p2/candidates.py`，仅补 Hub runtime/routes 与 OpenAPI；使用说明、README、AGENTS、计划和[本包记录](docs/acceptance/p2/p2-2-01.md)同步。没有新表、迁移、工作流、调度器或插件层。
- 真实物理定向结果：WSL Ubuntu-24.04 / Python 3.12.13，`PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/p2-2-01/freeze.py` 于 `2026-10-28T08:32:53.726601+00:00`～`08:32:54.698735+00:00` passed；真实 bare Git 和实际 Docker 清单下固定后继续修改开发文件，原候选字节、commit 和原回执均不变，原身份查询没有重采当前内容。
- 实库定向结果：同一 WSL / PostgreSQL 16.13，`.venv/bin/python -B .thesis-work/p2-2-01/verify.py` 最终于 `2026-10-28T08:42:30.489504+00:00`～`08:42:50.149424+00:00` 六组 passed：命令重投/异摘要冲突、环境修订与同 commit 不同构建参数、三类不适用回执拒绝、保存失败导致候选事件/Outbox/Task 版本/命令全回滚、输入失效及独立取消后的 needs_review/阻断/原记录不变。初次于 `08:39:33.684752+00:00`～`08:39:53.663343+00:00` 同样通过；将只调用一次的 UoW 方法就近内联后定向复核，没有扩展套件。
- 证据边界：持久化方法仅替换四个已有上游事实读取点，采集/构建事实为明确合成夹具；新命令、授权、SQL、版本、保存与查询使用实库，不冒称真实构建或 worker 执行。物理隔离使用另一真实 Git 方法。原回执没有完整实际方法/环境字段时不补造已通过 EvidenceRecord；三条 valid 仅说明其源码快照/构建执行/制品内容关联，不表示正式验收通过。
- 其它必要核对：Hub/Remote OpenAPI 一致（50 paths / 52 operations / 135 schemas；Remote 8 paths），`uv lock --check --offline` passed（49 包）。22 份修改/新增文本 UTF-8、4 份 Python AST、4 个模块导入、8 处版本字段及 47 个使用说明本地链接通过，`git diff --check` 通过。产品输入以 `88030b3` 加 12 份非 Markdown 改动文件的路径→SHA-256 映射（RFC8785）绑定，摘要为 `sha256:b51314fdfab38d5c65f83894210ba31321739078cb9d9f94ed4b20ae5fa8538b`。
- 方法摘要：freeze.py 为 `sha256:250da2a0778ce4ca26ef60271bdf2ee4806c05a0f448fe77f90f0c8d3e295d58`，verify.py 为 `sha256:ee84687fc5b0283da8271791886e420690c1d00a9042f01b07ed0a6f6a9fab4d`；后者复用的原 setup 方法为 `sha256:2bd6597e2dc7a8fff8c1c6f48281e40f0964c4b36e2bc9011565e278a39eed4d`。方法在忽略目录，不新增常驻测试或结果 JSON。
- 规模与未执行范围：新增产品模块 193 物理行、契约 100 行；_fix 为 63 行，承担一个候选的事实解析和固定事务，不为建议行数再拆单次 helper。未运行全量、真实构建、worker/故障恢复、收费模型、远端部署、容量或 Desktop 编译/原生/人工验收；只同步 Desktop 版本元数据，原生证据仍绑定旧候选。隔离 fixture 已清理，Docker 当前无运行容器，没有新增或待清理开发镜像。
- Git 交付：按同一次 dev 提交推送，提交及同步状态以实际本地/远端引用为准；已有 `.playwright-cli/` 保留且不入库，不创建 PR、tag 或 Release。
- 进行中：无新增实现任务。阻塞与风险：无新增实施阻塞；现有冻结仅支持服务唯一写入者与已登记只读 Runner，不扩大任意宿主写入/人工交接支持。实际投入待估。
- 下一项具体任务：P2.2-02 的受控正式验收与消费者有效性门禁，待后续安排；本次在 P2.2-01 交付后结束。

## 2026-10-28：P2.1-02 请求费用与长工具等待

- 原因与授权：用户要求依据文档快速完成 P2.1-02，避免过度设计、非必要代码及无用测试。入口为 `dev / 8984417`，已有未跟踪 `.playwright-cli/` 保留。
- 范围与预期边界：持久 ModelRequestRecord 的供应商 usage、精确官方计价及 unknown 核对；复用领域 Operation 与 DBOS，接入长工具提交、按需等待与新 Run 续接。不开放后续 P2 工作包，不改变已有 Task/交付成功条件，不发起收费模型或部署。
- 计划：主会话维护细分计划并统一集成；三个新的 `gpt-6.1-terra / max` 小任务分别负责费用账本、实际 HTTP 结果与 SDK 延迟协议、领域工具与结果通知。互不重叠，不自行运行测试或提交。
- 已完成：每个真实 HTTP 尝试独立登记并保存安全供应商结果；按官方快照用 Decimal 计算费用，原请求不变、关联结果追加/去重，账单金额独立。缺少必要 usage/价格条件保留 unknown 与预留；迟到核对检查当前权限、完整 Task/Session/Run scope 和证据。预算汇总已知金额与未知预留，超预登记上限保留事实并封闭后续模型/工具准入。
- 已完成：复用 P1 Workspace materialize、原 Run/tool-call 身份、领域命令与 DBOS 入队；提交回执保持 accepted 语义，await 才保存完整 SDK 历史及 WaitCondition。回执登记与新 Run 入队同事务，支持早到/重复结果；混合长动作批次在副作用前要求拆分。缺少完整延期结果时零模型出站，已提交 Run 重放不重发请求、不新建续接。
- 版本与兼容：源码及 Python/npm/Cargo 元数据和锁同步 `0.12.0`，依赖不变；线性迁移 `0013_p2_usage_waits` 新增费用结果和等待关联两表，原表不改写。DBOS 应用仍为 `cloudhelm-hub/0.7.0`、workflow/step 顺序不变；旧安装不由 initialize 自动升级，0011 受限维护门禁不变。使用说明、当前基线及计划同步。
- 自动验证：WSL Ubuntu-24.04 / Python 3.12.13 / PostgreSQL 16.13，`PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/p2-1-02/verify.py` 最终于 `2026-10-28T08:07:24.723888+00:00`～`08:07:46.555662+00:00` 退出 0；5 组覆盖新迁移/元数据/角色、精确计价及幂等/unknown/当前授权核对、真实 Git Workspace 的提交/等待/回执/DBOS 事务入队/SDK 完整历史续接、结果早到与重复通知、取消后原物理回执归档且无新 Run。故障注入使真实 DBOS 入队后抛错，回执及续接全部回滚，再沿原操作核对成功。使用真实 PydanticAI 与 MockTransport，没有收费请求，也没有启动 worker 运行这些排队工作流。
- SDK 定向验证：同环境执行 `.thesis-work/p2-1-02/verify_sdk.py`，于 `2026-10-28T08:06:53.357231+00:00`～`08:06:54.519770+00:00` 退出 0；4 组覆盖 HTTP 500 独立预留/结果及失败响应 usage、不因落账失败重发、缺少/错误延期结果零 HTTP、混批在工具副作用前拒绝并修复。方法留在忽略目录，不增加常驻回归框架。
- 验证过程如实保留：最初结构对照误纳旧表约束命名，随后限定本包两张新表通过；初版核对夹具将 HTTP 会话身份交给 worker，命中既有角色权限后改用原持久命令身份；取消夹具最初尝试在取消后新启动物化，及用普通 resolver 查询已结束物理操作，均被正确阻断，按生产者的“先执行、再只读核对”时序修正。没有为使夹具通过而放宽产品权限或取消门禁。
- 支持与风险：首链仅当前 Task/工作项、同主体的 Workspace 物化。提交后可推进无依赖工作；await 后当前 Session 须等待完整结果，未开放历史分叉合并。P1 在原主体失去 workspace.write 后仍可能拒绝迟到物理回执登记，本包不绕过既有授权；费用核对在仍有当前授权时允许 Task 取消后归档。收费提供方、真实 worker 故障、Desktop 原生、部署、容量及人工验收未执行，不扩大原证据。
- 规模评估：新增普通模块均少于 300 物理行；_advance 为 74 行、SDK run_turn 为 72 行，保持一次有界调用及协议边界职责，不为建议线机械拆 helper；权限清单原函数 81 行属集中声明式例外。只有两张必要关联表，无新服务、调度器或插件框架。主要文件为 agent_runtime、tool_gateway、0013 迁移、Task 投影与 worker 的物化结果通知，详见计划 A01～A04。
- 最终核对：34 份修改/新增文本 UTF-8、18 份 Python AST、17 个受影响模块导入、167 个本地链接及 8 处版本字段通过；WSL 登录环境 `uv lock --check --offline` 通过（49 包），依赖无变化；`git diff --check` 通过。最初直接 exec uv 未加载既有 PATH，已在既有登录环境执行，没有安装新工具。两个必要方法摘要及候选源码输入摘要见本包验收记录。隔离 fixture 已清理，Docker 当前无运行容器；本包未构建新镜像，无新增早期开发镜像需要清理。未运行无关全量、Desktop 编译或原生验收。
- 进行中：无新增实现任务；本包源码、文档及证据按同一次 dev 提交交付，最终提交与同步状态以本地/远端引用为准，原有 `.playwright-cli/` 保留且不入库。阻塞与风险：无新增实施阻塞，支持限制如上；旧请求及旧候选证据保持原结论。实际投入待估。
- 下一项具体任务：本包交付后结束；P2.2 等待后续安排，不在本次启动。

## 2026-10-28：扩大过度设计复查 T-SIMPLIFY-02

- 原因与授权：用户指出上一轮仅净删 224 行，要求继续查找遗漏的过度设计与非必要实现。入口 `dev / 19e896d`；已跟踪文件干净，原有 `.playwright-cli/` 保留。
- 重构范围与预期边界：扫描全部受版本控制的产品源码与调用，优先清理历史实验执行类、无人消费的声明和固定内部实现的动态适配。当前产品、授权/版本/状态、物理停止、unknown、构建身份、持久回执及独立契约/验收资产的外部行为保持原边界，不开放 P2.1-02。
- 初始清点：338 份 Python/TypeScript/TSX/Rust 文件、42,502 物理行（包含当前脚本、迁移和契约，排除 docs/examples、依赖、构建及忽略目录）；不是逐行人工审查完成结论。下一步按计划 R01～R04 追踪消费者，必要验证集中在集成后一次执行。
- 执行安排：主会话先固定计划，四个新的 `gpt-6.1-terra / max` 小任务分别核对构建实验残留、固定制品实验环境、Workspace 内部适配与内部摘要序列化；互不重叠，主会话负责其余源码及最终集成。
- 已完成 R01/R02：删除无当前产品、脚本/CI 或本地 Python/Markdown 方法消费者的 `capabilities.py`、`offline_image_runtime.py`、`python_dependency_runtime.py`、`artifact_environment.py`、`artifact_environment_runtime.py`、`artifact_environment_proxy.py`，不搬入新目录继续维护。清理专用策略、OCI intake/无调用回执核对及 BuildKit 旧分支和无人消费的进程命令行采集；保留进程起始身份、cgroup、挂载 inode、内存峰值及停止核对。种子获取、实际 OCI 加载/导出、共享 Docker/EnvironmentGroup 和存储维护锁继续维护；历史方法从删除前提交 `19e896d` 独立检出。
- 已完成 R03：固定内部 Runtime 使用延迟相对导入；EngineeringRegistry/current_storage 与运行时属性直接流转。删除无调用的 write_secret、本地构造读者/探针的重复判断及处置前重复的挂载盘点，保留最终删除前盘点、存储准入复用/新准入、依赖证据白名单、unknown、持久日志及旧安装发现/停止。
- 已完成 R04/R04a：全库执行声明、导入、属性读写及消费者扫描，沿实际构造方复核候选。删除低层 WorkspaceRuntime 无调用的 observe_stop、registered_readers 转发链、query/内存观测缓存、无人读取的全局 Runtime 索引及闲置属性；Hub 只接受具体持久 Controller，其当前 query、registered_readers、stop_services/stop 与恢复路径保留。五类摘要、公共结果序列化、内部已证明的目标事实和 DBOS 交接不再将同一模型 dump 后重复 validate；同一 BuildDefinition 的摘要只算一次。原 JSON/数据库/物理内容边界、摘要规范、大小限制及事务/授权检查保留。
- 保留依据：连续时钟证据与当前远端/交付方法有关；远端登记、凭据登记及 Task 物理事实归档是维护/生产者接口；Workspace 的 status/diff 是既有低层接口；P0 决定函数及公开能力/环境契约属于已固定契约和检查范围。没有仅因入口未在产品内被 import 就删除这些内容。本轮扫描与定向调用复核不等同于 338 份文件逐行人工审查，也不声称所有过度设计均已消除。
- 版本与规模：源码、Python/npm/Cargo 元数据及锁同步 `0.11.2`，依赖不变；DBOS 应用仍为 `cloudhelm-hub/0.7.0`，迁移 head 仍为 `0012_p2_agent_runtime`。Python 源码增加 42 行、删除 1,483 行，净减少 1,441 行；从首轮前 `4b3a5dc` 累计净减少 1,665 行，不计文档、锁和版本清单。没有新增产品模块。Workspace Runtime/Controller 仍超规模建议线，本轮保留既有生命周期职责，不为行数引入新抽象；已删除可独立确认的死路径，未重写状态机。
- 集中定向结果：在 WSL Ubuntu-24.04 / Python 3.12.13 执行 `.venv/bin/python -B .thesis-work/t-simplify-02/verify.py`，于 `2026-10-28T07:33:06.890208+00:00`～`07:33:31.195752+00:00` 一次通过。16 份受影响 Python 源码导入通过；与 `19e896d` 比较 6 组规范字节/摘要/公共结果相同，原始非法 Workspace/npm/制品输入仍拒绝；两类 DBOS 交接的绑定写入/队列参数相同且无事务时拒绝；存储复用和新准入两分支通过。DBOS/准入使用内存记录器，不构成真实数据库或物理环境验证。
- 契约与内容核对：同一方法内 Hub/Remote OpenAPI 快照一致（48 paths / 50 operations / 129 schemas；Remote 8 paths），现有合成 OCI 内容方法 `p1-artifact-content-r2` passed，无 Docker load。另 `uv lock --check --offline` 通过（49 包、无依赖变化）；30 份修改文本 UTF-8、16 份 Python AST、153 个本地链接、8 处版本字段及无退役产品导入残留通过，最终 `git diff --check` 通过。未运行全量、数据库/worker、真实容器、收费模型或 Desktop 编译/原生验收；本轮 Desktop 仅同步版本元数据，既有原生结果不扩展。
- Git 交付：按同一次 dev 提交推送，最终提交与同步状态以本地/远端引用为准；原有 `.playwright-cli/`、本轮被忽略的方法和运行数据不入库，不创建 PR、tag 或 Release。
- 进行中：无新增实现工作，本轮结果按开发分支流程交付。阻塞与风险：无新增阻塞；移除进程命令行读取后，退出极快的进程可能使 tracked_processes 观测计数与旧方法不同，停止裁决仍以起始身份及 cgroup 为准；本轮没有物理重验，不扩大旧支持证据。实际投入及剩余产品工作待估。下一项具体任务：本轮交付后结束，P2.1-02 继续待用户安排。主要文件见 PROJECT_PLAN.md 的专项归属及上述开发说明。

## 2026-10-28：全部八项过度设计精简 T-SIMPLIFY-01

- 原因与授权：用户引用“审查过度设计代码”，要求全部、快速优化并减少测试。入口 `dev / 4b3a5dc`；原有未跟踪 `.playwright-cli/` 保留，不纳入提交。
- 影响范围与预期边界：按计划 S01～S05 精简重复请求校验、闲置构建分支、探针继承/容器重复、内存摘要复算、Desktop 日志读取、SDK 内部对象、闲置能力声明和固定类型兼容分支。授权、版本/状态、严格 JSON、物理核对、primary 构建身份、持久回执/请求及未知费用继续按原契约执行。
- 执行安排：主会话先固定逐文件计划，再分派五个互不重叠的 `gpt-6.1-terra / max` 小任务；代理不运行测试、不提交、不修改计划/进度，主会话统一执行必要定向检查和 dev 交付。
- 已完成 S01：HTTP 复用 FastAPI 唯一结构校验，原始 JSON 继续严格核验；Task/Project、源码导入、Workspace/开发环境、资源、构建、交付及内部 Run 删除已校验模型的重复序列化/校验，保留请求类型分派、当前授权、版本与状态门禁。
- 已完成 S02/S05：删除后端闲置 context/延迟封口/不收集制品/探针 generation 分支；前端复用首次验证的只读候选与回执，后端复用首次文件摘要。产品构建器改用共享 BuildKit 容器职责，脱离历史探针继承；固定存储直接调用 pin_admission。挂载与磁盘种子、导出制品、未知停止及输入句柄释放语义保留；前端输入打开失败统一关闭已打开的句柄。独立探针与 PythonDependencyRuntime 的实际用途继续保留。
- 已完成 S03/S04：Desktop 新请求与日志重投各校验一次，仅查询原请求；SDK 仅返回新增消息和安全错误码，删除无消费者的返回/异常字段与能力声明，保留真实请求计数、持久请求及费用占账。
- 版本与文档：源码、Python/npm/Cargo 锁和 Desktop 元数据同步 `0.11.1`，依赖不变；DBOS 应用仍为 `cloudhelm-hub/0.7.0`，新库 head 仍为 `0012_p2_agent_runtime`。计划、README、开发说明及 AGENTS 当前基线同步；旧验收记录保持原绑定版本。
- 定向核对：在 WSL Ubuntu-24.04 / Python 3.12.13，用 UTF-8 stdin 交 `.venv/bin/python -B -` 的一次性方法，于 `2026-10-28T07:03:06.122404+00:00`～`07:03:35.066766+00:00` 退出 0。覆盖 48 文件 UTF-8、32 Python 文件 AST/导入及 PythonDependencyRuntime 导入；最小 HTTP 方法确认正常请求仅一次模型校验，并拒绝重复键、非法 UTF-8/Unicode、非有限值/越界整数与超限正文；将 `4b3a5dc` 原实现和当前实现对照，后端来源回执/primary 身份、前端来源回执及两端容器创建参数一致，产品类 MRO 不再包含历史探针。方法只用内存输入/仓库参照源码和记录命令的客户端，无真实 Docker/API 服务或模型出站。
- 其它必要检查：Hub/Remote OpenAPI 快照一致（48 paths、50 operations、129 schemas / 8 paths）；Windows `cargo check --locked --offline` 退出 0，完成 `0.11.1` Rust 编译检查；WSL `uv lock --check --offline` 通过（49 包，依赖不变）。末尾多余空行已修正，Git 差异格式按交付门禁核对。
- 规模评估：Python/Rust 源码物理行净减少 224 行，含新增共享模块，不计文档、版本/锁文件；共享模块 297 行，按容器边界的现有职责收敛，不增加通用执行框架。未运行全量、数据库、真实容器构建/物理停止、收费模型、Tauri 原生或人工验收，按用户要求限制验证范围；原证据不扩展到本次未运行的场景。
- Git 交付：本节、专项计划和源码按同一次 dev 提交推送，最终提交及同步状态以本地/远端 dev 引用为准；原有 `.playwright-cli/` 不入库，不创建 PR、tag 或 Release。
- 进行中：无新增代码工作。阻塞与风险：无新增；真实执行/原生结论仍按原证据边界。实际投入及剩余工作待估。
- 下一项具体任务：本专项交付后结束；P2.1-02 继续待用户安排，不在本次启动。主要文件见 PROJECT_PLAN.md 的专项归属及上述开发说明。

## 2026-10-28：P2.1-01 真实 Runtime 与逐次准入

- 原因与授权：用户要求快速完成 P2.1-01，并先提交已有改动；P1 基线已提交推送为 `b2b8493`，本地 `.playwright-cli/` 保留。
- 影响范围与预期边界：仅增加受限 ContextPackage、持久 Session/有界 Run、真实 PydanticAI Responses 接入、逐次 HTTP/工具门禁及能力表；复用现有 Task/身份/DBOS，不创建第二调度器，不扩展 P2.1-02 的费用结算与长工具等待。
- 执行安排：`gpt-6.1-terra / max` 契约及 SDK/Gateway 两个互不重叠的小任务；主会话负责应用事务与集成。仅检查新行为，历史全量测试不重跑。
- 已完成：真实 PydanticAI/Responses 薄适配、有界内部 `start`/`advance_session`、受限 ContextPackage、持久 Session/Run、原身份入队与逐次传输/Gateway 准入、模型能力表；首链只含 `task.read`。每次请求先持久登记身份和保守占账，未知费用保留；无第二调度器或宿主工具。缺 step 检查点且已有请求时不自动重发，沿原 Run 返回待核对原因。
- 已完成集成：Task 控制读取实际 Run 边界和未知费用；四表及固定线性迁移 `0012_p2_agent_runtime`、worker 写入权限、单 worker 的独立 `models` 队列。新源码/锁/桌面元数据同步 `0.11.0`，依赖和 DBOS 应用 `cloudhelm-hub/0.7.0` 不变；新工作流使用独立名称，不改旧工作流序列。固定旧快照维护仍限定 `0011`，不修改原维护库或开放普通运行。
- 自动验证：WSL Ubuntu-24.04、Python 3.12.13、Docker 29.1.3、固定 PostgreSQL 16.13，`PYTHONPATH=. PYTHONUTF8=1 .venv/bin/python -B .thesis-work/p2-1-01/verify.py` 最终于 `2026-10-28T06:29:12.594990+00:00`～`06:29:24.330887+00:00` 退出 0；覆盖实库初始化、事务回滚/去重、SDK 本地 HTTP 与合法历史续接、真实请求数/预算限制、恢复不重发、输入/撤权/取消及合成终态阻断、Task 历史与未知费用投影。首次夹具初始化曾报未取到具体安全码的 `DatabaseFixtureError`，后续成功，不回写初次结论。输入/方法摘要及支持范围见 [P2.1-01 记录](docs/acceptance/p2/p2-1-01.md)。
- SDK 定向方法：真实 SDK + MockTransport 的正常、500/连接重试、工具参数修复、逐次 Gateway/顺序执行、总时限/请求体上限及异常脱敏通过；UTF-8/语法、导入、固定迁移/元数据、版本、离线锁检查与 Git 差异检查通过。未执行收费模型、真实 worker 故障恢复、自动压缩调度、Desktop 构建/原生、部署或产品验收，原因是本轮仅内部 Runtime 小包开发验证，不扩大既有证据。
- 规模评估：普通新增模块均少于 300 物理行；Run 注册函数略超 60 行，属于一次启动的统一短事务，保留连续锁顺序和原子入队，不为行数继续拆 helper。表/固定迁移为集中声明式结构；不新增无关回归框架。
- Git 交付：实现提交 `551ee80` 已推送 `origin/dev`；进入任务前的 P1 改动由 `b2b8493` 单独保存并推送。工作树仅保留原有本地 `.playwright-cli/`，未纳入提交。
- 进行中：无。阻塞与风险：无新增；usage/费用仍 unknown，真实 worker/提供方及原生/产品结论仅按后续实际证据记录。实际人日及剩余工作待估。
- 下一项具体任务：P2.1-02 待用户安排，本次不启动；主要文件为 `packages/contracts/p2/runtime.py`、`modules/agent_runtime/`、`modules/tool_gateway/`、worker、Task 投影、0012 迁移及 [Runtime 使用说明](docs/development/p2-runtime.md)。

## 2026-10-28：提交既有 P1 维护改动

- 已完成：按用户“未提交的先提交”要求，保存进入 P2.1-01 前已有的 P1 C08/C09 维护源码、迁移、版本和文档；本地 `.playwright-cli/` 不入库。
- 验证方式与实际结果：`2026-10-28T06:09:51Z` 起在 WSL Ubuntu-24.04 检查 30 份待提交文本 UTF-8、13 份 Python 语法，Git 差异格式检查通过。未重跑业务、数据库或部署验证；既有证据及未完成范围保持原记录。
- 进行中：保存该基线后，按本次新任务进入 P2.1-01。阻塞与风险：本次提交不改变原维护库、时钟、部署及人工确认状态；无新增阻塞。
- 下一项具体任务：实现 P2.1-01 的真实 Runtime、受限上下文及逐次准入；主要文件为本进度及本次暂存的既有 P1 文件。

## 2026-10-28：P1 开发收口

- 已完成：P1.1～P1.5 的主体实现和定向开发验证已交付，P1 开发范围收口。同步计划修订 45 和[出口记录 r3](docs/acceptance/p1/exit-review.md)。
- 后续验收：独立部署、容量、重启和原生/人工验收仍按各自记录跟踪；原证据继续绑定相应候选和支持范围。
- 进行中：无新增实施任务；本次不继续部署、扩展恢复机制或启动 P2。
- 阻塞与风险：本次文档收口无阻塞；既有运行状态、原操作和资源占用不由完成标注改写。
- 下一项具体任务：P2 具体工作包待用户后续任务安排；后续部署与验收按各自任务处理。
- 主要文件：`PROJECT_PLAN.md`、本进度、`docs/acceptance/p1/exit-review.md`。
- 验证方式与实际结果：`2026-10-28T06:05:34.831766+00:00` 完成 3 份文档的 UTF-8 解码、完成状态一致性、5 个本次新增本地链接及 Git 差异格式检查，结果通过；本次为文档调整，未执行业务测试。
- 提交范围：仅本次完成状态调整；进入任务前已有的维护源码、版本、文档及 `.playwright-cli/` 改动保留，不混入本次提交。

## 2026-10-28：当前控制面、时钟与真实交付准备 C08/C09

- 原因与授权：用户引用“评估 P1 剩余与 P2”要求完成第 3、4 项，即当前隔离控制面/时钟及准确计划批准后的真实独立交付。入口 `dev / 3f1a037`，源码 `0.9.0`；已有未跟踪 `.playwright-cli/` 保留。
- 影响范围与预期边界：优先新建当前版本隔离库，旧备份仅核对，按适用性复用原三份归档；先解决原 Operation 实际封闭/维护交接，残留磁盘不释放。当前时钟证明绑定实际启动纪元；新部署必须取得准确摘要的人类批准，禁止整机重启，不自动开放 P2。
- 执行安排：计划修订 44 先细分 C08a/b 两个 `gpt-6.1-terra / max` 只读小任务，分别核对控制面/维护交接与时钟支持。主会话据交付固定 C08c 原身份维护和当前控制面；新的小任务代理准备 C08d 当前证明。主会话负责 C09a 准确计划、C09b 批准后一次真实链路及 C09c 证据/Git 集成，避免文件重叠。
- 已完成控制面准备：原固定快照已在独有持久 PostgreSQL 16.13 副本恢复，`2026-10-28T05:04:21.283733+00:00` 核对原件摘要不变，未执行角色快照或启动旧 DBOS。首次容器日志驱动配置拒绝启动，定向修正本轮空容器后恢复成功；之后独立容器曾收到正常停止，保留磁盘无丢失。建立本任务 WSL 保持进程并启动同一容器后认证连接正常，未声称已证明自动停止的全部原因。
- 已实现并实库核对 C08c1/c2：新增固定来源维护升级、不可变来源表及 `0011_p1_archive_maintenance`、受限本机回执/当前人类收尾/会话签发。`05:09:23.063926+00:00` 升级到 0011 且仍为 recovery_required；同输入返回同 scope、不同隔离摘要拒绝、API/worker 普通门禁均拒绝。原 Hub installation `454d739aa4d54a31be6e167d13bbf79d`、原 Operation/plan/binding 保持；来源摘要 `sha256:356181620b01fd00e6d55aa614281a5d64e31a6dd073d412153a3dc4839cc5fd`。公开 DBOSClient 只读列出原 6 个 workflow 均 SUCCESS，未 launch，不以该计数推断一般恢复资格。
- 当前认证：`05:13:06.556262+00:00` 为原项目既有有权人类签发维护 DeviceSession，并登记同一原安装的新 Remote 凭据；旧 Remote 凭据在副本撤销。秘密仅在受保护文件/内存流转，未批准任何人类收尾或部署。维护会话沿用 DeviceSession 结构，普通运行前须明确处理。
- 当前时钟观测：本机管理员只读见证真实启动，RSA 签名、随机 nonce、VM Running/公钥 pin 已核对；`2026-10-28T05:11:46.514566+00:00`～`05:23:47.221064+00:00` 取得 1,310 个样本、124 次签名见证，最大见证间隔 5.562 秒，目标 RAW 经过 719.506 秒。首末平均区间为 `[-1.2732003866, 630.2783953008] ppm`，最大 RTT 2.370 秒；报告未证明 100 ppm/10µs/1µs 适用上界，未生成启用 profile 或启动普通新步骤。原日志摘要 `36e07aac061b82fa370d03956b3c74cb7611aab4b75f7e1882b8d3031be4ba7a`，方法及报告位于忽略的 `.thesis-work/p1-current-delivery-clock/`，旧证据不覆盖。
- 当前实际修复：目标有其他业务的活跃 Docker 进程，原 C07 对所有 dockerd/containerd 一概拒绝造成实际误拦截；先记录原专属进程/根仍无活动，再只读核清默认 Docker、containerd、shim 和卷的独立运行目录。仅增加显式配置下对该已知拓扑的排除核对，默认未知仍拒绝，不停止其他项目、不扩一般恢复框架。目标首轮 probe 将原 backing atime 更新，大小/device/inode/mtime/ctime 未变；O_NOATIME 重核完整 SHA-256 仍为 `21e9ae56c0c819bcf927147f4ce61b57320deb4a2466fab631a985b4a0170232`，记录访问时间变化且不回写掩盖。
- 已完成原目标封闭：共享 Docker 的默认关闭式独立范围核对已在真实目标通过；原 Docker volumes 中的 `backingFsBlockDev` 是同一有界文件系统的元数据块节点，精确核对设备后允许，其他运行项仍拒绝。首次停在 mounted_physical_preflight，未写 fence；续接沿同一 backing/loop/SQLite/WAL，修正 systemd 激活后将 What 显示为实际 loop 设备的维护方法，保留各次失败，不用旧镜像 hash 覆盖合法挂载后的变化。最终 C07 在原身份写入永久封闭并取得回执 `sha256:4805187f1b729da7b74d5312c8f2103c6428ed9cf61e3d8a64fe54712ddd499f`；223 文件源码包摘要 `d712a2199b3bb116fea5374e65de45d4318e449e9c9b1b85d2fc0d34d678a2f6`，原失败候选保留。原 daemon 未启动，其他业务未停止，8GiB 及部分归档保留。
- 已完成回执接收：受限本机 CLI 使用当前安装凭据接收同一回执；`2026-10-28T05:41:31.289339+00:00` 在实际维护库复核回执摘要、原 Operation/plan/binding 和原占用仍一致，生成准确收尾正文。人类确认待回复，未调用人类 close 命令，未解除 Hub 绑定，也未批准新部署。
- 进行中：完成本切片的必要静态核对和证据/Git 保存，等待准确原身份收尾确认；尚无准确新计划或新部署。用户要求聚焦实际执行，停止一般恢复方案延展。
- 路线决定：核实新空库无原计划/批准/许可和 Release 历史交接后，用户明确选择“在独立维护库恢复原快照并定向升级，仅处理原身份收尾；旧工作流保持关闭”。本轮因此仅新增有限恢复维护入口，普通恢复及 P4 整体仍未开放；先固定维护门禁与来源，再分派 C08c1/c2。
- 阻塞与风险：当前原身份人类收尾待确认；当前时钟观测未构成可启用支持，旧批准/时钟不能复用；准确新计划及针对该摘要的人类批准仍未取得。维护库保持 recovery_required，不自动恢复旧工作流。实际投入及剩余人日待估。
- 验证：未执行；当前仅为任务入口和实施前范围记录。后续只运行新增/实际链路必需检查，未执行项据实保留。
- 下一项具体任务：完成 C08a/b 输入核对，固定原身份维护与新控制面衔接方法后推进。
- 主要文件：`PROJECT_PLAN.md`、本进度、当前初始化/时钟/Remote Agent 入口及被忽略的 `.thesis-work/` 本轮方法；验收和使用说明按实际结果同步。

## 2026-10-28：原部署事实核对与受控收尾 C06/C07

- 原因与授权：用户引用“评估 P1 剩余与 P2”，要求完成其中第 1 项完整旧部署核对和第 2 项有限受控收尾入口。入口 `dev / f49371f`；既有未跟踪 `.playwright-cli/` 保留。
- 影响范围与预期边界：原 SQLite 主文件/WAL 与物理资源只读取证；新增进入运行前首次安装的原身份永久封闭、受认证回执、当前人类幂等收尾与磁盘保留。旧步骤 unknown 不改写为失败或成功，原始资产不清理。先同步 D02/D04/索引、计划与实施约定，再分派代码。
- 执行安排：C06 只读事实代理；C07a 主会话固定契约与设计；C07b/C07c 两个独立 `gpt-6.1-terra / max` 代理分别处理 Hub 与远端；C07d 主会话集成版本、必要验证、文档与 dev 提交推送。文件归属见实施约定。
- 已完成 C06：`2026-10-28T04:16:27.284583+00:00`～`04:17:06.078281+00:00` 对原独立 Debian 目标只读取证，未挂载原磁盘、未直接写原库或启动/停止原服务。原 4,096-byte 主库连同 144,232-byte WAL 的隔离副本 integrity_check=ok，lineage/绑定/计划摘要一致；1 个 artifact_prepare 已接受许可（closed=0）、1 条 unknown 意图、0 条本地结果，后四步无意图或已接受许可。前后未观察到原 Agent/专属 dockerd/containerd/其他安装引用或 backing 打开 fd；原 cgroup 不存在，daemon inactive/disabled，无 mount/loop。单个 fd 瞬间消失未单独计数，停止依据为双时刻多项证据，不声明绝对排除任意并发。
- 原资产与快照：8,589,934,592-byte ext4 前后摘要与 atime/mtime/ctime 一致；49,152,000/65,600,512-byte backend 部分归档摘要不匹配，另两份归档不在原 Operation 目录，无完成凭据；Docker 镜像/仓库标签/容器索引为空。宿主 backing 已分配 123,695,104 bytes、ext4 已用 291,631,104 bytes 是不同口径，不能相加或用来放行磁盘释放。`04:21:24.059210+00:00`～`04:21:24.273546+00:00` 只提取旧 Hub pg_dump 非敏感列（未恢复），确认 1 grant/0 result、原 active 绑定及 head `0008_p1_4_remote`；这是 10 月 25 日快照，不代表当前在线 Hub。原始副本/脱敏方法保留在被忽略的 `.thesis-work/p1-closeout-audit/`，公开摘要见 [C06/C07 记录](docs/acceptance/p1/archive-closeout.md)。
- 已实现 C07：远端维护入口在原 binding 锁内显式升级旧 SQLite、先永久封闭原身份和全部许可，再核对原专属 daemon/cgroup/进程/有界文件系统；固定单元的显式 Docker root/PID 文件必须匹配，不输出原参数或秘密。失败保留封闭/冲突占用，成功固定同一回执及空运行基线，旧 unknown 不变，旧程序 grant/step 写入由持久触发器拒绝。当前安装通道接收回执后关闭原普通入口，但保留 Hub 绑定与完整占账；当前有权人类提交准确计划/回执摘要后，统一短事务追加唯一收尾/事件和命令结果再解除绑定。新键复用原收尾事实，后来绑定不被旧重投改写。环境 head 不回退，原完整磁盘额度持续参与逐维 max 准入。
- 版本与兼容：新增功能按语义版本同步源码、Desktop 元数据和锁至 `0.9.0`；业务线性 head `0010_p1_archive_closeout` 从 `0009_p1_5_sync` 前进；工作流应用独立保持 `cloudhelm-hub/0.7.0`，依赖不变。新增 `p1-archive-closeout-r1` 回执和 `p1-deployment-closeout-r1` 命令，Hub/Remote 快照同步；原 `initialize` 不自动升级旧库。Desktop 仅增加准确收尾状态文字，未增加原生收尾按钮。
- 集成修正：制品打开原为惰性全内容校验，持 binding 锁会延长数据库事务；改为事务外校验、传输前在短事务核对封闭，已打开的验证 inode 继续受原锁保护，不在数据库事务内等待大归档。没有为理论边界增加通用恢复框架。
- Hub 定向结果：WSL Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、锁定 PostgreSQL `16.13`。`uv run --locked --offline --no-sync python -B .thesis-work/p1-closeout-check/verify.py` 最终 r2 于 `2026-10-28T04:33:43.888506+00:00`～`04:33:57.171907+00:00` passed，42 项断言覆盖新库迁移、精确角色权限、真实当前认证/HTTP、错安装/摘要/后续意图拒绝、回执不释放原绑定、旧启动门禁、当前人类收尾、同键/新键重投、唯一事实/事件、unknown 保留、后续绑定隔离及 8GiB 残留容量。输入摘要 `sha256:ae8dc571e3c30ed9e506b9049d0c5617e73ce1731bea884dbb137a61001961e6`；234 个产品/锁/夹具文件集合摘要 `c35eb27db2d390cfbc523a77d53be74dcf3444c1dcc66345c8d0def77f269a4a`，运行中方法及产品未变。唯一夹具和临时数据库均定向清理，未运行 worker/模型/部署。
- 方法修正及限制：前两轮 r1 合成输入漏 archive delivery_mode 和磁盘上限，被真实 scope 门禁拒绝；只修方法，未放宽产品。修正后一次 r2 在待确认投影查询遇到 IdentityError，未保存其安全码/堆栈，原因未定位；增加仅文件/行/函数和安全码的脱敏诊断后，最终固定候选完整通过。失败结果、不同方法和输入均分开保留，不把历史失败追认为通过，也不扩大为长期稳定性。计划、许可、时钟及物理成功回执为合成输入；原目标仍只有 C06 只读事实。
- 远端最终方法：`PYTHONPATH=. uv run --locked --offline --no-sync python -B .thesis-work/p1-closeout-check/integration_static.py --remote-check` 于 `2026-10-28T04:35:13.854122+00:00`～`04:35:17.890144+00:00` passed；真实临时旧 SQLite 的显式升级、失败后封闭/占用保留、重启、旧 SQL 新 grant/step/unknown UPDATE 拒绝、空基线及后续新 Operation 下原回执重投均通过。真实未挂载目录被拒绝；systemd 身份和成功物理事实为夹具，不作为真实目标执行回执。结果/源码摘要见本机 `remote-result.json`，方法 SHA-256 `924dca28ca319e49f346e2634f695030965304d0bb4f4721fe7e103e0d6874b8`。
- Windows 与静态：Windows `npm.cmd run build` 对最终 `0.9.0` 类型检查/Vite 构建通过，未重建 Rust/Tauri 或执行原生/人工验收；旧原生证据仍绑定 `0.8.1`。`uv lock --check --offline` 通过（49 包，无依赖变化）；Hub OpenAPI 48 paths/50 operations/129 schemas、Remote 8 paths 与快照一致。最终静态于 `2026-10-28T04:39:57.968843+00:00` passed：56 份 UTF-8 文件、28 份 Python AST、226 个本地链接、8 处版本字段及差异格式一致；生成快照保留未变数字的原表示，避免无关格式差异。私有副本/方法/输出及 Windows dist 均被忽略。Compose 只读清单确认当前剩余两只已停容器均创建于 10 月 25 日/18 日，非本轮夹具，原样保留；本轮方法的唯一夹具已定向清理，不做全局清理。
- 规模评估：普通变更 Python 源码不超过 244 物理行；新增 Hub closeout 155 行，远端 closeout/物理/SQLite 升级分别 126/125/103 行。closeout() 超 60 行评估线，保留单一原 Operation 锁内的封闭→证据→回执职责及短事务次序，不为行数机械拆分。迁移和契约按自然声明结构维护。
- 进行中：无新代码任务；C06/C07 实现及必要定向验证已交付，本切片按 dev 流程提交推送，Git 结果以开发分支引用为准。阻塞与风险：原安装/快照仍封存且未实际应用收尾；原 Hub `0008`、旧批准/期限及不适用时钟纪元仍阻止原计划继续。当前维护收尾要求同一有界挂载、固定原 daemon 单元及完整系统进程可见性；masked 但缺 ExecStart、存在无法排除归属的其他 Docker daemon 时明确拒绝。不能声明任意宿主支持或真实物理封闭通过。实际投入及剩余人日待估。
- 下一项具体任务：准备受支持的当前控制面与原安装维护输入，沿原 Operation 实际应用已实现的封闭/收尾；再固定当前时钟/代次和准确新计划，按后续授权取得针对摘要的人类批准并执行必要真实交付。完整 P1、P2、原生/人工、整机重启与容量出口保持未通过；本轮无真实新交付、收费模型或整机重启。
- 主要文件：`packages/contracts/p1/closeout_contracts.py`、Hub/Remote 收尾及门禁、`0010` 迁移/权限、版本锁、D02/D04/索引、收尾实施/验收/使用说明、本计划与进度。未执行旧备份恢复/升级、原目标实际收尾、完整交付、P4 恢复或原生/人工验收：不在本轮 1/2 的实现与只读取证范围。

## 2026-10-27：P1 剩余收尾与 P2 入口核对

- 原因与授权：用户要求根据文档快速完成 P1 剩余，再判断能否进入 P2，不做大量测试。入口 `dev / 5ab313d`；已有未跟踪 `.playwright-cli/` 保留。
- 影响范围与预期边界：补齐 P1.4-02 归档准备的步骤总时限、中断后原 Operation 核对；保留未知状态、冲突占用、摘要与许可门禁，不扩大交付配方或默认时钟支持。既有 P1.1～P1.5 结果按原固定输入引用。
- 执行安排：P1-CLOSE C01 总时限、C02 原身份核对、C03 出口映射、C04 集成文档和 Git 交付。按用户协作要求采用 `gpt-6.1-terra / max` 的小任务代理，先只读恢复分析，避免同文件并发修改。
- 用户补充：网速现在正常，取消本轮沿用 1 Mbps 条件的假设，新增 C05 原状态核对及一次真实独立交付准备；旧计划/批准已过期或输入变化时重新绑定准确摘要，不替用户批准，不执行整机重启。
- 已实现 C01：以独立 exec 的 Linux 进程组承接一次归档步骤，父进程用绝对总截止时间监督下载、OCI 核验/解包、classic 转换、Docker CLI 和完成凭据写入；不复用主进程 HTTP/SQLite 连接，不覆盖时钟看门狗或既有 SIGALRM。超时杀本地进程组并等待退出，部分文件与未知意图保留；进程退出不代替 daemon 结果核对，内核不可中断 I/O 可能延迟真正退出。
- 已实现 C02：受监督执行器仅在物理准备全部成功后 fsync 原 Operation/计划/步骤摘要的完成凭据；归档查询核对私有路径、同一 fd 的完整字节/OCI 身份及固定 tag 的镜像/平台/RootFS，缺凭据或不匹配保持 unknown。纯核对不重传、重载或启动后续步骤；完整原计划已成功且每次补报确认后才完成本地账本，缺步/未知/错安装/补报失败保持阻塞。原结果同正文重投可返回原回执，零新增投影/事件及新绑定修改；同一执行身份的 unknown 不覆盖已知终态，不同许可或终态冲突拒绝。
- 版本与兼容：源码、Desktop 元数据及各锁同步 `0.8.2`；工作流应用 `cloudhelm-hub/0.7.0`、业务 head `0009_p1_5_sync`、HTTP/执行协议和依赖不变。Desktop 只有版本元数据变化，未重建调试程序；原 `0.8.1` 编译及原生/人工状态不追认成新版本验证。
- C01 定向结果：WSL Ubuntu-24.04、Linux `6.18.33.2-microsoft-standard-WSL2`、uv `0.11.29`、Python `3.12.13`。`PYTHONPATH=. uv run --locked --offline --no-sync python -B .thesis-work/p1-close-c01/check_deadline.py` 于 `2026-10-27T04:26:09.420211Z`～`04:26:36.479664Z` passed，覆盖后台线程并存、持续慢流/阻塞 HTTP、累计超时与 CLI 停止、转换中断、SIGALRM 保留。补充内容身份校验和转换残留保留后仅运行同方法 `archive-only`，于 `04:30:27.116399Z`～`04:30:48.603429Z` passed，另覆盖 content_ref 拒绝、父进程强杀后的 worker/CLI 停止；最后管道关闭修正仅执行 `pipes-only`，于 `04:33:06.319312Z` passed。HTTP/CLI/资源为本地合成输入，不证明真实 Docker daemon 收束。
- C02 定向结果：`uv run --locked --offline --no-sync python -B .thesis-work/p1-close-c02/check.py` 于 `2026-10-27T04:26:30Z` passed，真实合成 OCI 字节和本地 Unix socket 只读 Docker API 回复覆盖无目录/回执、部分文件、符号链接/权限、错误内容/镜像、绑定及 fsync 失败、classic/OCI 身份；非真实 daemon/部署。`uv run --locked --offline --no-sync python -B .thesis-work/p1-close-runtime/verify.py` 最终五步骤输入于 `04:27:44.060567Z` passed，10 组真实临时 SQLite + 合成计划/通道/后端覆盖缺步、unknown、补报失败/重试、成功收尾、不同身份与后续部署后重投，断言零新许可/execute。`uv run --locked --offline --no-sync python -B .thesis-work/p1-close-replay/check.py` 于 `04:29:53Z`～`04:30:03Z` passed，实际 report/validate_result/step_results 配合受控内存认证、事务及数据库替身覆盖同正文重投、新事实冲突、授权/许可/正文错配及终态乱序；不证明真实 PostgreSQL 锁/回滚或事件原子性。方法初次导入路径和合成 CLI 转义错误已修正，只补跑相应方法，未跑历史全量。
- C05 只读实际核对：Windows SSH 已重新连通原独立 Debian 目标，仍为 6 核、`16,653,258,752 bytes` 内存；未启动远端 Agent/daemon、挂载存储、恢复库或复制新代码。原 WSL 16GiB backing 与目标 8GiB backing 均未挂载/无 loop；通过只读 debugfs 核验原三份 OCI 的长度 `65,600,512 / 26,081,792 / 160,163,840 bytes` 及 SHA-256 全部匹配，Hub pg_dump/roles 摘要匹配、7/7 私有运行文件保留。快照目录含业务/DBOS/原远端凭据表数据条目，不代表恢复可执行。
- C05 阻塞事实：目标原专属 Agent/daemon 不在运行，daemon inactive/disabled、专属 cgroup 0 进程；原部分归档仍为 `49,152,000 bytes` 且无完成凭据，不能补记成功或绕过原 unknown。目标原 SQLite 主文件 4096 bytes 与 WAL 144232 bytes 均存在；本轮仅盘内元数据，不忽略 WAL 或声称已查询完整 SQL 事实。旧快照的实际业务迁移为 `0008_p1_4_remote`，与当前源码 `0009_p1_5_sync` 不同；旧计划 `start_before=2026-10-25T09:08:19.705220+00:00` 及 90 分钟批准已过期；旧 profile 的 Hub boot 已不匹配，目标 boot 仍匹配。需要受支持的原身份收束/隔离核对与新时钟证据后才能形成准确新计划；尚无可请人类批准的新摘要，未擅自恢复旧备份后启动普通 worker。只读方法为 `.thesis-work/p1-4-02/c05_readonly_probe.py`。
- C03/第二次重估：已建立 [P1 出口核对](docs/acceptance/p1/exit-review.md)，逐项映射 D06 §3/3.1 的实现、固定证据和缺项。原 P1 20～30 人日与新增代码、原操作恢复、真实交付/许可/迁移、最终工程资源/完成证据、4 核 8GB 整机及独立 Runner、原生/人工工作分别列出；累计实际、剩余合计与差额无可靠人日依据，保持待估。真实 7GiB 留存与在线调额拒绝的旧证据保留原适用范围，不记作所有最终工程出口通过。
- 最终静态：`uv run --locked --offline --no-sync python -B .thesis-work/p1-close/static_check.py` 于 `2026-10-27T04:37:23.566101+00:00` passed，10 份变更 Python AST、8 处源码/锁版本、145 个本地文档链接及差异格式一致；源码与各方法摘要保存在本机 `static-result.json`。`uv lock --check --offline` 通过（49 个锁定包），`scripts.p1.check_public_contracts` 通过（Hub 47 paths/49 operations/127 schemas，Remote 7 paths，双快照一致）；未改 schema/依赖。变更普通源码均不超过 213 物理行；专用监督、受信完成凭据、通道与账本职责分别维护，无需机械拆分。
- 进行中：无新的代码任务，按 dev 流程提交推送本切片；Git 结果以开发分支引用为准。阻塞与风险：原 unknown/过期计划/旧备份恢复与时钟纪元、真实独立归档部署及许可/迁移链、目标整机重启、4 核 8GB 整机/独立 Runner 测量、最终工程资源/完成证据、原生及人类结论尚未齐；P1 整体未结项，P2 正式实施未开放。本轮没有收费模型、全量数据库/构建链重验或整机重启。
- 下一项具体任务：在原资产与占用保留的前提下，确定受支持的原部署收束/隔离核对方案；关闭未知与恢复门禁后固定新时钟/目标状态及准确计划，再取得针对摘要的人类批准并执行必要真实链路。最终资源、完成及指定整机测量按出口缺项逐项补证。
- 主要文件：`services/remote-agent/`、`modules/delivery/remote_application.py`/`remote_store.py`、源码/锁版本、`docs/acceptance/p1/exit-review.md`、支持矩阵、远端/交付说明、本计划与进度。本机方法及原私有资产不入库。

## 2026-10-27：P1.5-02 定向恢复与控制通道

- 原因与授权：用户要求根据文档快速完成 P1.5-02、不做大量测试，并在适合时使用子代理；按本次指令开放本工作包，P1.4 受限出口与 P1 整体不因此通过。
- 入口与已有改动：`dev / 78a7480`；既有未跟踪 `.playwright-cli/` 保留。恢复、控制/资源和客户端回执分别以小范围只读任务核对；执行任务按独立文件拆分，主会话集成。
- 影响范围与预期边界：复用单 worker、业务幂等与独立控制池；先核对真实调用关系，仅修复定向验证发现的必要缺口。使用唯一临时数据库及本轮进程，不触碰既有运行数据、目标机或 DBOS 内部状态；未知操作/资源保留，旧备份不自动取得执行资格。
- 执行安排：02a 固定输入和环境；02b 单 worker/缺检查点/丢回执；02c 满普通容量时控制请求、未知占用与恢复门禁；02d 一轮必要验证、证据/说明同步和 dev 提交推送。
- 协作实际：开始的三项只读任务按用户要求停止，以新 `gpt-6.1-terra / max` 代理重新下发；后续恢复方法、控制方法、客户端修复和资源投影分别由独立小任务代理交付，主会话统一运行和收尾。没有使用原先未完成的代理结论替代最终验证。
- 已实现客户端恢复：原生会话保存已验证账户及凭据，连接/断开使用单调代次；命令、查询和 SSE 显式绑定代次，旧组件闭包/异步结果不能借用或覆盖新连接。重投由原生层按账户日志取得原正文和键，并重新授权；确定回执先持久化，当前界面展示确认后才清理。无 command_id 的 schema 拒绝保留原记录，读取日志失败保守阻止重复入口。SQLite 新表兼容既有日志；Hub HTTP schema、业务迁移和 DBOS 持久步骤不变。
- 已实现资源收尾：取消/完成投影读取当前 Task 的独立资源预留；未确认进程收尾、未知回执或未决调整形成原 Operation 阻塞，同身份采用保守事实。可信停止但磁盘仍保留、已确认且绑定的共享 backing 分开处理；阻塞 ID 经当前归属和 resource.read 检查显示。每 Task 资源投影最多完整读取 128 行（包括已关闭历史），超限拒绝而不截断。
- 版本：软件及 Desktop/各锁同步 `0.8.1`；工作流应用独立保留 `cloudhelm-hub/0.7.0`，业务 head 保留 `0009_p1_5_sync`，无依赖变化或新迁移。
- 首轮 WSL：Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、DBOS `3.2.0`；`uv run --locked --offline --no-sync python -B .thesis-work/p1-5-02/run.py` 于 `2026-10-27T03:54:36.081759+00:00`～`03:55:39.739561+00:00` 执行。worker 小组全部通过：第二 worker 拒绝、真实 SIGKILL 重启、业务提交后 exit 86 且公开步骤查询无检查点、重启后原 command/workflow/WorkItem/事件/Outbox 与唯一内部命令保持，原请求重投仍为原 202。普通 workflow 槽暂停且同 API normal 池两连接满时，真实 loopback HTTP 查询 200/103.076ms、取消 202/97.754ms、意图查询 200/67.929ms，控制 workflow 独立完成。
- 首轮与补充适用性：首轮整体为 failed，原因是后续资源准备以仅有 owner 权限的主体申请 operation.request，被真实权限门禁拒绝；不是 worker 小组失败。经 ProjectApplication 显式授予该隔离用户 developer/operation.request 后，只运行 `control_run.py` 补充资源/恢复组，未重跑已通过的 worker/控制满槽组。两个方法固定的产品文件摘要完全相同；方法与输入分别保留，不把不同输入合并成单一首轮通过。两个 InputSet 摘要及原身份见 [P1.5-02 记录](docs/acceptance/p1/p1-5-02.md)。
- 补充 WSL：`control_run.py` 于 `2026-10-27T03:58:38.266028+00:00`～`03:59:07.345218+00:00` passed。真实资源登记/预留与受控查询丢失形成 orphaned，原硬限和 2MiB 磁盘/128MiB/100mCPU/16PID 占账保留，另一 active Task 同冲突键被 resource_conflict 拒绝；取消及核对保留原 Operation 阻塞。合成同身份 stopped 回执后进程硬限归零、2MiB 磁盘仍占账，后续控制 workflow 才进入 cancelled。显式 recovery_required 下新 API/worker 和 initialize 拒绝，未直接写 DBOS 内表。两个独有临时数据库/夹具及本轮 worker 均已定向回收。
- Windows 最终结果：`npm.cmd run desktop:build -- --debug` 对最终 `0.8.1` 类型检查、Vite 和 Rust/Tauri 调试构建通过；输出 `apps/desktop/src-tauri/target/debug/cloudhelm-desktop.exe`，SHA-256 `0bf87a27c9a1c308d6e39fa3b143cac630e3d47810782227f20149ef17e1a3b1`。子代理此前的 0.8.0 中间构建不替代本次结果。没有启动原生应用、安装器、Edge 交互、全量历史套件、收费模型、远端部署或整机重启。
- 规模与静态：新增资源投影 102 行；command_support 222 行，客户端 bridge 210 行、journal 99 行、stream 76 行、useHub 273 行（物理行，排除锁/生成物/依赖）；均低于普通 300 行评估线。hook 外层组织单一连接状态，内部动作分工，保留现有结构。最终静态检查通过：27 份 UTF-8 文件、3 份受影响 Python AST、110 个本地链接、8 个版本根一致、差异格式及本机输出忽略规则；根锁检查通过，未执行全量业务套件。
- 进行中：无新的实现任务；当前 P1 范围实现及定向验证已交付，Git 结果以 dev 开发分支引用为准。阻塞与风险：无当前实现阻塞；原生连接切换/断网交互、真实物理停止/容量、P2 模型/Run、任意旧 ready 备份自动识别与 P4 真实恢复未验证，不能由本轮放行；无 command_id 的拒绝可能长期占用本机待确认名额，当前没有人工解除入口。P1.4 及 P1 整体仍未结项，实际投入及剩余工作量待估。
- 下一项具体任务：按单独任务进行 Windows 原生/人工场景或 P1.4 归档总时限与中断核对；不自动开放 P2。主要文件：Desktop 原生桥/日志/useHub、Task 资源事实与 blocker 授权、版本锁、`docs/acceptance/p1/p1-5-02.md`、使用说明、本计划与进度。

## 2026-10-27：P1.5-01 基础 Desktop 与同步

- 原因与授权：用户要求根据文档快速完成 P1.5-01、不做大量测试，并选择工程工作台界面；本轮明确开放该工作包，不把 P1.4 的受限出口改为通过。
- 入口与已有改动：`dev / 1bb1576e5e2e40b63eb83ef6bf92ef8eae26632d`；只有既有未跟踪 `.playwright-cli/`，予以保留。主会话直接执行。
- 影响范围与预期边界：新增正式 `apps/desktop/`、持久分发和快照/SSE；复用现有 Task/Delivery 命令授权和事务，不创建平行业务状态机、不改变工作流应用版本。accepted 只表示接收，unknown 与取消未确认继续显示原对象和保留占用。
- 执行安排：01a 建立同步契约/表/线性迁移；01b 接入受控 HTTP 与当前权限；01c 建立 Windows 原生凭据/网络桥接和 React 工作台；01d 定向验证并同步文档与 dev Git 交付。
- 已实现 01a/01b：`0009_p1_5_sync` 从 `0008_p1_4_remote` 线性增加项目持久计数器及 DispatchEvent，API 仅取得所需 INSERT/游标更新权限。锁定计数器的短事务有界分发已提交 Outbox；REPEATABLE READ 快照包含当前动作、Task/具体阻塞、交付对象、版本和游标，超限明确拒绝。认证 SSE 每两秒重新授权，25 秒有限订阅，等待不持有数据库连接；权限变化、旧流和游标失效重建，事件只刷新业务快照。HTTP 正文读取结束后不再把断线等待套进 10 秒正文期限，保留正文限额与超时。
- 已实现 01c：新增 Windows Tauri/React 工程工作台，任务、部署批准、交付对象、原操作查询、事件和连接六个入口接入真实 API。创建/启动分开，按钮按当前动作投影启用；批准固定摘要、目标、起始环境与有效期，accepted 与业务/物理状态分开。原生文件选择器导入凭据并保存到 Windows 凭据存储，受限 IPC/路由、TLS 校验、不跟随重定向和禁止 iframe。SQLite 在发送前保存原命令/幂等键，未知回执不改身份，其他对象的控制入口不因它封闭。
- 已完成 01d：源码版本 `0.8.0`，npm/Cargo 锁随工程维护；工作流应用独立保留 `cloudhelm-hub/0.7.0`。同步 OpenAPI、必要前端 CI、使用说明、规范/支持矩阵和计划；不改总体/专题规则、不改历史验收资产，不以新版本追认旧证据。
- Windows 结果：Node `v24.13.0`、Rust/Cargo `1.97.1`、Windows GNU 工具链，`npm.cmd run build` 和最终 `npm.cmd run desktop:build -- --debug` 成功，生成 `apps/desktop/src-tauri/target/debug/cloudhelm-desktop.exe`；Rust 编译通过。构建中补齐矢量图标生成的实际资产并对齐 Tauri JS/Rust 次版本；只维护 Windows 实际引用图标。未执行应用原生登录/IPC/TLS 场景、Edge 交互、安装/升级或人类验收。
- WSL 结果：Ubuntu-24.04、WSL2 内核 `6.18.33.2-microsoft-standard-WSL2`、Python `3.12.13`、uv `0.11.29`，根锁检查通过；`scripts.p1.check_public_contracts` 通过（47 路径、49 操作、127 schemas，Hub/Remote 快照均匹配）。最终 `scripts.p1.check_sync` 于 `2026-10-27T03:23:07.471080+00:00`～`2026-10-27T03:23:44.538504+00:00` 通过：隔离 PostgreSQL 新迁移、未分发业务状态快照、分发回滚、并发去重、流/游标重建、当前授权和有限 HTTP SSE。临时项目及凭据由夹具定向回收，没有启动业务 worker、模型或远端部署。
- 验证修正与限制：首次方法读取凭据时未剥离交付文件换行，已修正且不输出内容；施工中一轮权限拒绝断言不一致，原失败未包含具体安全码，未定位原因。补充期望/实际安全码诊断后上述最终候选通过一轮完整定向方法，不扩大为长期稳定性或压力结论，也不为追查重复大批测试。
- 规模评估：新增普通产品源码按物理行统计，模块均低于 300 行，客户端连接控制器 166 行、原生 HTTP 桥 135 行；hook/App 的外层函数含状态和声明式 JSX，内层动作分工，评估保留当前组合结构。锁文件、生成契约和样式声明按自然结构维护。
- 进行中：本工作包实现已收尾，按规范提交推送 dev；Git 结果以开发分支引用为准。阻塞与风险：无已确认实现阻塞；单 API、每类 100 对象/2 MiB 快照是本轮范围，尚未核验的原生与权限竞争稳定性、P1.4 完整交付、P1.5-02、容量及人工验收均保留未通过状态。实际投入及剩余工作量待估。
- 下一项具体任务：用户使用 Windows 调试程序连接合适的新基线 Hub；后续按单独任务承接原生场景、P1.4 受限出口或 P1.5-02，不自动开始。主要文件为 `apps/desktop/`、`modules/sync/`、Hub HTTP、`0009_p1_5_sync`、同步契约及 `docs/development/p1-desktop.md`。

## 2026-10-27：五套 HTML 界面文字精简 T-UI-03f

- 原因与授权：用户引用“五套界面设计”聊天，要求移除大量不必要的说明文字；沿用原任务不使用 Product Design、不使用子代理的范围。
- 入口与已有改动：`dev / 01308cb`；开始时仅有未跟踪的 `.playwright-cli/`，予以保留。
- 影响范围与预期边界：仅修改 `examples/p1-5-html/` 的总览、布局、共享展示与弹窗文字，以及对应说明、计划/进度；删去设计解说、口号、重复提示和教学面板，保留功能入口、对象身份、真实状态及批准/取消必要确认。保持本地模拟与既有行为，不开放正式 P1.5。
- 已完成：总览只保留五套预览卡片及简短本地演示标识；五套首页改用直接标题，删除口号与设计解说。任务卡片移除目标重复展示，详情移除对象边界等教学面板；配置、计划、连接/恢复、查询/取消弹窗、事件及通知改为简短状态。保留目标详情、完整摘要勾选确认、取消原因、unknown/停止待确认和资源保留信息；清理对应废弃样式并收紧标题、卡片留白。
- 定向结果：Windows `node --check` 核对 6 份脚本语法通过，`git diff --check` 通过；所有修改均经 UTF-8 读取并使用 apply_patch 写入。Edge 初次刷新仍命中旧脚本缓存，旧截图不作为本轮视觉通过证据；用户随后要求“改完了就结束”，本轮不继续浏览器交互、后端或全量测试。
- 进行中：无。阻塞与风险：无代码阻塞；完整视觉与交互复核未执行，原型仍只使用本地数据。
- 下一项具体任务：本轮止于文字精简，用户查看五套原型；不自动启动其它实现或验收任务。
- 主要文件：`examples/p1-5-html/`、`examples/desktop-examples.md`、本计划与进度。

## 2026-10-26：五套 HTML 界面重新设计 T-UI-03

- 原因与授权：用户要求不使用 Product Design、不使用 subagent，重新设计五种符合 P1.5 功能且组织方式不同的 HTML 界面；随后明确要求直接删除旧三套 Tauri example。
- 入口与已有改动：`dev / b73c2d9b2f369423e055ffac88dfc154408b321e`；开始时计划、进度和旧三套 example 有 T-UI-02 的未提交改动，另有 `.playwright-cli/`。原 example 按本次明确指示整目录删除；其他已有内容保留。
- 影响范围与预期边界：新增 `examples/p1-5-html/`，退役旧 example 并同步文档/CI 引用；用本地模拟状态展示 P1.5 的提交、固定计划批准、查询/取消、快照事件及恢复行为。正式 P1.5、后端、工作流/数据库版本和产品验收状态不调整。
- 已完成：旧三套工程及其本地依赖/产物目录已定向删除，3 个目录均核对不存在；对应 93 份已跟踪文件删除，旧 CI 缓存/构建和当前使用入口已清理。此前未提交的 T-UI-02 文档作为历史记录保留，不继续其实施或补建旧 exe。
- 已实现：`examples/p1-5-html/` 包含 6 份 HTML、6 份 JavaScript、3 份 CSS；总览可直接比较五种真实页面预览，各方案分别采用看板/内联检查器、交付路线、四栏对象浏览器、事件卷宗/页边决定和搜索/命令聚焦布局。共享本地状态与功能组件，不依赖 npm、Rust、外部字体或图像服务。
- 已实现的交互：创建草稿与显式提交、各自独立的命令/Run、Release/配置修订、固定计划/完整摘要勾选批准、查询原 Op-218、填写原因取消，以及离线/权限/快照/事件和八种恢复场景。配置修改保留所选参数并建立新修订，原计划继续绑定 r4；批准与取消后的展示分别为待执行、停止待确认，未知资源保留。
- Windows Edge 定向结果：使用全局 `playwright-cli -s=cloudhelm-five` 与 `--browser msedge`，执行本机忽略目录内 `interactions.cjs` 的 20 项检查全部通过；覆盖任务身份隔离、accepted、固定摘要、配置修订、取消占用、原身份查询、离线/权限、worker/检查点/回执、容量控制通道、事件缺口/重建和旧备份门禁。`routes.cjs` 核对每套 8 个功能入口，40 次页面导航的标题和水平边界均通过。随后 `concept-interactions.cjs` 的 6 项核对通过：看板就地选卡/检查器/提交及批准后投影、对象浏览器关系随选择更新、卷宗就地阅读保留时间上下文；控制台为 0 errors / 0 warnings。
- 视觉与静态结果：五套 1536×1024 首页截图及总览已实际打开检查，修复暗色主题背景继承；900/390 宽度的五套首页均无文档横向溢出。`capture.cjs` 核对 `file:///` 可直接加载命令中心。`python -X utf8 .thesis-work/p1-5-ui-qa/static_check.py` 核对 15 份原型的 UTF-8、HTML 本地资源、6 份脚本语法和无真实网络/持久化 API 接入通过；相关文档 UTF-8 与 `git diff --check` 通过。截图/本机方法位于 `.thesis-work/p1-5-ui-qa/`，不入库；最终核对时间为 `2026-10-26T11:24:56Z`。
- 规模与职责：共享状态、UI 原语、业务展示、连接/恢复展示、五种布局和动作控制分文件，普通 JS 模块均低于 230 物理行；CSS 按通用组件/各方案/总览分工，声明式样式按自然结构维护。未引入并行业务状态机或新工具链。
- 进行中：无新的界面实现任务；本专项源码、文档与必要页面核对已交付，按当前 dev 流程保存。阻塞：无。支持风险：全部执行、恢复和身份授权均为本地内存演示，不证明真实 Hub、资源释放、worker 恢复或原生/人工验收；这些验证未执行，也未重跑后端套件。
- 下一项具体任务：用户查看五套 HTML 并确定界面方向；正式 P1.5 仍等待计划规定的 P1.4 出口，不因原型完成自动开放。
- 主要文件：`examples/p1-5-html/`、`examples/desktop-examples.md`、`README.md`、`.github/workflows/check.yml`、`docs/development/checks.md`、计划与本进度。

## 2026-10-26：三套界面功能补齐 T-UI-02（已被新设计任务取代）

- 后续状态：以下为新任务开始前保留的范围记录；旧三套工程已按 T-UI-03 的明确授权删除，原补齐工作停止，不将未交付内容记为完成。
- 原因与授权：用户指出三个原型只有单页、对比 P1.5 功能不全；本轮明确不使用 subagent。入口 `dev / b73c2d9b2f369423e055ffac88dfc154408b321e`，开始时工作树干净。
- 影响范围与预期边界：仅补齐三套独立 Windows example 的页面层级、本地交互、对象关联、连接/权限/恢复场景及使用说明；保留各套视觉。沿用不接真实 API 的授权，正式 P1.5 与 worker/原生/人工产品验收不变；后端源码、迁移和工作流版本不调整。
- 进行中：先建立导航与本地事实模型，再补工作/交付页面，最后补连接和恢复场景，并更新 Windows 可运行程序。
- 阻塞与风险：无实现阻塞；演示状态与真实执行证据必须明确区分。
- 验证：未执行，本条为实施前范围记录；之后仅执行 Windows 前端/原生构建、Edge 定向交互及 UTF-8/差异检查，不运行后端业务套件。
- 下一项具体任务：完成 T-UI-02a 的独立页面导航与 Task/Plan/Operation 关联。
- 主要文件：`examples/desktop-workspace/`、`examples/desktop-approvals/`、`examples/desktop-journal/`、`examples/desktop-examples.md`、计划及本进度。

## 2026-10-26：三套独立 Tauri 界面原型 T-UI-01

- 原因与授权：用户选择引用聊天中保留的方案 1、4、8，要求三套独立 example、使用 Tauri、不连接真实 API；子代理使用 `gpt-6.1-sol / max`。本轮入口为 `dev / 46fdafb102f970c59b68fce810af4e22810cd971`，开始时工作树干净。
- 影响范围与预期边界：新增 `examples/desktop-workspace/`、`examples/desktop-approvals/`、`examples/desktop-journal/`，分别复现工程工作台、审批收件箱和任务手记；各自独立启动，以本地状态演示主要交互。保留 accepted、批准、unknown、取消请求与物理停止的不同含义。正式 P1.5、真实 Hub 集成、worker 恢复及产品/人工验收维持原状态。
- 已完成：六个 `gpt-6.1-sol / max` 小任务分别交付三套视图和三套本地交互，主会话集成各自独立的 npm/Cargo 清单与锁、Tauri 入口、图标、构建脚本及使用说明。界面包含任务检索/筛选、创建与启动、摘要核对与本地批准、来源引用、章节跳转、连接状态和取消原因；全部在内存中演示。`AGENTS.md` §6.1 已按用户要求明确 Windows Desktop 直接在 Windows 开发/构建/运行，后端 Linux 工程继续使用 WSL。
- 执行环境纠正：最初在 `2026-10-26T01:34:14Z` 只读预检了 WSL，没有安装依赖或运行工程。用户明确 Windows 目标后，依赖安装、前端/Rust 构建和启动均使用 Windows；实际 Node `24.13.0`、npm `11.6.2`、Rust GNU `1.97.1`、MinGW GCC/windres、WebView2 Runtime `154.0.4258.62`。本次工程内选择 GNU 工具链，不修改机器默认工具链；未准备 Linux GUI 依赖。
- 锁定与构建：各 example 自有版本 `0.1.0`，Tauri crate `2.12.5`、tauri-build `2.7.4`、CLI `2.12.4`，各自维护 package-lock/Cargo.lock。首次旧主包与新间接依赖不兼容，统一后构建通过；共享临时 target 中加载器被已运行示例占用的问题，在关闭本任务旧进程并将各自交付复制到独立输出目录后解除。未修改 Hub 源码 `0.7.1`、DBOS 应用版本或迁移。
- Windows 原生结果：三套均执行 `npm.cmd run desktop:build -- --debug` 成功，生成独立 GUI 子系统 exe 和各自的 `WebView2Loader.dll`，位于各工程 `output/windows/`；该目录、依赖、target、截图及本机方法均被忽略，不入库。三套均通过命令启动；曾观察到三个对应标题且进程响应，审批首轮还实际显示 WebView2 内容。用户随后明确禁止 computer-use，已停止该工具，此后仅使用 Windows 构建/进程命令和 Edge Playwright，不将进程存在推断为完整原生功能/隔离验收。
- 产物 SHA-256：workspace `20b6592ac68f84fe23a0abc4afda5aead4f665a93c73a1d7a5a8fe6c56be0961`；approvals `7f2c79e357a050c392ea6d72bc06f2f1da85e6e3339abdd25377fc7e60fc49fb`；journal `13a6b5548d78aa9efd0ccb3b75e5d34045bf6b20fdb705174f60792ce5e99ab8`。三份加载器同为 `8427b1fc58ec707813e5c0a51eb5d69397bb333250a7b891be4d3b123f1e0f1c`；这些是调试构建，未生成安装器或公开发布。
- Edge 定向结果：1536×1024、DPR 1 的三张最终截图与源图在同画布对比，并打开关键局部。已修正重复“演示”、新任务误用 Op-218 的展示、主按钮宽度和手记标题/间距；三套 `design-qa.md` 最终为 passed，保留字形/图标细节 P3 差异。工作台创建/启动不借用原操作，取消后停止待确认且保留资源；审批先确认完整摘要再批准，四阶段仍未启动；手记章节、来源引用、原身份 unknown 查询通过。三套控制台均为 0 errors / 0 warnings。没有重跑历史业务、数据库、容器、整机重启或收费请求。
- 静态结果：本机 `static_check.py` 于收尾核对 100 个变更/新增文件，其中 91 份 UTF-8 文本、15 份 JSON、9 份 TOML/Cargo.lock 和 105 个本地链接通过；源码未发现网络或持久化接入，`git diff --check` 通过。该方法与合成对比位于忽略的 `.thesis-work/desktop-ui-tools/`、`.thesis-work/desktop-ui-evidence/`；最终记录时间 `2026-10-26T02:36:22Z`。CI 新增三套前端的锁定安装/类型/构建，不在 Ubuntu CI 编译 Windows 原生，未在本机重跑无关后端检查。
- 规模评估：三套 TS/TSX 普通模块均不超过 272 行（按物理行计，排除锁、生成物和依赖）；审批页面 CSS 1006 行，作为该独立页面的声明式样式保留。各 useDemo 虽超过函数建议线，职责仅为本例内存状态与命令；相似规则为用户要求的三套完全独立工程保留，不引入共享运行依赖或产品平行状态机。
- 进行中：无新的实现任务；本轮按当前 dev 开发流程进行 Git 收尾。阻塞与风险：无阻塞；真实 Hub、正式 P1.5、安装/升级、原生隔离、worker 恢复和人工产品验收均未执行，不扩大已有产品结论。
- 下一项具体任务：用户独立查看三套窗口并选择后续界面方向；正式产品实施仍等待当前计划的 P1.4 必要出口，本轮不自动开放。
- 主要文件：三套 `examples/desktop-*`、`examples/desktop-examples.md`、`AGENTS.md`、计划/本进度、各套视觉核对与 README、定向检查说明及 `.github/workflows/check.yml`。

## 2026-10-25：P1.4-02 目标连接重试

- 原因与授权：用户要求再次尝试 Hub facade 与独立目标的最后交付闭环，继续不使用子代理、不做大量测试及禁止整机重启。入口为 `dev / 83c3e75`，工作树干净。
- 执行范围及用户收尾指示：核对旧状态、恢复受认证 HTTPS 并重试固定完整计划；用户随后确认当前只有 `1 Mbps`，要求加快收尾，不再纠结硬件无法完成的项目。网络/硬件受限项保留未完成，不重复重试，不替代人工验收或开放后续阶段。
- 输入恢复：上轮临时 Hub 使用 tmpfs，WSL 换启动纪元后不能恢复原库；原目标安装已清理。原 16 GiB 受管 backing、三份归档及宿主 SQLite 账本仍在，三个原归档摘要复核相同，旧执行组均为 stopped 且磁盘分配已回收，原 backing 占账保留。沿用同一宿主资源池/执行器配置和唯一账本，新建隔离 Hub/项目；首次新池注册冲突、复用旧项目 Git 认领冲突均保留为拒绝，未改写或旁路旧账本。
- 连接实际结果：Windows SSH 显式反向转发到 WSL `eth0` 地址，目标通过 `https://127.0.0.1:58112` 验证受控证书；`retry_target_probe.py` 于 `2026-10-25T06:34:40.975208+00:00` 取得未认证 401、认证绑定 1 条及正常 idle 轮询。该路径修复本次实际可达性，不推断上轮所有失败均由同一原因导致。
- 新固定输入：真实来源/Task/候选 commit `4a04b84b2e42ab2202ebd88bb26de35827901204`，三个归档分别为 `65,600,512 / 26,081,792 / 160,163,840 bytes`。`full_hub.py --reuse-state`、`local_validate.py` 和 `register_release.py` 在 WSL 新隔离库完成真实构建、固定配方五步及原独立 HTTP 资产 `43+3+2+2` 项，产生 Release `release-a102d2f90e501f7e8615eb4511a49b960a45e78eff9beae3636e680da78600f4`、Manifest `sha256:1876f184f909e2144faf763cffabecb905755c6ec94243225009858a1f0d1a33`。没有重跑历史套件或收费模型。
- 新时钟输入：管理员见证继续为 `p14-native-witness-r2`，新 WSL VM 身份已核验；本轮 1262 次连续采样、目标 RAW 间隔 `715.709919096 s`，观测相对速率区间 `[-4.219931734095313765697370303586714000000, 59.86210733828496471560657997154538300000] ppm`。样本 SHA-256 `4f23672f09e2234a434e07face90654bc1834ac4b980af74ae16a3cb9ac71e9b`；最终 profile `sha256:62f0d868c014e2fb31b63994ef8587487fd59902d3ddeca2560e2c571eb1babb` 同时绑定实际 `clock_evidence.py` 摘要，只适用于本次固定启动和受控 composition root。
- 观察门禁定位：目标 UTC 略领先 Hub，原始观察被 `remote_observation_stale` 拒绝。本次固定采集器保存原始目标 UTC、已认证 Hub 响应时间和 RAW 间隔，采用先于实际采集的 Hub 保守时刻；检查往返小于 2 秒、响应至采集小于 5 秒，保留私有逐条审计。Hub 原 60 秒门禁未放宽，两端系统时间未改动；通用 CLI 未获得该适配支持。
- 已修复：`ContinuousClockEvidence` 在签名见证初始化前设置 watchdog 锚点，实际初始化 `585799 us`，首次本地检查误报 `clock_watchdog_continuity_gap`。仅将锚点移至验证完成后、线程启动前；200 ms 运行间隙阈值、平台检查和失信实例永久关闭不变。源码递增为 `0.7.1`，`uv.lock` 同步；DBOS 工作流应用仍为 `cloudhelm-hub/0.7.0`、迁移仍为 `0008_p1_4_remote`，接口/依赖未变。
- 修复定向结果：真实见证初始化 `576761 us`，初始化完成后 watch age `402 us`、本地检查通过、watchdog 未失信；独立诊断对象注入 250001 us 运行间隙后仍拒绝并永久关闭。未把该诊断对象用于实际签发。产品源码修复仅涉及 watchdog 初始化位置，模块/函数职责未扩展。
- 人类批准与目标结果：用户明确批准计划 `plan-bef88a2d7fa33f6694a4cd0a2128b64d9f37381fc85e14d961917efee0b9f1c5`、摘要 `sha256:e7cf429d83b9dd9f5cd8b1a7473bf02c94f5c257f5ff55eceab80cc2249c4d0b`。目标新隔离安装 `installation-3c8559b10db945dc8edb66507b0e1723`、2 CPU/2 GiB/8 GiB；原 Operation `deployment-e7cf429d83b9dd9f5cd8b1a7473bf02c94f5c257f5ff55eceab80cc2249c4d0b` 接受 1 个许可并开始真实 HTTPS 归档准备。最终仅保存 backend 部分文件 `49,152,000 bytes`，本地步骤为 unknown；没有加载镜像、创建业务容器或执行迁移/服务/健康步骤，不记 succeeded。
- 阻塞与风险：251,846,144 bytes 在 1 Mbps 下理论至少约 33.6 分钟，不能在当前 artifact_prepare 600 秒声明内完成。停止核对时距首次接受许可 `622877757 us`，暴露总运行时限尚未自动硬中断；没有将人工停止写成时限验证通过。Hub 最终仍为 `execution_registered`、环境修订 1、许可 1、已回报结果 0，和目标 unknown 一并保留待原身份核对，不伪造失败终态或清除绑定。
- 保存与清理：先保存私有 Hub `pg_dump`（443582 bytes，SHA-256 `62218f8cba31cf914d83ab6977321c735425efc005d87e5a10b586cf72e30932`）、角色快照和 7 个私有运行文件，位于 `/home/cloudhelm/.local/state/cloudhelm/p14-full-v6472flc/retained-hub`，均不入库。目标 Agent/专属 daemon 已停、daemon 已禁用自动启动、有界盘正常卸载；8 GiB backing、原 SQLite 账本、时间审计和部分归档保留。临时连接探针凭据/目录已删除；误建但未使用的 16 GiB backing 已按专属 ID 移除并确认字节回收。没有全局 prune、整机重启或操作现有项目。
- 静态及最终收束：`static_check.py` 于 `2026-10-25T07:36:26.244722+00:00` 通过 9 个变更文件 UTF-8、1 个 Python 语法、110 个本地链接及双 HTTP 契约快照（Hub 45 paths/47 operations/125 schemas，remote 7 paths）；`uv lock --check --offline`、`git diff --check` 通过。最终运行源码/锁/契约摘要为 `e74f42c1dcc4cc47a4bbf06d3d702c029ce0be153adab75f2de43a038071801d`，不包含 Markdown 或忽略方法。临时 Hub/API/worker/控制器/facade/转发/代理均已退出；原 16 GiB backing 已确认无挂载/loop 引用且文件保留。无新应用开发镜像版本替换需要清理，历史缓存不作全局清理。
- 进行中：无新的网络/硬件重试；按当前开发分支流程提交推送本次修复和记录，未发布 tag/Release。
- 下一步：后续代码任务补足归档准备的总时限执行与中断后原身份核对；网络/硬件受限的完整交付、重启、容量与人工验收继续留待具备条件时取证，本次不继续耗时重跑。
- 主要文件：`modules/delivery/clock_evidence.py`、源码/锁版本、远端连接说明、计划/本进度及支持矩阵；忽略目录中的本轮方法和私有恢复资产不提交。

## 2026-10-25：P1.4-02 Remote Agent 与原身份迁移核对

- 用户后续澄清：完整交付和时钟验证均允许执行，只禁止整机重启。主会话继续这两项工作；此前把它们提前列为仅待后续的收尾判断已撤回。已只读确认目标为无虚拟化的 Intel i5-8400 裸机、TSC/ART/constant_tsc/nonstop_tsc，Hub 为 AMD 6800H 的 WSL2 TSC 组合；实际支持依据和端到端交付正在取证，下面已有切片结果不扩大为新验证结论。
- 真实链路前置复核：发现 P1.4-01 的 Release 核验过度依赖 Task 完成投影中的 candidate_key/CompletionInputs，当前真实参照工程只绑定初始输入，尚未进入 P2 的最终完成输入流程。修正范围限定为按真实 BuildRun 固定候选、当前 InputSet 和产品来源独立证据核验 Release；仍核对原 Task 控制修订、人测策略及需要时的真实人测结论，不写入或伪造 Task 完成状态。
- 完整链连接预算：实际运行核对 worker 角色已占 8 个连接（DBOS 5、普通业务 1、控制 2），原 8 连接上限未计入独立资源控制入口和新远端 facade。保持单 DBOS worker 与各池上限，按峰值 `2 normal + 1 control + 4 DBOS + 1 listener + 1 resource host + 1 remote facade = 10` 明确更新角色总上限；定向验证控制进程只使用一个控制连接，未扩展业务并发或借用维护角色运行业务。

- 原因与授权：用户要求按文档快速完成 P1.4-02，不使用子代理、不做大量测试。入口为 `dev / 813fca4`，工作树干净；用户提供独立目标 SSH 连接信息，授权专属目录/容器及空闲端口的隔离测试，明确禁止整机重启。私钥仅交 SSH 使用，不读取/输出内容。
- 影响范围与预期边界：在现有归档/配置/完整计划/批准上接 Remote Agent 的本地主动推进、持久许可/步骤账本、有限物理步骤和迁移原身份查询；Hub 只授权和接收事实，不逐步下发执行。未知保持冲突锁，不自动回滚；普通许可缺少适用支持证据时拒绝。
- 执行安排：认证与持久账本 → 时间/当前授权及恢复门禁 → 归档/迁移/服务/健康适配 → 一次窄范围独立目标验证 → 文档/契约/Git。
- 只读环境核对：目标为 Debian 13.7 / Linux 6.12.107、6 核、16,653,258,752 bytes 内存，Docker 26.1.5、Compose 2.39.4，现有 Elect/数据库/实验容器；其运行范围不属本次操作。WSL 继续使用 Ubuntu-24.04、仓库映射 `/mnt/e/Project/CloudHelm` 和现有锁定环境。
- 已实现：独立 `remote/v1` 主动认证通道，维护登记的执行器 token 与人类 DeviceSession 分离；四张表及线性迁移 `0008_p1_4_remote` 保存凭据和不可变样本/许可/结果，worker 仅有凭据锁列更新权，API 无远端事实写权限。完整计划/Manifest/批准按原 Operation 拉取，归档限定计划内的已验证 inode；HTTP 正文/响应有界，拒绝重复键、非有限值和输入/异常回显。
- 已完成真实制品与 Release：真实来源导入、Task 启动、候选冻结、P1.2 受管 Runner 三角色构建成功；backend 65,600,512 bytes、frontend 26,081,792 bytes、postgres 160,163,840 bytes，实际 BuildRun 绑定候选 commit `585f9a24572a2bc859db8c779598eeb8667e9b23`。固定归档配方在 WSL 受管 Docker 中真实执行五步：归档/输入/迁移/服务/30 秒健康；独立 HTTP `baseline 43/43`、`seed 3/3`、重启持久化 `2/2`、not-ready `2/2` 全部通过。真实 Release `release-dadf6225a90c22f24bc5257a5f10316798ca8dae7836e4331460912de67e4af5`，manifest digest `sha256:142b6fac959eb84756cb7504bfa7125647f23690f758a3ce96106f79393694f0`。
- 已完成真实时钟证据：Windows HCS 管理员只读见证 `p14-native-witness-r2` 已启动，签名状态为 Running、生命周期事件与电源事件计数 0；WSL↔目标连续采样 1263 次、715.522278674 秒，观测相对速率区间 `[-13.23361868976012652271558583629410790000, 52.53912857845165142170959342480142000000] ppm`，在冻结 ±100 ppm 界内；profile digest `sha256:62ea7568bf0937e5ab9c4d5e4dae14e68591ff326e0481bbc5c945f98515c99c`。`ContinuousClockEvidence` 已接入 permit root：boot ID、clocksource、suspend counter、boottime/monotonic offset、签名 witness generation、watchdog gap 任一变化即永久关闭，不重建旧许可。该证据适用范围只绑定本次固定 WSL/裸机目标组合，不推广到任意虚拟机/硬件；整机重启未执行。
- 已实现：本地 SQLite FULL/WAL 账本、显式安装 lineage、绑定互斥/持久占用、不可变首次许可接受与步骤 intent。相同 Operation 异摘要拒绝；未知步骤查询原结果，不重放；重启封闭未启动旧 grant，缺失账本拒绝初始化推断。未知/已过期工作不会无条件阻断其他绑定的可运行计划，跨项目同 installation 的资源按原子准入及逐维较大值保守占账。
- 已实现：复用 P0 的 RAW 单调时间、完整 RTT 误差区间、30 秒有效期/2 秒不确定度/5 秒接受窗口；认证样本绑定 nonce/身份/通道/纪元，重投不生成新样本，失信时钟对象永久关闭。当前批准人权限/原设备凭据、计划期限、配置/secret、实际中间状态与前序事实逐步重查；普通入口必须由受控 composition root 提供实际 `ClockSupport`，默认不具备、保持拒绝，不以测试合成值启用目标机。
- 已实现：固定配方重新编译核对、真实归档传输/OCI 校验与 classic/containerd 加载、RootFS 与解压/并存空间检查；目标核对专属有界文件系统、Agent/daemon/容器的 systemd 资源组；固定数据库/应用身份、线性迁移单事务成功账本、具名服务更新及启动后 30 秒连续健康窗口。服务齐全不独自推进新修订，必须具有更新 intent、当前配置及实际身份；未知/漂移不记成功。以上物理处理源码未获得本轮完整产品交付验证。
- 已实现：迁移固定 PostgreSQL 16.13、Alembic 1.20.0 和独立已审查脚本摘要，按实例取得 session advisory lock；DDL、version、三组后置与成功账本单事务提交，应用角色不能改控制账本。丢回执按原身份查询；缺记录、异摘要、锁/数据库未知不重放、不自动回滚。当前仅固定新安装和同版 schema 核对，已有数据升级、数据库秘密轮换及完整恢复不因源码存在自动开放。
- 版本与兼容：源码 `0.7.0`、工作流应用 `cloudhelm-hub/0.7.0` 和业务 head `0008_p1_4_remote` 分别维护；SDK/依赖版本不变，`uv.lock` 同步工程版本。包括 `0.6.0` / `0007` 在内的旧安装不会被 initialize 自动升级，未部署现有 Hub，也未生成 tag/Release。
- 固定输入：最终协议方法运行输入按既有“路径 + NUL + 文件 SHA-256”排序规则摘要为 `9c1add3b89d7144ea74933418b8c7f955060db212fc9b663b9573af1711be0ec`，方法前后相同。`.thesis-work/p1-4-02/verify.py` SHA-256 `16fb7de59b41726f3c7f66dbdb44d322f600ef65070303d03d56188f62c3b07f`，仅从历史 `09cf13c` 复用 Task 夹具 helper；构建/物理/时钟生产者明确为合成输入，没有恢复历史全量测试或正式验收资产。
- 协议实际验证：WSL Ubuntu-24.04、Python 3.12.13 和锁定依赖，`uv run --locked --offline --no-sync python -B .thesis-work/p1-4-02/verify.py` 于 `2026-10-24T20:01:33.447885+00:00` 至 `2026-10-24T20:01:50.710275+00:00` passed；22 个断言及 2 条预期拒绝诊断，覆盖真实 PostgreSQL/HTTP/SQLite、完整计划、五步授权/事实投影、重投零新增执行、最终绑定释放、配置漂移、过期等号、5 秒窗口、失信/重启旧接受拒绝、未知原步骤查询和缺账本拒绝。时间边界及物理步骤使用合成输入，不能证明实际时钟/暂停或远端完整执行支持。
- 独立目标实际验证：`.thesis-work/p1-4-02/remote_smoke.py` SHA-256 `440866c6ee37e60c7475f36f5cfd4fcef425add464d574a5551a1ab68ec75393`，SSH 专属夹具 helper SHA-256 `c0ace1732b8dd9cca2b199dd14025a314e1337773c683f3f8084fe9c2f114d86`；实际 `migration.py` SHA-256 `a07486bbc292423cfc60fa64b124c0eefb1259be4dbc90ae2061cf9eb44cf1c6`。WSL 锁定 Python 执行迁移适配，通过 VPN 连接独立 Debian 目标的专属 PostgreSQL 16.13，SSH 仅引导/重启/清理测试容器，不作为产品日常通道。容器限额 0.5 CPU/256MiB/128 PID，专用测试端口 55458；于 `2026-10-24T19:44:48.932687+00:00` 至 `2026-10-24T19:44:58.669377+00:00` passed，共 11 个断言，覆盖实际修订/三组后置/唯一账本、丢回执先查、异摘要拒绝、合法应用写入及仅该数据库容器重启后的账本/数据保持。
- 调试与方法边界：凭据共享锁所需的专用锁列授权在首次协议接线失败后补齐；中间两轮轮询/观察拒绝未保存具体响应类别，不追认根因或通过，随后开启仅固定错误码诊断。独立目标旧 uv 0.8.22 未完成当前 Python/依赖安装，未替换系统工具；大归档传输中止，改用目标直接取得 PostgreSQL 16.13 和 WSL 客户端执行适配。首次目标方法末次查询复用了重启前连接，补 pool_pre_ping 后上述固定方法通过。仅在接线/方法/实现变化后复跑关联方法，没有运行历史套件、模型或完整构建。
- 静态验证：`static_check.py` 于 `2026-10-24T20:01:44.330953+00:00` 通过当时 45 个变更文本 UTF-8、30 个 Python 语法和 143 个本地文档链接；Hub 45 paths/47 operations/125 schemas、独立远端 7 paths/41 schemas 均与快照一致，检查入口已同步维护两个快照。`uv lock --check --offline`、`git diff --check` 通过；后续仅文档/交付差异继续做相应静态检查，不重跑业务方法。
- 代码规模评估：按物理行含空行/注释统计变更 Python，排除生成 JSON/锁/忽略方法；模块均不超过 300 行。普通业务函数未超过 60 行；`apply_runtime_permissions` 69 行为集中角色声明、远端 `create_app` 102 行为统一路由/错误边界装配，按单一声明职责保留。实际观察职责拆入 `observations.py`，清除本次引入的无用导入。
- 清理：协议 fixture 定向移除其临时数据库/容器/网络；独立目标的两轮专属 PostgreSQL 容器、匿名业务卷和临时凭据由方法 finally 清理。额外版本探测容器已自动移除；核对目标无 `cloudhelm-p14` 容器后，校验本轮源归档摘要和目录成员范围，定向删除 `/opt/cloudhelm-p14-check-20261025`；本机未用完的大归档也已删除。没有构建或替换应用开发镜像、没有旧 CloudHelm 应用镜像待淘汰；固定 PostgreSQL 基础镜像缓存保留，未全局 prune、重启整机或操作其他项目。
- 进行中：完整目标计划已创建环境/配置，目标隔离 Docker daemon 与 8GiB 有界盘已启动；Remote Agent 接入继续使用真实 HTTPS Hub facade、预加载归档与上述签名时钟。归档分片传输在目标上仍有未完成/需核对的文件，未把传输中的目标事实写成部署成功。
- 阻塞与风险：目标为 6 核约 16GB，不是 4 核 8GB；整机重启仍未执行。目标的 Remote Agent 需要 Hub TLS facade 可从目标访问，当前 Hub facade 仍在 WSL loopback 准备，目标完整步骤尚未取得物理成功回报；未确认前保持 waiting/unknown，不自动重放。目标 Docker daemon 为本任务专属 systemd 单元，其他现有服务未改动。
- 下一步：完成目标专属归档核对/预加载、启动受认证 Hub facade，随后按原 Operation 获取逐步许可并核对服务/迁移/健康事实；只在所有物理事实、原账本和健康窗口齐全后记录 succeeded。整机重启及 4 核 8GB 容量仍单独保留支持边界。
- 主要文件：`modules/delivery/remote_*`、`permit_clock.py`、`services/remote-agent/`、`packages/contracts/p1/remote_delivery.py` 和双 OpenAPI、迁移/权限、版本入口、[交付说明](docs/development/p1-delivery.md)、[远端说明](docs/development/p1-remote-agent.md)、计划/支持矩阵及本进度。

## 2026-10-25：P1.4-01 Release、环境配置与部署计划

- 原因与授权：用户要求根据文档快速完成 P1.4-01，不使用子代理、不做大量测试；用户随后解除 `PROJECT_PLAN.md` 现有改动的保留约束。入口为 `dev / b81cacb651a1b9ec2920ed8347ae896c87fb8f2a`，初始仅该计划的表格格式有未提交改动。
- 实施范围与预期边界：消费现有成功构建的固定归档及来源，建立不可变 Release、环境配置、完整计划、人类摘要批准和启动前复核；不改写原本地制品验证配方，不把批准或预检写成远端完成，不执行 P1.4-02 的部署。
- 执行安排：先固定契约与归档配方，再补持久化/线性迁移和授权/去重，接 HTTP 与可信目标观测门禁，最后做最小数据库定向验证并同步使用文档。
- 已实现：增加交付契约、8 张持久表与线性迁移 `0007_p1_4_delivery`；Release 固定成功 BuildRun、归档/manifest/config 身份、构建变体、来源、运行契约和适用证据。现有 Candidate 证据保持原主体，通过 `fact_digest` 绑定原构建、实际归档、交付配方和测试配置；缺少实际运行证据、非 product 来源或人测门禁未满足时拒绝创建。
- 已实现：独立归档配方 `reference-notes-archive-linux-amd64-r1` 不改写旧本地验证模板；配置只替换声明枚举及 secret 版本引用。完整计划保存安装命名空间、服务专属本地标签、起始服务/数据库向量、资源/secret、五个有限步骤、前后置摘要、停机范围、时限/健康窗口与失败核对；config digest、archive SHA-256 和 Docker 的实际镜像身份分开核验。
- 已实现：10 个 HTTP 入口接当前授权、命令去重、查询与拒绝审计；环境查询提供当前修订、最近观测和起始摘要。人类设备会话批准准确计划，owner 可按 D04 自批，显式 deployment_approver 角色不扩大 developer/reviewer 或 Agent 的动作。批准、稳定 Operation、事件/Outbox、WorkflowBinding 和 DBOS 入队在同一事务提交。
- 已实现：目标登记仅由维护角色写入，观察只走受信生产者边界，API 无成功事实写入口。编制/批准/预检重查 60 秒内已核对观察、首次安装空基线、目标能力、secret 引用可用性、策略/授权与原批准凭据；漂移、未知、过期及冲突拒绝。预检不签发许可；内部 CAS 开始命令按 Operation 仅产生一个新期望修订，未知执行不清 active 占用。当前工作流仅可靠暂存为 awaiting_remote_agent，不伪造物理启动或部署成功。
- 版本与兼容：源码 `0.6.0`、工作流应用 `cloudhelm-hub/0.6.0` 和新隔离库业务迁移 `0007_p1_4_delivery` 分别维护；SDK 与依赖版本不变。包括 `0.5.0` / `0006` 在内的旧安装不由 initialize 自动升级；旧候选、原配方、独立参照资产和历史结论不改写，没有部署现有安装或发布 tag/Release。
- 固定输入与方法：运行源码、锁及运行时契约按“路径 + NUL + 文件 SHA-256”排序汇总（排除 Markdown 与派生 OpenAPI）的摘要为 `96205b5aeb4c4fe03790a68ae70109d7553b0f246783d5ad849cb8a55c3b9e28`，最终方法前后相同。方法 `.thesis-work/p1-4-01/verify.py`（忽略、不入库），SHA-256 `9c9f560ac79bb6f508d322ce91b4015a4d4e895f8fcf0f586f5864dc38ed4bc9`；使用 WSL Ubuntu-24.04、`/mnt/e/Project/CloudHelm`、Python 3.12.13、现有锁定依赖与固定 PostgreSQL 16.13 隔离库，仅从历史 `09cf13c` 加载三个 Task 夹具 helper，不恢复或执行历史测试套件。
- 实际验证：`uv run --locked --offline --no-sync python -B .thesis-work/p1-4-01/verify.py` 于 `2026-10-24T18:51:48.539734+00:00` 至 `2026-10-24T18:52:05.322342+00:00` passed，共 30 个断言。覆盖 Release/配置/计划真实落库、同制品双配置、变体/运行证据/缺参/越权/明文引用拒绝、摘要批准、真实 DBOS 事务入队、入队异常整体回滚、原 Operation/期望修订去重、真实 HTTP 会话鉴权/额外字段拒绝、漂移/未知/策略变更/批准凭据撤销及 Agent 批准上限。构建与目标生产者输入为明确的合成协议夹具，未取得产品制品运行或独立目标证据。
- 调试与清理：同一定向方法在契约/夹具修正后重跑；先纠正 Candidate 证据主体接缝与 worker 使用 HTTP Actor 的夹具误用。HTTP 接线期间出现两轮断言失败，第二轮未保存响应分类，未确认该轮根因；补齐真实会话/Runtime 接线及安全诊断后，后续两轮完整通过，只将最后固定输入结果作为本轮证据。各轮临时数据库、Compose 项目与私有凭据目录由 fixture 定向清理；没有构建/替换应用镜像或全局 prune。
- 静态核对：`static_check.py` 于 `2026-10-24T18:55:52.121458+00:00` passed；41 个变更文本 UTF-8、133 个本地文档链接、变更 Python 的语法与 API/worker 导入通过，可信目标观察契约拒绝非版本化 secret 引用。Hub OpenAPI 为 45 paths / 47 operations / 125 schemas 且匹配，快照 SHA-256 `f607b8c2687d82eabb608984a1e13d14de9aa527c4475788a5335cf87f577ad8`；`uv lock --check --offline` 和 `git diff --check` 通过。最终运行输入摘要与定向方法相同，后续只核对文档/交付差异，不扩大业务测试。
- 代码规模评估：按物理行（含空行/注释）统计变更源码，排除生成 JSON、依赖与忽略方法；模块均不超过 300 行，新增契约集中声明为 213 行。普通业务函数均不超过 60 行；迁移 upgrade 62 行和集中角色授权清单 66 行按自然声明结构保留，没有额外拆分。
- 主要文件：`modules/delivery/` 的 Release/环境/计划/批准/事实/工作流，`packages/contracts/p1/delivery_*.py` 与 OpenAPI，迁移/权限、Hub API/worker 接线，以及 [交付开发说明](docs/development/p1-delivery.md)、计划和本进度；README、AGENTS 和当前开发版本入口已同步。
- 进行中：无（P1.4-01 源码和上述定向开发验证）；按仓库流程提交并推送 dev，实际交付提交及远端状态由本记录所在提交/分支核对。
- 阻塞与风险：P1.4-01 无新增代码阻塞；真实构建/交付运行证据、独立目标、可信时间/在线许可、归档传输/加载/解包并存空间、物理资源与迁移后置核验仍属 P1.4-02。缺少受信目标/新鲜观察时保持拒绝，不以客户端声明替代。本轮未运行收费模型、工程重建、远端部署、完整历史测试或原生/人工验收，不据此认定 P1 整体完成。
- 下一项具体任务：等待承接 P1.4-02 的 Remote Agent 实际通道、有限计划执行与真实独立机器验证；P1.5、P2～P6 保持原开放边界，实际投入与剩余工作量待估。

## 2026-10-25：P1.3-02 两阶段 Compose 解析

- 原因与授权：用户要求根据文档快速完成 P1.3-02 剩余部分，不使用子代理、不做大量测试。当前入口为 `dev`；开始时工作树已有用户对 `PROJECT_PLAN.md` 的未提交表格格式改动，本轮保留该改动，不重置或覆盖。
- 范围与边界：资源调整、分维释放和磁盘保留已由 R1～R3/T-SIM-06 交付，本轮只补两阶段 Compose 解析。第一阶段固定 UTF-8 源文本和受限 Compose 子集，第二阶段绑定声明参数与版本化 secret 引用；不接入 Docker/Remote Agent 执行、审批、数据库迁移或独立机器部署。
- 已实现：新增 `packages/contracts/p1/compose_contracts.py`，固定 `p1-compose-release-r1`、`p1-compose-deployment-r1`、`cloudhelm.p1.compose-r1` 和 `p1-compose-parser-r1` 的 Release、环境配置、DeploymentPlan、服务、端口、卷、健康检查及参数/secret 槽契约。
- 已实现：新增 `modules/delivery/compose.py`。严格 YAML 装载拒绝重复键、锚点/别名、合并继承和标签；源阶段拒绝插值、未知字段、外部文件、build/特权/host network、bind/device/Docker socket、非摘要镜像、非 loopback 端口和敏感明文，并生成稳定源/Release 摘要。
- 已实现：环境阶段要求参数和 secret 集合完全匹配源契约，枚举值和 `secret://...@vN` 引用通过校验后才替换对应环境槽；计划再次校验镜像、拓扑和运行字段，计算 `config_digest`、`plan_digest`，错误只返回路径与原因码，不回显输入值。
- 文档同步：新增 [P1.3-02 Compose 实施说明](docs/implementation/p1-3-compose.md)，补充 `packages/contracts/p1/README.md`、`PROJECT_PLAN.md` 的入口、支持/拒绝边界和后续入口；未改设计基线或历史验收资产。
- 定向验证：WSL Ubuntu-24.04 使用锁定离线环境执行 `uv run --frozen --offline python -B -m py_compile packages/contracts/p1/compose_contracts.py modules/delivery/compose.py`，通过；同一环境执行一次内联窄检查，验证一份参数/secret Compose 成功生成 Release/Plan，以及插值、未知字段、敏感明文、bind mount 和越界参数均拒绝，通过。
- 未执行：未运行数据库、Docker/Compose CLI、worker、HTTP、浏览器、全量测试、历史验收或人工验收；上述结果只覆盖本模块纯解析和契约边界，不能扩张为 P1.3 或部署出口已验收。
- 代码规模评估：Compose 解析模块当前 535 个物理行，超过普通 300 行评估线，原因是同一模块集中表达固定字段、危险输入和两阶段完整校验；函数职责仍按源解析、字段校验、环境绑定分组，本轮不为行数机械拆分。契约模块 120 行，为声明式模型集合。
- 静态收尾：UTC `2026-10-24T17:52:01Z` 核对本轮 6 份文本均可按 UTF-8 读取，`git diff --check` 通过；最终候选尚未提交或推送，未改冻结参照、历史资产、依赖锁或数据库迁移。
- 进行中：无本轮实现工作；未提交、未推送，待交付前按仓库流程核对最终差异。下一项具体任务为 P1.4，在线扩额、自动 GC、独立机器和完整 P1 出口保持未开放。
- 阻塞与风险：本范围无新增阻塞。当前解析器只支持文档列出的受限子集，不读取外部 Compose 文件或环境继承，也不证明标准 Compose CLI、目标资源容量、物理执行和 secret 存储可用；扩展字段需递增契约/解析器修订并取得新证据。
- 主要文件：`modules/delivery/compose.py`、`packages/contracts/p1/compose_contracts.py`、`docs/implementation/p1-3-compose.md`、`packages/contracts/p1/README.md`、`PROJECT_PLAN.md`、本文件。

## 2026-10-25：源码简化专项 T-SIM-07

- 原因与授权：用户要求根据文档快速完成 T-SIM-07，不使用子代理、不做大量测试。入口为 `dev / a30b4c431c3a552814d72a8dc834d127fcb9f056`，工作树干净。
- 重构范围与预期边界：仅优化 `modules/collaboration/queries.py` 与 `facts.py` 的同事务重复读取；Task 查询入口先持有身份、策略和 Task 行锁，复用仅限该次调用已读的行、声明和控制头。完成报告、取消、实时 blocker、未知写入及超量/重复操作分类保持原行为，不跨请求或步骤缓存授权/控制头。
- 执行安排：07a 先核对锁和调用关系，再复用局部读取并进行必要的前后比较；07b 核对项目双 action 鉴权的成功集合、当前策略及审计消费者，默认保留原检查与分别审计，形成明确决定。
- 已完成：07a 将查询已读取的锁定 Task 行、声明和控制头传入共用事实投影；原 `load_*` 命令入口保持签名和重新锁行职责。业务输入、验收、Operation、人测、等待、Run 历史及 Operation 可见性继续实时读取，查询分支与错误顺序保留。07b 核对当前策略的管理成功集合、审计字段及命令原审计消费者后，按收益不足的条件出口保留两次完整鉴权与分别审计；只补说明，不合并动作或更改策略。
- 固定输入：比较基线为入口提交；最终源码/锁/契约路径及字节的排序 SHA-256 摘要为 `f2021dae00dcd47819648b471d0d92a1a22490addd6ec3326c30d079b66c5105`，方法运行前后相同。验证环境为 WSL Ubuntu-24.04、仓库 `/mnt/e/Project/CloudHelm`、UID 1000、Python 3.12.13、SQLAlchemy 2.1.4、Docker 29.1.3 与现有锁定依赖；独立临时 PostgreSQL 使用原固定 16.13 镜像和新隔离数据库。软件/工作流/迁移基线不变，未部署或升级旧安装。
- 实际方法：`.thesis-work/t-sim-07/verify.py`（忽略、不入库），SHA-256 `da7f3c9280e5b35731b5ed9cadcf83c735b368e44a6b652b0fba09668a78f169`；命令为 `uv run --locked --offline --no-sync python -B .thesis-work/t-sim-07/verify.py`。最终运行从 `2026-10-24T17:03:36.165939+00:00` 至 `2026-10-24T17:03:49.098766+00:00` passed。仅从历史 `09cf13c` 加载四个 Task 夹具 helper 生成合成声明/完成/Operation 输入，没有恢复或运行历史测试套件，不将合成证据写成真实交付或人类结论。
- 07a 实际结果：在同一真实事务和 Task 行锁内逐一比较新旧完整投影或错误，8 个场景一致。普通就绪查询 SELECT `37→35`，新增未知写入后 `46→44`，重复 Operation `33→31` 且仍为 `task_fact_projection_duplicate_operation`，超量 Operation `33→31` 且仍为 `task_fact_projection_scope_too_large`；超量工作项仍为 `work_items_scope_too_large`（两版各 2 次）。取消待核对 `19→18`、取消可收尾 `8→7`。已完成后输入失效仍读取同一固定报告，不重验完成依据（两版各 3 次，报告各读 1 次）。次数仅统计 `task_view` 内 SELECT，不包含此前身份/策略/Task 入场锁，不据此作吞吐或耗时承诺。
- 07b 实际结果：有效所有者命令及相同键重投都各增加 `project.manage`、`resource.read` 审计 1 条；重投返回同一持久结果，`actor_for_command` 仍核验原管理 action。策略版本不适用先拒绝重投；会话撤销后，已有 actor 不能查询 Task 或取得项目原结果。其它角色与 Agent 的管理拒绝集合按当前动作上限静态核对，没有扩大授权。
- 调试与清理：首轮临时方法在持有单连接 control pool 时嵌套请求第二个连接，得到 `DatabaseFailure`；修正夹具取 actor 的时机后按新方法重跑，仅属方法问题，没有为其改业务源码。两轮临时 Compose 项目、隔离数据和私有凭据目录均由 fixture 定向清理；无运行任务/开发制品镜像替换，不全局 prune 或处理既有存储。
- 静态收尾：`.thesis-work/t-sim-07/static_check.py` 于 `2026-10-24T17:07:09.974265+00:00` passed，6 个交付文本为 UTF-8，3 个 Python 源码语法/导入与原 `load_*` 签名通过，60 个本地文档链接有效；最终源码摘要与上述执行候选一致，冻结参照及归档字节未改。Hub OpenAPI 快照检查通过（35 paths / 37 operations / 94 schemas）；`git diff --check` 通过。随后仅同步计划/进度结论，交付前再核对最终文档差异。
- 代码规模评估：三个变更源码按物理行（含空行/注释）分别为 `facts.py` 244、`queries.py` 63、项目 `commands.py` 156；均未超过 300 行，也没有超过 60 行的函数，不作额外拆分。README、AGENTS、使用命令及版本基线无需因内部读取优化调整。
- 进行中：无（本工作包实施与必要定向开发验证）；交付分支为 dev，Git/Actions 结果以本记录所在提交及远端实际状态核对。
- 阻塞与风险：本工作包无新增阻塞；未运行收费模型、worker、构建/资源物理实验或历史全量测试，人工/原生/独立机器验收未执行。固定参照资产、设计/HTTP/数据库协议及其原支持边界不变；本任务不开放 Compose 或后续产品工作包。
- 主要文件：上述 Task 源码、项目命令说明、[实施说明](docs/implementation/t-sim-07-task-reads.md)、本计划与进度；下一项具体任务为尚未开放的 P1.3-02 两阶段 Compose 解析，需后续承接。实际投入及剩余工作量待估。

## 2026-10-25：源码简化专项 T-SIM-06

- 原因与授权：用户要求根据文档快速完成 T-SIM-06，不使用子代理、不做大量测试；发现 P1.3-02 资源前置未交付后，用户明确选择同时实现资源前置并继续 06b～06e。入口为 `dev / 058cea60b6ab9aca5cd0b1541a17e18fe2ea2529e`，开始时工作树干净。
- 重构范围与预期边界：统一共享宿主准入与物理绑定，保持 Hub/Runner 双账本、原操作查询、停止未知占账、backing 唯一计量、reader pin 及每次副作用前的业务门禁；原 scratch 不改名扩用，Compose 解析单列。
- 执行安排：先盘点旧路径和引用；按计划 R1～R3 补资源前置；依次迁移短任务、长期环境及磁盘交接，最后核对新操作路由和旧操作只查询/停止的兼容边界。所有工作由主会话执行。
- 已完成：06a 固定构建、依赖安装、长期服务/数据库、reader pin、Git/文件/缓存/制品及 Docker 内容的归属和切换顺序，详见实施说明。06b 将固定构建和短生命周期依赖安装接入共享申请/接受/启动/查询/停止。06c 绑定环境恢复及全部子进程，保留原 pin 和业务门禁；06d 以唯一 storage owner 计完整 backing，释放投影由 Hub/Runner 共用；06e 退役旧组新建，旧 accepted intent 不再开启新普通执行，继续原版本查询/停止/核对。Hub 和本地账本都拒绝同一 backing 的第二个所有者。
- 资源前置：R1 明确拒绝原地调额，独立调整 ID/规范摘要与原结果入库，异输入复用 ID 拒绝；R2 核验停止后按维释放，缺少磁盘事实保留原额，r2 剩余字节保持占账；R3 独立 Docker 和 containerd 的 root 均落在有界 backing，daemon、shim、构建/安装/服务共用父级硬限。internal bridge 只增加绑定本组网络 ID/ifindex 的桥内转发规则，收束时定向回收，不改变宿主原 FORWARD 策略。
- 本机盘点：`2026-10-24T14:43:45.593385+00:00` 在 WSL Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、仓库 `/mnt/e/Project/CloudHelm` 只读观测到 1 个旧 8 GiB backing（`dev-storage-35888e89b13c41e3a269934113b9cbc4`），项目容器、旧执行组和资源账本均未发现。只读取允许的身份/容量元数据，未读取秘密或业务内容；该 backing 和未确认的旧业务/工作流引用均保留，新输入将这份未知占用按 8 GiB 保守扣除。
- 固定候选：最终源码、锁与 JSON 契约的排序路径/文件 SHA-256 清单摘要为 `4e20fc8f1f08e051ef5f6048332b81c7a87eae61fa40547e66f5cf00e4b92f03`，两项最终方法在运行前后核对相同摘要；不包含 Markdown、归档和忽略的方法目录。源码 `0.5.0`、工作流应用 `cloudhelm-hub/0.5.0`、迁移 `0006_p1_3_resource_lifecycle` 分别维护，依赖版本不变。旧库及已冻结验收资产未修改，没有部署现有安装。
- 实际物理方法：`.thesis-work/t-sim-06/physical.py --consumer`（不入库），方法 SHA-256 `f041823b69a81c702befb662b5b23dface9e9f950bb913a4fe99671354ee0da7`。由 root 在 PID 1 挂载视图运行锁定 Python，真实消费者使用 UID 1000。最终于 `2026-10-24T16:11:31.717743+00:00` passed：实际离线依赖安装、PostgreSQL/迁移/HTTP 就绪、suspend→resume、快照复用、reader pin、dispose；31 次物理调用前门禁观察，未代填人类结论。快照为 `sha256:4635166cd6d769d6e57c5f868d79a93f1c7c3f3c3f6545e3689b1ae0f791f4e5`。此方法使用合成 Workspace 输入和受控本机授权适配，Root 业务门禁另由数据库方法覆盖，不冒称完整 Task/worker 产品链验收。
- 物理资源结果：父级 `cpu.max=300000 100000`、`memory.max=4294967296`、`memory.swap.max=0`、`pids.max=512`；Docker/containerd 的真实 PID 906/892 均位于该父级。同宿主第二 Runner 拒绝，受控停止错误仍全额占账，新实例恢复原 daemon，实际停止后进程额度归零且原身份不能复活；7,516,192,768 字节保留数据仍由完整 17,179,869,184 字节 backing 计量。最终本轮 fixture 的容器、daemon、组、规则、loop/backing 已定向移除，实际宿主字节回收确认 17,179,869,184，未全局 prune，原旧 backing 未处理。
- 数据库/通道方法：`.thesis-work/t-sim-06/verify_database.py`（不入库）于 `2026-10-24T16:10:25.604663+00:00` passed；真实独立 PostgreSQL 角色和新线性迁移/ORM 一致，4 GiB 池并发只接受一个 4 GiB 请求；5 GiB 调整明确拒绝并保存原结果，异摘要冲突。真实 Unix 通道在 host 终止/重启后回读相同接受回执；取消在本地启动锁内形成 closed_unstarted，重投仍封闭，释放后新申请重新准入。历史 `09cf13c` 的三个 helper 仅提供合成 Task 声明/身份夹具，未恢复或重跑历史完整套件；数据库、进程和专用 socket 已清理。
- 调试与证据边界：前序失败分别暴露空 transient slice 消失、busctl 选项解析、默认共享 containerd、存储挂载识别/私有目录读取、宿主 FORWARD DROP、资源标签兼容和夹具容量不足，均按新输入修正后定向重跑。早期 fixture 的 free-byte 增量不足时记录“释放未确认”，不改写成通过；最终候选另取得完整回收证据。没有新增常驻大测试、收费模型调用、全量历史测试、完整三角色 BuildRun/worker 重验、Desktop、独立机器或人类验收。
- 常驻窄检查：P0 决定契约、Hub OpenAPI（35 paths / 37 operations / 94 schemas）、22 项 Git 文件边界及离线锁检查通过。续接时只核对最终候选与文档，静态方法于 `2026-10-24T16:50:38.165315+00:00` 通过：55 个变更文本均为 UTF-8，43 个 Python 文件导入或解析通过，104 个本地文档链接有效，源码/锁/工作流版本及迁移 head 一致，冻结参照和归档字节未改；源码摘要与上述两项实际方法的最终候选相同，未重跑物理或数据库实验；`git diff --check` 通过。软件和协议修订不扩大既有验收范围。
- 代码规模评估：按变更 Python 源码的物理行统计，包含注释和空行，排除依赖、生成物及迁移的声明式结构；资源后端唯一超过 60 行评估线的函数为 `resource_development.start`（69 行），集中处理同一稳定绑定下父组、运行 tmpfs 与两个 daemon 的有序启动及故障留账，保持单一启动职责，本轮不机械拆分。既有超 300 行模块为 `artifact_environment_runtime`（326）、`development_storage`（371）、`workspace_development_dependencies`（901）、`workspace_development_docker`（507）、`workspace_development_lifecycle`（1024）及 `workspace_development_runtime`（1315）；本轮仅接入受管边界和兼容查询/停止，不扩展其原职责，进一步拆分留待单独计划。
- 进行中：无；资源前置、T-SIM-06 实现、必要定向开发验证及文档收尾完成。本轮交付分支为 dev，Git/Actions 结论按其实际提交查询；实际投入及后续剩余工作量待估。
- 阻塞与风险：本轮固定后端交付无新增阻塞。在线扩额、自动 GC、完整宿主故障恢复与旧安装受控升级未开放；首次工程资源启动窗口为原命令接受后 2 小时，过期需新操作。suspend 保留完整父级额度，4 GiB 池只支持一个该固定配方，不作额外并发或整机容量承诺。未决旧引用不清理，停止/回收未知继续占账。
- 主要文件：`modules/execution/`、资源契约及迁移、`services/dev-runner/resource_*`、工程构建/开发环境/存储接线、HTTP 快照、实施/开发说明、计划与进度。下一项为尚未开放的 P1.3-02 两阶段 Compose 解析；T-SIM-07 保持可选未开放，P1 及后续产品/人工验收没有据此结项。

## 2026-10-24：源码简化专项 T-SIM-05

- 原因与授权：用户要求根据文档快速完成 T-SIM-05，不使用子代理、不做大量测试。入口 `dev / 589ec4713b0f3cf79b5dc36ab0ca4d55c2ad73f1`，工作树干净；本轮先开放 05a，05b/05c 的实现切换以净收益证据为前置。
- 评估范围与预期行为：核对 `git_process.py`、`reference_seed.py`、`candidate_git.py` 及来源导入/候选核对调用。现有对象/tree/ref 写入复用 fd 相对安全文件层；评估固定 `hash-object`、`mktree`、`update-ref` 命令，不开放通用 Git 适配。保留 commit 原字节、SHA-1/SHA-256、私有 ref、独占锁、摘要冲突及未知结果先核对的现有边界。
- 执行安排：先用不入库的一次性封闭原型核对写命令和输入/输出/超时/停止，再以固定参照文件比较单个候选的对象身份、进程数及耗时；根据证据决定切换或按计划保留现有实现，最后同步计划和实施说明并提交推送 dev。
- 已完成与决定：05a 已完成，按计划“收益不足则保留”的出口结束 T-SIM-05；05b/05c 的产品实现切换未启动。现有 `_write_object`、`_write_tree`、`retain` 分别为 18/17/9 个函数物理行（含函数内注释/空行，不含外围空行），共 44 行；安全文件层仍被其他业务使用，不能计为替换后可删除的代码。系统 Git 省去压缩及部分 tree 编码，但需增加封闭写命令、双向有界 I/O、预期 OID/退出码和 ref 冲突核对，并保留原身份与授权/恢复流程，未显示净简化收益。产品源码、HTTP/schema、依赖锁、迁移、软件 `0.4.0` 和工作流应用版本保持原字节与基线。
- 固定输入与环境：上述入口源码；公开参照 InputSet 的 32 个源码文件逐项核验原 SHA-256，共 139,037 字节，工作文件模式统一 `100644`，清单摘要 `sha256:31a82fa9e1e04c27a8df2f6a35b04c7a482ab0aecdccee174b958d1d71ea3974`。使用合成 base commit、同一 `CandidateFreezeSpec` 与 `sim05-candidate` 操作身份，不读取既存业务库、密钥、缓存或持久工作流。WSL Ubuntu-24.04、UID 1000、仓库 `/mnt/e/Project/CloudHelm`、内核 `6.18.33.2-microsoft-standard-WSL2`、CPython 3.12.13、uv 0.11.29、Git 2.43.0，使用现有锁定离线环境。
- 定向方法：`.thesis-work/t-sim-05/verify.py`（不入库），SHA-256 `7a2e9c0bf3009d7fdd5738891a741220808658754e61c57f3774a4657f142f01`；命令 `uv run --locked --offline --no-sync python -B .thesis-work/t-sim-05/verify.py` 于 `2026-10-24T14:03:40.172529+00:00` 通过。两个格式各比较一对候选；原始 commit 字节、所有 blob 身份、tree、清单与私有 ref 一致，并通过原 `candidate_git.verify` 回读。SHA-1 commit/tree 为 `c4bda664cfd2fa1caec380dff7642eeeaf3d5751` / `44fb9a050992e7e0e858f8eee535e0d8d151b628`，SHA-256 为 `5fb6aebe1909e999c641d7f42e9b056988c21b1f1d39e32dd2f941101b17c8e6` / `6f7115f7f438b599b242861599000f8f11d5c0656de5d50f1e448f68175707c5`。
- 故障与边界：同操作相同 commit 重投、异 commit 冲突和预期旧值不符保持原 ref；受控模拟的遗留 `.lock` 被元数据校验及 Git 更新拒绝，锁保持原样。超量 stdin、超量输出、过期截止时间、非白名单命令与产品原读入口拒绝写命令成立；输出超量发生在对象已写入后，以预期 OID 回读原对象核对。真实 Git 子进程阻塞于 stdin EOF 时超时，进程组 SIGKILL 后 wait 回收，两个格式退出码均为 -9，全部原型进程已退出。遗留锁是隔离夹具，不冒称实际中断 update-ref 的故障实验；产品 intent/claim/receipt 与完整候选恢复流程仅静态复核，未重跑全链路。
- 典型开销：仅计一次 `candidate_git.prepare + retain` 写入段（包含受控文件读取和 fsync），不含初始化及共同的最终回读验证。原实现两格式均为 0 个写入子进程；原型均为 41 个（32 blob、7 tree、1 commit、1 ref）。SHA-1 原实现 197.941 ms、原型 247.943 ms；SHA-256 为 170.306 ms / 220.232 ms。单次局部样本只支撑本轮不切换的决定，不作统计性能、容量或完整候选延迟结论，也不推断未评估的批量协议收益。
- 现有入口：`uv run --locked --offline --no-sync python -B -m scripts.p1.check_workspace_git` 通过 22 项真实 Git 文件视图、安全路径、链接和限额检查；只执行一次。临时对象、文件与锁位于本方法新建的 Linux 临时目录，退出自动清理，不修改原有仓库/缓存或清理其他运行引用。
- 静态交付核对：`2026-10-24T14:08:29.959216+00:00` 的只读核对通过 3 份改动 UTF-8、46 个当前本地文档链接及新增锚点、一次性方法忽略范围和 `git diff --check`；只有本项 3 份文档变更，产品源码、契约、正式资产、锁及迁移无差异。6 个相关工作区模块的排序文件名/文件 SHA-256 清单摘要为 `0a16c4fcb51fa4c1309e2b8a2ea740fb2fc5180024242bbfd00554f25eed4894`，一次性方法摘要与运行记录一致。
- 进行中：无；05a 和保留决定已完成，T-SIM-05 按条件出口结项，不新增常驻测试或产品写入适配器。本轮按仓库规范提交推送 dev，Git 交付结果以对应开发分支引用为准。
- 阻塞与风险：本范围无新增阻塞；没有执行数据库/容器/worker、目标分支合并、断电耐久、完整恢复、历史全量测试、Desktop、独立机器或人工验收。原型只证明所列输入的局部语义，不代替产品切换验收或扩大旧证据适用范围。
- 主要文件：项目计划、进度及 `docs/implementation/p1-2-engineering.md`；下一项 T-SIM-06a 仍依赖未开放的 P1.3-02 资源调整/分维释放/磁盘保留证据，待后续任务明确承接，不自动开始 06/07 或其他产品工作包；实际投入及剩余工作量待估。

## 2026-10-24：源码简化专项 T-SIM-04

- 原因与授权：用户要求根据文档快速完成 T-SIM-04，不使用子代理、不做大量测试。入口 `dev / f50196c9f9ecb26e6cdf484840179156bbd123e6`，工作树干净；只开放 04a～04c，由主会话执行。
- 重构范围与预期行为：将固定便签的镜像/命令、迁移、合成数据与业务 HTTP 探针集中为无状态配方；Runtime 保有秘密注入、身份、存储、门禁和物理观察，bootstrap 保有有界依赖解包，日志集中负责既有记录的解码与摘要校验，Controller 保有命令编排与核对。保留操作/环境/快照身份、日志 schema、HTTP 与停止未知语义，query 不安装、启动或重置。
- 执行安排：04a 先建立配方和原调用/观察字段对照；04b 切换 Docker、Runtime、bootstrap、probe 及 registry；04c 收敛日志恢复与命令/只读查询分支，清理本次接线涉及的死代码，再同步说明和定向验证。
- 已完成：04a 新增 151 行的 `workspace_development_recipe.py`，集中原镜像、固定命令、迁移、r1/r2 数据与 HTTP 规则；种子定义由初始化和探针共用，实施说明逐项对照原调用及观察字段。04b 切换 Docker/Runtime/bootstrap/probe/registry，保留秘密在执行层私下注入及原门禁；bootstrap 的实际归档校验/解包与输出脚本保持原字节，registry 直接引用源码观察模块。04c journal 统一 intent/observation 解码和摘要校验，Controller query 直接调用既有只读核对入口，移除重复前置回读、未用 Runtime 获取分支及 Docker 内未调用的旧 bootstrap 副本；prepare/resume/reset/stop 的原编排不变。
- 固定输入与环境：源码入口为上述 Git 提交；最终 8 份 Python 源码的排序路径/文件 SHA-256 清单摘要为 `9a230f9c501112297e4d3cb7d7259fd9e396f70366c8bf99a2a69d1857b0d30f`。WSL Ubuntu-24.04、UID 1000、仓库 `/mnt/e/Project/CloudHelm`、内核 `6.18.33.2-microsoft-standard-WSL2`、CPython 3.12.13、uv 0.11.29，使用现有锁定离线环境；未读取配置秘密或真实业务数据。
- 定向验证：一次性方法 `.thesis-work/t-sim-04/verify.py`（不入库），SHA-256 `077394caf081fe5429f4d59a2c81d55f9cafe9b86990108d8618bf1eaa717812`，命令 `uv run --locked --offline --no-sync python -B .thesis-work/t-sim-04/verify.py`，最终于 `2026-10-24T12:51:17.733155+00:00` 通过。8 模块导入、serve/迁移 bootstrap 字节、3 类容器配置、两版合成数据的全部 SQL 与门禁顺序、两版 HTTP 探针输出相同；非法动作/数据修订、错种子及门禁拒绝成立。12 个 prepare/resume/migration/discover/stop、命令执行/reset/关闭编排函数 AST 相同；此项证明未改编排，不声称物理流程重新通过。
- 日志定向结果：用入口旧 Controller 生成真实临时文件日志，新代码回读原 intent；accepted 查询不执行，may_have_started/unknown 只调用 discover/observe 并保留 pending，观察到原 ready 事实后归档，重新打开 Controller 可直接回读成功结果；原/新解码结果一致，篡改观察摘要拒绝。使用合成契约输入及受限替身隔离物理调用，临时文件自动清理，不连接数据库或 Docker。
- 前序修正：首次导入发现旧 bootstrap 副本尾部未删除完整，已清除后 8 模块导入通过；一次性方法首轮因基线模块 package 名末尾多点而未进入断言，修正后通过，再将日志写入改为入口旧 Controller 并按新方法摘要验证通过。不改写历史方法或旧失败结果。
- 静态与规模：12 份改动 UTF-8、8 份源码语法、74 个当前本地文档链接和 `git diff --check` 通过；正式参照资产、契约、依赖锁、迁移及 worker 源码与入口字节一致。配方最长函数 27 行；journal 350 行集中格式与安全持久化，Docker 500 行集中物理边界，Runtime 1306 行和 Controller 1014 行继续保留门禁/锁内单序列编排，避免为行数新增混合状态对象或拆开事务。bootstrap 的 79 行函数主要是原有界解包脚本，其他最长函数为 Runtime 的 84 行只读物理核对；本轮不机械切分。行数为文件物理行，含注释/空行，不含依赖、生成物及一次性方法。
- 进行中：无；04a～04c 已完成实现与本机定向开发验证，文档已同步，按仓库流程提交并推送 dev。
- 阻塞与风险：本范围无新增阻塞。未执行数据库/容器/worker 全链路、历史全量测试、Desktop、独立机器或人工验收；窄范围等价性与合成恢复证据不能替代物理重验。软件 `0.4.0`、工作流应用 `cloudhelm-hub/0.4.0`、迁移 head、HTTP/schema、journal r1 及环境/操作/快照 key 不变，旧证据不扩用于当前源码。
- 主要文件：`services/dev-runner/workspace_development_*`、`docs/implementation/p1-2-engineering.md`、`docs/development/p1-engineering.md`、项目计划与进度。下一项为后续任务承接 T-SIM-05a 的 Git 写命令净收益评估；05～07 与后续产品工作包不自动开放，实际投入及剩余工作量待估。

## 2026-10-24：源码简化专项 T-SIM-03

- 原因与授权：用户要求根据文档快速完成 T-SIM-03，不使用子代理、不做大量测试。入口 `dev / 8225782b1e0bcbb60b5af3d469a378692c858da0`，工作树干净；本轮只开放 03a～03b，由主会话执行。
- 重构范围与预期行为：从独立验收脚本及其 manifest、固定 InputSet 整理版本化检查项目录，替换 `modules/projects/reference_assets.py` 的运行时 AST 推导。保留原 50 项 ID、排序与 AcceptanceMetadata 契约；加载时验证目录固定摘要、方法/脚本/bundle 绑定、唯一 ID 和数量上限，只登记方法，不生成通过结论。
- 既有输入问题：修改前直接调用原加载器失败于 `reference_asset_digest_mismatch`，隔离 Git 字节视图同样失败；核对确认只有 r1 README 与旧 InputSet 不符，当前摘要 `5ce65632a8162b5e39ca25d71241b37f5a9bafa3e57e39398147631a10da1ac5`，旧登记为 `d6f93dc9c2968d4a47d38389de65a8d1a79198cc1f77793986e76bfca5fe38c0`，来源为历史文档整理 `3801ce8`。不改旧冻结文件/InputSet；新目录显式登记新公开资产修订及 bundle，生成新引用，不将旧证据扩用于当前输入。
- 已完成：03a 在 `docs/acceptance/reference/check-catalog-r1.json` 固定 `reference-http-checks-r1` / `reference-public-assets-r2`，目录 SHA-256 `85cd4706f3acc9e92b5b774724a125aff6ed66b645537cc4109b1438d6f9abc7`，绑定旧来源 InputSet、原需求/方法与四文件 bundle；清单仅按独立验收资产整理，没有读取参照候选实现或降低原要求。03b 加载器复用原有界无链接读取，验证目录固定摘要、资产/方法/bundle 绑定、1～64 个唯一且有界的 ID，直接构造原 AcceptanceMetadata，移除 `ast` 导入及 `_required_checks`。
- 新登记边界：HTTP 方法仍为 `reference-http-r1.1`，四文件 bundle 为 `sha256:243157984c880154a62a79d53b1368f3a252fde281e414cdd39bd16d027e2b74`；加入目录后的登记 bundle 为 `sha256:5142b355dcf055da498e8705864c789e82c15b656f1ffe3e4ca8c7afc5b0855f`，冻结时间 `2026-10-24T12:17:12+00:00`。既有消费者自动生成新的方法/验收引用及 Task InputSet，不回写旧 Task 或持久记录；软件 `0.4.0`、工作流应用及迁移 head 不变。
- 定向验证：一次性方法 `.thesis-work/t-sim-03/verify.py`（不入库），SHA-256 `d13dfe630a685c69014e2c3a11a891263db5c6625f0a5ffc3508e783965d1985`。WSL Ubuntu-24.04、UID 1000、CPython 3.12.13、内核 `6.18.33.2-microsoft-standard-WSL2`，仓库 `/mnt/e/Project/CloudHelm`；首轮因方法导入位置错误未进入断言，修正后于 `2026-10-24T12:19:40.282227+00:00` 一次完整通过：当前真实加载、隔离副本加载、50 项与旧 AST 输出完全一致，原冻结视图的 AcceptanceMetadata 相同，需求与 HTTP 方法修订不变，登记 bundle/冻结时间确为新输入；脚本变化、目录损坏/缺失、重复/缺失/空/超量 ID、错误方法与 bundle 共 9 项拒绝通过。临时副本自动清理，无常驻测试增加。
- 资产保护与交付检查：原 InputSet、需求和 r1 三份文件共 5 份与入口 Git 字节一致；未改独立脚本、旧清单或历史结果。6 份改动文件 UTF-8、目录 JSON、加载器语法、当前说明/计划的本地文档链接、一次性方法忽略范围和 `git diff --check` 通过。加载器 140 个物理行，最长函数 39 行，无需新增抽象或拆模块；按仓库流程提交并推送 `dev`。
- 进行中：无；03a～03b 已完成实现与本机定向开发验证。
- 阻塞与风险：本任务范围无阻塞；旧 InputSet 对当前 README 的适用性仍失效，仅作固定来源追溯，新资产由新目录绑定。未执行 HTTP/worker/数据库/容器全链路、历史全量测试、Desktop、独立机器或人工验收，不产生产品通过结论。
- 主要文件：独立参照目录新增清单及说明、`modules/projects/reference_assets.py`、工程开发说明、项目计划与进度。下一项具体任务为后续承接 T-SIM-04a；本轮止于 03，不自动开放 04～07 或 P1.3-02，实际投入及剩余工作量待估。

## 2026-10-24：源码简化专项 T-SIM-02

- 原因与授权：用户要求根据文档快速完成 T-SIM-02，不使用子代理、不做大量测试。入口 `dev / 39aef8aa748275b4fe0e334a204f3f302c1ab331`，工作树干净；本轮只开放 02a～02c，由主会话执行。
- 重构范围与预期行为：以绑定源锁、目标平台、Python/uv 版本及文件来源/摘要/大小的版本化 wheel 清单替换手写依赖遍历、marker 与 ABI/platform 筛选；保持 `wheel_plan()` 返回约定、原锁字节、离线安装、种子/快照身份与既有消费者。保留已支持的派生离线配方，不在未证明可移除前改变安装行为。
- 已完成：02a 固定 uv 的公开 requirements 导出确认保留 Windows marker 且不选择目标 wheel，因此采用实际安装复核的固定清单；02b `infra/p1/reference-build/python-wheels.linux-amd64.r1.json` 绑定完整输入身份与 20 个 wheel 字段，清单 SHA-256 `d5d189d0ac6ab6d77cf5cc7579441a66e9df9e8f52d9222bdeb2eaa1022e1f11`，`wheel_plan()` 无链接、有界读取并核验源码固定摘要和输入；02c Workspace 改为同一清单，种子/准入副本、Python 安装 Runtime、后端构建及快照准备的既有调用均经该入口核验，删除 `_selected_packages` 和 `_compatible`，没有遗留引用。
- 环境与固定输入：WSL Ubuntu-24.04，内核 `6.18.33.2-microsoft-standard-WSL2`，仓库 `/mnt/e/Project/CloudHelm`，UID 1000，CPython 3.12.13、种子 uv 0.11.29。原锁 `sha256:ee1eaa6cb0a358d724f8a553265cf59b411248ece569d9bca05f44ae649e7bd2`、Python key `24c0cd1fc33538a10d6ee316b64c85b2fdd4ad28111cbed58de4db9ac637a26b`、种子 manifest `sha256:822d94202c746eb5c9f0b56c7ace295c85b0f32099be318ca95b4756b56e1f89` 及 20 项完整 wheel 描述与改造前完全一致；未改正式 r1 资产、InputSet、软件/工作流应用/迁移版本。
- 定向方法与拒绝路径：一次性方法 `.thesis-work/t-sim-02/verify.py`（不入库），SHA-256 `a0f1cffa3fafe4e7b0a4d3227ccf9b9656cb536e2ac16d641ff5b84cb0dc63c3`；原实现的 wheel/种子与两种锁的快照键保存于同目录 `baseline.json`，SHA-256 `5e88cd0f8a57064ac26fbe029071916931142a5b9d10d57113a7a35cd13c1631`。`2026-10-24T12:02:44Z` WSL UID 1000 执行 `checks`：逐项等价、种子复用零下载、清单缺失/损坏/超长、错误平台/Python/uv/锁绑定及源锁漂移拒绝均通过。原锁快照键 `e2184038d4b7f1f3ff13ac363783d8285675611898ce49599eb33b3402a3996e`，固定注释变体 `9f9a9305dd2029839f0500d59b26b94f47ac5f1c9635347254e1fb93dc386cf0`，均与旧实现一致。
- 真实离线执行：`2026-10-24T12:03:12Z` 同一方法以 root 进入 Docker daemon 挂载命名空间，仅创建本任务 1GiB 实例 `dev-storage-5483abdaf6d94eb0893594edac4d5f38`；UID 1000 经真实存储准入复制/核验正式种子，无历史探针目录扫描。现有 `build_backend` 完成一条后端离线构建、安装与最终 OCI 内容核验，`all_required_verified=true`、无失败；原配方强制 `network=none`、只读 wheelhouse、`--no-build`，实际检查无 IPv4 路由、20 项 distribution 一致及 psycopg binary。OCI 归档 65,600,512 字节，manifest `sha256:ac2a2b566e1ddb669bf3b3f563a32f81f4a8898b405789553d8e6f0172cc3b95`；报告 `/home/cloudhelm/.local/state/cloudhelm/t-sim-02-backend-report.json`，SHA-256 `af86161b50a60f9e2aeb1a2617550243ea525e2a0b901541d54536b61d39639e`。
- 快照与收尾：相同隔离实例内调用真实 `prepare_workspace_dependencies`，首次离线安装、归档及第二次缓存复用通过；20 项 distribution 相同且原环境键保留。快照 1,251 个成员、13,529,218 字节，SHA-256 `848b895c66e3e7402788c99cfce84cfc752d901612c16ac0964434f577c8975c`。后端 17 个受跟踪进程收尾后剩余 0、cgroup 空且容器移除；快照组无残留进程、root 停止并移除 transient slice。`2026-10-24T12:04:31Z` 原维护入口确认仅本次实例卸载、loop 分离、backing/目录移除，回收 1,073,741,824 字节，剩余占账 0；没有加载新交付镜像或清理其它项目镜像。
- 规模与交付检查：Python 依赖模块由 409 降为 367 个物理行，保留固定输入/种子获取与两类核验边界，函数均不超过 58 行；本轮不为 300 行建议机械拆分。Workspace 输入模块 216 行，既有集中输入验证与身份组装函数 76 行（原 74 行），仍属单一输入资格职责；未扩展产品或配方。两份 Python AST、6 份改动文件 UTF-8、新增进度锚点、清单固定摘要、原锁及独立资产差异、`git diff --check` 均通过；一次性方法与基线被忽略，不入库，按仓库流程交付 `dev`。
- 进行中：无；02a～02c 已完成实现与本机定向开发验证。
- 阻塞与风险：本任务范围无阻塞；旧缓存、backing、持久操作引用保留。固定清单只支持当前锁与 Linux/amd64 工具链，变更时需新修订及安装复核；派生离线配方保留，未扩大为通用解析器。未执行 HTTP/worker/数据库全链路、其它平台或历史全量测试，原生 Desktop、独立机器及人工验收未执行。
- 主要文件：`services/dev-runner/python_dependencies.py`、`infra/p1/reference-build/python-wheels.linux-amd64.r1.json`、`workspace_development_inputs.py`、`docs/development/p1-engineering.md` §4.2、本计划与进度。下一项具体任务为后续承接 T-SIM-03a；本轮止于 02，不自动开放 03～07 或 P1.3-02，实际投入及剩余工作量待估。

## 2026-10-24：源码简化专项 T-SIM-01

- 原因与授权：用户要求根据文档快速完成 T-SIM-01，不使用子代理、不做大量测试。入口 `dev / 77634686287b1c7a65bb667cfdd0bf3fd1ef1efc`，工作树干净；本轮开放 01a～01d，由主会话执行。
- 重构范围与预期行为：将 npm 种子从历史探针目录扫描改为固定内容身份直达；复用既有 npm/Python 有界下载与只读发布，增加唯一可信维护命令及显式旧 npm 导入。保留注册字段、锁字节、离线构建、存储准入与复制后验证；不更改业务状态、DBOS 步骤、正式验收资产或其它 T-SIM 工作包。
- 已完成：01a 固定内容身份、受控位置、来源及维护权限；01b 增加唯一维护入口 `engineering_seed_maintenance` 的 `prepare`/`verify`/`import-legacy`，复用既有 npm/Python 有界下载与逐项摘要验证，Python 新准备先验证只读暂存再以 no-replace 原子发布；01c 构建经既有 `prepare_build_seeds` 接缝按固定身份读取，保留实际存储准入、原子复制及复制后验证；01d 显式旧 ID 导入并退役 `_find_npm_seed` 的历史目录扫描，开发说明可从无探针目录开始。Python 保留原内容键和所有既有消费者，不引入通用缓存框架。
- 环境与固定输入：WSL Ubuntu-24.04，仓库 `/mnt/e/Project/CloudHelm`，UID 1000，Python 3.12.13/uv 0.11.29、Docker 29.1.3；本轮开始时未列出运行容器，不能据此证明无持久引用。npm ID `npm-seed-72117acaa92f3ff38c200f28e222b8f7bf37d47f2e9bdef42b1741676f0dbe7f`，正式准备清单 `sha256:fb39c80c89e9c0faeb0c268c7971dbc7bd24fd77d96b87bf466001454c7762b5`；Python key `24c0cd1fc33538a10d6ee316b64c85b2fdd4ad28111cbed58de4db9ac637a26b`，清单 `sha256:822d94202c746eb5c9f0b56c7ace295c85b0f32099be318ca95b4756b56e1f89`。源锁摘要仍为 npm `21b2a52e6e77526a24821f558a7a34b7b02766a0917c5a95d980f879c88e4ad4`、Python `ee1eaa6cb0a358d724f8a553265cf59b411248ece569d9bca05f44ae649e7bd2`；正式 r1 资产、InputSet、源码/工作流应用/迁移版本不改写。
- 自动验证：WSL 执行 `.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance prepare`，在全新的正式 npm 根取得 119 个 tarball、122 文件、139,166,275 字节；Python 核验并复用既有 20 个 wheel、106,618,246 字节。`verify` 离线通过，重复 `prepare` 两类内容均复用且零下载；实际 CLI `import-legacy --npm-probe-id npm-check-d31e8406b1784f9ca2dfc1b9b62176ea` 核验旧内容后保留新正式副本，原目录保留。
- 定向方法：本轮一次性方法 `.thesis-work/t-sim-01/verify.py`（不入库），SHA-256 `010efdab03456ac7bbbd0ced26c12de58402a7c88267c34698d2f669fa86fd66`；WSL 以 UID 1000 执行 `checks`，隔离临时目录中首次旧内容导入/复制后核验、重复导入、缺失/损坏拒绝、损坏不自动修复及越界 ID 拒绝均通过。运行记录从 `2026-10-24T11:45:03Z` 开始；复制目录 fsync 收尾后在 `2026-10-24T11:48:13Z` 用最终版重跑该窄范围检查。构建消费的 tarball、清单、源锁、配方与构建运行时代码均未因 fsync 收尾改变；离线构建证据只复用于这些相同输入，不扩大为最终工程全链路通过。
- 真实执行：同一方法的 `root` 进入 Docker daemon 挂载命名空间，创建本任务专属 1GiB 实例 `dev-storage-3971ff4bbe27463bb2acb26d66546072`；经真实 `EngineeringRegistry.admit` 复制并核验 npm/Python，再次调用复用。仅在该新副本中放入旧 npm 清单，证明正式新种子与旧已准入副本内容等价、旧摘要保留。随后调用现有 `build_frontend` 完成一条真实离线构建：Node 22.23.2/npm 10.9.8、种子只读、`network=none`、无 IPv4 路由、控制面路径不可见，OCI 归档 26,081,792 字节，内容及出口身份核验通过，`all_required_verified=true`。manifest `sha256:40d5caf905d3d476b151d025a4ff71ff1ea4155383cdbf87e46468075d1fea81`；原始报告 `/home/cloudhelm/.local/state/cloudhelm/t-sim-01-frontend-report.json`，SHA-256 `889aa5f201f6006a43f2e9ee7f7c6c37654a29d4a6950c1ecaf8e5e9d13c2b9c`。
- 收尾与静态检查：构建器观察到 130 个受跟踪进程，停止后剩余 0、cgroup 空且容器移除；`2026-10-24T11:47:31Z` 原维护入口确认新临时实例已卸载、loop 分离、backing/目录移除，实际回收 1,073,741,824 字节，剩余占账 0。没有加载新的交付镜像或清理其它项目镜像。8 份改动文件 UTF-8、5 份 Python AST 及 `git diff --check` 通过；未改正式独立资产。Python 依赖模块 409 个物理行，包含现有锁解析/获取/验证边界，解析替换归 T-SIM-02，本轮保持职责以避免无关拆分；其余改动源码 112～182 行，没有超过 60 行的函数。
- 进行中：无；01a～01d 已完成本轮实现与定向开发验证。
- 阻塞与风险：本任务范围无阻塞；旧缓存、backing 和持久操作引用尚未全面核对，全部保留。新增 npm manifest 含真实准备时间，内容身份由固定 spec、锁与逐包摘要决定，构建继续绑定实际不可变副本摘要。未重跑后端完整构建、开发环境快照、HTTP/worker/数据库全链路及历史全量测试；Python 既有种子逐字节复用，不宣称本轮重新从零下载或重验完整安装。共享资源、独立机器、原生 Desktop 和人工验收仍按原计划待交付。
- 主要文件：`services/dev-runner/engineering_seeds.py`、`engineering_registry.py`、`npm_downloads.py`、`python_dependencies.py`、`engineering_seed_maintenance.py`、`docs/development/p1-engineering.md`、本计划与进度。下一项具体任务：后续承接 T-SIM-02a，确定成熟工具的依赖闭包/wheel 清单取得方式；本轮止于 01，不自动开放 02 或 P1.3-02。实际投入及剩余工作量待估，人工验收未执行。

## 2026-10-24：源码简化专项 T-SIM-00

- 原因与授权：用户要求直接执行 T-SIM-00，将已讨论的源码简化改进方案落为任务计划及兼容/验证边界。入口 `dev / 9a67e26ef45992573dd23a8f48745f6d9bb058e4`，工作树干净；只负责 `PROJECT_PLAN.md` 和本文件，由主会话执行。
- 已完成：核对当前规范、总体/专题归属、D02 工作流升级约束、D06 P1 出口、源码入口和精简验证集合；远端 `dev` 查询与本地入口一致。计划修订 27 登记 00a～00c，以及 01～07 的 22 个后续小步，明确输入/负责文件、交付物/退出条件、实施依赖、兼容边界、定向验证及未决责任。
- 已完成：T-SIM-00 计划准备与本地文档检查；后续 01～07 未开放，下一项为 01a。资源统一单列为依赖 P1.3-02 和参照职责分离的集成任务；Git 写入替换先证明净收益，两次鉴权默认保留 action 审计。软件/工作流应用/迁移和设计基线未变，没有新增代码、资产修订或产品能力。
- 运行引用观测：UTC `2026-10-24T11:24:24.140187+00:00`，WSL Ubuntu-24.04、UID1000、仓库 `/mnt/e/Project/CloudHelm`；进入前 WSL 运行列表为空，为只读核对启动现有发行版。只读取固定状态目录的目录/文件元数据、限定名称的 Docker/systemd 列表、进程 comm/cwd 和挂载表；若账本存在只以 SQLite 只读模式计数。本次未读取应用配置、密钥、日志、进程参数/环境或业务内容。
- 保留对象：`development-storage` 下观察到两个顶层目录，其中一个 `volume.ext4` 为 8,589,934,592 字节，当前命名空间未见该根下挂载；npm/Python 种子根各有一个子目录，内容与有效性本次未验证。名称包含 cloudhelm 的容器共一个，状态 exited；cloudhelm* systemd 单元为零，限定 cwd 的相关工具进程为零，资源账本根缺失。没有删除、挂载、回收或重配置这些对象，也未启动产品服务或业务操作。
- 未确认：未挂载 backing 内的环境/日志/数据不可由当前目录计数判断；无进程或账本根缺失不能证明无业务/持久工作流引用。Hub 业务数据、DBOS 状态及其它机器未查询，现有对象用途与可释放性保持未知；控制面及 Runner/存储维护负责人须在对应实施/切换前通过受支持入口补齐核对，不阻塞本次文档准备。
- 文档验证：UTC `2026-10-24T11:30:47.885662+00:00`，WSL 系统 Python 以 `-B` 执行一次性只读文档检查；两份文件 UTF-8、25 个唯一任务行（准备 3、后续 22）、表格/围栏、6 个本地链接及锚点、未来开放/资源依赖/审计边界与 `git diff --check` 通过。去除专项新增正文并还原计划修订号后，与入口提交的原正文逐字一致；无额外未跟踪文件。首次方法因 WSL shell 传参时反引号展开而解析失败，改用 `--exec` 和 UTF-8/Base64 传递后完成上述检查，未改产品输入。
- 未执行：业务、模型、数据库、容器执行、前端/浏览器和人工验收；本次仅做计划准备、只读元数据观测和文档核对，无需重跑无关业务方法。
- 进行中：无实现或文档任务；本条随正常 dev 提交交付，提交、推送与远端检查状态以实际 Git 引用为准。
- 阻塞与风险：本次文档交付无新增阻塞；后续未决项及责任见 [专项计划](PROJECT_PLAN.md#源码简化专项-t-sim)。已有阶段结果仍仅适用原候选，T-SIM-00 不生成新的业务 InputSet 或通过结论；实际投入与剩余工作量待估。
- 主要文件：`PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`。下一项具体任务：本轮交付后停止在 T-SIM-00；后续任务承接 T-SIM-01a，先固定种子内容身份、受控有界位置和准备/导入接口。P1.3-02 及其它产品工作包保持原开放边界。

## 2026-10-24：历史 JSON 精简 T-DOC-01（已完成本轮清理）

- 已完成：按用户授权删除 80 份历史 JSON（P0 7 份、P1 73 份），共 1,488,417 字节；包括 54 份运行/失败/清理回收报告和 26 份历史 InputSet/跨轮适用性记录，没有搬入其他目录。入口 `dev / b20a5e3`，工作树原先干净。
- 留存边界：当前业务读取的参照 InputSet、独立验收资产、契约及历史设计归档保留。旧 JSON 原字节按提交 `b20a5e30fd0f3ddea50b7a7dc9b8e0fc3fbe1df1` 查询，方法见 [历史记录入口](docs/development/p0-seams.md#取回历史方法)；阶段最终结论、失败/未知及人工未验收边界不变。
- 已完成：同步摘要、计划、规范与开发入口，清理指向已删 JSON 的本地链接；后续历史进度中的“保留原字节”描述当时状态，现按本条留存边界解释。
- 静态验证：UTC `2026-10-24T11:06:38.847329+00:00`，在 WSL、已有 Python 3.12.13 环境用只读脚本逐项核对 Git 删除清单、UTF-8、相对链接及保留文件与删除前提交的字节一致性：80 份删除符合清单，18 份修改 Markdown 可按 UTF-8 读取；62 份当前 Markdown 的 471 个本地链接没有已删 JSON 引用或新增失效链接；52 份参照/独立资产与历史设计文件字节不变，业务源码无改动。`git diff --check` 通过。
- 未执行：业务、模型、数据库或容器重验；本次只删除历史资料及同步文档，不改变阶段验证或人工验收结论。
- 进行中：无文档或本地验证任务；本条随正常 `dev` 提交交付，提交及远端状态以实际 Git 引用为准。
- 阻塞与风险：无新增产品阻塞；当前检出不再直接提供被删原始报告，追溯需要上述 Git 提交。主要文件：`docs/acceptance/`、`docs/development/`、`AGENTS.md`、`PROJECT_PLAN.md` 及本文件。
- 下一项：本轮停止在历史文档精简；后续产品工作包由独立任务承接，P1.3-02 及产品验收继续保持未开放。

## 2026-10-24：测试代码精简 T-TEST-01（已完成本轮精简）

- 原因与授权：用户要求测试代码尽量降至原来的 10%，特别指出历史产物测试可直接删除。入口 `dev / 09cf13c`，工作树原先干净；基线为 91 个直接测试/验证文件、20,284 个非空行，统计包括注释/文档字符串，排除依赖、构建产物、JSON、锁文件和文档。
- 影响与行为边界：精简历史实验、全流程重验与专用夹具，保留当前 CI 关键边界、数据库基础、运行时调用的存储探针及独立参照 HTTP 资产。只供已删除实验使用的 P0 接缝一并移除；Hub/Runner 业务行为、协议、迁移、历史 JSON/报告和固定独立资产不变。删除的历史方法通过其原提交复现，不搬入其它目录继续维护。
- 已完成：删除 76 个直接测试/验证文件，另删除 6 个只供 P0 实验使用的接缝/计价模块及临时 Compose 夹具。P0 决定检查保留七组代表性边界和完整 schema 快照；Git/OCI 保留真实内容及主要拒绝场景。移除冻结/重验包装，P0/OCI 方法分别递增为 `p0-decisions-check-r2` / `p1-artifact-content-r2`，不冒用原覆盖。
- 已完成：保留数据库基础及私有夹具、Hub OpenAPI、运行时调用的存储探针和独立 HTTP 资产；清除仅由已删方法调用的挂载命名空间跳转辅助函数及数据库外层适配。Hub/Runner 的实际业务入口、契约、迁移与依赖不变，当前开发文档已改为保留入口和原提交独立复现。
- 规模：同口径直接测试/验证为 15 文件、1,604 个非空行，剩余基线的 7.9%，减少 92.1%；全部源码从 334 文件、50,890 个非空行变为 252 文件、29,405 行，测试占当前源码约 5.5%。没有移动测试目录或压成单行；独立 HTTP 的 378 行和存储探针的 182 行仍计入。
- 自动验证：结果核对时间 `2026-10-24T10:35:30Z`；在 WSL Ubuntu-24.04、已有 Python 3.12.13 锁定环境分别运行 `.venv/bin/python -B -m scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content`，四项通过；覆盖七组纯函数边界、34 路径/36 操作/91 schema 的 Hub 快照、22 个 Git/文件视图检查标签及合成 OCI 内容边界。最终 CI 以 dev 对应提交的“仓库验证 / check”为准。
- 静态核对：471 个公开文本 UTF-8、246 个当前 Python 源码 AST 及 94 个 JSON 通过，已删除模块无悬空导入/动态入口；340 个历史/受保护文件与原 Git 字节一致，76 个当前开发文档链接有效。日常检查及夹具均不超过 205 个物理行，独立 HTTP 资产 442 行保持原字节；较长函数集中表达单个 Git/OCI 场景及清理，不再增加测试框架或包装。
- 未执行：收费模型、数据库/容器、Task/worker/完整工程链与前端构建的本地重验；本次未改对应业务行为，历史覆盖明确退役。人工验收未执行；本任务不开放后续产品阶段。
- 进行中：无实现或本地验证任务；Git 交付按本次 dev 提交与实际远端引用核对。
- 阻塞与风险：无新增阻塞；主动缩减历史故障、并发、真实 HTTP/worker/构建等自动回归覆盖。旧验收证据只绑定原候选，不能用保留检查宣称原完整流程重新通过；今后相关行为变化仍需新的定向证据。
- 主要文件：`scripts/p0/`、`scripts/p1/`、已移除的 `integrations/`、`docs/development/checks.md`、当前开发说明、`AGENTS.md`、`PROJECT_PLAN.md` 和本进度。下一项：按独立授权决定后续产品工作包；本轮停止在测试精简范围。

## 2026-10-24：P1.3-01 共享宿主资源执行（已完成本轮交付）

- 范围：用户授权完成 P1.3-01，不使用子代理，少测试；入口 `dev / 3801ce8`，工作树原先干净。仅开放共享宿主预留、Runner 注册/能力匹配、本地持久确认和整组硬限制；P1.3-02、P1.4 及产品验收保持未开放。
- 实现边界：沿用 P0 的资源身份、整数向量和保守占账语义，新增 `modules/execution/`、执行器资源协议及线性迁移；不重构 P1.2 工程执行，不改历史固定输入/报告。Hub 与执行器分别提交，不声称跨机器原子事务。
- 已实现：`0.4.0` / 工作流应用 `cloudhelm-hub/0.4.0` / 迁移 `0005_p1_3_resources` / 协议 `p1-resources-r1` 分别固定；三张资源表、维护角色注册、API 申请/查询、当前授权/Task/期限门禁、共享池行锁及命令/预留/事件/Outbox 同事务贯通。运行角色只获池锁列 UPDATE，不获预算配置写权限。
- 已实现：同宿主 Runner 共用 SQLite/启动锁，接受和启动标记先持久化；原身份查询恢复丢回执，关闭未启动分配后晚到不复活。受控 dispatcher/CLI 查询回执并同步占账/观察事件；未知保持全额额度，不声称跨机器原子事务。
- 已实现：固定镜像/配方、UID65534、只读根、断网、无宿主挂载/日志和 cgroup v2/systemd 父级 CPU、内存、swap、PID 硬限；两处 tmpfs 覆盖全部沙箱可写文件。初版范围为 scratch，不把历史 P1.2 构建/缓存自动纳入新池。
- 环境：已只读核对 WSL Ubuntu-24.04、仓库 `/mnt/e/Project/CloudHelm`、UID1000、Python 3.12.13、Docker 29.1.3 与 cgroup v2；配置秘密未输出。
- 自动验证：UTC `2026-10-24T10:00:02.831423+00:00`～`10:00:17.232211+00:00`，WSL root 执行 `python -B -m scripts.p1.check_resources --port 55446`，最终方法 r2 固定 280 个公开输入摘要 `sha256:114eef8dfcd986d971a7ee88112f952978a18946b385f9b24a4165c4de844dec`；完整结果 passed，前后输入一致，保存实际操作/预留/进程绑定、容器/父组及内核/工具链引用。此前 r1 输入与通过结果保留原字节；r2 补齐引用并清除一个未用导入，重绑定新输入验证。
- 自动验证：两用户/项目、两 Runner 的并发申请只接受一组；命令重投/异摘要、调用方回滚、期限/能力不匹配、双进程重复投递、账本重开恢复及取消后的晚到启动封闭通过。实际 `cpu.max=50000 100000`、memory.max=128MiB、swap=0、pids.max=32；8MiB tmpfs 实际 ENOSPC、线程超限拒绝、只读根/无宿主 socket 成立。真实进程停止通道未知时 Hub 保留全额占账，原绑定核对后停止并回收容器/父组/tmpfs，剩余占账 0；数据库及私有夹具清理 complete。
- 前序修正：首次方法停在迁移约束命名不一致；第二次因 PostgreSQL 行锁所需 UPDATE 权限不足而停止；第三次已启动真实组，观测侧误用 UID1000 的旧 Docker 客户端目录。均保留原报告 1、原报告 2、原报告 3，未改写失败结论；最后一轮用新输入完整通过。物理未确认时的方法清理会保留账本现场。
- 验证范围：依赖锁离线检查、Hub OpenAPI 快照通过（34 路径、36 操作、91 schema）。未运行模型、前端/浏览器、历史 P1.2 全方法；人工验收未执行。原实现和证据按其原输入适用，不用本轮结果扩张。
- 规模与静态核对：新增资源领域、契约、Runner/HTTP 普通源码为 10～170 行；定向方法主入口不足 300 行，最大函数 45 行，无需再拆职责。统计不含依赖、构建、JSON 快照和迁移声明；已核对改动文件 UTF-8/AST/JSON、182 个当前本地文档链接，以及暂存区全部 280 个源码文件与 InputSet 的字节一致性。
- 进行中：无。实现、本机定向验证、文档和固定证据已同步；本轮交付在 dev，Git 提交及远端状态按实际分支引用核对。
- 阻塞与风险：本轮支持范围内无新增阻塞。真实独立机器、s2413 安装/配额、通用构建/持久数据后端、跨机传输与原生/人工验收尚无本轮证据；P1.3-02 的调整、分维释放、磁盘保留与 Compose 不提前放行。实际投入及后续估算待估。
- 主要文件：`packages/contracts/p1/resource_protocol.py`、`modules/execution/`、`services/dev-runner/resource_*`、`services/hub-api/routes_resources.py`、`database/`、`scripts/p1/*resource*` 和对应实施/使用/退出记录。下一项：独立任务授权后进入 P1.3-02，本轮停止在 P1.3-01。

## 2026-10-21：接续文档文字与结构整理

- 已完成：保留上一会话的文档改动，补齐 AGENTS 的版本、协作和不变量分组，整理总体设计长句、拓扑与研究口径；计划修订 23 集中阶段状态、估算和交付步骤，并折叠已交付轮次。
- 已完成：D01～D06 统一文档性质及状态说明，保留 D02 历史迁移约束和 D05 独有的人测规则；D06a 独立维护原第 19 节的工作包、估算与关键路径，索引及兼容说明已同步。
- 已完成：12 份 P0 决定统一页首字段，身份/迁移表格与规则分开，参照字段表区分决定和边界，Task 决定明确权威引用；支持矩阵 r7 按四类分节，保留原行的候选、输入、数值和结论。
- 已完成：合并 P0 决定的契约/快照/候选入口，补齐开发说明的限制分节、uv 路径定义、s2413 统一口径与参照版本绑定说明。全程由主会话完成，未使用子代理。
- 行为与证据边界：本次仅整理 Markdown，不改变产品状态、API/schema、依赖、迁移、许可、安全和阶段出口；历史 InputSet、JSON 报告、候选源码及归档未改写。当前文档变化不追认旧输入的验证结论，也不开放 P1.3～P1.5。
- 主要文件：`AGENTS.md`、`PROJECT_PLAN.md`、`README.md`、总体设计 v4.7、`docs/design/`、`docs/decisions/p0/`、`docs/development/`、相关实施及验收说明。
- 进行中：无新增产品实施任务；文档内容和定向检查已完成，Git 交付按本次提交与 dev 远端引用核对。
- 验证（2026-10-21T03:42:22Z）：在 WSL Ubuntu-24.04 用 Python 标准库执行只读扫描，36 份改动均为 Markdown，UTF-8、围栏、标题层级及折叠块配对通过；52 份当前说明文档的 548 个本地链接/锚点有效，设计版本和 12 份决定页首字段一致。逐行核对支持矩阵 16 行原证据、D06a 31 个工作包及 D02 两节历史迁移约束，除明确的章节重定位外内容保留；`git diff --check` 通过。
- 验证范围：业务、模型、数据库、容器和浏览器测试未执行，本次未改相应实现，无需重跑。文档整理不生成新的业务 InputSet 或产品通过证据。
- 阻塞与风险：无新增实施阻塞；旧证据仍按原候选/输入/环境适用，不因文档当前版本变化获得新支持范围。
- 下一项：产品实施入口仍为尚未开放的 P1.3-01，待单独任务授权后接入共享宿主资源准入、执行器账本与 Compose 解析。

P0 已按用户选定的 s2413 同机准备范围结项，P1.1 保留既有交付；P1.2 的 C1～C7 修正已在固定 WSL 参照组合闭合。当前没有完整 P1 阶段、s2413 安装/配额、独立交付或原生/人工验收结论；本轮结果不扩大历史接缝或其它产品组合的支持范围。

任务级 [PROJECT_PLAN.md](PROJECT_PLAN.md) 修订 22 已记录 P1.2 修正结果，本次最后未完成的 S3／S4 已结项，P1.3～P1.5 未启动；用户暂时全部使用 s2413 的选择保留，正式独立目标仍属 P1.4/P1 出口前置。以下按记录列出实际工作，较早条目的“下一步”和阻塞描述保留当时状态，以最新记录为准。

## 2026-10-20 · P1.2 最后未完成项接续（已完成本轮修正）

- 范围与分工：按用户最新要求仅承接上一聊天最后未完成的 S3／S4，由主会话独立执行，不使用子代理。入口为 `dev / d9c154f`，原工作树仅有未入库的 InputSet r8；四组 Task r7、操作边界及后端缓存的原通过证据按适用范围保留，不重复无变化的方法，不开放 P1.3～P1.5。
- 已完成：已读取引用聊天和实际 r8 报告。r8 的休眠／恢复、源码 HTTP 变化、候选保持及同锁依赖复用已观察，但完整方法在 `synthetic_data_revision_reset` 因 `workspace_development_reset_request_mismatch` 失败；公共输入前后一致。根因是控制器已构造目标数据修订与递增后代次，Runner 却将此 Spec 与请求中的旧修订／代次比较。
- 进行中：无。本轮完成 reset 目标 Spec、实际锁上传上限及缓存清单方法修补；环境 r12 实际方法通过，退出映射、支持矩阵与使用说明已同步，按下列记录完成 dev 交付。
- 阻塞与风险：本轮修正无剩余实现阻塞；完整 P1、s2413 安装／共享资源、独立交付、Desktop 和人工验收仍不在本次结论内。实际人日与后续估算待估，不按重复方法运行或代理墙钟折算。
- 主要文件：`services/dev-runner/workspace_development_runtime.py`、`packages/contracts/p1/workspace_uploads.py`／OpenAPI、`scripts/p1/check_workspace_development.py`、`docs/acceptance/p1/`、计划／进度、使用说明与支持矩阵。验证：WSL reset／上传窄检查、契约快照及 r12 固定环境方法通过；原三组证据只读复核适用性，人工验收未执行。下一项：本次范围已结束；后续独立任务入口为 P1.3-01，本轮不启动。

### 本次小步结果

- reset 修补：WSL UID1000 使用 r8 原 journal 的真实请求和目标 Spec 核验，数据修订为 `reference-synthetic-r2`，代次从 1 变为 2；旧修订、旧代次、多增一次及错误源码摘要四个负例全部拒绝。修改文件 UTF-8／AST 和 `git diff --check` 通过；没有新增通用测试或重跑已通过业务方法。
- r8 归档与清理：失败原报告与私有原文件逐字节一致；清理收据记录 UTC `2026-10-20T08:31:08.962201+00:00` 核对并删除原环境的两只已停止容器和一张空网络，父组已不存在，loop／backing／实例目录全部回收，8,589,934,592 字节释放且剩余占账 0。原失败结论保持；下一步固定 r9，仅执行完整环境方法。
- 固定输入：InputSet r9绑定已推送的修补源码 `1ee304039050b148bbd39007e9260482dfbe18a8` 与 319 个公开输入。执行期间候选字节冻结，四组 Task 与其他已通过方法不重复；下一项为 r9 环境生命周期的实际执行及原结果归档。
- r9 实际结果：数据重建已通过，旧用户数据及旧种子删除，目标 `reference-synthetic-r2` 种子存在，代次从 1 变为 2。随后在 `fixed_lock_variant_cache_invalidation` 收到 `engineering_http_422_request_schema_invalid`；固定原锁 33,551 字节、获准变体 33,625 字节，超过既有 32KiB 上传边界。公共输入前后一致，完整方法仍为 failed；原环境已停止但挂载待按身份清理。计划补齐必要的 48KiB 上传边界，完整 JSON 仍限 64KiB，契约／快照和说明同步后固定新输入，其他已通过方法按实际依赖复核适用性。
- 上传接缝修正：单文件上限兼容扩展到 49,152 个 UTF-8 字节，完整 JSON 仍限 65,536 字节。真实锁变体 JSON 为 35,690 字节且能通过原严格解析；ASCII／中文恰好到上限可接受、超过上限拒绝，错误摘要及超大 HTTP body 拒绝，内容仍从持久 command dump 排除。WSL 契约快照检查通过（32 路径、34 操作、85 schema）。
- r9 收尾：失败原报告逐字节归档；初次清理核对两只已停止容器、空网络、父组、loop／backing／目录已删除，但即时空间回收不足，保持待核对。UTC `2026-10-20T08:42:08.946238+00:00` 的补充收据核对同一宿主设备与原基线、sync 后实际空闲增量 8,589,946,880 字节，确认原 8GiB 回收，剩余占账 0；原初次未知记录未覆盖。下一项：固定上传修正候选并继续环境方法。
- r10 实际结果：获准锁变体已由真实文件入口写入并实际安装、启动，原锁复用与新锁未复用、实际锁摘要变化均已核对；方法随后在 `workspace_development_lock_cache_entry_set_mismatch` 失败。根因为方法读取了 `workspace-python/<Workspace作用域>` 的目录名，而真实依赖键位于该作用域下一层；不是实际缓存命中／失效失败。本次只修正方法按项目／Workspace 规范摘要进入对应目录，保留私有目录、设备、所有权和有界清单校验，方法递增 r4；产品代码不变。下一项为原池窄核对与收尾，再固定新输入完成未知锁拒绝和销毁回收。
- r10 原池窄核对：修正后的清单读取与原 journal 的两个实际依赖键完全一致，原锁 key `3f60c141…` 两次 resume 均 reused，新锁 key `696c51ef…` 未复用；原报告字节一致，WSL AST 通过。原容器／网络及池按身份清理，实际回收结论见独立收据，不改写原方法失败。
- r11 实际结果：完整物理流程已推进至 dispose，源码／候选、同锁复用、新锁失效、数据重建、未知锁拒绝、实际停止及候选保留均已有直接记录，父组和整个 8GiB 池实际回收、剩余占账 0。方法最后一处缓存清单调用遗漏新 binding 参数，因 TypeError 未执行最终保留断言，完整方法仍记 failed。此遗漏为本次方法修正造成；只补齐调用并将方法递增 r5，核对全部三个调用点后固定新输入，不改写 r11 原失败结论。
- r10 后续回收核对：原即时空间观测及第一份 inode 观测均保留未知；补充 r2绑定原收据，证明 inode 在删除后重新分配为小文件，原 8GiB 已回收、剩余占账 0。
- r12 最终方法：InputSet r12固定已推送源码 `f04e5a7be96e8a54365cd7864720412ce88118d4` 的 319 个公开输入，SHA-256 `fa4e860034677a8d5428e2dbd8ddf90cb8b05a973ff1db70d7ec585dd1313289`；输入提交 `e0314f7`。WSL 维护命令 `engineering_storage_fixture --method workspace-development --input-set docs/acceptance/p1/input-set-p1-2-r12.json --port 55445` 的原报告逐字节归档。UTC `2026-10-20T08:59:51.929493+00:00`～`09:05:33.242185+00:00`，方法 r5 `status=passed`，六项 required_checks 全 true，前后输入一致，未知锁拒绝且缓存不新增、dispose 后候选／依赖缓存仍在。
- r12 回收：原包装因即时全局空间增量不足记录 `host_reclamation_unconfirmed`，原字节保持；容器／网络／父组、loop／backing／实例目录已停止或删除。补充核对于 UTC `2026-10-20T09:07:10.702632+00:00` 通过 ext4 原 inode 删除后重分配的实际身份核对，确认 8,589,934,592 字节回收、剩余占账 0。
- 退出映射：适用性复核 r12确认原操作边界 r3、后端 A→A→B r3 与四组工程 Task r7 的报告 SHA／方法字节及受影响调用范围；313 个 r7 公共输入未变，六项变化逐项说明。仅复用原覆盖范围，没有把旧运行改写为 r12。计划修订 22、[P1.2 退出映射](docs/acceptance/p1/p1-2.md)、支持矩阵 r6 与使用说明同步，C1～C7 和本次 S3／S4 闭合；本轮没有新增阶段、人工验收、s2413 安装或发布。
- 交付核对：本次 7 份收尾文档／JSON 的 UTF-8、相对链接、原报告字节、报告 SHA 绑定及 r12 的 319 个固定输入均通过只读复核，`git diff --check` 通过；没有重复业务方法。输入提交 `e0314f7` 的[仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/39397423835) completed/success，只支持该工作流覆盖范围；收尾文档按正常 dev 提交推送，后续提交的检查以其实际运行记录为准。

## 2026-10-20 · P1.2 修正接续（此前记录）

- 已完成：读取引用聊天并核对当前 `dev / f1fd37c`；保留 `candidate_freeze.py`、`engineering_fixture.py`、`workspace_development_lifecycle.py`、`workspace_development_runtime.py` 的 4 个未提交修补。原聊天中断，最后一次 debug-14 未留下报告，不能补记成功。
- 执行计划：S1 复核恢复与候选冻结修补（仅上述三个产品模块）；S2 完成四组真实 Workspace／Build × Task 完成／取消方法（仅 Task 验证与公共工程夹具）；S3 在两项交回后串行执行增量环境方法，按实际阻断细分修复；S4 固定新源码与 InputSet，核对原操作边界／后端缓存证据的适用文件，同步退出映射和使用说明并提交推送 dev。
- 分工与边界：本轮子代理按用户明确要求使用 `gpt-6.1-sol / max`，各小任务注明文件和退出条件；真实数据库／容器方法只授予一个执行时段。主会话负责计划、证据绑定、文档与 Git；不重复已无变化的方法，不开放 P1.3～P1.5。
- 阻塞与风险：增量环境及四组 Task 尚缺最终候选通过记录；遗留修补尚未审核。当前 WSL Ubuntu-24.04 可访问，内核 `6.18.33.2-microsoft-standard-WSL2`，Docker 仅见一个已退出的旧 CloudHelm PostgreSQL 容器；其归属核对前保留。实际投入与剩余估算待估。
- 验证：已执行引用聊天、分支／差异和运行环境只读核对；本轮业务方法未执行。人工验收未执行。
- 主要文件：上述 4 个遗留文件、`scripts/p1/check_engineering_task_control.py`、`scripts/p1/check_workspace_development.py`、`docs/acceptance/p1/` 及计划／进度／使用说明。下一项具体任务：交回 S1 修补审查与 S2 四场景实际结果。

### 接续小步结果

- S1：修正非 prepare 操作的环境不存在判断；保留运行中 PostgreSQL，确认旧 backend 停止后再准备替换依赖。休眠后新建 runtime 按原 prepare 身份发现资源并取得真实执行锁；候选库存规范化 Docker Mounts 顺序。WSL 三文件 UTF-8／AST、挂载反序等价及调用顺序检查通过，`git diff --check` 通过；真实生命周期仍待 S3。
- S2 首轮开发方法：UTC `2026-10-20T07:41:42.779907Z`～`07:42:55.256495Z` 在第一组 Workspace 物理 apply 遇 `workspace_file_conflict`。夹具在实际修改并固定候选后仍采用初始物化摘要，正在改为候选的实际 manifest；本轮同时存在 S1 文件变化，不能写成固定输入通过。失败原报告保存在私有路径，保留的专用池正在独立核对收尾。
- 原证据适用性：只读核对 r3 的操作边界实际执行路径及后端报告的 19 项方法文件、18 项固定源文件，相关行为字节未变；环境列权限、未调用的诊断／环境代码变化不扩张旧证据范围。manifest 的 Git 批量读取优化须在最终新输入下重新校验，r3 旧 InputSet 不声称匹配新代码。
- S1 提交：`06e0420` 已正常推送 dev；不由静态检查推定生命周期通过。
- S2 方法修正：Workspace 意图改用刚固定的候选摘要，方法递增 `p1-2-engineering-task-control-r2`；失败也依据数据库夹具实际收尾及空进程登记记录结果，显式关闭方法 runtime。三个脚本 WSL AST 与差异检查通过，未重复开发全方法。首轮保留池已于 `2026-10-20T07:45:00.113945Z` 按实例身份核对并释放 8,589,934,592 字节，剩余占账 0；清理收据 SHA-256 `586412dc64335206eda6212bd75f89fa1b1f24083aec12f096478ca09faeb527`，失败报告 SHA-256 `06f2f8b568e1419450ddb141f37eb17d70fcc5877c3631275d4cd4c33057a818`。下一步固定新 InputSet 并运行两项正式方法。
- 固定候选：InputSet r6绑定 `bf453a22f94fa17445596c4f39c050ac0d689c2b` 的 319 文件，SHA-256 `c213422a5cef782127282ee1eea237d18adfbf02649ac43beba1ca0888e9410c`；新的批量 Git 校验实际通过。候选及输入均已推送 dev，对应仓库检查成功。
- S3 r6：UTC `2026-10-20T07:49:35.783593+00:00`～`07:51:26.884096+00:00` 的原报告在休眠／恢复场景以 `workspace_development_stop_unconfirmed` 失败。源码 r1/r2 HTTP、live reader 候选冻结及候选保持已观察，前后输入一致；不能据此判定完整方法通过。API／worker／数据库及父组已停止，因仍有容器挂载，8GiB 池保守保留待核对。下一项为停止确认的定向修正与原池收尾，再绑定新候选。
- S3 定向修正：`cgroup.events` 的 exists→read 存在退出回收竞态；现直接读取，只有 FileNotFoundError 视为组已移除，其他读取错误或 populated 继续拒绝，容器 Running/Pid 与父组停止检查保持。WSL 窄复现覆盖消失、不可读、仍 populated、空组、容器仍活五分支通过。原池在 WSL namespace 变化后按原注册与 backing 身份核对；清理收据确认本环境容器／网络、父组、loop、backing／目录回收，8GiB 占账归零。后续验证及清理保持 WSL 会话存活；下一步为 r7 两项正式方法。
- r7 固定与 Task 结果：InputSet r7固定 `ef8dd026ac255a2642b4d4115f55f62225d10b91` 的 319 个公开输入；四组 Task 原报告于 UTC `2026-10-20T08:06:18.756703+00:00`～`08:11:33.663020+00:00` 全部通过，前后输入一致。Workspace／Build 完成先因 `writes_unsettled` 返回 409 且无完成报告，真实回执后 completed；取消先待物理核对，随后 cancelled，Build 取消核对为 closed_unstarted。真实 Build 完成 succeeded、ended_reconciled、exit 0 且内容核验通过。数据库／API／worker／原池回收均 complete，无剩余占账；其余完成条件仍标为协议验证输入，不是人工验收。
- r7 环境：首次在启动前遇端口占用，空池已回收，保留原记录及清理。换用 55440 后仍在休眠失败，固定输入原报告及清理保留。直接诊断表明停止及绑定可通过；调用链确认 stop_services 误用上一次已完成 resume 的 latest_operation_id，Hub 当前门禁按 `operation_not_pending` 拒绝，被外层归类为 stop_unconfirmed。现生命周期统一在新操作前绑定当前 operation_id／request_digest；仅该接线改动，WSL AST 通过。四组 Task 不执行环境生命周期，保留 r7 结果；下一步 r8 只重验环境。

## 2026-10-18 · P1.2 缺口修正（进行中）

- 已完成：核对当前入口 `dev / c28a85a`，工作树原先干净；重新核对计划、D03、实施说明及退出记录。保留 P0 结项和旧候选／原字节报告，撤回 P1.2 已无剩余实现项的判断。
- 原因与行为边界：固定制品环境不能替代可变 Workspace 日常环境；Task 两来源操作合并缺合计／唯一性校验；后端 generation 换键尚非真实输入变化证据；合成 Task 写意图尚非真实 Workspace／Build 贯通。修正保持 128 上限、统一事务、当前授权、未知物理状态保守处理，不开放 P1.3/P2。
- 进行中：按计划 C2 先修边界；C3～C5 分步补环境契约／记录、增量执行、生命周期；C6～C7 固定新源码和方法后补缓存及四组 Task 证据。子任务固定 `gpt-6-luna / max`，小步轮换代理，主会话负责文档、集成与 Git。
- 阻塞与风险：上述实现和新候选验证尚缺；当前无外部输入阻塞。新增工作实际投入和剩余估算待估。
- 主要文件：`modules/collaboration/facts.py`、`modules/workspaces/`、`services/dev-runner/`、专属契约／迁移／`scripts/p1/` 及本轮计划、实施、使用和退出记录。
- 验证：本条仅完成状态与差异只读核对，业务测试和服务尚未执行；旧 r1/r2 通过结论不自动用于新实现。人工验收未执行。
- 下一项具体任务：完成 C2 的 128、129、跨来源重复 ID 定向验证，随后接入可变开发环境。

### 本轮小步交付

- C1：已纠正计划、进度、退出映射并固定实施说明，提交 `8e1f390` 已推送 dev；仅检查文档差异，没有由此产生功能结论。
- C2：完成／取消共用完整操作合并器；保留 128 上限，超量为 `task_fact_projection_scope_too_large`，重复为 `task_fact_projection_duplicate_operation`，没有截断。子代理在 WSL/Python 3.12.13 的纯投影方法核验 128、129、跨来源重复与来源错误归一化通过。主会话补了真实应用映射的独立方法，等待新候选下执行；该方法的注入来源仍仅为协议验证输入。
- 集成修正：真实工程操作原先只因未存在于 `task_operation_links` 而被 Task blocker 隐去 ID；现按 Workspace／Build 领域原意图核对所属项目与 Task，再执行当前 `operation.query` 鉴权，跨 Task 继续拒绝。实际 ID 可见性待 C6 四场景核验。
- C3／C4：可变环境契约／表和 Runner 依赖／服务切片正在交付；新增 backing 生命周期 pin 接缝，使长期服务固定存储身份而不长期独占短命令锁，回收还检查容器挂载。该接缝尚未运行验证，整池持续占账不变。
- 版本：新增开发环境能力按语义版本准备开发源码 `0.3.0`，工作流应用单独 `cloudhelm-hub/0.3.0`；SDK 未变。WSL `uv lock --check --offline` 通过，未升级依赖，未发布 tag 或 Release。
- C3 基础：独立环境／操作表、契约和迁移 `0004_p1_2_development` 已交付。子代理在 WSL 新隔离 PostgreSQL 实际初始化并反射核对全表、CHECK 名称、活动／未决唯一索引、API/worker 列权限，通过；契约 ready 正向、resume 固定 Spec、同修订 generation 重建及无任意路径／就绪请求字段通过。初次过长约束名在本次新迁移内缩短后重验通过，未改旧迁移。该检查为开发输入，最终新候选方法尚未运行。
- C6 方法：A→A→B 后端方法已移除人为 generation 失效场景，B 固定为已授权路由变体且独立求源码摘要；静态准备通过，没有运行真实 BuildKit。四组真实工程 Task 方法已交回，采用仅订阅 control/orchestration 的同版 Task worker 作为确定屏障，再由普通 worker 核对工程回执；尚未运行真实场景。两个已有提交的“仓库验证 / check”已成功，不能替代上述业务证据。
- C4 依赖切片：私有安装快照、固定原锁／注释变体字节校验和同键归档核验复用已实现；WSL 导入与内嵌 bootstrap 语法检查通过。由于存储 noexec，安装和运行在容器有界 exec tmpfs，持久池只保存已核验快照；尚未实际执行安装，不能记录命中／失效已通过。
- C5／C7 接线：生命周期与只读查询、当前 gate、live reader、worker 关闭收尾正在集成。query 只探测既有进程与数据，不通过重启／重装／重置得到成功；后台服务只能由已接受操作推进，关闭未知保留核对与占账。
- C3～C7 实现已交回：五种环境命令、受限运行／热更新、只读物理观察、数据修订、持久操作日志、候选 reader 和单 worker 接线均已落盘；主会话已完成全体公开 Python/JSON 的 UTF-8 解析，OpenAPI 已按新增入口重导出。运行验证尚未执行；首次快照一致性核对暴露响应 schema 漂移，已为每路由独立建立响应映射并重新生成，后续由实际契约检查裁决。
- 规模评估：已拆 source、probe、bootstrap、Docker、journal、Hub 命令／查询／回执；Runner runtime、Docker、依赖与生命周期控制器仍超过建议行数。包含集中安全边界及嵌入执行脚本，本轮在当前功能范围内集中验证，不以机械行数继续引入重构；大型模块的集成风险保留在当前候选检查范围。
- 下一项具体任务：冻结新实现与 InputSet，依次执行操作边界、后端 A→A→B、增量环境及四组真实工程 Task 方法；只有实际方法通过后才重裁退出。
- 集成前核对：OpenAPI 的多处漂移最终定位为主会话生成 JSON 时使用的模糊补丁定位，已通过 apply_patch 完整替换真实导出结果；WSL `scripts.p1.check_public_contracts` 通过，32 路径、34 操作、85 schema，旧路径未移除。两处新增文件的 EOF 空行已清除；首个实现提交的格式检查失败未阻止提交，后续提交纠正，不沿用该次通过结论。
- 新候选：InputSet r3 固定源码 `799243856d1749d52c15ed9f476c848cc3057bb1` 的 319 个公开输入；操作边界方法正在运行，其他真实方法尚未执行。旧 r1/r2 报告原字节保留。
- r3 实际结果：操作边界通过 128／129／重复的应用分类与取消待核对，临时数据库已清理；后端真实输入缓存通过 A→A→B、同 builder 身份、A 制品不变、B 源码／key／步骤／制品变化及实际路由函数结果，前后输入匹配，builder/进程停止并清理。
- 方法纠正：未知锁在 Hub 元数据准入阶段实际应为 HTTP 409，而非方法假设的 422；只修正环境方法的该预期并递增方法修订 r2，不改产品代码。其后新 InputSet 重新绑定环境／Task 方法；r3 操作边界及后端结果保留原绑定，按相关源码／方法字节一致性复核其适用性，避免无变化场景重复重执行。
- r4 首次环境方法：失败原记录在读取固定参照文件时因 DrvFs 目录不能充当 Linux 私有目录而拒绝，未进入依赖安装／应用服务启动；输入前后匹配，API/worker/数据库已停止。改用既有固定后端读取与独立 P0 manifest 交叉校验，不放宽受控运行目录权限。
- r4 回收：定向清理核对原实例注册及 Docker 命名空间，原父组已消失、loop 已脱离，backing 与目录删除；实际确认回收 8,589,934,592 字节，剩余占账 0。失败原记录未覆盖。
- 验证方法效率：InputSet 仍核对完整文件集合及每份源码的 Git blob、长度与 SHA-256，Git 对象改为一次 `cat-file --batch` 读取，替代 319 次 `git show`；输入结构与既有 manifest 修订不变。新方法字节将由后续 InputSet 固定。
- 后续开发接线（未冻结工作树）：修正 prepare 命令摘要不能包含新生成的环境 ID、操作查询误读环境字段、API `updated_at` 列权限；修正只读 wheel 种子定位、原锁到离线配方、uv 版本输出、日志驱动、归档权限与 tmpfs 采集、私有安装键表示。临时目录按实测 uv 二进制大小及离线参照配方调整，容器 768MiB 与父组 896MiB 硬上限不变。
- 独立依赖开发记录：20 个分布、Python 3.12.13/uv 0.11.29、归档 13,529,252 字节和同键复用已实测，实际 tmpfs 上限由容器内核核对，父组停止；仅技术切片结果，不是完整环境或阶段验收。
- 后端服务开发观测：修正生成脚本的转义及 gzip 逆序反复解压后，真实迁移到 `0002_add_updated_at_index`，`/health`、`/ready`、源码标记与便签写入均通过。修正候选冻结时 reader 查询重复取工作区锁；debug-9 已生成带 live reader 的独立候选，随后在恢复 API 的列权限处失败。debug-10 正继续；所有失败保留在私有原记录，最终固定候选未形成完整通过结论。

## 2026-10-18 · P1.2 固定验证与交付收尾

- 已完成：P1.2-01～02 的 Git 来源、独立工作区、受控文件修改、候选冻结、离线依赖/构建、BuildRun/三角色 OCI、受控存储与环境/数据重建，以及真实 HTTP/DBOS 单 worker 接线。契约、迁移、使用说明与 [退出映射](docs/acceptance/p1/p1-2.md)齐备。
- 已完成：InputSet r2绑定源码 `118216079d2c0d7579443f4b297d67971b89c545` 的 290 文件；完整结果 r2于 `2026-10-17T20:13:53.211867Z`～`20:18:41.586038Z` 通过，前后输入完全匹配，`end_to_end_chain_complete=true`。该源码已推送 dev，[仓库验证 / check](https://github.com/ChaceQC/CloudHelm/actions/runs/39065652760)成功。
- 自动验证：真实导入/Task/物化/文件写入/候选/继续开发/构建链贯通；候选保持不变，BuildRun `build-5620ffeff3294eeda798be0e689037b4` 为 succeeded，frontend/backend/postgres 三份制品核验并加载。独立 HTTP 136 个断言全部通过，覆盖重启持久性、数据库不可用、暂停恢复及数据 generation 1→2；这是重复分段断言数，不是产品覆盖率。
- 回收：API、worker、观察器、隔离数据库、应用容器和父组均停止；本次 8GiB 池卸载、loop 脱离、backing/目录删除，实测回收 8,589,934,592 字节，剩余占账 0。早期 4GiB 的即时未知回收已由补充 ext4 核对解除；历史失败和收尾收据均保留。
- 镜像清理：按标签和完整镜像 ID 核对无容器引用后，仅删除旧 `cloudhelm-reference-backend:p0.2-r1` 与 `cloudhelm-reference-frontend:p0.2-r1`，使用 `image rm --no-prune`；清理记录保留结果。当前验证镜像、固定公共工具链/数据库镜像和内容证据保留，没有全局 prune。
- 进行中：无 P1.2 实现或运行验证任务；本条及固定证据作为收尾文档提交。阻塞与风险：本轮退出无阻塞；支持限于固定受控 WSL 组合，实际人日与后续投入待估。
- 人工验收：未执行，保持 null；未发布 tag/Release，未合并 main，未进行 s2413 安装、独立交付或 Desktop 验收。
- 主要文件：`modules/projects/`、`modules/workspaces/`、`modules/delivery/`、`services/dev-runner/`、Hub API/worker、`packages/contracts/p1/`、`scripts/p1/`、`docs/acceptance/p1/`。下一项具体任务：P1.3-01 共享宿主资源准入，当前尚未启动。

## 2026-10-18 · P1.2 中断接续（实施过程）

- 已完成：读取用户引用会话，确认其因请求限流中断；当前入口 `dev / 3b42d20`，保留已有来源回执、受控文件操作、离线依赖/前端构建及开发存储未提交实现。当前任务继续授权 P1.2，子代理明确使用 `gpt-6.1-sol / max`，新切片轮换新代理。
- 已完成：计划修订 16 将剩余工作分为候选、工作区应用、后端构建、前端收尾、开发存储、构建记录六项，后续依赖稳定后接 API/worker 与环境/数据。
- 进行中：逐项接续现有实现并整合；主会话负责最终文档、输入与证据绑定、Git。涉及现有模块拆分仅为接通上述职责，保留授权、Task、幂等和物理事实边界。
- 阻塞与风险：最终候选、Hub/worker 接线、完整制品和环境退出项尚缺证据；旧通过结果不自动适用于当前未提交字节。无新增外部输入阻塞，实际投入与剩余工作量待估。
- 验证：只读核对 WSL Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、uv `0.11.29`、Docker `29.1.3`，名称匹配 cloudhelm 的容器为空；本轮业务验证尚未执行，等待具体切片交付。
- 主要文件：计划 R1～R8 所列模块及 `docs/acceptance/p1/`；下一步为收齐六项接口与定向证据，再接通最终受控开发链路。

### 本轮已交回的小步

- R1：候选冻结、只读内容、稳定操作核对及私有 Git refs 已实现；WSL `check_workspace_candidates` 于 `2026-10-17T19:05:21.888720Z` 通过 27 个检查标签。正常采集使用真实 Docker 库存，相关拒绝部分为隔离 fixture；不提供任意宿主编辑器冻结。
- R2：工作区命令/查询/可信回执、当前版本与权限及 Task 完成/取消 pending 已接入；`check_workspace_application --development --port 55439` 于 `2026-10-17T19:09:04.391355+00:00`～`19:09:21.501612+00:00` 通过并清理。初次文件回执原字节保留，当前 binding 独立递增；尚不由此证明 worker/资源执行链。
- R3：后端断网构建于 `2026-10-17T19:00:47.093205+00:00`～`19:01:35.735652+00:00` 通过；20 项锁定依赖安装、入口及迁移 head、缓存命中/失效、OCI 和停止事实已核验。原字节报告 SHA-256 为 `df122d1507eadf848b883d2789da0b1b0e3372406ed231b50c2b2ce2796e7f2d`。此前两次发现 native 快照空间不足及检查方法不兼容 FastAPI 惰性路由，修正配方/方法后通过，没有扩大限额。
- R4：主会话复用并重新核验 npm seed，运行前端方法；`2026-10-17T19:02:38.878904+00:00`～`19:04:28.244261+00:00` 通过断网编译、OCI 各层及最终 dist、缓存拒绝和停止确认。原字节报告 SHA-256 为 `ed62ac5f1ad54349ea92878977feb99f2ed4a92ac002ef1ac35928c942c74718`，内存峰值 3,111,583,744 字节，121 个跟踪进程全部退出；不包含镜像加载或 HTTP。
- R5：可配置专用存储提供者 r2 已实现；`verify-pool` 于 `2026-10-17T18:56:25.004726+00:00`～`18:56:27.770514+00:00` 实际验证 64MiB 池的 ENOSPC、停止保留、remount、文件及 backing 回收。原字节报告 SHA-256 为 `b3ea6d1b1eb5fe7e69403c4d735b984debc263b13eee3761ca0d9ad8c64907ad`；实例已移除，应用写入路径待集成，不扩大到任意容量/主机。
- R6：BuildRun、三角色内容与执行观察、pending 及线性迁移 `0003_p1_2_builds` 已实现；`check_build_records --port 55438` 于 `2026-10-17T19:07:40.694562+00:00`～`19:07:50.671935+00:00` 通过并清理。覆盖真实数据库约束/权限/UoW与合成执行协议，未以合成成功代替 Runner。
- 主会话已接 HTTP 工程申请/查询与 DBOS 同事务交接；API factory/OpenAPI 可在无数据库 lifespan 下导出。R7 正接真实 worker、完整制品运行及新 InputSet 方法，完整 P1.2 退出尚未判定。
- 主会话定向回归 `check_foundation --development --group tasks` 于 `2026-10-17T19:37:55.131742+00:00`～`19:38:36.454195+00:00` 通过 32 个 Task 结果键，覆盖新增 pending 汇总后的完成/取消/竞态和真实 worker 控制；夹具 `cloudhelm-p1-0eae1a15ed98` 已清理，非完整 P1.1 重验。当前 OpenAPI 快照核对为 25 路径、27 操作、71 schema；123 个变更公开文本的 UTF-8、103 个 Python AST、9 个 JSON 和 69 个 Markdown 本地链接检查无失败。
- R7 开发接线：真实 HTTP/同事务入队/单 worker 已跑通来源、Task、文件修改、候选和恢复开发，候选保持不变；前半链记录及定向清理记录分别保留运行与回收事实。该次存在并行无关构建文件漂移，只作为开发接线证据。
- R7 制品环境：复用已生成的前后端归档并核验 PostgreSQL 依赖，真实完成三角色加载、迁移/就绪、独立 HTTP、重启持久性、数据库不可用、暂停恢复及数据重建；原字节报告记录全部容器/父组停止删除、池卸载、loop 脱离与 backing 删除，但当次宿主空间增量不足，仍保守占账 4GiB 待核对。此前失败定位并修复了 Docker 29 manifest/config 身份差别、挂载命名空间、PostgreSQL shm、固定镜像的文件权限与内部网络入口；没有将失败写成成功或删除写成额度释放。
- 当前固定运行组合：数据库 UID1000、64MiB shm；后端沿镜像 UID0 且 drop ALL；Nginx master UID0，仅保留 SETUID/SETGID/CHOWN，三服务均只读 root。三服务与迁移处于 896MiB/1.5CPU/256PID 父组，平台控制进程另计；独立验收使用只连当前前端的有界 loopback 入口，不构成 P2 预览或整机容量验收。下一步固定实现提交与新 InputSet，运行完整工程链。
- 实现提交 `ff8056744a95db3fbf1fc2421afcdbc51eb47e15` 已推送 dev，对应[仓库验证 / check](https://github.com/ChaceQC/CloudHelm/actions/runs/39065135382)成功。InputSet r1 固定 290 文件；首次完整方法的前后输入均匹配，但在 Build 申请前暴露固定前端来源 12 文件与离线配方 10 文件的成员接缝，尚未启动 Builder；失败原记录及8GiB 池清理收据保留。修复仅核验原 Dockerfile/.dockerignore 的固定摘要后选择离线配方输入，未知文件和字节变化继续拒绝；该改动将由新输入重新绑定。
- 早期环境验证的 4GiB 保守占账已通过补充只读核对 r2解除：绑定原报告 SHA-256、原 backing 设备/inode，确认实例与 loop 均消失，ext4 inode 已在原删除之后重新分配且当前 bitmap 空闲、blockcount 为 0；原文件已无分配块。r1 无法排除 inode 复用的核对记录保留，不改写原未知结论。该核对仅说明 WSL ext4 可复用空间，不声称 Windows VHD 文件已缩小。

## 2026-10-17 · school-docs 本地目录忽略

- 已完成：根目录 `.gitignore` 新增 `/school-docs/`，忽略该目录及其内容；修改前确认目录尚未被 Git 跟踪。
- 进行中：无；阻塞与风险：无。
- 主要文件：`.gitignore`、`PROJECT_PROGRESS.md`。
- 验证：`git check-ignore -v -- school-docs/ school-docs/ignore-rule-probe.txt` 均命中新增规则，`git status` 不再列出该未跟踪目录，`git diff --check -- .gitignore` 通过。仅核对 Git 忽略规则，未运行业务测试。
- 下一步：等待用户后续任务。

## 2026-10-15 · P1.2 接续实施（进行中）

### 已完成

- 核对接续入口 `dev / 8dc47f5`；工作树已有数据库权限/表修改，以及 Git 文件视图、工作区结构、Runner 契约与探针未提交文件。本轮保留并接续这些 P1.2 草稿，不回退既有工作。
- 根据用户最新要求，将接续代理指定为 `gpt-6.1-sol / max`。计划修订 14 保留既有细分，先核验三个已有实现小步，再依次接工程授权/输入、候选、增量环境、构建及最终集成。
- 主会话核对当前远端 dev 与本地一致；于 `2026-10-15T07:58:41Z` 核对 WSL 内核 `6.18.33.2-microsoft-standard-WSL2`、`uv 0.11.29`、Docker `29.1.3`。新增 [P1.2 证据索引](docs/acceptance/p1/p1-2.md)，按退出项保留缺口和支持边界。
- Hub 结构代理完成 01c：来源唯一性、工作区/候选复合归属、线性迁移和数据库权限验证通过；主会话将既有数据库验证入口改为 `load_business_metadata()`，避免遗漏新增表。当前仅支持新隔离库，旧版本识别继续拒绝，未建立旧库升级器。
- Git 安全文件视图已交付；工程授权代理交付三项显式动作，并固定原 owner/角色/委托动作语义；Hub 代理交付首次工程 InputSet 绑定，内部方法复用调用方 UoW，不生成候选、人测或验收事实。
- OCI 内容层完成单架构归档核验、内容寻址、原子只读保存及同一已核验 fd 的读取；它不管理 BuildRun，不将内容校验写成实际镜像启动。Runner 最终能力报告和八引用 InputSet 已原字节归档到 `docs/acceptance/p1/`。
- 开发源码版本更新为 `0.2.0`，工作流应用独立更新为 `cloudhelm-hub/0.2.0`；业务迁移为 `0002_p1_2`，SDK 仍为 `3.2.0`。同步根锁文件和当前 OpenAPI 增量，未创建 tag 或 Release。
- 固定参照导入已交付：从原固定 commit 的子树生成新的受管 bare 初始提交，仅包含 32 个源码文件；原历史、remote、hooks 和独立需求/验收资产不进入新仓库。来源导入意图、当前权限 resolver 和查询已持久化，尚未开放物理 worker 入口或声明已经入队。
- 固定 Python 基础镜像已通过断网 rootless BuildKit 的实际版本命令、OCI 导出及可信内容存储核对；报告原字节归档为 离线镜像开发证据。显式执行 tmpfs 合计 1,108,344,832 字节，组内内存峰值 902,615,040 字节；停止后进程/cgroup/容器均确认退出，保留内容另记 136,325,763 字节，不声称宿主归档已获物理磁盘配额。
- 已验证的工程基础以 `90d35d1` 提交并成功推送 `origin/dev`；这是 P1.2 中间小步，完整退出条件仍未满足。

### 进行中

- 按用户最新要求，允许最多六个同时执行的子代理，且每个新切片使用新代理；已开始的 Git 受控文件操作和 Hub 来源回执先交回，Python 离线依赖由新代理执行。真实重执行仍串行准入。本任务继续按显式要求使用 `gpt-6.1-sol / max`；候选、npm、环境/缓存和完整构建按新细分依次推进。
- 必要接缝调整仍以真实身份、统一事务、Task 当前控制、稳定操作和真实物理事实为边界；不改变 P1.1 既有授权列表或补写验收结论。

### 阻塞与风险

- Runner 首轮十项固定离线能力探针已通过，真实应用构建所需更大限额、依赖获取和最终制品仍待证据；这些前置不成立时拒绝对应执行。完整 P1.3 资源协议与 P1.4 部署未开放。
- 实际投入与剩余工作量待估；已有草稿尚未完成集成，不属于已验证交付。

### 下一步

- 完成受控单文件操作、真实来源回执登记与 Python 离线安装；随后接候选、npm 与实际环境。业务执行入口开放前补齐真实存储准入及 DBOS 原子交接，最终形成 P1.2 新 InputSet 与完整集成证据。

### 主要文件或模块

- `modules/workspaces/`、`modules/projects/source_tables.py`、`database/`、`services/dev-runner/`、`packages/contracts/p1/`、`scripts/p1/`；文件分工按实施说明执行。

### 验证

- `2026-10-15T08:05:07.675355+00:00`～`2026-10-15T08:05:17.107811+00:00` 在 WSL 运行 `uv run --locked --offline --no-sync python -B -m scripts.p1.check_workspace_records`：元数据/迁移一致、5 个契约拒绝、8 个数据库约束拒绝、74 项权限核对通过；旧基线标识拒绝且不被改写，夹具已清理。该结果为 development_worktree，未验证应用流程、旧库升级或完整 P1.2。
- Git 方法于 `2026-10-15T08:07:20.332638Z`～`2026-10-15T08:07:21.229917Z` 完成 SHA-1/SHA-256 双格式 59 条定向检查；最终 Runner 方法于 `2026-10-15T08:07:57.448737Z`～`2026-10-15T08:08:02.279580Z` 十项通过，随后严格回读和六项拒绝检查通过，所属容器余量为零。报告 SHA-256 为 `9c7a832e8af25887780471455d0288f4bdb4ee18856f2d4d49eb3251f144fa14`，只适用固定离线 tmpfs 探针。
- 工程授权方法于 `2026-10-15T08:10:06.269488+00:00`～`2026-10-15T08:10:15.255658+00:00` 通过九项真实数据库检查，夹具已清理。首次输入绑定方法最终于 `2026-10-15T08:17:37.226570+00:00`～`2026-10-15T08:17:47.579824+00:00` 通过九组检查；首轮仅检查方法误传既有请求字段而失败，修正方法后通过。该绑定证据使用 `protocol_validation` 测试资料，尚未证明真实源码链。
- OCI 内容方法最终于 `2026-10-15T08:17:32.658787+00:00`～`2026-10-15T08:17:32.745116+00:00` 通过普通/gzip 正向及 25 项内容拒绝、9 项存储拒绝；首轮一个合成篡改用例预期不准确，修正用例后通过。尚未验证真实构建产物或 Docker load。
- 主会话核对当前锁文件（49 个包）及 OpenAPI 快照一致性（13 路径、15 操作、33 schema）通过；没有运行无关全量测试。上述结果仍为开发字节证据，最终固定候选另行绑定验证。
- 固定来源导入于 `2026-10-15T08:30:47.298084Z`～`2026-10-15T08:30:53.469175Z` 通过 16 项检查，新 commit 为 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`，32 文件/139037 字节，清单 SHA-256 为 `31a82fa9e1e04c27a8df2f6a35b04c7a482ab0aecdccee174b958d1d71ea3974`。首次发现无执行能力的 `-diff/-merge` 属性未获允许，明确扩展这两项后相关 Git 59 项检查通过；临时目录清理完成。
- 来源意图方法于 `2026-10-15T08:33:23.586613+00:00`～`2026-10-15T08:33:33.384316+00:00` 一次通过 11 组检查，覆盖版本、当前权限、重投、注销/撤权、唯一预留和事务回滚，夹具已清理。该结果未证明 Git 物理执行、来源回执登记或 worker 调度。
- 离线基础镜像方法最终于 `2026-10-15T08:33:16.446941+00:00`～`2026-10-15T08:33:48.823592+00:00` 全程通过，归档 45,448,192 字节，SHA-256 为 `2abb95b1030f66fabf1b9494706a479c8591503e37478ea380ad58db92939267`。当前 Docker 的 `cp` 不能采集 tmpfs 输出，改为有 `RLIMIT_FSIZE` 的固定二进制流采集并双端核对摘要；两个失败调试目录的重复 layout 共 90,858,758 字节定向清理，失败报告/输入保留。尚未执行项目依赖安装、缓存、实际应用构建或 Docker load。
- 主会话完成当前改动的 UTF-8（66 个文本）、Python AST（49 文件）、JSON（4 文件）、本地文档链接（88 个）及差异格式核对。CI 只新增已交付的 Git 文件视图和合成 OCI 内容窄检查，规范与协作说明同步其覆盖范围；真实数据库、Runner 和应用构建继续单独取证。

## 2026-10-15 · P1.2 Git、工作区与受限构建（进行中）

### 已完成

- 核对入口 `dev / f2849b7ac7aa84f613f02d1ad790b3585c2c4920` 及干净工作树；`git fetch origin dev` 后本地与远端一致。读取当前规范、P1.2 计划/进度、总体设计、D03 相关边界、P0 参照适用决定及 P1.1 基础，不复用旧同名仓库的实现状态。
- 用户明确要求完成 P1.2，子代理指定 `gpt-6-astra / max`；先将两项工作细分为接口、Git、Hub 记录、沙箱、候选、缓存、构建和集成验证小步，代理负责文件互不重叠。
- 于 `2026-10-15T02:46:50Z` 核对本机 WSL `Ubuntu-24.04`、内核 `6.18.33.2-microsoft-standard-WSL2`、仓库 `/mnt/e/Project/CloudHelm`、`uv 0.11.29`、Git `2.43.0`、Docker server `29.1.3`、cgroup v2/overlayfs；当前没有运行名称匹配 cloudhelm 的容器。本轮没有读取或输出配置密钥。
- 三个代理完成 01a，只读识别工程动作未开放、真实 Task 输入缺初次绑定、worker 白名单待扩展和旧库无升级器四处接缝；主会话在 [P1.2 实施说明](docs/implementation/p1-2-engineering.md) 固定领域所有权、文件归属及分步接口。BuildRun 仍归 delivery，制品存储不复制业务状态，物理候选不伪装成最终集成/完成证据。
- 主会话新增 `scripts/p1/engineering_manifest.py`，分别提供未提交开发字节指纹和已提交候选的冻结/验证，固定范围包含 Runner、Git/Hub、锁定参照与独立验收方法；清单不含私有运行数据，当前尚未生成最终 InputSet。

### 进行中

- 接续三个首个实现小步：Git 安全文件视图、Hub 来源/工作区结构和 Runner 固定能力探针。现有身份/Task/worker 接缝后续分别调整，原因是新工程动作与真实输入/域内推进需要当前授权和统一事务；预期保留 P1.1 外部控制语义及旧授权动作列表，不自动扩权。

### 阻塞与风险

- 当前待核实 rootless BuildKit 在实际 WSL Docker 环境的内核、cgroup、存储及网络支持；未取得证据前不承诺可用，不使用宿主 socket 或特权旁路替代沙箱边界。
- 构建代理 01a 因 gpt-6-astra token rate limit 非正常终止一次，已按同模型/max 接续并交付只读报告；没有改模型或代写其工作。当前未装 rootless 工具链，本机 /mnt/e 是 9p，运行数据将使用 Linux 原生私有目录；现有 ext4 没有已证实的硬配额，先核验有界 tmpfs 范围。
- 完整共享宿主资源协议、s2413 安装/部署、P1.3～P1.5 和 P2 正式产品验收不属于本轮授权；P1.2 的运行入口必须有实际受控开发限额，缺少前置时明确拒绝。实际人日与新增工作量待估。

### 下一步

- 完成三个首个实现小步的窄范围退出检查；随后单独接工程动作/真实输入、候选冻结和依赖获取，不把这些合并成过大的代理任务。

### 主要文件或模块

- 主会话负责计划、进度、`docs/implementation/p1-2-engineering.md` 和 `scripts/p1/engineering_manifest.py`；代理源码落点及负责范围见实施说明第 2 节。

### 验证

- 已执行 Git 状态及 WSL 工具链只读核验；三份本轮文档的 UTF-8/47 个本地链接、输入方法 AST 和开发字节指纹检查通过，工作树指定范围差异格式通过。业务、数据库、沙箱与构建验证未执行，原因是本轮实现和输入尚未建立；未运行无关测试。

## 2026-10-15 · P1.1 身份、命令与 Task 基础（实现与 WSL 开发验证已完成）

### 已完成

- 核对当前 `dev / 8c81ea7` 与干净工作树；`git fetch origin dev` 后本地与远端一致。读取当前计划、进度、D01/D02/D05/D06、P0 身份/Task/迁移决定和 SDK 接缝，未套用旧同名仓库实现。
- 用户明确授权完成 P1.1，子代理采用 `gpt-6-astra / max`；主会话先形成计划修订 11，三个方向先核对共享接口，再以小任务接续实现，避免重叠文件。
- 实际确认 WSL `Ubuntu-24.04`、内核 `6.18.33.2-microsoft-standard-WSL2`、仓库 `/mnt/e/Project/CloudHelm`、`uv 0.11.29` 与 Docker server `29.1.3` 可用；当前未运行本项目 P0 数据库容器。
- 三个指定模型代理完成 01a 的接口核对，主会话在 [P1.1 实施说明](docs/implementation/p1-1-foundation.md) 固定同库事务、去重/完成顺序、受控身份引导、锁序、已接受命令的授权延续及初始连接预算。数据库代理已核验已安装 DBOS 3.2.0 的公开迁移/事务入队/启动接口，SDK 锁超时和额外监听连接限制单独处理。
- 共享基础首个小步交付 11 个文件：唯一 metadata/UoW、命令及审计引用、受保护配置与分离连接池、事件/Outbox、workflow 绑定及公开同事务入队。数据库代理在 WSL 完成 11 文件 UTF-8/AST、导入/配置脱敏/池分离/有界结果/拒绝未知 workflow 和 PostgreSQL DDL 编译检查；未连接数据库，该结果不表示原子性运行证据。
- 身份核心首个小步交付 11 个源文件和 7 张表，包含真实 DeviceSession 认证、当前角色/委托、原命令与审计恢复、锁序及有界项目查询。WSL 在 `2026-10-14T18:48:52.972250+00:00` 完成 10 模块导入、7 表 DDL 编译及 13 项纯拒绝；`2026-10-14T18:54:41.576228+00:00` 对最终 Task 外键和分页/资源绑定补充 6 项纯拒绝核验。尚未连接数据库，不将这些结果计为真实授权/撤销运行证据。
- 身份维护 CLI 与既有项目管理命令已交付；WSL 在 `2026-10-14T19:13:38.707127+00:00` 完成新增 10 模块导入和 15 项纯边界，在 `2026-10-14T19:16:22.787849+00:00` 核对 4 类 CLI 参数错误在读取配置前安全拒绝。尚未实际签发会话或运行 HTTP。
- 数据库代理在 `2026-10-14T19:19:19.234743+00:00～19:19:28.069339+00:00` 完成新 P1 隔离数据库窄验证：24 表、业务 head `0001_p1_1`、SDK `3.2.0`、工作流应用 `0.1.0`；重复初始化、维护锁拒绝和 UoW 回滚通过，API/worker 运行角色各 11 项越权写入以 PostgreSQL `42501` 拒绝。公开 DBOS 查询仅检查空列表，不读取 inputs/outputs，精确系统 schema 版本仍为 null。fixture `cloudhelm-p1-1952d93c5838` 的 55433 端口、唯一 Compose 项目和私有目录已清理。
- 该数据库验证前的三次启动尝试均在容器启动前因 `local` 日志驱动的 `max-file=1` 与默认压缩冲突而拒绝；配置改为 `max-file=2` 后才进入上述成功窗口。没有修改旧数据库、P0 或 s2413；不把失败尝试记为初始化成功。
- worker 运行基础与根依赖已交付：源码项目 `cloudhelm-hub/0.1.0`，新增参照已锁的 `uvicorn==0.54.0`，原 SDK 版本不变。WSL 完成离线 lock/sync/lock check、入口帮助与真实双进程锁核验；第二进程拒绝，首进程实际退出后可再取得锁，测试锁已清理。尚未运行真实业务 workflow 消费。
- API 自有入口与 HTTP 快照已交付；`2026-10-14T19:42:55.701148+00:00` 的静态/HTTP 边界核验覆盖无配置/连接/DBOSClient 的 factory、13 路径/15 操作/33 schema 及 15 项原始 JSON/安全错误拒绝。此时 TaskApplication 尚在接续实现，未把无 lifespan 的边界检查当作实际服务/数据库通过；最终快照以集成版本为准。
- Task 03a/03b 源码已交付：12 张领域/消费事实表、受控字节/摘要登记、完整事实合取、创建/启动/完成/取消/核对/查询、输入失效与原意图关联、两个业务 workflow/step 和持久内部 invocation 去重。WSL 的导入、无 I/O 构造/注册及纯条件检查通过；运行层面已在上述身份组使用真实 Task 创建，其余完成/并发/worker 消费等待本组方法。
- 主会话新增固定输入、HTTP 快照与分组集成验证入口，维护开发/契约说明；AGENTS.md 和 GitHub 协作说明同步真实 Hub 源码/版本与 CI 覆盖。CI 仍只承担已列结构/源码/契约/参照构建检查，实际 P1 数据库/流程证据单独记录。
- 两个指定模型代理完成小范围只读交叉审查：身份/项目/API 的当前权、重投和秘密边界，以及共享事务、worker 版本/进程锁/连接预算均未发现具体阻断；没有代替实际运行验证或扩大到完整安全验收。
- 主会话于 `2026-10-14T20:29:20.704567+00:00～20:30:18.682270+00:00` 执行 `scripts.p1.check_foundation --development --group runtime`，7 项运行入口检查通过：双 API 存活且没有 worker 连接/版本写入、单 worker/重复实例拒绝/SIGTERM 后实际重启、连接预算采样、恢复与版本门禁及基线恢复。开发运行结果 明确 `complete_scope=false`、未冻结工作树；不是最终候选全组结论。fixture `cloudhelm-p1-85f2161c6b06` 已清理。
- 主会话于 `2026-10-14T20:33:49.644281+00:00～20:34:53.022186+00:00` 执行 `scripts.p1.check_foundation --development --group identity`，18 项真实维护/身份/HTTP 检查通过，使用真正 developer Task 创建命令验证当前权先于原结果、角色/用户撤销与原主体恢复；未伪造成功命令。开发身份结果 同样是未冻结工作树的部分覆盖，fixture `cloudhelm-p1-4ba64c2acbc3` 已清理。
- 主会话于 `2026-10-14T21:13:22.104213+00:00～21:14:00.545837+00:00` 执行 `scripts.p1.check_foundation --development --group tasks`，32 项 Task 检查通过：五处真实写入/公开 SDK 后故障整体回滚、完成来源/固定报告、七场双控制池竞争、unknown/合成封闭、真实 initial/control 消费及业务 step 重投。没有伪造成功命令、HTTP 或 worker；合成事实仅证明控制协议。开发 Task 结果 的 fixture `cloudhelm-p1-45f4ed06f6bd` 已清理，尚不替代最终固定候选全组结果。
- 主会话核对 99 个本轮工程文件，其中 94 个 Python 语法及 1 个 JSON 通过；工作树差异格式通过。再次 fetch 后 `dev` 与 `origin/dev` 仍同为入口 `8c81ea74686a738b0ba1ec5ca26352304ff88d36`，GitHub 仍为公开 `ChaceQC/CloudHelm`、默认分支 main。
- 暂存审查限定本任务 113 个文件，UTF-8、入库范围和凭据形态检查通过；清除首迁移末尾一个多余空行后，暂存差异检查通过。该格式修正不改变迁移语句或运行行为。
- 实现与方法提交 `43a04f7abe36faf49233ccc4267b657ff7ba99a0` 已正常推送 origin/dev；对应[仓库验证 / check](https://github.com/ChaceQC/CloudHelm/actions/runs/38640037561) 为 completed/success，全部工作流步骤成功。该 CI 只覆盖既定结构/源码/契约/参照构建范围。
- P1.1 InputSet r1 于 `2026-10-14T21:25:46+00:00` 固定上述源码的 125 个公开输入，清单 SHA-256 为 `ab48769593b9ccf86d2371e14c93af10a10e53723c9670eadab4c658fbbab691`。没有改写旧 P0 InputSet。
- 最终四组结果 于 `2026-10-14T21:27:40.091129+00:00～21:30:19.409940+00:00` 完成：database 4、identity 18、tasks 32、runtime 7，共 61 个有限检查结果键全部 true；`complete_scope=true`，运行前后 125 个输入与源码/清单匹配，`cleanup=complete`。这些键包含组合断言，不当作独立用户验收场景数或覆盖率。
- [P1.1 记录](docs/acceptance/p1/p1-1.md) 已逐项映射 P1.1-01～03 的实现、契约、使用说明和固定候选证据；计划修订 12、支持矩阵 r4 已同步。本轮工作包无未完成实现或开发验证项，下一待启动为 P1.2-01；实际人日和剩余总量待估，不按代理墙钟折算。

### 进行中

- 无 P1.1 实现或运行验证任务。本条、最终 InputSet/结果和收尾文档作为源码之后的独立证据提交，不预写该文档提交自身的哈希或未来 CI 结果。

### 阻塞与风险

- 本轮 P1.1 退出阻塞：无。完成/封闭正向域事实是受控合成输入，实际 SQL/HTTP/worker 和控制协议通过不代表真实工程开发、执行器物理停止或人类验收；支持范围以 P1.1 记录为准。
- 数据库代理接续 worker 小步时曾因模型服务 `400 / invalid_encrypted_content` 非正常终止；已按原 `gpt-6-astra / max` 恢复并完成该小步，未切换模型或由主会话代写其负责实现。
- 本轮范围不包括 s2413 安装/部署/资源分配、收费模型调用、P1.2～P1.5 或人类验收；WSL 结果只覆盖本轮开发方法与固定环境。

### 下一步

- 下一待启动为 P1.2-01：接入唯一权威 Git 来源与受限独立工作区；P1.3 资源/执行器按依赖另行安排。当前任务没有自动启动下一工作包。

### 主要文件或模块

- 实际新增 `database/`、`modules/identity/`、`modules/projects/`、`modules/collaboration/`、`modules/workflow/`、`modules/sync/`、Hub API/worker、P1 契约、`infra/p1/`、`scripts/p1/` 及实施/使用/验收记录；同步根依赖、CI、AGENTS、README、计划、进度与支持矩阵。
- 规模口径排除生成 OpenAPI、迁移与文档；普通业务/服务模块按职责拆分，集中契约字段与顺序验证资产按自然结构维护。`check_identity.py` 的 332 行用于同一受控身份场景的连续安排，作为验证资产单列，不机械搬迁已验证的断言。

### 验证

- 已执行分组开发核验及固定候选完整四组，最终 61 项结果全部通过；实际命令为 `uv run --locked --offline --no-sync python -B -m scripts.p1.check_foundation --input-set docs/acceptance/p1/input-set-p1-1-r1.json`。同一新夹具依次覆盖四组，输入前后匹配；通过后不重复运行未变化的数据库或业务方法。
- 主会话的 WSL 文档检查覆盖 10 份 UTF-8 文档与 70 个本地链接，均通过；当前差异格式检查通过。没有收费模型、s2413 操作、独立部署或原生/人工验收，未显形读取或输出配置密钥。
- 最终 fixture `cloudhelm-p1-069c083c4ec5` 的 API/worker 实际退出、安装锁、数据库/网络和私有运行目录按本项目定向清理。未构建新的 Hub 镜像，没有因此替代旧参照/P0 镜像；保留本版复现所需的固定 PostgreSQL 基础镜像。
- 最终写回后只做文档/证据核对：4 份文档的 63 个本地链接、InputSet/结果 JSON 关联、61 个 true 结果及 125 个当前源码摘要均通过，差异格式通过；没有再次运行已通过的数据库或业务场景。

## 2026-10-15 · 接续 P0 同机收尾（已完成）

### 已完成

- 读取用户引用的聊天“根据文档，补全P0剩余部分，subagent使用 6 astra max”，确认上次因服务端 token rate limit 中断；沿用用户“暂时都使用 s2413”的选择，不重复要求另配机器。
- 当前入口为 `dev / 6b2f308`；保留并审查接续上次尚未提交的 `scripts/p0/topology_snapshot.py`。远端与基线检查已按下项核对，本轮验证另行记录。
- 按计划修订 9 的 G01a、G01b、G02a、G03a、G03b 接续。子代理继续使用用户指定的 `gpt-6-astra / max`；主会话负责计划、进度、最终证据与开发分支交付。
- `git fetch origin dev` 后确认双方均为 `6b2f308da162599729f16f7722e2862f630b24ec`，其[仓库验证 / check](https://github.com/ChaceQC/CloudHelm/actions/runs/38568709752) 为 completed/success；该结论仅适用于入口提交。
- G01a [采集器和实际快照](docs/acceptance/p0/topology-s2413-r2.md) 已交付。最终窗口为 `2026-10-14T17:18:20.824859Z～17:18:26.374945Z`，8 项定向安全核验通过。s2413 为 6 CPU、约 15.51 GiB RAM、179 个容器（17 个运行）；四个候选目录均不存在，项目预算和未知占用上界仍未知。保留私有原始白名单 JSON，未加入公开输入。
- G01b [受控环境决定](docs/decisions/p0/s2413-development-envelope.md) 已交付：固定大小预分配 ext4、独立组后端/全部写入者、单宿主硬限与零新准入、三身份 mTLS、内网 DNS/独立预览、首次制品/数据库/许可前置均有明确方案；没有配置生效或产品验收结论。
- G02a [适用性方法及决定](docs/decisions/p0/reference-applicability.md) 已交付。`2026-10-14T17:16:42Z～17:16:45Z` 的 WSL 开发核验确认 36 个参照文件及 14 个历史来源文件；52 个映射字段分为 15 个复用、36 个受控编译和 1 个拒绝。旧解析器实际拒绝原文件的 `services.postgres.mem_limit`；保留资源、认证、网络、tmpfs 和迁移前置，产品部署仍不支持。
- 主会话核对两个方法和私有快照的当前 SHA-256 与报告相符，同步拓扑索引、支持矩阵 r3、参照规格 r2 和只读使用说明；新增 `closure_manifest.py`，准备独立收尾清单及历史来源核对，不修改旧 InputSet。
- G03a [最终覆盖复核](docs/acceptance/p0/remaining-scope-review-r1.md) 已完成：15 个工作包与 5 条出口均接入 G01/G02，未发现剩余 P0 准备方案缺口或新增权威冲突。该审查不代填最终来源绑定、CI 或统一裁决。
- 源码与决定提交 `2a371501cf93b7ef7547bbd0581830719fa97138` 已正常推送 origin/dev；其[仓库验证 / check](https://github.com/ChaceQC/CloudHelm/actions/runs/38611170547) 为 completed/success。该 CI 覆盖既有结构/UTF-8/锁/语法/契约/OpenAPI/前端构建，不代替环境/部署或人工验收。
- 收尾 InputSet 于 `2026-10-14T17:59:17+00:00` 固定该源码的 75 个公开输入；最终结果 于 `2026-10-14T18:00:44+00:00` 完成来源绑定。当前字节均匹配，四份历史清单的 20/25/36/62 条记录与各自源码一致；原 r1 的 17 条摘要因未记录 source_commit 保留该限制，不补造来源。
- 冻结后 `2026-10-14T18:00:39Z～18:00:42Z` 的参照核验仍为 36 个固定文件、14 文件历史来源和 52 个映射字段，原解析器实际拒绝 mem_limit，产品部署支持仍为 false。采集器、私有白名单 JSON、G01b 决定和独立审查的摘要与记录一致；没有重采拓扑或重跑历史接缝。
- [出口评审 r2](docs/acceptance/p0/exit-review.md) 完成 5 条当前准备出口裁决，P0 当前范围无剩余工作包。计划修订 10 指向下一待启动的 P1.1-01；累计实际人日及后续产品实施/取证量仍待估，不将代理墙钟或 P0 方案决定当作已完成的产品工作。

### 进行中

- 无 P0 准备开发或验证任务；P1 尚未启动。本记录与 InputSet/结果作为独立证据提交，沿用正常 dev 交付和既有 CI，不预写自身提交哈希或检查结果。

### 阻塞与风险

- 本轮 P0 准备工作无剩余阻塞。G03a 最终更新曾因指定模型服务端 token rate limit 中断，已由原 `gpt-6-astra / max` 代理恢复完成；未切换模型或由主会话代填审查。
- 旧 InputSet、供应商批次和 unknown 账本保留。只读事实、实施决定和产品生效分开记录；同机结果不能替代 P1.4 独立目标、物理配额、许可时间、预览或原生验收。

### 下一步

- 下一实施任务为 P1.1-01：在明确任务范围内细分真实 Hub API/单 worker、业务 schema/系统迁移、项目身份/权限和查询入口。当前控制方案不授予安装/部署或预算；实际资源、许可、数据库初始化与独立目标按所属门禁取证。

### 主要文件或模块

- `scripts/p0/topology_snapshot.py`、`reference_applicability.py`、`closure_manifest.py`；G01/G02 决定与验收记录、拓扑、支持矩阵、参照规格、P0 使用说明；本轮 InputSet/最终结果、出口评审、PROJECT_PLAN.md 与本进度。

### 验证

- 开发方法核验由各报告记录：采集器 8 项安全边界及两端真实快照；参照源码/历史 blob/字段分类及旧解析器实际拒绝。三个子代理交付均使用 `gpt-6-astra / max`，文档完成 UTF-8/本地链接/差异检查。
- 主会话在 WSL 用 `python3 -B -` 对本次 3 个方法及自己维护的文档检查：12 个 UTF-8 文件、3 个 AST、119 个本地链接通过，无行尾空格；`git diff --check` 通过。该步骤不运行模型、数据库、容器或旧接缝。
- 最终命令在 WSL 通过已锁定环境运行：`uv run --locked --offline --no-sync python -B -m scripts.p0.closure_manifest --verify docs/acceptance/p0/input-set-closure-r1.json`，以及同环境的 `scripts.p0.reference_applicability --historical-repository '/mnt/d/graduation project'`；另外以只读 SHA-256 核对记录的拓扑/审查证据及 Git 忽略状态。实际结果见上述 JSON，不把数据摘要核对写成重跑所有历史测试。
- 证据与出口写回后，WSL 窄检查确认 4 份最终文档的 85 个本地链接、2 份 JSON、结果/输入关联均有效，75 个冻结文件保持原摘要；差异格式检查通过。只复核本次写回，不再执行已通过的方法。
- 本地未重跑旧收费批次、数据库/容器接缝、前端构建或无关全量测试；CI 按既有必需工作流核对源码。s2413 未安装、部署、分配预算、变更配额/网络或清理镜像；WSL 没有构建新镜像，既有镜像不因本轮只读方法而视为已替代。没有 main 合并、tag 或 Release。

## 2026-10-14 · P0 剩余工作与同机开发组合收尾（进行中）

### 已完成

- 入口核对为干净的 `dev / 735ce66c79c25b8108d5ba3d4d4f7e1b5902b973`，逐项读取当前计划、P0.3 出口、六卡汇总和参照拓扑；未采用历史同名仓库的实现状态。
- 用户授权根据文档补全 P0，并指定子代理 `gpt-6-astra / max`；对独立目标的补充答复为“暂时都使用 s2413”。已先同步计划修订 9、D06 v4.7.1、索引 v4.7.2 及规范中的版本索引。P1 独立交付验收要求保留，本轮按一个共享宿主冻结开发组合。
- 收尾拆分为 G01a 环境只读快照、G01b 受控环境决定、G02a 首链字段/制品/计划适用性、G03a 独立出口覆盖复核和 G03b 主会话集成；负责文件与依赖见计划。
- `git fetch origin dev` 后确认本地与远端同为入口提交；入口提交的[仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38561710325) 为 completed/success。该历史检查只覆盖原候选。

### 进行中

- 按上述小任务补齐环境事实、具体控制方案及接缝适用性；不提前填写 P0 完成或产品可用。
- 指定模型的首次三个子任务遇到服务端 token rate limit，保留 `gpt-6-astra / max` 错峰接续；环境和参照代理已重新运行，出口审查随后接续。

### 阻塞与风险

- 暂无已确认的本轮实施阻塞；s2413 的具体路径/配额/已有占用/网络以本轮实际观测为准。正式独立目标按用户临时安排留在 P1.4 前置，不能用同机或 WSL 结果代替。
- 既有模型 unknown 账本、历史 InputSet 和旧 SDK 结果保留；新文档/方法产生新证据，不重跑收费批次。真实产品服务、配额生效、可信时间、预览与原生验收仍按所属阶段门禁执行。

### 下一步

- 完成三项并行小任务；由环境代理接续 G01b，然后依据最终集成版本进行窄验证、冻结公开输入并更新出口裁决。

### 主要文件或模块

- `PROJECT_PLAN.md`、本进度、D06/设计索引、`AGENTS.md`；后续产物路径见计划 G01～G03。

### 验证

- 已进行 Git 状态与公开文档只读核对，本轮六份范围/版本/计划文档的 `git diff --check` 通过；环境/接缝验证未执行，等待相应方法产出。文档变更不运行无关业务测试。没有远端系统修改、产品部署、P1 实施或人工验收结论。

## 2026-10-14 · P0.3 关键契约与出口评审（已交付；P0 统一出口未放行）

### 已完成

- 核对当前分支 `dev`、基线 `11aaca08b95a7cc3c70cb3dd020f94836383bfe0`；接续工作区已有的计划修订 7、进度草稿与 `decision_common.py`，不覆盖这些未提交改动。按当前仓库设计、计划和 A02/参照证据确定范围，不套用历史同名项目的实现状态。
- 计划修订 7 开放 P0.3-01～04，先拆为身份权限、迁移、资源、Task 控制、时间许可和预览六项不重叠任务；本轮子代理按用户指定使用 `gpt-6-astra / max`。
- `2026-10-14T10:56:23Z` 再次核对 WSL Ubuntu-24.04、内核 `6.18.33.2-microsoft-standard-WSL2`、仓库映射 `/mnt/e/Project/CloudHelm` 与 `uv 0.11.29` 可用。未读取或输出任何配置密钥。
- 第一批身份权限、资源占账、许可时间已由 `gpt-6-astra / max` 小任务交付。身份包括 20 项动作与当前授权先于去重；资源包括独立调整/未知占账和分维释放；许可采用 Hub 单调授权时间、固定旧 grant/首次接受窗口及失信封闭。主会话完成统一工程引用、Runtime/恢复续接、Release/环境和应急禁用契约；身份子代理已按统一 EngineeringRef 做一次集成对齐。
- 第一批提交 `e493db2a40e3f5833ecd0a4350d965484af0d6af` 已正常推送 dev，[仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38556156274) completed/success。它只对应该提交和当时 CI 覆盖范围；后续集成输入另行固定。
- 用户补充 Hub 与开发 Runner 也使用 `s2413`。已在拓扑/参照规格/支持矩阵明确记录同机组合与单宿主计量，现有交付候选不再被当作相对 Hub 的独立机器；另台正式交付目标与真实配额/网络/注册证据仍待后续安排。未执行 s2413 安装、部署或配置变更。
- 第二批迁移查询、Task 完成取消、预览访问已分别交付；主会话核对跨域字段，补上计划/配置修订/许可起始状态的一致性检查，导出包含 76 个定义的 JSON Schema。已准备只读 InputSet 冻结与统一窄检查入口，并将该入口接入既有“仓库验证 / check”；工作流范围说明同步更新，业务/原生/部署验收范围不扩大。
- 最终源码 `c8b5dfbc4aa554b943934548f192603739984636` 已正常推送 dev，其 [仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38558633071) completed/success。本轮 InputSet 于 `2026-10-14T11:44:39+00:00` 固定 62 个公开输入，再于 `2026-10-14T11:45:50+00:00` 取得 最终结果：7 个模块、83 项固定检查全部通过，源码/清单/当前字节一致。
- [统一出口评审](docs/acceptance/p0/exit-review.md) 已逐项覆盖 P0.3、三组接缝/六卡、计划出口和 R21～R27，并记录第一次重估。P0.3 本轮决定/契约工作无剩余；人工人日未统计，可核验环境/验证窗口为 `2026-10-14T10:56:23Z～11:45:50Z`，不将代理墙钟折算人日。原 P0 5～8 人日的直接复用/现成资产/拓扑前提不全部成立，新总量及统一出口剩余保持待估。

### 进行中

- 无 P0.3 实现或验证工作进行中。六个指定模型的小任务和主会话集成已交付，输入/结果与本条记录一并归档到 dev；后续阶段没有自动启动。

### 阻塞与风险

- 本轮 P0.3 决定/契约范围无阻塞。统一出口已评审为未放行：Hub/Runner 的机器选择明确为 s2413，但受控路径与硬配额、安装注册/身份通道、网络/DNS/TLS、首链接缝适用性和另一台独立交付目标仍有缺项；可信时间/原生等实际证据依后续所属入口取证。责任及复核点见 P0-G01/G02 与出口表，不能由契约校验替代。
- 原生 Desktop、预览六组隔离、真实独立目标部署和人类验收没有本轮证据；旧模型 unknown 记录继续保留，不重跑历史收费批次。

### 下一步

- 按后续任务授权补充 P0-G01 的 s2413 受控资源/身份/网络及独立目标输入，并完成 P0-G02 的首链适用性复核，再更新统一出口。保留当前已选拓扑，不重复询问已确认的 Hub/Runner 机器选择。

### 主要文件或模块

- PROJECT_PLAN.md、PROJECT_PROGRESS.md、packages/contracts/p0/、docs/decisions/p0/、docs/acceptance/p0/exit-review.md、支持矩阵及接缝使用说明。

### 验证

- 开发检查均在上述 WSL 的锁定离线 Python 环境：`check_decision_core` 16 项通过；identity 初次 7 组通过，统一工程引用后于 `2026-10-14T11:15:15Z` 重查 8 组通过；permits 于 `11:11:06Z～11:11:15Z` 检查 7 组通过；resources 于 `11:11:38Z～11:11:44Z` 检查 16 项通过（日期均为 2026-10-14）。命令为 `uv run --locked --offline python` 配合对应脚本/模块，均退出 0。
- 以上是各自开发候选的类型、合成输入和纯函数检查，当时尚未固定最终集成 InputSet；后续以本节末的统一检查取得最终证据。未执行模型、数据库/容器、真实远端、浏览器或原生验收。
- 第二批开发检查：migrations 8 组、task 18 项、preview 9 组均以相同 WSL 锁定离线入口退出 0；迁移复核时间为 `2026-10-14T11:25:39Z`，预览最终复核为 `2026-10-14T11:34:26Z`。Task 在收紧未知 usage 的投影后仅重跑本模块；主会话在补充跨契约绑定后重跑 core，17 项全部通过。尚不把这些独立结果记为最终输入的通过。
- 固定前预检：62 个明确公开输入均为 UTF-8，21 个 Python 文件 AST、76 个 schema 定义与 7 个检查入口导入一致；18 份本轮 Markdown 的 168 个本地链接已核对，仅新 InputSet/最终结果两个文件按顺序待创建。未运行无关全量测试。Task 契约 370 行中前约 235 行为集中声明/关联校验，裁决函数均小于 60 行，按单一领域保留同文件；生成 schema 不计入普通源码规模。
- 最终命令为 WSL `PYTHONUTF8=1 uv run --locked --offline python -m scripts.p0.check_decisions --input-set docs/acceptance/p0/input-set-decisions-r1.json`，退出 0。Python 3.12.13、Pydantic 2.14.1、rfc8785 0.1.4；core 17、identity 8、migrations 8、resources 16、task 18、permits 7、preview 9。结构快照 SHA-256 为 `b2edad41ad6e57f22ff429617120803b49ea746ad0105a98f633315e1c6e6532`。范围仅为结构、固定合成输入和纯函数，不作为业务验收数量。
- 四份历史 InputSet 字节与入口基线完全相同，A01/A02/参照的 20/25/36 个输入按原 source_commit 用 `git show` 与 SHA-256 比较全部相符；旧 r1 无 source_commit，17 个摘要仅与本轮起始 `11aaca0` 的文件核对相符。没有重跑旧收费实验，没有操作原 unknown 账本。未构建新镜像，无本轮替代镜像清理；没有启动容器、执行迁移、部署 s2413、原生或人类验收。
- 最终文档收尾检查：19 份本轮 Markdown 的 188 个本地链接全部存在，62 个冻结输入保持原字节，结果记录与源 commit/schema 摘要一致，差异格式检查通过；此次仅核对文档/哈希，没有重复运行 83 项检查。输入、结果、计划修订 8 与出口结论随本条记录正常提交到 dev，文档提交的 CI 由同一工作流继续核对，不预填结论。

## 2026-10-14 · P0.1-A02 三项审查缺口修复（已完成所列范围）

### 已完成

- 核对基线为干净的 `dev / 009863bb268af106c453b0ef6443d8842ecd0923`，确认三项审查与实际代码一致。计划修订 6 明确 P0.1 完整出口未闭合，保留 P0.2 准备/冻结完成状态。
- 实施前记录原因和影响范围：旧恢复只重取完成结果，失败检查点未消费输入，断流通过条件过宽。预期保持当前业务身份、权限/费用不变量和历史证据，仅补齐新方法与组合证据。
- 五项方法已集成。WSL 锁定环境完成 25 个公开输入的 UTF-8/AST 和五个方法模块导入，无数据库或供应商出站；差异格式检查通过。SDK 结构化夹具按锁定版本的 `final_result` 工具输出修正，窄解析核对通过。
- 源码提交 `e7eded85a1ad24fbbcd1abc227cb667f94abda8f` 已推送 dev；新 InputSet 于 `2026-10-14T04:09:51+00:00` 固定 25 个公开输入，再执行对应组合验证。完整结果见 [A02](docs/acceptance/p0/A02.md)。
- 四个 worker SIGKILL/同 executor 恢复场景通过：原 workflow/固定实验 Run 恢复、屏障 attempts=2；允许场景新 HTTP 1 次并取得 200/完整流/usage，取消、撤权、预算不足各 HTTP 0 次。旧 scope 修订不自动升级；合成 unknown 0.100 USD 保留。
- 消费合成 canary/25 MiB 后的异常安全验证、六组 SDK 二次请求门禁、14 个严格断流判定及 r2 真实流全部通过。r2 两场景各准确两请求、一 Operation/一 effect/counter=1；第二响应 200 后指定 ReadError、未完成流、缺失 usage 和 unknown 预留被严格核对。
- 实际新供应商 HTTP 合计 5 条；四条已知计算金额合计 0.0000817 USD，一条 unknown 保留 0.016768 USD，账单均为 null。旧 A01 四个原 ID 与一条 unknown 仍在；夹具和合成预算 hold 不混入供应商统计。
- `2026-10-14T04:18:54.600340+00:00` 只读快照及各方法脱敏 JSON 保留在被忽略的 `.thesis-work/runtime-data/a02-*.json`；原 SQLite journal 未删除。随后定向移除本轮 cloudhelm-p0 PostgreSQL 容器及网络，`2026-10-14T04:24:21Z` 后核对项目容器列表为空；未构建新镜像、未删除其他项目镜像或使用全局 prune。清理不表示 unknown 结算或释放。

### 进行中

- 无。所列实现、定向验证、证据冻结及 dev 交付已完成。五个 `gpt-6-luna / max` 小任务的边界和结果见计划及 A02。

### 阻塞与风险

- 三项修复的有限组合无实施阻塞；本轮 tmpfs 数据库已清理，后续不能凭快照补造在线对象。原本地模型 journal 与 unknown 占账不能删除或伪造为已结算，不重放已执行固定收费批次。
- P0.1 完整退出条件、P0.3 与 P1 尚未放行；独立机器、物理资源、原生 Desktop 和人工验收未执行。

### 下一步

- 下一待开放任务为 P0.3-01～03，消费 A02 新证据和 P0.2 冻结输入，逐项核对 P0.1 全包限制与 P0 统一出口；本轮不进入 P1。

### 主要文件或模块

- PROJECT_PLAN.md、scripts/p0/ 恢复/SDK/检查点/断流方法、integrations/seam_stream.py、对应决定/使用/验收文档。

### 验证

- 方法开发检查：锁定 WSL 环境严格断流的 12 个合成断言检查通过；Agent 默认 structured output 为 tool 模式，固定 function_call 夹具的校验修复/摘要解析核对通过。它们不是供应商或数据库组合通过证据。
- 固定候选后运行 `check_admitted_paths.py`（6/6）、`check_checkpoint.py`（消费后成功/失败安全）、`check_stream_assertions.py`（14/14）、`probe_admitted_recovery.py --live`（4/4，真实 HTTP 1）、`probe_admitted_stream.py --live --live-revision r2`（严格两场景通过，真实 HTTP 4）。命令均在 WSL 锁定环境用 `uv run --locked --offline python`；未重跑参照、生产、原生 Desktop 或无关业务全量测试。
- 最终新 InputSet 25 个文件与源码/当前字节一致；旧 A01 20 个输入与其历史源码 commit 一致（不要求已修改的当前文件匹配旧版本），参照 36 个和旧接缝 17 个当前输入保持原字节；45 个已改文档链接及精确费用汇总核对通过。方法版本/公共 API 修正后才取本轮证据，不追认旧失败路径。
- 源码 e7eded8 和输入/证据提交 `3d58688e4824bd602457d8686dfde1741d983f19` 均已正常推送 origin/dev；交付后工作树干净。源码的 [仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38509954309) completed/success；文档提交触发的检查异步运行，不预填结论。CI 仅覆盖结构、契约、锁和构建，不代替上述运行取证或产品验收。main 未合并，未创建 tag/Release。

## 2026-10-13 · P0.1-A01 与 P0.2 交付（已完成）

### 已完成

- 所选P0.1薄适配及P0.2-01～04的参照、独立方法、九检查点、拓扑与支持矩阵已按实际范围交付，详见下方实施结果、A01报告和参照validation-r1。
- 源码提交为 `6dd8b605a5cc4b7b641cc0f9b4f2633614c6e757`；A01的20个公开输入和参照的36个输入分别冻结到两个新InputSet。冻结工具逐字节比较工作树与该Git提交，既有r1历史输入不改写。
- 四条真实请求账本已导出到被忽略的 `.thesis-work/runtime-data/a01-ledger-snapshot-r1.json`，其中一条仍unknown；原SQLite request/usage journal也保留。临时数据库清理不被写成未知费用结算或释放。
- 2026-10-13T08:23:57Z 前完成本项目隔离P0数据库及参照三容器/网络/合成卷的定向移除；未清理其他项目。三份早期候选镜像ID在操作时已不可用，定向删除返回NoSuchImage，没有实际删除计数；最终backend c5aae384… / frontend 83523611…和digest固定基础镜像保留供当前候选复核，未使用全局prune。

### 进行中

- 无。本轮所选实施、输入冻结、开发分支交付及对应检查已完成。

### 阻塞与风险

- 本轮所选范围无实施阻塞；P0.3尚未开放，P0统一出口及P1仍阻断。实际Hub/Runner分配、s2413路径/配额/网络身份、DNS/TLS和许可误差有明确责任/门禁，见支持矩阵；未执行远端部署、原生Desktop或人类验收。

### 下一步

- 下一待开放任务为P0.3-01～03统一契约与阶段出口，消费已冻结输入和未决项；本轮不擅自跨入P1。

### 主要文件或模块

- PROJECT_PLAN.md；docs/acceptance/p0/A01.md与input-set-a01-r1.json；docs/acceptance/reference/、docs/implementation/reference-chain.md、docs/decisions/p0/topology.md、docs/acceptance/support-matrix.md；源码及方法由InputSet定位。

### 验证

- 定向运行结果：权限/计价/安全检查点/等待事务、真实流与实际Operation续接均通过；最终参照baseline43/43、seed3/3、API重启持久化2/2、停库拒绝2/2。只在代码、方法或环境变化后重取对应证据；原六卡不无故重跑。
- 初步检查通过144个UTF-8公开文本、源码AST/契约导入、OpenAPI一致性、入库排除规则与暂存差异格式；归档无修改。最终InputSet/文档链接及GitHub结论在开发分支交付后补记，不预填。
- 冻结后最终静态检查通过146个UTF-8文本、36个Python源、151个文档链接，两个InputSet的20/36个文件均匹配SHA-256且与源码commit逐字节一致；OpenAPI导出与实际app一致，docs/archive无改动。账本快照、截图、.venv/node_modules及构建输出被忽略。
- 源码6dd8b60与冻结记录a17aa5d已推送origin/dev；a17aa5de88f3808cda64e10a55a113b083fecd71对应[仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38371218951) completed/success，必需job/check为check。本次仅正常dev提交推送，main未合并，未创建tag/Release；该检查范围为结构/UTF-8/忽略、锁/语法/契约/OpenAPI和前端构建，不代替运行/产品/人类验收。本条后续文档提交仍由同一工作流核对，不预填其结论。

## 2026-10-13 · 接续中断任务（进行中）

### 已完成

- 读取引用会话“完成 P0.1 并实施 P0.2”，确认上游 502 中断；当前 dev/HEAD=011eaaf，承接未提交的官方计价、设计澄清与参照需求文件，保留已有修改。
- 复核当前计划开放范围仅为 P0.1-A01 和 P0.2；继承真实自定义模型探测及 s2413 只读拓扑核验授权，凭据不输出。

### 进行中

- 按独立文件分工：当前权限/金额预留、允许内容检查点、便签参照后端、便签参照前端、独立验收资产、s2413 只读拓扑核验。开发子代理使用 gpt-6-luna/max；主会话集成真实供应商流、冻结证据和提交推送。

### 阻塞与风险

- 前次结果尚未集成验证；旧卡、旧输入和前次进度不追认为本轮通过。
- 真实 DNS/TLS、原生 Desktop 及人类结论按实际证据登记；缺少时只阻断对应入口。

### 下一步

- 完成当前门禁与安全引用薄适配，执行有界供应商副作用流和 DBOS 恢复检查；构建参照并核验独立断言，冻结九检查点与支持矩阵。

### 主要文件或模块

- integrations/、scripts/p0/、examples/standalone-project/、docs/acceptance/reference/、docs/implementation/、docs/decisions/p0/。

### 验证

- 本轮运行验证未执行：已完成交接、工作树及输入只读核对，正在实施。本轮不重跑已保持不变的旧实验。

## 2026-10-13 · P0.1-A01 与 P0.2 实施结果（冻结收尾中）

### 已完成

- 承接中断会话留下的官方计价和文档，完成当前 Task/Run/权限/控制/有效输入门禁及逐次模型金额预登记；Gateway 门禁与业务副作用共享同一 PostgreSQL 事务。官方费用与供应商账单独立，未知仍占账。
- 完成引用检查点及公开 DBOS 薄适配；实际秘密 canary 与25MiB对象只在step内存消费，成功/安全失败/重取与保留检查通过。
- 自定义供应商 gpt-6-luna/max 新增4次真实流式请求；两场景均1 Operation/1 effect，重复回调及断流核对不重发。2026-10-13T07:16:39.118684Z～07:18:32.994413Z 的业务请求记录中3条取得完整usage，按官方价计算0.0000599 USD；第四条断流费用unknown、保留0.016768 USD占账，账单null。
- 同事务持久 wait、事件、WorkflowBinding、新Run和DBOS入队，取消/撤权/旧修订/异摘要/入队失败回滚通过；两个真实供应商Operation完成0新增请求的续接。应用层再次核对后newRun=succeeded/continue_required、Session=idle、Task保持active，authority与Run一致。
- 完成React/FastAPI/PostgreSQL/Alembic全栈便签参照、独立需求与HTTP方法、实际OpenAPI、依赖锁及digest固定的构建；正式断言不进入候选构建上下文。历史来源commit/子树重新读取核实。
- 最终参照候选 baseline43/43，seed3/3，API重启后持久化2/2，数据库停止拒绝2/2；线性两迁移单根/head。缺迁移拒绝在r1.0方法下2/2；最终浏览器CRUD、HTTP503错误和表单保留取得观测。
- 定向修复实际发现的Vite公告（6.3.5→6.4.4，audit0项）与数据库/DNS等待过长；旧候选和错误方法顺序轮次保留，不追认为通过。
- s2413只读SSH核验成功，登记独立交付机器候选；WSL/实际机器、设计预算/实测容量、未核验配额/DNS/TLS分别记录。九检查点与支持矩阵已建立。

### 进行中

- 固定源码commit并生成两个新InputSet，收尾仓库检查、只针对本项目的镜像/容器清理及dev提交推送。

### 阻塞与风险

- P0.3仍未实施，P0统一出口与P1不放行。s2413项目路径/配额/网络身份、DNS/TLS、可信时间误差、真实交付、原生Desktop与人类结论待对应门禁；没有本轮独立部署授权。
- 默认未经裁剪的PydanticAI DBOS持久包装已决定不支持，采用公开workflow/step薄适配；不推定跨版本、多worker或容量支持。

### 下一步

- 完成不可变输入与开发分支交付；随后待开放任务为P0.3-01～03的关键契约、可信时间/预览及统一出口评审，不擅自启动P1。

### 主要文件或模块

- integrations/门禁/计价/安全引用/续接/Gateway/stream；scripts/p0/对应方法；examples/standalone-project/；docs/implementation/、docs/acceptance/reference/、docs/decisions/p0/及支持矩阵。
- 代码规模已评估：admission/continuation的长文件主要集中DDL、应用事务SQL、幂等和输入校验；本轮保持单一接缝职责。它们不是产品模块结构，进入P1时按领域所有权拆分，不为行数机械搬迁影响当前取证。普通源码和声明式SQL的口径分开，锁、生成OpenAPI、依赖和构建产物不计普通实现规模。

### 验证

- gpt-6-luna/max小任务代理完成各自窄验证，主会话消费实际Operation集成；完整命令、固定输入、失败及最终结果见A01与reference/validation-r1，不跑未改变的旧卡或无关全量测试。
- 首次live续接断言把包含should_enqueue的原/重投回执整体比较而失败，修正稳定身份比较后通过；后续补齐应用层ack再验证，0额外供应商请求。
- 集成只读复核后定向补齐供应商usage超请求预留上限时的事实保存/闭锁、带证据的迟到unknown核对及完整scope冲突。合成验证通过；没有改写实际第4条unknown或增加收费请求。参照SafeError/OpenAPI同步后重建最终镜像，baseline/seed/持久化/停库拒绝分别43/3/2/2全部通过。
- 最终输入哈希、入库范围、OpenAPI一致性、源码/文档检查与GitHub对应提交检查在冻结后记录，不预填。

## 2026-10-13 · P0.1 出口补齐与 P0.2（进行中）

### 已完成

- 已核对当前 dev、起始提交 011eaaf 和干净工作树；读取当前计划、进度、六卡汇总及权威设计入口。
- 用户授权完成 P0.1 权限/费用与检查点接线、供应商副作用工具流，并随后完成 P0.2；明确费用按官方模型价格计算。
- 已更新任务计划，拆分官方计价、当前门禁/安全持久边界、供应商副作用流与固定参照/拓扑切片；P0.3/P1 尚未开放。

### 进行中

- 费用规则澄清、接缝薄适配和已有参照资产核验。主会话负责计划、设计同步、集成验证和 Git；小任务由 gpt-6-luna/max 子代理执行。

### 阻塞与风险

- 现有探测代码尚未接通本轮所要求的完整门禁与检查点路径；不得提前标记出口通过。
- 独立正式验收责任人、真实独立交付机器及 DNS/TLS 输入须核验；缺失时只阻断依赖入口，不以 WSL 代替。

### 下一步

- 冻结官方价格及实际 usage 计价口径，完成薄适配，形成新固定供应商输入；核验已有参照源码和验收资产。

### 主要文件或模块

- PROJECT_PLAN.md、PROJECT_PROGRESS.md、scripts/p0/ 及本轮实际形成的费用/持久边界适配；P0.2 资料待核验后建立。

### 验证

- 本轮运行验证未执行：正在确定固定输入和改动范围。已只读确认工作树、历史证据和官方价格页面；未读取或输出配置密钥。

## 2026-10-13 · P0.1 隔离接缝实施

### 已完成

- 核对 v4.7/v4.7.0、P0.1-01～07、当前 dev 分支及干净工作树；实际基础提交为 c7da7fb。
- 核实 WSL Ubuntu-24.04（Ubuntu 24.04.4 LTS）、Linux 6.18.33.2-microsoft-standard-WSL2、仓库映射 /mnt/e/Project/CloudHelm、uv 0.11.29、Docker 29.1.3 和 Compose 2.40.3 的现有环境。
- 用户授权真实模型探测使用当前 Codex 自定义服务配置，模型 gpt-6-luna、reasoning max；凭据仅在请求步骤内解析，不进入输出、持久历史或 Git。
- 按用户要求更新 AGENTS.md：随版本推进定向删除已被替代且无运行/验证/回滚引用的早期开发镜像，记录清理范围和结果。此时尚无本项目早期开发镜像；不对其他项目执行全局清理。
- 已建立根目录 uv 隔离工程及实际锁文件、固定 digest 的 PostgreSQL 16.13 临时 Compose、只读脱敏诊断、公共输入哈希入口、Runtime 契约草案和使用说明；不存在空业务服务。
- SDK-01 已按当前设计复核并定向验证：四处同步异常、async run_sync 均整体回滚；成功丢回执重投返回原结果，异摘要拒绝；Task 版本 7→8、AgentRun 版本 3→4，status=succeeded 与 outcome=submitted 分开保存。运行身份和摘要见 docs/acceptance/p0/SDK-01.md。
- 完成 SDK-03/04 隔离 SDK/Gateway/DBOS 路径：完整延期结果与合法历史、混合批次拒绝、accepted 回执独立保存、原 Run 恢复/新等待 Run 续接、早到/重复结果均有观测；最终 1 Operation、1 effect、counter=1。供应商副作用工具流及产品接线仍未验证。
- 完成 SDK-05/06 固定恢复与控制实验：同 executor SIGKILL 后恢复原 workflow，write_count=1；公开 resume 安全收尾一条旧跨 executor 合成记录；逆序入队观察 priority 1 先于 9，模型队列占满时 control 1044.5ms、查询 5.3ms、取消 4.8ms。DBOS 默认参数/错误会被持久保存，未经裁剪的秘密/无界历史入口保持阻断。
- 完成 Compose 两环境参数映射及拒绝清单，完成 loopback 在线签名许可、SQLite 账本和真实 counter 子进程接缝；重投、失联、丢回执、停止核对、旧许可和时间边界有直接证据，详见 compose-remote.md。
- SDK-02 累计 18 次非流式及 1 次实际 stream=true 请求；C2 的 6 次和 C3 的 1 次均在发送前确认持久预登记。C3 返回 HTTP 200/text-event-stream，完整 SSE 完成，usage input=3543/output=11/total=3554；响应 ID 与 x-request-id 已落盘，原输入再次启动在出站前阻断。用户确认 s2a 请求记录可见，先前同步由 Agent.run 的非流式调用造成。
- 六张卡、逐能力复用矩阵、受阻入口/责任/复核期限和额外适配 P0.1-A01 已汇总；固定 17 个公开输入的 SHA-256 清单为 docs/acceptance/p0/input-set-r1.json。未代填人工验收，P0.1/P0 完整出口未放行。

### 进行中

- 本轮隔离实现、集成及 dev 分支交付已完成；P0.1 完整出口仍因下述受阻项未通过。主会话负责环境、契约、集成和 Git；五个 gpt-6-luna/max 子代理分别完成有限分工，文件不重叠。

### 阻塞与风险

- P0.2 尚未执行；首条参照输入、独立验收资产及独立机器/DNS/TLS 不作为本次已就绪输入。Compose/远端实验仅覆盖 WSL 隔离接缝，不构成独立交付验收。
- 未取得模型供应商 usage/金额时保存 unknown/null，不以本地估计补齐。正式费用策略、时间误差依据和阶段统一出口继续由 P0.3 决定。
- 模型旧候选 12 次不追认预登记，后续 C2/C3 分别有 6/1 次新候选实际证据；共 19 次是本轮探测计数，不是金额预算。真实价格/金额、产品级费用与权限门禁、官方 DBOS 请求/检查点组合仍待接入；未知费用保持 unknown/null。
- 供应商副作用工具流/断流及产品等待续接、默认检查点允许内容控制、真实物理资源/容量和可信时间仍有受阻项。六卡中有限切片成功不表示整卡、P0.1 完整出口或 P0 阶段已通过；责任和下一门禁见接缝汇总。

### 下一步

- 按后续授权先执行 P0.2-01，取得可核验参照、固定输入及独立验收资产；对照 P0.1-A01 与 P0.3 决定正式支持范围及受支持薄适配，不擅自启动 P1。

### 主要文件或模块

- pyproject.toml、.python-version、uv.lock、infra/p0/、scripts/p0/、packages/contracts/p0/、docs/decisions/p0/、docs/acceptance/p0/；仅为隔离接缝资产，不创建空业务服务。

### 验证

- 环境诊断于 2026-10-13T03:51:55Z 开始核验；2026-10-13T04:03:44.723695+00:00 的只读诊断确认数据库 16.13 可达、容器 healthy、268435456 bytes / 1 vCPU 上限；uv lock --check 成功。
- SDK-01 更新候选的 WSL 命令退出码 0；本卡复核记录截至 2026-10-13T04:31:30Z，固定 run_id=353e9a65811a，request_digest=sha256:15e76be9e1579e44a56e5e898cc74dc50a3e30620ae90ccf0629be8b4acdd54a。
- 最早的集成语法快照在 remote_probe.py 编写期间发现 finally 语法错误，负责代理已修复；2026-10-13T05:05:24Z 集成检查通过 91 份 UTF-8 文本、12 个 Python 源、115 个文档相对链接及 Runtime 契约导入，未检测到凭据形态字面量；归档无改动，运行 journal/.venv 被忽略。
- C3 真实流式出站预登记为 2026-10-13T05:08:48Z，usage/响应元数据完成为 2026-10-13T05:08:53Z。固定输入清单随后冻结；各历史卡仍只覆盖各自候选和方法，不把最终清单追认为早先版本全部通过。
- 最终复用仓库验证工作流中的结构/UTF-8/忽略规则与 P0 源码/契约检查，两段实际脚本均通过；17 个公共输入哈希与冻结清单完全匹配，暂存差异格式检查通过。代码规模按 P0 Python 探针源统计，排除锁文件/生成 schema；长脚本集中容纳实验 DDL、固定故障场景和执行夹具，已评估其卡片职责边界，正式 A01 接线按权限、持久化和协议职责拆入实际模块，不机械重排本轮取证方法。
- 取证窗口从 2026-10-13T03:51:55Z 起，实际单人投入不从并行代理时长推算；原 2～3 人日保持设计量级，新增适配及剩余人日待估。
- 实现提交 03cbc3163f9274fee5f3e6d349f78a0946dbd334（feat: 实现P0.1隔离接缝并记录SDK支持边界）已推送 origin/dev；[对应仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38350701970) completed/success。该检查覆盖结构、UTF-8、忽略、锁定依赖/语法和契约导入，不表示六卡整体验收通过。
- 本轮临时 PostgreSQL 容器及其项目网络已通过本项目 Compose down 定向移除，tmpfs 合成运行数据按实验结束清理；真实模型 request/usage journal 保留在被忽略的 .thesis-work/runtime-data，未删未知费用记录。没有本项目旧开发镜像需要删除，固定 PostgreSQL 基础镜像供同版本复现保留。
- 未执行无关业务测试、Desktop 原生验收、远程部署及人工验收；本次只开放 P0.1。

## 2026-10-13 · 建立执行计划与开发约定

### 已完成

- 依据当前 v4.7 总体设计、索引及 D01～D06 v4.7.0 建立 PROJECT_PLAN.md，保留 D06 的 P0～P6、31 个工作包编号和原估算，拆为 72 个唯一子任务，细化输入、前置依赖、行动、拟定产物/代码落点、必要验证和退出条件。
- 明确 P0 待启动及首个入口 P0.1-01；细化六张 SDK 卡、参照/正式验收资产/实际拓扑、许可时间与预览决定，列出责任角色及未决输入的具体阻断范围。
- 补齐 P1 集成顺序、P2 六组预览证据、P3.4 实验冻结、P4 应急/恢复门禁、P5 运维闭环、P6 双端/两档容量和最终交付；映射 R01～R27 及 D06 专项验收要求。
- 保留 125～203 人日及原缓冲量级为规划基线，子任务待估；适配、资产建设、机器/证书、支持组合和适配器扩展单列，要求 P0/P1 出口重估。
- 按用户要求补充 AGENTS.md：README 面向使用者，提供项目介绍、真实可用能力、安装/配置/使用说明及必要导航，项目日志、阶段/测试/提交流水进入进度或验收记录。
- 按用户补充要求明确本机开发使用 WSL，并同步 P0 的发行版/内核、仓库映射、工具链与 Docker/Compose 环境核验任务；WSL 开发证据与双端原生及真实远程交付验收分别记录。
- 同步规范中的计划存在状态、README 现状与执行计划导航；仓库验证必需文件清单加入 PROJECT_PLAN.md。

### 进行中

- 无业务实施任务正在执行；本次为计划和规范文档任务，P0 接缝与环境核验尚未启动。

### 阻塞与风险

- 本次计划编制无输入阻塞；具体组件补丁版本、可核验参照源码/初始 commit、需求/独立验收资产、实际机器/DNS/TLS 及客户端组合仍待 P0 核实，不能声明就绪或支持。
- 缺少某项输入只阻断依赖它的入口；候选组件与参照来源核验可独立准备。首条必需链路缺项时不能宣布 P0 完成或整体开放 P1。
- 所有拟定工程/证据路径均为后续落点，不表示已创建业务模块、完成 SDK 集成、获得人类批准或产品验收。

### 下一步

- 执行 PROJECT_PLAN.md 的 P0.1-01：核验候选组件、受支持接口、隔离验证环境和最小诊断方案，形成带来源的候选矩阵；可同时准备 P0.2-01 参照来源核验。
- P0 启动时指定实际负责人、输入/环境授权和下一检查点；随后按计划执行六卡与三组接缝，不从本次文档提交推断通过。

### 主要文件或模块

- PROJECT_PLAN.md、PROJECT_PROGRESS.md、AGENTS.md、README.md、.github/workflows/check.yml。
- 当前设计正文和 docs/archive 保持原设计基线；本次没有业务源码、依赖或运行环境变更。

### 验证

- 本地文档检查于 `2026-10-13T03:45:28Z` 汇总；使用 Windows PowerShell 的 UTF-8 输入/输出和本机 Python 3.12.9 只读核验文档，不锁定项目 Python 版本，也不作为 WSL 工程运行证据。
- 通过只读 Python 文档检查：5 个变更文件可严格按 UTF-8 解码、文档相对链接存在；31 个工作包及 72 个子任务编号唯一，六张 SDK 卡和 R01～R27 有落点；各包原估算与 D06 一致，合计 125～203 人日。
- 通过前置依赖核对：保留 D06 原工作包依赖，编号引用有效，无后向依赖或循环；人工核对 P0 草案/统一出口、P1 界面集成及 P2/P3/P4 的实际取证门槛。P1.5 的稳定 API 前置统一列在依赖字段中。
- 本地复用 `.github/workflows/check.yml` 的仓库检查脚本，通过必需文件、UTF-8 文本、入库范围及 `.thesis-work/` 忽略规则；工作区 `git diff --check -- . ':!docs/archive/**'` 通过，设计正文及归档无本次差异。
- 只暂存并审查本次 5 个文件，暂存差异格式检查通过；提交 `78fe801`（`docs: 建立完整执行计划并明确README与WSL开发约定`）已推送 `origin/dev`，该次推送后工作树干净、开发分支与远端一致。
- 提交 `78fe801` 的 [GitHub 仓库验证](https://github.com/ChaceQC/CloudHelm/actions/runs/38343308154) 已成功；该结论只覆盖结构、UTF-8、忽略/入库范围和提交格式，不表示 WSL 工程、SDK 接缝或系统功能通过。本条实际证据作为后续正常开发提交保存，后续提交的检查结论以对应运行记录为准。
- SDK 实验、业务测试、容器/构建、远程部署、研究及人工验收均未执行：本次仅建立执行计划、README 维护约定和 WSL 开发约定。

## 2026-10-13 · 仓库初始化与开发规范（此前记录）

### 已完成

- 只读核对当前总体设计、详细设计索引与 D06；确认已有阶段及工作包安排，任务级执行计划仍待建立。
- 核实本次 GitHub 仓库安排：用户已删除历史公开仓库，并明确授权建立新的公开 `ChaceQC/CloudHelm`。
- 确认 `.thesis-work/` 为本地工作目录，必须从 Git 与 GitHub 提交范围中排除。
- 已建立开发规范、README、忽略规则、文本属性、GitHub 协作说明和仓库验证工作流。
- 已在本地初始化 Git，当前开发分支为 `dev`；已创建公开 `ChaceQC/CloudHelm` 并将 `origin` 连接到 `https://github.com/ChaceQC/CloudHelm.git`。
- 已形成初始化提交 `abc75e5`（`chore: 初始化CloudHelm开发规范与Git仓库`），从同一提交建立并推送 `main`、`dev`；GitHub 默认分支为 `main`。
- 已启用并读取核对分支保护：`main` 要求 PR、严格必需检查 `check`（GitHub Actions，app ID 15368）、管理员同样受保护、禁止强推和删除；`dev` 禁止强推和删除，不要求 PR 或推送前状态检查。
- 已补全软件语义版本、中文提交、代码规模建议、UTF-8 文件操作、子代理分派和自定义位图提供方等开发约定。

### 进行中

- 无业务实施任务正在执行；本次开发规范与仓库初始化已经完成，P0 尚未启动。

### 阻塞与风险

- 当前尚无任务级 `PROJECT_PLAN.md`、首条链路可核验参照源码及独立验收资产，不能开始未经拆分和输入确认的业务实施。
- 本次仓库初始化无阻塞；公开可见性、默认分支、推送和保护配置均已核对。

### 下一步

- 下一项开发任务：建立 `PROJECT_PLAN.md`，把 D06 的 P0.1～P0.3 拆成可执行任务，明确输入、产物位置、前置依赖、代码落点、必要验证和阻塞决定；随后细化 P1 的任务与集成顺序。

### 主要文件或模块

- `AGENTS.md`、`README.md`、`PROJECT_PROGRESS.md`。
- `.gitignore`、`.gitattributes`、`.github/workflows/check.yml`。
- `docs/GitHub协作与合并流程.md`；原有总体设计、`docs/design/`、`docs/architecture/` 与设计历史 `docs/archive/`。

### 验证

- 已只读确认本地 Git 和 GitHub CLI 可用，GitHub 账号已登录；读取身份和仓库元数据时未输出实际密钥。
- 创建前已确认用户删除历史仓库后，`ChaceQC/CloudHelm` 不存在，可以建立新的公开仓库。
- 已实际创建公开仓库并连接 `origin`；已确认 `.thesis-work/`、`.env`、依赖和构建目录被忽略，依赖锁文件、设计归档及架构图没有被误排。
- 已确认历史设计目录的 Git 文本规范化关闭，避免改变归档字节与原 SHA-256 清单。
- 本次只运行与文档及仓库建立有关的内容、路径、忽略规则和 Git/Actions 检查；不运行无关业务测试。
- 已执行工作流中的仓库结构、UTF-8 和入库范围检查，通过；暂存文件共 64 个，未包含 `.thesis-work/` 或其他被忽略文件。
- 已核对 46 个设计归档文件的暂存字节与磁盘原文件，一致；当前提交差异格式检查通过。
- 初始化提交 `abc75e5` 的 GitHub Actions 均成功：[main 检查](https://github.com/ChaceQC/CloudHelm/actions/runs/38341193245)、[dev 检查](https://github.com/ChaceQC/CloudHelm/actions/runs/38341193563)，job 名称均为 `check`。
- 已通过 GitHub API 读取核对公开可见性、默认 `main`、两条分支保护，以及必需检查的严格模式与 GitHub Actions 来源。
- 本条收尾记录及规范补充通过正常开发分支提交与推送，后续提交由同一工作流重新检查；结论以其对应 commit 的实际运行记录为准，不预填未来检查结果。
