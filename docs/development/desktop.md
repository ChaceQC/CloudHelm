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

1. **账号密码登录（推荐）**：填写 Hub 根地址（正式环境强制 HTTPS 与系统 TLS 校验），输入用户名与密码即可登录。密码与返回的会话令牌都在 Rust 原生层处理并写入 Windows 凭据管理器（服务名 `com.cloudhelm.desktop`，按 Hub 地址分别存储），不写入前端存储或本地明文文件。
2. **一次性配对码登录**：管理员在服务器运行 `modules.identity.cli issue-pairing-code` 或由已登录用户在桌面端生成短配对码（格式 `CH-XXXX-XXXX`，10 分钟内有效，用后即废），在登录页切到「配对码登录」输入即可完成连接。
3. **复用本机凭据或导入旧版令牌文件**：折叠在登录卡片底部的高级选项中，适合脚本调试或已有会话凭据文件的场景。
4. 已登录用户可在「设置 → 连接与诊断」修改密码、生成一次性配对码给其他窗口使用，或点击退出登录（调用 `/api/auth/logout` 吊销服务端会话）。断开客户端不会中断 Hub 正在自动推进的任务。

WSL 本机联调时，Hub API 开启 `--dev-loopback-port 19080` 后，客户端可填 `http://127.0.0.1:19080` 并勾选允许本机回环 HTTP 接口。

Desktop 每次收到项目概览或待办聚合时，根据 Hub 返回的 `captured_at` 与请求往返时间校准时钟，用于显示相对时间、审批倒计时及计算提交时的审批有效期；日期按 Windows 本地时区展示，不修改系统时钟。

## 界面布局：双层视图与 5 项侧边栏导航

连接 Hub 后，窗口分为顶部栏、可折叠左侧边栏、主工作区、全局右侧抽屉与底部状态栏，并在顶栏提供 **日常视图 / 专家运维** 双层视图切换（偏好本地记忆，默认日常视图）：

- **日常视图**：围绕「建项目 → 提需求 → 单一交付进度卡（看进度、预览人测、补配置、批准上线、一键修复故障）」展开。首次接入远端节点默认走一键探测与推荐配置；环境卡片与任务页优先呈现当前运行状态和下一步操作，节点配额自动按单安装节点硬上限预填推荐值。
- **专家运维**：完整展开环境 6 页签运维控制台、逐服务混合版本对比、审查与返工底层证据、通知逐次投递与人工核对、回滚、加密备份还原、工作区修订控制与本机应急管理。日常视图中也可按需点击卡片上的展开入口临时查看专家区块。
- **顶部栏（`ShellHeader`）**：提供项目切换器（支持按名称搜项目、按项目 ID 直达、分页加载及「新建项目」）、`Ctrl+K` 全局命令面板入口、日常/专家模式切换、Hub 与 Worker/远端节点在线状态胶囊、深浅色主题切换（同步窗口原生标题栏主题）与手动刷新按钮。
- **侧边栏（`Sidebar`）**：采用 5 项一级导航，顶部 4 项为主工作区（**工作台** / **任务** / **发布与环境** / **故障**），底部为 **设置**，并显示实时待办角标与当前用户快捷入口。支持手动折叠，窗口宽度不超过 1120px 时自动折叠。
- **主分栏、全局抽屉与右下角通知**：列表与详情分栏及右侧抽屉均支持拖拽调整宽度（`ResizablePane`）并记忆宽度；全局抽屉统一承载交付进度、操作核对、业务事件流、代码差异、版本详情、部署计划与权限明细。操作提示条固定在右下角悬浮展示，不遮挡右上角主操作栏；所有业务报错优先直接展示后端返回的中文原因与排障建议。
- **底部状态栏**：左侧展示实时同步状态与上次同步时间（点击打开业务事件流），右侧显示命令记录中心（`ReceiptCenter`，打开时自动同步未终结后台操作的最新状态）与当前客户端版本号。

### 1. 工作台（`inbox`）

连接后默认进入「工作台」，汇总当前项目需要拍板的事项与后台运行状态：

- **冷启动引导**：项目尚未完成「配置 AI 模型 → 导入代码仓库 → 绑定发布环境」三项基础准备时，顶部显示分步进度与直达入口。
- **自动流水线进度条**：展示正在后台自动推进的 5 步任务（启动 → 开发 → 验收 → 合入完成 → 准备发布），点击直达对应任务。
- **待处理卡片**：按优先级列出线上故障处置、待批准上线（含任务目标、改动高亮、涉及路径、受影响服务、数据库迁移摘要、预检状态及代码差异查看按钮）、需补充新配置（仅列缺少的必填参数、密钥或配置文件）、待人工测试与停滞/卡住的任务（写明阻塞原因与下一步入口）。

### 2. 任务（`tasks`）

顶部子页签在 **需求任务** 与 **合并队列** 之间切换：

- **新建需求**：填写标题与目标，核对默认仓库、开发起点、合入分支、模型预算、验收方式与交付终点，任务默认从主会话起步并按需由主 Agent 动态派生并行子 Agent（不再要求提前手选单/多模式）。可选择从目标分支最新提交开始开发，或以 JSON 声明创建草稿。
- **任务详情**：分为「概览」「Agent 推进」「验证与测试（含自动验收与人工测试子页签）」「合并与资源」等视图（按 `v4.14` 计划逐步重构为三栏对话式工作台，集成全对话 GFM Markdown 高亮、工具脱敏完整 IO 卡片、底部引导/排队输入与实时上下文/TPS 展示）。优先呈现当前自动动作、实时流输出摘要、代码差异预览、正式验收结果、费用汇总（预留、已知计算费用与外部账单分开显示）与只读完成报告。
- **人工干预入口**：提供需求更新、工作区接管抽屉（申请接手后直接编辑保存，接管期间暂停自动推进，交还后按差异确认新输入，详见[工作区接管与交还](handoffs.md)）及 Runner 资源占用查看。
- **合并队列**：集中查看项目各分支的排队条目、`IntegrationAttempt` 构建/验收状态、冲突文件与人工审查操作，详见[项目合并队列](merge-queue.md)。

### 3. 发布与环境（`deploy`）

顶部子页签在 **环境列表**、**版本库** 与 **服务器节点** 之间切换：

- **服务器节点**：具备 `project.manage` 权限的用户可通过「接入新节点」向导独立核对 SSH 主机指纹，自动安装并登记 Remote Agent（凭据经 `hub_submit_secret` 不落盘通道提交），也可管理节点隧道重连、重启重新登记与本机应急控制权交还。同一目标机支持绑定多个独立环境（各自独立端口、网络与资源配额）。
- **版本库**：集中查看项目已打包的全部 Release、构建提交、运行配置声明与各环境部署历史，支持选择任意版本发起「部署其他版本」。
- **环境列表与环境详情**：每张环境卡片展示节点在线状态、当前线上版本、最新可用 Release、预检与告警提示，详情包含 5 个页签：
  - **状态**：查看逐服务运行状态与实际来源版本（区分已确认线上版本、目标版本及执行器接管等待）、版本核对结果、无故障直接重启已部署常驻服务、一键批准待批计划或通过 SSH 隧道「打开已部署应用」。
  - **密钥与配置**：按后端 `adopted_services` / `live_services` 分开展示「最近上传 / 下次选用 / 线上实际生效」（只上传不改线上标记）；支持新增或轮换 Hub 托管的环境变量密钥（提交后立即清空输入不回显）、上传机密文件（≤ 256 KiB）或维护普通配置文件（UTF-8 ≤ 64 KiB），补齐部署缺项时也可在表单行内快捷录入。
  - **部署计划**：新建计划弹窗接入 `/config-preview` 与逐服务配置编辑，版本对比按各服务上次确认的线上配置计算差异；查看历史与当前计划、每步进度、准确区分应用回滚与数据库迁移的审批信息、失败恢复计划及首装清理确认。
  - **日志与监控**：切换「实时日志」（支持按服务过滤和 SSE 实时跟踪）与「监控探针」（配置多条 HTTP/TCP 命名探针、试跑、管理告警渠道与通知策略；每张探针卡片展示最后观测时间、下次计划采样时间、连续漏采次数与漏采原因，并区分节点失联、采样器异常与业务探测失败）。
  - **备份与回滚**：管理目标环境的在线加密备份、摘要校验还原（强制人工审批）以及通过回滚弹窗按历史成功部署或指定 Release 生成回滚部署计划（含数据库迁移兼容提示）。

### 4. 故障（`incidents`）

按全部、活跃、观察中、已关闭分页筛选故障单，由事件流驱动自动刷新。选中故障后分为「诊断与处置」「日志与指标」「通知与探测」「关联与预算」4 个视图（详见[持续运维手册](operations.md)）：

- **诊断与处置**：展示受影响服务、未配置业务探针提示、恢复条件进度、自动处置进度（动作次数、返工与预算消耗、停止原因）以及统一处置时间线（聚合调查、重启、回滚、数据恢复、代码修复与回合并，支持直达对应对象）。支持在原预算内发起多轮只读 AI 调查、按原镜像重启服务、跳转环境回滚，或针对同一故障多次发起/补充代码修复（混合版本环境可按服务勾选目标范围）。
- **通知与探测**：将人工确认状态与业务恢复状态拆开展示，支持事故级或单条确认；展开各通知卡片可查看逐次投递与回查记录，对结果不明（`unknown`）的通知可直接确认已送达、标为发送失败或重新向渠道回查。
- **关联与预算**：将建单时记录的线上来源及触发样本与环境当前实际运行态分开展示，展示复发前后单跳转链接；存在多条修复任务时，可按目标修复任务切换查看和审批优先排队与应急预算。

### 5. 设置（`settings`）

采用二级侧边栏分为「当前项目」与「全局与诊断」两组：

| 分组 | 页签 | 主要能力 |
| --- | --- | --- |
| 当前项目 | **基本与自动化** | 修改项目名称、默认预算、自动续跑轮次（0～32）、返工上限（0～16）、故障调查预算、允许的故障自动处置动作（调查/重启/回滚/修复）与恢复后自动关闭事故开关、联网查阅开关、默认部署配额、交付目标环境顺序及各环境预授权范围（允许 `deploy`/`restart`/`rollback`/`repair`/`backup`，不含 `restore`） |
| 当前项目 | **代码仓库** | 导入与同步项目 Git 仓库、切换默认来源与分支、运行静态部署要求检查、启动只读 AI 部署分析并采纳文件建议，下方折叠区集成 **GitHub Actions**（只读关联运行或触发获批工作流，见[GitHub Actions 集成](github-actions.md)） |
| 当前项目 | **成员与权限** | 查看项目成员，授予或撤销 `developer`、`reviewer`、`tester`、`deployment_approver`（含 `maintenance.request`/`maintenance.approve`）等角色绑定 |
| 全局与诊断 | **模型配置** | 管理全局与项目级 AI 模型配置（支持 OpenAI Responses、OpenAI Chat Completions、Anthropic Messages 三协议与官方 r2/r3 价格预设）、经加密通道录入/轮换 API Key 及在线连通性测试 |
| 全局与诊断 | **连接与诊断** | 管理 Hub 连接、查看服务健康与控制面独立监测登记状态、快速打开权限明细/操作核对/业务事件流，以及离线导入查看 OCI 镜像归档备份记录（见[备份与恢复](backup.md)） |

## 源码部署检查与 AI 部署分析

在「设置 → 代码仓库」（或新建需求的来源选择器）中，可对已登记仓库提交做两类只读分析：

1. **静态部署要求检查**：无需模型与预算。核对所选提交的 `cloudhelm.project.json`、Compose 文件、Dockerfile 和依赖清单，列出字段路径与平台支持限制；支持指定备选 Compose 路径或粘贴不含凭据的 Compose 草稿试查，不修改原仓库。
2. **只读 AI 部署分析**：选择提交、应用目录、分析原因、独立预算和输出上限（默认 4096 token），可选关联某个环境绑定编号或历史构建/验收/部署结果编号。分析完成后展示带文件行号依据的发现、缺项与文件修改 Diff；勾选允许修改的文件并填写开发目标、验收要求和开发预算后，点「将所选变更交给开发」即可新建开发任务，原仓库保持不变。

## 同步、实时流与断线处理

| 接口 | 协议与机制 |
| --- | --- |
| `GET /api/projects/{project_id}/overview` | `overview-r1`；单个 `REPEATABLE READ` 只读事务返回当前权限动作、项目设置、各类计数、环境引用、`stream_id`、`cursor` 与 `permission_revision` |
| `GET /api/projects/{project_id}/{tasks,releases,deployment-plans,incidents,operations,deliveries}` | 游标分页列表（`limit` + `after`），仅按本页 ID 批量加载摘要；点开单条记录再按需查详情，单条详情出错不影响其余列表展示 |
| `GET /api/projects/{project_id}/inbox` | `inbox-r1`；单个 `REPEATABLE READ` 只读事务汇总活跃流水线、待批部署、按未结束交付记录的多版本缺配置待办、故障建议、停滞任务与待人工测试项 |
| `GET /api/projects/{project_id}/events?stream_id=...&after=...&permission_revision=...` | `sync-r1` SSE；走 `normal` 连接池，由 PostgreSQL `LISTEN/NOTIFY` 实时唤醒并配合退避兜底，每次拉取最多 32 条仅含 ID 与版本的轻量元数据事件，空闲不占数据库连接 |
| 会话级 Agent 实时流（`agent-session-stream-r1`） | 跨 Run 自动衔接的会话级 SSE；走 `normal` 连接池，由 PostgreSQL 通知（`cloudhelm_agent_stream` / `cloudhelm_agent_inputs`）唤醒并在空闲期释放连接按退避复核，每次发新批次前重新检查读取权限，撤权后立刻停发并断开 |
| `GET /api/projects/{project_id}/environments/{binding_id}/services/{service}/logs?follow=true` | 容器实时日志 SSE；单连接最长 300 秒，按服务持续推送脱敏日志行与心跳 |

- 客户端收到 `sync-r1` 事件批次或写命令响应后，直接根据后端下发的 `affected_domains` 与 `affected_binding_ids` 精准刷新受影响查询域，并结合 `queryCache` 短窗去重避免重复拉取；整批处理完成后推进本地游标。
- 所有 SSE 流（项目同步、Agent 实时输出、容器服务日志）在 Rust 原生层统一复用同一套带单测的帧解析器；主窗口关闭时自动清理所有隔离预览窗口与临时目录。
- API 重启、流 ID 变更或游标过期时收到 `snapshot_required` / `reset`，自动重新拉取 `/overview` 和新游标；项目权限变更或收到 `403` / `access_revoked` 时先通过 `hub_unsubscribe` 断开旧订阅、清空本项目本地数据再重建可见范围（仅 `401` 会话失效时退出登录）。

## 未确认写命令与本地命令日志

- 发出写请求前，Rust 原生层通过持久复用的 SQLite 连接（在阻塞线程池执行，不阻塞异步调度）将 Hub 地址、用户、路由、请求体与幂等键写入本机 `commands.sqlite3`（最多保留 100 条未确认记录，不保存令牌、密码或业务主数据）。
- 原生层直接读取 Hub 统一返回的 `X-CloudHelm-Command-Id` 响应头确认登记并更新本地日志，再把结果与 `affected_domains` 交给前端；HTTP `202` 仅表示请求已受理，最终状态通过任务、部署或原操作查询接口核对。
- 网络中断、写日志失败或响应不明时，命令保留在顶部未确认列表，点击「按原请求核对 / 重试」会沿用原路由、原请求体和原幂等键查询结果。
- 协议校验同步返回的 `403`/`404`/`409`/`422` 规范拒绝（含中文说明与排障提示，不含幂等冲突）展示后自动结清；`401`/`408`/`429`/`5xx`、幂等冲突和网络异常保守留在待核对列表，请勿手工删除本地命令日志库。

## Windows 构建、测试与验证命令

在 Windows 仓库根目录运行契约校验、前端自动化测试、前端构建、Rust 单测与正式安装包构建：

```powershell
# 校验全量 TS 类型与 Rust 路由白名单与 packages/contracts/openapi/hub.json 一致
node apps/desktop/scripts/generate-hub-contract.mjs --check

# 前端单元测试与组件集成测试（Vitest + Testing Library）
npm.cmd --prefix apps/desktop run test

# TypeScript 类型检查与 Vite 构建
npm.cmd --prefix apps/desktop run build

# Tauri / Rust 原生层单元测试（锁依赖离线模式）
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline

# 构建 Windows NSIS 正式安装包
npm.cmd --prefix apps/desktop run desktop:package
```

在 WSL `Ubuntu-24.04` 仓库根目录验证后端同步协议、登录迁移与自动研发流（自动启停临时 PostgreSQL）：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.sync.snapshot_and_stream
uv run --locked --offline --no-sync python -B -m tests.integration.identity.password_and_pairing_login
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.autopilot_development
```
