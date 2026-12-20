# Desktop 客户端与项目同步

演示环境恢复、正式验收、发布和远端操作见[桌面交付流程](demo-workflow.md)。

客户端源码在 [apps/desktop](../../apps/desktop/README.md)，需配对 `p1-hub-api-r17` 版本的 Hub（连接时自动核对接口版本），同步协议为 `p1-sync-r1`，Agent Run 实时流协议为 `p2-agent-stream-r1`。单 worker 故障与控制延迟实测见 [P1.5-02 记录](../acceptance/p1/p1-5-02.md)，Agent 参数和权限见 [Runtime 说明](p2-runtime.md#task-页面与-http-入口)。

## 给同一任务分工

在任务的「Agent 推进」中，单人开发可直接启动会话。要拆成两项工作，先绑定便签项目输入并启动任务，在创建工作区或开发会话前展开「手动分工」。填入共同的接口约定，以及前端和后端各自的目标、交付物和可写文件。点击「填入便签示例路径」可填入四个文件名，确认后保存。

分工生效后，两人各启动一个开发会话。工作区都包含完整项目，只有分配给自己的文件可写。集成项列出还缺哪一方以及已登记的候选。要转交某个文件，先等相关写入结束，再选择文件和新负责人，核对后点击「确认转交」。已经修改的内容仍在原工作区，转交只更改后续的写入权限。

在「Agent 推进」收起工作项详情，展开「变更需求 · 便签项目」。单人和多人任务都能选择本轮要求。搜索可选只查标题、标题和正文，或单独演练 `keyword` 接口。文案与数据库迁移按下面的步骤操作。

1. 在新的便签任务中选择「文案 · 初始要求」或「数据库迁移 · 初始要求」。核对目标和共同约定，点击「核对需求变更」并确认。单人可以直接启动会话。双人在「手动分工」里检查预填的两项工作、目标和可写路径，再保存分工。
2. 做 P09 准备检查时，等初版候选交齐、写入结束，在入队前打开同一入口确认追加要求。文案题只改首页一级标题，单独负责标签页且没有依赖的工作项可选「不受影响」。迁移题的 ORM 和脚本两项都要修改。
3. 保留原会话和工作区。需要修改或复查的工作项重新提交候选。双人先组合，再把组合候选送入合并队列。单人直接将新候选入队。两组都在队首重新构建并执行[本轮正式验收](p2-verification.md#文案和迁移验收)。

## 看进度和接手工作区

在任务「概览与控制」展开「Runner 资源占用」，点击「刷新占用」。先看来源操作、执行器和资源池，再看「仍占额度」和上次上报。若显示「待核对」，先恢复原节点连接，用原预留 ID 查账本和进程。上次上报「已停止」但仍保留磁盘时，需等工作盘和缓存实际回收。已释放记录单独折叠。只有具备 `resource.read` 权限的用户能查询。

在「部署批准」查看每个服务的运行版本、数据库修订和步骤结果。部署中断后，按[部署故障处理](p4-recovery.md)核对原操作、申请取消或提交恢复计划。在「远端节点」核对应急报告与交还进度。在连接页可[离线查看备份](p4-backup.md#5-在-desktop-离线查看恢复点和演练结果)，还原操作由维护人员执行。

在「概览与控制」或「Agent 推进」看当前需求、各项的负责会话、可改文件、等待对象和费用。任务总额包括协调会话。预留、已知计算费用和账单分别显示。选择「查看详情」后展开某一轮，可以看实时输出、工具记录和请求。工作区差异按需查询。收起详情后可以调整分工、修改需求或选择组合。

要改一份代码，在该项点击「申请接手」，核对工作区后提交申请。待执行器确认后，选文件并保存。关闭窗口前先保存草稿，重新连接可点「继续编辑」。交还前可核对工作区相对起点的差异。交还后对照本次接手的差异，确认输入，再让原会话继续。完整步骤见[工作区接手与交还](p2-handoffs.md)。

## 启动与连接

Desktop 的 npm、Rust/Tauri 构建和调试直接在 Windows 本机跑（依赖由 `package-lock.json` 和 `src-tauri/Cargo.lock` 锁定）：

```powershell
cd E:\Project\CloudHelm\apps\desktop
npm.cmd ci --no-audit --no-fund
npm.cmd run desktop:dev
```

打调试版可执行文件运行 `npm.cmd run desktop:build -- --debug`，产物在 `src-tauri/target/debug/cloudhelm-desktop.exe`（不打安装器）。图标源为 `src-tauri/icon.svg`，可用 `npx.cmd tauri icon src-tauri/icon.svg --output src-tauri/icons` 重建。

Hub、PostgreSQL 和 worker 跑在 WSL `Ubuntu-24.04`，先按 [Hub 说明](p1-hub.md) 初始化空库、启服务并建演示用户和项目，再连接客户端：

1. 在“连接”页填 HTTPS Hub 地址，勾选导入凭据后点连接。
2. 在文件选择器里选签发给当前 Windows 用户的会话凭据文件。文件只在 Rust 原生层读取，不进前端页面或剪贴板，校验通过后存进 Windows 凭据管理器（服务名 `com.cloudhelm.desktop`，按 Hub 地址分条存）。
3. 之后重连取消勾选即可直接复用。断开连接不会取消 Hub 正在跑的任务，删本机凭据也不等于服务端撤销会话。

本机 WSL 联调时，API 可开 `--dev-loopback-port 19080`，客户端填 `http://127.0.0.1:19080` 并勾“允许本机 HTTP”。正式地址强制 HTTPS 和系统 TLS 校验、禁重定向、拒带凭据或路径前缀的 URL。

## 使用

- **连接态、项目与成员权限**：
  - 顶栏实时显示 Hub 健康状态（含 Worker 在线告警和远端节点在线数）。“连接”页本机只记两个布尔开关偏好，不存凭据。
  - 项目切换器支持分页、按 ID 打开和「新建项目」（默认同事务给创建人授 `developer`）。
  - 「成员权限」页管理 `developer`/`reviewer`/`tester`/`deployment_approver` 角色绑定。

- **提交任务与任务详情**：
  - “提交任务”下拉已登记源码并支持「一键导入源码」（内置便签项目或免认证 HTTPS Git 仓库）；支持填目标/预算或完整 `TaskDeclaration`。创建和启动分开，只有 `draft` 能启动。
  - 任务详情展示各工作项、三类版本号和具体阻塞项，支持完成任务、看唯一完成报告，以及在无活跃 Run/开发环境/预览/人测/合并队列/未释放资源且没被 Release 引用时删任务。取消任务须填原因，界面分开显示“已请求取消”“等待停止确认”和“已取消”。

- **验证报告**：
  - 列出任务下所有正式验收报告，并可登记项目「验证环境元数据」。点开可看结构化明细、Markdown 报告和关联候选。选用合入报告后，有权限的用户可以[逐项确认交付](p2-verification.md#逐项确认交付)。确认前核对“本项候选”和“本项原始提交”，前后端各自显示参加组合的版本。

- **远端节点**：
  - 显示节点心跳、配额和运行中操作数；提供「SSH 自动引导新节点」和「重启后重新登记」。密码和私钥走不落本地日志的 `hub_submit_secret` 通道（超时 300s、上限 64 KiB、绕过 `commands.sqlite3`），引导时强制先探指纹并人工确认，支持直连 HTTPS 和 SSH 反向隧道。

- **部署批准与交付对象**：
  - 在「部署批准」中，有 `project.manage` 权限的用户可创建普通部署和恢复计划。预检、批准、申请取消以及确认首装或升级中断后的归档清理都需要 `deployment.approve` 权限。批准前先核对计划摘要和预计中断的服务。
  - “交付对象”：管理 Release、环境绑定和配置修订。建环境自动下拉节点，建 Release 可一键带入验收报告和构建操作 ID（只传脱敏 secret 引用）；工作区还有未销毁开发环境时会提示先销毁。
  - “原操作查询”：按 Task/Workspace/环境与 Operation ID 或部署计划 ID 查业务和执行器状态，`unknown` 不会自动改失败或重跑。

- **合并队列**：
  - 按 FIFO 展示活跃条目（支持按历史 Entry ID 查），支持候选入队、看 `IntegrationAttempt` 和冲突文件、提交人工 `IntegrationReview`，以及队首合入、重试、查询和撤回。

- **模型配置**：
  - 管全局和项目级配置（项目级优先，无环境变量回退），支持自定义 Base URL、OpenAI Responses / Chat Completions 协议、7 档 `reasoning_effort`、`service_tier` 和 `temperature`。
  - 支持免密或走 `hub_submit_secret` 加密录入/轮换 API Key；支持在线测试（`GET /models` + SSE 流式推理探测）、USD/CNY 单价与档位倍率、一键导官方 r2/r3 预设，以及删掉没被活跃 Run 用着的配置（同步吊销密钥并清默认项）。

- **Agent 推进、审查与工作区接管**：
  - 首屏看费用分布、待续接等待、Session/Run 列表和工作项能力矩阵。
  - 启动开发、审查或验证 Run 时可选 `reasoning_effort`、`service_tier` 和输出 token 上限（不再设单轮时长和单次预留上限）；支持删掉无活跃 Run 和未完等待的 Session。
  - Run 折叠态看 `handoff_summary` 和状态；展开后经 `hub_subscribe_agent_run` 实时流式看思考摘要、文本增量、请求和工具进度，下方展示结构化交接卡片、工具时间线和模型请求明细。支持带 `human_message` 续跑和对单条 Run 二次确认取消。
  - 「审查 / 验证与返工」子页启动只读 Reviewer/Verifier 并处理返工项；「工作区接管与开发环境」子页做人工接管、单文件修改、交还以及开发环境 `prepare`/`suspend`/`resume`/`reset-data`/`dispose`。展开工作项“参照构建支持”可查看可修改的文件和允许新增的迁移脚本。

- **人工测试与隔离预览**：
  - 先选轮次再查该轮环境，只有当前可操作轮次能开独立 WebView2 预览窗（不继承主窗口管理 IPC，正式条件见 [预览说明](p2-previews.md)），切轮次或离开视图自动关窗。撤销请求、关窗、清目录和代理确认分开展示。

- **响应与状态分离**：
  - HTTP `202` 只代表请求已受理，最终结果看业务完成报告和交付状态，不拿 DBOS 状态顶替。

## 快照、SSE 与断线

| 接口 | 说明 |
|---|---|
| `GET /api/projects/{project_id}/snapshot` | 在单个 `REPEATABLE READ` 事务内读当前权限、业务汇总、版本号和游标；每类最多 100 条，整包上限 2 MiB（超限报 `snapshot_scope_too_large`，不截断） |
| `GET /api/projects/{project_id}/events?stream_id=...&after=...&permission_revision=...` | Bearer 认证，约 25 秒重连一次，每 2 秒在控制连接池独立短事务重验权并最多拉 32 条事件；空闲不占 DB 连接或执行槽 |
| `GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=...` | 经 `hub_subscribe_agent_run` 订阅，25 秒窗口每 250ms 读 `agent_run_stream_chunks`（上限 512 帧），只做实时展示不改业务状态 |

- **游标与刷新**：游标在短事务里随 `DispatchEvent` 单调递增，正文只带聚合 ID、版本号和元数据。Desktop 收到 Task 变更只重查该 Task，跳旧版本；写命令返回或手动刷新时拉项目快照，同连接下每个项目最多一个进行中快照请求，多余触发合并成一次尾随刷新。
- **服务端重启**：流身份含持久项目流 ID 和 API 启动序号；API 重启或库从旧备份恢复时推 `snapshot_required` 让客户端重建快照。
- **断线与撤权**：同范围重连从上次实际消费游标接着订；切账号、项目、流或权限版本时丢弃旧回包。撤权或会话失效立刻清界面并关预览窗；断线期间显示上次快照时间并暂停写操作。任务软删除通过 `task.deleted` 和 `SyncSnapshot.tombstones` 同步。

## 未确认命令

- **本地命令日志**：发写请求前，原生层先把 Hub、用户、路由、请求体和幂等键记进 `commands.sqlite3`（最多留 100 条未确认记录；不存 Bearer 令牌和主状态）。
- **正常返回**：确认 Hub 返回命令 ID 并落盘后才给前端 `receipt`，前端展示后确认清理；`202` 显示“已接收”。
- **待核对与重试**：网络异常、写日志失败或响应不明时留在待核对列表；点“使用原身份核对 / 重投”按原路由、请求体和幂等键重查原结果（同幂等键配不同内容直接报冲突）。
- **错误分类**：过协议校验后同步返回的 `403`/`404`/`409`/`422` 规范错误（不含幂等冲突）在前端展示后由 `hub_ack` 结清，避免永久卡住路由；`401`/`408`/`429`/`5xx`、幂等冲突和网络异常保守留在待核对，不要删本地库当成没执行。

## 定向检查

Windows 跑 `npm.cmd run build`、Rust 编译及 Tauri 构建；根目录运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 核对生成的 Agent TypeScript 类型和 OpenAPI 一致。WSL 跑 `uv run --locked --offline --no-sync python -m scripts.p1.check_sync` 用临时 PostgreSQL（端口 `55436`）验同步快照、分发和 SSE，跑完自动清理。结果记在 [PROJECT_PROGRESS.md](../../PROJECT_PROGRESS.md)。
