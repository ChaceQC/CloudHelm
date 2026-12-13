# P0 Task 完成与取消控制方案 r1

> 日期：2026-10-14（Asia/Shanghai）
> 工作包：P0.3-02b
> 修订：方案 `p0-task-control-r1`；数据模型版本 `p0-decisions-r1`
> 设计依据：D01 v4.7.0 §2.1～2.2、D02 v4.7.0 §7/§11/§12.5、D03 v4.7.1 §2.3
> 说明：本文确定 Task 完成裁决、唯一完成报告、人工测试门槛及取消传播的数据模型与校验逻辑，不代表产品数据库事务与接口已实现。

本方案依据 [D01 §2.1～2.2](../../design/01-domain-collaboration.md)、[D02 §7、§11、§12.5](../../design/02-execution-recovery.md) 和 [D03 §2.3](../../design/03-workspace-build-resources.md) 制定。身份认证、请求摘要与实时权限沿用 [身份认证与权限方案](identity-permissions-migrations.md)，物理资源事实与释放沿用 [资源管理方案](resources-task-control.md)。历史 `p0-draft-r1`、实验协议和旧记录保持原语义。

## 1. 状态、命令与可信事实

Task 状态沿用 D01 §2 的七个枚举值：`draft`、`active`、`paused`、`waiting_input`、`completed`、`failed`、`cancelled`，不新增 `cancel_requested` 或 `completing` 状态；规划、实现、集成、验证和审查仍仅作为界面展示阶段。`TaskControlFacts.state` 是权威 Task 状态的只读视图，不是第二套可写状态机。

`TaskControlCommand` 复用 `identity_contracts.CommandEnvelope`，目标必须指向指定项目下的 Task。完成命令使用外层动作 `task.command`，取消命令使用 `task.cancel`，请求 schema 固定为 `p0-task-control-r1`。请求体全部字段均纳入 UTF-8/JCS 摘要计算：

| 命令 | 请求体与版本字段 | 语义与约束 |
| --- | --- | --- |
| `complete_task` | `expected_control_revision`、必填 `expected_input_validity_revision`；业务版本取信封 `expected_resource_revision` | 不接受客户端传入完成结果、人测通过、当前授权或执行器已停止声明 |
| `cancel_task` | `expected_control_revision`、必填公开原因码 `cancel_reason`；业务版本取信封 `expected_resource_revision` | 不要求当前输入仍可验收，不携带完成专用输入版本，不附带执行脚本 |

服务端适配层须重算并核对规范摘要；调用者、委托人、作用域、目标、动作、schema 和预期业务版本均继承身份信封，更换目标或控制字段必须对应新摘要。`command_id`/`idempotency_key` 仅用于命令去重，不充当物理执行 ID。

`CurrentTaskAccess` 与 `TaskControlFacts` 只能由服务端可信适配层在直接查库后构造，绝不信任客户端传参、过期缓存或模型自报的布尔值：

- `CurrentTaskAccess` 绑定当前 command、真实 caller、作用域、Task、动作、权限修订号与授权决定 ID；`command_allowed` 包含角色上限、实时权限、委托和资源归属核对，`report_read_allowed` 表示对返回报告的当前读取权。完成请求必须同时具备命令权和报告读取权。
- `TaskControlFacts` 在同一次数据库事务视图内汇总真实状态（执行器网络查询和停止在事务外先取得持久证据，再在短事务内核对版本）。`required_work_items_accepted`、`required_acceptance_satisfied`、`evidence_current`、`required_waits_satisfied` 与 `operation_set_current` 均默认为 `false`，分别代表完整集合的汇总判断：
  - 必需工作项来自当前 Task 范围与依赖关系，须全部为 `accepted`，且交付物、检查、候选和证据绑定同一最终集成输入。
  - `input_current` 要求影响分析已完成且当前有效性版本匹配，`needs_review` 或 `superseded` 证据不能折算为 `true`。
  - 必需检查与独立验收资产必须来自平台可信来源，`required_check_ids` 与证据引用须完整覆盖，不能只取通过的子集。
  - 操作集合须涵盖所有可能影响本次交付、工作区或完成依据的写意图，以及取消判定所需的全部 Task 自有 Operation（包含排队中、已接受但丢回执和 `unknown` 状态）。

单次事实汇总的编码上限为：最多 64 个必需检查、128 个证据引用、128 个 Operation。超限时直接拒绝构造并返回范围超限错误，保留原 Task 状态，禁止截断或分批通过后拼凑结论。模型费用账本不并入该列表，仅以布尔标记反映是否存在未知 usage，避免待核对模型请求数量阻塞取消操作。

## 2. 完成裁决顺序与短事务

完成规则遵循 [D01 §2.1](../../design/01-domain-collaboration.md#21-首条链路的-task-完成边界)。下表固定 `p0-task-control-r1` 中的判断顺序与业务码：所有分支先做实时鉴权，再在持久去重与 Task 条件更新的串行化边界内裁决。

| 判断顺序与场景 | 处理规则 | 返回业务结果 |
| --- | --- | --- |
| 当前访问权已撤销或绑定不符 | 拒绝，不返回既有命令结果或报告 | `permission_denied` / `authorization_binding_mismatch` |
| 同调用者/作用域/幂等键且同摘要 | 返回原 command 与原持久结果引用（含报告时返回同一原报告，原拒绝亦原样返回） | `replay / original_command_result`（不重新校验验收或旧预期版本） |
| 同键异摘要，或命中错误作用域 | 拒绝，不覆盖原记录 | `idempotency_digest_conflict` / `idempotency_scope_mismatch` |
| 新幂等键，且当前已为 `completed` | 直接返回唯一原报告，不再做新转换版本或验收检查 | `already_completed / task_already_completed` |
| 新幂等键，且当前为 `active` | 核对全部完成前置条件 | 全部满足时给出内部判定 `completion_eligible` |
| 新幂等键，且当前为 `waiting_input` | 必需输入和等待已有有效结论，且其余条件均满足 | 允许完成，无需额外拉起模型 Run |
| 新幂等键，且当前为 `draft`/`paused`/`failed`/`cancelled` | 拒绝直接完成，不顺带启动、恢复或重开 | `completion_source_not_allowed` |

注意不得在上述分支前先用通用接口拦截旧预期版本，确保“新键命中 `completed` 直接返回唯一原报告”的语义生效。发生并发冲突时重新读取去重表与 Task 行并按此顺序重试。若原结果或历史完成报告缺失，返回 `idempotency_result_missing` 或 `legacy_completion_report_missing`，保留历史事实，不重跑完成逻辑补造替代报告。

新完成转换按 D01 §2.1 校验全部版本、控制、输入、工作项、验收、等待及证据条件，对应拒绝码为：`resource_revision_conflict`、`control_revision_conflict`、`input_validity_revision_conflict`、`task_progress_closed`、`input_not_current`、`required_work_items_unaccepted`、`required_acceptance_unsatisfied`、`required_waits_unresolved`、`evidence_not_applicable`；版本号触及上限时返回 `revision_exhausted`，禁止回绕。

P1 应用命令处理器须在**单次短事务**内落实以下写入（纯函数 `decide_completion()` 不执行事务）：

1. 核对同次实时授权、持久幂等、源状态、全部版本及输入有效性，并重新检查相关写意图集合（新写意图、写权变更和输入失效登记须与 Task/输入共用条件更新）。
2. 原子写入该 Task 唯一且不可变的完成报告、命令结果、业务事件与必要的交接记录，由数据库唯一约束和条件更新防止产生第二份报告。
3. 将状态更新为 `completed`，业务版本与 `control_revision` 各加 1，关闭新的工作项分配/领取、新 Run、新模型请求、普通工具意图、业务修改和等待续接。
4. 若发生并发竞争则重读裁决：完成先提交，后续取消返回既有完成报告；取消先提交，旧完成因取消意图和控制版本冲突被拒；输入失效先提交，旧完成失败；完成先提交，晚到的输入影响另行归档并按需建关联 Task。

事务内禁止等待外部网络、模型、Git、容器或停止操作；事务回滚也不自动撤销已生效的执行器封闭。`completion_eligible / ready_for_atomic_completion` 仅为纯函数内部判定，P1 绝不能将其直接包装为“Task 已完成”返回给客户端。

HTTP 状态码映射约定如下：新完成提交成功及新键读取既有报告返回 `200`；同键重投返回原持久状态码；实时鉴权失败返回 `403`；schema、字段或摘要校验失败返回 `422`；幂等冲突、源状态不符、版本冲突、缺证据及前置阻断返回 `409`（附稳定业务码及有权读取的阻塞对象）；取消意图可靠登记可返回 `202`（仅代表已接收请求）。

## 3. 写 Operation、封闭与完成后的入口

执行收尾规则遵循 [D02 §7.2](../../design/02-execution-recovery.md#72-task-完成关闭与在途执行收尾)。执行模块向 Task 提供的只读状态结构为 `OperationClosureFact`（不改变 D02 的 Operation 生命周期），其中 `operation_ref` 复用 `EngineeringRef`，执行证据绑定原 Operation、attempt、step、执行器与 generation、影响范围、启动锁及当前控制版本号。`closure` 允许放行完成的三个取值含义如下：

| 收尾状态 | 必须具备的真实证据 |
| --- | --- |
| `ended_reconciled` | 整项操作已执行完毕，全部步骤、进程及实际影响均已核对归档，且最终候选和输入已包含这些影响 |
| `safely_stopped` | 已按工具协议允许的方式确认整个执行组停止，实际影响已核对并纳入当前输入（仅发出停止请求不算） |
| `closed_unstarted` | 在与正常启动共用的互斥锁和持久账本中确认原意图未启动并已永久封闭，防止迟到、重投或重启后再次启动 |

以上三类状态都必须同时满足存在 `closure_evidence_ref` 且 `effects_recorded=true`（确认未启动的“无影响”也需归档）。`running`、`stop_requested`、`unknown`、缺证据或未核对影响的写操作一律阻断完成；`accepted`、租约过期、取消 DBOS 流程或未观察到进程均不可填入上述三值。`operation_set_current=false` 返回 `operation_set_not_current`，相关写操作未收尾返回 `writes_unsettled` 及 `blocking_operation_ids`。

纯函数只校验字段和引用完整性，远端真实性、锁互斥和磁盘回收由服务端与执行器保障。执行器失联、账本缺损或回执丢失时保持 `unknown` 并按原操作 ID 查询。如果其他 owner 持有的共享写操作影响了本次完成依据，同样阻塞完成，且 Task 只能按授权查询核对，不能越权停止他方操作。

任务完成后，Hub 每次任务领取、新副作用入口以及执行器接收、启动前都须核对当前业务资格、控制版本号与封闭记录。`check_ordinary_progress_closure()` 覆盖关闭状态与修订检查，调用方仍须补齐自身动作的授权、输入、预算、资源与计划校验，且所有七类普通推进入口均需接入，不能仅在前端或主工作流拦截。

晚到的旧 Run、Operation 回执或等待结果只能在 `fact.archive`、`operation.query/stop/reconcile` 等受限权限下按原身份追加历史、费用与实际影响，不得重开 `WaitCondition`、创建新工具请求或新 Run，也不得篡改完成报告。取消主 DBOS workflow 不会取消独立的清理和核对流程，也不依赖原 Run 的 `finally` 收尾；物理资源按 D03 单独核对释放。

## 4. 唯一报告与真实人测

`TaskCompletionReport` 绑定 Task、报告 ID、原始完成命令、提交后的业务版本与控制版本号、UTC 提交时间及 `CompletionBasis`。`CompletionBasis` 汇总需求、独立验收资产、最终候选、完整 Git 集成 commit、InputSet 及有效性版本、必需检查 ID 和适用证据引用，全部工程引用复用 `engineering_contracts.EngineeringRef`，源码引用须使用完整的 40 位或 64 位 commit hash，禁止使用可变分支名。报告模型要求提交后的两个版本号均为原命令预期值加 1；全局“一 Task 一报告”唯一性及并发冲突重读由 P1 数据库事务保障。

`HumanTestCompletionFact` 与 `HumanTestSession` 生命周期分离，记录 `is_completion_gate`、`policy_ref`、策略是否当前、是否允许跳过、轮次 ID、真实结论、人类主体、UTC 时间、结论证据与最终输入适用性。是否作为完成门槛须以当前生效策略为准，旧版“可选”策略不能取消已生效的必需门槛；无结论时保持 `null`，未开启人测时不补写 `passed`：

- 纳入门槛的 `passed` 必须由获授权的人类提交，且当前策略有效、证据覆盖最终输入。
- `skipped` 除上述要求外，还须当前策略明确允许跳过并记录人类给出的跳过原因；报告如实保留 `skipped`，不改写为 `passed`。
- `changes_requested`、仅解除等待、会话过期、撤权、失联或无结论均无法通过人测门槛。未纳入门槛的独立人测仅如实归档，不反向扩大完成条件。
- Agent 和执行器无权提交人类结论；`authorized_human_conclusion` 必须根据已落库的人类反馈命令、权限与审计记录核实，客户端不得自填 `true`。

不满足时依次返回 `human_test_not_current`、`human_skip_not_authorized_by_policy`、`human_test_gate_unresolved`；非法结构直接拒绝。结论证据按 D03 覆盖被测制品、配置、数据基线、测试范围、测试者与时间。Task 完成后发起的人测、Release、Deployment 与 Incident 沿各自生命周期推进，发现代码问题时新建关联修复 Task。

## 5. 取消登记、传播与终态

取消归属与终态规则遵循 [D01 §2.2](../../design/01-domain-collaboration.md#22-task-取消命令与终态判定) 和 [D02 §7.1](../../design/02-execution-recovery.md#71-task-取消传播与受限控制)。`CancellationIntent` 持久保存原 `command_id`、`cancel_requested_at`（服务端 UTC）、`cancel_requested_by`（本次认证主体，Agent 不得代填他人）、公开 `cancel_reason` 与登记后的 `control_revision`。取消命令同样先做实时鉴权，再按作用域和幂等键去重；新取消意图与普通推进通过条件更新竞争，登记成功后业务版本与 `control_revision` 各加 1，新键不得覆盖已生效的取消事实。

取消意图一经登记，立即关闭该 Task 的新分配、领取、Run/模型调用、工具写入和等待续接；进行中的操作按安全点停止或核对，界面结合取消字段与实际执行状态展示“取消处理中”。纯函数 `cancellation_route()` 对已核实的归属对象分类如下：

| 对象归属 | 取消传播与保留规则 |
| --- | --- |
| 本 Task 的 WorkItem、Session 及未启动工作 | 关闭本 Task 普通推进，保留归属、取消主体与版本号；不波及其他 Task 的 WorkItem（WorkItem 不允许多 owner） |
| 本 Task 的 Run 与 Operation | 按原操作 ID 安全停止或核对，完整保留历史、请求、步骤、结果与影响；发起停止不等于已停止 |
| 共享 Operation 与结果 | 仅解除本 Task 订阅，不中断 owner 或其他消费者正在使用的执行 |
| 本 Task 的 WaitCondition | 关闭或抑制自动续接，晚到结果仅归档原对象，不重开已关闭等待 |
| ResourceReservation | 继续计入实际占用，须待物理停止/封闭与磁盘回收或转记证据齐全后按 D03 释放 |
| 独立的 HumanTestSession、Release、Deployment、Incident 及清理核对流程 | 按各自生命周期、计划、许可与权限继续；取消 Task 不触发生产停机、迁移、回滚、改配置或补偿 |

人测记录独立并不意味着其临时环境的每个 Operation 归属都相同，环境启停和清理由实际操作 owner 决定。独立停止、核对与归档走专门的控制路径和权限，不能借“取消收尾”提交新的普通业务修改，也不依赖被取消父流程的 `finally`。

`cancellation_readiness()` 校验进入 `cancelled` 终态的前置条件：取消意图已提交；全部普通入口已按控制版本号封闭；当前 Run 已结束或失去普通推进资格且历史与请求记录已落库；完整操作集合为最新；本 Task 所有的每个 Operation 均已确认 `closed_unstarted`、`safely_stopped` 或 `ended_reconciled` 并记录影响。存在未知物理执行时返回 `cancellation_physical_execution_unsettled` 及对应 Operation ID；缺取消意图、Run/历史未封闭或操作集合过期均明确拦截。实际转入 `cancelled` 仍由服务端在同版本条件事务中提交。

`unknown_model_usage_present` 仅表示费用账本中还有待核对的请求记录（原请求 ID 与预扣额继续由费用账本保留，不补零也不释放预扣），它不会单独阻止 Task 进入 `cancelled`，也不等同于未知物理写操作；但如果模型调用已经触发了真实工具操作，对应 Operation 必须纳入物理收尾核对。共享或独立外部对象未结束也不阻塞消费者 Task 收尾。已 `completed` 的 Task 不可转为取消；已 `cancelled` 的只读查询直接返回原状态。

## 6. 交付物、兼容性与待落地项

数据模型与校验函数位于 [task_control_contracts.py](../../../packages/contracts/p0/task_control_contracts.py)，由 `P0TaskControlContracts` 聚合导出 Schema，不引入额外依赖或运行服务。校验脚本 [check_decision_task.py](../../../scripts/p0/check_decision_task.py) 的 `run_checks() -> dict[str, bool]` 使用合成数据覆盖权限与幂等顺序、源状态与版本校验、最终输入与证据、未知写/停止请求/缺封闭证据、人测 `passed`/`skipped` 与策略、普通推进关闭、取消归属、未知费用区分、报告不可变及 Schema 聚合。运行命令：

```powershell
wsl.exe -d Ubuntu-24.04 --cd /mnt/e/Project/CloudHelm -- /home/cloudhelm/.local/bin/uv run --locked --offline python scripts/p0/check_decision_task.py
```

执行结果维护在 [PROJECT_PROGRESS.md](../../../PROJECT_PROGRESS.md)。按 D02 §12.5 兼容要求，历史 `completed` 记录若缺少报告、封闭能力或人测字段，保留缺失事实和已关闭状态，不重开 Task，也不补造报告或人类结论；在途旧写操作须按原操作 ID 核对后再接入新校验。以下产品能力由后续阶段落地：

| 待实现或验证项 | 责任角色 | 对应阶段与复核要点 |
| --- | --- | --- |
| 实时身份/委托/报告访问校验、完整事实汇总与逐动作鉴权 | 身份与 Task 负责人 | P1.1 完成/取消应用命令；验证同次直接查库和撤权后重投拦截 |
| 持久幂等、全库唯一报告、版本/控制/输入与写意图的同事务并发控制 | Task 与数据库负责人 | P1.1 验证同键/新键/异摘要、源状态拦截、并发完成、完成与取消/输入失效竞争；P3.3 扩展多 Agent 与等待唤醒竞争 |
| 执行器共享启动锁、持久未启动封闭、整组停止及丢回执/重启/旧消息处理 | 执行器与恢复负责人 | P1.1/P1.3 接入完成与释放校验；P4 扩展故障恢复，缺证据保持 `writes_unsettled` |
| 新 Run、模型、普通工具、业务写入与等待续接在 Hub/执行器全入口拦截 | 工作流、Gateway 与执行器负责人 | P1.1/P1.5/P2.1 逐入口核验完成和取消后的实时封闭效果 |
| 最终集成候选、独立验收资产、证据适用性与真实人类反馈 | 工程集成、验收与指定人类测试者 | P2.2/P2.4/P2.5 补齐真实产物和人类提交，未提交前保持 `null` |
| Task owner/consumer 真实归属、独立对象权限与资源留账联动 | Task、交付、资源与安全负责人 | P1 基础归属链及 P2/P3 扩展，防止误停共享或独立对象 |
| 旧记录能力盘点、报告缺失与在途写兼容核对 | 数据库、领域与恢复负责人 | 启用新业务 API/执行器前按 D02 §12.5 逐项核查 |
