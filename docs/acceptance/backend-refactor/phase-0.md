# 阶段 0 验证记录

2026-12-25 在 `dev` 的 `2930a23` 上继续开发。前两项见[阶段决定](../../decisions/2026-12-25-backend-phase-0.md)、[样本](fixtures.md)和[改前实测](baseline.md)。本次检查任务启动、交付进度和两个环境的部署审批。

## 任务怎么启动

1. [项目需求入口](../../../modules/projects/deployment_adoption.py)创建任务，保存本次交付的仓库、分支、提交、策略与环境顺序。它和手动启动都调用 [`start_task_in_uow`](../../../modules/collaboration/lifecycle_commands.py)。任务、事件和初始工作流一起提交。
2. [Worker](../../../services/hub-worker/runtime.py)执行初始步骤，让第一个工作项就绪并登记 `task.start_initial`。派发前由[开发模块](../../../modules/collaboration/autopilot.py)检查当前权限、任务版本、输入和工作区写入权。
3. 手动和自动启动都经过 [`start_agent_in_uow`](../../../modules/collaboration/agent_start.py)。Agent 运行时在同一事务里保存 Run 和启动事件，提交模型工作流。中断后按原命令找回 Run。

| 自动步骤结果 | 从哪里继续 |
| --- | --- |
| `waiting_user` | 查看任务或交付进度。按提示回复问题、交还工作区、恢复任务或批准计划 |
| `waiting_external` | 等原 Run、工具操作或部署步骤回报。结果不明时按原操作 ID 核对 |
| `ready` | 下一步已交给对应的业务处理器，Worker 按入队记录继续 |
| `failed` | 查作业的 `reason_code` 和 DBOS 错误，先处理失败原因 |
| `completed` | 这次调用结束。任务和部署的最终结果分别查各自记录 |

## 隔离验证

WSL Ubuntu 24.04，Python 3.12.13，PostgreSQL 16，DBOS 3.2.0，工作流应用 `0.16.0`。以下脚本从仓库根目录执行，各自创建临时数据库和 Git 仓库。输入是观星手册 `11f12f3f17329b4e6d89a0d786ddf3986008a151`。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/python -B -m scripts.backend_refactor.start_check` | 任务和 Run 各在提交前失败一次，事务均回滚。重发需求只得到一个任务和一个交付 ID，任务详情和快照返回同一 ID。Worker 在 Run 入队后被强制终止，重启后仍只有原 Run。取消后重送回报只归档一次 |
| 同一启动检查 | 发起人被停用或撤权时可查原因，有权限的成员暂停再恢复后能继续。人工接管期间没有新 Run。模拟首轮要求用户决定、模型请求失败时，进度显示本轮原因和继续方式 |
| `.venv/bin/python -B -m scripts.backend_refactor.authorization_check` | 空目标没有产生计划。只授权 `dev` 时，来自 `main` 的版本在两个环境都待审批。换成匹配的授权后，只有第一个环境取得许可。修改参考计划的探针命令不再匹配。领取前撤销会阻止领取，首步发出后撤销允许原步骤回报，拒绝下一步 |
| `.venv/bin/python -B -m scripts.backend_refactor.site_check` | 同一 Release 在 `staging` 完成镜像准备、运行输入检查、服务更新和 30 秒健康检查，共采样 16 次。回环入口返回 HTTP 200，首页包含“观星手册”。`production` 仍为 `approval_pending`，没有部署操作。退出时清理了 1 个容器、1 个网络和 2 个临时镜像标签 |
| `.venv/bin/python -B -m scripts.p1.check_public_contracts` | 三份 OpenAPI 一致。Hub `p1-hub-api-r29` 有 193 条路径、234 个操作，Remote 有 18 条路径，Runner 有 13 条路径 |

授权检查有一次在保存项目设置时返回 `authentication_failed`。保留原会话检查，在两个新建的隔离库中复测均通过，未能复现。

站点检查需本机 Docker、Buildx、空闲的回环端口 `58120`，以及缓存的 `node:22.23.2-bookworm-slim` 和 `nginx:1.29-alpine`。脚本用样本 Dockerfile 离线构建，直接在本机加载镜像。Remote Agent 使用临时台账，通过进程内通道领取许可、执行和上报。

两项部署检查用测试输入提供已发布的版本、发布验证和归档预检结果。开发完成后仍有部署在执行的汇总逻辑单独用已完成任务和实际部署记录核对。未连接真实模型、跨机 HTTPS、归档传输或生产环境。

## Windows 桌面端

以下检查通过。Vite 提示 `feature-delivery` 分别与 `feature-operations`、`feature-models` 存在循环依赖。未做 Tauri 原生窗口操作验收。

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
npm.cmd --prefix apps/desktop run build
cargo check --locked --manifest-path apps/desktop/src-tauri/Cargo.toml
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml allows_p3_routes_and_rejects_traversal_or_unknown
```
