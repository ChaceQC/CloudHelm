# Task 完成与取消控制方案

> 日期：2026-10-14（Asia/Shanghai）；按阶段 1～2 现行实现修准于 2026-12-26
> 协议版本：`decisions-r1` / 请求 schema `task-control-r1`（Hub API `hub-api-r36`）
> 设计依据：[D01 §2.1～2.2](../design/01-domain-collaboration.md#21-首条链路的-task-完成条件)、[D02 §7](../design/02-execution-recovery.md#71-task-取消传播与独立控制流程)、[D03 §2.3](../design/03-workspace-build-resources.md#23-候选预览与人工测试)

本文明确开发 Task 的状态归属、完成条件检查顺序、唯一完成报告、两种人工测试模式（`live_preview` 与 `artifact_review`）、取消传播边界以及非 Task 只读操作（部署分析、故障调查、发布验证）与 Task 的解耦规则。身份认证、请求摘要与实时权限沿用 [身份认证、操作权限与迁移归属方案](identity-and-permissions.md)，物理资源事实与释放沿用 [共享宿主资源管理方案](shared-host-resources.md)。

## 1. 状态归属、命令与事实汇总

Task 状态沿用 D01 §2 的七个枚举值：`draft`、`active`、`paused`、`waiting_input`、`completed`、`failed`、`cancelled`，不新增 `cancel_requested` 或 `completing` 状态；规划、实现、集成、验证和审查仅作为界面展示阶段。`work_items` 写入权统一归属 `collaboration` 模块，`TaskControlFacts.state` 是 Task 主状态的只读视图，不是第二套可写状态机。

非开发操作与 Task 彻底解耦：

- **部署分析**：绑定 `analysis_id` 与项目，以只读会话运行并独立计费，不创建开发 Task，不写 `work_items`。
- **故障调查**：绑定 `incident_id` 与事故，以只读会话运行并按项目调查预算计费，不创建开发 Task。
- **发布验证**：直接按项目级验证 `operation_id` 申请资源，不再创建内部草稿 Task。

`TaskControlCommand` 复用 `packages/contracts/identity/auth.py` 中的 `CommandEnvelope`，目标必须指向指定项目下的 Task。完成命令使用外层动作 `task.command`，取消命令使用 `task.cancel`，请求 schema 为 `task-control-r1`。请求体全部字段均纳入 UTF-8/JCS 摘要计算：

| 命令 | 请求体与版本字段 | 语义与约束 |
| --- | --- | --- |
| `complete_task` | `expected_control_revision`、必填 `expected_input_validity_revision`；业务版本取信封 `expected_resource_revision` | 不接受客户端传入完成结果、人工测试通过、当前授权或执行器已停止声明 |
| `cancel_task` | `expected_control_revision`、必填公开原因码 `cancel_reason`；业务版本取信封 `expected_resource_revision` | 不要求当前输入仍可验收，不携带完成专用输入版本，不附带执行脚本 |

服务端适配层重算并核对规范摘要；调用者、委托人、作用域、目标、动作、schema 和预期业务版本均继承身份信封，更换目标或控制字段必须对应新摘要。`command_id` 与 `idempotency_key` 仅用于命令去重，不充当物理执行 ID。

`CurrentTaskAccess` 与 `TaskControlFacts` 由服务端适配层在直接查库后构造，不信任客户端传参、过期缓存或模型自报的布尔值：

- `CurrentTaskAccess` 绑定当前 command、真实 caller、作用域、Task、动作、权限修订号与授权决定 ID；`command_allowed` 包含角色上限、实时权限、委托和资源归属核对，`report_read_allowed` 表示对返回报告的当前读取权。完成请求必须同时具备命令权和报告读取权。
- `TaskControlFacts` 在同一次数据库事务视图内汇总真实状态（执行器网络查询和停止在事务外先取得持久证据，再在短事务内核对版本）。`required_work_items_accepted`、`required_acceptance_satisfied`、`evidence_current`、`required_waits_satisfied` 与 `operation_set_current` 均默认为 `false`：
  - 必需工作项来自当前 Task 范围与依赖关系，须全部为 `accepted`，且交付物、检查、候选和证据绑定同一最终集成输入。
  - `input_current` 要求影响分析已完成且当前有效性版本匹配，`needs_review` 或 `superseded` 证据不能折算为 `true`。
  - 必需检查与独立验收资产必须来自平台可信来源，`required_check_ids` 与证据引用须完整覆盖，不能只取通过的子集。
  - 操作集合涵盖所有可能影响本次交付、工作区或完成依据的写意图（含工作区写入、构建、开发环境、接管、合并、预览撤销与验收实例清理），以及取消判定所需的全部 Task 自有 Operation（包含排队中、已受理但丢响应和 `unknown` 状态）。

单次事实汇总的编码上限为：最多 64 个必需检查、128 个证据引用、128 个 Operation。超限时拒绝构造并保留原 Task 状态，禁止截断或分批拼凑结论。模型费用账本不并入该列表，仅以 `unknown_model_usage_present` 标记是否存在待核对用量，避免待核对模型请求数量阻塞取消操作。

## 2. 完成检查顺序与短事务提交

完成规则遵循 [D01 §2.1](../design/01-domain-collaboration.md#21-首条链路的-task-完成条件)。所有分支先做实时鉴权，再在持久去重与 Task 条件更新的串行化边界内检查并决定：

| 检查顺序与场景 | 处理规则 | 返回结果与业务码 |
| --- | --- | --- |
| 当前访问权已撤销或绑定不符 | 拒绝，不返回既有命令结果或报告 | `rejected` / `permission_denied` 或 `authorization_binding_mismatch` |
| 同调用者、作用域、幂等键且同摘要 | 返回原 command 与原持久结果引用（含报告时返回同一原报告，原拒绝亦原样返回） | `replay` / `original_command_result`（不重新校验验收或旧预期版本） |
| 相同幂等键但请求摘要不同，或命中错误作用域 | 拒绝，不覆盖原记录 | `rejected` / `idempotency_digest_conflict` 或 `idempotency_scope_mismatch` |
| 新幂等键，且当前已为 `completed` | 直接返回唯一原报告，不再做新转换版本或验收检查 | `already_completed` / `task_already_completed` |
| 新幂等键，且当前为 `active` | 核对全部完成前置条件 | 全部满足时给出内部结果 `completion_eligible` |
| 新幂等键，且当前为 `waiting_input` | 必需输入和等待已有有效结论，且其余条件均满足 | 允许完成，无需额外拉起模型 Run |
| 新幂等键，且当前为 `draft`、`paused`、`failed`、`cancelled` | 拒绝直接完成，不顺带启动、恢复或重开 | `rejected` / `completion_source_not_allowed` |

不得在上述分支前先用通用接口拦截旧预期版本，以确保新幂等键请求已完成任务时直接返回唯一原报告。新完成转换校验全部版本、控制、输入、工作项、验收、等待及证据条件，对应拒绝码为：`resource_revision_conflict`、`control_revision_conflict`、`input_validity_revision_conflict`、`task_progress_closed`、`input_not_current`、`required_work_items_unaccepted`、`required_acceptance_unsatisfied`、`required_waits_unresolved`、`evidence_not_applicable`、`revision_exhausted`。

应用命令处理器在**单次短事务**内落实写入（纯函数 `decide_completion()` 不执行事务）：

1. 核对同次实时授权、持久幂等、源状态、全部版本及输入有效性，并重新检查相关写意图集合。
2. 原子写入该 Task 唯一且不可变的完成报告、命令结果、业务事件与后续交接记录（如自动发布请求），由数据库唯一约束和条件更新防止产生第二份报告。
3. 将状态更新为 `completed`，业务版本与 `control_revision` 各加 1，停止派发新的工作项分配、领取、新 Run、新模型请求、普通工具意图、业务修改和等待续接。
4. 发生并发竞争时重读并重新判断：完成先提交，后续取消返回既有完成报告；取消先提交，旧完成因取消意图和控制版本冲突被拒；输入失效先提交，旧完成失败；完成先提交，晚到的输入影响另行归档并按需建关联 Task。

事务内不等待外部网络、模型、Git、容器或停止操作。`completion_eligible / ready_for_atomic_completion` 仅为纯函数内部结果，服务端提交事务成功后再向客户端返回完成状态。

HTTP 状态码映射：新完成提交成功及新键读取既有报告返回 `200`；同键重投返回原持久状态码；实时鉴权失败返回 `403`；schema、字段或摘要校验失败返回 `422`；幂等冲突、源状态不符、版本冲突、缺证据及前置阻断返回 `409`（附稳定业务码及有权读取的阻塞对象）；取消意图可靠登记返回 `202`（仅表示请求已受理）。

## 3. 写 Operation、关闭与完成后的处理

执行结束核对遵循 [D02 §7.2](../design/02-execution-recovery.md#72-task-完成关闭与在途执行收尾)。执行模块向 Task 提供的只读结构为 `OperationClosureFact`，其中 `operation_ref` 复用 `EngineeringRef`。允许完成检查通过的三个状态如下：

| 结束状态 | 必须具备的真实证据 |
| --- | --- |
| `ended_reconciled` | 整项操作已执行完毕，全部步骤、进程及实际影响均已核对归档，且最终候选和输入已包含这些影响 |
| `safely_stopped` | 已按工具协议允许的方式确认整个执行组停止，实际影响已核对并纳入当前输入（仅发出停止请求不算） |
| `closed_unstarted` | 在与正常启动共用的互斥锁和持久账本中确认原意图未启动并已写入永久作废标记，防止迟到、重投或重启后再次启动 |

以上三类状态都必须同时满足存在 `closure_evidence_ref` 且 `effects_recorded=true`。`running`、`stop_requested`、`unknown`、缺证据或未核对影响的写操作一律阻断完成（返回 `writes_unsettled` 及 `blocking_operation_ids`）；`operation_set_current=false` 返回 `operation_set_not_current`。`accepted`、租约过期、取消 DBOS 流程或未观察到进程均不可填入上述三值。

任务完成后，Hub 每次任务领取、新副作用入口以及执行器接收和启动前都须核对当前业务状态、控制版本号与关闭记录（`check_ordinary_progress_closure()`）。迟到的旧 Run、Operation 上报或等待结果只能通过 `fact.archive`、`operation.query`/`stop`/`reconcile` 权限按原身份追加历史、费用与实际影响，不得重开 `WaitCondition`、创建新工具请求或新 Run，也不得篡改完成报告。

## 4. 唯一报告与人工测试（`live_preview` 与 `artifact_review`）

`TaskCompletionReport` 绑定 Task、报告 ID、原始完成命令、提交后的业务版本与控制版本号、UTC 提交时间及 `CompletionBasis`。`CompletionBasis` 汇总需求、独立验收资产、最终候选、完整 Git 集成 commit（40 位或 64 位十六进制哈希，禁止可变分支名）、InputSet 及有效性版本、必需检查 ID 和适用证据引用，全部工程引用复用 `EngineeringRef`。报告要求提交后的两个版本号均为原命令预期值加 1。

`HumanTestCompletionFact` 与 `HumanTestSession`（[human_tests.py](../../packages/contracts/integration/human_tests.py)）生命周期分离。现行支持两种人工测试验证方式（`verification_mode`）：

- **`live_preview`**：适用于 `preview.mode` 为 `web_http` 或 `api_http` 的项目，启动隔离预览环境供指定测试人员实测并提交结论。
- **`artifact_review`**：适用于 `preview.mode = "none"` 的无 HTTP 入口项目（如 CLI、库、后台 Worker），不创建预览容器（`environment_id` 与 `environment_ref` 必须为空），直接锁定与 `input_set` 一致的全部制品引用与验收证据，由指定测试人员核验产物并提交结论。

两种模式共用同一套完成条件校验规则：

- 是否将人工测试作为完成必要条件以当前生效策略为准；无结论时保持 `null`，未开启人工测试时不补写 `passed`。
- 纳入完成条件的 `passed` 必须由获授权的测试人员提交，且当前策略有效、证据覆盖最终输入。
- `skipped` 除上述要求外，还须当前策略允许跳过并记录测试人员给出的跳过原因；报告如实保留 `skipped`，不改写为 `passed`。
- `changes_requested`、仅解除等待、会话过期、撤权、失联或无结论均无法通过人工测试条件；人工退回返工后，新工作区从受测的集成提交拉出，不复写原候选历史。
- Agent 和执行器无权提交人工结论；`authorized_human_conclusion` 必须根据已落库的用户反馈命令、权限与审计记录核实，客户端不得自填 `true`。

不满足时依次返回 `human_test_not_current`、`human_skip_not_authorized_by_policy`、`human_test_gate_unresolved`。Task 完成后发起的人工测试、Release、Deployment 与 Incident 沿各自生命周期推进，发现代码问题时新建关联修复 Task。

## 5. 取消登记、传播边界与终态条件

取消归属与终态规则遵循 [D01 §2.2](../design/01-domain-collaboration.md#22-task-取消命令与终态判定) 和 [D02 §7.1](../design/02-execution-recovery.md#71-task-取消传播与独立控制流程)。`CancellationIntent` 持久保存原 `command_id`、`cancel_requested_at`（服务端 UTC）、`cancel_requested_by`（本次认证主体，Agent 不得代填他人）、公开 `cancel_reason` 与登记后的 `control_revision`。取消命令同样先做实时鉴权再按作用域和幂等键去重；登记成功后业务版本与 `control_revision` 各加 1。

取消意图一经登记，立即停止该 Task 的新分配、领取、Run、模型调用、工具写入和等待续接，并由集成模块撤回未开始的合并队列条目（已进入 `preparing` 或 `applying` 的先按原尝试核对结果）。纯函数 `cancellation_route()` 对已核实的归属对象分类如下：

| 对象归属 | 取消传播与保留规则 |
| --- | --- |
| 本 Task 的 WorkItem、Session 及未启动工作 | 停止本 Task 后续步骤，保留归属、取消主体与版本号；不波及其他 Task 的 WorkItem |
| 本 Task 的 Run 与 Operation | 按原操作 ID 安全停止或核对，完整保留历史、请求、步骤、结果与影响；发起停止不等于已停止 |
| 共享 Operation 与结果 | 仅解除本 Task 订阅，不中断 owner 或其他消费者正在使用的执行 |
| 本 Task 的 WaitCondition | 关闭自动续接，晚到结果仅归档原对象，不重开已关闭等待 |
| ResourceReservation | 继续计入实际占用，须待物理停止与磁盘回收或转记证据齐全后按 D03 释放 |
| 独立的 HumanTestSession、Release、Deployment、Incident 及清理核对流程 | 按各自生命周期、计划、许可与权限继续；取消 Task 不触发生产停机、迁移、回滚、改配置或补偿 |

`cancellation_readiness()` 检查进入 `cancelled` 终态的前置条件：取消意图已提交；全部普通推进入口已按控制版本号关闭；当前 Run 已结束且历史与请求记录已落库；完整操作集合为最新；本 Task 所有的每个 Operation 均已确认 `closed_unstarted`、`safely_stopped` 或 `ended_reconciled` 并记录影响。存在未知物理执行时返回 `cancellation_physical_execution_unsettled` 及对应 Operation ID。

`unknown_model_usage_present` 仅表示费用账本中还有待核对的请求记录（原请求 ID 与预扣额继续由费用账本保留，不补零也不释放预扣），它不会单独阻止 Task 进入 `cancelled`；但如果模型调用已经触发了真实工具操作，对应 Operation 必须纳入物理核对。共享或独立外部对象未结束也不阻塞消费者 Task 结束。已 `completed` 的 Task 不可转为取消；已 `cancelled` 的只读查询直接返回原状态。

## 6. 数据模型与校验入口

- Task 控制契约与纯函数：[control.py](../../packages/contracts/tasks/control.py)（提供 `TaskControlRequest`、`TaskControlCommand`、`CurrentTaskAccess`、`HumanTestCompletionFact`、`CompletionBasis`、`TaskCompletionReport`、`OperationClosureFact`、`CancellationIntent`、`TaskControlFacts`、`TaskControlDecision`、`CancellationTarget` 及 `decide_completion`、`check_ordinary_progress_closure`、`cancellation_readiness`、`cancellation_route`）
- 人工测试会话契约：[human_tests.py](../../packages/contracts/integration/human_tests.py)
- 规则与集成测试：[task.py（规则测试）](../../tests/contracts/rules/task.py)、[task_start.py](../../tests/integration/collaboration/task_start.py)、[task_resume.py](../../tests/integration/collaboration/task_resume.py)、[task_cleanup.py](../../tests/integration/collaboration/task_cleanup.py)、[preview_modes_and_review.py](../../tests/integration/previews/preview_modes_and_review.py)

运行契约规则校验：

```bash
uv run --frozen python -B -m tests.contracts.rules
```

实际验证记录见 [阶段 1 验证记录](../acceptance/backend-refactor/phase-1.md)、[阶段 2 验证记录](../acceptance/backend-refactor/phase-2.md) 与 [项目进度](../../PROJECT_PROGRESS.md)。
