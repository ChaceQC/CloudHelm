# 独立开发 Runner 通道与跨机节点构建

本手册说明如何将通用容器构建、候选验收与发布前验证委托给另一台 Linux 主机上的独立开发 Runner。托管 Git 裸仓库、工作区、候选快照、开发环境与预览仍留在 Hub 宿主机。首次启动独立控制器前，请先按[Runner 资源账本手册](runner-ledger.md)在目标宿主初始化本地账本。Hub 初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)，验证范围见[支持矩阵](../acceptance/support-matrix.md)。

通道路由前缀 `/runner/v1`，通道协议版本 `runner-channel-r3`（契约见 [runner_channel.py](../../packages/contracts/nodes/runner_channel.py)，OpenAPI 见 [runner.json](../../packages/contracts/openapi/runner.json)），资源生命周期协议使用 `resources-r2`。

## 1. 分工与职责边界

| 参与方 | 负责事项 | 不负责事项 |
| --- | --- | --- |
| Hub Worker | `BuildRun` 记录、资源预留、交接派发、候选源码暂存、构建与检查结果登记 | Runner 进程、宿主机 cgroup 与本地账本 |
| 通道 `/runner/v1` | 身份认证、启动前资格复核、资源上报、源码下载、验收步骤派发与归档上传 | DBOS 调度、业务审批结论 |
| Runner 常驻进程（独立非 root 账号） | 出站轮询、本地日志、通用容器构建、OCI 归档校验、候选验收/发布验证与断线补报 | Hub 数据库凭据、部署审批权限 |
| Runner 资源控制器（root） | 本地 SQLite 账本、systemd/cgroup 限额、开发存储盘与专属 Docker 启停 | 数据库连接、网络出站 |

## 2. 接口清单与认证

除源码下载与归档上传两个字节流接口外，其余 JSON 接口正文上限 128 KiB（131,072 字节）：

| 入口 | 请求 → 响应 | 用途 |
| --- | --- | --- |
| `POST /runner/v1/hello` | `RunnerBinding` → `RunnerEnrollment` | 拉取宿主池与 Runner 登记信息并核对本机账本 |
| `POST /runner/v1/poll` | `RunnerPoll` → `RunnerPollResult` | 拉取最多一条待构建任务、停止请求与已关闭操作列表 |
| `POST /runner/v1/gate` | `RunnerReservationRef` → `RunnerGateResult` | 启动前核对权限、Task 控制版本、`resource_generation`、截止时间与交接状态 |
| `POST /runner/v1/receipts` | `RunnerReceiptReport` → `RunnerReceiptResult` | 按序号上报本地资源状态写入 Hub 账本 |
| `POST /runner/v1/checks/poll` | `RunnerBinding` → `NodeCheckPoll` | 领取本机预留对应的验收或发布验证步骤 |
| `POST /runner/v1/checks/gate` | `RunnerReservationRef` → `RunnerGateResult` | 执行检查前复核权限、资源与队首候选/合入记录 |
| `POST /runner/v1/checks/report` | `NodeCheckReport` → `RunnerAcceptanceResult` | 上报检查结果（重复上报须与已存内容一致） |
| `POST /runner/v1/builds/gate` | `RunnerBuildRef` → `RunnerGateResult` | 构建过程中每次新副作用前复核资格 |
| `POST /runner/v1/builds/acceptance` | `RunnerBuildAcceptance` → `RunnerAcceptanceResult` | 任务落盘后上报受理（单次写入） |
| `POST /runner/v1/builds/inspection` | `RunnerBuildInspection` → `RunnerInspectionResult` | 上报构建回查状态；返回 `registered` 表示已登记终态 |
| `POST /runner/v1/builds/artifacts/status` | `RunnerArtifactRef` → `RunnerArtifactStatus` | 查询指定摘要归档是否已存于 Hub 制品库 |
| `GET /runner/v1/builds/{operation_id}/source` | 字节流 | 下载候选源码（先传清单头，再顺序传输文件） |
| `PUT /runner/v1/builds/{operation_id}/artifacts/{storage_id}` | 字节流 → `RunnerArtifactStatus` | 上传校验通过的 OCI 归档（SHA-256 须匹配 `storage_id`） |

字节流接口通过 `X-CloudHelm-Executor` 与 `X-CloudHelm-Generation` 绑定执行器身份。通道使用独立 `chru1_` 令牌（绑定单一宿主池，与 Remote Agent 的 `chra1_` 隔离），强制 HTTPS 与证书校验（仅本机回环允许 HTTP 调试），禁止重定向。常见错误码：`runner_authentication_failed`（401）、`runner_pool_scope_mismatch`（403）、`runner_executor_stale`（409）、`runner_gate_closed`（409）、`runner_dispatch_identity_conflict`（409）、`runner_source_unavailable`/`runner_artifact_rejected`（409）、`runner_channel_unavailable`（503）。

## 3. 执行顺序、节点归档与验收

1. **预留与派发**：Hub Worker 在独立宿主池原子预留存储与构建资源组（`resources-r2`），暂存候选源码并写入交接记录。
2. **受理与拉源码**：Runner 拉取任务、核对身份与预留编号，先写本地账本再下载候选源码并逐文件校验摘要。
3. **启动与构建**：root 控制器受理本地预留，常驻进程启动前经 `/builds/gate` 复核资格后执行 `build-definition-r6` 通用多服务容器构建；取消任务时 Hub 下发停止请求并将预留标 `releasing`，确认进程组退出前不释放配额。
4. **制品存放与交接**：
   - 设为 `artifact_destination="node"`（同机目标节点构建）时，OCI 归档保留在节点登记的 `archive_store_id` 只读交接目录，Remote Agent 直接同机读取（见[Remote Agent 说明](remote-agent.md#22-同机只读归档交接)），避免跨网回传大镜像。
   - 设为 `artifact_destination="hub"` 时，Runner 上传全部 OCI 归档至 Hub `ArtifactStore`，Hub 重新校验后登记构建结果。
5. **验收与发布前验证**：节点按 `cloudhelm.project.json` 声明执行 `commands`/`http_checks` 候选验收或发布前验证，记录保存在 Hub `runner_check_steps` 与节点 `archive/runner-checks/<run_id>/`，断线重连后先查原步骤再补报。

## 4. Hub 侧维护与绑定

1. 按[共享资源说明](resources.md)登记独立宿主池和 Runner，再签发通道凭据（令牌文件须为 `0600` 普通文件）：

```bash
uv run --locked --offline --no-sync python -B -m modules.execution.runner_cli enroll \
  --credential-id runner-credential-01 \
  --pool-id <host_resource_pool_id> \
  --token-file /run/secrets/cloudhelm-runner-token \
  --expires-at 2027-01-01T00:00:00Z
```

2. 启动 Hub 侧 `/runner/v1` 通道（与 Worker 共用 UID、工程登记文件与 `worker` 角色，对外套 TLS 反代；`scripts/cloudhelm.sh --profile L3 up` 会自动拉起）：

```bash
CLOUDHELM_ENGINEERING_REGISTRY_FILE=/etc/cloudhelm/engineering-registry.json \
uv run --locked --offline --no-sync uvicorn modules.execution.runner_http:create_app \
  --factory --host 127.0.0.1 --port 58120 --no-access-log
```

3. 为项目和目标安装绑定同宿主、同平台的构建 Runner 与归档库：

```bash
uv run --locked python -m modules.delivery.remote_cli list-targets --project-id <project_id>
uv run --locked python -m modules.delivery.remote_cli bind-build \
  --project-id <project_id> --target-id <target_id> \
  --installation-id <installation_id> \
  --runner-id <runner_id> --archive-store-id <archive_store_id>
```

目标安装、构建 Runner 与归档库必须位于同一物理宿主；同一项目在同一安装和平台下只能绑定一台构建 Runner。

## 5. Runner 主机部署与工具核对

### 控制器、常驻进程与 AppArmor

在独立 Runner 主机上，以 root 启动不连 Hub 数据库的控制器，再以独立非 root 账号启动轮询常驻进程（两者共用同一 `CLOUDHELM_RUNTIME_UID` / `CLOUDHELM_RUNTIME_GID`；若 UID 不是 BuildKit 默认的 1000，请安装 `setfacl`）：

```bash
# root 控制器
sudo .venv/bin/python -B -m services.dev-runner.resource_host serve-independent \
  --registration-file /etc/cloudhelm/runner-registrations.json

# 非 root 常驻进程（加 --once 仅轮询一轮）
.venv/bin/python -B -m services.dev-runner.runner_agent \
  --config /etc/cloudhelm/runner-agent.json
```

`runner-agent.json` 配置示例（权限 `0600`）：

```json
{
  "hub_url": "https://hub.example.invalid",
  "token_file": "/etc/cloudhelm/runner-token",
  "ca_file": "/etc/cloudhelm/hub-ca.pem",
  "registration_file": "/etc/cloudhelm/runner-registrations.json",
  "poll_seconds": 5
}
```

- 若宿主机 Docker 版本与配套构建引擎不同，可通过 `CLOUDHELM_ENGINE_BIN_DIR` 指定 root 管理的专用二进制目录（含 `docker`、`dockerd`、`containerd`、`containerd-shim-runc-v2`、`runc`、`docker-proxy`）。
- 若宿主机内核 `docker-default` 阻止 rootlesskit 在断网 BuildKit 容器内创建用户命名空间，管理员可加载仓库内经审核的 [infra/runtime/buildkit.apparmor](../../infra/runtime/buildkit.apparmor)（配置名 `cloudhelm-buildkit`），并在 Runner 环境中设置 `CLOUDHELM_BUILDKIT_APPARMOR_PROFILE=cloudhelm-buildkit`。

### 节点工具检查与安装

在 WSL 仓库根目录运行 [`scripts.stack.node_tools`](../../scripts/stack/node_tools.py) 检查目标机的工具与 Python 锁定依赖（公开依赖只在目标机下载缓存，不从 Hub 传输；目标目录默认要求超过 `18` GiB 可用空间）。脚本默认面向无头目标机，只检查 `setfacl`、`apparmor_parser`、`runtime/bin/python3.12` 与 `bin/` 下的专用容器引擎二进制，不再要求安装浏览器或 Playwright；只有需要目标机浏览器验收时才附加 `--with-browser`。

命令行参数优先于对应的 `CLOUDHELM_NODE_*` 环境变量：

| 参数 | 对应环境变量 | 说明 |
| --- | --- | --- |
| `--target` | `CLOUDHELM_NODE_SSH_TARGET` | 必填，目标节点 SSH 地址（如 `root@10.8.0.4`） |
| `--identity-file` | `CLOUDHELM_NODE_SSH_IDENTITY_FILE` | 必填，控制端 SSH 私钥路径 |
| `--port` | `CLOUDHELM_NODE_SSH_PORT` | SSH 端口，默认 `22` |
| `--tools-dir` | `CLOUDHELM_NODE_TOOLS_DIR` | 必填，目标机工具目录（Linux 原生绝对路径，禁止 `/mnt/`） |
| `--ssh-client` | `CLOUDHELM_NODE_SSH_CLIENT` | SSH 客户端类型：`auto`/`ssh`（默认）或 `windows` |
| `--min-free-gib` | `CLOUDHELM_NODE_MIN_FREE_GIB` | 目标机最小剩余磁盘空间（GiB），默认 `18` |
| `--known-hosts-file` | `CLOUDHELM_NODE_KNOWN_HOSTS_FILE` | 可选，指定 SSH `known_hosts` 文件路径 |
| `--strict-host-key` | `CLOUDHELM_NODE_STRICT_HOST_KEY` | 主机密钥校验策略：`yes`（默认）或 `accept-new` |
| `--check-recovery` | `CLOUDHELM_NODE_CHECK_RECOVERY` | 同时检查控制端与目标机上的 `age` 与 `age-keygen`（环境变量设 `1` 开启） |
| `--prepare-python` | — | 导出仓库锁定依赖哈希，并用目标机 `uv` 安装到 `runtime/` 与 `deps/` |
| `--with-browser` | — | 额外检查 `microsoft-edge`，并在配合 `--prepare-python` 时安装 `playwright==1.59.0` |

常用检查与安装命令：

```bash
# 仅检查无头目标节点环境（也可用同名 CLOUDHELM_NODE_* 环境变量提供参数）
uv run --locked --offline --no-sync python -X utf8 -B -m scripts.stack.node_tools \
  --target root@10.8.0.4 \
  --identity-file ~/.ssh/id_ed25519 \
  --port 22 \
  --tools-dir /opt/cloudhelm-runner

# 目标机缺少锁定 Python 3.12 环境时，导出仓库锁哈希并在节点安装（需浏览器验收时再加 --with-browser）
uv run --locked --offline --no-sync python -X utf8 -B -m scripts.stack.node_tools \
  --target root@10.8.0.4 \
  --identity-file ~/.ssh/id_ed25519 \
  --tools-dir /opt/cloudhelm-runner \
  --prepare-python
```

### 使用 `connect-runner` 接入同机构建节点

目标节点完成 Remote Agent SSH 引导安装（且运行栈已按 `L3` 档位启动）后，可用 [`scripts/cloudhelm.sh`](../../scripts/cloudhelm.sh) 的 `connect-runner` 子命令（底层调用 [`scripts/stack/node_connect.py`](../../scripts/stack/node_connect.py)）一键完成目标机构建盘初始化、BuildKit 预热、systemd 服务安装（`cloudhelm-<runner_name>-host.service` 与 `cloudhelm-<runner_name>-runner.service`）、同机 Remote Agent 只读归档目录挂载及 Hub 构建绑定：

```bash
bash scripts/cloudhelm.sh --profile L3 connect-runner \
  --project-id <project_id> \
  --target-id <target_id> \
  --identity-file ~/.ssh/id_ed25519 \
  --tools-dir /opt/cloudhelm-runner \
  --state-root /var/lib/cloudhelm-runner/builder-01 \
  --runtime-uid 2001 \
  --runtime-gid 2001 \
  --storage-gib 12 \
  --runner-name builder-01 \
  --hub-url https://10.8.0.88:19443
```

参数说明：

| 参数 | 是否必填 | 说明与默认值 |
| --- | --- | --- |
| `--project-id` / `--target-id` | 必填 | Hub 中已登记的项目 ID 与目标节点 ID |
| `--identity-file` | 必填 | 目标机 `root` 管理员 SSH 私钥文件路径 |
| `--tools-dir` | 必填 | 目标机 Runner 工具目录（Linux 原生绝对路径） |
| `--state-root` | 可选 | 目标机状态根目录，默认 `/var/lib/cloudhelm-runner/<runner_name>` |
| `--runtime-uid` / `--runtime-gid` | 可选 | Runner 运行账号 UID/GID（`1000..65534`）；未指定 UID 时自动在目标机探测空闲 ID，未指定 GID 时默认与 UID 一致 |
| `--storage-gib` | 可选 | 目标机构建盘容量（`4..16` GiB），默认 `9` |
| `--runner-name` | 可选 | Runner 实例名（小写字母开头，含小写字母、数字和连字符，2～32 位），默认自动生成 `runner-<12位十六进制>` |
| `--hub-url` | 可选 | 目标机直连 Hub Runner 通道的 HTTPS 地址（仅协议、主机和端口）；省略时复用桌面端已连通的 SSH 反向隧道 |
| `--user-id` | 可选 | 执行节点绑定的管理用户 ID（须具备 `project.manage` 权限），默认使用当前实例演示用户 |
| `--with-browser` | 可选 | 开启后要求检查目标机 `microsoft-edge`；默认关闭，无头目标机无需传入 |

Runner 日志为单行 JSON，通道拒绝时附带 `code` 与 `action`（`check_registration` / `correct_request` / `reconcile_original` / `reconnect` / `check_protocol`）。构建记录与通道状态分别保存在工作盘 `archive/build-operations/<command_id>/` 与 `archive/runner-channel/<command_id>/`（不存令牌）。独立 Runner 绑定与归档交接的定向检查命令见[日常检查与测试命令](checks.md)。
