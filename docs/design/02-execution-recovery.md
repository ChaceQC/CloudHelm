# 02 可靠执行与恢复协议

> 文档版本：v4.13.0
> 对齐总体设计：v4.13
> 修订日期：2026-12-26
> 状态：设计说明；实际开发进度与验收结果见[项目进度](../../PROJECT_PROGRESS.md)。
> 待验证重点：故障处理与恢复范围。

部署分析（`analysis_id`）与故障调查（`incident_id`）已脱离开发 `Task` 独立运行：发起与取消命令分别在同一短事务内写入自身的分析/调查记录、会话、Run、事件及 DBOS 入队，不创建开发任务或 `WorkItem`。采纳部署建议另用项目命令，核对原分析、当前源码和选择后登记唯一决定；相同幂等键返回原结果，内容不同则拒绝。取消分析或调查只阻止该对象下的新模型请求与工具调用，恢复时先查原 Run 和费用记录。

核对部署许可和恢复结果时，以批准计划中实际列出的步骤及其前置条件为准。无库计划在运行输入检查之后直接更新服务，恢复查询不等待迁移记录。

[返回文档索引](README.md)。资源预留见 [D03](03-workspace-build-resources.md)，部署协议见 [D04](04-release-deployment.md)，旧备份恢复见 [D05](05-security-sync-operations.md)。

## 1. 责任与共用范围

平台用 DBOS Python（`3.2.0`）作为唯一持久工作流底座。领域服务决定业务动作能不能做以及执行结果代表什么；平台代码写 workflow 和 step，DBOS 负责队列、检查点、等待、定时和重放；`tool_gateway` 检查当前权限、参数和审批；执行器（Runner / Remote Agent）在隔离环境里跑真实命令并维护本地账本。

|组件|接入方式|职责范围|
|---|---|---|
|`hub-api`|FastAPI + DBOSClient|鉴权、受理业务命令、同事务入队、查询与预览代理；不调 `DBOS.launch`，不跑工作流|
|`hub-worker`|单个 DBOS 应用进程|注册并运行各领域工作流和 step，消费 10 条队列调用领域服务；不直接跑生成的业务代码|
|PostgreSQL|同一个库里的 `cloudhelm` 业务 schema 与 `dbos` schema|分别存业务状态和 DBOS 记录（同一实例里的两个不同库无法共用一个事务）|
|Runner / Remote Agent|平台执行协议|管理真实进程、物理资源、本地账本和资源版本号；不持有 Hub 数据库凭据|
|Conductor|默认不部署|未来扩展多 worker 故障转移时的可选组件，引入前需单独评估资源和安全|

业务工作流定义在 `projects`、`collaboration`、`agent_runtime`、`workspaces`、`sandboxes`、`integration`、`delivery`、`operations` 各自模块里；公共 `workflow` 层只负责 DBOS 接入、`WorkflowBinding`、版本注册、自动衔接注册与恢复前检查。`hub-worker` 只是统一注册和运行的进程，不把所有业务逻辑塞进公共层。

工作流、队列和步骤记录统一通过 DBOS 官方接口管理，不再自己造任务领取表、调度续租和重放引擎，也不直接手改 DBOS 内部表。增加远程 Runner 只扩物理执行能力，不会拉起新的 DBOS worker。

开发 Runner 和 Remote Agent 共用同一套操作 ID、步骤账本、查询、取消和版本号协议，但能力集完全分开。带外部副作用或需要独立恢复的长任务用 `Operation` 并统一登记在 `engineering_operations`；普通只读查询走限时步骤，业务状态修改走幂等领域命令。HTTP API 在短事务里落库并入队，提交后立刻返回业务 ID 和查询地址，绝不在 HTTP 事务里等长任务。内部工具可直接进程内调用，不必全部包成外部 MCP 服务。

### 1.1 事务入队与可靠交接

1. 应用命令处理器（见 D01 §1.1）创建 `UnitOfWork`，在业务 schema 中按调用者、资源范围和幂等键登记命令并比对 `request_digest`；同一个幂等键传了不同内容直接拒绝。
2. 参与命令的所有领域服务共用同一个 SQLAlchemy Connection/Session 短事务，写入业务状态、`EventLog`、必要的 `Outbox` 和 `WorkflowBinding`，各服务不单独 `commit`。
3. 在同一事务里调 `DBOSClient.enqueue_in_transaction`，传入稳定的 `workflow_name`、`application_name`、`workflow_id` 和 `queue_name`，最后由外层统一提交或回滚。回滚后业务写入和入队记录一起消失。
4. 事务提交后再去查询或等待结果，不能在事务里等 worker。异步 SQLAlchemy 使用经验证的 `run_sync` 桥接（普通的 `enqueue_async` 不会加入当前事务）。

这种原子性只在同一个 PostgreSQL 库内成立。如果以后要把业务表和 DBOS 表拆成两个库，必须改用事务 Outbox + 稳定 `workflow_id` 交接并更新本文档。Desktop 事件同步和其他外部系统通知仍走 Outbox。

DBOS 对重复 `workflow_id` 返回已有执行的机制，不能代替平台层的请求摘要比对。`WorkflowBinding` 只记录业务对象、流程类型、推进修订、`application_name`、`workflow_id`、`request_digest` 和代码版本关联，不维护 `lease_until` 或镜像调度状态机。

### 1.2 启动与最小部署

DBOS 作为 Python 依赖打进 `hub-worker`，FastAPI 和 worker 在同机分进程部署、共用同一个 Hub 数据库。所有工作流和步骤必须在 `DBOS.launch` 之前加载；启动前先检查 schema、应用版本、安装锁与运行模式，`launch` 后注册 10 条队列与定时维护计划并报就绪。API 进程统一管理 `DBOSClient` 生命周期，不为单次请求临时建连接池。

常规重启由 systemd 或容器管理器在确认旧进程退出后拉起单个 worker，不另写租约去抢 DBOS 流程。DBOS 自动恢复要求检查点完整、代码版本兼容且通过恢复前检查。恢复旧数据库备份绝不能走常规启动入口，必须走 D05 的恢复隔离流程。

### 1.3 业务对象与执行身份映射

|对象|工作流映射|ID 连续性|
|---|---|---|
|`Task`|长期业务目标，不绑常驻工作流|`task_id` 贯穿整个协作周期|
|`DeploymentAnalysis` / `IncidentInvestigation`|独立分析或调查记录，不绑开发 `Task`|分别以 `analysis_id` / `incident_id` 贯穿分析或排查与计费周期|
|`AgentSession`|长期会话，历史和等待存在业务表|多个 Run 共用同一个 Session；PydanticAI 的内部 `run_id` 单独记录|
|`AgentRun`|一轮限时工作流（`agent_runtime.advance.v1`）|进程崩溃恢复原 Run；等等待条件解除后再继续则建新 Run|
|`Operation`|一次独立的外部执行意图（登记于 `engineering_operations`）|重发、查询和接管沿用原 `operation_id`；新的本机恢复另建关联 Operation|
|`Deployment`|Hub 的提交、查询、授权和核对都引用同一个部署计划和 Operation|远端步骤只在 Remote Agent 本地推进，Hub 不逐步下发|
|`WorkflowBinding`|业务对象到 DBOS `workflow_id` 的关联记录|一个对象可以有多条历史绑定，不复制调度状态|

长期等待存在 D01 的 `WaitCondition` 里。部署待审批时只存业务记录，批准事务才把提交工作流入队。远端部署期间，Hub 用限时监督工作流轮询；单次观察窗口到期后写入待观察条件，由 DBOS 定时或事件触发下一次查询，绝不因为观察超时就中止部署或释放物理资源。

### 1.4 跨层身份与幂等规则

业务命令、领域对象、DBOS 工作流和执行器之间传递下表中的稳定 ID。框架自动生成的 run ID、tool-call ID 或消息 ID 只在框架内关联，它们变了不会催生新的业务 `Operation`。

|ID 字段|沿用同一 ID 的场景|生成新 ID 的场景|
|---|---|---|
|`command_id`（含幂等键）|同一调用者、资源范围和幂等键下，请求内容一致的重发|新业务命令；同幂等键但请求内容不同直接报冲突|
|`run_id`|同一个 `AgentRun` 崩溃恢复重放|等待结束后开启新一轮推进|
|`workflow_id`|同一个 `WorkflowBinding` 和推进修订的重放|新的推进修订或独立流程|
|`operation_id`|查询、重发、恢复及相同意图重试|执行意图本身发生变化|
|`attempt_id`|查询、恢复或重复确认同一次物理执行尝试|核对确认后确实需要新起一次物理尝试|
|`operation_id + step_id`|同一 Operation 内同一个具名步骤的重复投递|新 Operation 或新步骤|
|`grant_id`|重发或查询同一份许可，返回上次接受结果|旧许可失效且确认步骤未启动后，为同一 Operation 和 `step_id` 签发的新许可|
|`event_id`|同一业务事件的重复投递|新业务事件|
|`reservation_id`|同一资源预留的交接重试、查询、恢复以及 D03 允许的在线调整|原预留确认结束后申请的新预留|
|`adjustment_id`|D03 §4.3 定义的同一次配额调整的重发、查询或核对|新的配额调整|

幂等键按“调用者 + 业务资源范围”隔离。收到命令时先验当前权限，再在事务里登记调用者、`scope`、幂等键和请求摘要：
- 幂等键和请求摘要都一致：直接返回原来的 `command_id`、关联引用和上次结果（不因为上次提交已经让业务版本加 1 就报版本冲突，也不会再跑一次副作用）；
- 幂等键相同但摘要不同：直接报幂等冲突，不覆盖原记录；
- 新幂等键提交到已 `completed` 的 `Task`：按 D01 §2.1 直接返回原完成报告。

进程内存缓存和 DBOS 自身的 `workflow_id` 去重都不能代替这张持久去重表。

资源预留创建时的初始 `request_digest` 不可修改。在线调额命令 `adjust_reservation`（见 D03 §4.3）使用独立的 `adjustment_id`、调整摘要和预期预留版本，沿用原 `reservation_id`，不会被误判成改写了初始创建请求。

请求摘要按版本化的规范化规则计算：先用对应 schema 校验请求、补齐默认值，再把所有引用解析到精确版本。参与摘要的内容包括：摘要算法版本、请求 schema 版本、调用者、`scope`、`target`、命令类型、规范化正文，以及制品、配置、`InputSet` 的 ID 和精确版本或摘要。密钥只放版本引用，明文绝不进摘要输入、去重表、事件或 Outbox。

规范化 JSON 按 RFC 8785（JCS）编码成 UTF-8 字节：
- 对象键排序，数组顺序不变；
- 无默认值的可选字段区分“没传”和“传了 `null`”；有默认值的先补默认值，仅在 schema 允许时保留传入的 `null`；
- 有限数值按 JCS 序列化，`-0` 归一为 `0`；JSON 整数限制在 `-(2^53-1)` 到 `2^53-1`，超大整数或高精度小数用十进制字符串（禁科学计数法和正号，除 `0` 外无前导零，去掉多余尾随零和末尾小数点，`-0` 归一为 `0`；若尾随零有含义则由 schema 规定精度或单设字段）；
- 拒绝重复对象键及 `NaN`/`Infinity`；
- 最终摘要为 `sha256:` + 小写十六进制 SHA-256。升级摘要规则时递增算法版本号并通过能力协商生效。

去重记录和请求摘要必须持久保存，保留期覆盖命令可接受窗口、最大重试周期和允许时钟偏差。还在执行、等待、被恢复流程引用或停止状态不明的记录，一律不能清理。清理 DBOS 引擎历史时也不能误删平台去重所需的记录。

## 2. 操作、尝试与步骤

|对象|核心字段|作用|
|---|---|---|
|`Operation`|`operation_id`、`idempotency_key`、`kind`、`owner_kind`、`owner_id`、`request_digest`、`scope`、`target`、`authorization_ref`、`deadline`、状态|一次只读的业务执行意图，登记在 `engineering_operations` 并明确归属对象|
|`ExecutionAttempt`|`attempt_id`、`operation_id`、`hub_incarnation`、`resource_generation`、`executor_id`、起止时间、结果|执行器承担的一次真实执行或接管尝试|
|`StepExecution`|`operation_id`、`step_id`、`input_digest`、适用资源、状态、前后置证据、尝试引用|执行器本地账本里的具名步骤记录，Hub 存上报汇总|
|`ProcessBinding`|`attempt_id`、`step_id`、容器/进程组 ID、启动标记、资源预留、最后查询时间|本地真实进程与持久化记录的对应关系|

DBOS 身份和真实执行身份严格分开：`workflow_id` 和 step 检查点只标识平台工作流走到哪一步，`operation_id`/`step_id` 标识远端业务操作和具名步骤，`attempt_id` 标识具体一次物理尝试。DBOS 的 step 序号不能充当远端 `step_id`。普通重放沿用原 Operation 和尝试；只有核对确认确实要重起物理执行时，才新建 `ExecutionAttempt` 并递增目标资源的 `resource_generation`。

`StepExecution` 以 `operation_id + step_id` 唯一，重试不能靠换步骤名绕过去重。不同尝试以追加方式留痕，不覆盖已经确认成功的步骤记录。

## 3. 状态与结果

`Operation` 状态有：`queued`、`running`、`cancel_requested`、`needs_reconciliation`、`succeeded`、`failed`、`cancelled`。部分服务更新属于 `Deployment` 业务结果，底层 `Operation` 同步带回各步骤状态和失败原因。

|步骤状态|含义|恢复处理|
|---|---|---|
|`planned`|还没写执行意图到账本|校验条件后可以执行|
|`started`|执行意图已落盘，副作用可能已经开始|先查实际状态，不能当成没跑过|
|`succeeded`|后置条件和结果已保存|直接复用结果，不重跑|
|`failed`|已确认失败和已知影响|按工具重试类型决定能不能重试|
|`unknown`|无法确认实际影响|转入状态核对或人工介入|
|`cancelled`|已确认没开始或已停止，并记清已产生影响|不代表回滚了之前改过的内容|
|`skipped`|因前置失败等明确原因跳过|记下原因，不标成功|

每种执行工具都要声明查询方式、重试类别、取消方式、超时上限、输出截断上限和补偿能力。只有完好可信的执行器本地账本里查不到记录时，才能判定“未执行”；账本丢了或坏了不能这么猜。

## 4. 本地持久执行记录

Runner 和 Remote Agent 在本地维护持久账本（首版用开启合适同步落盘参数的 SQLite 事务），记录收到的操作、计划摘要、已接受的步骤许可、资源版本号、步骤状态和执行结果。本机维护锁定、应急授权使用记录和交还进度也存在这里，重启不丢。账本独立于业务容器临时文件系统，不存模型上下文和明文密钥。

跑任何带副作用的步骤前，执行器必须先在本地账本写入执行意图（intent），再拉起进程并记下容器或进程组 ID；跑完后做后置检查、存结果，最后上报 Hub。因为写账本和拉进程之间存在崩溃窗口，恢复时必须结合容器/进程组 ID 和实机检查一起核对，不能凭本地账本就宣称端到端 exactly-once。

数据库迁移启动前先查业务库自己的迁移表和执行锁。支持事务的迁移尽量在同一事务里提交结构变更和版本号；非事务迁移必须有可核对的分步标记和人工恢复说明。迁移是否成功要看目标库实际版本和后置检查，不能只看 Remote Agent 的顶层返回。

本地账本所在磁盘空间不够时，执行器直接拒绝启动新变更，绝不先干活再补账。断网期间把待上报的结果缓存在本地账本里，连上后按 `operation_id` 和结果 ID 幂等补报。

## 5. 租约、版本号与接管

系统分开管理三个概念：DBOS 内部管工作流的领取与恢复；`resource_generation` 用于拒绝旧控制者发来的迟到命令；物理进程占用反映旧进程是不是还在改真实资源。DBOS `application_version`、`ConversationEpoch`、`hub_incarnation` 和 `resource_generation` 各自独立。

每次下发命令都带已注册的 `hub_incarnation` 和递增的 `resource_generation`。执行器只认当前获准的 `hub_incarnation`，并持久化每个资源见过的最高 `resource_generation`。就算版本号相同，也要比对 `operation_id` 和请求摘要，防止被别的操作冒用。

把 `resource_generation` 加 1 不会自动杀掉正在跑的旧进程。执行器对冲突资源加本地锁，哪怕收到更高版本号的新命令，也必须先查旧进程状态——比如正在跑的数据库迁移，不能光靠拒收旧响应就当它可以重入。

标准接管步骤如下：

1. 把相关 `Operation` 和资源标成待核对，在领域层阻止冲突资源启动新操作（不手改 DBOS 表）。
2. 查执行器本地账本、宿主机真实容器/进程组和目标资源现状。
3. 旧操作已经跑完就补记结果；还在跑就继续观察，或在安全点发停止指令。
4. 确认旧进程停了、记清已产生的影响和步骤位置后，再决定剩下步骤能不能继续。
5. 重新查当前权限、期限和资源条件，给新尝试分配新版本号，旧尝试记录原样留档。

确认旧占用彻底解除前，对应的 `ResourceReservation` 保持 `orphaned` 或 `reconciling`，不重新分配。执行器失联时，其他无关资源照常跑，只有冲突资源继续阻塞等待核对。

执行器本地锁只能串行化平台发起的操作，防不住管理员在机器外手动改 Docker 或数据库，这类外部改动靠前后置检查和漂移检测发现。触发本机应急接管时，必须先按 D05 写入持久维护锁定再核对旧操作；提高 `resource_generation`、重启 Hub、恢复 Hub 备份或换 `hub_incarnation` 都绕不过本机维护锁定，也不会自动停掉旧进程。

## 6. 领取、投递与并发

DBOS 是唯一持久调度引擎（`APPLICATION_NAME = "cloudhelm-hub"`、`APPLICATION_VERSION = "0.21.0"`、`DBOS_SCHEMA = "dbos"`），由 API 和领域服务通过 SDK 入队，worker 通过 SDK 消费，不自己造 `SKIP LOCKED` 轮询表或重试调度器。现行 `hub-worker`（见 `modules/workflow/version.py`、`modules/workflow/preflight.py` 与 `services/hub-worker/runtime.py`）统一注册并监听以下 **10 条队列**：

|队列名|承载工作流|并发限额与调度规则|
|---|---|---|
|`orchestration`|`collaboration.task_initial.v1`（任务启动与初始编排）|并发 `1`；长期等待放业务表，不常驻此队列|
|`control`|`collaboration.task_control.v1`（任务取消与控制核对）、`delivery.deployment_stage.v1`（部署阶段推进与步骤许可协调）|并发 `1`；保留独立配额，避免被工程或模型任务饿死|
|`autopilot`|`workflow.autopilot.v1`（跨模块自动衔接，覆盖开发、集成、发布、部署与故障自动处置）|并发 `1`；按对象与版本去重，单轮短步骤执行|
|`engineering`|`repositories.sync.v1`、`repositories.reconcile_push.v1`（定时推送核对）、`workspaces.operation.v1`、`workspaces.development_environment.v1`、`workspaces.preview.v1`、`builds.build.v1`、`integration.merge_queue.v1`、`integration.compose.v1`|并发由 `CLOUDHELM_WORKER_ENGINEERING_CONCURRENCY` 控制（默认 `2`，上限 `16`）；启动前须通过物理宿主 `ResourceReservation` 校验|
|`validation`|`integration.final_check.v1`（集成最终验收）、`releases.validate.v1`（发布前运行验证）|并发与 `engineering` 一致（默认 `2`，上限 `16`）；同样受物理宿主资源预留约束|
|`models`|`agent_runtime.advance.v1`（单轮 Agent 推进与真实模型调用，含 SDK 重试与请求预算校验）|默认并发 `1`（开启实验并行模型时为 `2`）；单次出站请求前逐笔校验权限与预算|
|`model_probe`|`agent_runtime.model_probe.v1`（无业务绑定的短时模型端点连通性探针）|并发 `4`，轮询间隔 `0.2s`；只读解密模型密钥并在事务外探测，不占常规模型队列|
|`external_probes`|`operations.external_probe.v1`（每 5 秒定时调度）与 `operations.external_probe_batch.v1`（按环境并发机外探测）|默认并发 `4`（上限 `16`，由 `CLOUDHELM_WORKER_PROBE_CONCURRENCY` 控制）；单环境超时不阻塞通知和维护队列|
|`notifications`|`operations.notifications.v1`（每 15 秒定时处理告警投递、渠道状态回查与超时升级）|并发 `2`；与探针采样和维护巡检隔离|
|`maintenance`|定时短批次维护：`workspaces.preview.maintenance.v1`（预览超时巡检）、`agent_runtime.reply_timeouts.v1`（回复超时标记）、`operations.data_retention.v1`（DBOS 终态工作流与高频业务表按保留窗口清理）|并发 `1`；通过 DBOS 定时计划分批运行，不为每条等待常驻工作流|

父流程等子任务时不能和子任务抢占重执行物理资源；组合任务用一份父级物理预留盖住全部子进程。队列限额只管调度槽，管不住已经拉起来的远端进程，最终能否运行仍以宿主机物理资源池（`resource_pools`）的实时容量为准。

Outbox 允许重复投递，消费端先去重再处理。PydanticAI 接入 DBOS 时保留对每笔真实模型请求的独立限流和预算检查，只给整个 `AgentRun` 限流不够用。

同一目标环境的部署靠 D04 的环境执行锁串行，跨环境共享的主机资源另做冲突检查。同时申请多个物理资源时按统一顺序拿锁，拿不到就释放已拿的预留退回等待，避免死锁。单 worker 用异步 I/O 跑模型和执行协议通信，阻塞操作放进有限线程池或独立进程，避免卡住控制请求和事件循环。

紧急修复优先级按 D03 §4.1 执行：优先级只调已就绪任务的排队顺序，最终能不能跑仍看物理资源预留。严禁拆成“普通队列 + 紧急队列”变相突破同宿主机物理容量上限。

## 7. 超时、暂停、取消与完成收尾

协议里的 `deadline` 拆成两个字段：“允许开始的最晚时间”和“启动后的最大运行时长”。签发端和执行端各自校对时间，时钟不可信就拒绝启动新变更，不擅自延期。

模型推理超时不会自动取消已经跑起来的外部工具。暂停任务只停派新工作，让正在跑的步骤到安全点退出；取消任务先记取消请求，由执行器查或停后返回四类结果之一：“未开始”“已停止且影响已知”“仍在安全停止中”或“状态未知”，只有前两类能结束这次尝试。

测试运行这类可中断进程，在宽限期后向整个进程组发停止信号；数据库迁移和数据恢复必须按工具规则安全处理，不能为了腾资源强杀进程后当成无影响。补偿操作作为单独的获批步骤记账，不擦除原失败记录。

`Task paused`、`Operation cancel_requested` 和 DBOS 工作流取消分属三层。必须先在业务事务里记暂停/取消意图并入队控制任务，由 `control` 队列驱动执行器停止或核对；取消主工作流不能顺带取消独立的清理和核对流程。

恢复已暂停的 `Task` 时，先由领域服务重查权限、依赖、预算和现有资源占用：没跑完的 Run 走平台封装的恢复入口，已结束 Run 且等待已满足就建新 Run；`completed` 和 `cancelled` 的任务绝不能通过恢复重开。DBOS 原生 `resume` 可能绕过队列限流，不直接暴露给用户。

### 7.1 Task 取消传播与独立控制流程

Task 取消的终态条件见 D01 §2.2。取消意图靠 `cancel_requested_at`、`cancel_requested_by`、`cancel_reason` 和递增的 `control_revision` 持久化，不新增状态枚举。取消命令和普通推进在同一 `Task` 版本上竞争；此后所有普通入口都要校验最新 `control_revision`，过期版本一律拦住。

取消按归属传播：本 Task 拥有的操作停或核对；引用的共享 Operation 只解除引用；独立 Deployment 保持自己运行，取消 Task 不动生产环境。

|关联对象|收到取消请求后的处理|保存的记录与结束判定|
|---|---|---|
|`Task` / `WorkItem`|写入取消字段并递增 `control_revision`，停新分配和领取。只取消本 Task 的 WorkItem，不动别的 Task（WorkItem 不设多 owner）|取消命令、操作者、前后 `control_revision`、归属关系；终态按 D01 §2.2 判|
|`AgentSession`|停止本 Task 下的新推理和续接，保留历史和取消原因|Session 归属、关闭的入口及版本号|
|`AgentRun`|未启动的取消调度；运行中的到安全点退出|原 `run_id`、已完成步骤、状态和费用；不为取消新建 Run|
|`Operation`|本 Task 拥有的沿原 `operation_id` 停止或核对；共享的只解引用；部署操作由 Deployment 自己管|原 `operation_id`、owner/consumer、停止请求、执行器上报及后置核对；结果不明继续核对|
|`WaitCondition`|关闭或抑制本 Task 的自动续接|关闭原因、条件 ID 和版本号；迟到结果只追加存档|
|`ResourceReservation`|继续反映真实物理占用，不因为取消请求就提前释放|`reservation_id`、关联 Operation/attempt、未启动作废标记或进程退出证据|
|`Deployment`|维持自身状态机和权限，不自动停机或回滚|原计划、审批、许可与执行记录独立留档|

取消后迟到的结果只追加到原记录存档，不能用来续接 Run、重开等待或解锁依赖。

取消后的独立控制权限只允许对指定对象的原操作做查询、安全停止、后置核对和归档，并记审计日志。如果要做数据库回滚、补偿或改配置，必须另申请对应动作权限，不能借取消权限或旧步骤许可顺手执行。停止、核对和归档走独立控制流程，不依赖被取消主工作流的 `finally` 块。

关于 Hub 与执行器之间的资源预留确认（池划分和容量公式见 D03 §4.2～4.4）：
- Hub 在原子预留事务里生成 `reservation_id`，连同 `operation_id`、`attempt_id`、执行器 ID、`hub_incarnation`、`resource_generation` 和初始请求摘要写入交接记录，后续交互一直用这个 ID。
- 执行器先在本地账本提交接受记录再返回确认；收到相同 ID 和摘要的重发直接返回上次确认；同 ID 但摘要、执行器、`hub_incarnation` 或 `resource_generation` 不一致的直接拒绝并转核对（在线调额走 D03 §4.3 独立入口）。
- Hub 丢了响应时按原 `reservation_id` 反查。只有拿到执行器在同一启动锁和本地账本里写入的“未启动且已永久作废”确认，才能按未启动释放进程配额（光没看到进程不算）。已启动的必须确认整个进程组退出，磁盘空间按 D03 单独核对回收；状态不明的一律继续占配额并阻挡冲突任务。

### 7.2 Task 完成关闭与在途执行收尾

Task 完成的业务条件见 D01 §2.1，本节说明执行器怎么核对以及完成后怎么拦住残余动作。绝不能把“取消了 DBOS 工作流”或“当下没看到进程”当成写操作已结束。

提交完成前，必须核对所有可能改动交付内容、工作区或完成依据的写 `Operation`（包括已受理但丢响应、排队中和结果不明的）。按原 `operation_id`、`attempt_id`、`step_id` 查询或安全停止；共享操作按 owner 权限处理，不能越权停别人的。已结束或已停止操作的实际影响要先送去重判证据有效性；只要有一项缺少可信的结束或作废证明，就直接阻止完成。

要确认一个操作“从未启动”并防止迟到的重试消息稍后再把它拉起来，执行器必须和正常启动流程抢同一把本地资源锁：

1. 拿锁后检查本地账本和进程组。如果正常启动先抢到锁并拉起了进程，就不能报告“未启动”，只能转去安全停止或核对。
2. 确认还没启动后，在本地账本写入一条永久作废记录（绑定 `operation_id`、`attempt_id`、`step_id`、执行器 ID、版本号、范围和 `control_revision`），再返回确认结果。
3. 作废记录一经落盘，以后再收到同一操作的重发、迟到消息或恢复重放，一律直接返回“已作废”，不再启动。记录在执行器重启后仍然有效，保留期覆盖整个重试窗口（见第 8 节）。

执行器失联、账本损坏、响应不明或范围对不上时，继续阻止完成；丢响应就按原 `operation_id` 重查，不重跑也不出第二份完成报告。

执行器的查询、停止和作废操作都在数据库事务外完成。进入完成短事务后，再复核一次版本号和受影响写操作集合（所有能新增写操作或改写入权的命令都和完成事务竞争同一条件更新）。如果执行器已经写入了作废记录，但随后的完成事务因为输入失效、取消或版本冲突失败了，这条作废记录继续保留，不自动撤销；以后要再做就走新的业务命令。

|任务完成后的残余场景|允许和禁止的行为|
|---|---|
|正在跑的 Run / 模型请求|未启动的不再跑；已在跑的只能把本轮请求的历史、费用和工具结果存完，不能再发新工具写入、改业务状态、发新模型请求或排下一轮|
|迟到的 `Operation` 上报|按 `operation_id` 去重归档补充影响记录，不改写完成报告，也不重启任务|
|`WaitCondition` 与等待唤醒|与完成命令竞争同一 `Task` 版本和 `control_revision`：完成先提交就关掉续接；唤醒先提交，完成事务会重读操作集，已入队的 Run 执行前也会复查状态|
|独立的人工测试 / Release / Deployment / Incident|按各自生命周期和权限继续；结果可以关联原 Task，要改代码时建新修复 Task|
|清理 / 费用对账 / 停止核对|走独立控制流程和权限，不依赖原 Run 的 `finally` 块；物理资源按 D03 根据真实占用释放|

## 8. 保留窗口与清理

首次安装进入运行前中断时的手动清理与解锁，详见 [D04 第 9.4 节](04-release-deployment.md#94-首次安装启动前的手动收尾)。永久作废记录必须先于停止检查落盘，失败或丢响应都不恢复旧启动权，也不把未知步骤改写成成功或失败。

已完成操作的去重记录保留时长，至少覆盖命令可接受窗口、最大重试时长和允许时钟偏差。过期命令禁止再启动新副作用；按权限查历史结果不赋予重跑权，也不允许清掉去重记录后把旧命令再跑一遍。

`hub-worker` 在 `maintenance` 队列上每 15 分钟运行一次 `operations.data_retention.v1`：
- 通过 DBOS 官方 `list_workflows` / `delete_workflows` 接口清理超出保留窗口的终态工作流（高频定时与临时工作流默认保留 24 小时，绑定业务对象的工作流默认保留 7 天），自动跳过业务库里仍在排队或运行中的 `autopilot_jobs` 与 `agent_runs`。
- 分批清理高频业务表（日志与指标证据、历史节点观测与漂移、探针样本、远端时间样本、已结束 Run 的流式分块、已分发 `outbox`、超期 `sync_dispatch_events` 与终态通知尝试记录），清理 `sync_dispatch_events` 时在同一事务里同步推进 `sync_streams.retained_from`，让过期游标重连准确收到重新拉取提示。

未完成、`unknown`、还没确认停止，以及还在被业务或恢复流程引用的记录，一律不进常规 TTL 清理。取消和完成写入的作废记录要一直留到所有相关旧消息都不可能再被受理；精简历史时也要保留能拒绝重放的 ID 和摘要。Task 唯一完成报告长期留存。

如果目标机重装系统或本地账本丢了，重新注册必须生成新的 `executor_instance_id`，绝不能沿用旧 ID 把“查无记录”当成“从未执行”。新实例连上来后要先扫描宿主机上正在跑的资源，再由恢复流程决定下一步。

DBOS 检查点、输入输出、消息和代码引用各自设保留策略。还有长等待、未结束子流程、`unknown` 操作或恢复引用时，不能提前清检查点；清理已结束历史走 SDK 接口，不直接删 DBOS 表。大对象放制品存储只传引用，垃圾回收要扫描活跃 DBOS 工作流引用的对象。

## 9. 工具恢复分类

|工具类别|允许的恢复策略|禁止行为|
|---|---|---|
|纯只读查询|带限额重试并标观测时间|把过期缓存当当前状态|
|确定性文件/容器创建|按稳定 ID 和输入摘要查询，一致则复用|同名但输入不同时直接覆盖|
|构建任务|查已有 `BuildRun` 和进程，确认结束后再按预算发起新尝试|丢了响应就直接再起一次构建|
|外部 CI|按提供方关联 ID 反查；查不到转人工核对|查不清状态时盲目重跑|
|部署与配置变更|按计划起始状态和步骤账本核对|拿过期计划去改已经变化的环境|
|数据库迁移与恢复|看目标库迁移表、执行锁、后置检查或人工核对|只因上层没收到成功返回就重跑迁移|

## 10. 协议实现与验证

执行协议的 schema（维护在 `packages/contracts/execution/`、`packages/contracts/nodes/`、`packages/contracts/deployments/` 及 `packages/contracts/openapi/{hub,remote,runner}.json`）至少包含：`schema_version`、`operation_id`、`attempt_id`、`step_id`、`scope`、`target`、授权引用、`incarnation`、`generation`、输入摘要和期限字段。消息完整性和来源真实靠传输层认证，schema 校验不代替传输认证。

协议与恢复验证覆盖：跨模块同事务入队与整体回滚、跨层 ID 与 JCS 摘要去重、常规 worker 重启与 Run 续接、Task 完成/取消与未启动作废、未知结果阻塞、节点接管、迁移故障、版本切换及旧备份隔离恢复。详细验收项见 D06。

## 11. 工作流重放与实时执行校验

工作流主函数只写确定性编排并调 DBOS 原语；模型请求、数据库读写、读当前时间/随机数、Git 和网络 I/O 全部放进 step。重放时 DBOS 直接用已保存的 step 结果，未完成的 step 可能重跑。领域写操作靠稳定 `command_id` 去重，外部副作用一律按“查原 `operation_id` → 看实际状态 → 再决定干不干”处理，不把整段部署脚本或整个 Agent 循环当成可随便重跑的黑盒。

每个带新副作用的 Hub step，真正动之前都要重查当前权限、对应业务对象的实时状态和 `control_revision`、恢复隔离状态、预算、资源预留和计划起点。查权限要按动作实际归属的对象查（比如独立 `Release`/`Deployment`/`HumanTestSession`、`DeploymentAnalysis`、`IncidentInvestigation` 各自看自己的生命周期，不硬套关联 `Task` 的状态）。

执行器收命令和真正拉进程前，都要再查自身能力、版本号、业务启动资格、取消/完成作废记录和本机维护锁定；Hub 早先的批准或旧检查点都不能跳过执行端检查。日常远端部署每步在线取短期许可；本机应急走 D05 独立授权。以前批过、以前空闲都不能缓存复用。

重试策略按只读查询、业务命令、模型请求和物理执行分别配次数、退避和超时。DBOS 的技术重试不代表业务允许重跑副作用。清理和核对走独立控制工作流，不依赖被取消父流程的 `finally`。

## 12. 当前版本与工作流恢复

平台分开记录 PydanticAI（`2.55.0`）与 DBOS SDK（`3.2.0`）、业务 schema、消息和工具定义、执行协议以及工作流 `application_version`（`0.21.0`）。各端保持同版配对，Hub 业务表通过线性 Alembic 迁移脚本管理初始化与增量升级。协议、队列清单、定时计划或数据库版本对不上时，启动前检查（`modules/workflow/preflight.py` 与 `database/readiness.py`）直接拒绝启动，并在数据库落后于当前迁移头时明确提示执行 `database.manage upgrade`。改工作流步骤前先停新任务、核对运行中的操作，不把旧检查点交给新代码重放。

单 worker 崩溃由服务管理器重启同版进程并让 DBOS 自动恢复。宿主机或 PostgreSQL 故障靠 D05 灾备处理，多 worker 自动故障转移另行验收。

工作流恢复、重试、fork 和 rewind 只能走平台授权入口，恢复前先核对原 Operation 和物理占用，不能用 rewind 绕过已执行步骤、审批、费用或审计。备份恢复在 `DBOS.launch` 前按 D05 隔离。

### 12.1 SDK 集成对接与检查点数据

PydanticAI 与平台唯一的 DBOS 引擎集成运行。所有内置工具、外部工具、流式回调、自动重试和检查点落盘都必须保证：每次出站副作用前实时鉴权，每次真实模型请求前检查预算，流式事件不反向改写业务状态。

DBOS 工作流采用 `DBOSPortableJSONSerializer`，检查点只存脱敏后的精简状态和工程引用，完整对话上下文、部署建议、排查详情和大输出存在业务表或制品存储中。凭据只在具体执行步骤内部按引用解密，绝不进入工作流参数或检查点。

## 13. DBOS 依据与锁定版本

现行锁定依赖（见 `pyproject.toml`）：`dbos==3.2.0`、`pydantic-ai-slim[openai,dbos]==2.55.0`、`sqlalchemy==2.1.4`、`psycopg[binary]==3.3.6`、`alembic==1.20.0`、`fastapi==0.143.0`。如需调整依赖版本，须同步更新兼容核对与恢复测试，绝不直接改 DBOS 内部表绕过限制。

DBOS 官方参考文档：
- [DBOS 架构、恢复与分布式运行](https://docs.dbos.dev/architecture)
- [Python 接入与初始化](https://docs.dbos.dev/python/integrating-dbos)
- [DBOSClient 与事务入队](https://docs.dbos.dev/python/reference/client#enqueue_in_transaction)
- [队列、并发及分区](https://docs.dbos.dev/python/tutorials/queue-tutorial)
- [持久消息与等待](https://docs.dbos.dev/python/tutorials/workflow-communication)
- [取消、恢复、fork 与 rewind](https://docs.dbos.dev/python/tutorials/workflow-management)
- [工作流代码升级](https://docs.dbos.dev/python/tutorials/upgrading-workflows)
