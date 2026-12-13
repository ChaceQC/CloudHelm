# 独立开发 Runner 通道与启用入口

本说明对应 D04，介绍如何将便签参照项目的构建任务交给另一台 Linux 主机上的开发 Runner 执行。Git 仓库、工作区、候选版本、开发环境和预览仍保留在 Hub 宿主机，`engineering` 队列保持单并发槽位。当前安装见 [Hub 初始化说明](p1-hub.md#2-数据库初始化)；验证范围见 [D04 验证记录](../acceptance/d04.md)和[支持矩阵](../acceptance/support-matrix.md)。

## 1. 分工与状态所有权

| 参与方 | 持有 | 不持有 |
|---|---|---|
| Hub Worker | `BuildRun` 记录、资源配额校验、交接记录、候选源码暂存、构建结果登记 | Runner 的进程、cgroup 和本机账本 |
| 执行器通道 `runner/v1` | 身份认证、执行资格校验、资源回执入账、受理与状态回查记录、归档接收 | DBOS、业务结论 |
| Runner 常驻进程（UID 1000） | 出站连接、本地尝试日志、构建执行、断线补报 | Hub 数据库凭据、部署权限 |
| Runner 资源控制器（root） | 本机 SQLite 账本、cgroup、专用 Docker 启停 | 数据库连接、网络出站 |

Hub 的请求回执、Runner 的本地落盘受理、节点物理执行状态与最终构建登记是四件独立的事实。Hub 写入交接记录仅表示任务已可靠下发，不表示 Runner 已经受理。

## 2. 契约

消息类型定义在 [runner_channel.py](../../packages/contracts/p1/runner_channel.py)，OpenAPI 接口定义见 [runner-openapi.json](../../packages/contracts/p1/runner-openapi.json)。除两个字节流入口外，其余接口正文均为不超过 131072 字节的 JSON。

| 入口 | 请求 → 响应 | 用途 |
|---|---|---|
| `POST /runner/v1/hello` | `RunnerBinding` → `RunnerEnrollment` | 拉取凭据所属宿主池及 Runner 登记信息，由 Runner 与本地配置逐项核对 |
| `POST /runner/v1/poll` | `RunnerPoll` → `RunnerPollResult` | 拉取至多一条新构建任务、现存停止请求及已关闭的原操作 |
| `POST /runner/v1/gate` | `RunnerReservationRef` → `RunnerGateResult` | 资源启动前校验当前执行资格：授权、Task 控制修订、池版本号（generation）、截止时间和交接状态 |
| `POST /runner/v1/receipts` | `RunnerReceiptReport` → `RunnerReceiptResult` | 按序号将本机物理回执记入 Hub 配额账本 |
| `POST /runner/v1/builds/gate` | `RunnerBuildRef` → `RunnerGateResult` | 构建内每次产生新副作用前校验当前执行资格 |
| `POST /runner/v1/builds/acceptance` | `RunnerBuildAcceptance` → `RunnerAcceptanceResult` | 任务在本地落盘后上报受理确认，仅记录一次 |
| `POST /runner/v1/builds/inspection` | `RunnerBuildInspection` → `RunnerInspectionResult` | 上报原任务的执行状态回查；返回 `registered` 表示已登记为最终构建结果 |
| `POST /runner/v1/builds/artifacts/status` | `RunnerArtifactRef` → `RunnerArtifactStatus` | 查询对应摘要的归档是否已存入 Hub 制品库 |
| `GET /runner/v1/builds/{operation_id}/source` | 字节流 | 下载候选源码：先传输规范文件清单，再按清单顺序传输各个文件 |
| `PUT /runner/v1/builds/{operation_id}/artifacts/{storage_id}` | 字节流 → `RunnerArtifactStatus` | 上传一份 OCI 归档；文件 SHA-256 必须等于 `storage_id` |

两个字节流入口通过请求头 `X-CloudHelm-Executor` 和 `X-CloudHelm-Generation` 标明绑定关系。

Runner 使用独立的 `chru1_` 不透明 token，每个凭据只绑定一个宿主池；每条消息须附带执行器 ID 和版本号（generation），三者与登记不符即拒绝。`chra1_` 前缀的 Remote Agent 凭据在本通道会被拒绝，反之亦然。通道强制启用 HTTPS 和证书校验（仅 loopback 允许 HTTP 调试），且不跟随重定向。拒绝响应只返回标准错误码 `code`。

| `code` | HTTP | 含义与处理动作 |
|---|---|---|
| `runner_authentication_failed` | 401 | 凭据无效、过期或已撤销。核对登记信息，期间不启动新尝试 |
| `runner_pool_scope_mismatch` | 403 | 消息中的执行器不属于当前凭据绑定的宿主池 |
| `runner_executor_stale` | 409 | 版本号（generation）与当前登记不符。核对登记后重新安装 |
| `runner_tls_required` | 403 | 非 loopback 地址使用了明文 HTTP 请求 |
| `runner_request_invalid`、`runner_message_too_large` | 422、413 | 修正请求内容，或核对两端软件版本是否匹配 |
| `runner_gate_closed` | 409 | 当前执行资格已失效或收到停止请求。尚未启动的副作用不得继续 |
| `runner_dispatch_not_found` | 404 | 原操作并未分发给该通道 |
| `runner_dispatch_identity_conflict` | 409 | 同一操作 ID 附带了不同的摘要、版本号（generation）或执行器 |
| `runner_inspection_scope_exceeded` | 409 | 交接已关闭或回查记录条数超限 |
| `runner_source_unavailable`、`runner_artifact_rejected` | 409 | 源码暂存缺失或与清单不符；归档摘要、大小或 OCI 结构校验失败 |
| `runner_channel_unavailable` | 503 | 通道暂不可用。恢复连接后按原操作 ID 查询或补报 |

## 3. 一次构建的顺序

1. **预留与交接。** Worker 按原操作 ID 在独立宿主池上预留存储归属与构建资源组，按清单暂存候选源码，然后写入一条交接记录。同一操作 ID 重投会读回原记录，摘要或内容不同则拒绝。
2. **受理。** Runner 轮询拉取任务，核对执行器 ID、版本号（generation）、宿主池和预留 ID，先将任务落盘，再拉取源码并按 `BuildRun` 锁定的清单摘要逐文件校验。构建定义必须与 `BuildRun` 一致。
3. **启动。** root 控制器先在本地账本受理预留，启动容器前由常驻进程向 Hub 校验执行资格；若资格失效则在本地写入未启动标记以阻止后续执行。构建内每次执行新的副作用前都会再次校验构建资格。
4. **交回。** 构建完成后，Runner 停止进程组，按摘要上传三份归档文件，再提交包含最终状态和停止回执的回查记录。Worker 在 Hub 制品库重新打开三份归档，核对其 manifest 与 config 摘要和回查结果一致后，登记制品内容和执行结果并关闭交接。
5. **停止。** 取消 Task 时，原控制命令会写入停止请求，并将原预留状态改为 `releasing`。Runner 在本地记录停止意图、终止进程组并上报物理回执。确认进程已停止前不释放配额占用。停止请求与停止回执分别保存为两条独立记录。
6. **断线与重启。** Runner 重启后会从本地日志恢复原尝试记录，只执行状态回查与补报，不会重新跑一遍构建。Hub 暂不可达时，回执、受理和回查结果会留在本地，重连后按原操作 ID 补报。Worker 重启后由 DBOS 恢复原步骤，读回原交接记录继续等待。

Worker 等待期间会占用 `engineering` 队列的唯一并发槽位，最长持续到原预留截止时间（受理后两小时）。超时仍无终态时，构建保持 `unknown` 状态，需通过原控制命令核对。独立 Runner 的构建日志不回传 Hub，`read_build_result` 对这类构建会返回日志不可用。

## 4. Hub 侧维护与启动

先按 [资源说明](p1-resources.md) 使用维护角色登记独立主机的宿主池、存储 Runner 和构建 Runner，再登记通道凭据：

```bash
uv run --locked --offline --no-sync python -B -m modules.execution.runner_cli enroll \
  --credential-id runner-credential-01 --pool-id <host_resource_pool_id> \
  --token-file /run/secrets/cloudhelm-runner-token --expires-at 2027-01-01T00:00:00Z
```

token 文件必须是调用者所有的 `0600` 普通文件，命令不会打印其内容。成功时输出 `enrolled`，失败时返回标准错误码：`runner_token_file_not_private`、`runner_token_file_invalid`、`runner_credential_expiry_invalid`、`runner_credential_identity_invalid` 或 `runner_enrollment_conflict`。撤销或轮换凭据由维护角色更新该表行，`worker` 角色仅拥有锁列的更新权限。

通道服务与 Worker 共用同一个 UID、同一份工程登记文件和 `worker` 数据库角色：

```bash
CLOUDHELM_ENGINEERING_REGISTRY_FILE=/etc/cloudhelm/engineering-registry.json \
uv run --locked --offline --no-sync uvicorn modules.execution.runner_http:create_app \
  --factory --host 127.0.0.1 --port 58120 --no-access-log
```

对外暴露须经过现有 TLS 反向代理，不要直接开放 loopback 端口。给 Worker 进程设置 `CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID=<构建 Runner 的 executor_instance_id>` 后，新构建将路由到该独立 Runner；未设置时继续在 Hub 本机构建。已在本机执行过的历史构建仍按原方式核对。

## 5. Runner 主机

独立主机需要与 Hub 宿主机相同的锁定工程环境、systemd/cgroup v2、Docker、专用开发存储和离线种子，并由维护者准备与 `resource_host` 相同结构的 `HostConfiguration` 登记文件。BuildKit、Python 和 PostgreSQL 基础镜像须按 [工程说明 §4.3](p1-engineering.md#43-固定前端基础镜像) 的冷启动步骤提前导入，常驻进程不代做导入。root 控制器以不连接 Hub 数据库的模式启动：

```bash
sudo .venv/bin/python -B -m services.dev-runner.resource_host serve-independent \
  --registration-file /etc/cloudhelm/runner-registrations.json
```

常驻进程以 UID 1000 运行，配置文件须为该用户所有的 `0600` 普通文件：

```json
{
  "hub_url": "https://hub.example.invalid",
  "token_file": "/etc/cloudhelm/runner-token",
  "ca_file": "/etc/cloudhelm/hub-ca.pem",
  "registration_file": "/etc/cloudhelm/runner-registrations.json",
  "poll_seconds": 5
}
```

```bash
.venv/bin/python -B -m services.dev-runner.runner_agent --config /etc/cloudhelm/runner-agent.json
```

附加 `--once` 参数只执行一轮轮询；如果本轮启动了构建，会等构建结束并完成一次上报后再退出。运行日志为单行 JSON，仅在状态变化时输出，包含 `status` 字段；通道拒绝时会附带标准 `code` 和建议的维护动作 `action`：

| `action` | 典型 `code` | 维护动作 |
|---|---|---|
| `check_registration` | `runner_authentication_failed`、`runner_pool_scope_mismatch`、`runner_executor_stale`、`runner_enrollment_mismatch` | 核对凭据、宿主池、执行器 ID 和版本号（generation）。登记信息一致前不再受理新任务 |
| `correct_request` | `runner_request_invalid`、`runner_message_too_large` | 对齐两端版本后重试，保持原操作 ID 不变 |
| `reconcile_original` | `runner_gate_closed`、`runner_dispatch_identity_conflict`、`runner_dispatch_not_found`、`runner_inspection_scope_exceeded`、`runner_source_unavailable`、`runner_artifact_rejected` | 按原操作 ID 核对本机日志和账本，不新建构建尝试 |
| `reconnect` | `runner_channel_unavailable`、`runner_connection_unavailable` | 恢复网络后按原操作 ID 补报 |
| `check_protocol` | `runner_tls_required`、`runner_response_invalid` | 检查通道地址、TLS 代理与软件版本 |

本机环境准备或构建执行失败时，`code` 为 `engineering_*`、`storage_*` 等本地错误类别，不含 `action`，按 [工程说明](p1-engineering.md) 排查。尚未落盘受理的交接任务会在后续轮次重试；已落盘受理的只做回查和补报。

本机构建日志保存在专用存储的 `archive/build-operations/<command_id>/`，通道交互记录保存在 `archive/runner-channel/<command_id>/`，两处目录均不保存 token。
