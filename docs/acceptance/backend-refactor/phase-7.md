# 阶段 7 验证记录

2026-12-27 在 `dev` 分支按 [QRY-01～03](../../implementation/backend-refactor/07-integration.md#qry-01) 与 [AUTO-06](../../implementation/backend-refactor/00-automation.md#auto-06) 完成独立只读查询模块拆分、项目首页分页与待办改造、增量同步彻底解耦、日志流与任务摘要降噪，以及全流程交付进度联动与 7 类等待唤醒补齐。

软件版本保持 `0.35.0`，工作流应用保持 `0.21.0`（10 队列 / 16 工作流 / 5 定时任务），Hub 接口升级为 `hub-api-r36`（207 条路径 / 253 个操作 / 511 个 Schema），新增首屏概览协议 `overview-r1`，Remote（`0.16.0`，23 路径）与 Runner（`0.4.0`，13 路径）保持兼容。数据库初装脚本 `0001_hub_baseline` 保持 121 张业务表，为 `deployment_plans` 补充可空外键列 `delivery_id` 并为 `tasks`、`releases`、`deployment_plans`、`incidents` 补齐 5 个分页复合索引。

后端检查在 WSL `Ubuntu-24.04` 使用隔离临时 PostgreSQL 16 与 `cloudhelm_api`/`cloudhelm_worker` 分权角色执行，客户端前端构建与 Rust 单元测试在 Windows 本机执行。

## 改动概况

- **QRY-01（独立查询模块、分页摘要与按需详情）**：新建 [modules/queries/](../../../modules/queries/)，迁入首页概览（[overview.py](../../../modules/queries/overview.py)）、项目待办（[inbox.py](../../../modules/queries/inbox.py)）、操作列表（[operations.py](../../../modules/queries/operations.py)）与交付进度（[delivery_progress.py](../../../modules/queries/delivery_progress.py)），新增任务（[tasks.py](../../../modules/queries/tasks.py)）、版本（[releases.py](../../../modules/queries/releases.py)）、部署计划（[deployments.py](../../../modules/queries/deployments.py)）、故障（[incidents.py](../../../modules/queries/incidents.py)）与交付列表（[deliveries.py](../../../modules/queries/deliveries.py)）6 个游标分页接口。删除旧 `GET /api/projects/{project_id}/snapshot`、`modules/sync/{snapshot,inbox_queries}.py`、`modules/operations/project_operations.py` 等 10 个旧文件以及 `SyncSnapshot`/`SyncObject`，彻底消除 100 条/2 MiB 快照硬限与按任务循环调用 `task_view()` 的瓶颈。
- **QRY-02（同步只传已提交变化与前端事件驱动）**：`modules/sync/` 仅保留事件写入、游标分派和批次读取，新增 [errors.py](../../../modules/sync/errors.py) 解除对业务模块的反向依赖（AST 检查 0 违规）。首页 `GET /overview` 在单个 `REPEATABLE READ` 事务内同步返回项目信息、当前权限动作、计数、环境引用、`stream_id`、`cursor` 与 `permission_revision`；`/events` SSE 迁离 `control` 池并接入 PostgreSQL 通知唤醒。Desktop 的 [useHub.ts](../../../apps/desktop/src/useHub.ts) 与新增 [usePaginatedQuery.ts](../../../apps/desktop/src/lib/usePaginatedQuery.ts) 去掉 20 秒 `/inbox` 与 25 秒故障轮询，改为整批事件处理完再推进游标、防延迟旧页覆盖、收到删除事件立即清除，并在项目权限变更或 403 时通过 Tauri `hub_unsubscribe` 断开旧流、清空缓存后重建可见范围。
- **QRY-03（压低日志流、短事务鉴权与任务摘要 SQL 开销）**：在 [database/uow.py](../../../database/uow.py) 增加仅在当前事务内有效的 `auth_cache` 与写后失效机制，[locking.py](../../../modules/identity/locking.py) 与 [authorization.py](../../../modules/identity/authorization.py) 合并 `clock_timestamp()` 并复用同事务内已加锁的主体、会话、项目策略与角色绑定（不同动作仍独立鉴权并写审计）。新建 [database/notifications.py](../../../database/notifications.py) 用 API 进程内单条共享 `LISTEN` 连接（总连接 `normal(2)+control(1)+notify(1)=4 <= 6`）接收 `cloudhelm_agent_stream` 与 `cloudhelm_sync_events` 事务提交后通知。日志 SSE 与只读查询迁至 `pools.normal`，空闲等待释放数据库连接并按 `[5.0, 8.0, 12.0]` 秒退避兜底，每次发新批次前仍复核当前权限。在 [modules/workspaces/queries.py](../../../modules/workspaces/queries.py) 新增 `batch_task_workspace_read_specs_in_uow`，[task_entry.py](../../../modules/agent_runtime/task_entry.py) 改为单次加锁后一条 SQL 批量拉取工作区，事务外读 `cloudhelm.project.json`。
- **AUTO-06（交付进度贯通、7 类等待唤醒与无人值守闭环）**：在初次 `INSERT deployment_plans` 时直接写入 `delivery_id`（保持只追加表约束），统一在 `TaskView`、`ReleaseView`、`ReleaseSummaryItem`、`EnvironmentView`、`DeploymentView`、`DeploymentPlanSummary`、`IncidentDetail`、`ProjectOperationSummary`、`ProjectInbox` 与 `GET /deliveries` 透出并反查同一条 `delivery_id`；升级 `DeliveryProgress` 增加 `build_step`、`release_valid`、`todo_id` 与按权限生成的 `actions`。`release.prepare_deployments` 改用 `subject_kind="delivery"` 并删除按连字符切分 `dedupe_key` 猜交付 ID 的逻辑；新建 [modules/delivery/waking.py](../../../modules/delivery/waking.py) 并在宿主机容量释放、节点新鲜观测、执行器核对、构建终态、重启许可失效、维护/取消释放环境锁、应急交还及监测恢复/回退 7 类入口补齐同事务唤醒（同时过滤已审批执行的旧交付，避免心跳复活已取消或历史交付）；修复 [repair_live.py](../../../modules/operations/repair_live.py) 对 `task_merge` 来源 Release 触发自动修复时报 `repair_repository_mismatch` 的缺陷。Desktop 新增统一交付进度抽屉（`nav.openDelivery`），从任务、版本、环境、计划、待办、操作与故障页均可直达并暂停/停止、处理待办或查看原操作。

## 性能实测对比（对照 PRE-02 `baseline.md`）

以下数据来自 2026-12-26T20:56:08Z～21:03:30Z 在 WSL 隔离空库上运行 `tests.integration.queries.phase7_queries_and_auto06` 的实测输出（双连接池 `normal` + `control` 同时计数，不含密钥或请求正文）。

### 1. 项目首页查询（QRY-01）

| 场景规模 | 改前 `baseline.md` SQL / 审计 | 改后 `/overview` SQL / 审计 | 事务数 | 控制池 SQL | 请求耗时（秒） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 首页 1 个任务 | 68 / 2 | **22 / 1** | 1 | 0 | 0.7205 |
| 首页 8 个任务 | 404 / 9 | **22 / 1** | 1 | 0 | 0.0261 |
| 首页 110 任务 + 110 部署计划 | 409 拒绝（100 条硬限） | **22 / 1**（差值 **0**） | 1 | 0 | 0.0319 |

### 2. 日志 SSE 与任务摘要（QRY-03）

| 测量项 | 改前 `baseline.md` | 改后实测 | 说明 |
| --- | ---: | ---: | --- |
| 25 秒空闲日志 SSE 事务数 | 95～96 | **3** | 降低约 97% |
| 25 秒空闲日志 SSE `normal` 池 SQL 数 | 1,805～1,824 | **27** | 降幅 > 98.5% |
| 25 秒空闲日志 SSE `control` 池 SQL 数 | 1,805～1,824 | **0** | 不再争抢唯一控制连接 |
| 25 秒空闲日志 SSE 审计新增行数 | 190～192 | **8**（日志自身 6 行） | 另 2 行来自并发取消命令 |
| 空闲期 t=2s 并发取消命令耗时 | 可能因争抢连接超时 | **HTTP 202 / 122.71 ms** | 独立走 `control` 池 |
| 活跃日志首条可见延迟（`pg_notify`） | — | **11.5 ms**（`0.0115s`） | `seq 1..6` 有序、`?after=3` 补读 `[4..8]`、撤权后 0 后续帧 |
| 任务摘要 `GET /agent-summary`（1 个真实工作区） | 32+ SQL | **42 SQL / 2 事务 / 权限表 7 SQL / 审计 5 行** | — |
| 任务摘要 `GET /agent-summary`（8 个真实工作区） | 151+ SQL（首事务 `15+17×8`） | **42 SQL / 2 事务 / 权限表 7 SQL / 审计 5 行** | **1 与 8 工作区差值为 0**，权限查询不随工作区增长 |

## AUTO-06 无人值守端到端验收记录

在 WSL 隔离库、离线确定性模拟模型、独立操作系统子进程真实启停/重启 DBOS Worker 与模拟 Remote Agent 环境下，同一版候选一次跑通全部 3 组场景（耗时 309.8s）：

| 场景 | 关键记录（交付 / Release / 故障 / 操作 ID） | UTC 时间窗口 | 结果 |
| --- | --- | --- | --- |
| 场景 1：全自动正常上线（零前端、提交不填配置、开发新增带默认值参数 `APP_BANNER`） | 交付 `7f3e2be308e94e7b830f9aea65a37a82`、Release `release-54aadc94...4d4`、部署 `deployment-309fcd9a...defa` | `20:58:12Z`～`20:59:01Z` | 通过（自动完成开发、合入、发布、预授权部署与首轮监测通过） |
| 场景 2：线上故障自动修复（隔离主线未发布提交 `9f61cf6`）+ 触及限额停手告警 | 故障 `incident-58189f8f...45ba`、修复任务 `5fc83710...1042`、修复 Release `release-5d4315ea...3b56`；限额故障 `incident-b2c4c383...8999` | `20:59:01Z`～`21:00:14Z` | 通过（分支基于线上提交 `ea5e12b` 不含主线特性，恢复后同步 `recovered`；持续失败按 `remediation_limit_reached` 停手并派发 `remediation_stopped`） |
| 场景 3a：新增外部客户证书 + 期间另发 V2 + 重启 Worker | 交付 `6870b186...53a6`、原版 `release-8e72b5d6...24b6`、干扰新版 `release-755eb993...7cb9`、部署 `deployment-4436ce77...db7e` | `21:00:16Z`～`21:01:24Z` | 通过（重启后仍按原 Release V1 建计划，新增外部密钥停在待审批，获批后只执行一次） |
| 场景 3b：独立人工审批 + 重启 Worker | 交付 `fc03030d...2d5d`、计划 `plan-34c2157b...b488`、部署 `deployment-31797b23...80cb` | `21:01:26Z`～`21:02:26Z` | 通过（重启前节点保持空闲，重启后批准即自动部署） |
| 场景 3c：必需人工测试 + 重启 Worker | 交付 `d64f9b43...06b2`、任务 `73026a10...fc06`、Release `release-5f5cff59...e56c` | `21:02:28Z`～`21:03:27Z` | 通过（重启后提交 `passed` 结论自动完成任务并生成有效 Release） |

## 后端、契约与客户端检查结果

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| 全仓 AST 语法与内部导入 | 扫描 734 个 `.py` 文件 | 0 语法错、0 损坏导入 |
| 旧符号与旧路由残留扫描 | `git grep` 扫描 `/snapshot`、`SyncSnapshot`、`SyncObject` 及已删旧模块 | 产品代码 0 残留（仅留 2 处防回归拒绝断言） |
| 契约规则 | `uv run --locked --offline --no-sync python -B -m tests.contracts.rules` | 5 组全部通过 |
| 三份 OpenAPI 快照 | `uv run --locked --offline --no-sync python -B -m tests.contracts.public_openapi` | `hub-api-r36`（207 路径 / 253 操作 / 511 Schema）、Remote 23 路径、Runner 13 路径全部匹配 |
| Git 文件视图与 OCI 归档 | `tests.contracts.workspace_git`、`tests.contracts.artifact_content` | 48 用例与 `artifact-content-r2` 全部通过 |
| 示例后端依赖锁 | `uv lock --check --directory examples/standalone-project/backend` | 通过（22 包） |
| 空库初始化与角色权限 | `uv run --locked --offline --no-sync python -B -m tests.integration.database.init_and_roles` | 通过（121 表，`api` 17 项/`worker` 13 项越权拒绝） |
| 阶段 7 专项性能与无人值守套件 | `uv run --locked --offline --no-sync python -B -m tests.integration.queries.phase7_queries_and_auto06` | 4 组全部通过（408.9s，含 QRY-01/03 实测与 AUTO-06 3 组场景） |
| 增量同步与解耦回归 | `uv run --locked --offline --no-sync python -B -m tests.integration.sync.snapshot_and_stream` | 全部通过（含 `modules/sync/` 0 反向导入校验） |
| 既有领域集成回归（7 项） | `task_start`、`deployment_analysis`（含 `incident_investigation`）、`autopilot_development`、`deployment_authorization`、`phase4_pipeline`（6/6）、`phase5_environment`（6/6）、`phase6_operations`（5/5） | 7 项全部通过 |
| Windows Desktop 契约与前端构建 | `node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build` | 通过（183 模块、0 TypeScript 错误） |
| Windows Tauri Rust 单测 | `cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` | 33/33 通过（+8 项覆盖 `/overview`、6 类分页白名单、SSE 心跳兼容与 `hub_unsubscribe`） |

## 限制与未执行项

- AUTO-06 端到端场景使用离线确定性模拟模型与模拟 Remote Agent；真实付费模型调用、真实远端 SSH 节点容器运行与公网通知渠道留待阶段 8（`CUT-01～02`）及后续整体验收实测。
- 未执行 `examples/standalone-project/frontend` 构建、全矩阵 `tests.e2e.*` 套件与 Windows 原生 Tauri 窗口人工走查。
