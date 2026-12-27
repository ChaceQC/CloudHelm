# 阶段 8 验证记录

2026-12-27 在 `dev` 分支（基于 `3cdc26c`）完成 [CUT-01](../../implementation/backend-refactor/07-integration.md#cut-01) 与 [CUT-02](../../implementation/backend-refactor/07-integration.md#cut-02)。至此，[后端模块重构总计划](../../implementation/backend-refactor/README.md)的阶段 0～8 共 42 项工作已全部完成。

本次锁定的同版组件与协议基线：

| 项目 | 锁定版本 / 协议 |
| --- | --- |
| 软件与 Windows Desktop | `0.35.0`（[pyproject.toml](../../../pyproject.toml)、[package.json](../../../apps/desktop/package.json)、[Cargo.toml](../../../apps/desktop/src-tauri/Cargo.toml)） |
| 工作流应用与 DBOS SDK | `cloudhelm-hub/0.21.0`（DBOS `3.2.0`，单 Worker 10 队列 / 21 工作流 / 5 定时任务） |
| 数据库初装基线 | `0001_hub_baseline`（SQLAlchemy 元数据与 [hub_baseline.sql](../../../database/migrations/hub_baseline.sql) 精确对齐 121 张业务表 / 78 个索引） |
| 三份公开接口协议 | Hub `hub-api-r36`（207 路径 / 253 操作 / 511 模型）、Remote `0.16.0`（23 路径 / 114 模型）、Runner `0.4.0`（13 路径 / 76 模型） |
| 阶段 8 验收套件入口 | [tests/integration/cutover/](../../../tests/integration/cutover/)（`uv run --locked --offline --no-sync python -B -m tests.integration.cutover --with-auto06`） |

后端检查与容器验收在 WSL `Ubuntu-24.04` 隔离临时 PostgreSQL 16 和独立目录中执行，Windows Desktop 契约、前端构建和 Rust 单测在 Windows 本机执行。

## 一、全量核查发现的问题与修复

阶段 8 摸底复查 [legacy.md](legacy.md) 旧入口清单、全量 29 个历史领域集成测试和并发实测时，定位并修复了以下问题：

1. **修复 `follow_latest=True` 漏登记 `SourceRevision`**：在 [deployment_adoption.py](../../../modules/projects/deployment_adoption.py) 中，跟随分支最新提交建任务时原先只写了 `task_reference_records`，漏调 `register_source_revision_in_uow` 与托管仓保活引用，导致工作区校验报 `workspace_source_revision_not_registered`。补齐后 `task_source_branch` 通过。
2. **修复 `users` 与 `environment_bindings` 并发死锁**：阶段 8 联验中 `AUTO-06` 场景 2 偶发 `incident.auto_investigate` 报错 `autopilot_execution_failed`，抓到底层 `psycopg.errors.DeadlockDetected`。根因有两处：只读查询 [modules/operations/queries.py](../../../modules/operations/queries.py) 的 `environment_view` 和 `incident_detail` 对 `environment_bindings` 误加了 `FOR UPDATE` 排他锁；后台 [autopilot_handlers.py](../../../modules/operations/autopilot_handlers.py) 与 [remediation.py](../../../modules/operations/remediation.py) 先锁 `environment_bindings`/`incidents` 再在鉴权或预授权校验时锁 `users`，与前端轮询和观测上报形成 AB-BA 环路。已在 [deployment_store.py](../../../modules/delivery/deployment_store.py) 拆出不加锁的 `read_binding` 供只读查询使用，并把故障调查和自动处置的加锁顺序统一为 `users / project_policies` → `environment_bindings` → `incidents` → `incident_investigations / incident_remediation_states`。
3. **对齐表结构、索引与 `database/models.py`**：删除 [hub_baseline.sql](../../../database/migrations/hub_baseline.sql) 中 `projects` 已废弃的 `default_deployment_resources` 列与前缀重复的 `ix_incidents_project` 索引；补齐 5 个索引到对应 SQLAlchemy 表定义并在 [models.py](../../../database/models.py) 显式补录 `modules.collaboration.fact_tables` 与 `modules.execution.operation_index`，使元数据与 SQL 精确匹配 121 表 / 78 索引。
4. **清掉阶段演进残留的兼容/双写分支**：移除 `incident_investigations.command_id` 历史兼容读与双写（同步清理表列和列级授权）、删除 `_fallback_incident_live_source`、将 `inspect_compose` 收口为单签名、删除 `current_plan` 薄转发、将跨模块调用的 `_insert_task` 公开为 `insert_task_in_uow`，并消除 `modules/sync/application.py` 对 `modules/projects` 的最后一条反向依赖（`sync` 现仅依赖 `identity`，`queries` 保持 0 反向入边）。
5. **同步滞后测试与现行文档**：修复 `dual_env_static_site.py`（适配 `subject_kind="delivery"`）和 `universal_compose_release.py`（补齐 `sync_epoch`/`queries` 与 `database_prepare(mode="rotate")` 断言）；统一刷准 39 份滞后手册、组件 README、支持矩阵与旧锚点（`#2-数据库初始化与-10-个-dbos-队列`）。

## 二、旧路径清零与废弃镜像清理

- **对照 [legacy.md](legacy.md) 复核**：任务启动与交付目标、14 处 `work_items` 模块外写入（`git grep` 0 匹配）、3 处非开发操作建 Task（发布验证、部署分析、故障调查）、按名字猜构建节点、4 类各处推断线上版本已全部清零。
- **定向清理 WSL 废弃旧开发镜像**（不执行全局 prune，保留所有基础镜像与其他项目镜像）：
  - `cloudhelm-stagec-demo-api:test`（`sha256:8a95d5f50b169077612109bc83dd6a58731157e9882c74e675501a09ac05cbd4`）
  - `cloudhelm-reference-backend:p0.2-r1`（`sha256:840e005fad4f4ac83a82caa9fbae086a7f05462093ecefc095015feae2a9579a`）
  - `cloudhelm-reference-frontend:p0.2-r1`（`sha256:c5bed5aa1fc951c9fa79d7a79a8170b146240bf40ce317f9942f052096b437ce`）

## 三、同一最终候选整体验收结果（12/12 通过）

2026-12-27T04:05:20Z～04:22:39Z，在修复死锁后的最终候选上一次性执行 `uv run --locked --offline --no-sync python -B -m tests.integration.cutover --with-auto06`（总耗时 `839.472s`，随后紧接跑完 `phase6_operations` 5/5 组耗时 `76.396s`），12 组全部通过：

| 组别 | 耗时（秒） | 核心实测内容与通过结论 |
| --- | ---: | --- |
| `cut01` | 81.793 | 独立子进程跑 `database.manage initialize`（121 表 / `0001_hub_baseline`）及空 Runner/Remote 账本初始化；单启真实 `hub-api` 不消费 DBOS 队列；增挂 2 个真实 `runner_agent` 不新增 `cloudhelm_worker` 连接；启真实 `hub-worker` 登记 10 队列 + 5 调度并消费积压，并发启第 2 个 Worker 被 `worker_already_running` 拒绝；启真实 `remote-agent` 上报在线；断开全部 `/overview` + `/events` SSE 客户端后后台照常推进，重连按游标可见新事件 |
| `auto06` | 313.291 | 在独立 DBOS Worker 子进程环境下完整跑通全部 3 组无人值守主流程：场景 1 无配置全自动开发发布上线并过首轮监测；场景 2 隔离主线未发布改动拉旧分支修复恢复 + 持续失败触及限额停手告警；场景 3a/3b/3c 分别在缺客户证书另发 V2、独立人工审批、必需人工测试三种等待点真实重启 Worker 后补齐继续，无重复部署或越权 |
| `a` | 32.523 | 无部署目标 + 非默认分支 `delivery`；离线可控模型先写出 3 条真实流式 chunk 后中途触发 `pause`（活跃 Run 始终 ≤ 1），`resume` 走完开发、验收、合入与完成；`main` 提交 SHA 零改动，部署计划数为 0 |
| `b` | 54.932 | 双工作项 `a→b` 上游更新致下游重核、旧组合失效；人工接管编辑并交还重核；首轮合入后人工测试提交 `changes_requested` 退回，返工工作区以首轮受测合入提交为父提交且复用旧验收被拒（`rework_verification_not_current`）；复测 `passed` 后只生成 1 份只读完成报告 |
| `c` | 13.960 | 零 AI 模型配置，直接从 `SourceRevision` 构建、独立源码验收与发布验证（全库 `tasks == 0`、`agent_sessions == 0`、`agent_runs == 0`）；同一 Release 复用相同制品摘要、配 2 套配置完成双环境部署；第 3 环境首步许可后，分别撤销 `source_acceptance` 和 `release_validation` 均立刻阻断下一步签发许可 |
| `d` | 9.660 | 同物理宿主机容量仅够单侧运行；构建占位及进入 `orphaned`、`releasing`（未回收磁盘）期间部署持续阻塞，确认停止且 `disk_reclaimed=True` 后释放并同事务唤醒部署；反向验证部署中断未 `closeout` 回收磁盘前构建持续被拒，清理后恢复推进 |
| `e` | 15.044 | 首步许可前断线取消，Hub 操作索引与节点账本查到同一 `operation_id`，重连查 `/status` 调 `discard_unissued` 清占坑后重部署；真实 `Backend._artifacts` 触发 `remote_archive_content_mismatch` 后清理并分流 `node_or_capacity` 不建代码任务；`health_verify` 失败后 `/rework` 精确匹配 `approval_operation_id` 与 `failed_step` 并新建代码返工任务 |
| `f` | 15.681 | A→B 替换容器前中断经 `closeout` 后，环境详情、漂移检查和重启三处一致指向 A；部分服务替换后中断如实展示 `mixed` 逐服务来源并同源重启；真实驱动 `Backend._migrate` / `_query_migration` / `Agent.reconcile` 实测迁移三态中断（运行中与库版本不符保持 `unknown` 不重放不回滚，回报丢失经实测库版本与 3 项后置检查收敛成功） |
| `g` | 13.689 | 无故障单直接重启常驻服务（拒绝 init 服务、数据库服务排除出预授权）；持续故障开事故 1 并经真实本地 HTTP Webhook 收告警且 HMAC-SHA256 验签通过；人工确认停升级但状态不恢复；走满观察窗转 `resolved` 收恢复通知；复发新建事故 2（`previous_id == 事故 1`）且旧确认不挡新告警送达 |
| `h` | 14.308 | 主线推进到含独有特性的提交 B，线上旧版本 A 故障创建的修复分支严格基于提交 A、不含 B；修复上线后、走满恢复观察窗前事故保持未关闭；回合并任务单独留痕且不污染修复分支与主线；走满观察窗后自动关闭 |
| `i` | 117.398 | 复用 QRY-01（110 任务 + 110 计划分页无漏无重，`/overview` 固定 22 SQL）与 QRY-03（25 秒空闲日志 SSE 正常 SQL 27 / 控制池 SQL 0、1 vs 8 工作区摘要均为 42 SQL / 7 权限 SQL）；叠加独立 `hub-api` + `hub-worker` 进程实测断客户端后台推进、重连按游标补读及在线撤权立刻停发清空范围 |
| `j` | 148.831 | 基于本地 `python:3.12.13-slim-bookworm` 离线构建真实多服务 `api` + `jobs` 容器：不填配置提交需求、验证输入 `http://validation.internal` 不流入正式环境、缺证书期间另发 V2 并真实重启 Worker 后补齐仍只部署原 V1 一次；真实容器核对 `api` 的 `/run/secrets/client.p12` 权限严格 `0400` 只读、`jobs` 无该文件、改属主失败拒绝降级 `0444`；单独换 `client_cert@v2` 复用原 V1 镜像不重构建，`api` 切为新容器读 V2 证书，`jobs` 容器 `Id` 与 `State.StartedAt` 不变（零重启），退出后清理全部临时容器、网络和镜像 |

## 四、静态契约、全量回归与客户端校验

| 检查项 | 命令 / 范围 | 结果 |
| --- | --- | --- |
| 全仓 AST 语法、内部导入与表/索引一致性 | 扫描 757 个 `.py` 文件、对比 SQLAlchemy 元数据与 `hub_baseline.sql` | 0 语法错、0 损坏导入、121 表 / 78 索引 100% 一致、`modules/sync` 0 业务反向依赖 |
| 核心契约、三份 OpenAPI、Git 视图与 OCI 归档 | `tests.contracts.{rules,public_openapi,workspace_git,artifact_content}` | 全部通过（`hub-api-r36` 207 路径 / 253 操作 / 511 模型、Remote 23 路径、Runner 13 路径、48 项 Git 用例） |
| 示例项目后端依赖锁与前端构建 | `uv lock --check --directory examples/standalone-project/backend`；`node:22.23.2-bookworm-slim` 断网容器内 `npm run build` | 后端锁通过（22 包）；前端构建通过（30 模块，835ms） |
| 空库初始化与分权隔离 | `tests.integration.database.init_and_roles` | 通过（121 表，`api` 17 项 / `worker` 13 项越权拒绝） |
| 历史领域集成测试全量摸底（30 项） | `collaboration/*`（10 项）、`execution/*`（5 项）、`delivery/*`（8 项，含 `release_request_order` 4 用例）、`operations/*`（5 项含 `phase6_operations`）、`previews/preview_modes_and_review`、`tool_gateway/web_tools` | 30/30 全部通过（含修复后的 `task_source_branch`、`dual_env_static_site` 与 `phase6_operations`） |
| Windows Desktop 校验 | `generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build`、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` | 全部通过（183 模块前端构建、33/33 Rust 单测、软件 `0.35.0` 与 `hub-api-r36` 对齐） |

## 五、未执行项与后续范围

- 阶段 8 全部自动化场景使用离线可控模型流、本地 Git 裸仓库与单机 WSL Docker；真实付费模型调用与账单对账、公网域名/TLS、公网第三方通知渠道、独立 Linux 主机跨机 Runner 断网重启、24 小时整机容量压测及 Windows/Linux 原生窗口人工走查，均归入重构完成后的产品交付与评估阶段（见 [PROJECT_PLAN.md](../../../PROJECT_PLAN.md#3-重构完成后的产品交付与整体验收目标)）。
