# PRE-02 改前实测

2026-12-25 在 WSL Ubuntu 24.04 上对 `dev` 提交 `b1413f77531282da310333b00be59e9954898c9d` 做了两轮隔离验证。每轮均从空库初始化，使用 Hub 0.35.0、工作流应用 0.15.0、Python 3.12.13、DBOS 3.2.0 和 PostgreSQL 16.13。两轮均通过历史脚本 `scripts/backend_refactor/baseline.py`（已于阶段 3 目录整理时移除，可从当时提交检出复现），其中空目标误触发配置检查是需要修复的问题。

## 项目首页与空闲日志

使用[观星手册样本](../../../tests/fixtures/samples/static_site.py)（原 `scripts/static_site/prepare.py`）的 `dev` 分支，提交为 `f8a076f22593f7676637de491aa0f5770b27470f`。通过项目任务入口创建第一个任务，启动一轮 Agent 并保持 `queued`。读取一次首页，追加 7 个任务后再读一次。最后打开单路日志订阅直到服务端自行结束，期间只收到 `status` 帧。两轮都不启动后台消费者，不请求模型。

| 轮次与场景 | 请求耗时（秒） | 事务次数 | SQL 条数 | 事务累计（毫秒） | 单次事务平均（毫秒） | 审计新增行数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 首轮，首页 1 个任务 | 0.100 | 1 | 68 | 91.89 | 91.89 | 2 |
| 首轮，首页 8 个任务 | 0.325 | 1 | 404 | 321.41 | 321.41 | 9 |
| 首轮，空闲日志 | 25.249 | 96 | 1824 | 1313.86 | 13.69 | 192 |
| 复测，首页 1 个任务 | 0.066 | 1 | 68 | 57.82 | 57.82 | 2 |
| 复测，首页 8 个任务 | 0.365 | 1 | 404 | 361.00 | 361.00 | 9 |
| 复测，空闲日志 | 25.046 | 95 | 1805 | 1360.37 | 14.32 | 190 |

- **首页** 只测 `GET /api/projects/{project_id}/snapshot`。两轮多 7 个任务都增加了 336 条 SQL 和 7 行审计。`modules/sync/snapshot.py:104–112` 逐个授权并调用 `task_view`。复测时从首次快照取项目版本来创建后续任务，省去测量窗口外的单独查表。
- **日志** 测 `GET /api/tasks/{task_id}/agent-runs/{run_id}/stream`。`services/hub-api/routes_agent.py:119–177` 首批读取后，每次空闲等待 0.25 秒再读下一批。单次订阅的批次数受查询和调度耗时影响，两轮平均每批均执行 19 条 SQL、写入 2 行审计。
- **统计范围** 用 FastAPI TestClient 调用实际路由，直接传入夹具中已认证的项目所有者，保留业务授权检查。未计入 HTTP 令牌认证、Desktop 渲染或网络传输。SQLAlchemy 在 API 控制池按 `before_cursor_execute` 计数，事务从 `begin` 计到提交后连接归还池的 `checkin`，不含取连接和空闲等待。审计行数取请求前后 `audit_records` 的差值，计数查询走普通池。耗时仅供对照。

## 空目标为什么触发两条配置待办

项目默认部署目标 `default_deployment_binding_ids` 为 `[]`。测试登记了 `staging` 和 `production` 两个环境，分别提供刚核对过的空环境观测。用已有的 `_seed_release` 夹具登记一份要求 `api` 挂载客户证书 `client_cert` 的 Release，两个环境均未提供证书。通过 `enqueue_autopilot` 在事务内入队，再直接调用 `run_autopilot_job` 执行 `release.prepare_deployments`。

1. `modules/delivery/autopilot_handlers.py:191–225` 在目标列表为空时执行 `ordered_rows = list(rows)`，选中了两个环境。
2. `modules/delivery/deployment_prepare.py:519` 检查到缺少证书。两轮各写入 2 条 `delivery.config_needed` 事件，分别指向上述两个环境、同一 Release，缺项均为 `client_cert`。
3. `modules/delivery/autopilot_handlers.py:259` 返回 `skipped / deployment_configuration_required`，库中部署计划为 0。依照 [AUTO-01](../../implementation/backend-refactor/00-automation.md#auto-01)，空目标应在部署准备前停止，两个环境都不应收到配置待办。

本次验证覆盖 Hub 选择目标、判断配置、写事件和记录自动推进结果。Release 与节点观测为测试输入，未构建镜像、启动远端服务或执行真实部署。活跃日志、断线补读和工作区摘要留给 [QRY-03](../../implementation/backend-refactor/07-integration.md#qry-03)。

## 复现

在 WSL Ubuntu 仓库根目录运行。需要本机 Docker Compose、可访问的 Docker 套接字、仓库指定的 PostgreSQL 镜像，以及已缓存的 uv 依赖。脚本来自当前工作区，业务代码和旧版夹具均从指定提交解出。退出时夹具清理独立的临时数据库和卷。

```bash
set -eo pipefail
probe="$PWD/scripts/backend_refactor/baseline.py"
src=$(mktemp -d "$HOME/ch-pre02-b1413f7.XXXXXX")
git -c safe.directory="$PWD" archive --format=tar b1413f77531282da310333b00be59e9954898c9d | tar -xf - -C "$src"
cd "$src"
uv sync --offline --locked
env -i HOME="$HOME" PATH="$HOME/.local/bin:/usr/bin:/bin" LANG=C.UTF-8 PYTHONPATH="$PWD" \
  uv run --offline --frozen python -u -B "$probe"
```

复现后可删除本次 `mktemp` 创建的源码目录及其中的虚拟环境。脚本会检查旧版的异常行为，仅用于复测上述提交。
