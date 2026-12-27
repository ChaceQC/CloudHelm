# CloudHelm 项目进度

本文件记录实际开发、验证与交付状态（按 `Asia/Shanghai` 日期记录，运行时间戳采用带时区的 UTC）。设计版本见[详细设计索引](docs/design/README.md#2-版本规则)；当前任务拆解与入口见[项目计划](PROJECT_PLAN.md)，已验证能力范围见[支持矩阵](docs/acceptance/support-matrix.md)。

## 2026-12-27 后端重构阶段 8 完成（42 项全部收官）

- **同版切换核查与遗留清理（CUT-01）**　对照 [legacy.md](docs/acceptance/backend-refactor/legacy.md) 逐项复查确认 5 大类旧业务入口（含 14 处 `work_items` 模块外写入、3 类非开发操作建 Task、按名猜构建节点、4 处推断线上版本）全部清零；对齐 [hub_baseline.sql](database/migrations/hub_baseline.sql) 与 SQLAlchemy 元数据（精确一致 121 张表 / 78 个索引，删掉 `projects.default_deployment_resources` 废列与冗余索引 `ix_incidents_project`，补录 `database/models.py` 2 项表模块和 5 个 SQLAlchemy 索引）；清理 `incident_investigations.command_id` 兼容与双写、`_fallback_incident_live_source`、`inspect_compose` 双签名、`current_plan` 薄转发和跨模块私有 `_insert_task`，消除 `modules/sync/application.py` 对 `modules/projects` 的最后一条反向依赖；定向清理 3 个零引用废弃旧开发镜像（`cloudhelm-stagec-demo-api:test`、`cloudhelm-reference-backend:p0.2-r1`、`cloudhelm-reference-frontend:p0.2-r1`）。
- **修复两个真实缺陷**　① 修复 [deployment_adoption.py](modules/projects/deployment_adoption.py) 在 `follow_latest=True` 跟随分支最新提交建任务时漏登记 `SourceRevision` 与保活引用的问题（`task_source_branch` 恢复通过）；② 根治阶段 8 联验抓出的 `users` 与 `environment_bindings` 并发死锁：在 [deployment_store.py](modules/delivery/deployment_store.py) 拆出不加锁的 `read_binding` 替换 [modules/operations/queries.py](modules/operations/queries.py) 里只读查询误用的 `lock_binding`，并统一 [autopilot_handlers.py](modules/operations/autopilot_handlers.py) 与 [remediation.py](modules/operations/remediation.py) 按 `users / project_policies → environment_bindings → incidents → incident_investigations / incident_remediation_states` 加锁；同步修复 `dual_env_static_site.py` 与 `universal_compose_release.py` 的滞后断言。
- **阶段 8 整体验收套件与文档收尾（CUT-02）**　新建模块化验收套件 [tests/integration/cutover/](tests/integration/cutover/)（12 个模块），覆盖独立 `hub-api`/`hub-worker`/`runner_agent`/`remote-agent` 真实多进程协作与单实例锁、`AUTO-06` 三组无人值守主流程，以及 `CUT-02` A～J 十组端到端场景（含非默认分支流式输出中途暂停恢复、双工作项依赖+接管+人测退回、零模型双环境部署与双证据撤销、同宿主机双向容量竞争与磁盘回收唤醒、首步前断线清理与拉取失败分流、数据库迁移三态中断核对、本地 HTTP Webhook 告警与复发链、线上旧版隔离修复与回合并留痕、独立进程断客户端推进与 QRY-01/03 实测，以及真实多服务 Docker 容器缺证书另发 V2 重启后补齐原 V1 与单独换证不重启无关服务）。同步更新 [支持矩阵](docs/acceptance/support-matrix.md)、[阶段 8 记录](docs/acceptance/backend-refactor/phase-8.md)、39 份现行手册/README/设计基线与 [项目计划](PROJECT_PLAN.md)。
- **验证**　[阶段 8 记录](docs/acceptance/backend-refactor/phase-8.md)汇总完整命令与耗时：在最终锁定候选上一次通过 `tests.integration.cutover --with-auto06` 全部 12/12 组（`839.472s`）与 `phase6_operations` 5/5 组（`76.396s`）；全仓 757 个 Python 文件 AST 与内部导入 0 错、121 表 / 78 索引一致、5 组契约规则、三份 OpenAPI（`hub-api-r36` / Remote `0.16.0` / Runner `0.4.0`）、48 项 Git 视图、OCI 归档、示例后端锁（22 包）与 Node 22.23.2 容器内示例前端构建（30 模块）、121 表空库分权隔离、全量 30 项领域集成回归以及 Windows Desktop 契约核对、183 模块前端构建和 33/33 Rust 单测全部通过。未执行真实付费模型调用、公网 TLS 与第三方告警渠道、跨机独立 Runner 断网重启、24 小时压测及原生窗口人工走查。
- **进行中与阻塞**　无。后端重构阶段 0～8（42 项）全部收官；下一步按 [PROJECT_PLAN.md](PROJECT_PLAN.md#3-重构完成后的产品交付与整体验收目标) 推进最终产品交付与评估实验。

## 2026-12-27 后端重构阶段 7 完成

- **独立查询模块与分页摘要（QRY-01）**　新建 [modules/queries/](modules/queries/) 统一承担只读聚合与列表查询（全部走 `pools.normal`），迁入首页概览（`GET /overview`、`overview-r1`）、项目待办（`GET /inbox`）、操作列表（`GET /operations`）与交付进度（`GET /deliveries/{delivery_id}`），新增任务、版本、部署计划、故障与交付 6 个游标分页接口，彻底删除旧 `GET /snapshot`、`SyncSnapshot`/`SyncObject` 及 10 个旧查询文件，消除 100 条/2 MiB 硬限与逐任务 `task_view()` 循环；首页无论 1 个、8 个还是 110 个任务均固定 22 条 SQL 与 1 条审计（改前 1/8 任务分别为 68/404 条 SQL，超 100 条报 409）。同步更新 `hub_baseline.sql` 补齐 5 个分页复合索引与 `deployment_plans.delivery_id` 可空外键列。
- **同步彻底解耦与客户端切换（QRY-02）**　`modules/sync/` 仅保留事件追加、游标分派和批次读取，解除全部业务视图反向导入；`/events` SSE 迁离 `control` 池并接入 PostgreSQL 通知唤醒。Windows Desktop 新增 [usePaginatedQuery.ts](apps/desktop/src/lib/usePaginatedQuery.ts) 与 [syncDomains.ts](apps/desktop/src/lib/syncDomains.ts)，重构 [useHub.ts](apps/desktop/src/useHub.ts) 与各列表/详情面板接入游标分页和按需详情，去掉 20 秒 `/inbox` 与 25 秒故障常驻轮询，整批处理事件后再推进游标；项目权限变化或 403 时通过 Tauri 新增 `hub_unsubscribe` 断开旧流并清空缓存重建，不误踢整站会话；Rust 层 `stream.rs` 兼容 SSE 注释心跳与 `\r\n` 帧，`security.rs` 升级至 `hub-api-r36` 并放行全部新路由。
- **日志流降噪与任务摘要优化（QRY-03）**　在 [database/uow.py](database/uow.py) 引入短事务 `auth_cache` 与写后失效机制，合并 `clock_timestamp()` 查询并消除同事务重复锁表与查会话（不同动作仍独立鉴权记审计）；新建 [database/notifications.py](database/notifications.py) 用 API 进程单条共享 `LISTEN` 连接（总占 4 <= 6）接收日志与同步提交后通知，空闲日志 SSE 释放连接并按 `[5.0, 8.0, 12.0]` 秒退避兜底，25 秒空闲连接从 95～96 事务 / 1,805～1,824 SQL / 190～192 审计降为 **3 事务 / 27 `normal` SQL / 0 `control` SQL / 8 审计**，并发取消命令 122.7ms 返回 202，活跃日志首帧延迟 11.5ms，撤权即停发。任务摘要经 `batch_task_workspace_read_specs_in_uow` 单事务批量拉取工作区并在事务外读描述文件，1 个与 8 个真实工作区均为 **42 SQL / 权限表 7 SQL**（0 增长）。
- **交付进度联动与无人值守闭环（AUTO-06）**　初装 `INSERT deployment_plans` 写入 `delivery_id`，10 处领域视图一致透出 `delivery_id`；`release.prepare_deployments` 统一使用 `subject_kind="delivery"` 并删除按连字符切分 `dedupe_key` 的脆弱逻辑；新建 [modules/delivery/waking.py](modules/delivery/waking.py) 补齐宿主机容量释放、节点观测、执行器核对、构建终态、重启许可失效、维护/取消锁释放、应急交还与监测恢复/回退全部 7 类等待唤醒（同时过滤已审批执行的旧交付，避免心跳复活旧单）；修复 `repair_live.py` 对 `task_merge` 来源 Release 触发自动修复时报 `repair_repository_mismatch` 的缺陷。Desktop 新增统一交付进度抽屉，支持从任务、版本、环境、计划、待办、操作与故障页一键跳转并执行控制与查看原操作。Hub 接口升级为 `hub-api-r36`（207 路径 / 253 操作 / 511 Schema），工作流应用保持 `0.21.0`。
- **验证**　[阶段 7 记录](docs/acceptance/backend-refactor/phase-7.md)列出完整命令、性能实测数据与时间线：734 个 Python 文件 AST 语法与内部导入 0 错、旧符号 0 残留、5 组契约规则、3 份 OpenAPI 快照（`hub-api-r36`）、48 项 Git 视图、OCI 归档、示例后端依赖锁、121 表空库初始化与分权隔离、阶段 7 专项性能与 AUTO-06 无人值守套件（`tests.integration.queries.phase7_queries_and_auto06`，4 组全绿，408.9s，含真实重启 DBOS Worker 子进程的 3 组场景）、`snapshot_and_stream` 与 7 项既有领域集成回归（`task_start`、`deployment_analysis`、`autopilot_development`、`deployment_authorization`、`phase4_pipeline`、`phase5_environment`、`phase6_operations`）以及 Windows Desktop 契约检查、183 模块前端构建与 33/33 Rust 单测全部通过。未执行示例前端构建、全矩阵 `tests.e2e.*`、真实付费模型调用、真实远端 SSH 部署与原生窗口人工走查。
- **进行中与阻塞**　无。下一步进入阶段 8 [CUT-01](docs/implementation/backend-refactor/07-integration.md#cut-01)。

## 2026-12-27 后端重构阶段 6 完成

- **精确秒级采样与队列隔离（OPS-01）**　新增 `probe_schedules` 表并在 `probe_samples` 记录 `scheduled_at`、`expires_at`、`gap_before`、`gap_reason` 与 `sampler_error`，删除 [sampling.py](modules/operations/sampling.py) 与 [incidents.py](modules/operations/incidents.py) 的整分钟截断换算，覆盖 15～3600 秒（含 90 秒）周期与漏采缺口留痕；将机外探针与通知拆至独立 DBOS 队列 `external_probes`（默认并发 4，5 秒调度，按环境并发入队 `operations.external_probe_batch.v1`）与 `notifications`（并发 2，15 秒调度），单环境超时不再阻塞其他环境、告警派发或维护队列；Remote Agent [probes.py](services/remote-agent/probes.py) 支持按环境并发执行并跳过超期作业；桌面端 [EnvironmentProbes.tsx](apps/desktop/src/components/EnvironmentProbes.tsx) 分别展示最后观测时间、下次计划采样时间与漏采原因。
- **事故分组、复发新建与恢复窗口（OPS-02）**　容器异常按服务拆分 `group_key`（`container:{service}:service_not_running`），建单时固化触发样本 `trigger_sample` 与环境来源快照 `live_source`；删除 `resolved -> investigating` 的 `reopened` 路径，观察期失败留在原单（`regressed`），`resolved` 后再次连续失败时直接新建事故并设置 `previous_id` 关联旧单，自动触发新初诊、新通知与新调查；[queries.py](modules/operations/queries.py) 将建单固化来源与环境当前运行态拆开返回；恢复窗口按单条事故核对活跃操作、观测新鲜度、容器/漂移状态与业务探针，无业务探针环境明确返回 `has_business_probes=false` 与 `recovery_note`。
- **通知留痕、渠道回查与确认解耦（OPS-03）**　沿用 `notification_outbox` 并新增 `notification_attempts` 记录每次发送、回查与人工核对，记录策略修订、静默/冷却原因与升级原因；网络超时或响应丢失后保持 `status="unknown"`，`webhook` 渠道在事务外按原通知 ID 回查，不支持或无法确认时转入 `manual_required` 并通过 `POST .../actions`（`action="reconcile_notification"`）支持人工核对；人工确认只停止升级而不改业务恢复状态，业务恢复后停发旧告警并送出恢复通知；同步重构桌面端 [IncidentDetailPane.tsx](apps/desktop/src/components/IncidentDetailPane.tsx) 拆开展示人工确认、未恢复原因、渠道尝试记录与人工核对操作。
- **统一处置时间线与无原任务多次修复（OPS-04）**　新增 `incident_responses`、`incident_investigation_runs` 表并将 `incident_repairs` 主键改为 `response_id`（`emergency_budgets` 改用 `(incident_id, task_id)` 复合外键），经 [responses.py](modules/operations/responses.py) 与 `GET /incidents/{incident_id}/responses` 按时间实时聚合调查、重启、回滚、数据恢复、代码修复与回合并状态；删除 `RepairSource.original_task_id` 与旧单修复复用路径，从未经过 AI 开发的 Release 也可直接创建修复任务，支持多次调查、多次补充修复以及混合版本按 `target_services` 定位来源，同步更新优先排队（`?task_id=`）、应急预算、回合并和桌面端调查/修复/资源面板。
- **故障自动处置与限额继承（AUTO-05）**　新增 `incident_remediation_states` 表与 [remediation.py](modules/operations/remediation.py)，注册 `incident.auto_remediate` 工作流，串联调查完成、无模型降级、重启/部署失败与返工超限回调；按项目策略与环境预授权交集执行自动重启、安全历史版本回滚或自动修复，限制单事故各自动动作最多 1 次，数据恢复与本机应急只走人工审批；修复 [preauthorization.py](modules/delivery/preauthorization.py) 与 [deliveries.py](modules/projects/deliveries.py) 让修复维护分支自动重上原故障环境并防越权，在 [development_rework.py](modules/collaboration/development_rework.py) 继承事故返工与预算上限，监测断连、冲突操作、未知费用或触及限额时停手并派发 `remediation_stopped` 告警，支持策略开启 `auto_close_resolved_incidents` 自动关单。软件版本保持 `0.35.0`，工作流应用升级至 `0.21.0`（10 队列），Hub 接口升级至 `hub-api-r35`，Remote 通道升级至 `0.16.0`，数据库初装脚本包含 121 张业务表。
- **验证**　[阶段 6 记录](docs/acceptance/backend-refactor/phase-6.md)列出命令与结果：722 个 Python 文件 AST 语法与内部导入 0 错、5 组契约规则、三份 OpenAPI（`hub-api-r35` Hub 207 路径 251 操作 503 Schema / Remote `0.16.0` 23 路径 / Runner `0.4.0` 13 路径）、48 项 Git 文件视图、OCI 归档内容、示例后端依赖锁（22 包）、121 张业务表空库初始化与双角色权限隔离、阶段 6 专项集成测试（`tests.integration.operations.phase6_operations`，5 组 29 项，74.3s）、10 项既有领域集成回归（含 `deployment_analysis`/`incident_investigation`、`phase5_environment`、`phase4_pipeline`、`deployment_authorization`、`autopilot_development`、`task_start`、`backup_restore`、`oci_backup`、`oci_selection_backup`、`snapshot_and_stream`）以及 Windows Desktop 契约检查、181 模块前端构建、25/25 Rust 单测与全仓文档 UTF-8/零断链校验全部通过。未执行示例前端构建、长耗时全矩阵 `tests.e2e.*`（已完成 `universal_monitoring.py` 协议同步及 AST/导入校验）、真实付费模型调用、公网第三方通知渠道送达、真实远端 SSH 部署与原生 Tauri 窗口人工走查。
- **进行中与阻塞**　无。下一步进入阶段 7 [QRY-01](docs/implementation/backend-refactor/07-integration.md#qry-01)。

## 2026-12-26 后端重构阶段 5 完成

- **线上版本拆分与统一规划（ENV-01、ENV-02）**　拆分 `environment_bindings` 为已采用配置、上次确认线上版本、目标版本与 `active_operation_id`，新建 [environment_state.py](modules/delivery/environment_state.py) 统一解释线上版本、逐服务来源与执行器接管等待，删掉 [drift.py](modules/operations/drift.py) 的 `effective_plan_id`（7 处调用）及按时间戳猜测部署编号的逻辑；将回滚路由从 `routes_backups.py` 迁入 [routes_delivery.py](services/hub-api/routes_delivery.py)，实现迁入 [modules/delivery/rollback.py](modules/delivery/rollback.py) 并删除 `modules/operations/rollback.py` 与 `_create_acknowledged_rollback_plan` 旁路，正常部署、应用回滚和中断恢复统一走 `create_plan` / `plan_steps`，按服务启动输入计算 `service_config_digest` 精确得出 `downtime_services`；应用回滚不动业务库，缺库版本或迁移链不兼容直接返回 409。同步更新桌面端三态密钥展示、按线上配置对比差异、`/config-preview` 建计划弹窗与指定 Release 回滚弹窗。
- **远端核对、最小化密钥下发与数据库准备（ENV-03）**　新增 `POST /remote/v1/operations/{operation_id}/status`，节点重连先查 Hub 状态并在未发许可且已终止时调用 `discard_unissued` 清理本地 `active` 记录；重写清理核对，支持 `registry` 模式、无库静态站、自定义服务名、一次性初始化容器与二次首装失败清理；`bundle-inputs` 按步骤和服务最小化下发密钥，按声明槽位区分多服务同名变量；删除 [containers.py](services/remote-agent/containers.py) 机密文件改属主失败降级 `0444` 的逻辑并将落盘校验提前到停容器之前；拆出 `database_prepare` 步骤排在迁移前实测 TCP 连通与 Alembic 版本；迟到回报仅归档事件 `deployment.late_step_archived`；`DeploymentPlan.max_runtime_seconds` 上限收紧至 `2040`。
- **独立环境维护与通道解耦（ENV-04、ENV-05）**　新建 [modules/maintenance/](modules/maintenance/) 并删除 `modules/operations/{restart,restart_remote,restart_tables,backups,backup_tables}.py`；`incident_restarts` 改为 `environment_restarts`（`incident_id` 可空），重启路由迁至 `/environments/{binding_id}/restarts*`，无故障也能直接重启常驻服务，新增独立权限 `maintenance.request` / `maintenance.approve`，环境预授权支持 `restart` 与 `backup`、数据恢复强制人工审批；备份和恢复改走在线许可（`POST /remote/v1/{backups,restores}/permits`），恢复中断出现部分覆盖时回报 `status="unknown"`、`partial_overwrite=True` 与受影响清单。拆出 [deployment_remote.py](modules/delivery/deployment_remote.py)，`RemotePollResult` 改用单独的 `kind` 判别字段，探针按到期时间每批最多下发 64 条并返回 `has_more_probes`，节点新增 [probes.py](services/remote-agent/probes.py) 后台线程经 `/probes/reports` 与 `/evidence` 异步上报，不阻塞控制通道和停止命令。
- **预授权自动部署与监测启用（AUTO-04）**　`DeploymentApproval` 持久化 `delivery_id` 与预授权摘要，撤销或缩小预授权同事务停止活跃操作并过滤旧计划；新增 [monitoring_activation.py](modules/operations/monitoring_activation.py) 与 `deployment_monitoring_observations` 表，部署确认后自动启用监测策略并核对服务入口，等首轮有效样本全部通过后才同事务唤醒下一个环境。软件版本保持 `0.35.0`，工作流应用升级至 `0.20.0`，Hub 接口升级至 `hub-api-r34`，Remote 通道升级至 `0.15.0`，数据库初装脚本包含 116 张业务表。
- **验证**　[阶段 5 记录](docs/acceptance/backend-refactor/phase-5.md)列出命令与结果：717 个 Python 文件 AST 语法与内部导入 0 错、5 组契约规则、三份 OpenAPI（`hub-api-r34` Hub 205 路径 249 操作 493 schema / Remote `0.15.0` 23 路径 / Runner `0.4.0` 13 路径）、48 项 Git 文件视图、OCI 归档内容、示例后端依赖锁（22 包）、116 张业务表空库初始化、阶段 5 专项集成测试（`tests.integration.delivery.phase5_environment`，6 组 34 项，65.9s）、21 项既有领域集成回归（含真实 WSL Docker 容器测试 `dual_env_static_site` 与 `secrets_and_mounts`）以及 Windows Desktop 契约检查、181 模块前端构建、25/25 Rust 单测与全仓文档 UTF-8/零断链校验全部通过。未执行示例前端构建、长耗时全矩阵 `tests.e2e.*`（已完成 3 份 E2E 脚本协议同步、AST 与模块导入检查）、真实付费模型调用、公网镜像仓库推拉、真实远端 SSH 部署与原生 Tauri 窗口人工走查。
- **进行中与阻塞**　无。下一步进入阶段 6 [OPS-01](docs/implementation/backend-refactor/06-operations.md)。

## 2026-12-26 后端重构阶段 4 完成

- **源码版本与配置清单（REL-01）**　新建 [modules/repositories/](modules/repositories/)，拆出 `repositories`、`source_revisions`、`repository_operations` 与 `git_credentials*` 表并删掉旧 `modules/projects/source_*.py`；登记提交前核对内容并写入 `refs/cloudhelm/revisions/<source_revision_id>` 保活引用；工作区与 `CandidateSnapshot` 显式引用 `source_revision_id`；路由切换至 `/repositories*` 与 `/source-revisions*`；Compose 编译器保留 `${VAR:-default}` 来源、解耦变量与密钥来源、支持 `env_file` 与原生 `secrets`/`configs.file`，重命名 `ComposeRuntimeInput` 并清理 `ProjectServiceSpec` 死字段，导入检查收口输出逐服务配置清单与变更差异。
- **独立构建与多副本制品（REL-02、REL-03）**　新建 [modules/builds/](modules/builds/)，取消 `build_runs` 对 `tasks`/`task_inputs` 的必填外键，按 `source_revision` 与 `candidate` 双来源构建并切换至 `/api/projects/{project_id}/builds*` 及 `builds.build.v1` 工作流，支持无任务直接构建与同输入复用。在 [modules/artifacts/](modules/artifacts/) 新增 `artifact_contents` 与 `artifact_locations` 表，按目标安装与平台解析同机/跨机副本（坏副本自动切换、全坏报服务角色与摘要），并接入镜像仓库按摘要拉回校验登记。
- **独立发布验证与 Release（REL-04、REL-05）**　新建 [modules/releases/](modules/releases/)，拆出 `source_acceptances`、`release_validations` 与 `releases` 表及 `releases.validate.v1` 工作流；删掉 `deployment_prepare.py` 与前端 `CreateDeliveryModal.tsx` 从验证配置借值的逻辑；`POST /releases` 改为仅传 `validation_operation_id` 并按输入摘要去重，`ReleaseManifest`（`release-manifest-r2`）去掉单位置字段并将 `task_id` 改可选；建计划、审批、`check_approval_current` 与步骤许可签发前统一回查 Release 有效性；清理全仓 `release.task_id` 必填依赖；`deployment_rework.py` 实现配置缺项、节点/容量、代码返工三路分流。
- **按序部署与客户端同步（AUTO-03）**　新增 `POST /deliveries`、`GET /environments/{binding_id}/config-preview` 与持久化表 `delivery_config_todos`；`handle_release_prepare_deployments` 严格按目标顺序逐环境推进，前序环境通过 `health_verify` 后再唤醒下一环境；缺配置待办不因新发 Release 消失，保存并采用配置后同事务唤醒原交付继续部署原版本。同步更新 Desktop React 页面、Tauri Rust 安全白名单/校验、三份 OpenAPI 快照（`hub-api-r33`）与 `agent-contract.generated.ts`，工作流应用升级至 `0.19.0`。
- **验证**　[阶段 4 记录](docs/acceptance/backend-refactor/phase-4.md)列出命令与结果：707 个 Python 文件 AST 语法与内部导入 0 错、5 组契约规则、三份 OpenAPI（`hub-api-r33`，Hub 205 路径 / Remote 18 路径 / Runner 13 路径）、48 项 Git 视图与保活引用、OCI 内容校验、示例后端锁与 OpenAPI、115 张业务表空库初始化、阶段 4 专项 6 组端到端集成测试（`tests.integration.releases.phase4_pipeline`）、16 项既有领域集成回归以及 Windows Desktop 契约/前端构建/25 项 Rust 单测全部通过。未执行示例前端构建、长耗时全矩阵 E2E、真实付费模型调用、远端 SSH 部署与原生窗口人工走查。
- **进行中与阻塞**　无。下一步进入阶段 5 [ENV-01](docs/implementation/backend-refactor/05-environment.md)。

## 2026-12-26 后端重构阶段 3 完成

- **脚本与测试分家（LAY-01）**　清理 `scripts/` 下 96 个失效脚本与旧演练，拆分为 `scripts/stack/`、`scripts/ops/`（仅留正式运行栈与运维 CLI）和 `tests/{fixtures,contracts,integration,e2e}/`；`probe_development_storage.py` 迁入 [development_storage_probe.py](services/dev-runner/development_storage_probe.py)；[.github/workflows/check.yml](.github/workflows/check.yml) 补齐 `scripts/`、`tests/` 语法和全仓 AST 内部导入检查。
- **契约包按业务域重组（LAY-02）**　删除 `packages/contracts/{p0,p1,p2}` 与 6 个零引用历史文件，重组为 16 个业务域子包（86 个模块，0 循环依赖、0 反向导入 `modules.*`）、[openapi/](packages/contracts/openapi/) 与 `data/model_prices/`，将 `delivery_digest` 下沉到 [primitives.py](packages/contracts/common/primitives.py) 并重写全仓导入，重组时三份 OpenAPI 保持字节级一致。
- **清除阶段标识与协议切换（LAY-03）**　拆分 `infra/p1/` 为 `infra/test-postgres/`、`infra/runtime/buildkit.apparmor` 与 `infra/reference-build/`；重命名 5 份桌面端样式文件与 61 个 `.ch-p4*` 类名（`.ch-incident-filter-*` 避开 `shell.css` 冲突）；全仓协议、事件、命令、Docker 标签与错误码统一去掉阶段前缀，Hub 接口升级为 `hub-api-r32`，收口双写常量并修复 [useHub.ts](apps/desktop/src/useHub.ts) 的 `verification-r2` 版本失配，同步更新三份 OpenAPI、`agent-contract.generated.ts` 和示例项目。
- **文档大清理与纠错（LAY-04）**　清理 195 份过时验收、计划、决策、手册与旧架构稿；总设计书改名为[云舵 CloudHelm 毕设设计书.md](云舵%20CloudHelm%20毕设设计书.md)并删 `06a-workpackages.md`；按现行代码修准设计文档、8 篇决策、23 篇无前缀开发手册（合并 [emergency-recovery.md](docs/development/emergency-recovery.md)）、[支持矩阵](docs/acceptance/support-matrix.md)及组件 README；重绘 [CloudHelm-architecture.png](docs/architecture/CloudHelm-architecture.png)（同步 `.drawio`/`.svg`）；瘦身 [PROJECT_PLAN.md](PROJECT_PLAN.md) 与本文件，回刷重构计划链接。
- **验证**　[阶段 3 记录](docs/acceptance/backend-refactor/phase-3.md)列出命令与结果：680 个 Python 文件 AST 语法与内部导入、4 项契约检查、三份 OpenAPI（`hub-api-r32`）、示例后端锁文件、空库初始化、核心域集成测试、Windows Desktop 契约/前端构建/25 项 Rust 单测及全仓 77 份 Markdown 零断链校验全部通过。未执行示例前端构建、付费模型调用、真实远端 SSH 部署和原生窗口人工走查。
- **进行中与阻塞**　无。下一步进入阶段 4 [REL-01](docs/implementation/backend-refactor/04-release.md)。

## 2026-12-26 更新后端重构文档并新增阶段 3

- **已完成**　整理[后端重构总计划](docs/implementation/backend-refactor/README.md)及各专题文档表述，新增独立阶段 3（[LAY-01～04](docs/implementation/backend-refactor/03-layout.md)，按功能域重整 `scripts/`/`tests/`、`packages/contracts/`、源码与桌面端阶段标识及全仓文档），原阶段 3～7 顺延为阶段 4～8（`04-release.md`～`08-deployment-config.md`），总工作项调整为 42 项。同步清理重构文档中阶段 1～2 已失效的 13 处源码链接和 4 处已修复问题描述，并同步 [PROJECT_PLAN.md](PROJECT_PLAN.md)、[阶段 0 决定](docs/decisions/2026-12-25-backend-phase-0.md) 及阶段 0 基线文档链接。
- **验证**　仅更新文档，未改动业务代码、数据库、接口协议或客户端；已校验改动文档的 UTF-8 编码、相对链接与锚点及 `git diff --check`。
- **进行中与阻塞**　无。下一步从 [LAY-01](docs/implementation/backend-refactor/03-layout.md) 开始拆分运维脚本与测试目录并清理僵尸脚本。

## 2026-12-26 后端重构阶段 2 完成

- **工程操作**　[操作索引](modules/execution/operation_index.py)记录每个操作由谁管理。发布验证按项目申请资源。人工预览使用测试会话，任务完成后打开预览不会启动新的 AgentRun。
- **分析与调查**　[部署分析](modules/projects/deployment_analysis.py)和[故障调查](modules/operations/investigation.py)各自保存输入、授权和预算。桌面端可查每笔模型费用。删除内部任务标记，工作项统一由协作模块写入。
- **宿主与配额**　按项目、安装和平台[绑定 Runner 和归档库](docs/development/independent-runner.md)。[构建与部署](modules/delivery/remote_capacity.py)共用宿主资源池。首次部署没有项目默认值时提示填写，更新时沿用环境配额。
- **验证**　[阶段 2 记录](docs/acceptance/backend-refactor/phase-2.md)列出命令和结果。空库安装、三份 OpenAPI、同机竞争、只读会话、Windows 构建和 8 项 Tauri 路由检查通过。WSL 静态站点部署后首页返回 200，安装剩余一半额度。
- **进行中与阻塞**　无。该阶段 Hub 接口为 `p1-hub-api-r31`，工作流应用为 `0.18.0`，使用同版组件和新空库。一次会话认证失败在新库复测通过。未测付费模型、跨机断网、独立磁盘硬限和原生窗口。下一步做 [REL-01](docs/implementation/backend-refactor/04-release.md)（后续调整为先执行阶段 3 [LAY-01](docs/implementation/backend-refactor/03-layout.md)）。

## 2026-12-26 后端重构阶段 1 完成

- **开发和恢复**　[开发工作流](modules/collaboration/development_workflow.py)负责派发、暂停和恢复。上游换候选后，下游重新提交。工具结果已到但无法继续时，桌面端显示原因和处理入口。
- **返工和合入**　任务保留开发起点、源码目录和目标分支。人工退回已合入的版本时，从受测提交新建工作区。[合并队列](docs/development/merge-queue.md)按原尝试核对取消结果。任务页推送本次交付的合入提交。
- **预览和交付**　[沙箱模块](modules/sandboxes/)管理开发环境与预览。关闭开发预览后工作区仍可编辑。交付进度显示本次集成提交的配置声明。[发布请求](modules/releases/requests.py)按项目设置等待推送或直接开始发布验证。
- **验证**　[阶段 1 记录](docs/acceptance/backend-refactor/phase-1.md)列出命令和结果。非默认分支的自动返工、两轮人工测试、推送时序、清理恢复、空库安装、接口和桌面构建均通过。使用离线模型响应和模拟构建，未测真实应用容器、公网推送与 Tauri 窗口。
- **进行中与阻塞**　无。恢复检查曾出现一次会话认证失败，新隔离库复测通过。Vite 仍提示两处分块循环依赖。该阶段 Hub API 使用 `p1-hub-api-r30`，工作流应用为 `0.17.0`。下一步做 [RUN-01](docs/implementation/backend-refactor/02-execution.md)。

## 2026-12-25 后端重构阶段 0 完成

- **PRE-03**　手动启动和 Worker 通过[同一入口](modules/collaboration/agent_start.py)派发 Run。开发模块检查权限、版本和接管状态。[公共工作流](modules/workflow/autopilot.py)负责入队、去重与重放。首次派发前被撤权时，任务显示原因和恢复方法。
- **AUTO-01**　[项目设置](apps/desktop/src/ProjectSettingsPanel.tsx)支持选择交付目标和逐环境预授权。任务详情与项目快照带回 `delivery_id`，交付进度（原 `modules/projects/delivery_progress.py`，阶段 7 已迁入[delivery_progress.py](modules/queries/delivery_progress.py)）分开展示开发结果和部署进度。未选环境时不建计划。
- **验证**　[命令、输入和结果](docs/acceptance/backend-refactor/phase-0.md)覆盖空库初始化、事务回滚、Worker 重启、去重、接管、取消和撤权。WSL 中同一版本在一个环境启动站点并通过 30 秒健康检查，另一个环境等待审批。三份 OpenAPI 和 Windows 桌面构建、路由权限检查通过。
- **版本和限制**　该阶段 Hub API 为 `p1-hub-api-r29`，工作流应用为 `0.16.0`。使用[新空库](docs/development/hub.md#2-数据库初始化与-10-个-dbos-队列)。站点测试直接加载本机镜像，未测跨机传输、真实模型和原生窗口。Vite 有两处分块循环依赖提示。
- **进行中与阻塞**　无。下一步从 [DEV-01](docs/implementation/backend-refactor/01-development.md) 开始整理工作项写入。

## 2026-12-25 后端重构 PRE-01、PRE-02

- 确定[权限、发布与验收规则](docs/decisions/2026-12-25-backend-phase-0.md)，总体设计更新至 v4.13，详细设计对齐 v4.13.0。[旧入口清单](docs/acceptance/backend-refactor/legacy.md)列出 14 处跨模块工作项写入和各自替代步骤。
- WSL Ubuntu 用[样本脚本](docs/acceptance/backend-refactor/fixtures.md)重建两次，Git 引用一致，4 版 Compose、项目描述和迁移链检查通过。两个环境都只给 api 绑定证书，缺证书时绑定失败。未构建镜像或连接签章服务。
- 在 `b1413f7` 的两个隔离空库运行[改前实测](docs/acceptance/backend-refactor/baseline.md)。首页 1 个任务和 8 个任务分别执行 68 和 404 条 SQL。空闲订阅每批执行 19 条 SQL，新增 2 条审计。空目标误选两个环境，均出现缺证书待办。
- 下一步做 PRE-03 的事务与恢复检查，AUTO-01 修正空目标并验证预授权。阻塞项无。查询开销留到 QRY-03 复测。

## 2026-12-25 自动部署的运行配置审查

- **已完成**　按 `dev / f17bdde` 核对 Desktop、Compose、Hub 和 Remote Agent。新增[部署配置专题](docs/implementation/backend-refactor/08-deployment-config.md)，同步[重构总计划](docs/implementation/backend-refactor/README.md)、自动交付、开发、发布、环境和联验章节，以及 [PROJECT_PLAN.md](PROJECT_PLAN.md)。沿用 38 个工作项，补充代码写完后再确定配置的验收场景 J。
- **当前限制**　桌面端主要展示缺项，最新上传的密钥可能被误标为已生效。首装可能带入验证参数，节点无法设置文件属主时可能放宽读取权限。已在 [Desktop](docs/development/desktop.md)、[交付](docs/development/delivery.md)和[节点手册](docs/development/remote-agent.md)标明现状。未修改业务代码、实际配置或现行设计规则。
- **定向复现**　在 WSL Ubuntu-24.04 用 `.venv/bin/python -B -`，输入单服务 Compose、合成镜像引用及无默认值的 `SIGN_API_URL`。调用编译、生成验证配置、分析兼容性和绑定运行配置四个函数。无历史配置且请求未填时，返回缺项 0，生成 `http://validation.internal`。传入 `https://sign.example.invalid` 时使用指定地址。仅核对内存中的运行规格，未读取实际密钥。
- **验证**　同环境用 `.venv/bin/python -B -` 检查 9 份重构文档以及计划、进度、3 份手册的改动。UTF-8、382 处相对链接及其锚点、38 个工作项编号和 A～J 场景检查通过。未执行完整部署、数据库、容器与原生界面验收，本次仅审查和修订方案。
- **进行中与风险**　方案尚待评审。D04 所列 Compose 版本、可领取配置的步骤与实现有差异。预览可用凭据和应用变更后新增的密钥读取权限需明确。下一步由 [PRE-01](docs/implementation/backend-refactor/README.md#pre-01) 评审，PRE-02 在隔离环境记录改造前结果。

## 2026-12-25 后端模块重构与全自动交付实施提案

- **已完成**　根据 `dev / 830f893` 的源码和模块依赖整理[重构总计划](docs/implementation/backend-refactor/README.md)及 7 个专题。按 8 个阶段列出 38 个工作项，明确模块归属、实施顺序、需要移除的旧逻辑和同版空库联验方法。同步更新 [PROJECT_PLAN.md](PROJECT_PLAN.md) 第 1 节。
- **产品目标**　[全自动交付](docs/implementation/backend-refactor/00-automation.md)覆盖从一次需求提交到持续监测、故障修复再发布的路径。保留从已有提交、Release 或环境独立开始的能力。切换时直接替换旧实现，不为兼容旧架构增加分支。
- **进行中**　无代码改动。设计评审、重构实施、预授权自动部署与无人值守联验均未开始。
- **阻塞与风险**　文档交付无阻塞。现行部署审批依赖具体计划和用户会话，自动执行范围及撤权机制需先评审。部分旧演练脚本引用已移除的参考项目模块，需独立准备当前接口的验收输入。
- **验证**　在 WSL Ubuntu 用 `.venv/bin/python -B -` 只读核对 8 份专项文档和计划、进度新增段落。UTF-8、相对链接、锚点、38 项编号与前置顺序检查通过，`git diff --cached --check` 通过。业务、数据库、容器、模型和原生客户端验证未执行，本次仅编写文档。
- **下一步**　从 [PRE-01](docs/implementation/backend-refactor/README.md#pre-01) 开始，先审查状态归属、环境授权和交付条件，再准备改造前样本。

## 历史里程碑与代表提交索引（2026-10-13～2026-12-25）

以下压缩保留后端重构启动前的核心阶段成果，详细流水与历史验证材料可按提交号从 Git 历史查阅。

| 日期 | 里程碑主题 | 核心成果摘要 | 代表提交 |
| --- | --- | --- | --- |
| 2026-12-25 | 模型重试、零费用结算与通道重试 | 同 Run 多协议重试与明确失败 0 费用结算、续跑增量上下文与任务级恢复、Runner/Remote Agent 通道退避重试 | `830f893` |
| 2026-12-24～25 | 桌面端 UI/UX 全面改造 | 补齐后端可读字段与项目操作直查，收窄重挂载与按域刷新，导航收口为 5 项，重做核心页面并完善深浅色主题与分栏拖拽 | `a3ccbc3` |
| 2026-12-23～24 | 通用化开发交付、联网工具与托管密钥 | 落地多类型预览与产物核验、Agent 联网搜索抓取与 SSRF 防护、Hub 托管加密环境密钥与步级只读挂载、远端 Git 推送与自动返工 | `fb1d0be`、`2f20779` |
| 2026-12-22 | 跨项目交付与只读部署分析 | 补齐静态站点、Node 双服务、改名便签三类项目验证；上线导入后静态部署检查、只读部署分析、多服务定向升级与自动交付修复 | `afcbd8b`、`89fe27f`、`33090d6`、`e27bb11`、`11f8033` |
| 2026-12-21 | 持续运维闭环与外部集成 | 接通机内/机外双端探测、故障通知确认升级、运维诊断、获批重启与基于线上版本的紧急修复；接入 GitHub Actions 并完成原生窗口联验 | `2571d23`、`472277a`、`6f438f1`、`5f18994` |
| 2026-12-19～20 | 可靠恢复、离线备份与目标机同机交付 | 切换目标机独立 Runner 构建与同机只读归档交付，完成 Hub/业务分级备份还原、停写盘点授权及本机应急双向交还演练 | `1f413e0`、`cf59a23`、`e5b0251`、`5b7fba0` |
| 2026-12-17～18 | 多 Agent 协作开发与桌面接管联调 | 支持协调分工与文件写入授权、双开发会话并行与等待恢复、中途改需求、组合候选 52 项验收、原生接管交还与唯一完成报告 | `f236d70`、`50979cf`、`a7ed884`、`a6ab220` |
| 2026-12-07～14 | 单 Agent 完整闭环、SSH 引导与文案统一 | 补齐流式输出、模型配置与档位、一键运行栈与 SSH 自动引导、开发版空库清理、单调时钟统一及全仓文档写作风格整理 | `0c92de9`、`2102850`、`649f107`、`aaed773` |
| 2026-11-19～12-03 | Agent 与跨端架构重构及实测闭环 | 落地候选只读链、事务外上下文装配、命名工具与延期等待、摘要/单轮查询与桌面同步去重、独立 Runner 通道与单调时钟替换 | `a5c0c79`、`3ec8f57`、`8f31e1f`、`8b72cb7`、`86fbd73` |
| 2026-10-28～11-18 | 单 Agent 研发、验收审查与隔离预览 | 接通 PydanticAI 运行时与逐次权限预算检查、工作区与构建工具、独立验收/只读审查/返工、合并队列及隔离预览撤销断开 | `551ee80`、`93c4ec2`、`12e50f9`、`b03b1ba`、`ded6496` |
| 2026-10-24～28 | 共享宿主资源、远端交付与初始桌面端 | 落地共享宿主资源池与执行账本、两阶段 Compose 解析、OCI 归档 Release 与部署计划、Remote Agent 通道及 Tauri 桌面工作台 | `09cf13c`、`b81cacb`、`813fca4`、`78a7480`、`d91ce3a` |
| 2026-10-15～21 | Hub 基础闭环与示例项目工程链 | 实现角色权限、同库分 Schema 事务入队、单 DBOS Worker、托管 Git/工作区/离线构建与可变开发环境 | `43a04f7`、`1182160`、`111af21` |
| 2026-10-13～15 | 仓库初始化、设计基线与框架对接验证 | 初始化仓库与规范，完成 DBOS 与 PydanticAI 集成边界验证、全栈便签示例项目与核心数据模型 | `abc75e5`、`6dd8b60`、`c8b5dfb`、`8c81ea7` |
