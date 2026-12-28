# 数据库迁移与结果查询方案

> 日期：2026-10-14（Asia/Shanghai）；最近核对：2026-12-28
> 协议版本：`decisions-r1`（完整组件与接口基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)）
> 设计依据：[D04 §9.1～9.2](../design/04-release-deployment.md#91-首批交付项目迁移模式与结果查询协议)

本方案依据 [D04 §9.1～9.2](../design/04-release-deployment.md#91-首批交付项目迁移模式与结果查询协议) 制定，身份、摘要和权限沿用 [身份认证、操作权限与迁移归属方案](identity-and-permissions.md)，步骤许可沿用 [许可时间协议与 PlanStep 方案](permit-time-protocol.md)，并落实 D04 定义的五类迁移查询结果。

## 1. 支持的迁移模式与数据库范围

CloudHelm 支持三种交付项目数据库处理方式，由项目描述符与发布规格声明，缺少声明时不会自行推断为无库：

1. **无数据库项目（`delivery.database.mode = "none"`）**：静态站点、无状态网关等项目跳过 `database_migrate` 步骤，部署后 `database_revision` 保持 `null`。
2. **线性 Alembic 迁移模式（PostgreSQL）**：适用于 Python/Alembic 项目。契约解析器 [migrations.py](../../packages/contracts/releases/migrations.py) 静态检查任意声明目录下的修订脚本，确认单根、单 head、无 `branch_labels`/`depends_on`、无 `autocommit_block`，仅支持向指定目标 `upgrade`。例如示例便签项目的迁移链为 [0001_create_notes.py](../../examples/standalone-project/backend/migrations/versions/0001_create_notes.py) → [0002_add_updated_at_index.py](../../examples/standalone-project/backend/migrations/versions/0002_add_updated_at_index.py)；原脚本中的 `downgrade` 函数不开放产品调用权。
3. **通用自定义迁移命令模式**：适用于 Go、Node.js、Java、Rust 等非 Python 或非 Alembic 项目。在项目描述符 [descriptor.py](../../packages/contracts/projects/descriptor.py) 的 `migrations` 字段（`ProjectMigrationConfig`）中声明 `service`、`command`（命令参数列表）、可选的 `version_command` 和可选的 `database_service`。Remote Agent 通过 [migration.py](../../services/remote-agent/migration.py) 在一次性隔离容器中直接以声明服务镜像运行 `command`（不经过宿主机 shell，不强加特定解释器入口）；执行成功后，若声明了 `version_command`，则再运行版本查询命令并按 `DB_REVISION_RE` 校验输出版本号与目标修订一致。

### 多版本 PostgreSQL 与托管数据库说明

- **平台控制面**：Hub 业务表与 DBOS 系统表运行在同一 PostgreSQL 16.x 实例的不同 schema 中（当前测试基线为 PostgreSQL 16.13 / 16.16）。
- **交付项目目标库**：不再限定为单一 PostgreSQL 16.13 版本，支持项目 Compose 中声明的兼容 PostgreSQL 主版本（例如 PostgreSQL 16、PostgreSQL 18，端到端测试已覆盖 PostgreSQL 18.7 搭配自定义二进制迁移命令），也支持经认证的外部托管数据库；不同项目可按自身镜像与驱动独立选型。

| 项目 | 现行约束 |
| --- | --- |
| 执行步骤 | 独立的 `database_migrate` 步骤，在服务更新前执行 |
| 线性 Alembic 约束 | 单根、单 head、单事务提交（`transactional_ddl` / `single_transaction`），仅支持向精确目标 revision `upgrade` |
| 通用自定义命令约束 | 使用已核对摘要的服务镜像在隔离一次性容器中运行参数数组；若提供 `version_command`，须解析出合法且匹配的目标版本号 |
| 执行时长上限 | 总步骤 ≤ 600 秒；Alembic 模式下锁等待 ≤ 5 秒、单条语句 ≤ 300 秒；版本查询命令超时 ≤ 120 秒 |

以下操作在计划编译阶段直接拒绝，不降级通过：

- 任意宿主机 shell 脚本或未声明、未锁定的迁移代码；
- 跨数据库或多目标同步迁移；
- 多 root/head、分支、合并、`depends_on` 或含 `autocommit_block` 的 Alembic 迁移链；
- 自动 `downgrade`、破坏数据的未审批 `DROP` 或超出时长上限的长耗时重写任务。

## 2. 迁移输入、执行锁与前后置检查

迁移请求绑定 `step_id`、已批准的 `plan_digest`、控制版本号、InputSet 摘要、目标数据库与迁移服务、迁移制品及脚本或命令摘要、起止版本、超时预算、备份与兼容性依据以及后置检查方法摘要。数据库凭据仅经平台配置引用解析，不以明文或值哈希出现在公开模型、日志或计划正文里。

执行锁按数据库实例加锁，锁标识为 `migration:{database_instance_id}`（不按 schema 拆分）：

- Hub 在事务内拦截同一实例的并发迁移冲突；
- 目标执行器在启动锁内确认旧尝试与旧许可已作废后登记新尝试，Alembic 适配器在迁移连接上获取 PostgreSQL session advisory lock（锁键为 `UTF8("cloudhelm:migration-lock:v1" + U+0000 + database_instance_id)` 的 SHA-256 前 8 字节，按有符号大端整数解释）；通用命令迁移在启动前检查同名临时容器状态并拒绝与运行中的迁移容器并发。
- CLI 进程 PID 或队列槽都不能替代执行锁；数据库连接断开可能会释放 advisory lock，但不会自动解除 Hub 侧的冲突拦截或资源占用。

| 检查阶段 | 必须满足的条件 |
| --- | --- |
| 编译计划 | 核对制品摘要与迁移声明：Alembic 模式验证单根单 head、精确起止版本、单事务与允许变更类型；自定义命令模式验证服务存在、命令参数数组合法且版本查询配置完整 |
| 启动前实时检查 | 当前身份权限、计划审批或预授权、控制版本号、输入和配置仍有效；目标实例与起始版本和基线一致；无冲突执行；资源已预留；已拿到有效步骤许可并在 5 秒启动窗口内启动 |
| 备份要求 | 已有数据的库必须提供与本实例和起始版本绑定的备份引用、时间、完整性与可恢复性证据；空目标只有在校验确认 schema 与数据为空且无旧应用访问时，才允许标记 `empty_target_verified` |
| 兼容性要求 | 新空目标走 `fresh_install`；存量升级须有新旧应用兼容的依据，不支持未审批停机或不兼容旧应用的静默迁移 |
| 开始记录 | 执行前持久化原操作 ID、摘要、attempt、目标库、锁、制品、许可引用与 UTC 开始时间；HTTP `202 Accepted` 仅表示请求已受理 |
| 成功确认 | 重新核对目标库实际版本（Alembic 读取唯一 `alembic_version` head，自定义命令通过 `version_command` 或独立核对记录确认）与后置检查全部通过；迁移进程已停止并落盘记录 |

标准后置检查包含三个具名检查组，并与 `postconditions_digest` 绑定：

- `schema_integrity`：核对目标表结构、列约束与索引完整；
- `data_integrity`：核对既有数据集的行数与关键字段未被破坏（空目标同样需实际观测）；
- `application_probe`：以只读方式核对应用查询兼容，不依赖新版服务提前启动。

具体检查逻辑封装在平台或独立验收资产中，不接收调用方传入的任意 SQL；探测只返回结构化结论和证据引用，不返回业务正文或密钥。进程退出码、容器退出或 DBOS 工作流结束都不能单独代替实际数据库版本和后置检查。

## 3. 五类结果与账本完整性

`operation_id + step_id` 唯一标识同一迁移意图，其 `request_digest` 及计划、目标和制品绑定不可改变。`attempt` 仅标识获准启动的实际尝试，不因超时、断线、worker 重建或响应丢失自动递增。Operation、step、摘要、目标或制品任一不符的查询结果均拒绝关联。业务日期使用 `Asia/Shanghai`，开始、查询、停止和检查记录均使用带时区的 UTC 时间戳。

执行器账本保存登记与开始事实、物理尝试、许可、停止状态、迁移结果记录（如 `database-migrate-receipt.json`）与作废标记；Alembic 模式下目标库另在独立 schema 中维护迁移控制账本（应用运行角色无写权限），成功记录与业务 DDL、Alembic 版本在同一事务内写入。已知失败须在原事务彻底结束、核对 rollback 和实际影响后再登记，不能把提交响应丢失直接当作回滚成功。

| D04 结果 | 成立条件与后续处理 |
| --- | --- |
| `not_started` | 两侧账本完整、数据库处于预期基线且有明确的未启动证明；原进程不存在或已停止、锁空闲、数据库未执行任何迁移。仅“查无记录”不足以成立；确认后可进入下一节的重试资格校验 |
| `running` | 原 attempt 已登记，且执行器账本、执行锁持有者、物理进程或临时容器与数据库运行状态相互一致。只可继续查询，禁止发起第二个尝试 |
| `succeeded` | 账本与物理状态可核对，目标库实际版本等于目标修订，后置检查全部通过且迁移进程已停止。若锁仍由原操作持有，可确认迁移成功，资源释放另按实际释放证据处理 |
| `failed_known` | 原尝试已确认停止，失败原因、实际版本、已产生的影响与检查结果均明确并有引用；未执行的后置项如实记为 `not_run`。保留失败事实，不自动重跑、降级或回滚 |
| `unknown` | 无法确认真实影响或账本完整性（包括响应丢失、记录缺失、目标/进程/锁无法观测或 `version_command` 核对失败）。保留原操作和冲突拦截，未知状态既不是失败、也不是成功或未启动 |

响应丢失时，先查询原执行器账本、本地迁移记录和目标数据库状态；若目标库已成功提交并符合目标版本与后置检查，直接读取并归档成功结果，不再重发迁移。

## 4. 取消、超时与重试授权

600 秒总预算覆盖整个迁移步骤；Alembic 模式下数据库连接另设 5 秒 `lock_timeout` 和 300 秒 `statement_timeout`。超时、取消、撤权或许可失效后，不再执行下一条变更，也不进入后续部署步骤：执行器停止后续执行、按数据库协议取消正在运行的语句或终止超时迁移容器，随后查询实际版本、账本和影响。不能把杀掉进程或连接断开直接等同于回滚成功；物理停止或提交状态未明时，保持 `unknown` 和冲突占用，禁止并发发起新迁移，也不因超时自动释放锁。

只有确认状态为 `not_started` 时，才允许沿用原 `operation_id`、`step_id` 和 `request_digest` 申请新的尝试。申请时须在启动锁内重新校验当前权限、审批或预授权、控制版本号、输入、基线、备份、兼容条件、资源和无冲突状态，作废原 attempt 的全部旧许可路径，再申请新许可。

已知失败即便数据库已完整回滚，也不得改写为 `not_started`，默认不启用自动失败重试。有权限的用户决定修复或恢复后，应基于实际基线、兼容性与备份证据创建新计划并重新审批，同时保留与原失败 Operation 的关联。计划、配置、制品摘要或起始数据库状态任一发生变化，都必须重新解析和审批。自动 `downgrade` 和自动数据库补偿默认关闭；业务应用回滚不自动回退数据库，需覆盖或恢复业务数据时走单独审批的数据恢复入口。

Task 取消不会自动取消 Deployment；如需停止迁移，须经有权限的入口针对原 Operation 发起停止请求。停止确认与结果核对由独立控制路径承接，不依赖已取消的 DBOS 业务流程执行 `finally`。

## 5. 三类 Schema 的管理权责与恢复要求

| Schema 类型 | 管理方式与执行入口 | 备份、恢复与完整性要求 |
| --- | --- | --- |
| Hub 业务 schema | PostgreSQL 16.x + Alembic 1.20.0；由 Hub 工程维护单根单 head 线性迁移链，经空库初装或平台维护入口管理 | 与同库 DBOS 系统表保持一致备份；恢复期间关闭写入与推进；核对实际 Alembic 版本、数据完整性与维护账本连续性 |
| DBOS 系统 schema | 锁定 SDK **3.2.0** + PostgreSQL 16.x；仅通过 SDK 公开支持的初始化/升级入口操作，不开放跨版本升级，业务 Alembic 不写 DBOS 内部表 | 与业务数据保持一致备份；恢复后先保持恢复拦截，通过公开 SDK 接口核对工作流身份、检查点连续性与业务交接记录；分别记录系统 schema 版本、SDK 版本和 `application_version` |
| 交付项目 schema | 支持线性 Alembic（PostgreSQL）或通用自定义迁移命令（支持多版本 PostgreSQL 及项目声明数据库）；由交付模块编译并审批计划，Remote Agent 执行 | 按目标库备份方案恢复；以实际版本、后置检查、兼容性与迁移进程停止状态综合定论，并核对两侧账本与安装连续性 |

三类 schema 严格解耦，互不借用版本号或验收结论。Hub/DBOS 恢复不能仅凭 `pg_restore` 退出码就恢复业务推进：旧备份与较新的远端执行事实必须先按原操作 ID 核对，再恢复控制面派发。交付项目的数据恢复也不会自动回滚 Hub 业务或 DBOS 状态。

## 6. 现行源码与验证入口

- 线性 Alembic 静态解析契约：[packages/contracts/releases/migrations.py](../../packages/contracts/releases/migrations.py)
- 项目通用迁移配置契约：[packages/contracts/projects/descriptor.py](../../packages/contracts/projects/descriptor.py)（`ProjectMigrationConfig`）
- 远端通用迁移命令执行器：[services/remote-agent/migration.py](../../services/remote-agent/migration.py)
- 端到端通用发布与 PostgreSQL 18 自定义迁移验证：[universal_compose_release.py](../../tests/e2e/universal_compose_release.py)、[universal_project_matrix.py](../../tests/e2e/universal_project_matrix.py)（验收记录见 [universal-dev.md](../acceptance/universal-dev.md)）
