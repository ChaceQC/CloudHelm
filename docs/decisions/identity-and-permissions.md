# 身份认证、操作权限与迁移归属方案

> 日期：2026-10-14（Asia/Shanghai）；最近核对：2026-12-28
> 协议版本：`decisions-r1`（完整组件与接口基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)）
> 设计依据：[D02 §1.3～1.4](../design/02-execution-recovery.md)、[D05 §1.1](../design/05-security-sync-operations.md)

本文明确 CloudHelm 的跨层身份连续性、规范请求摘要、命令去重顺序、操作权限清单（含环境级预授权及非 Task 入口权限）以及三类数据库迁移的归属分工。

## 1. 身份与连续性

三层职责分离：Hub 业务模块管理业务身份与映射；DBOS 管理工作流执行状态；执行器管理本地实际尝试与具名步骤的执行账本。API 和领域模块不复制 DBOS 的调度状态，Hub 也不通过工作流逐条驱动远端部署步骤。框架内部的 run ID、tool-call ID 和消息 ID 仅用于追踪关联，不能仅凭它们的变化触发新的业务副作用。

| 身份或映射 | 沿用原身份的场景 | 新建身份或推进版本的条件 |
| --- | --- | --- |
| Task | 同一长期目标下的开发协作过程 | 独立的新开发目标才建新 Task；任务完成不会因新 Run 隐式撤销 |
| AgentSession | 同一会话的对话历史、等待条件及多轮 Run（归属开发工作项、部署分析或故障调查三者之一） | 建立独立业务会话；PydanticAI 自身的 `run_id` 另行关联记录 |
| `run_id` | 同一轮 AgentRun 崩溃后的恢复 | 等待条件满足后的下一轮续接；同一 Session 同时最多有一个活跃 Run |
| WorkflowBinding / `workflow_id` | 同一业务对象、过程类型和推进修订的重放 | 新的推进修订或独立过程；历史绑定保留，不覆盖 |
| `command_id` / `idempotency_key` | 同一调用者、作用域、幂等键且摘要一致的重复提交 | 独立业务命令使用新键；相同幂等键但请求摘要不同时返回冲突，不覆盖原记录 |
| `operation_id` | 同一不可变执行意图的提交、等价请求、查询、恢复与接管 | 执行意图改变；本机恢复需独立授权并关联原 Operation，不改写原部署 |
| `attempt_id` | 对同一次实际尝试的查询、恢复和重复确认 | 经核对确认必须发起新尝试时新建；单纯超时或旧 worker 消失不足以触发新建 |
| `operation_id` + `step_id` | 同 Operation 下同一具名步骤的重复投递 | 新 Operation 或新具名步骤；DBOS 内部 step 序号不能替代 `step_id` |
| `grant_id` | 重投或查询同一许可，保留原接收结果与有效窗口 | 原许可过期且确认原步骤未启动后，按当前授权为同 Operation/step 签发新许可 |
| `event_id` | 同一业务事实的重复投递 | 新的业务事实；接收确认与完成结果不能共用结论 |
| `reservation_id` | 同一资源分配的交接重试、查询、恢复及 D03 允许的调整 | 原分配确认结束后的新分配 |
| `adjustment_id` | 同一次独立调整的重投、查询和核对 | 新调整使用新 ID 和调整摘要，保留原 `reservation_id` 与初始 `request_digest` |
| Deployment / DeploymentPlan | 提交、查询、签发许可与核对沿用同一计划和原 Operation | 改变部署意图时创建新计划与新操作并重新审批；观察窗口结束不代表部署结束 |

命令去重作用域为七元组 `(caller.kind, caller.subject_id, caller.delegator_id, project_id, resource_kind, resource_id, idempotency_key)`。Agent 的实际身份与委托人同时参与作用域计算，禁止借机器凭据或用户会话 ID 冒充其他调用者。target、动作和请求 schema 均计入摘要，同作用域同键下更换 target 或动作会触发冲突。更换幂等键也不必然新建 Operation：领域模块仍会按既有执行意图合并等价请求，避免框架重建 Run 导致重复执行。

## 2. 规范请求与摘要配置

| 配置项 | 现行规则 |
| --- | --- |
| 协议 / 摘要配置 | `decisions-r1` / `cloudhelm-jcs-sha256-r1` |
| 请求 schema | 每个路由绑定具体的 Pydantic 模型类与精确修订号 |
| 摘要输入 | 协议、摘要配置、schema 修订、caller、scope、target、action、`expected_resource_revision`、规范化请求体及统一 `EngineeringRef` 引用 |
| 引用类型 | 统一使用 `EngineeringRef`，仅允许下文规定的五类 |
| 默认值与空值 | 先补全 schema 声明的默认值，同时保留传入 `null` 与字段缺省的区别 |
| 序列化方式 | RFC 8785 JCS / UTF-8 |
| 数值范围 | JCS 有限数；整数范围为 `[-9007199254740991, 9007199254740991]` |
| 精确小数 | 仅在 schema 指定的字段接受规范十进制字符串 |
| 摘要格式 | `sha256:` + JCS UTF-8 字节的 SHA-256 小写十六进制（复用锁定的 `rfc8785==0.1.4`） |

计算摘要按以下顺序处理，客户端不能自选 schema 或通过声明版本号绕过校验：

1. 读取 UTF-8 原始 JSON。
2. 拒绝重复键、`NaN`、`Infinity`、数值溢出及非法 Unicode；有限数遵循 JCS 规范，`-0` 归一为 `0`。
3. 按路由绑定的 schema 校验并补全声明的默认值。保留合法的 `null`；无默认值的可选字段保留“缺省”与“`null`”的差异，不统一删除 `null`，也不把缺省字段补成 `null`。
4. 解析并校验不可变引用。直接复用 `EngineeringRef` 的 `kind`、`object_id`、`revision`、`authority`、`digest`、`digest_algorithm` 字段，仅允许 `artifact`、`environment_config`、`input_set`、`deployment_plan`、`secret_version` 五类。前四类必须带内容 `digest` 且算法为 `sha256`；`secret_version` 只带版本化标识与 `authority`，`digest` 与算法字段均须为空，严禁放入密钥明文或其哈希值。
5. 按 JCS 序列化：对象键按规范排序，保持数组元素顺序，不做额外的 Unicode NFC/NFKC、大小写或空白字符改写。
6. 对序列化后的 UTF-8 字节计算 SHA-256。

精确小数字符串的规范化在第 3 步的字段校验中完成：禁止科学计数法、前导正号和多余前导零，去掉小数末尾零与孤立小数点，`-0` 转为 `0`。若小数位数本身有业务含义，应另存精度字段或由专门的 schema 约束，不全局改写文本。

`command_id` 与 `idempotency_key` 属于登记和关联字段，不参与请求摘要计算。传输时间戳、trace/span、HTTP 连接信息、重投次数、框架 run/tool-call/message ID、worker PID 与授权结果记录都属于传输或审计层，不混入规范请求体。业务有效期、控制版本号以及影响执行范围的 AgentRun、Operation 或输入版本，由各动作对应的请求 schema 声明并纳入摘要，不得当作临时传输字段丢弃。核心命令模型会拒绝任何未声明的额外字段。

`request_digest()` 接收校验后的 `CommandIntent` 和 `Contract` 请求体，并补全 Pydantic schema 默认值；`parse_request()` 保留原始 JSON 成员语义并拒绝重复键。高精度字段在自身 schema 中调用 `canonical_decimal()`，引用解析先由经过授权的适配层完成。每个请求 schema 使用字段白名单，拒绝内联密钥和未知字段；`CommandEnvelope.request_digest` 由服务端适配层重新计算并核对，不信任客户端传来的值。

工程引用结构与密钥摘要约束由 [references.py](../../packages/contracts/common/references.py) 唯一维护，身份模块只校验上述五类的允许范围，不再另建引用类型。引用的 `authority`、精确版本号及允许的摘要字段整体参与命令摘要计算。

如需变更摘要算法、数值规范、默认值或引用规则，必须递增摘要配置或请求 schema 版本，并走接口与事件协议更新流程；历史身份和旧摘要不能按新配置重算覆盖。

## 3. 去重顺序、保留与清理

接收方在同一个应用数据库事务内按以下顺序处理命令，并将业务表、事件、WorkflowBinding 和 DBOS 入队记录一起提交：

1. 按当前认证主体、资源归属和该动作权限策略重新鉴权。即便是读取已有命令结果，也必须具备当前访问权，避免权限撤销后借重复提交泄露结果。
2. 按完整作用域和幂等键原子查询或登记。若已存在相同摘要的记录，直接返回原 `command_id` 以及对应的 Operation、报告或结果引用（包括尚未执行完的操作），不再重复检查业务版本或触发新副作用。
3. 相同幂等键但请求摘要不同时拒绝并返回 `idempotency_digest_conflict`；命中不属于当前作用域的记录时拒绝并返回 `idempotency_scope_mismatch`。
4. 只有新命令才进入当前对象版本、源状态、控制版本号、输入有效性、预算、审批、恢复状态与资源检查；版本不符时拒绝，全部通过后才执行原子提交。
5. 遇到结果未知时按原操作 ID 查询核对。客户端丢失 HTTP 响应、收到 `202 Accepted`、工作流完成或命中缓存，都不能代替真实完成证据。

`check_command()` 仅做纯逻辑校验（主体、范围、动作授权信息、角色上限、幂等摘要与新命令版本），返回 `new` 或 `replay`，不发放权限、不执行事务也不触发操作。`AuthorizationEnvelope` 由服务端可信适配层在当前实时鉴权后构造，其中的权限、策略、资源版本号、`decision_id` 和审计 session 必须来自同一次直接查库，严禁接收客户端传入或复用过期缓存。

| 保留参数 | 现行设定值 | 含义与限制 |
| --- | --- | --- |
| `dedupe_ttl_seconds` | `null` | 不按时间自动过期，不假定最大重投天数 |
| `automatic_cleanup` | `false` | 去重记录、摘要、结果引用和身份作废标记默认不启用自动删除 |
| `full_history_ttl_seconds` | `null` | 不按时间自动清理恢复所需历史；只保存必要的精简结果和引用，不持久化无上限对话正文 |
| 身份复用 | 禁止 | 即使未来允许清理大结果正文，仍须保留 ID、原摘要和结果引用记录，防止清理后旧命令被当成新命令重放 |

只要记录仍在执行、等待、被恢复流程引用或停止状态未知，无论过了多久都禁止清理；未来如需启用自动清理，必须确认保留窗口覆盖命令有效期、最大重投期和时钟偏差之和，且只走公开保留接口，不直接删 DBOS 内部表。

## 4. 操作权限清单与预授权规则

下表中的“实时校验”均包含真实认证主体、资源归属、当前权限策略和对象版本核对。角色仅决定操作上限，不能只看角色名直接通过；同一用户身兼多角色时，按具体动作选择实际获授身份。审计记录始终保留真实操作主体，不允许 Agent 冒名填报用户身份。拒绝码采用稳定分类，可附带对象引用，不暴露密钥或底层异常原文。

### 4.1 核心动作与角色范围

| 操作 | 允许主体 | 资源范围 | 实时校验时机与内容 | 审计主体与关联对象 | 拒绝原因与错误码 |
| --- | --- | --- | --- | --- | --- |
| `resource.read` | 获授权的所有者、开发者、审查人、审批人；受托 Agent | 指定项目与具体对象（含部署分析、发布验证与故障调查只读读取） | 每次读取检查归属、访问范围和适用版本；附件和日志仍遵守脱敏规则 | 实际用户或 Agent+委托人、session、对象修订 | 越界或撤权 `permission_denied`；主体/目标不符 `authorization_binding_mismatch` |
| `project.manage` | 项目所有者 | 项目配置、成员职责、非 Task 的部署分析与发布验证入口 | 每条管理命令入口及写入事务内检查管理权、对象归属与配置版本 | 实际所有者、session、项目和命令 | 非所有者/授权过期/对象变更：`role_action_denied` / `resource_revision_conflict` |
| `task.command` | 获授权的所有者、开发者；受托 Agent | 指定 Task、Session、输入 | 每次命令及后续副作用前重查 Task 状态、控制版本号、输入有效性及委托关系；任务完成走唯一报告流程 | 实际用户或 Agent+委托人、Task/Session/Run/command | 任务已关闭、输入失效、委托撤销：`task_not_eligible` / `input_not_current` / `delegation_not_current` |
| `task.cancel` | 具备该 Task 取消权的用户或受托 Agent | 指定 Task 与控制版本号 | 取消事务内单独校验取消权与当前控制版本号；与部署审批分离 | 实际请求者、委托人、Task、取消命令与修订 | 无取消权或版本冲突：`cancel_not_authorized` / `control_revision_conflict` |
| `workspace.write` | 获授权开发者；受托 Agent | 指定项目、工作区、Task、InputSet（含采纳部署分析结果并改写仓库文件） | 入口及每次写入前检查写权、交接状态、路径范围与当前输入 | 实际开发者或 Agent+委托人、工作区、Task/输入与操作 | 写权已交接/路径越界/输入过期：`workspace_write_denied` / `input_not_current` |
| `candidate.submit` | 获授权开发者；受托 Agent | 候选版本、工作区、InputSet | 提交事务内核对候选摘要、写入是否全部完成、输入有效性及提交权 | 实际提交者、候选摘要、Task/Run、InputSet | 候选或输入变更/写入未结束：`candidate_not_current` / `writes_unsettled` |
| `review.submit` | 指定审查人 | 审查任务、候选版本与 InputSet 摘要 | 读取与提交事务内重查审查分配、候选一致性和证据有效性 | 实际审查人、审查任务、摘要与结论 | 未分配/候选变化/证据失效：`review_not_assigned` / `evidence_not_applicable`；Agent 一律 `role_action_denied` |
| `human_test.enter` | 指定测试人员 | HumanTestSession、轮次、候选、InputSet、预览环境 | 兑换票据和每次访问均校验身份、有效期、撤销状态、版本与环境存在 | 实际测试人员、轮次、候选、预览会话 | 未指定/过期/撤销/环境已回收：`test_not_assigned` / `preview_access_denied` |
| `human_test.pass` | 指定测试人员 | 同轮次、候选、InputSet | 反馈事务内重查权限、会话开放状态、轮次及当前版本 | 实际测试人员、反馈内容与 UTC 提交时间 | 反馈关闭/对象不符：`feedback_closed` / `test_binding_mismatch`；Agent 不可代填 |
| `human_test.request_changes` | 指定测试人员 | 同轮次与候选版本 | 反馈事务内校验同上；修改意见不直接重开已完成 Task | 实际测试人员、意见引用、轮次与时间 | 轮次已变/反馈关闭：`test_binding_mismatch` / `feedback_closed` |
| `human_test.skip` | 策略授权的指定测试人员 | 指定轮次与人工测试策略修订 | 反馈事务内核对跳过权与当前策略；Agent 不得自行判定跳过 | 实际测试人员、策略修订、跳过结论与时间 | 无跳过权/策略变更：`human_skip_not_authorized` / `policy_not_current` |
| `deployment.approve` | 指定审批人；个人项目允许所有者自批 | 计划摘要、起始状态、目标环境、制品、配置修订 | 审批事务检查资格与摘要；每次签发许可及执行前重查审批或预授权有效且目标未漂移 | 实际审批人、审批记录、计划/目标/影响范围 | 缺独立审批人 `independent_approval_required`；计划变化/过期/撤销 `approval_not_current`；开发者、Agent、机器无此权限 |
| `incident.respond` | 项目所有者、部署审批人 | 指定事故与故障调查入口 | 事故响应、启动只读故障调查与更新调查状态前检查权限和对象归属 | 实际响应人、事故 ID、调查会话 | 无权或归属不符：`role_action_denied` / `permission_denied` |
| `incident.request` / `incident.approve` | 项目所有者、部署审批人 | 事故关联的修复任务、优先排队与应急预算 | 申请和审批前分别校验权限、目标事故与当前版本 | 实际申请人/审批人、事故与操作记录 | 无权或版本冲突：`role_action_denied` / `resource_revision_conflict` |
| `maintenance.request` / `maintenance.approve` | 项目所有者、部署审批人 | 目标环境的独立服务重启、在线加密备份与数据恢复 | 申请、审批与执行前分别校验权限、环境归属、当前修订和冲突操作；数据恢复强制单独人工审批 | 实际申请人/审批人、环境绑定与维护操作 | 无权或版本冲突：`role_action_denied` / `resource_revision_conflict`；`developer`、`reviewer`、`tester`、Agent 与执行器均无此权限 |
| `actions.dispatch` | 项目所有者、部署审批人 | 项目绑定的外部 GitHub Actions 工作流 | 触发外部工作流前校验项目归属、绑定有效性与当前权限 | 实际触发人、工作流与外部运行记录 | 无权或未绑定：`role_action_denied` / `permission_denied` |
| `operation.request` | 动作资源范围内获授的所有者、开发者；受托 Agent | 原 Task 或业务对象、输入、工具能力与具体目标 | Gateway 每次调用、命令事务和后续副作用前核对委托、对象状态、预算/资源及审批 | 实际请求者、Agent/委托人、对象/command/Operation | 委托越界/任务取消/预算或审批不足：`delegation_not_current` / `task_not_eligible` / `operation_gate_denied` |
| `operation.query` | 获授用户/受托 Agent；绑定执行器 | 原 Operation 及其结果范围 | 每次查询重查访问权；取消后不因此产生新意图 | 实际查询者、委托关系或机器身份、原 Operation | 撤权或范围不符：`permission_denied` / `authorization_binding_mismatch` |
| `operation.stop` | 拥有该操作安全停止权的用户/受托 Agent | 原 Operation、协议允许的安全停止范围 | 每次请求核对剩余控制权、是否支持安全停止及本机状态；发出请求不等于已停止 | 实际请求者、原 Operation/attempt、停止请求 | 无控制权/协议不支持：`stop_not_authorized` / `stop_not_supported` |
| `operation.reconcile` | 拥有原操作核对权的用户/受托 Agent | 原 Operation、后置条件与可信证据 | 每次核对检查权限范围和证据来源；核对本身不自动发起补偿、迁移或重试 | 实际核对者、原 attempt、证据引用 | 证据不足/企图新增副作用：`reconciliation_required` / `new_intent_requires_authorization` |
| `fact.archive` | 获授用户/受托 Agent；绑定执行器上报事实 | 原 Task/Operation 与结果引用 | 入库时校验事实来源、重复事件和当前归档权；Task 完成后不恢复普通推进 | 实际提供者、`event_id`、Task/Operation/attempt | 来源不符/企图改写已知事实：`fact_binding_mismatch` / `fact_conflict` |
| `step.execute` | 绑定机器身份的执行器 | 本机 Operation/step/input digest/资源/generation/期限 | 接收许可、启动前及每个新副作用前核对许可、审批、撤销、计划、时间与本机状态 | 机器身份、grant、审批人、Operation/attempt 分别记录 | 无许可/过期/撤销/机器或摘要不符/资源越界/缺审批：`step_permit_denied` |
| `emergency.execute` | 预配置的本机应急管理员 | 独立 Profile 绑定的 installation/executor/资源/动作/期限 | 生产入口默认关闭；演练或正式启用后须本机认证并逐动作核对 OS 身份、Profile 完整性、时间/撤销及旧执行已停止 | 实际本机管理员、installation/executor、Profile ID/revision、动作 | 默认关闭返回 `emergency_mode_disabled`；不继承 Hub 会话、Agent 或机器权限 |
| `emergency.handover` | 同一预授权本机应急管理员 | 本机维护锁定与核对后的目标状态 | 生产入口默认关闭；启用后核对原执行状态、重连事实及双方交还确认 | 实际本机管理员、Profile、核对记录与交还记录 | 默认关闭返回 `emergency_mode_disabled`；重启或递增 generation 不能代替交还 |

### 4.2 非 Task 只读入口与环境级预授权

- **部署分析与发布验证（项目入口）**：去掉内部草稿任务后，部署分析和发布验证直接挂在项目下，入口校验 `project.manage` 与 `resource.read` 以及对象归属。部署分析只允许只读工具；采纳分析建议并改动仓库代码时，再通过工作区与任务创建入口单独校验 `workspace.write`。
- **故障调查（事故入口）**：故障调查直接绑定 `incident_id`，入口校验 `incident.respond` 与 `resource.read`，只允许只读诊断与日志查询工具，不创建开发 Task。需要改代码修复时另建关联修复任务并重新校验开发权限。
- **环境级预授权（环境管理入口）**：由同时具备 `project.manage` 与 `deployment.approve` 权限的登录用户针对单个目标环境配置（模型见 [preauthorization.py](../../packages/contracts/deployments/preauthorization.py)）。每个环境同时最多生效一版预授权，限定来源仓库（`source_id`）、目标分支（`target_branch`）、允许动作（`deploy`/`restart`/`rollback`/`repair`/`backup`，严禁包含 `restore`，数据恢复必须单独人工审批）、配置计划、资源上限、迁移范围（`none`/`alembic`）与到期时间。修改递增修订号，撤销或缩小范围会同事务触发活跃操作停止并保留审计记录；项目设置与需求提交只能缩小范围，Agent 无权修改或扩大范围。每次核对计划、开始执行和签发步骤许可前，Hub 均复核预授权版本、有效期及授权人当前权限。

另有两类内部操作不纳入上述通用动作集合，未知 action 直接在 schema 层拒绝，应用路由不得将其映射到 `task.command` 等宽泛操作：

- **步骤许可签发**：只能由 Hub 授权链在完成当前计划、审批或预授权、资源与时间校验后签发，审查人或 Agent 结论均不能触发签发。
- **DBOS 运维操作**：管理查询、fork、rewind、强制恢复和历史删除仅面向独立授权的运维入口开放并单独审计。

## 5. 迁移归属与验证入口

三类数据库迁移各自独立维护版本，互不替代（DBOS `application_version` 与执行协议亦单独维护）：

- **Hub 业务 schema**：由应用 Alembic 线性迁移管理。
- **DBOS 系统 schema**：位于同一 PostgreSQL 数据库内，由锁定版本的 DBOS SDK 公开迁移机制管理，业务 Alembic 不直接修改。
- **目标应用数据库迁移**：由交付模块生成计划，Remote Agent 执行并核对目标库实际版本与后置检查；具体规则见 [数据库迁移与结果查询方案](migration-contract.md)。

契约与纯规则实现位于 [auth.py](../../packages/contracts/identity/auth.py) 与 [sessions.py](../../packages/contracts/identity/sessions.py)，环境预授权模型位于 [preauthorization.py](../../packages/contracts/deployments/preauthorization.py)。校验脚本位于 [identity.py](../../tests/contracts/rules/identity.py)，覆盖规范化与摘要一致性、相同幂等键异摘要拒绝、实时权限优先于去重、新命令版本冲突、幂等重投以及 Agent 与用户权限隔离。在仓库根目录运行：

```bash
uv run --frozen python -B -m tests.contracts.rules
```

实际运行结果记录在 [项目进度](../../PROJECT_PROGRESS.md)。
