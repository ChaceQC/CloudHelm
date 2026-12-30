# Hub 基础开发与维护

Hub API 与单个 Worker 共用同一个 PostgreSQL 16 数据库：业务表位于 `cloudhelm` schema，DBOS 系统表位于 `dbos` schema。本文第 2 节为全仓唯一的数据库迁移、连接池预算、DBOS 队列与定时调度操作清单；完整组件与协议基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)，客户端说明见[Desktop 客户端说明](desktop.md)，工程与构建说明见[Git、工作区与通用构建](engineering.md)。

从旧备份还原控制库时，先按[备份与恢复](backup.md)准备新库，再按[Worker 说明](../../services/hub-worker/README.md)核对并恢复派发。排查任务资源占用时，可调用 `GET /api/tasks/{task_id}/resource-reservations`（需 `resource.read`，最多返回 128 条，未释放记录优先），核对资源池、执行器、来源操作、计入额度和磁盘回收状态；执行器失联时按[Runner 资源账本手册](runner-ledger.md)核查。

## 1. 环境准备与一键运行栈

Linux 后端在 WSL `Ubuntu-24.04` 运行，使用 Python `3.12` 与根目录 `uv.lock` 锁定的依赖，数据库要求 PostgreSQL `16`（`>= 16.13`）。运行状态根目录由 `modules/platform_paths.py` 解析（依次读取 `CLOUDHELM_STATE_ROOT`、`XDG_STATE_HOME`、`~/.local/state/cloudhelm`）。

复制根目录 `.env.example` 为私有 `.env`（不入库）后，可用 [`scripts/cloudhelm.sh`](../../scripts/cloudhelm.sh)（底层调用 `scripts.stack.cli`）按档位管理本地栈（`L1` 最小控制面、`L2` 全栈开发、`L3` 含 HTTPS 远端执行通道）：

```bash
cd /mnt/e/Project/CloudHelm
bash scripts/cloudhelm.sh doctor
bash scripts/cloudhelm.sh up
bash scripts/cloudhelm.sh bootstrap-demo   # 幂等创建用户/项目、授予 developer 角色并输出一次性登录配对码
bash scripts/cloudhelm.sh status
bash scripts/cloudhelm.sh down --stop-db
```

PostgreSQL 与可选 SearXNG 编排模板位于 [`infra/runtime/compose.yaml`](../../infra/runtime/compose.yaml)（PostgreSQL 默认按 4 核 8G 宿主机配平：`mem_limit: 1024m`、`shared_buffers=256MB`、`max_connections=80`、`work_mem=4MB`；SearXNG 配置见 [`infra/runtime/searxng/settings.yml`](../../infra/runtime/searxng/settings.yml)，仅监听 `127.0.0.1:18080`）。在 `.env` 中设置 `CLOUDHELM_SEARXNG_ENABLED=1` 后，`cloudhelm.sh up` 会自动拉起 SearXNG 并注入服务地址。凭据、主密钥与动态 SAN TLS 证书均保存在 `0700`/`0600` 权限的 Linux 私有目录中。

### 1.1 Hub API HTTPS 反向代理（Nginx）

仓库提供标准 Nginx HTTPS 反向代理模板 [`infra/runtime/nginx/cloudhelm-hub.conf.template`](../../infra/runtime/nginx/cloudhelm-hub.conf.template)，支持对接本地回环端口（`CLOUDHELM_API_PORT`，默认 `19080`）或私有 Unix 套接字（`CLOUDHELM_API_UDS`）。`render-proxy` 与 Hub HTTPS 反向代理用于对外承接管理 API 与已部署应用预览，代理关闭缓冲并完整透传平台请求头、SSE 事件流与 WebSocket 长连接；隔离候选预览仍通过 `preview_server` 直接终结 TLS 并按子域分流（详见[预览环境与人工测试](previews.md)）。

服务端证书默认复用实例统一 CA（`<instance_dir>/tls/hub-ca.pem`），启动或渲染时按最新本机 IPv4 与 `CLOUDHELM_HUB_TLS_SAN_HOSTS`（留空时沿用 `CLOUDHELM_REMOTE_TLS_SAN_HOSTS`）自动签发和续签；若已有正式证书，也可成对设置 `CLOUDHELM_HUB_TLS_CERT_FILE` 与 `CLOUDHELM_HUB_TLS_KEY_FILE`。

- **随运行栈自动启停**：在 `.env` 中设置 `CLOUDHELM_HUB_HTTPS_ENABLED=1`（默认监听 `0.0.0.0:19444`，可用 `CLOUDHELM_HUB_HTTPS_BIND_HOST` 与 `CLOUDHELM_HUB_HTTPS_PORT` 调整）后，`bash scripts/cloudhelm.sh up` 会自动生成证书与反代配置；本机已安装 `nginx` 时会启动实例独立的托管 Nginx 进程（写入 `<instance_dir>/nginx/nginx.conf`，不修改系统 `/etc/nginx`），`down` 时一并停止。托管 Nginx 与 Hub 进程均须由非 root 运行账号启动。
- **接入系统 Nginx**：使用系统 Nginx（如 worker 以 `www-data` 运行）时，应反代回环 TCP 端口（`CLOUDHELM_API_PORT`），不要直接反代仅属主可读的 `0600` UDS。将渲染出的 `<instance_dir>/nginx/cloudhelm-hub.conf`（或通过 `--output <路径>` 生成的文件）复制到 `/etc/nginx/conf.d/cloudhelm-hub.conf`，再执行 `sudo nginx -t && sudo systemctl reload nginx`。
- **Windows Desktop 连接远端 HTTPS Hub**：使用实例自动签发的证书时，需把 `<instance_dir>/tls/hub-ca.pem` 复制到 Windows 本机，导入当前用户的「受信任的根证书颁发机构」（`Cert:\CurrentUser\Root`，可执行 `certutil -user -addstore Root hub-ca.pem` 或在证书管理器中导入）。导入后，Desktop 主窗口和已部署应用预览窗口都可正常校验 TLS。

单独渲染或启停实例托管 Nginx 可使用以下命令：

```bash
bash scripts/cloudhelm.sh render-proxy                 # 签发证书并渲染实例 Nginx 配置
bash scripts/cloudhelm.sh render-proxy --start         # 渲染并启动实例独立的托管 Nginx
bash scripts/cloudhelm.sh render-proxy --stop          # 停止实例托管 Nginx
```

### 1.2 L2 / L3 本地 ResourceHost 与开发盘自动管理

在 `L2` 和 `L3` 档位下，[`scripts/stack/resource_host_setup.py`](../../scripts/stack/resource_host_setup.py) 自动完成宿主机容量实测、开发盘创建、`<instance_dir>/engineering.json` 与 `<instance_dir>/host.json` 生成、本地资源账本初始化以及 Hub 数据库资源池与执行器注册，无需手工编写登记 JSON。开发盘容量由 `CLOUDHELM_DEV_STORAGE_GIB` 控制（默认 `12` GiB，允许范围 `6..16` GiB）。

- **随运行栈自动拉起与停机**：`L2`/`L3` 档位默认启用 `CLOUDHELM_RESOURCE_HOST_AUTO_MANAGE=1`。执行 `bash scripts/cloudhelm.sh --profile L2 up`（或 `L3`）时会自动初始化、核对开发盘挂载并拉起本地 `ResourceHost`，执行 `down` 时按逆序停止（加 `--keep-resource-host` 可保留运行）。当前账号未配置免密 `sudo` 时，脚本会输出可直接执行的单条提权命令。
- **独立管理子命令**：可单独执行初始化、启动、停止或状态检查，并按需传入 `--storage-gib`、`--enable-preview-slot` 与 `--preview-proxy-cgroup`：

```bash
bash scripts/cloudhelm.sh --profile L2 resource-host init
bash scripts/cloudhelm.sh --profile L2 resource-host up
bash scripts/cloudhelm.sh --profile L2 resource-host status
bash scripts/cloudhelm.sh --profile L2 resource-host down
```

本地控制套接字由 `CLOUDHELM_RESOURCE_CONTROL_SOCKET` 指定（默认 `/run/cloudhelm-resource-control.sock`，同机隔离多实例时可设为不同路径）；如需使用已有登记文件，可通过 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 与 `CLOUDHELM_RESOURCE_HOST_CONFIG` 指定自定义路径。

L3 档位在同一 HTTPS 端口提供 `/runner/v1` 与 `/remote/v1`，两个通道分别认证并使用独立的 `remote`（4 连接）与 `dbos_client`（2 连接）连接池，不占用控制连接。手动分终端启动时，先同步依赖并通过独立角色凭据文件（`0600` UTF-8 文本，存放连接 URL）分别连接数据库（每个角色只能在 `*_DATABASE_URL` 与 `*_DATABASE_URL_FILE` 中二选一）：

| 用途 | 环境变量 | 数据库角色 / 连接上限 |
| --- | --- | --- |
| 初始化、用户与项目引导 | `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` | `cloudhelm_migrator` / 4（维护池 2） |
| Hub API | `CLOUDHELM_API_DATABASE_URL_FILE` | `cloudhelm_api` / 16（普通池 6、控制池 2、DBOSClient 池 2 与单条共享 PG `LISTEN` 通知连接） |
| 单 Worker + L3 执行通道 | `CLOUDHELM_WORKER_DATABASE_URL_FILE` | `cloudhelm_worker` / 36（Worker 普通池 6、控制池 2、DBOS 引擎池 6 + 监听 1、DBOSClient 池 2、单条共享 PG `LISTEN` 连接监听 `cloudhelm_agent_inputs`，以及 `remote_http`/`runner_http` 各自独立的业务池 4 + DBOSClient 池 2） |

API 与 Worker 均无建库、建角色或 DDL 权限；Runner 与 Remote Agent 不持有任何 Hub 数据库凭据。

## 2. 数据库初始化、增量迁移与 10 个 DBOS 队列

平台数据库采用标准 Alembic 线性迁移链（位于 [`database/migrations/versions/`](../../database/migrations/versions/)），以 `0001_hub_baseline`（对应冻结的 `database/migrations/hub_baseline.sql`）为初装基线，经 8 步线性升级至当前最新版本 `0008_dual_token_sessions`，共包含 **127 张业务表、111 个索引**。最新迁移 `0008_dual_token_sessions` 将 `device_sessions` 升级为双令牌轮换结构，并新增短访问令牌表 `session_access_tokens` 与过期索引 `ix_session_access_tokens_session_expires`；后续结构变更均通过顺序迁移脚本平滑升级：

```bash
uv sync --locked
uv run --locked python -m database.manage status
uv run --locked python -m database.manage initialize   # 空库按 0001 -> head 初始化并授予最小权限
uv run --locked python -m database.manage upgrade      # 已有旧版库平滑增量升级至最新 head，保留原业务数据
uv run --locked python -m database.manage history      # 查看已记录的迁移历史
```

- 已就绪的同版库重复运行 `initialize` 或 `upgrade` 都是幂等的，会直接核对权限并返回当前安装信息；若初始化或升级中途失败，先用 `status` 查看原操作 ID，再用 `--operation-id` 续跑。
- 当数据库版本落后于当前代码迁移头时，服务启动检查会明确返回 `database_upgrade_required`（退出码 `2`），使用 `bash scripts/cloudhelm.sh up` 启动时若 `hub-worker` 未运行会自动调用 `database.manage upgrade` 完成平滑升级并保留原有数据；结构不匹配或处于恢复锁定时进程会拒绝启动。
- 若需加密托管模型 API Key、环境密钥或通知渠道密钥，请让 Hub API 与 Worker 共用 `0600` 权限的主密钥文件（`CLOUDHELM_MODEL_SECRET_KEY_FILE`，以及可选的 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE`、`CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE`）。API 数据库角色无法读取密文表，仅 Worker 在真正外发前即时解密。

单个 Worker 注册并消费以下 **10 个 DBOS 队列**（定义见 [version.py](../../modules/workflow/version.py)、[preflight.py](../../modules/workflow/preflight.py) 与 [runtime.py](../../services/hub-worker/runtime.py)）：

| 队列名 | 并发上限 | 主要工作流与用途 |
| --- | --- | --- |
| `autopilot` | 1 | `workflow.autopilot.v1`：自动推进研发、集成、发布、故障调查与故障自动处置（`incident.auto_remediate`） |
| `control` | 1 | `collaboration.task_control.v1`、`delivery.deployment_stage.v1`：任务取消/暂停核对、部署阶段推进 |
| `engineering` | 默认 2（1～16） | `repositories.sync.v1`、`workspaces.operation.v1`、`workspaces.development_environment.v1`、`workspaces.preview.v1`、`builds.build.v1`、`integration.merge_queue.v1`、`integration.compose.v1`，以及每分钟推送核对任务 `repositories.reconcile_push.v1`（可用 `CLOUDHELM_WORKER_ENGINEERING_CONCURRENCY` 调整） |
| `external_probes` | 默认 4（1～16） | `operations.external_probe.v1`（定时调度）与无绑定临时工作流 `operations.external_probe_batch.v1`（按环境并发执行机外探针，可用 `CLOUDHELM_WORKER_PROBE_CONCURRENCY` 调整，与通知和维护队列隔离） |
| `maintenance` | 1 | 定时维护巡检：`workspaces.preview.maintenance.v1`（预览撤销与验收清理）、`agent_runtime.reply_timeouts.v1`（回复超时）、`operations.data_retention.v1`（DBOS 历史工作流与高频业务表按窗口清理） |
| `model_probe` | 4 | 无绑定临时工作流 `agent_runtime.model_probe.v1`：模型配置在线连通性只读探测 |
| `models` | 默认 4（1～16，可用 `CLOUDHELM_WORKER_MODEL_CONCURRENCY` 调整） | `agent_runtime.advance.v1`：主会话开发、写代码/只读子 Agent、审查、验收、部署分析与故障调查 Agent 执行 |
| `notifications` | 2 | `operations.notifications.v1`：独立处理告警投递、渠道状态回查与超时升级 |
| `orchestration` | 1 | `collaboration.task_initial.v1`：任务首次启动与编排初始化 |
| `validation` | 默认 2（1～16） | `integration.final_check.v1`、`releases.validate.v1`、`releases.source_verification.v1`：合入最终验收、发布前验证与独立源码测试（并发与 `engineering` 一致） |

Worker 启动后注册以下 6 项 DBOS 定时调度：

| 调度名称 | 工作流 | 所属队列 | 触发周期 |
| --- | --- | --- | --- |
| `cloudhelm-preview-maintenance-v1` | `workspaces.preview.maintenance.v1` | `maintenance` | `* * * * *`（每分钟） |
| `cloudhelm-reply-timeouts-v1` | `agent_runtime.reply_timeouts.v1` | `maintenance` | `* * * * *`（每分钟） |
| `cloudhelm-data-retention-v1` | `operations.data_retention.v1` | `maintenance` | `*/15 * * * *`（每 15 分钟） |
| `cloudhelm-external-probe-v1` | `operations.external_probe.v1` | `external_probes` | `*/5 * * * * *`（每 5 秒） |
| `cloudhelm-notifications-v1` | `operations.notifications.v1` | `notifications` | `*/15 * * * * *`（每 15 秒） |
| `cloudhelm-push-reconciliation-v1` | `repositories.reconcile_push.v1` | `engineering` | `* * * * *`（每分钟） |

数据保留清理任务支持通过环境变量调整窗口（实现见 [retention.py](../../modules/operations/retention.py)）：

| 环境变量 | 默认值 | 清理对象与保护规则 |
| --- | --- | --- |
| `CLOUDHELM_RETENTION_DBOS_SCHEDULED_HOURS` | `24` | 定时及临时 DBOS 终态工作流（走 DBOS 官方接口） |
| `CLOUDHELM_RETENTION_DBOS_WORKFLOW_DAYS` | `7` | 绑定业务对象的 DBOS 终态工作流（跳过活跃 `autopilot_jobs` / `agent_runs`） |
| `CLOUDHELM_RETENTION_OBSERVATIONS_DAYS` | `7` | `delivery_target_observations` 与 `drift_records`（保留每环境最新 1 条及活跃故障引用） |
| `CLOUDHELM_RETENTION_PROBE_SAMPLES_DAYS` | `7` | `probe_samples`（下限 24 小时，每条策略至少保留最新 16 条） |
| `CLOUDHELM_RETENTION_REMOTE_SAMPLES_HOURS` | `24` | `delivery_remote_samples`（远端时间校对样本） |
| `CLOUDHELM_RETENTION_STREAM_CHUNKS_DAYS` | `7` | `agent_run_stream_chunks`（仅清已结束 Run 的流式分片，并同步推进 `agent_sessions.stream_retained_from`，不动排队或运行中的记录） |
| `CLOUDHELM_RETENTION_ARCHIVED_DELTA_MINUTES` | `60` | 已归档进 `agent_session_turns` 的旧 `thinking_delta`/`text_delta` 流式分片，按分钟滚动清理并推进 `agent_sessions.stream_retained_from` |
| `CLOUDHELM_RETENTION_TOOL_IO_DAYS` | `7` | `agent_tool_io`（仅清已结束 Run 的工具完整脱敏 IO，不动排队或运行中的记录） |
| `CLOUDHELM_RETENTION_OUTBOX_HOURS` | `24` | 已分发的 `outbox` 记录（不动未分发记录） |
| `CLOUDHELM_RETENTION_SYNC_EVENTS_DAYS` | `7` | `sync_dispatch_events`（同事务推进 `sync_streams.retained_from`） |
| `CLOUDHELM_RETENTION_NOTIFICATION_ATTEMPTS_DAYS` | `30` | `notification_attempts`（仅清已终态且无需人工核对的通知） |
| `CLOUDHELM_RETENTION_BATCH_SIZE` | `500` | 单批清理上限（1～5000），避免长事务锁表 |
| `CLOUDHELM_RETENTION_MAX_BATCHES` | `20` | 每轮单表最多执行的清理批数（1～200） |

## 3. 用户、项目与会话管理

维护 CLI 使用 `migrator` 角色并记录维护审计，系统不预置默认账号或超管，建项目前需先建用户：

```bash
uv run --locked python -m modules.identity.cli create-user \
  --user-id owner --display-name '项目所有者'
uv run --locked python -m modules.identity.cli set-password \
  --user-id owner --username owner --password-stdin
uv run --locked python -m modules.identity.cli issue-pairing-code \
  --user-id owner --lifetime-seconds 2592000 --code-ttl-seconds 600
uv run --locked python -m modules.identity.cli create-project \
  --project-id example --owner-user-id owner --name '示例项目'
```

- **登录与双令牌机制**：桌面端通过账号密码（`POST /api/auth/login`，scrypt 哈希校验，连续输错 5 次锁定 5 分钟）或一次性配对码（`POST /api/auth/pairing/exchange`，格式 `CH-XXXX-XXXX`，默认 10 分钟有效、用后即废）登录。登录成功后同时返回短访问令牌（`cha1_` 前缀，默认 15 分钟有效）与长刷新令牌（`chr1_` 前缀，默认 30 天有效），数据库仅保存两者的 SHA-256 摘要，不再签发或导入磁盘用户会话令牌文件，也不再接受旧版 `ch1_` 令牌。
- **令牌刷新、重放保护与环境变量**：短令牌临近过期时调用 `POST /api/auth/refresh`（免 Bearer）轮换一组新的短访问令牌与长刷新令牌，刷新不递增会话版本号。若检测到已被轮换的旧刷新令牌再次提交，服务端立即返回 `401 refresh_token_reused` 并自动吊销整条会话及全部短令牌。可通过 `CLOUDHELM_ACCESS_TOKEN_TTL_SECONDS`（默认 `900`，允许 `60..3600` 秒）和 `CLOUDHELM_REFRESH_TOKEN_TTL_SECONDS`（默认 `2592000`，允许 `60..2592000` 秒）调整有效期。
- **会话操作与演示引导**：已登录用户可通过 `POST /api/auth/pairing-codes` 为自己生成一次性配对码、`POST /api/auth/password` 修改密码（保留当前会话并自动吊销同一用户的其他活跃会话）、`POST /api/auth/logout` 退出当前会话；也可凭刷新令牌免 Bearer 调用 `POST /api/auth/revoke` 吊销会话。运行 `bash scripts/cloudhelm.sh bootstrap-demo` 会自动建好演示用户、项目和 `developer` 角色，并返回一个全新的一次性登录配对码（`pairing_code`）；如需改为账号密码登录，执行 `modules.identity.cli set-password` 设置密码即可。
- **维护吊销**：吊销指定会话或禁用用户使用 `revoke-session --session-id <ID>` 与 `disable-user --user-id <ID>`；撤销会话拦截后续请求但不自动取消已受理任务。

## 4. 启动 API、Worker 与调用规则

手动启动 API 与单 Worker（分别读取各自角色凭据文件）：

```bash
uv run --locked python -m services.hub-api \
  --uds "$HOME/.local/share/cloudhelm/api/api.sock"
# 本机联调可加 --dev-loopback-port 19080（仅绑 127.0.0.1）

uv run --locked python -m services.hub-worker
```

API 启动校验 socket 父目录 `0700`、文件 `0600` 且位于 Linux 原生文件系统。同一实例同一账号只允许运行一个 Worker，重复启动直接拒绝。`GET /health/live` 仅检查 API 进程存活，登录后调用 `GET /api/health/stack` 可查看数据库版本、Worker 进程锁、ResourceHost 状态与远端节点心跳汇总。

HTTP 接口调用规则：

- **认证、协议头与统一错误体**：登录后携带短访问令牌 `Authorization: Bearer <access_token>`；JSON 写请求带 `Content-Type: application/json`、`Idempotency-Key` 与 `X-CloudHelm-Api-Schema: hub-api-r44`。旧协议版本报 `api_schema_not_supported`，重复 JSON 键、未知字段与超长正文均拒收。写命令响应统一返回 `X-CloudHelm-Command-Id` 头（有事件时同时返回 `X-CloudHelm-Affected-Domains` 与 `X-CloudHelm-Affected-Bindings`）；所有错误响应通过 `ApiErrorResponse` 返回 `{ code, message, hint, blocking_object_ids }`，直接提供简体中文说明与排障提示；`sync-r1` 事件流同步下发 `affected_domains` 与 `affected_binding_ids`。
- **完整接口定义**：见 [hub.json](../../packages/contracts/openapi/hub.json) 与[契约目录总览](contracts-overview.md)。所有核心写接口校验预期版本号与 `control_revision`；HTTP `202` 仅表示请求已受理，业务完成状态以对应查询接口或完成报告为准。

| 功能域 | 常用接口入口 |
| --- | --- |
| 认证、会话与项目 | `POST /api/auth/{login,pairing/exchange,refresh,revoke,pairing-codes,password,logout}`、`GET /api/auth/me`、`GET/POST /api/projects`、`PATCH /api/projects/{project_id}`、`GET/POST .../automation-settings`、`.../role-bindings` |
| 查询与增量同步 | `GET /api/projects/{project_id}/{overview,inbox,events,tasks,releases,deployment-plans,incidents,operations,deliveries}`、`GET .../deliveries/{delivery_id}` |
| 源码、构建与分析 | `GET/POST .../repositories`、`POST .../repositories/{repository_id}/{fetches,pushes}`、`GET .../source-revisions`、`POST .../source-revisions/{source_revision_id}/deployment-requirements`、`.../deployment-analyses`、`GET/POST .../builds`（见[工程手册](engineering.md)） |
| 任务与 Agent | `POST /api/projects/{project_id}/{tasks,project-tasks}`、`PATCH /api/tasks/{task_id}`（改标题与置顶）、`POST /api/tasks/{task_id}/{start,pause,resume,complete,cancel,reconcile,delete}`、`GET .../agent-sessions/{session_id}/{timeline,stream,tools/{tool_call_id}}`、`POST .../agent-sessions/{session_id}/{messages,stop,delete}`、`PATCH/DELETE .../agent-sessions/{session_id}/messages/{input_id}`、`GET .../agent-summary` 与 `GET .../agent-runs/{run_id}`（见[Agent 运行时](agent-runtime.md)） |
| 交付与环境 | `GET/POST /api/projects/{project_id}/environments`、`.../prepare-deployment`、`GET .../deployment-operations/{operation_id}`（见[归档交付](delivery.md)） |
| 监控、日志与故障 | `GET/POST .../probes`、`.../services/{service}/logs`、`.../notification-channels`、`/incidents`（见[持续运维](operations.md)） |
| 健康检查 | `GET /health/live`、`GET /api/health/stack` |

## 5. 开发验证

在 WSL 仓库根目录运行数据库初始化与三端 OpenAPI 一致性检查：

```bash
# 临时 PostgreSQL（127.0.0.1:55433，tmpfs，跑完自动清理）验证初始化、维护锁、角色隔离与事务回滚
uv run --locked --offline --no-sync python -B -m tests.integration.database.init_and_roles

# 离线核对 Hub、Remote 与 Runner 三份 OpenAPI 快照
uv run --locked --offline --no-sync python -B -m tests.contracts.public_openapi
```

其余测试与检查入口见[日常检查与测试命令](checks.md)。
