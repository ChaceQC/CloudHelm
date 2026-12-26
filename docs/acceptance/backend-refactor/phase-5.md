# 阶段 5 验证记录

2026-12-26 在 `dev` 分支按 [ENV-01～05](../../implementation/backend-refactor/05-environment.md) 与 [AUTO-04](../../implementation/backend-refactor/00-automation.md#auto-04) 完成环境运行状态拆分、部署与回滚统一规划、远端核对与清理加固、独立维护权限与在线许可、远端通道与探测解耦，以及预授权自动部署和监测启用改造。软件版本保持 `0.35.0`，工作流应用升级为 `0.20.0`，Hub 接口升级为 `hub-api-r34`（205 路径 / 249 操作 / 493 schema），Remote 通道升级为 `0.15.0`（23 路径，新增 5 条端点），Runner 通道保持 `0.4.0`（13 路径），数据库初装脚本 `0001_hub_baseline` 升级至 116 张业务表。后端检查在 WSL Ubuntu 24.04 使用 `.venv/bin/python` 和隔离临时 PostgreSQL 执行，桌面端与 Rust 检查在 Windows 执行。

## 改动概况

- **ENV-01（统一解释线上运行版本与逐服务来源）**：拆分 `environment_bindings` 为 `adopted_config_revision_id`、`confirmed_*`、`target_*` 与 `active_operation_id`；新建 [environment_state.py](../../../modules/delivery/environment_state.py) 统一解释线上版本、逐服务来源和执行器接管等待（旧执行器记录仅留作追溯）；`begin_deployment` 不再提前改写已确认的线上版本；删除 [drift.py](../../../modules/operations/drift.py) 中的 `effective_plan_id`（7 处调用）以及 [operations/queries.py](../../../modules/operations/queries.py) 按时间戳猜测部署编号的逻辑；[EnvironmentSecretsPanel.tsx](../../../apps/desktop/src/components/EnvironmentSecretsPanel.tsx) 改为按后端 `adopted_services` / `live_services` 分开展示最近上传、下次选用和线上实际生效，[PlanReleaseComparison.tsx](../../../apps/desktop/src/components/PlanReleaseComparison.tsx) 改为按各服务上次确认的线上配置计算差异。
- **ENV-02（统一部署、回滚与中断恢复计划）**：将 `POST /api/projects/{project_id}/environments/{binding_id}/rollbacks` 从 [routes_backups.py](../../../services/hub-api/routes_backups.py) 迁入 [routes_delivery.py](../../../services/hub-api/routes_delivery.py)，实现迁入 [modules/delivery/rollback.py](../../../modules/delivery/rollback.py) 并删除 `modules/operations/rollback.py` 及 `_create_acknowledged_rollback_plan` 旁路；正常部署、应用回滚和中断恢复统一走 `create_plan` / `plan_steps`、完整校验和缺配置返回 `config_needed`；应用回滚不动业务库，缺少线上库版本或迁移链不兼容直接返回 409；按服务完整启动输入计算 `service_config_digest`（写入容器标签 `cloudhelm.service_config_digest`）精确得出 `downtime_services`；[CreatePlanModal.tsx](../../../apps/desktop/src/components/CreatePlanModal.tsx) 接入 `/config-preview` 与逐服务编辑，新增 [RollbackPlanModal.tsx](../../../apps/desktop/src/components/RollbackPlanModal.tsx) 支持按指定 Release 回滚，修复审批界面误把应用回滚标成数据库迁移的问题。
- **ENV-03（远端操作核对、清理与最小化密钥下发）**：新增 `POST /remote/v1/operations/{operation_id}/status`，节点重连先查 Hub 状态，确认未发许可且已终止后才调用 `discard_unissued` 清理本地 `active` 占坑（已发许可但响应丢失时保留记录）；重写 `archive_closeout_scope` 与节点/Hub 清理核对，支持 `registry` 模式、无库静态站、自定义服务名、一次性初始化容器与二次首装失败清理，补全进程、临时文件和全量已发许可校验；`bundle-inputs` 按步骤与服务最小化下发（拒绝 `runtime_input_check` / `health_verify`，`artifact_prepare` 仅发仓库凭据，`service_update` 按 `downtime_services` 与 `services` 精确下发）；按声明槽位区分多服务同名环境变量密钥；删除 [containers.py](../../../services/remote-agent/containers.py) 机密文件改属主失败降级 `0444` 的逻辑，并把只读文件落盘和属主校验提前到停容器之前；[observations.py](../../../services/remote-agent/observations.py) 核对真实挂载源、只读权限位与内容 SHA-256，优先实时查库；拆出 [database_prepare.py](../../../services/remote-agent/database_prepare.py) 处理 `database_prepare` 步骤（`init` / `rotate`）排在迁移前，实测 TCP 连通与 Alembic 版本；迟到步骤回报仅归档事件 `deployment.late_step_archived` 不覆盖 `remote_results`；补齐旧配置副本安全清理；将 `DeploymentPlan.max_runtime_seconds` 上限收紧至 `2040`，并在 [channel.py](../../../services/remote-agent/channel.py) 补齐发布和凭据错误码。
- **ENV-04（独立环境维护模块、权限与在线许可）**：新建 [modules/maintenance/](../../../modules/maintenance/) 承接服务重启、在线备份与数据恢复，删除 `modules/operations/{restart,restart_remote,restart_tables,backups,backup_tables}.py`；将 `incident_restarts` 改为 `environment_restarts`（`incident_id` 可空），重启路由迁至 `/api/projects/{project_id}/environments/{binding_id}/restarts*`，没有活跃故障也能直接重启已部署常驻服务（排除初始化服务），关联故障时重启成功不自动关闭故障；新增独立权限 `maintenance.request` 与 `maintenance.approve`，环境预授权支持 `restart` 与 `backup`，数据恢复强制单独人工审批；备份和恢复改为先取在线许可（`POST /remote/v1/backups/permits`、`POST /remote/v1/restores/permits`），删除节点 `_current_binding_plan()`；恢复前核验本地加密文件摘要并逐卷/库持久化进度，中断出现部分覆盖时回报 `status="unknown"`、`partial_overwrite=True` 与受影响清单并阻止互斥操作；同步补齐 [emergency_ledger.py](../../../services/remote-agent/emergency_ledger.py) 拦截 `unknown` 恢复与 `emergency_trust_backup` 触发器。
- **ENV-05（远端通道与异步探测解耦）**：从 [remote_application.py](../../../modules/delivery/remote_application.py) 拆出 [deployment_remote.py](../../../modules/delivery/deployment_remote.py)，通道只负责认证、范围核对与分派；`RemotePollResult` 改为单独的 `kind` 判别字段；`next_remote_probes` 按到期时间排序，每批最多下发 64 条并返回 `has_more_probes`；节点新增 [probes.py](../../../services/remote-agent/probes.py) 独立后台线程与通道异步执行探测和采证，分别走 `POST /remote/v1/probes/reports` 与 `POST /remote/v1/evidence`，不阻塞停止命令和控制轮询，启动新步骤前仍同步核对现场；节点重启优先补报未确认原操作；本机应急交还未确认前暂停部署与维护派发。
- **AUTO-04（预授权自动部署与首轮监测启用）**：`DeploymentApproval` 持久化 `delivery_id` 与预授权摘要，`check_approval_current` 复核时传入 `delivery_id`；`covers_plan` 允许无外部密钥且全部普通参数带安全默认值的计划通过，并按配置语义比对；撤销或缩小预授权同事务立即触发活跃操作停止并过滤旧待启动计划；新增 [monitoring_activation.py](../../../modules/operations/monitoring_activation.py) 与 `deployment_monitoring_observations` 表（同步为 `cloudhelm_worker` 授予 `probe_policies` 的 `INSERT` 权限），部署确认后自动启用监测策略并核对服务入口，等首轮有效样本全部通过后才同事务唤醒下一个环境，首轮失败或存在监测缺口时明确停住不误判上线。

## 后端与契约检查（WSL Ubuntu 24.04）

从仓库根目录运行以下命令，结果全部通过。

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| 全仓 AST 语法与内部导入 | 扫描全仓 717 个 `.py` 文件 | 0 语法错、0 损坏导入 |
| 契约规则 | `.venv/bin/python -B -m tests.contracts.rules` | 5 组全部通过 |
| 三份 OpenAPI 快照 | `.venv/bin/python -B -m tests.contracts.public_openapi` | `hub-api-r34`，Hub 205 路径（249 操作 / 493 schema）/ Remote `0.15.0` 23 路径 / Runner `0.4.0` 13 路径全部匹配 |
| Git 文件视图 | `.venv/bin/python -B -m tests.contracts.workspace_git` | 48 用例全部通过 |
| OCI 归档内容 | `.venv/bin/python -B -m tests.contracts.artifact_content` | 通过（`artifact-content-r2`） |
| 示例后端依赖锁 | `uv lock --check --directory examples/standalone-project/backend` | 通过（22 包） |
| 空库初始化与角色权限 | `.venv/bin/python -B -m tests.integration.database.init_and_roles` | 通过（116 张业务表，工作流应用 `0.20.0`） |
| 阶段 5 专项集成测试 | `.venv/bin/python -B -m tests.integration.delivery.phase5_environment` | 6 组 34 项零绕过直跑全部通过（65.9s） |
| 既有领域集成回归（21 项） | `delivery.{deployment_requirements,deployment_materials,deployment_authorization,node_artifact_handoff,archive_closeout,secrets_and_mounts,dual_env_static_site,release_preview}`、`execution.{host_capacity,operation_isolation,runner_binding,runner_ledger}`、`collaboration.{task_start,git_push}`、`operations.{incident_investigation,backup_restore,oci_backup,oci_selection_backup}`、`sync.snapshot_and_stream`、`releases.phase4_pipeline`、`database.init_and_roles` | 21 项全部通过（含真实 WSL Docker 容器测试 `dual_env_static_site` 与 `secrets_and_mounts`） |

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
- Tauri Rust 单元测试 25/25 全部通过。
- 全仓受追踪 Markdown 文档 UTF-8 编码与相对路径链接检查 0 断链。

## 限制与未执行项

- 未执行 `examples/standalone-project/frontend` 构建。
- 未执行完整长耗时 `tests.e2e.*` 矩阵套件（已完成 3 份 E2E 脚本协议同步、AST 语法与模块导入验证）。
- 未做真实付费模型调用、外部公网镜像仓库推拉、真实远端 SSH 节点部署与 Windows 原生 Tauri 窗口人工走查。
