# P5 定向检查

2026-12-21（Asia/Shanghai）。以下记录覆盖 Hub 初装和权限、任务排队、搜索探测、Runner 及构建检查。未执行全量测试或 Windows 原生窗口验收。

## Hub 初装和权限

在临时 PostgreSQL 中执行 `0001_hub_baseline` 初装，工作流应用版本为 `cloudhelm-hub/0.9.0`。90 张业务表与 ORM 定义一致，`/health/live` 返回 200。初装后的恢复盘点和 API、Worker 数据库列权限抽查均通过。

16 次匿名请求全部返回 401，并留下拒绝审计记录。其中读取 9 次、响应故障 1 次、提交申请 3 次、审批 3 次。

## 还原隔离期间的通知与重启

通过标准输入运行 `wsl -d Ubuntu-24.04 -- .venv/bin/python -B -`，复用 [P4 备份演练](../../../scripts/p4_backup_drill.py)的无网络 PostgreSQL 16.13 容器。从空库初始化，使用实际 DBOS 3.2.0 客户端、API 和 Worker 数据库角色。业务记录和目标清单为合成输入，外部发送、查询和签发函数用计数替身。

1. 正常运行时模拟发送中断，通知记为 `unknown`。调至重试时间后按同一 ID 查到已送达，状态改为 `delivered`，合计发送、查询各一次。
2. 进入还原隔离后，`inspect_hub` 列出 `pending`、`approved`、`issued`、`unknown` 四类重启，另列出待发送、未知、已送达待确认的三条通知。已签发许可或结果未知的重启进入 `unconfirmed_restarts`，恢复授权返回 `recovery_unresolved`。
3. 旧凭据失效。用新登记的演练凭据申请重启许可，以及执行通知分发，均返回 `database_recovery_gate_closed`。签发、发送、查询次数均为 0，许可表为空，通知记录未变。

本项没有重启实际 Worker、还原整机或连接外部渠道，也未演练如何解除未确认重启造成的阻塞。盘点保留库中申请状态，故障页另按计划期限显示是否过期。

## 运维 Agent 提出的申请

WSL 使用无网络的临时 PostgreSQL 16.13，在标准输入中传入模拟的 SDK 输出和权限结果。调用 `_advance`、`_finish`、`investigation_view` 读写实际数据库。首次连接时临时库套接字目录设置不符，恢复镜像默认值后重跑通过。

- 成功的调查分别读回 `request_restart`、`request_repair` 和 `null`。非法动作名被拒绝。运行中、已取消、失败或没有 `operation.query` 权限时均看不到申请。
- 运维角色只能使用 `incident_read`、`incident_version` 和 `incident_evidence`。申请随本轮结果保存，核对和审批仍需用户另行操作。未在这项检查中使用外部模型或完整 DBOS 调度。另见[运维角色与只读工具检查](restart.md#p5-07-运维角色单独检查)。

## 创建修复前核对线上版本

用 `wsl -d Ubuntu-24.04 -- .venv/bin/python -B -X utf8 -` 在 Python 3.12.13 调用 `request_repair`、`live_source`、`fresh_target`、`verified_repository` 和 `GitObjectStore.inspect_commit`。数据库查询、权限入口、存储登记、Git 命令返回和最终写入使用模拟对象。环境修订为 7，主线已有 B，线上三个服务都来自 A，观测距当前 59 秒时，创建任务和创建分支各调用一次，来源均为 A。

下列 16 个反例都返回 409，均未调用创建任务或写入分支的函数。

| 现场 | 返回原因 |
| --- | --- |
| 缺少前端、前端混入 B、写入前复查发现前端已缺失 | `repair_release_mismatch`，指出 `frontend` |
| 前端镜像、配置、来源部署分别不符 | `repair_image_mismatch`、`repair_configuration_mismatch`、`repair_operation_mismatch`，均指出 `frontend` |
| 数据库修订不符、出现未登记资源 | `repair_database_mismatch`、`repair_environment_drift` |
| 观测满 60 秒、无观测、未核实现场 | `target_observation_stale`、`target_observation_missing`、`target_state_unknown` |
| 构建候选来自 B | `repair_repository_mismatch` |
| A 不可达、读不到提交、文件清单与构建时不符 | `repair_commit_unavailable` |
| 存储失联 | `repair_storage_unavailable` |

## 修复任务和回合并草稿的需求

在 WSL 用 `uv run --locked --offline --no-sync python -X utf8 -u -B -` 调用临时 PostgreSQL、实际 API 和 Worker 角色及托管 Git。模拟线上版本，直接执行工程操作和 Git 合入。修复和回合并草稿各自登记 `linked-requirement-<command_id>`，需求正文与本任务目标一致。

1. 修复从 A（`f3167e59`）开始，重复申请获得同一任务。`prepare_repair` 设置工作计划，按 `body` 修订，生成工作区和组合候选。正文搜索验收的 52 项检查与资产摘要 `sha256:5fde3939d6a6f27955e7f21e73ac6835148fbf4230e26a5d07121112f4113ff9` 一致。调用 `start_check` 确认进入队列。
2. 维护分支合入 C（`3ca6558b`）后，主分支仍是 B（`3902fa8c`）。在 Worker 中单独调用 `create_backmerge`，查到从 B 创建的草稿，需求正文包含 C，验收资产保留。本项没有运行正式构建或部署。

## 紧急任务排队和构建资源

在 WSL Ubuntu 24.04 使用临时 PostgreSQL 16.13、DBOS 3.2.0 和实际数据库角色。任务记录由脚本构造，工作进入实际队列，可查到 `class` 属性。执行顺序为正在执行的任务 → 紧急 1 → 紧急 2 → 普通队首 → 降为普通的紧急 3。重新批准也不会重置同一普通队首被越过的次数。

- 事务回滚、权限和批准过期检查均通过。普通构建预留资源 2 小时，紧急构建的预留随批准到期。
- 只有一个重任务槽位时，第二次占用被拒绝。其他项目占用槽位时，查询结果隐藏任务和操作 ID。
- 预览和候选组合在命令结果入库前就已排队，曾漏用优先级。现分别从预览记录和组合事件查询所属任务。

## 应急预算到期时的 SDK 重试

在 WSL Ubuntu 24.04 的临时 PostgreSQL 16.13 上，用 `.venv/bin/python -` 调用 [P4 会话演练工具](../../../scripts/p4_sessions_fixture.py) 的 `isolated_hub`、`services` 和 `create_pair`。使用演练故障和修复任务、实际 API 和 Worker 数据库角色、PydanticAI、OpenAI SDK 3.29.0。用 `httpx.MockTransport` 在本地返回 HTTP 429，未调用外部模型或产生真实账单。

1. 普通额度 1 USD 中有 0.821 USD 待核对。余额不足以支付下一次请求，申请 2.5 USD 应急额度前和待批期间，均无法启动新一轮运行。批准后可以启动。
2. 第一次请求从应急额度预留 0.8979 USD。模拟服务等到预算过期才返回 429。SDK 自动重试时再次检查额度，返回 `model_budget_exhausted`。两次检查只发出一次模拟 HTTP 请求，两笔未知费用仍分别归在原预算下。
3. 首次模拟补录时误用桌面登录身份，Worker 无权锁定登录会话。改用 `actor_for_command` 还原原命令身份，重新执行通过。按合成用量计算的费用为 0.01 USD，补录账单为 0.02 USD，过期额度仍显示可用 0 USD。

## 搜索、Runner 和构建

- 本地搜索探测仅用于机内。HTTP 200 时，返回的整数 ID 与预期逐项一致才通过。结果少一项、多一项、顺序错误，或用布尔值、字符串充当 ID，均判为失败。
- Runner 使用 Remote 的 `service_payload` 和模拟的容器清单、资源组。正常部署、复用旧数据库、恢复时使用镜像 ID 均通过。15 个异常请求均被拒绝，涉及挂载开发盘、混用标签、未知标签、旧开发容器以及名称、网络、镜像、卷或资源组错误。

| 环境 | 命令或检查模块 | 结果 |
| --- | --- | --- |
| Windows | `npm.cmd --prefix apps/desktop run build` | 通过，Vite 提示主包超过 500 kB。 |
| Windows | `cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked incident_` | 2 项通过。 |
| Windows | `cargo build --locked --offline --features custom-protocol --manifest-path apps/desktop/src-tauri/Cargo.toml` | 通过。 |
| WSL | `uv lock --check --offline` | 通过。 |
| WSL | `uv run --locked --offline --no-sync python -B -m scripts.p0.check_decisions` | 7 组通过。 |
| WSL | `.venv/bin/python -X utf8 -B -m scripts.p1.check_workspace_git` | Git 文件视图和路径检查 22 项通过。 |
| WSL | `scripts.p1.check_public_contracts` | 三份 OpenAPI 均与实现一致。Hub 151 条路径、170 个操作、351 个模型，Remote 15 条路径、Runner 13 条路径。 |
