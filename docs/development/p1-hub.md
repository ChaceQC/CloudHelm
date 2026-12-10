# Hub 基础开发与维护

本文对应 [P1.1 实施说明](../implementation/p1-1-foundation.md) 与当前 [工程开发说明](p1-engineering.md)。Hub API 和单 worker 共用一个 PostgreSQL 数据库，业务表在 `cloudhelm` schema，DBOS 系统表在 `dbos` schema。当前入口用于受信任平台所有者管理的开发环境；构建与增量开发的支持范围见工程说明，基础 Windows Desktop 见[客户端说明](p1-desktop.md)，单 worker、未知资源收尾及恢复门禁的当前证据见 [P1.5-02 记录](../acceptance/p1/p1-5-02.md)，完整 Agent、跨端客户端、远程交付及恢复支持按各自工作包接入。

s2413 是临时同机开发组合。其快照记录采集时的系统状态，安装、配额和运行结果须在该机器上验证。正式独立交付需要在独立目标验证。见[开发组合决定](../decisions/p0/s2413-development-envelope.md)及[支持矩阵](../acceptance/support-matrix.md)。

## 1. 环境与配置

本仓库的本机工程运行在 WSL `Ubuntu-24.04`，路径为 `/mnt/e/Project/CloudHelm`。解释器固定 Python `3.12.13`，依赖通过根目录 `uv.lock` 管理；PostgreSQL 支持主版本 `16`（`>= 16.13`，拒绝跨主版本或降级），DBOS 固定 `3.2.0`。默认运行态状态根路径由 `modules/platform_paths.py` 动态解析（优先 `CLOUDHELM_STATE_ROOT` / `XDG_STATE_HOME` / 服务用户 `~/.local/state/cloudhelm`），不再硬编码 `/home/cloudhelm` 或 UID `1000`。

可直接复制根目录 [`.env.example`](../../.env.example) 为本机私有 `.env`（不入库）并使用一键运行栈工具按档位启停（`L1` 最小控制面、`L2` 全栈开发、`L3` 含 HTTPS 远端执行通道）：

```bash
cd /mnt/e/Project/CloudHelm
./scripts/cloudhelm.sh doctor
./scripts/cloudhelm.sh up
./scripts/cloudhelm.sh bootstrap-demo   # 幂等创建演示用户/项目并自动补授 developer 角色，生成 Desktop 凭据文件
./scripts/cloudhelm.sh status
./scripts/cloudhelm.sh down --stop-db
```

运行态 PostgreSQL 持久化编排模板位于 [`infra/runtime/compose.yaml`](../../infra/runtime/compose.yaml)；凭据、加密主密钥与动态 SAN TLS 证书均物化于 Linux `0700`/`0600` 私有目录。

手动分终端运行时先定义 `$UV`：

```bash
cd /mnt/e/Project/CloudHelm
export LANG=C.UTF-8 PYTHONUTF8=1
export UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
$UV sync --locked
```

为各进程提供独立的 PostgreSQL 认证配置。推荐使用下列环境变量引用受保护的 UTF-8 文件，文件内容是该角色的连接 URL；同一角色只能选择 URL 或 URL_FILE 一个来源。

|用途|配置字段|数据库角色 / 连接上限|
|---|---|---|
|受控迁移、用户与项目引导|`CLOUDHELM_MIGRATOR_DATABASE_URL_FILE`|`cloudhelm_migrator` / 4|
|API|`CLOUDHELM_API_DATABASE_URL_FILE`|`cloudhelm_api` / 6，覆盖最多两个 API 的普通/控制池|
|单 worker + Remote 通道|`CLOUDHELM_WORKER_DATABASE_URL_FILE`|`cloudhelm_worker` / 16（兼容旧库 10，覆盖业务池、DBOS 系统池、监听与独立 remote_http control 池）|

配置文件置于 Linux 受限目录，使用所有者专用权限，不放入仓库、工作区、日志或普通客户端缓存。文档命令只引用路径，不打印连接 URL、认证材料或摘要。Runner/Remote Agent 不取得这些 Hub 凭据。

非临时环境由安装维护方准备独立数据库、上述角色和认证文件；服务不自行创建数据库角色。`cloudhelm_migrator` 拥有初始化/维护所需权限，API/worker 没有建库、建角色或 DDL 权限。业务角色与公开 API 动作权限仍分别校验，持有项目角色不等于数据库维护权。

## 2. 受控数据库初始化

以下命令只对当前显式配置的开发数据库执行；首次初始化须是已准备的受控目标。普通 API 和 worker 不执行迁移。

```bash
$UV run --locked python -m database.manage status
$UV run --locked python -m database.manage initialize
# 已有 ready 安装在停止全部 worker 后执行受控线性升级（持维护锁、拒绝活跃 worker、升 Alembic 并重授最小权限）：
$UV run --locked python -m database.manage upgrade
```

Hub API 暴露只读底座健康汇总接口 `GET /api/health/stack`（`p1-hub-api-r9`），以无副作用非阻塞 `fcntl.flock` 探活 Worker 进程锁并汇总数据库基线、ResourceHost 连通性与远端目标心跳；启动配置或数据库就绪失败时，服务以退出码 2 精确输出脱敏安全码 JSON（如 `database_credential_source_required`）供排障。

新库的业务迁移目标是 `0027_delivery_executor_reconcile`。[0026](../../database/migrations/versions/0026_git_source_imports.py) 保留参照源码记录并增加 HTTPS Git 请求绑定及确认失败后的重提；[0027](../../database/migrations/versions/0027_delivery_executor_reconcile.py) 增加远端目标换代门禁及完成回执。初始化先登记安装和原操作身份，再按顺序执行业务迁移和 DBOS 初始化。工作流应用版本 `cloudhelm-hub/0.7.0` 与[软件版本](../../pyproject.toml)分别管理；旧版业务修订保留在[迁移目录](../../database/migrations/versions/)。

若启用在线加密保存自定义模型 API Key，须在 API 与 worker 环境中共同配置 `CLOUDHELM_MODEL_SECRET_KEY_FILE`（指向当前服务用户私有的 `0600` 文件，32～4096 字节）；`cloudhelm_api` 仅具密文表写入与非密文元数据读取权限，解密只在 `cloudhelm_worker` 真实出站时执行。

同版本的安装已是 `ready` 时，重复调用会返回已登记的基线。`initialize` 只用于首次准备和同版本核对；已有旧版本、来源不明、正在维护或恢复门禁关闭的安装会被拒绝。初始化中断后先查询状态；继续已登记的初始化时，将原操作 ID 传给 `initialize --operation-id`。固定 `0008` 快照只能在获授权的独立副本上按[受限维护说明](p1-delivery.md#31-独立恢复副本的受限维护)升级到 `0011`，副本仍不提供普通运行入口。

成功回执中的 `dbos_schema_version` 仍可为 `null`：公开接口没有提供本轮可单独核验的精确数字版本。实际支持依据是固定 SDK、受控初始化来源及公开启动核验，不支持借此进行跨 SDK 升级、回退或旧备份自动恢复。

## 3. 用户、项目与会话

维护 CLI 使用 migrator 身份，并记录实际本机 UID 和维护会话。没有默认用户或万能管理员；创建项目必须显式指定已存在的所有者。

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

会话期限为 60～86400 秒，默认 28800 秒。签发程序使用随机 opaque bearer，数据库只保存摘要。交付目录必须是当前用户拥有的 Linux 原生文件系统目录，权限为 `0700`；新文件为 `0600`，拒绝覆盖、符号链接及 Windows 映射文件系统。回执只含用户/会话标识、文件位置与到期时间。

数据库提交不确定时，程序保留已交付文件并返回 `session_issue_unconfirmed` 与核对标识；先沿该身份核对，不把错误当作签发成功。普通 HTTP 不提供凭据签发、用户注册或跨项目创建入口。

```bash
$UV run --locked python -m modules.identity.cli revoke-session \
  --session-id '<已有会话标识>'
$UV run --locked python -m modules.identity.cli disable-user \
  --user-id '<已有用户标识>'
```

撤销会话会阻止新的 HTTP 请求，已可靠接受的原任务不会因为客户端注销而自动取消。禁用用户、撤销项目角色或委托会在后续推进的当前授权检查中阻止新动作；取消 Task 使用其独立控制命令。

## 4. API 与单 worker

完成受控数据库和身份初始化后，在同一仓库的两个 WSL 终端分别启动服务；各进程只消费自己的角色配置，角色与连接预算见 §1。

```bash
$UV run --locked python -m services.hub-api \
  --uds /home/cloudhelm/.local/share/cloudhelm/api/api.sock
```

```bash
$UV run --locked python -m services.hub-worker
```

API socket 的父目录为 `0700`，socket 为 `0600`，程序检查 Linux 原生文件系统与符号链接。需要本机 TCP 联调时，显式选择 `--dev-loopback-port 19080`，只绑定 `127.0.0.1`；实际 TLS、s2413 网络入口及 Desktop 通道另有安装与验证门禁。

worker 成功启动后输出带 UTC 时间的 `ready`。同一安装身份在受控本机账户下只允许一个 worker；第二实例拒绝，不通过删除锁或等待超时抢占。SIGTERM/SIGINT 提交停止请求后须等待 OS 进程实际退出；`--shutdown-grace-seconds` 只限定 SDK 收束等待。详细边界见 [worker 说明](../../services/hub-worker/README.md)。

管理请求通过 `Authorization: Bearer` 头认证，客户端直接消费受保护凭据，不将它放入 URL、进程命令参数或日志。命令使用 `Idempotency-Key`；同键重投保留原请求体，改变输入须使用新键。JSON 请求需要 `Content-Type: application/json`；当前管理 API 修订为 `X-CloudHelm-Api-Schema: p1-hub-api-r9`。携带旧修订的请求返回 `api_schema_not_supported`；重复 JSON 键、未知字段和超限正文也会拒绝。Desktop 与 Hub 成套更新；Agent 统计实际请求数并通过有限 SSE 提供脱敏实时展示流。人测选项只含可测候选和测试者，环境地址按准确轮次的环境标识查询。

|用途|入口|
|---|---|
|当前会话、项目读取|`GET /api/auth/me`、`GET /api/projects`、`GET /api/projects/{project_id}`|
|项目名称、角色|`PATCH /api/projects/{project_id}`；`GET/POST /api/projects/{project_id}/role-bindings`；`POST /api/projects/{project_id}/role-bindings/revoke`|
|项目源码导入|`POST /api/projects/{project_id}/source-imports`（内置参照）或 `POST /api/projects/{project_id}/git-source-imports`（无凭据 HTTPS）；`GET /api/projects/{project_id}/source-imports` 查询|
|Task 创建、当前状态|`POST /api/projects/{project_id}/tasks`；`GET /api/tasks/{task_id}`|
|Task 控制|`POST /api/tasks/{task_id}/start`、`/complete`、`/cancel`、`/reconcile`|
|工作项接受|`POST /api/tasks/{task_id}/work-items/accept`，见[正式验收与工作项接受](p2-verification.md#查询与选择)|
|来源、工作区、候选与构建|工程申请、文件修改及原操作查询见[工程入口](p1-engineering.md#4-工程入口与本机注册)|
|唯一完成报告|`GET /api/tasks/{task_id}/completion-report`|
|进程存活|`GET /health/live`|

准确字段和响应见 [HTTP 快照](../../packages/contracts/p1/hub-openapi.json)及[契约说明](../../packages/contracts/p1/README.md)。项目管理和 Task 新转换检查预期版本；完成还检查控制/输入有效性修订。`202` 只表示可靠接收，查询接口给出当前业务状态，幂等回执仍保存原时点响应。

Git 导入使用无需认证的 HTTPS 仓库 URL，不接受内嵌凭据、查询参数、片段或宿主路径。Worker 完成 Git 拉取及证据核对后登记源码；仅确认拉取结束且未发布源码时，查询状态为 `failed` 并返回固定原因。使用原 `Idempotency-Key` 重投可取回同一受理回执并按原操作查询；项目尚未登记源码时，用当前项目修订、新键和更正后的 URL 或引用重提。结果仍待核对时，先核对原操作。

Task 声明引用必须已由受控内部来源登记。普通 HTTP 不接受完整完成事实、人测通过或执行器停止证明。初始工作流只执行当前门禁与有界推进，尚未提供的构建或 Agent 能力会记录具体阻断；缺最终候选/验收或存在未知写操作时，完成继续拒绝。

## 5. 开发验证

```bash
$UV run --locked python -m scripts.p1.check_database
```

该方法使用固定 PostgreSQL 镜像，在 WSL 启动独立、临时、有资源上限的 Compose 项目，loopback 端口为 `55433`，冲突时拒绝。凭据由程序随机生成并存放在本次 Linux 私有目录，数据库数据使用 tmpfs；方法结束后定向清理本次项目及目录。

它验证初始化/维护互斥、角色和 schema 权限、UoW 回滚及有限公开 DBOS 查询，不启动业务 worker、不重跑 P0 或收费模型。历史完整 P1.1 HTTP、Task 并发与单 worker 方法已从当前分支删除，需通过原固定候选独立检出复现；实际结果仍只在验收记录及 [PROJECT_PROGRESS.md](../../PROJECT_PROGRESS.md) 维护。

HTTP 快照核对不进入服务 lifespan，不读取凭据或连接数据库：

```bash
$UV run --locked python -m scripts.p1.check_public_contracts
```

原 `check_foundation` 四组全流程、Task 故障/竞争和相应夹具不再常驻当前分支。需要复核旧结果时，先从 Git 查询原 InputSet，再按候选绑定独立检出，见 [历史方法复现](p0-seams.md#取回历史方法)。保留检查及其实际范围见[精简验证入口](checks.md)；本次删减不构成当前业务流程重验。
