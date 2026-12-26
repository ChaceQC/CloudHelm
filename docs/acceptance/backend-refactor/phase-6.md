# 阶段 6 验证记录

2026-12-27 在 `dev` 分支按 [OPS-01～04](../../implementation/backend-refactor/06-operations.md) 与 [AUTO-05](../../implementation/backend-refactor/00-automation.md#auto-05) 完成秒级采样调度与队列隔离、事故按服务分组与复发新建、通知尝试留痕与渠道回查核对、统一处置时间线与脱离原任务的多次修复，以及故障自动处置闭环改造。软件版本保持 `0.35.0`，工作流应用升级为 `0.21.0`，DBOS 队列扩展为 10 个，Hub 接口升级为 `hub-api-r35`（207 条路径 / 251 个操作 / 503 个 Schema），Remote 通道升级为 `0.16.0`（23 条路径），Runner 通道保持 `0.4.0`（13 条路径），数据库初装脚本 `0001_hub_baseline` 升级至 121 张业务表。后端检查在 WSL Ubuntu 24.04 使用隔离临时 PostgreSQL 与真实 `cloudhelm_api`/`cloudhelm_worker` 分权角色执行，桌面端与 Rust 检查在 Windows 执行。

## 改动概况

- **OPS-01（精确秒级采样、缺口留痕与队列隔离）**：新增 `probe_schedules` 表并在 `probe_samples` 记录 `scheduled_at`、`expires_at`、`gap_before`、`gap_reason` 与 `sampler_error`，删除 [sampling.py](../../../modules/operations/sampling.py) 和 [incidents.py](../../../modules/operations/incidents.py) 中的整分钟截断换算，覆盖 15～3600 秒（含 90 秒等非整分钟间隔）采样与连续性判断；将机外探针与通知拆到独立 DBOS 队列 `external_probes`（默认并发 4，5 秒周期，通过 `operations.external_probe_batch.v1` 按环境并发派发）与 `notifications`（并发 2，15 秒周期），避免单个环境超时探针阻塞其他环境、告警派发或常规维护；Remote Agent 的 [probes.py](../../../services/remote-agent/probes.py) 按环境并发执行探针并在执行前跳过超期作业；[EnvironmentProbes.tsx](../../../apps/desktop/src/components/EnvironmentProbes.tsx) 分别展示最后观测时间、下次计划采样时间、收到时间与漏采原因。
- **OPS-02（告警分组细化、复发新建与恢复窗口重构）**：容器异常按受影响服务拆分 `group_key`（`container:{service}:service_not_running`），建单时直接写入触发样本引用 `trigger_sample` 与环境线上来源快照 `live_source`；观察期再次失败留在原单（`regressed`），满足恢复窗口进入 `resolved` 后再次连续失败时（即使尚未人工关闭）直接新建事故并设置 `previous_id` 关联旧单，删除把 `resolved` 改回 `investigating` 的 `reopened` 路径；[queries.py](../../../modules/operations/queries.py) 将建单固化来源（`incident_live_source`）与环境当前运行态（`current_runtime`）分开返回，不再拿当前状态覆盖历史记录；恢复窗口按单条事故核对活跃操作、观测新鲜度、容器/漂移状态与对应探针连续通过情况，无业务探针环境明确返回 `has_business_probes=false` 与 `recovery_note`。
- **OPS-03（通知逐次留痕、渠道回查与确认升级解耦）**：沿用 `notification_outbox` 并新增 `notification_attempts` 记录每次发送、回查与人工核对结果，单独保存策略修订、静默或冷却原因、升级来源与原因；网络超时或响应丢失后落入 `status="unknown"` 而非判为已送达，所有发送与回查在数据库事务外执行，`webhook` 渠道先按原通知 ID 发起回查，无法确认的渠道转入 `reconciliation_status="manual_required"` 并通过 `POST .../actions`（`action="reconcile_notification"`）支持人工确认送达、标记失败触发升级或重新回查；人工确认同步写入事故与通知表且只停止后续升级，不改变业务恢复状态；[IncidentDetailPane.tsx](../../../apps/desktop/src/components/IncidentDetailPane.tsx) 分开展示人工确认状态、业务未恢复原因、各渠道尝试记录与人工核对入口。
- **OPS-04（统一处置时间线、多轮调查与无原任务多次修复）**：新增 `incident_responses`、`incident_investigation_runs` 表，将 `incident_repairs` 主键改为 `response_id`（`emergency_budgets` 改用 `(incident_id, task_id)` 复合外键），通过 [responses.py](../../../modules/operations/responses.py) 和 `GET /incidents/{incident_id}/responses` 按时间列出调查、重启、回滚、数据恢复、代码修复与回合并，实时从各所属模块读取最新状态；删除 `RepairSource.original_task_id` 及按原任务复制声明的分支，直接依据环境核对后的 Release 与项目策略为从未经过 AI 开发的 Release 创建修复任务，支持同幂等键去重与新幂等键发起多次补充修复，混合版本支持按 `target_services`（`GET /repair-source?services=...`）定位来源，来源不明时拒绝且不用主线顶替；优先排队（`GET /priority?task_id=...`）、应急预算、回合并和桌面端 [IncidentInvestigation.tsx](../../../apps/desktop/src/components/IncidentInvestigation.tsx)、[IncidentRepair.tsx](../../../apps/desktop/src/components/IncidentRepair.tsx)、[IncidentResources.tsx](../../../apps/desktop/src/components/IncidentResources.tsx) 全部支持多轮次和多修复任务。
- **AUTO-05（故障自动处置、限额继承与修复重上）**：新增 `incident_remediation_states` 表与 [remediation.py](../../../modules/operations/remediation.py)，注册 `incident.auto_remediate` 工作流，在只读调查结束、无调查降级、重启或部署失败及返工超限时自动唤醒决策；严格取项目 `delivery_policy.incident_actions` 与环境预授权交集，限制单事故自动调查、重启、回滚、修复各最多 1 次，数据恢复与本机应急只走人工审批；在 [preauthorization.py](../../../modules/delivery/preauthorization.py) 与 [deliveries.py](../../../modules/projects/deliveries.py) 放行故障修复维护分支重上原故障环境并防止越权推往其他环境，在 [development_rework.py](../../../modules/collaboration/development_rework.py) 继承事故级返工次数与预算上限而不因新建任务清零；遇到监测断连、冲突操作、未知费用或触及限额时停止自动写入并派发 `remediation_stopped` 告警，策略开启 `auto_close_resolved_incidents` 时在业务持续恢复后自动关闭事故。

## 后端与契约检查（WSL Ubuntu 24.04）

从仓库根目录运行以下命令，结果全部通过。

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| 全仓 AST 语法与内部导入 | 扫描全仓 722 个 `.py` 文件 | 0 语法错、0 损坏导入 |
| 契约规则 | `uv run --locked --offline --no-sync python -B -m tests.contracts.rules` | 5 组全部通过 |
| 三份 OpenAPI 快照 | `uv run --locked --offline --no-sync python -B -m tests.contracts.public_openapi` | `hub-api-r35`，Hub 207 路径（251 操作 / 503 Schema）/ Remote `0.16.0` 23 路径 / Runner `0.4.0` 13 路径全部匹配 |
| Git 文件视图 | `uv run --locked --offline --no-sync python -B -m tests.contracts.workspace_git` | 48 用例全部通过 |
| OCI 归档内容 | `uv run --locked --offline --no-sync python -B -m tests.contracts.artifact_content` | 通过（`artifact-content-r2`） |
| 示例后端依赖锁 | `uv lock --check --directory examples/standalone-project/backend` | 通过（22 包） |
| 空库初始化与角色权限 | `uv run --locked --offline --no-sync python -B -m tests.integration.database.init_and_roles` | 通过（121 张业务表，工作流应用 `0.21.0`，`api` 17 项/`worker` 13 项越权拒绝） |
| 阶段 6 专项集成测试 | `uv run --locked --offline --no-sync python -B -m tests.integration.operations.phase6_operations` | 5 组 29 项全部通过（套件内 74.3s） |
| 既有领域集成回归（10 项） | `delivery.{deployment_analysis,phase5_environment,deployment_authorization}`、`releases.phase4_pipeline`、`collaboration.{autopilot_development,task_start}`、`operations.{backup_restore,oci_backup,oci_selection_backup}`、`sync.snapshot_and_stream` | 10 项全部通过（含 `incident_investigation`、`phase5_environment` 6 组与 `phase4_pipeline` 6 组） |

## 客户端与文档检查

Windows 下以下命令全部通过：

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
npm.cmd --prefix apps/desktop run build
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
git diff --check
```

- `apps/desktop/src/agent-contract.generated.ts` 与 `packages/contracts/openapi/hub.json` 一致。
- Desktop 前端构建 181 个模块、0 TypeScript 错误通过。
- Tauri Rust 单元测试 25/25 全部通过（覆盖新增 `/responses`、`/repairs` 路由与 `/repair-source?services=`、`/priority?task_id=` 查询校验）。
- 全仓受追踪 Markdown 文档 UTF-8 编码、相对路径链接与锚点检查 0 断链。

## 限制与未执行项

- 未执行 `examples/standalone-project/frontend` 构建。
- 未执行长耗时全矩阵 `tests.e2e.*` 套件（已完成 `tests/e2e/universal_monitoring.py` 协议与探针在途防重同步及 AST/导入校验）。
- 未做真实付费模型调用、公网第三方通知渠道送达、真实远端 SSH 节点部署与 Windows 原生 Tauri 窗口人工走查。
