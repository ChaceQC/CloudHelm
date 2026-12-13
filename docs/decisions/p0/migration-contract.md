# P0 数据库迁移与结果查询方案 r1

> 日期：2026-10-14（Asia/Shanghai）
> 工作包：P0.3-01b
> 修订：数据模型版本 `p0-decisions-r1`
> 设计依据：D04 §9.1～9.2；身份、摘要、权限及许可见相关决策文档
> 说明：本文只记录迁移协议与查询判据决策，不代表功能已实现或已验收。

本方案依据 [D04 §9.1～9.2](../../design/04-release-deployment.md) 制定，身份、摘要和权限沿用 [身份认证与权限方案](identity-permissions-migrations.md)，步骤许可沿用 [时间与许可方案](time-preview-access.md)，并保留 D04 定义的五类查询结果。

## 1. 首批支持范围

[首条交付链路规格](../../implementation/reference-chain.md) 选定 PostgreSQL **16.13** 与 Alembic **1.20.0**。示例便签项目的候选迁移链为 [0001_create_notes](../../../examples/standalone-project/backend/migrations/versions/0001_create_notes.py) → [0002_add_updated_at_index](../../../examples/standalone-project/backend/migrations/versions/0002_add_updated_at_index.py)：前者为根修订，创建 `notes` 表；后者以前者为唯一父修订，创建普通索引；均无 `branch_labels` 或 `depends_on`。原文件中的 `downgrade` 函数保持不动，但产品入口不开放调用权。

| 项目 | 首批方案 |
| --- | --- |
| 数据库与目标 | 经认证的 PostgreSQL 16.13 单实例、单业务 schema |
| 迁移链与方向 | 单根、单 head 的线性 Alembic 链；仅支持向指定目标 `upgrade` |
| 首批路径一 | 新空目标：`null → 0002_add_updated_at_index` |
| 首批路径二 | 已有基线：`0001_create_notes → 0002_add_updated_at_index` |
| 执行步骤 | 显式 `database_migrate` 步骤，在服务更新前执行 |
| 事务与 DDL 模式 | `transactional_ddl` / `single_transaction` |
| 允许的变更类型 | 经审查的 `create_table`、非 concurrent 的 `create_index` |
| 执行时长上限 | 总步骤 ≤ 600 秒；锁等待 ≤ 5 秒；单条语句 ≤ 300 秒 |

具体执行约束如下：

1. 数据库实例 ID 使用平台资源引用，不传含明文凭据的连接串。制品内的迁移链不得存在分叉、合并或跨链依赖，起点必须是空库或目标版本的严格前驱。
2. 上述两条路径仅对应示例便签项目；其他项目或修订版本需先绑定自身制品与适用性证据后才可执行。
3. 适配器只调用制品内经过审查的迁移入口，并传入精确的目标 revision。示例项目中的 `alembic upgrade head` 会在计划编译阶段解析为具体版本号，执行时不再动态解析 `head`，也禁止应用启动时自动建表。
4. 本次升级涉及的所有 revision、Alembic 版本表更新以及控制账本成功记录，必须在同一个 PostgreSQL 事务内原子提交，禁止逐条 revision 自动提交。
5. 迁移代码、入口与制品摘要共同锁定；声明的 `change_kinds` 不能替代源码和事务能力检查。时长限制与步骤许可中的 `database_migrate` 保持一致，作为执行准入上限。

首批明确拒绝：任意 shell 或宿主机脚本、未锁定的迁移代码或不可核验的账本、跨数据库或多目标迁移、多 root/head、分支/合并/`depends_on`、自动 `downgrade`、破坏数据的 `DROP` 或表重写、非事务型 DDL，以及超出时长上限的长耗时任务。

PostgreSQL 普通事务 DDL 覆盖示例项目的建表与普通索引创建。`CREATE INDEX CONCURRENTLY`、`VACUUM`、建库、`autocommit` 块、外部副作用、分批回填和长时间重写均不在首批支持范围内，在计划编译阶段直接拒绝，不允许退化为 shell 执行或仅给警告放行；如需扩展支持，须新增决策并提供独立验证记录。

## 2. 迁移输入、执行锁与前后置检查

迁移请求（公开请求体 `MigrationPlan`）包含 `step_id`、已批准的 `plan_digest`、控制版本号、InputSet 摘要、数据库实例与 schema、迁移制品及逐文件摘要、完整修订链、起止 revision、事务模式、执行超时预算、备份/兼容性证据以及后置检查方法摘要。使用 [identity_contracts.py](../../../packages/contracts/p0/identity_contracts.py) 的 JCS 规范化流程对请求体和命令上下文计算 `request_digest`，摘要单独存入 `MigrationBinding`（不将摘要本身纳入哈希输入）。数据库密钥仅经平台配置引用解析，不以明文或值哈希出现在上述对象中。

执行锁标识为 `migration:{database_instance_id}`，按整个数据库实例加锁（不按 schema 拆分）。Hub 维护该实例的迁移冲突拦截；目标执行器在启动临界区内确认旧 attempt/grant 已封闭后登记新尝试，并在本次迁移使用的数据库连接上获取 PostgreSQL session advisory lock。锁键计算方式为：取 `UTF8("cloudhelm:migration-lock:v1" + U+0000 + database_instance_id)` 的 SHA-256 前 8 字节，按有符号大端整数解释，所有管理该实例的适配器须统一实现。不能用 CLI 进程 PID 或队列槽替代执行锁；数据库连接断开可能会释放 advisory lock，但不会自动解除 Hub 侧的冲突拦截或资源占用。

| 检查阶段 | 必须满足的条件 |
| --- | --- |
| 编译计划 | 解析制品及全部迁移脚本；核对唯一根/head、准确起止版本、允许的 DDL 类型、单事务行为、数据库版本和显式迁移入口；确认无 shell、后台任务或事务外写入 |
| 启动前实时检查 | 当前身份权限、计划审批、控制版本号、输入和配置仍有效；目标实例及实际 schema/revision 与基线一致；无冲突执行；资源已预留；已拿到有效步骤许可并在首次接收窗口内启动 |
| 备份要求 | 已有数据的库必须提供与本实例和起始 revision 绑定的备份引用、时间、完整性与可恢复性证据；空目标只有在校验确认 schema 与数据均为空且无旧应用访问时，才允许标记 `empty_target_verified` |
| 兼容性要求 | 空目标走 `fresh_install`；`0001 → 0002` 须有新旧应用均兼容新增索引的依据，再继续更新服务。首批拒绝要求停机或不兼容旧应用的迁移 |
| 开始记录 | 执行首条 DDL 前，执行器持久化原操作 ID、摘要、attempt、目标库、锁、制品、授权/许可引用与 UTC 开始时间，并在数据库控制账本关联同一身份。`accepted` 仅表示可靠接收 |
| 成功确认 | 重新从目标库读取 Alembic 版本，确认唯一 head 等于目标 revision；三组后置检查全部通过；数据库成功记录与 DDL/version 同事务提交；迁移进程已停止并可核对 |

后置检查包含三个具名检查组，并与 `postconditions_digest` 绑定：

- `schema_integrity`：核对 `notes` 表的 `id`/`title`/`body`/`created_at`/`updated_at` 列、主键、空值与长度约束以及 `ix_notes_updated_at` 索引。
- `data_integrity`：核对既有数据集的行数与字段值未被破坏或丢失（空目标同样需实际观测）。
- `application_probe`：以只读会话执行与便签应用一致的列表读取与排序查询，验证结构与类型兼容，不依赖新版服务提前启动。

具体查询语句封装在平台维护的独立检查资产中，不接收调用方传入的 SQL；探测只返回结构化结论和证据引用，不返回业务正文或密钥。CLI 退出码、进程退出、服务存活或 DBOS 工作流成功都不能代替上述三组检查和实际数据库版本。

适配层在构造查询对象前，须实际认证数据库实例和执行器，核对制品与方法摘要、权限以及原操作 ID，并确认读取窗口内锁和基线未漂移，不能相信客户端自报的“账本完整”或“检查通过”。未观测到实际 revision 时，必须保持 `database_revision_observed=false`，不能用空列表冒充空库。

## 3. 五类结果与账本完整性

`operation_id + step_id` 唯一标识同一迁移意图，其 `request_digest` 及计划/目标/制品绑定不可改变。`attempt` 仅标识获准启动的实际尝试，不因超时、断线、worker 重建或回执丢失自动递增。Operation、step、摘要、目标或制品任一不符的查询结果均拒绝关联。业务日期使用 `Asia/Shanghai`，开始、查询、停止和检查记录均使用带时区的 UTC 时间戳。

执行器账本记录登记/开始事实、物理尝试、许可、停止状态与结果引用，并保留身份墓碑；目标数据库在交付适配器专用的独立 schema 中维护迁移控制账本（应用运行角色与被测代码无写权限），至少记录原操作 ID、摘要、attempt、目标与制品、起止 revision、开始与提交时间及证据引用。成功记录与业务 DDL、Alembic 版本在同一事务内写入；已知失败则须在原事务彻底结束、核对 rollback 和实际影响后再另起事务登记，不能把提交响应丢失直接当作 rollback 成功。

账本完整性须同时核对：安装与账本连续性（lineage）、原操作唯一登记与摘要、尝试序列无缺口、旧启动路径已封闭、记录未遭删除、数据库实际版本与后置检查结果，以及原物理进程和锁的当前归属。恢复旧备份、身份墓碑丢失、数据库不可达或任一侧记录缺口，都会导致完整性校验失败。默认关闭自动清理和身份复用。Alembic 版本表只代表 schema revision，不单独充当 Operation 去重账本。

| D04 结果 | 成立条件与后续处理 |
| --- | --- |
| `not_started` | 两侧账本完整、数据库处于预期基线且有明确的未启动证明；原进程不存在或已停止、锁空闲、数据库未执行任何迁移。仅“查无记录”不足以成立；确认后可进入下一节的重试资格校验 |
| `running` | 原 attempt 已登记，且执行器账本、执行锁持有者、物理进程与数据库运行状态相互一致。只可继续查询，禁止发起第二个尝试 |
| `succeeded` | 账本与物理状态可核对，目标库唯一 head 等于目标 revision，三组后置检查全部通过且迁移进程已停止。若锁仍由原操作持有，可确认迁移成功，但资源释放另按实际释放证据处理 |
| `failed_known` | 原尝试已确认停止，失败原因、实际 revision、已产生的影响与检查结果均明确并有引用；未执行的后置项如实记为 `not_run`。保留失败事实，不自动重跑、降级或回滚 |
| `unknown` | 无法确认真实影响或账本完整性（包括丢回执、记录缺失、目标/进程/锁无法观测）。保留原操作和冲突拦截，未知状态既不是失败、也不是成功或未启动 |

查询适配器应先采集并核对完整事实，再生成新的查询快照。输入为 `unknown` 时，纯校验函数始终维持 `unknown`，即便填入的目标 head 恰好相等也不会自动升级结论；只有同一操作 ID 下基于完整新证据生成的新快照（如 `succeeded`），才可解除未知状态。若声称 `succeeded` 但 head 不匹配、后置检查缺失或停止未证实，直接拒绝。回执丢失时，先查询原执行器账本、目标迁移账本和数据库状态；若目标库已成功提交，直接读取并归档成功结果，不再重发 `upgrade`。

## 4. 取消、超时与重试授权

600 秒总预算覆盖整个迁移步骤；数据库连接内设置 5 秒 `lock_timeout` 和 300 秒 `statement_timeout`，并按剩余总预算限制下一条语句执行。超时、取消、撤权或许可失效后，不再执行下一条 DDL，也不进入后续部署步骤；执行器仅向绑定了原进程启动时间的数据库 backend 发送安全取消请求，等待事务回滚或已发生的提交收尾，然后查询实际版本、账本和影响。不能把杀掉 CLI 进程、cancel 请求返回成功或连接断开直接等同于回滚成功；物理停止或提交状态未明时，保持 `unknown` 和冲突占用，禁止并发发起新迁移，也不因超时自动释放锁。

只有确认状态为 `not_started` 时，才允许沿用原 `operation_id`、`step_id` 和 `request_digest` 申请新的尝试。申请时须在启动临界区内重新校验当前权限、审批、控制版本号、输入、基线/备份/兼容条件、资源和无冲突状态，生成带唯一 `observation_id` 的实时查询快照；重试校验必须引用这份最新快照，不能复用过期的未启动记录。同时须先持久封闭原 attempt 的所有旧许可路径，再申请新许可。`check_migration_retry()` 仅做纯逻辑校验，不生成 attempt 或续期许可，调用方必须在同一启动锁下完成校验与登记。

已知失败即便数据库已完整回滚，也不得改写为 `not_started`。首批模式不启用自动失败重试；有权人员决定修复或恢复后，应基于实际基线、兼容性与备份证据创建新计划并重新审批，同时保留与原失败 Operation 的关联。计划、配置、制品摘要或起始数据库状态任一发生变化，都必须重新解析和审批，不得原地篡改原请求摘要。遇到 `unknown` 时必须先核对原操作，不能另起新 Operation 绕过阻塞。自动 `downgrade` 和自动数据库补偿默认关闭，人工备份恢复或向前修复属于独立授权流程。

Task 取消不会自动取消 Deployment；如需停止迁移，须经有权入口针对原 Operation 发起停止请求。停止确认与结果核对由独立控制路径承接，不依赖已取消的 DBOS 业务流程执行 `finally`。

## 5. 三类 Schema 的管理权责与恢复要求

| Schema 类型 | 管理方式与执行入口 | 备份、恢复与完整性要求 |
| --- | --- | --- |
| Hub 业务 schema | PostgreSQL 16.13 + Alembic 1.20.0；由 Hub 工程维护单根单 head 线性迁移链，经平台维护入口执行（P1 建立首条业务迁移后纳入版本矩阵） | 与同库 DBOS 系统表保持一致备份；恢复期间关闭写入与推进；核对实际 Alembic 版本、数据完整性、领域探测及维护账本连续性 |
| DBOS 系统 schema | 锁定 SDK **3.2.0** + PostgreSQL 16.13；仅通过 SDK 公开支持的初始化/升级入口操作，不开放跨版本升级，业务 Alembic 不写 DBOS 内部表 | 与业务数据保持一致备份；恢复后先保持恢复拦截，通过公开 SDK 接口核对工作流身份、检查点连续性与业务交接记录；分别记录系统 schema 版本、SDK 版本和 `application_version`，缺少可核验记录即记 `unknown` |
| 交付项目 schema | 按本文 §1 规则管理 PostgreSQL 16.13 / Alembic 1.20.0；由交付模块编译并审批计划，Remote Agent 执行；业务 schema、Alembic 版本与目标控制账本各自维护 | 按目标库已验证的备份方案恢复；以实际 revision、三组后置检查、兼容性与物理进程停止状态综合定论，并按 §3 核对两侧账本与安装连续性 |

三类 schema 严格解耦，互不借用版本号或验收结论。Hub/DBOS 恢复不能仅凭 `pg_restore` 退出码就恢复业务推进：旧备份与较新的远端执行事实必须先按原操作 ID 核对，再通过 D02/P4 恢复检查。交付项目的数据恢复也不会自动回滚 Hub 业务或 DBOS 状态。缺少备份可恢复性证据的既有数据变更保持关闭。

## 6. 交付物、检查与仍关闭的入口

[migration_contracts.py](../../../packages/contracts/p0/migration_contracts.py) 提供不可变、拒绝额外字段的纯数据模型：`MigrationPlan`、`MigrationBinding`、`MigrationRevision`、`MigrationPostcheck`、`MigrationQueryResult`、`MigrationRetryGate`，并由 `P0MigrationContracts` 聚合导出 Schema。纯判断函数包括：`check_migration_query()` 校验五类结果、`migration_succeeded()` 仅放行通过完整检查的成功结果、`check_migration_retry()` 校验可信未启动状态下的新尝试资格。模型上限为最多 64 条修订、每条 8 类变更声明、64 个实际 head 和 3 组后置结果，拒绝连接串、命令文本、SQL、日志正文和任意字典。

校验脚本 [check_decision_migrations.py](../../../scripts/p0/check_decision_migrations.py) 使用合成输入验证五类结果、未知状态不自动升级、head/后置缺失拦截、账本缺口、身份/摘要不符、非事务/shell/downgrade/破坏性变更/分叉拒绝以及重试校验。在 WSL Ubuntu-24.04 的 `/mnt/e/Project/CloudHelm` 目录运行：

```powershell
uv run --locked --offline python scripts/p0/check_decision_migrations.py
```

实际运行记录见 `PROJECT_PROGRESS.md` 与统一出口文档。以下入口目前保持关闭，待后续阶段补齐真实实现和环境验证后再开放：

| 尚未开放的入口 | 责任角色与后续复核点 |
| --- | --- |
| 真实交付迁移与成功查询 | 数据库、交付与执行器负责人在 P1.3/P1.4 完成实现与输入绑定，验证单事务 DDL/version/成功账本提交、实例锁、真实 revision、后置检查与许可链 |
| 已有数据目标、新旧应用兼容与安全停止 | 数据库与独立验收负责人在真实目标库验证备份恢复、数据保全、600/300/5 秒超时控制及 backend 定位 |
| 回执丢失、取消竞争、锁冲突与人工恢复 | P1 先落地基础查询与按原操作 ID 核对，P4 补齐故障注入与恢复验证；未知状态保持阻塞，无自动降级 |
| Hub 产品迁移与 DBOS 升级/恢复 | Hub 数据库与 Runtime 负责人在 P1 建立首条业务迁移与同版初始化入口，P4 落实一致备份及 SDK 支持的升级恢复流程；跨版本升级维持拒绝 |
