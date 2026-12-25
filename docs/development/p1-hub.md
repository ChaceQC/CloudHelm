# Hub 基础开发与维护

演示环境恢复、正式验收、发布和远端操作见[桌面交付流程](demo-workflow.md)。

从旧备份还原时先按[离线备份与隔离还原](p4-backup.md)建立新库，再按 [Worker 恢复说明](../../services/hub-worker/README.md)核对并授权。演示实例恢复脚本只用于重新启动原实例。

排查任务为什么仍占用资源时，使用 `GET /api/tasks/{task_id}/resource-reservations`。接口检查当前用户对任务所属项目的 `resource.read` 权限，最多返回 128 条，先列未释放的预留，同类按预留时间倒序。每条包含资源池、执行器、来源操作、预留时间、当前计入额度的资源和上次上报的序号、状态、磁盘回收情况。执行器失联时，旧的上报状态可能仍为 `running`，请按[资源账本手册](p4-runner.md)核对。

本文对应 [P1.1 实施说明](../implementation/p1-1-foundation.md) 与 [工程开发说明](p1-engineering.md)。Hub API 和单 worker 共用同一个 PostgreSQL 数据库：业务表放在 `cloudhelm` schema，DBOS 系统表放在 `dbos` schema。客户端配置见[客户端说明](p1-desktop.md)，单 worker 故障与控制延迟测试见 [P1.5-02 记录](../acceptance/p1/p1-5-02.md)。

`s2413` 是临时同机开发组合，开发验证和正式独立机器交付分开记录，详见[开发组合决定](../decisions/p0/s2413-development-envelope.md)和[支持矩阵](../acceptance/support-matrix.md)。

## 1. 环境与配置

后端跑在 WSL `Ubuntu-24.04`（仓库路径 `/mnt/e/Project/CloudHelm`），用 Python `3.12.13` 和根目录 `uv.lock`。数据库要求 PostgreSQL `16`（`>= 16.13`，不支持跨主版本或降级），DBOS 锁定 `3.2.0`。默认状态目录由 `modules/platform_paths.py` 解析（按 `CLOUDHELM_STATE_ROOT` > `XDG_STATE_HOME` > `~/.local/state/cloudhelm`），不再硬编码 `/home/cloudhelm` 或 UID `1000`。

可以直接复制根目录 [`.env.example`](../../.env.example) 为私有 `.env`（不入库），用一键脚本按档位启停（`L1` 最小控制面、`L2` 全栈开发、`L3` 含 HTTPS 远端执行通道）：

```bash
cd /mnt/e/Project/CloudHelm
bash scripts/cloudhelm.sh doctor
bash scripts/cloudhelm.sh up
bash scripts/cloudhelm.sh bootstrap-demo   # 幂等创建演示用户/项目、补授 developer 角色并生成 Desktop 凭据文件
bash scripts/cloudhelm.sh status
bash scripts/cloudhelm.sh down --stop-db
```

PostgreSQL 持久化编排模板在 [`infra/runtime/compose.yaml`](../../infra/runtime/compose.yaml)，同文件包含可选的 `searxng` 服务（`profiles: ["web-search"]`，只读挂载 [`infra/runtime/searxng/settings.yml`](../../infra/runtime/searxng/settings.yml)，仅监听 `127.0.0.1:18080`）。在 `.env` 中设置 `CLOUDHELM_SEARXNG_ENABLED=1` 后，运行 `bash scripts/cloudhelm.sh up` 会自动生成随机 `searxng_secret`、拉起 SearXNG 容器并向 API 与 Worker 注入地址和引擎列表。凭据、加密主密钥和动态 SAN TLS 证书生成在权限为 `0700`/`0600` 的 Linux 私有目录里。

L3 在同一个 HTTPS 端口提供 `/runner/v1` 和 `/remote/v1`，两个通道分别认证。按[桌面交付流程](demo-workflow.md#让目标机自行构建)登记目标机后，Worker 只派发源码，镜像保留在原节点。查看实例的 `logs/remote-http.log` 可分别核对 `source`、`image_upload`、`image_download` 三种请求的正文长度。源码包含文件清单，统计不含节点安装、HTTPS 开销、控制消息或目标机自行下载的公开依赖。计划详情中显示的归档大小用于核对本机存储。

手动分终端运行时先准备 `$UV`：

```bash
cd /mnt/e/Project/CloudHelm
export LANG=C.UTF-8 PYTHONUTF8=1
export UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
$UV sync --locked
```

各进程用独立的 PostgreSQL 角色连接。推荐通过下面的环境变量指向仅当前用户可读写的 UTF-8 文件（里面放连接 URL）；同一角色只能在 `*_DATABASE_URL` 和 `*_DATABASE_URL_FILE` 中二选一：

| 用途 | 环境变量 | 数据库角色 / 连接上限 |
|---|---|---|
| 数据库初始化、用户与项目引导 | `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` | `cloudhelm_migrator` / 4 |
| API | `CLOUDHELM_API_DATABASE_URL_FILE` | `cloudhelm_api` / 6（覆盖最多两个 API 的普通/控制连接池） |
| 单 worker + Remote 通道 | `CLOUDHELM_WORKER_DATABASE_URL_FILE` | `cloudhelm_worker` / 16（覆盖业务池、DBOS 池、监听及独立 `remote_http` 控制池） |

连接文件放在仅当前用户可读写的 Linux 私有目录，不要放进仓库、工作区、日志或客户端缓存。命令和日志只写文件路径，不打印 URL 或凭据；Runner 与 Remote Agent 不持有这些凭据。手动安装时，先建空库、角色和凭据文件；API 和 worker 都没有建库、建角色或 DDL 权限。

## 2. 数据库初始化

开发阶段从独立空库安装当前版，Hub、Desktop、Runner 和 Remote Agent 用同一份源码构建：

```bash
$UV run --locked python -m database.manage status
$UV run --locked python -m database.manage initialize
```

Hub API 提供只读健康汇总接口 `GET /api/health/stack`（`p1-hub-api-r28`），通过非阻塞 `fcntl.flock` 检查 Worker 进程锁，汇总数据库版本、ResourceHost 连通性和远端节点心跳。启动配置或数据库检查失败时，进程以退出码 `2` 退出，并输出脱敏错误码 JSON（如 `database_credential_source_required`）。

业务表由唯一的[初装脚本](../../database/migrations/versions/) `0001_hub_baseline` 建立。初始化在维护锁下建表并登记安装 ID 与操作 ID，随后初始化 DBOS、分配最小权限并标 `ready`。DBOS 工作流应用版本为 `cloudhelm-hub/0.15.0`，与 DBOS SDK `3.2.0` 和[软件版本](../../pyproject.toml)分别管理。新装包含 `deployment_analyses` 和 `deployment_adoptions`，记录部署分析和采纳决定。

Hub、Worker、Desktop、Runner 和 Remote Agent 使用同版代码。新环境从独立空库安装，另接执行器。切换前先停止旧环境派发并核对原操作，保留原库、账本与归档。不要用新版本继续执行旧计划。

Worker 在独立 `autopilot` 队列执行 `workflow.autopilot.v1`，每分钟检查机外入口和到期通知。只读部署分析复用 `models` 队列，使用 [`deployment-tools-r2`](p2-runtime.md#只读部署分析) 查询获准的目标和结果。

如果需要在线加密存自定义模型 API Key，要在 API 和 worker 里同时配同一个 `CLOUDHELM_MODEL_SECRET_KEY_FILE`（服务用户私有的 `0600` 文件，32～4096 字节）。`cloudhelm_api` 只能写密文和读非敏感元数据，解密只在 `cloudhelm_worker` 发真实模型请求时进行。

同版数据库已经 `ready` 时，重复跑 `initialize` 会直接返回已有安装信息。结构不匹配、来源不明或处于恢复锁定时会拒启；请为当前开发版另建空库。初始化中途失败时，先 `status` 查原操作 ID，再用 `initialize --operation-id` 接着跑完。返回值里的 `dbos_schema_version` 可能为 `null`（DBOS 不公开精确数字版本），启动时会核对锁定的 SDK 版本和初始化记录。

## 3. 用户、项目与会话

维护 CLI 用 migrator 身份，记本机 UID 和维护会话。系统不预置默认用户或超管，建项目必须指定已有用户为所有者：

```bash
$UV run --locked python -m modules.identity.cli create-user \
  --user-id owner --display-name '项目所有者'
$UV run --locked python -m modules.identity.cli create-project \
  --project-id example --owner-user-id owner --name '示例项目'
$UV run --locked python -m modules.identity.cli issue-session \
  --user-id owner \
  --credential-file /home/cloudhelm/.local/share/cloudhelm/credentials/owner-session \
  --lifetime-seconds 28800
```

会话有效期 60～2592000 秒（最长 30 天，默认 28800 秒），生成随机 bearer 令牌，数据库只存哈希。凭据文件必须写在当前用户的 Linux 原生目录（目录 `0700`，新文件 `0600`），拒绝覆盖已有文件、符号链接和 Windows 挂载路径。

如果数据库提交结果不明，CLI 会留着已写出的凭据文件，返回 `session_issue_unconfirmed` 和核对 ID；先按这个 ID 核对，别直接当签发成功。HTTP 接口不开放签发凭据或注册用户。

```bash
$UV run --locked python -m modules.identity.cli revoke-session \
  --session-id '<已有会话标识>'
$UV run --locked python -m modules.identity.cli disable-user \
  --user-id '<已有用户标识>'
```

撤销会话会拦后续 HTTP 请求，不会顺带取消已受理的后台任务；禁用用户或撤项目角色会在后续鉴权时拦新动作，取消 Task 需调专门的取消接口。

## 4. API 与单 worker

初始化完数据库和用户后，在两个 WSL 终端分别起 API 和 worker（各读各的角色连接文件）：

```bash
$UV run --locked python -m services.hub-api \
  --uds /home/cloudhelm/.local/share/cloudhelm/api/api.sock
```

```bash
$UV run --locked python -m services.hub-worker
```

API socket 父目录要 `0700`，socket 文件 `0600`，启动时会检查 Linux 原生文件系统和符号链接。本机联调可加 `--dev-loopback-port 19080`（只绑 `127.0.0.1`）。

worker 就绪后打印带 UTC 时间的 `ready`。同一实例在同一账号下只允许跑一个 worker，重复启动直接拒，不删锁文件也不抢占。发 `SIGTERM`/`SIGINT` 后要等进程真退出；`--shutdown-grace-seconds` 只管 DBOS SDK 的退出等待时间，详见 [worker 说明](../../services/hub-worker/README.md)。

管理接口调用规则：
- **认证**：`Authorization: Bearer` 传令牌；客户端直接读受保护凭据文件，不放进 URL、命令行参数或日志。
- 写请求带**幂等键** `Idempotency-Key`（重试保持原请求体，改参数换新键）。JSON 请求带 `Content-Type: application/json` 和 `X-CloudHelm-Api-Schema: p1-hub-api-r28`。旧版本报 `api_schema_not_supported`，重复 JSON 键、未知字段和超长请求体均拒收。
- **客户端配对**：Desktop 与 Hub 同版配对；Agent 统计真实请求数并通过短窗口 SSE 推脱敏展示流；人测选项只列可测候选和测试者。

| 用途 | 入口 |
|---|---|
| 当前会话、项目读取 | `GET /api/auth/me`、`GET /api/projects`、`GET /api/projects/{project_id}` |
| 项目名称、角色与自动配置 | `PATCH /api/projects/{project_id}`；`GET/POST /api/projects/{project_id}/automation-settings`；`GET/POST /api/projects/{project_id}/role-bindings`；`POST /api/projects/{project_id}/role-bindings/revoke` |
| 项目源码导入 | `POST /api/projects/{project_id}/source-imports`（内置便签项目）或 `POST /api/projects/{project_id}/git-source-imports`（无凭据 HTTPS）；`GET /api/projects/{project_id}/source-imports` |
| [检查部署要求](p1-engineering.md#检查已登记提交的部署要求) | `POST /api/projects/{project_id}/source-imports/{operation_id}/deployment-requirements`，只读，需 `project.manage` 和 `resource.read` |
| [AI 部署分析](p2-runtime.md#只读部署分析) | `POST /api/projects/{project_id}/deployment-analyses` 可指定 `binding_id` 和 `result_id`，用 `GET` 查列表，在同一路径追加 `/{analysis_id}` 查详情 |
| [远端部署](p1-delivery.md#3-环境配置与计划) | `POST /api/projects/{project_id}/environments/{binding_id}/prepare-deployment` 准备计划。用 `GET /api/projects/{project_id}/deployment-operations/{operation_id}` 查实际进度 |
| Task 创建与状态 | `POST /api/projects/{project_id}/tasks`；`GET /api/tasks/{task_id}` |
| Task 控制 | `POST /api/tasks/{task_id}/start`、`/complete`、`/cancel`、`/reconcile`、`/delete` |
| 工作项接受 | `POST /api/tasks/{task_id}/work-items/accept`，见[正式验收与工作项接受](p2-verification.md#报告查询与采用) |
| 来源、工作区、候选与构建 | 见[工程入口](p1-engineering.md#4-工程入口与本机注册) |
| 唯一完成报告 | `GET /api/tasks/{task_id}/completion-report` |
| [项目环境状态](p5-operations.md) | `GET /api/projects/{project_id}/environments` 和 `GET /api/projects/{project_id}/environments/{binding_id}`，需要 `resource.read` |
| 进程存活 | `GET /health/live` |

环境列表和详情的 `reported_recently` 表示当前执行器的采样时间是否在最近 60 秒内。即使节点已上报，容器也可能还需核对。分别读取 `probe_coverage.containers`、`internal_http` 和 `external_http` 查看覆盖情况。HTTP 的 `current` 表示近期有样本，检查是否成功要看 `latest.result.passed`。配置、故障与确认接口见[持续运维](p5-operations.md)。

无库站点只使用 `internal_http`，检查项为 `site`。通过 `GET /api/projects/{project_id}/environments/{binding_id}/probes` 查看策略、试跑和最近样本。Remote Agent 按当前生效计划探测目标机回环入口，Hub 不为该站点派发机外 HTTP 检查。

完整字段见 [Hub OpenAPI](../../packages/contracts/p1/hub-openapi.json) 和 [接口说明](../../packages/contracts/p1/README.md)。项目修改和 Task 状态流转都要校验预期版本号，Task 完成还要校验 `control_revision` 和输入有效性版本。`202` 只表示请求已受理，最新状态看查询接口。

Git 导入只收无需认证的 HTTPS URL，拒绝内嵌凭据、query、fragment 和本地路径。Worker 拉取并校验通过后才登记源码；用原 `Idempotency-Key` 重试返回原受理响应，结果不明先按原操作 ID 查询。Task 声明引用的来源和证据须先在系统内登记，普通 HTTP 接口不能直接上传完成结论或停止证明。

## 5. 开发验证

```bash
$UV run --locked python -m scripts.p1.check_database
```

脚本用预设 PostgreSQL 镜像在 WSL 起一个临时 Compose（监听 `127.0.0.1:55433`，端口冲突直接退），随机生成临时凭据、数据放 `tmpfs`，跑完自动清理。它验证初始化与维护锁、角色权限、UoW 回滚和基础 DBOS 查询，不起业务 worker 也不调模型。

OpenAPI 定义核对不进 lifespan、不读凭据也不连数据库：

```bash
$UV run --locked python -m scripts.p1.check_public_contracts
```

日常检查入口见[日常检查](checks.md)，早期一次性脚本如需复核可按[取回历史脚本](p0-seams.md#取回历史脚本)从 Git 检出。
