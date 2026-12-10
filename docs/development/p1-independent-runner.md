# 独立开发 Runner 通道与启用入口

本说明对应 D04，介绍如何将便签参照项目的构建任务交给另一台 Linux 主机上的开发 Runner 执行。Git 仓库、工作区、候选版本、开发环境和预览仍保留在 Hub 宿主机，`engineering` 队列保持单并发槽位。当前安装见 [Hub 初始化说明](p1-hub.md#2-数据库初始化)；验证范围见 [D04 验证记录](../acceptance/d04.md)和[支持矩阵](../acceptance/support-matrix.md)。

## 1. 分工与状态所有权

| 参与方 | 持有 | 不持有 |
|---|---|---|
| Hub Worker | 原 BuildRun、资源准入、交接行、固定源码暂存、构建事实登记 | Runner 的进程、cgroup 和本机账本 |
| 执行器通道 `runner/v1` | 认证、当前资格、资源回执入账、受理与反查的原样留存、归档接收 | DBOS、业务结论 |
| Runner 常驻进程（UID 1000） | 出站连接、原尝试日志、构建执行、补报 | Hub 数据库凭据、部署权限 |
| Runner 资源控制器（root） | 本机 SQLite 账本、cgroup、受管 Docker 的启动和停止 | 数据库连接、网络出站 |

Hub 的命令回执、Runner 的持久受理、物理观察和构建登记是四件不同的事实。交接行存在只表示 Hub 已可靠交出，不表示 Runner 已受理。

## 2. 契约

消息类型在 [runner_channel.py](../../packages/contracts/p1/runner_channel.py)，HTTP 快照为 [runner-openapi.json](../../packages/contracts/p1/runner-openapi.json)。除两个字节流入口外，正文均为不超过 131072 字节的 JSON。

| 入口 | 请求 → 响应 | 用途 |
|---|---|---|
| `POST /runner/v1/hello` | `RunnerBinding` → `RunnerEnrollment` | 取回凭据所属宿主池及其 Runner 登记，由 Runner 与本机登记逐字段比较 |
| `POST /runner/v1/poll` | `RunnerPoll` → `RunnerPollResult` | 至多一份尚未见过的提交、现存停止请求、已关闭的原操作 |
| `POST /runner/v1/gate` | `RunnerReservationRef` → `RunnerGateResult` | 资源启动前的当前资格：授权、Task 控制修订、池代次、期限和交接状态 |
| `POST /runner/v1/receipts` | `RunnerReceiptReport` → `RunnerReceiptResult` | 按序号把本机物理回执记入 Hub 占账 |
| `POST /runner/v1/builds/gate` | `RunnerBuildRef` → `RunnerGateResult` | 构建内每个新副作用前的当前资格 |
| `POST /runner/v1/builds/acceptance` | `RunnerBuildAcceptance` → `RunnerAcceptanceResult` | 本机落盘后的持久受理，只留存一次 |
| `POST /runner/v1/builds/inspection` | `RunnerBuildInspection` → `RunnerInspectionResult` | 原尝试的反查；`registered` 表示该观察已登记为构建事实 |
| `POST /runner/v1/builds/artifacts/status` | `RunnerArtifactRef` → `RunnerArtifactStatus` | 归档是否已按摘要进入 Hub 制品库 |
| `GET /runner/v1/builds/{operation_id}/source` | 字节流 | 固定候选源码；先是规范清单，再按清单顺序给出每个文件 |
| `PUT /runner/v1/builds/{operation_id}/artifacts/{storage_id}` | 字节流 → `RunnerArtifactStatus` | 上传一份 OCI 归档；SHA-256 必须等于 `storage_id` |

两个字节流入口用 `X-CloudHelm-Executor` 和 `X-CloudHelm-Generation` 指明绑定。

Runner 使用独立的 `chru1_` 不透明 token。凭据只绑定一个宿主池；每条消息另外指明执行器和代次，三者与登记不符即拒绝。`chra1_` 的 Remote Agent 凭据在本通道认证失败，反之亦然。HTTPS 和证书验证为必需，只有 loopback 允许 HTTP 调试；不跟随重定向。拒绝响应只含固定 `code`。

| `code` | HTTP | 含义与动作 |
|---|---|---|
| `runner_authentication_failed` | 401 | 凭据无效、过期或已撤销。核对登记，期间不启动新尝试 |
| `runner_pool_scope_mismatch` | 403 | 消息指明的执行器不属于凭据的宿主池 |
| `runner_executor_stale` | 409 | 代次与当前登记不符。核对登记后重新安装 |
| `runner_tls_required` | 403 | 非 loopback 的明文请求 |
| `runner_request_invalid`、`runner_message_too_large` | 422、413 | 修正请求或配对两端版本 |
| `runner_gate_closed` | 409 | 当前资格不成立或已请求停止。未启动的副作用不得启动 |
| `runner_dispatch_not_found` | 404 | 原操作没有交给该通道 |
| `runner_dispatch_identity_conflict` | 409 | 同一身份带了不同摘要、代次或执行器 |
| `runner_inspection_scope_exceeded` | 409 | 交接已关闭或反查条数超限 |
| `runner_source_unavailable`、`runner_artifact_rejected` | 409 | 源码暂存缺失或与清单不符；归档摘要、大小或 OCI 结构不符 |
| `runner_channel_unavailable` | 503 | 暂不可用。重连后按原身份查询或补报 |

## 3. 一次构建的顺序

1. **预留与交接。** Worker 按原 Operation 在独立宿主池上预留存储归属和构建组，把候选源码按清单暂存，再写入一行交接。同一 Operation 重投读回原行，内容不同则拒绝。
2. **受理。** Runner 轮询取到提交，核对执行器、代次、宿主池和预留身份，先把提交落盘，再取源码并按 BuildRun 固定的清单摘要逐文件核对。构建定义须与 BuildRun 一致。
3. **启动。** root 控制器在本机账本受理预留，启动前经常驻进程向 Hub 取当前资格；资格不成立时写入未启动栅栏。构建内每个新副作用前再取一次构建资格。
4. **交回。** 构建结束后 Runner 停止进程组，把三份归档按摘要上传，再提交带最终观察和停止回执的反查。Worker 在 Hub 制品库重新打开三份归档，与观察中的 manifest 和 config 摘要比较，一致后才登记内容和执行事实并关闭交接。
5. **停止。** Task 取消经原控制命令写入停止请求，并把原预留置为 `releasing`。Runner 在本机写停止意图、停止进程组并回报物理回执。停止确认前占账不释放。停止请求和停止证据是两条记录。
6. **断线与重启。** Runner 重启后从本机日志找回原尝试，只反查和补报，不再次执行。Hub 暂不可达时回执、受理和反查留在本机，重连后按原身份补报。Worker 重启后由 DBOS 恢复原步骤，读回原交接继续等待。

Worker 等待期间占用 `engineering` 的唯一槽位，最长到原预留期限（受理后两小时）。超过期限仍无终态时构建保持 `unknown`，由原控制命令核对。独立 Runner 上的构建日志不回传 Hub，`read_build_result` 对这类构建返回不可用。

## 4. Hub 侧维护与启动

先按 [资源说明](p1-resources.md) 用维护角色登记独立主机的宿主池、存储 Runner 和构建 Runner，再登记通道凭据：

```bash
uv run --locked --offline --no-sync python -B -m modules.execution.runner_cli enroll \
  --credential-id runner-credential-01 --pool-id <host_resource_pool_id> \
  --token-file /run/secrets/cloudhelm-runner-token --expires-at 2027-01-01T00:00:00Z
```

token 文件为调用者所有的 `0600` 普通文件，命令不回显其内容。成功时输出 `enrolled`，失败时输出固定 `code`：`runner_token_file_not_private`、`runner_token_file_invalid`、`runner_credential_expiry_invalid`、`runner_credential_identity_invalid` 或 `runner_enrollment_conflict`。撤销或更换凭据由维护角色改写该行，worker 角色只有锁列的更新权。

通道与 Worker 使用同一个 UID、同一份工程登记和 worker 数据库角色：

```bash
CLOUDHELM_ENGINEERING_REGISTRY_FILE=/etc/cloudhelm/engineering-registry.json \
uv run --locked --offline --no-sync uvicorn modules.execution.runner_http:create_app \
  --factory --host 127.0.0.1 --port 58120 --no-access-log
```

通过现有 TLS 入口对外提供，不直接暴露 loopback 端口。Worker 进程设置 `CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID=<构建 Runner 的 executor_instance_id>` 后，新的构建交给该 Runner；未设置时保持本机构建。已有本机尝试的构建始终按原方式核对。

## 5. Runner 主机

主机需要与 Hub 宿主相同的锁定工程环境、systemd/cgroup v2、Docker、受管开发存储和离线种子，并由维护身份准备登记文件（与 `resource_host` 相同的 `HostConfiguration`）。固定的 BuildKit、Python 和 PostgreSQL 基础镜像按[工程说明 §4.3](p1-engineering.md#43-固定前端基础镜像) 的冷启动步骤导入，常驻进程不代做这一步。root 控制器以不连数据库的方式启动：

```bash
sudo .venv/bin/python -B -m services.dev-runner.resource_host serve-independent \
  --registration-file /etc/cloudhelm/runner-registrations.json
```

常驻进程以 UID 1000 运行，配置为该用户所有的 `0600` 普通文件：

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

`--once` 推进一轮；该轮启动了构建时等它结束并再上报一次。维护输出为单行 JSON，状态变化时才打印，含 `status`，通道拒绝时另有固定的 `code` 和 `action`：

| `action` | 典型 `code` | 维护动作 |
|---|---|---|
| `check_registration` | `runner_authentication_failed`、`runner_pool_scope_mismatch`、`runner_executor_stale`、`runner_enrollment_mismatch` | 核对凭据、宿主池、执行器和代次。登记一致前不受理新提交 |
| `correct_request` | `runner_request_invalid`、`runner_message_too_large` | 配对两端版本后重试，保留原操作身份 |
| `reconcile_original` | `runner_gate_closed`、`runner_dispatch_identity_conflict`、`runner_dispatch_not_found`、`runner_inspection_scope_exceeded`、`runner_source_unavailable`、`runner_artifact_rejected` | 按原操作核对本机日志和账本，不另建尝试 |
| `reconnect` | `runner_channel_unavailable`、`runner_connection_unavailable` | 恢复连接后按原身份补报 |
| `check_protocol` | `runner_tls_required`、`runner_response_invalid` | 核对端点、代理和版本 |

本机准备或执行失败时 `code` 为 `engineering_*`、`storage_*` 等本机类别，不带 `action`，按[工程说明](p1-engineering.md)处置。尚无受理记录的交接会在后续轮次重试，已有受理记录的只反查和补报。

本机日志在受管存储的 `archive/build-operations/<command_id>/`，通道留存在 `archive/runner-channel/<command_id>/`。两处都不保存 token。
