# 独立开发 Runner 通道与启用入口

首次启动独立控制器前，按[资源账本初始化与恢复](p4-runner.md)在开发宿主上为整个资源池运行一次 `initialize`。丢失账本时暂停服务并核对原占用。

本文说明如何把便签、Node 双服务或观星手册的构建交给另一台 Linux 主机上的开发 Runner。Git 仓库、工作区、候选、开发环境和预览仍留在 Hub 宿主机，`engineering` 队列保持单并发。Hub 初始化见 [Hub 说明](p1-hub.md#2-数据库初始化)，验证范围见[支持矩阵](../acceptance/support-matrix.md)。

通道路径仍为 `/runner/v1`，消息版本为 `p1-runner-channel-r3`。同版分发包含 [Edge 执行程序](../../modules/integration/site_edge.py)、[独立站点断言](../../scripts/static_site/check.py)和[Node 断言](../../scripts/node_pair/check.py)。单站点只需准备 BuildKit、Node 和 Nginx 三个构建依赖，产出一份站点归档。节点准备方式和检查结果见[第三批记录](../acceptance/static-site-release.md)。

## 1. 分工与状态归属

| 参与方 | 负责 | 不负责 |
|---|---|---|
| Hub Worker | `BuildRun` 记录、资源预留、交接记录、候选源码暂存、构建结果登记 | Runner 进程、cgroup 和本地账本 |
| 通道 `runner/v1` | 认证、启动检查、资源上报、传送候选源码、派发验收步骤、接收运行结果 | DBOS、业务结论 |
| Runner 常驻进程（独立非 root 账号） | 出站轮询、本地日志、构建、核对归档、运行候选验收和发布前验证、断线补报 | Hub 数据库凭据、部署权限 |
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
| `POST /runner/v1/checks/poll` | `RunnerBinding` → `NodeCheckPoll` | 领取本机预留对应的一步检查 |
| `POST /runner/v1/checks/gate` | `RunnerReservationRef` → `RunnerGateResult` | 复查当前权限、资源、队首候选或已合入报告 |
| `POST /runner/v1/checks/report` | `NodeCheckReport` → `RunnerAcceptanceResult` | 交回本步结果，重复上报必须与已保存内容相同 |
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
4. **交回**　Runner 核对服务清单中每个归档和加载结果，停止进程组，向 Worker 上报归档长度、摘要、镜像身份和停止记录。默认在原节点保留镜像。配置为 `hub` 时，Worker 重新读取全部回传归档后登记结果。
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

桌面 L3 按[目标机登记](demo-workflow.md#让目标机自行构建)接入。已有 Runner 的宿主由维护者查询登记，再为项目和目标安装选择同平台的 Runner。下面的参数换成实际登记值。

```bash
uv run --locked python -m modules.delivery.remote_cli list-targets --project-id handbook
uv run --locked python -m modules.delivery.remote_cli bind-build \
  --project-id handbook --target-id site --installation-id inst-site \
  --runner-id builder-site --archive-store-id archive-site
```

目标安装、Runner 和归档库必须在同一物理宿主。一个项目在同一安装和平台上只能绑定一台构建 Runner。需要在节点构建时，缺少绑定或匹配多个节点都会停止派发。换机前先核对旧操作和归档位置，已有 Release 仍指向原归档库。

L3 的 Runner 资源控制器与轮询进程分别由 `cloudhelm-l3-<编号>-host.service`、`cloudhelm-l3-<编号>-runner.service` 托管。轮询凭据有效期为 90 天。控制器重启时核对原盘，挂载丢失时按原登记尝试重新挂载。若旧操作尚未结束，先核对账本和进程。构建盘保留期间继续计入磁盘配额。

节点归档需要登记 `--archive-store-id`。Release 用 `node_runner_id` 和 `archive_store_id` 记录写入方与存放位置。Remote Agent 只读访问[交接目录](p1-remote-agent.md#23-在同一台机器上读取-runner-归档)。使用 Hub 保存归档时省略该参数，并确保未要求目标机归档。

候选验收在原节点启动临时实例。观星手册只执行 `site`，[Node 双服务](../../examples/node-pair/README.md)执行 `node-pair`，便签依次执行 `baseline`、`seed`、`verify-persisted`、`not-ready`。Hub 按独立验收目录核对检查项和摘要。发布前验证另申请一组资源，依次核对归档、运行配置、服务镜像及健康观察窗口。便签在启动服务前还需执行数据库迁移和后置检查。两轮都要等到进程停止和临时盘回收确认。原构建盘保留，仍占用磁盘配额。

Hub 在 `runner_check_steps` 保存每步请求与结果，Runner 在 `archive/runner-checks/<run_id>/` 保存初始请求和结束记录。遇到断线，先查原步骤，再补报。Worker 中断后只清理原实例、核对已有结果。发布验证缺少完整证据时保留 `unknown`。开发环境应配对使用同版组件并从空库初始化。

## 5. Runner 主机

独立主机准备同版 Python 环境、systemd/cgroup v2、Docker、专用存储和离线种子，并按[工程说明 §4.3](p1-engineering.md#43-前端基础镜像离线种子)提前导入基础镜像。root 控制器以不连 Hub 数据库的模式运行：

```bash
sudo .venv/bin/python -B -m services.dev-runner.resource_host serve-independent \
  --registration-file /etc/cloudhelm/runner-registrations.json
```

为常驻进程准备独立账号，配置文件用该账号拥有的 `0600` 普通文件。控制器和常驻进程要使用相同的 `CLOUDHELM_RUNTIME_UID` 和 `CLOUDHELM_RUNTIME_GID`。若账号 UID 与 BuildKit 的 1000 不同，安装 `setfacl`，在工作盘内为容器准备只读输入副本。验收用的 PostgreSQL 按运行账号读写私有数据。

默认从 `/usr/bin` 启动构建引擎。宿主 Docker 版本不同时，可给控制器与常驻进程设置 `CLOUDHELM_ENGINE_BIN_DIR`，指向 root 管理的专用目录，提供配套的 Docker 客户端、dockerd、containerd、containerd-shim-runc-v2、runc 和 docker-proxy。独立节点需要同版的验收脚本、检查目录和公开构建依赖。涉及页面检查时还要安装 Microsoft Edge 与 Python Playwright。

### P4 演练的节点工具

公开依赖由目标机自行下载或复用。Hub 发送本轮源码、项目锁定信息、验收资料和接入文件。目标机无法取得依赖时，先排查该机的网络、镜像源和工具版本，脚本不会从 Hub 补传。

1. **复用工具目录**　在 WSL 设置 `P4_NODE_TOOLS`，指向目标机已有的 `/var/lib/chp4-` 加 12 位小写十六进制编号的目录。首次使用时，在目标机以 root 创建该目录，权限设为 `0700`。预留超过 18 GiB 的可用空间，专用 UID、GID 58537 留给演练。
2. **在目标机安装工具**　通过节点的软件源准备 uv、Edge、setfacl 和 apparmor_parser。在工具目录的 `bin/` 放置配套的 docker、dockerd、docker-proxy、containerd、containerd-shim-runc-v2、ctr 和 runc。可使用节点已有的兼容工具。已验证的组合为 Docker 29.1.3 与 containerd 2.2.1。保留宿主原有的 Docker 服务。
3. **检查或安装 Python**　设置[演练 SSH 参数](../acceptance/p4/node-release.md#演练环境与复核入口)后，在 WSL 仓库根目录运行 `python -X utf8 -B -m scripts.p4_node_tools`。默认只检查。缺少节点 Python 环境时，加 `--prepare-python`。WSL 的 uv 从仓库锁文件离线导出版本和哈希，节点的 uv 在 `runtime/` 准备 Python 3.12 与 Playwright 1.59.0，在 `deps/` 安装项目依赖。已有完整环境可跳过安装。
4. **预热**　启动跨机发布后，节点先申请工作盘和专用引擎。已有的 `bases.tar` 从节点本地导入并核对三个镜像摘要。首次使用时，节点从镜像仓库按摘要拉取 Python、PostgreSQL 和 BuildKit，在本机保存归档。Node.js、Nginx、npm、Python wheel 和 Python 基础镜像索引保存在 `seeds/`。缓存损坏时停止并报告错误，先在节点处置损坏的文件再重试。

进行[便签同机恢复演练](p4-backup.md#8-从独立副本恢复便签应用)时，WSL 和目标机都需提供 `age` 和 `age-keygen`。WSL 从 `PATH` 调用，目标机可用系统命令，也可把两个可执行文件放在 `P4_NODE_TOOLS` 目录的顶层。在 WSL 运行 `P4_NODE_RECOVERY=1 python -X utf8 -B -m scripts.p4_node_tools` 会先后检查两端的工具。

如果内核审计显示 `docker-default` 拒绝 rootlesskit 的 `userns_create`，管理员可为 BuildKit 单独加载经审核的 AppArmor 配置，再给 Runner 设置 `CLOUDHELM_BUILDKIT_APPARMOR_PROFILE`。Runner 会检查容器实际使用的配置名。

跨机演练用的[专用配置](../../infra/p1/p4-buildkit.apparmor)允许 rootlesskit 在无网络的构建容器内创建用户命名空间并挂载构建目录。脚本按本轮编号加载 `cloudhelm-p4-buildkit-trial-<编号>`，同步替换规则里的 `peer` 名称。结束时只移除本轮配置，保留节点原有的 AppArmor 规则。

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
