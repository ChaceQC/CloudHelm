# Hub 基础开发与维护

演示环境恢复、正式验收、发布与远端操作见[桌面交付流程](demo-workflow.md)。

本文对应 [P1.1 实施说明](../implementation/p1-1-foundation.md) 与 [工程开发说明](p1-engineering.md)。Hub API 和单 worker 共用同一个 PostgreSQL 数据库：业务表位于 `cloudhelm` schema，DBOS 系统表位于 `dbos` schema。当前入口适用于可信维护者管理的开发环境；客户端配置见[客户端说明](p1-desktop.md)，单 worker 故障与控制延迟测试见 [P1.5-02 记录](../acceptance/p1/p1-5-02.md)。

`s2413` 是临时同机开发组合，开发验证结果与正式独立机器交付分开记录，详见[开发组合决定](../decisions/p0/s2413-development-envelope.md)和[支持矩阵](../acceptance/support-matrix.md)。

## 1. 环境与配置

后端工程运行在 WSL `Ubuntu-24.04`（仓库路径 `/mnt/e/Project/CloudHelm`），使用 Python `3.12.13` 和根目录 `uv.lock`；数据库要求 PostgreSQL `16`（`>= 16.13`，不支持跨主版本或降级），DBOS 锁定为 `3.2.0`。默认运行态状态目录由 `modules/platform_paths.py` 动态解析（按 `CLOUDHELM_STATE_ROOT` > `XDG_STATE_HOME` > 当前用户 `~/.local/state/cloudhelm` 优先级确定），不再硬编码 `/home/cloudhelm` 或 UID `1000`。

可直接复制根目录 [`.env.example`](../../.env.example) 为本机私有 `.env`（不入库），用一键脚本按档位启停（`L1` 最小控制面、`L2` 全栈开发、`L3` 含 HTTPS 远端执行通道）：

```bash
cd /mnt/e/Project/CloudHelm
bash scripts/cloudhelm.sh doctor
bash scripts/cloudhelm.sh up
bash scripts/cloudhelm.sh bootstrap-demo   # 幂等创建演示用户/项目并自动补授 developer 角色，生成 Desktop 凭据文件
bash scripts/cloudhelm.sh status
bash scripts/cloudhelm.sh down --stop-db
```

运行态 PostgreSQL 持久化编排模板位于 [`infra/runtime/compose.yaml`](../../infra/runtime/compose.yaml)；凭据、加密主密钥与动态 SAN TLS 证书均生成在权限为 `0700`/`0600` 的 Linux 私有目录中。

手动分终端运行时，先准备 `$UV`：

```bash
cd /mnt/e/Project/CloudHelm
export LANG=C.UTF-8 PYTHONUTF8=1
export UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
$UV sync --locked
```

各进程使用独立的 PostgreSQL 角色连接配置。推荐通过下列环境变量指向仅当前用户可读写的 UTF-8 文件（文件内容为连接 URL）；同一角色只能在 `*_DATABASE_URL` 和 `*_DATABASE_URL_FILE` 中二选一。

| 用途 | 环境变量 | 数据库角色 / 连接上限 |
|---|---|---|
| 数据库初始化、用户与项目引导 | `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` | `cloudhelm_migrator` / 4 |
| API | `CLOUDHELM_API_DATABASE_URL_FILE` | `cloudhelm_api` / 6（覆盖最多两个 API 的普通/控制连接池） |
| 单 worker + Remote 通道 | `CLOUDHELM_WORKER_DATABASE_URL_FILE` | `cloudhelm_worker` / 16（覆盖业务池、DBOS 系统池、监听及独立 `remote_http` 控制池） |

连接文件必须放在仅当前用户可读写的 Linux 私有目录，不要放进仓库、工作区、日志或客户端缓存。文档命令和日志只记录文件路径，不打印连接 URL、凭据或摘要；Runner 与 Remote Agent 不能获取这些 Hub 数据库凭据。

手动安装时，维护者先创建空库、上述角色和凭据文件。`cloudhelm_migrator` 持有初始化权限，API 与 worker 没有建库、建角色或 DDL 权限。项目角色与数据库维护权限相互独立。

## 2. 数据库初始化

以下命令只作用于明确配置的数据库。开发阶段使用独立空库安装，Hub、Desktop、Runner 和 Remote Agent 使用同一份源码构建。

```bash
$UV run --locked python -m database.manage status
$UV run --locked python -m database.manage initialize
```

Hub API 提供只读底座健康汇总接口 `GET /api/health/stack`（`p1-hub-api-r11`），通过非阻塞 `fcntl.flock` 检查 Worker 进程锁，汇总数据库基线、ResourceHost 连通性与远端目标心跳。启动配置或数据库就绪检查失败时，服务以退出码 `2` 退出，并输出脱敏后的错误码 JSON（如 `database_credential_source_required`）便于排障。

业务结构由唯一的[初装基线](../../database/migrations/versions/) `0001_hub_baseline` 建立。初始化在数据库维护锁下创建当前结构并登记安装标识和操作 ID，随后初始化 DBOS、分配最小权限并标记 `ready`。工作流应用版本 `cloudhelm-hub/0.7.0` 与[软件版本](../../pyproject.toml)分开维护。

如果需要在线加密保存自定义模型 API Key，须在 API 和 worker 中共同配置 `CLOUDHELM_MODEL_SECRET_KEY_FILE`（指向当前服务用户私有的 `0600` 文件，长度 32～4096 字节）。`cloudhelm_api` 只能写密文表和读取非密文元数据，解密只在 `cloudhelm_worker` 发起真实模型请求时进行。

同版数据库处于 `ready` 时，重复运行 `initialize` 会返回已有安装信息。结构不匹配、来源不明或恢复锁定时会拒绝启动；请为当前开发版另建实例和空库。当前版初始化中途失败时，先用 `status` 查出原操作 ID，再用 `initialize --operation-id` 续跑同一次操作。

返回结果中的 `dbos_schema_version` 可能为 `null`，因为 DBOS 未公开精确的数字版本。启动时核对锁定 SDK 版本和初始化记录。

## 3. 用户、项目与会话

维护 CLI 使用 migrator 身份，记录操作时的本机 UID 与维护会话。系统不预置默认用户或超级管理员，创建项目时必须指定已有用户作为所有者。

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

会话有效期为 60～86400 秒（默认 28800 秒）。签发时生成随机 opaque bearer 令牌，数据库只保存哈希摘要。凭据文件必须写入当前用户拥有的 Linux 原生目录（目录权限 `0700`，新文件 `0600`），拒绝覆盖已有文件、符号链接以及 Windows 映射文件系统。输出回执仅含用户/会话 ID、文件路径和到期时间。

数据库提交结果不明确时，CLI 会保留已写入的凭据文件，返回 `session_issue_unconfirmed` 与核对 ID；请先按该 ID 核对，不要直接当作签发成功。HTTP 接口不提供凭据签发、用户注册或跨项目创建能力。

```bash
$UV run --locked python -m modules.identity.cli revoke-session \
  --session-id '<已有会话标识>'
$UV run --locked python -m modules.identity.cli disable-user \
  --user-id '<已有用户标识>'
```

撤销会话会拦截后续 HTTP 请求，但不会自动取消已受理的后台任务。禁用用户、撤销项目角色或委托会在后续推进的鉴权检查中阻止新动作；取消 Task 需调用其独立的取消接口。

## 4. API 与单 worker

完成数据库与身份初始化后，在两个 WSL 终端分别启动 API 和 worker（各进程读取各自的角色连接文件，见 §1）：

```bash
$UV run --locked python -m services.hub-api \
  --uds /home/cloudhelm/.local/share/cloudhelm/api/api.sock
```

```bash
$UV run --locked python -m services.hub-worker
```

API socket 父目录要求 `0700`，socket 文件为 `0600`，启动时会检查 Linux 原生文件系统与符号链接。本机 TCP 联调可显式传入 `--dev-loopback-port 19080`（仅绑定 `127.0.0.1`）。

worker 启动就绪后输出带 UTC 时间的 `ready`。同一安装实例在同一本机账户下只允许运行一个 worker，重复启动会直接拒绝，不会删除锁文件或等待抢占。发送 `SIGTERM`/`SIGINT` 后须等待操作系统进程真正退出；`--shutdown-grace-seconds` 只限定 DBOS SDK 的退出等待时间，详情见 [worker 说明](../../services/hub-worker/README.md)。

管理接口调用约定：
- 认证方式：通过 `Authorization: Bearer` 头传递令牌；客户端直接读取受保护凭据文件，不把令牌放进 URL、命令行参数或日志。
- 幂等与格式：写操作携带 `Idempotency-Key`（同键重试须保持原请求体，改参数须换新键）；JSON 请求须声明 `Content-Type: application/json` 并携带 `X-CloudHelm-Api-Schema: p1-hub-api-r11`。旧版本返回 `api_schema_not_supported`，重复 JSON 键、未知字段和超长请求体也会被拒绝。
- 配套行为：Desktop 与 Hub 需成套升级；Agent 统计真实请求数并通过短窗口 SSE 提供脱敏实时展示流；人测选项仅含可测候选和测试者，环境地址按具体轮次的环境 ID 查询。

| 用途 | 入口 |
|---|---|
| 当前会话、项目读取 | `GET /api/auth/me`、`GET /api/projects`、`GET /api/projects/{project_id}` |
| 项目名称、角色 | `PATCH /api/projects/{project_id}`；`GET/POST /api/projects/{project_id}/role-bindings`；`POST /api/projects/{project_id}/role-bindings/revoke` |
| 项目源码导入 | `POST /api/projects/{project_id}/source-imports`（内置示例便签项目）或 `POST /api/projects/{project_id}/git-source-imports`（无凭据 HTTPS）；`GET /api/projects/{project_id}/source-imports` 查询 |
| Task 创建与状态 | `POST /api/projects/{project_id}/tasks`；`GET /api/tasks/{task_id}` |
| Task 控制 | `POST /api/tasks/{task_id}/start`、`/complete`、`/cancel`、`/reconcile` |
| 工作项接受 | `POST /api/tasks/{task_id}/work-items/accept`，见[正式验收与工作项接受](p2-verification.md#查询与选择) |
| 来源、工作区、候选与构建 | 工程申请、文件修改及操作查询见[工程入口](p1-engineering.md#4-工程入口与本机注册) |
| 唯一完成报告 | `GET /api/tasks/{task_id}/completion-report` |
| 进程存活 | `GET /health/live` |

完整字段定义见 [Hub OpenAPI 接口定义](../../packages/contracts/p1/hub-openapi.json)及[契约说明](../../packages/contracts/p1/README.md)。项目修改和 Task 状态流转都会校验预期版本号，Task 完成还会校验控制版本与输入有效性版本。`202` 仅表示请求已受理，最新业务状态以查询接口为准；幂等重试返回的是首次受理时的原始回执。

Git 导入只接受无需认证的 HTTPS 仓库 URL，拒绝内嵌凭据、查询参数、fragment 和本地路径。Worker 完成拉取与校验后才会登记源码；只有确认拉取已结束且未发布源码时，查询状态才会标记为 `failed` 并返回具体原因。用原 `Idempotency-Key` 重试可取回原受理回执；若项目尚未登记源码，可用最新项目版本、新幂等键和修正后的 URL/引用重提；结果未明时先按原操作 ID 查询。

Task 声明引用的来源与证据必须提前在系统内登记，普通 HTTP 接口不接受直接上传完成结论、人测通过证明或执行器停止证明。缺少最终候选、必要验收报告或仍有未确认的写操作时，Task 完成会被拒绝。

## 5. 开发验证

```bash
$UV run --locked python -m scripts.p1.check_database
```

该脚本使用预设 PostgreSQL 镜像，在 WSL 启动一个带资源上限的临时 Compose 项目（监听 `127.0.0.1:55433`，端口冲突时直接退出）。数据库凭据随机生成在临时私有目录中，数据存放在 `tmpfs`，跑完后自动清理容器和目录。

脚本验证初始化与维护锁互斥、角色和 schema 权限、工作单元（UoW）事务回滚及基础 DBOS 查询，不启动业务 worker，也不跑 P0 或外部模型调用。

OpenAPI 接口定义核对不进入服务 lifespan，也不读取凭据或连接数据库：

```bash
$UV run --locked python -m scripts.p1.check_public_contracts
```

早期的 `check_foundation` 全流程、Task 故障并发用例及配套夹具已从当前分支移除。如需复核历史结果，可从 Git 查询原 InputSet 并独立检出，见[取回历史脚本](p0-seams.md#取回历史脚本)。日常保留的检查范围见[日常定向检查](checks.md)，实际执行结果记录在验收文档和 [PROJECT_PROGRESS.md](../../PROJECT_PROGRESS.md)。
