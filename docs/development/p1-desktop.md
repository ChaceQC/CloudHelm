# Desktop 客户端与项目同步

演示环境恢复、正式验收、发布与远端操作见[桌面交付流程](demo-workflow.md)。

正式客户端工程位于 [apps/desktop](../../apps/desktop/README.md)，采用工程工作台布局。客户端需配对 `p1-hub-api-r11` 版本的 Hub（连接时校验接口版本），同步协议为 `p1-sync-r1`，Agent Run 实时流协议为 `p2-agent-stream-r1`。

单 worker 故障与控制延迟测试见 [P1.5-02 记录](../acceptance/p1/p1-5-02.md)，Agent 参数与权限见 [Runtime 说明](p2-runtime.md#task-页面与-http-入口)。连接同版且处于 `ready` 的 Hub 后，可按权限使用交付 API。

## 启动与连接

Desktop 的 npm、Rust/Tauri 构建和调试直接在 Windows 本机执行，使用 Windows 原生 Rust 工具链与 WebView2，依赖由 `package-lock.json` 和 `src-tauri/Cargo.lock` 锁定。

```powershell
cd E:\Project\CloudHelm\apps\desktop
npm.cmd ci --no-audit --no-fund
npm.cmd run desktop:dev
```

构建调试版可执行文件运行 `npm.cmd run desktop:build -- --debug`，产物位于 `src-tauri/target/debug/cloudhelm-desktop.exe`（不打安装器）。图标矢量源为 `src-tauri/icon.svg`，可用 `npx.cmd tauri icon src-tauri/icon.svg --output src-tauri/icons` 重建，仓库只维护实际引用的 `icon.ico` 和 `icon.png`。

Hub、PostgreSQL 与 worker 运行在 WSL `Ubuntu-24.04`。请先按 [Hub 开发说明](p1-hub.md) 初始化独立空库、启动服务并创建演示用户和项目，再按下文导入会话凭据。

连接步骤：
1. 在“连接”页填写 HTTPS Hub 根地址，勾选导入凭据后点击连接。
2. 在系统文件选择器中选中签发给当前 Windows 用户的会话凭据文件。文件内容只在原生层读取，不会进入前端页面或剪贴板；校验通过后保存到 Windows 凭据管理器（服务名 `com.cloudhelm.desktop`，按 Hub 地址分条目存储）。
3. 后续重连可取消勾选，直接复用已保存的凭据。断开连接不会取消服务端正在执行的任务，删除本机凭据也不等于服务端撤销会话。

本机 WSL 联调时，可在 API 显式启用 `--dev-loopback-port 19080`，客户端填写 `http://127.0.0.1:19080` 并勾选“允许本机 HTTP”。正式地址强制使用 HTTPS 和系统 TLS 校验、禁止重定向，并拒绝包含认证信息、路径前缀或查询参数的 URL。

## 使用

- **连接态、项目与成员权限**：
  - 连接后顶栏实时显示 Hub 健康状态（包含后台 Worker 在线告警与远端节点在线数）。“连接”页只在本机持久化「允许本机 HTTP 开发接口」和「导入凭据」两个布尔偏好，绝不保存凭据内容。
  - 项目切换器支持游标分页、按项目 ID 打开及「新建项目」（默认在同一事务内自动授予创建人 `developer` 角色）。
  - 「成员权限」页支持查看、授予与撤销 `developer` / `reviewer` / `tester` / `deployment_approver` 角色绑定。

- **提交任务与任务详情**：
  - “提交任务”自动下拉项目已登记的源码导入，并内嵌「一键导入源码」（内置示例便签项目或无需认证的 HTTPS Git 仓库）；支持填写目标和预算，也支持提交带已有引用的完整 `TaskDeclaration`。原生桥在写命令日志前会拦截内嵌凭据、查询参数、fragment 和宿主机路径；不存在的来源或证据会被服务端拒绝。创建与启动分开，只有 `draft` 状态可以启动。
  - 任务详情展示各工作项（含修订号、必需标记、阻塞项和已接受输入集）、输入/控制修订号及具体阻塞对象，支持提交 Task 完成并查看唯一完成报告。取消任务必须填写原因；界面按业务状态分别显示“已请求取消”“等待停止确认”和“已取消”，客户端不会自行释放资源或代填停止证明。

- **验证报告**：
  - 列出当前任务下所有已登记的正式验收报告，并内置项目「验证环境元数据」登记管理。点击可查看结构化结果、可读 Markdown 报告和关联的候选版本。
  - 有权限的用户可选用当前适用的通过报告，并结合合入结果与报告 InputSet 接受 `submitted` 工作项。选用报告、人工审查、工作项接受与 Task 完成各自保留独立的操作回执。

- **远端节点**：
  - 展示已登记远端目标的心跳在线状态、配额与在途操作数。
  - 提供「SSH 自动引导新节点」和「重启后重新登记」：敏感凭据走独立不落盘通道 `hub_submit_secret`（超时 300s、上限 64 KiB、绕过 `commands.sqlite3`）；引导时强制先探测并由人工确认 SHA-256 主机指纹，支持直连 HTTPS 与 SSH 反向隧道双模式。

- **部署批准与交付对象**：
  - “部署批准”：拥有 `project.manage` 权限时，可基于最新目标观测创建部署计划、执行只读「部署预检（Preflight）」，以及对异常中断的计划执行「手动收尾（Closeout）」。批准前须核对完整摘要并设置不晚于计划截止时间的有效期；无批准权限时按钮禁用。批准记录只代表已获批，不代表已部署。
  - “交付对象”：支持查看并按权限创建 Release、环境绑定和配置修订。创建环境时自动下拉已登记远端节点并回填 `target_id` / `installation_id`；创建 Release 时可从任务验收报告一键填入 `verification_refs` 与构建操作 ID（仅提交脱敏 Secret 引用，不含明文）。若工作区开发环境还有未销毁容器，会给出构建前一键销毁引导。
  - “原操作查询”：支持按 Task / Workspace / 开发环境与 Operation ID，或按部署计划 ID 查询业务与物理状态；`unknown` 不会自动转为失败或重放。

- **合并队列**：
  - 展示项目按 FIFO 排队的活跃条目，支持按历史 Entry ID 查询。
  - 支持将原始候选入队、查看 `IntegrationAttempt`（含冲突文件路径）、提交独立人工 `IntegrationReview`，以及执行队首合入、重试、按原尝试 ID 查询和撤回操作。

- **模型配置**：
  - 支持按权限管理全局配置和项目级配置（项目级始终优先于全局，无环境变量回退）。
  - 支持自定义 Base URL、切换 OpenAI Responses / Chat Completions 兼容协议；支持在配置级与单模型级分别配置完整 7 档 `reasoning_effort`（`none` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max`）、标准或自定义 `service_tier`（`auto` / `default` / `flex` / `priority` / `fast` / `ultrafast` / `scale` 等）及 `temperature`。
  - 支持免密配置，或通过不落盘原生命令 `hub_submit_secret` 加密录入/轮换 API Key（明文 Key 绝不进入 `commands.sqlite3`）。
  - 支持在线测试连通性（`GET /models` 与强制 SSE 流式推理探测，透传推理强度/服务档位并返回实测档位）、维护多模型 USD/CNY 单价与档位倍率，以及一键导入官方 r2/r3 预设。

- **Agent 推进、审查与工作区接管**：
  - 首屏展示费用与预留分布、待续接等待、Session/Run 列表与工作项能力矩阵（含 `ProjectDescriptor` 声明的测试套件和 Lint 目标）。
  - 启动新开发 Session 或专家 Reviewer / Verifier Run 时，均可按次选择或继承默认的 `reasoning_effort` 与 `service_tier`，界面会实时提示档位费率倍率或未定价档位的预扣规则；Session 卡片展示实际生效的推理强度与服务档位标签。
  - Run 行折叠态显示 `handoff_summary` 预览与流式运行状态；展开后经原生通道 `hub_subscribe_agent_run` 实时流式展示思考摘要、模型文本增量、请求与工具调用进度（仅作实时观察，结束时自动刷新服务端详情），下方展示结构化交接卡片（摘要、下一步、审查发现/未覆盖项及可跳转候选/报告 ID）、工具时间线和模型请求明细（含每笔请求实测 `service_tier`）。
  - 启动或续接时可附带 `human_message`（补充说明/人工决策），并支持对排队或运行中的单条 Run 做二次确认取消（不取消整个 Task）。单条 Run 成功不等于 Task 已完成。
  - 子标签页「审查 / 验证与返工」提供只读 Reviewer 与 Verifier 启动，以及返工项的查询、接收和关闭。
  - 子标签页「工作区接管与开发环境」提供 Workspace 状态查询、人类接管、单文件写入、归还及交还输入确认，以及开发环境的 `prepare` / `suspend` / `resume` / `reset-data` / `dispose` 全生命周期操作。
  - 展开工作项的“参照构建支持”可查看允许候选修改的既有文件列表；若提交被预检拒绝，可在对应 Run 的工具时间线查看具体拒绝码（示例见[构建说明](p2-runtime.md)）。

- **人工测试与隔离预览**：
  - 先选择具体轮次，再查询该轮实际环境。只有当前可操作轮次开放原生预览入口，历史轮次只读；切换轮次或离开该视图会自动关闭旧预览窗。
  - 撤销请求、关闭窗口、分区删除与代理确认分开展示，缺少任一确认都不会标为完成；候选选项不携带其他轮次的管理地址。
  - 管理请求由主窗口通过原生桥发出，隔离预览在独立 WebView2 中打开，不继承主窗口管理 IPC（正式预览条件见[预览说明](p2-previews.md)）。

- **回执与状态分离**：
  - 操作回执与当前业务状态分开展示。HTTP `202` 只表示请求已受理，最终状态以业务完成报告和交付状态为准，不用 DBOS 状态代填结论。

## 快照、SSE 与断线

| 接口 | 说明 |
|---|---|
| `GET /api/projects/{project_id}/snapshot` | 在同一个 PostgreSQL `REPEATABLE READ` 事务内读取当前权限、业务汇总状态、版本号和已提交分发游标；每类最多 100 个对象，完整 JSON 上限 2 MiB，超限直接返回 `snapshot_scope_too_large`（不做截断） |
| `GET /api/projects/{project_id}/events?stream_id=...&after=...&permission_revision=...` | 通过 Bearer 头认证；SSE 约 25 秒重连一次，每 2 秒在控制连接池的独立短事务中重新鉴权并最多读取 32 条已提交事件；空闲等待不占用数据库连接、模型或执行槽 |
| `GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=...` | 通过原生命令 `hub_subscribe_agent_run` 订阅，25 秒窗口内每 250ms 在控制池短事务重新鉴权并读取 `agent_run_stream_chunks`（单轮上限 512 帧）；仅用于实时观察模型和工具输出，不替代事件游标，也不驱动业务状态 |

- **游标与刷新策略**：同步模块锁定项目的持久计数器，在同一短事务中写 `DispatchEvent`、递增游标并标记 Outbox。游标严格按提交顺序递增，不用业务 ID 或时间戳替代，事件正文只携带聚合 ID、版本号和 schema 元数据。Desktop 收到已知 Task 变更后重查该 Task，按版本号跳过旧事件（Run 排队可能不递增 Task 版本，仍会刷新该 Task）；定位到已打开 Run 的通知只重查该 Run。范围不明、手动刷新或写操作返回回执时拉取项目快照，同一连接下每个项目最多一个在途请求，期间的新触发合并为一次尾随刷新。
- **流身份与服务端重启**：流身份由持久项目流 ID 和 API 启动序号（generation）组成。API 重启或数据库恢复旧备份后，旧订阅会收到 `snapshot_required` 通知客户端重建快照（客户端重建不会解除数据库的恢复锁定）。当前按单 API 进程运行，不支持多 API 实例共享启动序号。
- **断线与权限变化**：新范围从快照游标开始订阅；同一范围断线重连从最后实际消费的事件游标续订，即使期间刷到的快照游标更靠前。切换账户、项目、流或权限修订后，丢弃旧回包。撤权或会话失效时立即清空旧范围并关闭预览窗；收到预览撤销或停止通知同样在普通刷新前先关窗并作废旧查询。遇到事件缺口、旧流、失效游标或协议不兼容时停止继续套用旧状态。断线期间显示上次快照时间并暂停普通写操作，拿到最新权限与快照后恢复。当前没有公共硬删除入口，`tombstones` 为空；后续引入删除或事件裁剪前需先实现墓碑与重放窗口。
- **控制连接池**：查询和控制请求共用 API 独立控制连接池，普通工作流槽和普通数据库池饱和时的实测延迟见 [P1.5-02 记录](../acceptance/p1/p1-5-02.md)。

## 未确认命令

- **本地命令日志**：发起写请求前，原生层将 Hub/当前用户、路由、原请求和幂等键同步写入本机应用数据目录的 `commands.sqlite3`，最多保留 100 条未确认记录。该库不保存 Bearer 令牌或权威业务状态，业务详情和事件缓存仅驻留内存。
- **正常回执**：原生层确认 Hub 返回的命令身份并落盘回执后，才经 IPC 返回 `receipt`（含 `command_id`、`idempotency_key`、HTTP `status` 和业务 `result`）；前端展示后用回执键确认清理。业务拒绝直接显示具体原因；`202` 显示“已接收”，实际进展在 Run、Operation 或对象页面查看。
- **待核对与重试**：没有明确回执的响应返回 `receipt: null`；网络异常或写本机日志失败都会让请求留在待核对列表。连接相同 Hub 和用户后，点击“使用原身份核对 / 重投”，原生层按日志保存的原路由、请求体和幂等键向 Hub 查询原结果；同一幂等键对应不同本机请求时明确报冲突并保留原记录。
- **会话隔离与错误分类**：每次连接/断开递增单调序号，凭据与已验证账户绑定在同一原生会话中，旧请求、订阅和组件回调不能跨会话生效。发送前失败会回读原生日志，读日志失败则保守保留待确认项；单个路由存在未知命令时只阻塞该入口的后续提交，不阻塞其他对象的查询与取消。对于通过 `X-CloudHelm-Api-Schema: p1-hub-api-r11` 校验、同步返回 `403` / `404` / `409` / `422` 规范 `ApiErrorResponse`（不含幂等键冲突）的请求，原生层记录拒绝回执并在前端展示后通过 `hub_ack` 结清，避免无 `command_id` 的报错永久锁死对应路由；而 `401`、`408`、`429`、`5xx`、幂等冲突、传输失败与协议异常仍保守留作待核对，不要直接删库当作原操作未执行。

## 定向检查

Windows 端运行 `npm.cmd run build`、Rust 编译及所需的本机 Tauri 构建。在仓库根目录执行 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 可核对 Agent TypeScript 类型与 OpenAPI 定义是否一致（省略 `--check` 则输出生成结果）。CI 只构建前端，Windows 原生构建与运行检查在本机单独完成。

WSL 端运行 `uv run --locked --offline --no-sync python -m scripts.p1.check_sync` 会拉起临时 PostgreSQL 实例（端口 `55436`），检查迁移、未分发状态快照、分发回滚/去重、流与权限重建及一条短窗口 HTTP SSE，跑完后自动清理，不启动 worker、模型或远端部署。OpenAPI 定义核对仍运行 `scripts.p1.check_public_contracts`。

具体执行结果与未覆盖项记录在 [PROJECT_PROGRESS.md](../../PROJECT_PROGRESS.md)。
