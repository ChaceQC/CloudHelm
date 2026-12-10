# CloudHelm 摘要（hash）必要性评审

结论：**按作用看，当前业务库 49 个摘要列中有 30 个不是必须的，另有 9 个的值必须、但不必单独落列；真正必须落库的只有 10 个。** 契约层的情况不同：163 个 `Digest` 类型字段里多数有正当用途，可以确定不必要的约 25 个。多余的部分集中在两处：与原文同行存放的摘要列，以及每次读取时对同库数据重算摘要的校验。

> 评审日期：2026-11-28（Asia/Shanghai）；基线：`dev / b5f41e2`，软件版本 `0.30.0`，业务迁移头 `0022_d01_live_reservations`。
> 方法：只读源码，未启动服务、未执行测试。问题限定为“这个摘要起不起作用”，不是“有没有代码读它”。
> 本文是评审意见，不替代 v4.7 总体设计和 D01～D06，也未核对这些专题是否明文要求了下文所列的摘要。文中数量由人工逐列归类得出。

## 1. 判断标准

摘要只在“拿不到原文，或不能保留原文”时起作用。具体有四种情形：

| 情形 | 摘要解决的问题 |
|---|---|
| 原文在数据库之外（文件、镜像、下载物） | 证明读到的字节就是当初固定的那份 |
| 原文是秘密 | 只存摘要，库泄露时不暴露令牌 |
| 原文在另一个进程或另一台机器 | 双方不传全文也能确认说的是同一份内容；同一操作身份配不同内容时能拒绝 |
| 需要一个定长名字 | 派生主键、目录名、容器名、advisory lock 键 |

原文与摘要在同一个 PostgreSQL、同一行或同一事务里时，摘要不提供额外保证。代码中的摘要全部是无密钥的 SHA-256，没有 HMAC；唯一的签名校验是时钟见证（[clock_evidence.py:104](../../modules/delivery/clock_evidence.py#L104)）。因此能改原文的数据库角色同样能改摘要。

同行摘要实际能发现的只有两件事：有人手工改了 JSON 却没改摘要；模型定义变了，旧记录按新模型重新序列化后摘要对不上。前者是运维纪律问题，后者是副作用而不是保护（见 §6）。

## 2. 数量

| 口径 | 数量 | 说明 |
|---|---|---|
| 计算摘要的代码行 | 116 | `modules` 51、`services` 44、`packages` 13、`scripts` 5、`database` 2、`docs` 1 |
| 契约中 `Digest` 类型字段 | 163（66 个不同名字） | 含镜像 ID、游标等借用该类型的字段 |
| 业务库摘要列 | 49 | 不含 `reference_key`、`history_key` 等用摘要做名字的键列 |
| 　其中必须落库 | 10 | 库外字节、秘密、不留正文的幂等指纹 |
| 　其中值必须、列可省 | 9 | 值要发给执行器或供人引用，但可由同行原文现算 |
| 　其中不必要 | 30 | 见 §4 |

Desktop 端不计算任何摘要：Rust 侧的命令日志直接比较原请求（[journal.rs:43](../../apps/desktop/src-tauri/src/journal.rs#L43)），前端只展示和回传 Hub 给出的计划摘要。

## 3. 必须保留的摘要

| 作用 | 代表位置 |
|---|---|
| 校验库外字节：依赖下载、OCI 归档与层、锁文件、迁移脚本、工作区源码清单 | [oci_archive.py:124](../../modules/artifacts/oci_archive.py#L124)、[python_dependencies.py:187](../../services/dev-runner/python_dependencies.py#L187) |
| 工作区文件的并发令牌：调用方带上自己看到的清单摘要，变了就拒绝 | `expected_manifest_digest`，契约中出现 9 处 |
| 秘密只存摘要：设备会话、远端凭据、预览票据与会话 | [authentication.py:26](../../modules/identity/authentication.py#L26)、[preview_access.py:54](../../modules/workspaces/preview_access.py#L54) |
| 请求正文不落库时的幂等指纹：同一幂等键配不同请求要拒绝 | [identity_contracts.py:187](../../packages/contracts/p0/identity_contracts.py#L187)、[commands.py:117](../../database/commands.py#L117) |
| Hub 与 Runner、Remote Agent 之间确认同一操作：身份相同、内容不同必须拒绝 | [workspace_development_journal.py:67](../../services/dev-runner/workspace_development_journal.py#L67)、[ledger.py:115](../../services/remote-agent/ledger.py#L115) |
| 人批准的是哪一份计划：批准、许可、步骤结果都绑定同一个计划摘要 | [deployment_control.py:59](../../modules/delivery/deployment_control.py#L59)、[remote_delivery.py:44](../../packages/contracts/p1/remote_delivery.py#L44) |
| 定长名字与锁键 | [commands.py:69](../../database/commands.py#L69) |

这部分与仓库规范 §8.2“跨层操作按稳定身份和规范化摘要去重”一致，本文不建议改动。

## 4. 不必要的摘要

### 4.1 与原文同行存放的摘要列

写入时由同一个值算出，读取时再算一遍比对。

- 典型写法见 [deployment_store.py:33](../../modules/delivery/deployment_store.py#L33)（读）和 [deployment_store.py:45](../../modules/delivery/deployment_store.py#L45)（写）。Task 声明与完成报告（[facts.py:60](../../modules/collaboration/facts.py#L60)、[facts.py:82](../../modules/collaboration/facts.py#L82)）、登记引用（[records.py:258](../../modules/collaboration/records.py#L258)）、目标观测与远端投影（[closeout_application.py:91](../../modules/delivery/closeout_application.py#L91)）都是同一模式。
- 它防不了篡改。worker 对 `workspaces.binding_json` 和 `binding_digest` 的 UPDATE 权限是一起授予的（[permissions.py:20](../../database/permissions.py#L20)）；其余多数表对运行角色只开放 INSERT（[permissions.py:8](../../database/permissions.py#L8)），本来就改不了。
- `workspaces` 最明显：`binding_json` 的 10 个字段已被 CHECK 约束逐一钉在同名列上（[tables.py:56](../../modules/workspaces/tables.py#L56)），再存一个 `binding_digest` 没有可发现的失配。
- `resource_adjustments.request_digest` 连比较都没有参与：重复请求的判定直接比 `request_json`（[adjustments.py:33](../../modules/execution/adjustments.py#L33)）。

### 4.2 同库对象之间用摘要互相绑定，并在每次读取时复验

- 读一条开发环境操作要重算 3 个摘要，在 43 个条件里做 59 次比较（[development_queries.py:151](../../modules/workspaces/development_queries.py#L151)）。
- 读一条工作区操作要重算 2 个摘要，在 24 个条件里做 26 次比较（[operations.py:140](../../modules/workspaces/operations.py#L140)）。构建意图同理（[queries.py:49](../../modules/delivery/queries.py#L49)）。
- 这些校验要证明的是“命令行、事件行、操作行仍然互相对应”。三者在同一事务写入，靠 `command_id` 外键和只增权限关联，没有需要摘要才能发现的失配。
- `build_runs`、`project_source_imports`、开发环境操作表里的 `command_request_digest` 是 `commands.request_digest` 的副本。`workflow_bindings.request_digest` 也只与同库的命令或意图比较（[step_commands.py:41](../../modules/collaboration/step_commands.py#L41)、[engineering_previews.py:55](../../services/hub-worker/engineering_previews.py#L55)）。

### 4.3 值和它的摘要并排传递

- `DeploymentPlan` 同时带 `expected_state` 和 `expected_state_digest`。预检先比较状态本身，紧接着比较状态的摘要（[deployment_control.py:28](../../modules/delivery/deployment_control.py#L28)）；发放许可时一样（[remote_permits.py:66](../../modules/delivery/remote_permits.py#L66)）。
- `PermitBinding.input_digest` 和 `RemoteStepResult.input_digest`：许可与结果已绑定 `plan_digest` 和 `step_id`，步骤输入由这两者唯一确定。
- `RemoteCloseoutReceipt.fence_digest`：回执已带全部围栏字段，Hub 逐字段比较后又比较这些字段的摘要（[closeout_application.py:52](../../modules/delivery/closeout_application.py#L52)）。
- `InputSet.set_digest`、`OperationObservation.effect_scope_digest`、Compose 计划的 `plan_digest`：对象带着自己字段的摘要，校验器再用同一批字段重算（[engineering_contracts.py:80](../../packages/contracts/p0/engineering_contracts.py#L80)、[compose.py:499](../../modules/delivery/compose.py#L499)）。用这些摘要派生 ID 属于命名，是正当用途；自我核对不是。
- `variant_digest`：创建 Release 时由调用方提交，Hub 再从自己的构建记录完整重算并比较（[release_commands.py:80](../../modules/delivery/release_commands.py#L80)）。调用方不可能提供 Hub 没有的信息。

### 4.4 对常量或对摘要再取摘要

- 部署步骤的 `preconditions_digest`、`postconditions_digest` 是固定形状字典的摘要，内容为 `{"required_fact": "<步骤>_verified", "subject_digest": <输入摘要>}`（[deployment_planning.py:97](../../modules/delivery/deployment_planning.py#L97)）。除计划自身的一致性校验外没有任何读取方；真正的前后置判断靠状态比较和前序步骤结果。
- `EngineeringRef` 规定非身份类引用必须带内容摘要（[engineering_contracts.py:49](../../packages/contracts/p0/engineering_contracts.py#L49)）。于是没有实际内容的引用只能对一句固定描述或两个布尔值取摘要：资源与人测策略（[reference_inputs.py:128](../../modules/collaboration/reference_inputs.py#L128)）、人测方法与“未运行”环境（[human_test_conclusions.py:40](../../modules/integration/human_test_conclusions.py#L40)）。

### 4.5 没有对照物的指纹

每次模型请求都把请求体摘要写入 `agent_model_requests.body_digest`（[sdk.py:82](../../modules/agent_runtime/sdk.py#L82)、[admission.py:116](../../modules/agent_runtime/admission.py#L116)）。请求体不保存，供应商不回传请求体摘要，去重和崩溃后核对也不读这一列。除非另有地方留存请求体，否则没有东西可以与它比对。

### 4.6 会话历史的内容寻址键

`history_key` 是历史 JSON 的摘要。会话已有 `version` 做并发控制，两者总是一起比较（[registration.py:143](../../modules/agent_runtime/registration.py#L143)）。用 `(session_id, version)` 做键即可；加载时的复验（[application.py:132](../../modules/agent_runtime/application.py#L132)）检查的也只是同库 JSONB。

## 5. 值必须、但不必落列的摘要

这 9 个值确实要跨边界使用，问题只在于同一行已存有可算出它的原文。

| 列 | 值的用途 | 可由何处现算 |
|---|---|---|
| `build_runs.build_input_digest`、`build_runs.request_digest` | 发给 Runner 的构建身份；进入 Release | `fixed_inputs_json`（[commands.py:102](../../modules/delivery/commands.py#L102)） |
| `project_source_imports.request_digest` | 发给来源导入器 | `spec_json` |
| 开发环境操作 `request_digest` | 发给 Runner，Runner 日志按它核对 | `request_json` |
| `deployment_plans.digest`、`releases.digest` | 人批准时引用；发给 Remote Agent | `value_json` |
| 开发环境 `toolchain_digest` | 工具链制品摘要 | CHECK 已约束它等于 `toolchain_json` 内的字段 |
| `task_reference_records.source_content_digest` | 生产方原始字节的摘要（字节不保存） | 等于 `record_json` 内 `reference.digest` |
| `task_operation_links.effect_scope_digest` | 核对回执的步骤集合 | 该表未存 `step_ids`；直接存步骤列表即可 |

保留这些列作为缓存也说得通。可以省的是读取时拿列值与重算值比较这一步。

## 6. 代价

- **记录一加字段，摘要就变。** 已有两处为旧记录重算“legacy”摘要的补丁（[registration.py:96](../../modules/agent_runtime/registration.py#L96)、[registration.py:264](../../modules/agent_runtime/registration.py#L264)）。每个带同行摘要的记录将来加可选字段时都会遇到同样的问题。
- **读路径变重。** 一次查询要多次规范化序列化并取 SHA-256，条件列表长到难以审查。
- **规范化方式不统一。** 多数用 RFC 8785，少数用 `json.dumps(sort_keys=True)`，分隔符也不一致（[preview_environments.py:115](../../modules/workspaces/preview_environments.py#L115)、[clock_evidence.py:33](../../modules/delivery/clock_evidence.py#L33)）。摘要种类越多，这类差异越容易造成误判失配。

## 7. 精简到什么程度

需要的只有三类：

- 每个操作两个摘要：API 幂等指纹，以及发给执行器的操作摘要。
- 每份库外内容一个摘要。
- 对外引用某个对象的内容摘要时，从已存 JSON 现算，不落列，也不在每次读取时复验。

若要动手，建议按影响面由小到大：

1. 去掉读路径上对同库数据的摘要复验，保留字段比较。不改 schema，不改契约。
2. 去掉只写不读或有等价比较的列：`body_digest`、`resource_adjustments.request_digest`、三处 `command_request_digest`。需要迁移，不影响对外契约。
3. 去掉同行摘要列和 §4.3、§4.4 的契约字段。这一步会改动 `hub-openapi.json`、`remote-openapi.json` 和 `decisions-r1.schema.json`，三份快照均在 CI 中核对；还会影响 Remote Agent 协议和 Desktop 类型。

按仓库规范，第 2、3 步涉及 schema、契约与执行协议，需要先过设计评审，并核对旧记录、持久工作流与远端执行器的兼容窗口。第 3 步是否值得做，取决于 D01～D06 是否把这些摘要定为设计要求，本文没有核对。

## 附：49 个摘要列逐项归类

| 表 | 必须落库 | 值必须、列可省 | 不必要 |
|---|---|---|---|
| `commands` | `request_digest` | | |
| `archive_maintenance_sources` | `snapshot_digest`、`isolation_evidence_digest` | | `input_digest` |
| `device_sessions`、`delivery_remote_credentials` | `token_digest` ×2 | | |
| `preview_authorizations` | `ticket_digest`、`session_digest` | | |
| `workspace_development_environments` | `source_manifest_digest`、`original_lock_digest` | `toolchain_digest` | `binding_digest` |
| `workspace_development_environment_operations` | `source_manifest_digest` | `request_digest` | `binding_digest`、`command_request_digest`、`observation_digest` |
| `workspaces`、`workspace_candidates` | | | `binding_digest`、`files_digest`、`snapshot_digest` |
| `project_git_sources`、`project_source_imports` | | `request_digest` | `source_digest`、`command_request_digest` |
| `build_runs` | | `build_input_digest`、`request_digest` | `command_request_digest` |
| `releases`、`deployment_plans` | | `digest` ×2 | |
| `environment_configs`、`deployment_approvals`、`deployment_closeouts` | | | `digest` ×3 |
| `delivery_targets`、`environment_bindings`、`delivery_target_observations` | | | `digest` ×3 |
| `delivery_remote_samples`、`_grants`、`_results`、`_closeouts` | | | `digest` ×4 |
| `task_fact_sources`、`task_declarations`、`task_completion_reports` | | | `source_digest`、`declaration_digest`、`report_digest` |
| `task_reference_records`、`task_operation_observations` | | `source_content_digest` | `record_digest` ×2 |
| `task_operation_links` | | `effect_scope_digest` | |
| `agent_runs`、`agent_model_requests` | | | `request_digest`、`body_digest` |
| `resource_adjustments`、`workflow_bindings` | | | `request_digest` ×2 |
| 合计 | 10 | 9 | 30 |
