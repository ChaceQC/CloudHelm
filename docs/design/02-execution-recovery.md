# 02 可靠执行与恢复协议

> 文档版本：v4.14.0
> 对齐总体设计：v4.14
> 修订日期：2026-12-28
> 状态：设计说明；现行版本、队列与数据库基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)和[Hub 开发与维护](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

部署分析（`analysis_id`）与故障调查（`incident_id`）脱离开发 `Task` 独立运行：发起与取消命令均在同一短事务内写入自身记录、会话、Run、事件与 DBOS 入队；取消只阻止该对象下的新模型与工具调用，恢复先查原 Run 和费用记录。核对部署许可和恢复结果时以批准计划中实际列出的步骤与前置条件为准，无库计划在输入检查后直接更新服务。

[返回文档索引](README.md)。资源预留见 [D03](03-workspace-build-resources.md)，部署协议见 [D04](04-release-deployment.md)，旧备份恢复见 [D05](05-security-sync-operations.md)。

## 1. 责任与共用范围

平台以 DBOS Python 作为唯一持久工作流底座：领域服务负责业务规则与状态决定，DBOS 负责队列、检查点、等待、定时和重放，`tool_gateway` 负责实时鉴权和参数检查，Runner / Remote Agent 在隔离环境执行真实操作并维护本地账本。

| 组件 | 接入方式 | 职责范围 |
| --- | --- | --- |
| `hub-api` | FastAPI + DBOSClient | 鉴权、受理写命令、同事务入队、查询与预览代理；不调用 `DBOS.launch`，不跑工作流 |
| `hub-worker` | 单 DBOS 应用进程 | 注册并运行各领域工作流与 step，消费 10 条队列；不直接跑生成的业务代码 |
| PostgreSQL | 同库 `cloudhelm` 业务 schema + `dbos` schema | 同库分 schema 以支持单事务原子入队 |
| Runner / Remote Agent | 平台执行协议 | 管理真实进程、物理资源、本地 SQLite 账本与版本号；不持有 Hub 数据库凭据 |
| Conductor | 默认不部署 | 仅在未来扩展多 worker 故障转移并单独评估后按需引入 |

业务工作流定义在各自领域模块内，公共 `workflow` 层只负责 DBOS 接入、`WorkflowBinding`、版本注册、自动衔接注册与恢复前检查。所有工作流、队列和记录经 DBOS 官方 SDK 管理，严禁手改 DBOS 内部表。增加远程 Runner 只扩物理执行能力，不拉起新 DBOS worker。带外部副作用的长任务统一登记在 `engineering_operations`；HTTP API 在短事务落库入队后立即返回业务 ID 与查询地址，不在 HTTP 事务里等待长任务。

### 1.1 事务入队与可靠交接

1. 命令处理器创建 `UnitOfWork`，按调用者、资源范围和幂等键登记命令并核对 `request_digest`（同键异摘要拒绝）。
2. 参与命令的领域服务共用同一 SQLAlchemy 短事务写入业务状态、`EventLog`、必要 `Outbox` 和 `WorkflowBinding`，不各自 `commit`。
3. 同一事务内调用 `DBOSClient.enqueue_in_transaction`（异步 SQLAlchemy 经验证的 `run_sync` 桥接，普通 `enqueue_async` 不加入当前事务），传入稳定 `workflow_name`、`application_name`、`workflow_id` 和 `queue_name`，外层统一提交或回滚。
4. Desktop 同步和外部通知走 Outbox + 稳定 `event_id`。DBOS 对重复 `workflow_id` 的去重仅作辅助，平台层始终以持久命令去重表和请求摘要比对为准；`WorkflowBinding` 只记业务与工作流关联，不复制第二套调度状态机。

### 1.2 启动与最小部署

`hub-api` 与单个 `hub-worker` 分进程部署、共用同一 Hub 数据库。Worker 启动前核验数据库迁移头、应用版本、安装进程锁、定时计划与存量未终结工作流绑定，通过后调用 `DBOS.launch` 注册队列与定时计划并输出 `ready`。常规重启由服务管理器确认旧进程退出后拉起同版单 Worker；恢复旧数据库备份必须走 [D05 §9](05-security-sync-operations.md#9-备份与旧控制面恢复) 的 `recovery` 隔离模式。

### 1.3 业务对象与执行身份映射

| 对象 | 工作流映射 | ID 连续性 |
| --- | --- | --- |
| `Task` / `DeploymentAnalysis` / `IncidentInvestigation` | 长期或独立业务对象，不绑常驻工作流 | 分别以 `task_id`、`analysis_id`、`incident_id` 贯穿全周期 |
| `AgentSession` | 长期连续会话树节点，历史、输入队列与脱敏工具 IO 存业务表 | 主会话与子会话各自保持连续上下文；内部 `AgentRun` 另记 |
| `AgentRun` | 内部单次调度工作流（`agent_runtime.advance.v1`） | 崩溃恢复沿用原 Run；等待外部条件或用户续聊后新建 Run |
| `Operation` | 登记在 `engineering_operations` 的独立外部执行意图 | 重发、查询和接管沿用原 `operation_id`；本机应急恢复另建关联 Operation |
| `Deployment` | Hub 提交、查询、授权和核对引用同一计划与 Operation | 远端步骤只在 Remote Agent 本地推进 |
| `WorkflowBinding` | 业务对象到 DBOS `workflow_id` 的关联 | 允许保留历史绑定，不复制调度状态 |

长期等待存业务表 `WaitCondition`；部署待审批只存业务记录，批准事务再入队。远端监督工作流按限时窗口轮询，窗口到期写入待观察条件由定时/事件触发下一次查询，不因观察超时中止部署或提前释放资源。

### 1.4 跨层身份与幂等规则

框架自动生成的 run ID、tool-call ID 或消息 ID 变动不会催生新的业务 `Operation`。跨层稳定 ID 沿用与新建规则如下：

| ID 字段 | 沿用同一 ID 的场景 | 生成新 ID 的场景 |
| --- | --- | --- |
| `command_id`（含幂等键） | 同一调用者、作用域和幂等键下摘要一致的重发 | 新业务命令；同键异摘要报冲突 |
| `run_id` | 同一 `AgentRun` 崩溃恢复重放 | 等待结束后开启新一轮 |
| `workflow_id` | 同一 `WorkflowBinding` 与推进修订的重放 | 新推进修订或独立流程 |
| `operation_id` | 查询、重发、恢复与等价意图重试 | 执行意图本身变更 |
| `attempt_id` | 查询、恢复或重复确认同一次物理尝试 | 核对确认需新起物理尝试 |
| `operation_id + step_id` | 同一 Operation 下具名步骤的重复投递 | 新 Operation 或新步骤 |
| `grant_id` | 重发或查询同一许可 | 旧许可失效且确认步骤未启动后签发的新许可 |
| `event_id` | 同一业务事件重投 | 新业务事件 |
| `reservation_id` / `adjustment_id` | 同一预留交接/查询及单次调额重发与核对 | 旧预留确认结束后的新预留 / 新一次调额 |

幂等键按调用者与资源范围隔离。收到命令先验当前权限，再查去重表：同键同摘要直接返回原结果（不因业务版本已加 1 报冲突）；同键异摘要拒收；新键提交已完成 `Task` 按 [D01 §2.1](01-domain-collaboration.md#21-首条链路的-task-完成条件) 直接返回原报告。资源预留初始 `request_digest` 不可修改，在线调额另用 `adjustment_id` 与调整摘要。

请求摘要采用 `cloudhelm-jcs-sha256-r1`（RFC 8785 JCS UTF-8 序列化后算 `sha256:` 小写十六进制，详见[身份认证与操作权限方案](../decisions/identity-and-permissions.md)）：包含摘要算法与 schema 版本、caller、scope、target、命令类型、补全默认值后的规范正文与精确版本引用（密钥只放版本引用，禁明文或哈希），拒绝重复键、`NaN`/`Infinity` 与整数越界（超过 `±(2^53-1)` 用规范十进制字符串），区分字段缺省与传入 `null`。去重记录在操作仍运行、等待、被恢复引用或停止不明期间严禁清理。

## 2. 操作、尝试与步骤

- `Operation`：只读业务执行意图（`operation_id`、`idempotency_key`、`kind`、`owner_kind`、`owner_id`、`request_digest`、`scope`、`target`、`authorization_ref`、`deadline`、状态）。
- `ExecutionAttempt`：执行器的一次真实尝试（`attempt_id`、`operation_id`、`hub_incarnation`、`resource_generation`、`executor_id`、起止时间、结果）。
- `StepExecution`：按 `operation_id + step_id` 唯一的具名步骤记录（`input_digest`、状态、前后置证据、尝试引用），DBOS 内部 step 序号不能替代 `step_id`。
- `ProcessBinding`：绑定 `attempt_id`、`step_id`、容器/进程组 ID、启动标记、资源预留与最后查询时间。

普通重放沿用原 Operation 和尝试；仅在核对确认需新起物理尝试时新建 `ExecutionAttempt` 并递增目标资源 `resource_generation`。

## 3. 状态与结果

`Operation` 状态为 `queued`、`running`、`cancel_requested`、`needs_reconciliation`、`succeeded`、`failed`、`cancelled`。具名步骤状态与恢复策略：

| 步骤状态 | 含义 | 恢复处理 |
| --- | --- | --- |
| `planned` | 尚未写执行意图到账本 | 校验条件后可执行 |
| `started` | 意图已落盘，副作用可能已开始 | 必须先查实际状态 |
| `succeeded` | 后置条件与结果已保存 | 直接复用，不重跑 |
| `failed` | 已确认失败与已知影响 | 按工具重试分类决定 |
| `unknown` | 无法确认实际影响或账本可信性 | 阻塞冲突资源，转核对或人工介入 |
| `cancelled` | 已确认未开始或已停止并记清影响 | 取消后需另行决策是否回滚 |
| `skipped` | 因前置失败等原因跳过 | 记明原因，不标成功 |

## 4. 本地持久执行记录

Runner 与 Remote Agent 在本地维护开启同步落盘的 SQLite 事务账本，持久化操作、计划摘要、已接受许可、资源版本号、步骤意图与结果、本机维护锁定及应急交还记录。执行任何带副作用步骤前，必须先在本地账本写入 `intent` 再拉起进程并记录进程组/容器 ID；崩溃恢复结合账本与实机进程/数据库核对。数据库迁移启动前先查业务库迁移表和执行锁，成功与否以目标库实际版本和后置检查为准。本地账本盘空间不足时直接拒启新变更；断网期间缓存待补报结果，重连按 `operation_id` 幂等补报。

## 5. 租约、版本号与接管

系统分开管理 DBOS 调度、`resource_generation`（拒绝旧控制者迟到命令）与物理进程占用。每次下发命令携带已注册 `hub_incarnation` 和递增的 `resource_generation`；执行器持久化见过的最高版本号并对冲突资源加本地锁。递增 `resource_generation` 不会自动杀死旧进程，也不能绕过本机维护锁定。

标准接管顺序：
1. 在领域层将相关 Operation 与资源标为待核对，阻断冲突资源新操作；
2. 查询执行器本地账本、宿主机真实进程/容器与目标资源现状；
3. 已结束则补记结果，仍在运行则继续观察或按安全点停止；
4. 确认旧进程退出并记清影响与步骤位置后，再复核当前权限、期限和资源，为新尝试分配新版本号。

确认旧占用彻底解除前，对应 `ResourceReservation` 保持 `orphaned` 或 `reconciling`，不释放给新任务；无关资源照常运行。

## 6. 队列分工与并发原则

DBOS 是唯一持久调度引擎，由 API 和领域服务通过 SDK 入队，单 `hub-worker` 消费全部 **10 条队列**与 **6 项定时调度**。完整队列清单、承载工作流、并发上限、定时周期与数据保留窗口统一维护在[Hub 开发与维护 §2](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)，本文明确调度隔离原则：

- **控制与运维隔离**：`control`（任务控制与部署推进）、`external_probes`（机外秒级探针）、`notifications`（告警投递与升级）与 `maintenance`（预览巡检、回复超时与数据保留清理）各自独立队列，防止慢构建、慢模型或慢探针饿死取消、许可、通知和维护任务。
- **防父子死锁与物理限额**：长期等待存业务表，不常驻 `orchestration` 或 `models` 队列；组合任务用一份父级物理预留覆盖全部子进程。队列槽只控调度并发，真实物理并发受 [D03 §4.2](03-workspace-build-resources.md#42-共享宿主资源池与计量) 的宿主机 `resource_pools` 硬上限约束。
- **模型队列并发与逐笔校验**：`models` 队列默认并发为 `4`，可通过 `CLOUDHELM_WORKER_MODEL_CONCURRENCY` 在 `1～16` 范围内调整（同步放大内部执行线程数），支撑主会话与多个子 Agent 真正并行运行。并发放开后，每次真实模型请求仍须在出站前独立校验权限、取消状态与预算；紧急优先级只调整已就绪任务排队顺序，严禁拆分额外物理并发槽突破宿主机容量上限。
- **实时通知唤醒**：Worker 订阅 PostgreSQL 频道 `cloudhelm_agent_inputs`，API 写入或修改 `agent_session_inputs` 时实时通知运行中的步进循环，空闲期不占数据库连接。
- **同环境串行与统一锁序**：同一目标环境部署由环境执行锁串行，申请多个物理资源按统一顺序加锁，拿不到则整体回退等待。

## 7. 超时、暂停、取消与完成收尾

协议 `deadline` 拆分为“允许开始的最晚时间”和“启动后最大运行时长”。模型超时不会自动取消已在跑的外部工具；暂停仅停派新工作，已跑步骤在安全点退出；取消由执行器查停并返回“未开始”“已停止且影响已知”“安全停止中”或“状态未知”，仅前两类可结束尝试。恢复暂停任务须由领域服务重查权限、依赖、预算与占用，禁止直接对外暴露 DBOS 原生 `resume`，已 `completed`/`cancelled` 任务不可重开。

### 7.1 Task 取消传播与独立控制流程

Task 取消终态见 [D01 §2.2](01-domain-collaboration.md#22-task-取消命令与终态判定)。取消命令与普通推进竞争同一 `Task` 版本；此后所有普通入口均校验最新 `control_revision`。

| 关联对象 | 收到取消请求后的处理 | 留存记录与约束 |
| --- | --- | --- |
| `Task` / `WorkItem` | 写取消字段并递增 `control_revision`，停新分配领取（仅限本 Task 的工作项） | 取消命令、操作者与版本号 |
| `AgentSession` / `AgentRun` | 级联停止主会话及全部派生子会话，取消待处理的 `agent_session_inputs`，停新推理和续接；运行中步进循环在安全点或流式中断点退出并释放工作区锁 | 保留历史、状态与费用 |
| `Operation` | 本 Task 拥有的沿原 `operation_id` 停止或核对；共享的只解引用；部署由 Deployment 自行管理 | 停止请求、执行器上报与后置核对；不明继续阻塞 |
| `WaitCondition` | 关闭本 Task 自动续接 | 迟到结果仅追加存档 |
| `ResourceReservation` | 保持反映真实物理占用，不因取消提前释放 | 依未启动作废或退出/磁盘回收证据分维释放 |
| `Deployment` | 维持自身状态机与权限，不触发生产停机或回滚 | 独立留档 |

取消后的独立控制权限仅允许对原操作做查询、安全停止、后置核对与归档；如需回滚或补偿须另申请对应权限。Hub 与执行器间预留确认一律按原 `reservation_id` 反查：只有拿到执行器在同一启动锁和本地账本中写入的 `closed_unstarted` 永久作废记录，才能按未启动释放进程配额；已启动须确认整个进程组退出，磁盘按 [D03 §4.4.1](03-workspace-build-resources.md#441-分维释放与磁盘保留) 单独核对。

### 7.2 Task 完成关闭与在途执行收尾

Task 完成业务条件见 [D01 §2.1](01-domain-collaboration.md#21-首条链路的-task-完成条件)。提交完成前必须在事务外核对所有可能影响交付、工作区或完成依据的写 `Operation`（含排队、丢响应与 `unknown`），并把已结束/停止操作的影响送去重判证据有效性。

要证明操作“从未启动”并阻止迟到重投，执行器须与正常启动竞争同一把本地资源锁：拿锁后核查账本与进程组，若已拉起则转去停止核对；确未启动则在本地账本持久化永久作废记录（绑定 `operation_id`、`attempt_id`、`step_id`、执行器 ID、版本号与 `control_revision`），重启后依然有效。执行器失联、账本损坏或响应不明时持续阻塞完成。若作废已落盘但后续完成事务因竞争失败，作废记录保留不撤销，重做须发新业务命令。

任务完成后：已在跑的 Run 仅可落库本轮历史、费用和工具结果，不可再发新写动作或排下一轮；迟到的 Operation 上报只按 `operation_id` 去重归档，不改写完成报告；等待唤醒与完成事务竞争同一版本；独立的人工测试、`Release`、`Deployment` 与 `Incident` 及独立清理/费用对账按各自权限继续。

## 8. 保留窗口与清理

首次安装进入运行前中断的手动清理见 [D04 §9.4](04-release-deployment.md#94-首次安装启动前的手动收尾)。去重记录与作废标记保留期覆盖命令可接受窗口、最大重试时长和时钟偏差；过期命令禁止重放，也不允许借清理去重表重跑旧命令。

`hub-worker` 在 `maintenance` 队列定时运行 `operations.data_retention.v1`，通过 DBOS 官方接口清理超期终态工作流并分批清理高频业务表（默认窗口参数清单见[Hub 开发与维护 §2](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)），清理 `sync_dispatch_events` 时同事务推进 `sync_streams.retained_from`。未完成、`unknown`、未确认停止、被业务或恢复流程引用的记录及 Task 唯一完成报告均受保护不被清理。目标机重装或账本丢失时必须生成全新 `executor_instance_id`，重连先扫宿主机存量资源再由恢复流程决定下一步。

## 9. 工具恢复分类

| 工具类别 | 允许的恢复策略 | 禁止行为 |
| --- | --- | --- |
| 纯只读查询 | 带限额重试并标观测时间 | 把过期缓存当当前状态 |
| 确定性文件/容器创建 | 按稳定 ID 和输入摘要查询，一致则复用 | 同名异输入时直接覆盖 |
| 构建任务 | 查已有 `BuildRun` 与进程，确认结束后再按预算发起新尝试 | 丢响应直接再起一次构建 |
| 外部 CI | 按提供方关联 ID 反查，查不到转人工 | 查不清时盲目重跑 |
| 部署与配置变更 | 按计划起始状态和步骤账本核对 | 拿过期计划改已变化环境 |
| 数据库迁移与恢复 | 看目标库迁移表、锁、后置检查或人工核对 | 仅因未收到上层返回就重跑迁移 |

## 10. 协议实现与验证

执行协议模型维护在 `packages/contracts/{execution,nodes,deployments}/` 及 `packages/contracts/openapi/{hub,remote,runner}.json`，至少包含 `schema_version`、`operation_id`、`attempt_id`、`step_id`、`scope`、`target`、授权引用、`incarnation`、`generation`、输入摘要和期限字段，消息来源真实性与完整性由双向认证传输层保障。对应专项验收见 [D06 §2.2、§16](06-implementation-validation.md)。

## 11. 工作流重放与实时执行校验

工作流主函数只写确定性编排，所有模型、数据库、时间、Git 和网络 I/O 均封装在 step 中。重放时已完成 step 直接复用结果；每次真正发起新副作用或重试前，Hub 必须重查当前权限、归属对象实时状态与 `control_revision`、恢复隔离状态、预算、资源预留和计划起点；执行器拉进程前再次核验版本号、启动资格、永久作废记录与维护锁定。清理和核对走独立控制工作流，不依赖被取消主流程的 `finally`。

## 12. 当前版本与工作流恢复

软件版本、DBOS/PydanticAI SDK 版本、业务迁移头、工作流 `application_version` 与接口协议各自独立管理，现行精确基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)和 [pyproject.toml](../../pyproject.toml)。

各端保持同版配对，Hub 业务表经线性 Alembic 迁移脚本管理初始化与增量升级。协议、队列清单、定时计划或数据库版本不匹配时，启动前检查（`modules/workflow/preflight.py` 与 `database/readiness.py`）直接拒绝启动，并在库版本落后时提示运行 `database.manage upgrade`。修改工作流步骤前先停新任务并核对运行中操作，不将旧检查点交给不兼容代码重放。

单 worker 崩溃由服务管理器重启同版进程自动恢复；工作流恢复、重试、fork 与 rewind 仅经平台授权入口并先核对原 Operation 与物理占用，不可用于绕过已执行步骤、审批或审计。旧备份恢复须在 `DBOS.launch` 前走 [D05 §9](05-security-sync-operations.md#9-备份与旧控制面恢复) 隔离核对。

### 12.1 SDK 集成、步进循环与检查点约束

Agent 执行引擎采用“**外层 Turn Loop + 内层 PydanticAI `agent.iter()` 步进循环**”两层结构，替换黑盒式单次调用：

1. **步前准入核对**：每一步开始前在短事务内校验当前用户权限、对象状态、`control_revision` 取消标记与剩余预算，不通过则立即停步。
2. **流式推理与实时指标采集**：经 `ObservedSSEStream` 建立流式请求，同时监听取消信号与 `cloudhelm_agent_inputs` 的立即打断引导信号；收到首个思考或正文分片时记录 `first_token_at`，流式期间的心跳指标仅在内存更新、不高频写库打断文本合并；流结束后计算并持久化最近一次精确请求明细（`ttft_ms`、`generation_ms`、`output_tps`、`context_tokens`、`context_window_tokens` 与输入/缓存/输出 Token）到 `agent_sessions`，并与跨 Run 聚合的会话累计 Token 消耗分开呈现。
3. **步间引导与自动压缩**：每次工具返回后，步间钩子拉取 `agent_session_inputs` 中待处理的 `steer` 消息直接注入对话历史（若勾选 `interrupt_streaming=true` 且当前无在途工具，则直接中止当前流式输出、保留已完成历史并转入新引导）；同时执行无进展循环检测，并在历史接近 `context_window_tokens` 的 80% 或 4 MiB 存储上限时先剥离重复 `instructions` 与早期思考签名、优先裁剪超长工具输出并按迟滞余量原地压缩发给模型的历史（不动 `agent_session_turns` 展示记录）。
4. **结尾排队衔接**：当前推理自然停下前检查 `agent_session_inputs` 中待发的 `queue` 消息，若存在则在同一 Turn Loop 协程内连续消费；收尾短事务再次核查刚刚到达的待发输入，确保不漏唤醒。

内置/外部工具、流式回调与自动重试均须保证出站前实时鉴权与预算校验，流式事件不反向改写业务状态。工作流采用 `DBOSPortableJSONSerializer`，检查点只存脱敏后的精简状态与工程引用，完整对话、工具 IO 与大输出存业务表或制品存储，凭据仅在具体执行步骤内部按引用解密。

DBOS 官方参考：[架构与恢复](https://docs.dbos.dev/architecture) · [Python 接入](https://docs.dbos.dev/python/integrating-dbos) · [事务入队](https://docs.dbos.dev/python/reference/client#enqueue_in_transaction) · [队列并发](https://docs.dbos.dev/python/tutorials/queue-tutorial) · [持久通信](https://docs.dbos.dev/python/tutorials/workflow-communication) · [工作流管理](https://docs.dbos.dev/python/tutorials/workflow-management) · [代码升级](https://docs.dbos.dev/python/tutorials/upgrading-workflows)。
