# 独立开发 Runner 通道与启用入口

首次启动独立控制器前，按[资源账本初始化与恢复](p4-runner.md)在开发宿主上为整个资源池运行一次 `initialize`。丢失账本时暂停服务并核对原占用。

本文对应 D04，说明如何把便签示例项目的构建交给另一台 Linux 主机上的开发 Runner 执行。Git 仓库、工作区、候选、开发环境和预览仍留在 Hub 宿主机，`engineering` 队列保持单并发。Hub 初始化见 [Hub 说明](p1-hub.md#2-数据库初始化)，验证范围见 [D04 记录](../acceptance/d04.md) 和 [支持矩阵](../acceptance/support-matrix.md)。

## 1. 分工与状态归属

| 参与方 | 负责 | 不负责 |
|---|---|---|
| Hub Worker | `BuildRun` 记录、资源预留、交接记录、候选源码暂存、构建结果登记 | Runner 进程、cgroup 和本地账本 |
| 通道 `runner/v1` | 认证、启动资格校验、资源上报入账、受理与状态回查、归档接收 | DBOS、业务结论 |
| Runner 常驻进程（UID 1000） | 出站轮询、本地尝试日志、跑构建、断线补报 | Hub 数据库凭据、部署权限 |
| Runner 资源控制器（root） | 本地 SQLite 账本、cgroup、专属 Docker 启停 | 数据库连接、网络出站 |

Hub 下发交接记录、Runner 本地受理、节点执行状态和最终构建登记是四件分开记录的事。

## 2. 接口定义

类型在 [runner_channel.py](../../packages/contracts/p1/runner_channel.py)，OpenAPI 在 [runner-openapi.json](../../packages/contracts/p1/runner-openapi.json)。除两个字节流接口外，JSON 正文上限 131072 字节。

| 入口 | 请求 → 响应 | 用途 |
|---|---|---|
| `POST /runner/v1/hello` | `RunnerBinding` → `RunnerEnrollment` | 拉取宿主池与 Runner 登记信息和本地核对 |
| `POST /runner/v1/poll` | `RunnerPoll` → `RunnerPollResult` | 拉最多一条新构建任务、停止请求和已关闭操作 |
| `POST /runner/v1/gate` | `RunnerReservationRef` → `RunnerGateResult` | 启动前核对权限、Task 控制版本、池版本号（generation）、截止时间和交接状态 |
| `POST /runner/v1/receipts` | `RunnerReceiptReport` → `RunnerReceiptResult` | 按序号上报本地资源状态写入 Hub 账本 |
| `POST /runner/v1/builds/gate` | `RunnerBuildRef` → `RunnerGateResult` | 构建里每次新副作用前复查资格 |
| `POST /runner/v1/builds/acceptance` | `RunnerBuildAcceptance` → `RunnerAcceptanceResult` | 任务落盘后上报受理（只记一次） |
| `POST /runner/v1/builds/inspection` | `RunnerBuildInspection` → `RunnerInspectionResult` | 上报执行回查；返回 `registered` 表示已登记最终结果 |
| `POST /runner/v1/builds/artifacts/status` | `RunnerArtifactRef` → `RunnerArtifactStatus` | 查指定摘要归档是否已在 Hub 制品库 |
| `GET /runner/v1/builds/{operation_id}/source` | 字节流 | 下载候选源码（先传文件清单，再按顺序传文件） |
| `PUT /runner/v1/builds/{operation_id}/artifacts/{storage_id}` | 字节流 → `RunnerArtifactStatus` | 上传一份 OCI 归档（SHA-256 须等于 `storage_id`） |

两个字节流接口用 `X-CloudHelm-Executor` 和 `X-CloudHelm-Generation` 头绑定身份。Runner 用独立 `chru1_` token（每个凭据绑一个宿主池，与 Remote Agent 的 `chra1_` 互不通用），强制 HTTPS 和证书校验（仅 loopback 允许 HTTP 调试），禁重定向。常见错误码：

| `code` | HTTP | 含义与处理 |
|---|---|---|
| `runner_authentication_failed` | 401 | 凭据无效、过期或已撤销；核对登记前不接新任务 |
| `runner_pool_scope_mismatch` | 403 | 执行器不属于该凭据绑定的宿主池 |
| `runner_executor_stale` | 409 | 版本号（generation）对不上；核对登记后重装 |
| `runner_tls_required` | 403 | 非 loopback 地址用了明文 HTTP |
| `runner_request_invalid`、`runner_message_too_large` | 422、413 | 修正请求或对齐两端版本 |
| `runner_gate_closed` | 409 | 资格失效或收到停止请求，未启动步骤不再执行 |
| `runner_dispatch_not_found` | 404 | 原操作未分发给该通道 |
| `runner_dispatch_identity_conflict` | 409 | 同一操作 ID 带了不同摘要、版本号或执行器 |
| `runner_inspection_scope_exceeded` | 409 | 交接已关或回查条数超限 |
| `runner_source_unavailable`、`runner_artifact_rejected` | 409 | 源码缺失/清单不符，或归档校验失败 |
| `runner_channel_unavailable` | 503 | 通道暂不可用，连上后按原操作 ID 补报 |

## 3. 构建执行顺序

1. **预留与交接**：Worker 在独立池预留存储和构建资源组，暂存候选源码并写交接记录（同操作 ID 重发读回原记录，摘要不同拒绝）。
2. **受理**：Runner 拉取任务、核对身份和预留 ID，先落盘再拉源码并逐文件校清单摘要。
3. **启动**：root 控制器在本地账本受理预留，拉容器前常驻进程向 Hub 查资格（失效则本地写未启动作废标记）；构建内每次新副作用前复查。
4. **交回**：构建完停进程组，按摘要上传三份归档并交最终回查；Worker 在 Hub 重新核验三份归档后登记结果并关交接。
5. **停止**：取消 Task 时写停止请求并将预留标 `releasing`，Runner 停进程组并上报，确认停稳前不释放配额。
6. **断线与重启**：Runner 重启从本地日志恢复，只回查补报不重跑；断网时结果攒在本地连上补报；Worker 重启由 DBOS 读回交接继续等。

Worker 等待期间占 `engineering` 单槽（最长到受理后 2 小时预留截止），超时仍无结果保持 `unknown`。独立 Runner 构建日志不回传 Hub，`read_build_result` 返回日志不可用。

## 4. Hub 侧维护与启动

先按[资源说明](p1-resources.md)登记独立宿主池和两个 Runner，再登记通道凭据（token 文件须为调用者所有的 `0600` 普通文件）：

```bash
uv run --locked --offline --no-sync python -B -m modules.execution.runner_cli enroll \
  --credential-id runner-credential-01 --pool-id <host_resource_pool_id> \
  --token-file /run/secrets/cloudhelm-runner-token --expires-at 2027-01-01T00:00:00Z
```

通道服务与 Worker 共用 UID、工程登记文件和 `worker` 角色（对外套 TLS 反代）：

```bash
CLOUDHELM_ENGINEERING_REGISTRY_FILE=/etc/cloudhelm/engineering-registry.json \
uv run --locked --offline --no-sync uvicorn modules.execution.runner_http:create_app \
  --factory --host 127.0.0.1 --port 58120 --no-access-log
```

给 Worker 配 `CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID=<构建 Runner 的 executor_instance_id>` 后，新构建自动路由到该节点；未设时留在 Hub 本机构建。

## 5. Runner 主机

独立主机准备同版 Python 环境、systemd/cgroup v2、Docker、专用存储和离线种子，并按[工程说明 §4.3](p1-engineering.md#43-前端基础镜像离线种子)提前导入基础镜像。root 控制器以不连 Hub 数据库的模式运行：

```bash
sudo .venv/bin/python -B -m services.dev-runner.resource_host serve-independent \
  --registration-file /etc/cloudhelm/runner-registrations.json
```

UID 1000 跑常驻进程（配置须为 `0600` 普通文件）：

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

加 `--once` 只轮询一轮。日志为单行 JSON，通道拒绝时带 `code` 和处理建议 `action`（`check_registration` 核对登记、`correct_request` 对齐版本、`reconcile_original` 按原操作核对本地日志、`reconnect` 恢复网络补报、`check_protocol` 检查地址和 TLS）。本机错误（`engineering_*`/`storage_*`）按[工程说明](p1-engineering.md)排查。构建日志和通道记录分别存在专用存储的 `archive/build-operations/<command_id>/` 和 `archive/runner-channel/<command_id>/`（均不存 token）。
