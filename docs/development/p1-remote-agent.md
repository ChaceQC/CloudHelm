# Remote Agent 开发说明与启动检查

Hub 初始化见 [Hub 开发说明](p1-hub.md#2-数据库初始化)。常规步骤使用认证在线时间采样和 Linux 单调时钟；独立主机和整机重启的实际覆盖范围见[支持矩阵](../acceptance/support-matrix.md)。

## 1. 通道和状态归属

单服务站点的[第三批验证](../acceptance/static-site-release.md)在开发 Runner 内进行。线上部署使用 Remote Agent 的专属 Docker 引擎和工作盘。切换到同版 Hub 与执行器前，先核对旧操作和原归档去向，保留旧环境与账本。新安装使用独立的控制库和执行器。

导入时的[部署要求检查](p1-engineering.md#检查已登记提交的部署要求)在 Hub 本地完成。报告中的目标机问题来自当前版本的执行规则，不连接目标机。端口是否占用、制品是否可用和业务是否健康，仍需在相应环境预检和验证。

`modules.delivery.remote_http:create_app` 是 Hub 侧的执行器通道，复用 `worker` 的限额 `control` 连接池，不再另起 DBOS worker。Remote Agent 主动上报节点状态、拉取完整部署计划和 `Operation`，在目标机本地按步骤推进；Hub 只管审批、签许可、收账本上报和汇总业务状态，不逐步远程下发命令。

路由前缀 `/remote/v1`，接口定义见 [remote-openapi.json](../../packages/contracts/p1/remote-openapi.json)：

| 入口 | 用途 |
|---|---|
| `POST /remote/v1/bindings` | 返回当前凭据所属项目、目标和安装的绑定、Hub 数据库 UTC 时间 `hub_time` 和本轮机内检查 `probes`。每个环境至多一项，试跑优先 |
| `POST /remote/v1/observations` | 执行器上报节点状态。可同时用 `probe` 提交[机内读取结果](p5-operations.md)，与原部署结果分开保存。HTTP 失败后仍会继续领取部署和停止请求 |
| `POST /remote/v1/poll` | 拉取完整的只读计划、Manifest、批准和 `Operation`，或返回等待原因 |
| `POST /remote/v1/sample` | 返回绑定 nonce、两端 ID、通道和计时纪元的在线时间样本（同 nonce 重发不刷新） |
| `POST /remote/v1/permits` | 重查批准、权限、凭据、时间、前序和节点状态后签发步骤启动许可 |
| `POST /remote/v1/results` | 写入步骤结果、事件和 Outbox；遇未知状态保留 active 绑定 |
| `POST /remote/v1/stop-requests` | 维护进程用原操作 ID 和计划摘要查询已有停止请求。只能查原安装的操作，不能申请取消、领取新任务或获取新许可 |
| `POST /remote/v1/stops` | 按原操作上报已执行步骤、关闭的许可和实际停止状态。停止后仍需按现场决定清理或恢复 |
| `POST /remote/v1/closeouts` | 首装或升级在归档阶段中断，或已确认停止且只执行到参数检查时，上报清理结果和保留的磁盘额度。审批人确认前仍占用环境 |
| `GET /remote/v1/artifacts/{operation}/{storage_id}` | 流式下载计划内已验归档，支持 HTTP `Range` 续传（`206`，越界 `416`），不接宿主路径参数 |

执行器用独立 `chra1_` 不透明 token，不与用户 `DeviceSession` 混用。维护角色通过 `enroll_remote` 存 token 哈希和范围，明文只留在目标机私有文件。通道强制 HTTPS 和证书校验（仅 loopback 允许 HTTP 调试），禁重定向、URL 带凭据和跳证书，错误响应不回显输入或内部栈。

### 1.1 根据远端响应处置

Remote Agent 日志带 `status` 字段，通道拒绝或等待时附错误码 `code` 和处理建议 `action`：

| `action` | 常见 `code` | 排查与处理 |
|---|---|---|
| `check_registration` | `remote_authentication_failed`、`remote_executor_stale`、`delivery_target_unavailable` | 核对安装凭据、目标绑定和进程打印的实例 ID 与 `generation`；重登记前停启新步骤 |
| `correct_request` | `remote_request_invalid`、`remote_message_too_large` | 修正参数或对齐 Hub 与 Remote Agent 版本，保持原 `operation_id` 不变 |
| `reconcile_original` | `remote_gate_unavailable`、`remote_plan_digest_mismatch`、`remote_previous_execution_unresolved` | 核对计时纪元、时间样本、计划摘要和本地账本；已有意图用 `--reconcile-operation` 补报，数据库迁移另查实际版本和后置检查 |
| `reconnect` | `remote_channel_unavailable`、`remote_connection_unavailable`、`remote_archive_transfer_unknown` | 恢复网络后按原 `operation_id` 查或补报，已启动步骤只查原结果 |
| `check_protocol` | `remote_response_invalid`、`remote_response_too_large` | 检查通道地址、反代和版本（非法响应、摘要不符或超限 JSON 归此类） |

HTTP 200 返回的观测、步骤结果和清理回执，客户端都会核对摘要是否一致。如果本地账本已落盘清理回执但 Hub 没确认，日志打 `closeout_delivery_pending`，重跑同一命令即可补发。常驻进程在等目标登记时保持实例 ID 不变；计划过期或待核对时打印 `waiting_authorization` 并继续轮询；需要人工介入的拒绝会打印建议后退出；`--once` 只跑一轮。

## 2. 维护、SSH 自动引导与重启后重新登记

先按 [Hub 说明](p1-hub.md) 建好当前版空库，或运行 `bash scripts/cloudhelm.sh --profile L3 up` 启含 `remote_http` 的服务栈，并配好指向 `ArtifactStore` 归档目录的 `CLOUDHELM_REMOTE_ARTIFACT_ROOT`。

打包和查目标 CLI 在 [`modules/delivery/remote_cli.py`](../../modules/delivery/remote_cli.py)：

```bash
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli build-bundle
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli list-targets --project-id <project_id>
```

有 `project.manage` 权限的用户可以在 Windows Desktop「远端节点」页或调 `POST /api/projects/{id}/targets/ssh-probe`、`/bootstrap-ssh` 引导新节点。Hub 会打包 `remote-agent`、核对主机 SHA-256 指纹，通过 `ssh`/`scp` 配好限额存储、systemd slice、专属 `dockerd` 和 `0600` 配置文件，支持直连 HTTPS 和 SSH 反向隧道。装完以后，日常全走 `/remote/v1`。

一台执行器同一时间只支持一个应用入口。即使端口不同，要同时运行两个环境也请分别使用独立执行器。安装时按应用选择引导参数。

| 应用 | `bootstrap-ssh` 请求 | 目标机入口 |
|---|---|---|
| 静态站点或 Node 双服务 | `site_port` 填 Compose 中的宿主端口，取 1～65535 的整数。省略 `application_secrets`，安装时不生成数据库凭据 | 观星手册用 `127.0.0.1:58120`，Node 示例用 `127.0.0.1:58130`，容器内为 `8080` |
| 原便签 | 省略 `site_port` 或传 `null`，按便签配置数据库凭据 | `127.0.0.1:58080`，容器内为 `80` |
| 改名便签 | 手动配置独立执行器和两个版本化凭据引用。数据库连接的主机名必须与声明的数据库服务一致，示例用 `store`。默认的便签引导会生成指向 `postgres` 的连接 | 示例为 `127.0.0.1:58140`，容器内为 `80` |

目标机回环地址只能在本机直接访问。要在 Desktop「打开已部署应用」，安装时选 SSH 反向隧道。引导程序把应用的回环地址和宿主端口写入 SSH 的 `permitopen`。`site_port` 与 Agent 回连 Hub 用的隧道端口分开设置，也不会改写 Release 里的端口。

Remote Agent 每次启动都会生成新的 `executor_instance`。如果启动后看到 `remote_executor_stale`，先核实原安装、账本、部署进度和维护记录。所有组件须使用同版代码。请按以下顺序处理。

1. **核对原操作。** 有在途部署时，按[恢复手册](p4-recovery.md#1-核对原操作)补报已执行的步骤。若还有未执行的步骤，旧计划无法交给新进程继续启动。请审批人在「部署批准」申请取消，再用下方的 `--reconcile-operation` 命令核对停止。已有 `cancel_requested` 时直接核对。迁移前归档中断按第 2.1 节处理。
2. **重新登记。** 有 `project.manage` 权限的用户在「远端节点」选择「重启后重新登记节点」，或调用 `POST /api/projects/{id}/targets/{target_id}/reconcile-executor`，提交 `expected_installation_id`、`expected_generation` 和已核对的主机指纹。Hub 检查仍占用环境的操作都有停止记录，SSH 维护脚本核对原账本中的停止编号、步骤结果和未用许可。出现 `remote_executor_reconcile_ledger_busy` 时保留原账本，逐项核实差异。已提交归档清理的先在 Hub 确认清理。
3. **核对新上报。** Hub 暂停派发新步骤，目标机确认旧进程已停，写入下一 `generation` 并重启。Hub 核实运行中进程的实例和版本后完成登记。结果不明时按原参数重试。新实例上报前，原计划不会列出可恢复版本。重新登记保留已停止部署的环境占用，等现场与停止记录一致后重新审批恢复计划。

手动起 `remote_http`（只用单个 `control` 连接池）：

```bash
uv run --locked --offline --no-sync uvicorn modules.delivery.remote_http:create_app \
  --factory --host 127.0.0.1 --port 58110 --no-access-log
```

目标机需要锁定版 Python 3.12、Docker Engine、systemd/cgroup v2、专属限额文件系统和 `0600` 私有配置（禁符号链接）。配置示例（容量和路径按实机填，密钥走独立安全通道）：

```json
{
  "hub_url": "https://hub.example.invalid",
  "token_file": "/etc/cloudhelm/remote-token",
  "ca_file": "/etc/cloudhelm/hub-ca.pem",
  "state_directory": "/var/lib/cloudhelm-target/bounded/state",
  "docker_socket": "/run/cloudhelm-target/docker.sock",
  "registration": {
    "target_id": "target-example", "installation_id": "installation-example",
    "executor_instance": "replaced-by-process-identity", "generation": 1,
    "docker_identity_kind": "oci_config",
    "supported_steps": ["artifact_prepare", "runtime_input_check", "database_migrate", "service_update", "approved_compensation", "health_verify"],
    "capacity": {"memory_mib": 1024, "cpu_millicores": 1500, "disk_bytes": 4294967296, "pids": 256}
  },
  "resources": {
    "mount_root": "/var/lib/cloudhelm-target/bounded",
    "cgroup_path": "/sys/fs/cgroup/cloudhelm-target.slice",
    "cgroup_parent": "cloudhelm-target.slice",
    "daemon_pid_file": "/run/cloudhelm-target/docker.pid"
  },
  "secret_files": {
    "secret://test/database-url@v1": "/etc/cloudhelm/secrets/database-url-v1",
    "secret://test/postgres-password@v1": "/etc/cloudhelm/secrets/postgres-password-v1"
  }
}
```

上例的 `secret_files` 用于便签。手动安装观星手册时改为 `{}`，保留执行器认证用的 `token_file`。Agent、执行命令、专属 `dockerd` 和业务容器都在同一个限额 cgroup 里。本地账本、暂存、Docker root、业务卷和日志都在同一个限额挂载点里，启动前会实测核对内核硬限和归属。

首次安装加 `--initialize-ledger` 建本地账本，之后正常启动不再带这个参数：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --initialize-ledger --once
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

常驻进程上报结果没收到确认时，下一轮会自动补报。进程重启后，使用原配置和原账本执行 `--reconcile-operation`。命令写入本机核对记录并向 Hub 补报，不会启动新步骤。收到原操作的停止请求时，命令会关闭未用许可、查询已开始的步骤，确认结果及资源状态后上报停止。结果不明时保留现场并继续核对。

归档准备在独立 Linux 进程组里跑。复制或下载、OCI 校验、解包、格式转换、Docker 加载和写完成凭据都计入步骤总时限。超时会结束整个进程组并保留步骤意图和现场文件，Docker daemon 的实际结果另查。HTTPS 下载中断时可在截止前按字节偏移发 `Range` 续传，每个归档最多尝试 3 次。`Backend.query` 只读核验，缺完成凭据、文件残缺或 daemon 查不到都保持 `unknown`，不自动重传或清理。

### 2.1 核对迁移前中断的首装和升级

按原操作 ID 核对中断的归档。若已确认停止，也可处理参数检查结束、尚未开始迁移的操作。运行前原账本必须完整，已挂好原专属限额文件系统。命令不会自动挂盘、启停守护进程或删除文件。

- 首装起始修订必须为 0。核实服务、容器、卷和执行进程都不存在，专用 Docker 已停止且不会自动启动。
- 升级时保持原服务运行。核实原安装、专属 Docker、服务镜像和配置、数据库卷与修订。只要与计划开始前的状态不符，就保留占用。
- 迁移已开始时，先按原操作 ID 查询结果。服务部分更新时改用[恢复计划](p4-recovery.md)，不要用归档清理解除占用。

先在配置 `resources` 里补上 `closeout_docker_root` 和 `closeout_daemon_unit`（要求 systemd service 的 `ExecStart` 用绝对路径调 `dockerd` 并带匹配的 `--data-root`/`--pidfile`，`Slice` 与 `cgroup_parent` 一致）。机器上如果还有无关的独立 Docker 环境，可加 `closeout_unrelated_docker_socket` 让命令只读验证无关性后排除；发现归属不清的 `dockerd`/`containerd`/容器/卷直接拒绝。

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --closeout-operation ORIGINAL_OPERATION_ID
```

命令在绑定锁内升级旧账本并写永久作废标记（带触发器阻止旧程序再插记录），不能和 `--initialize-ledger`、`--once` 或 `--reconcile-operation` 合用。成功后打印 `receipt` 和 `receipt_digest`：看到 `closeout_delivery_pending` 重跑即可补发；看到 `closeout_received` 后，再按 [交付 API](p1-delivery.md) 由审批人确认解锁。原 `unknown` 步骤和磁盘配额保持不变。

### 2.2 WSL 到独立目标节点的验证连接

WSL 里的 `127.0.0.1` 只在 WSL 内部有效。从 Windows 做 SSH 反向转发时，先把 Hub HTTPS 绑到 WSL `eth0` IP，再由 Windows SSH 转发到目标机本地 loopback：

```powershell
ssh -N -o ExitOnForwardFailure=yes -R 127.0.0.1:58112:<WSL_ETH0_IP>:58111 <已授权目标>
```

目标机连 `https://127.0.0.1:58112` 并核对匹配证书。该隧道仅用于开发期隔离验证。

### 2.3 在同一台机器上读取 Runner 归档

Runner 和 Remote Agent 在同一台机器上时，节点管理员可以给 **Remote Agent 服务**设置 `CLOUDHELM_NODE_ARTIFACT_ROOT`，指向 Runner 存放 OCI 归档的绝对目录。它与 Hub 的 `CLOUDHELM_REMOTE_ARTIFACT_ROOT` 分开配置。部署计划只提供已获批的 `storage_id`，不能指定宿主路径。验收沙箱继续使用自己的制品库。

SSH 引导的常驻服务默认以 root 运行。用 `systemctl edit cloudhelm-remote-agent-<slug>.service` 为该服务添加以下配置，把示例目录换成实际目录。这里的 `ReadOnlyPaths` 只影响该服务看到的文件系统，Runner 仍可正常发布新归档。

```ini
[Service]
Environment=CLOUDHELM_NODE_ARTIFACT_ROOT=/srv/cloudhelm/runner/artifacts
ReadOnlyPaths=/srv/cloudhelm/runner/artifacts
```

两个进程可以使用不同的 UID。非 root 服务还需要能穿过目录、读取归档，可使用只读挂载或在独立交接目录上设置 ACL。保留原 `ArtifactStore` 的私有权限，两个进程各用自己的 Docker socket。变更配置前先核对在途操作，重启服务后按第 2 节重新登记节点。

取得 `artifact_prepare` 许可后，Remote Agent 先检查本次操作和同一环境绑定上次成功部署的归档。没有可复用的副本时，按以下方式取文件。

- 已配置目录时，只读打开 `<目录>/oci-<64 位小写十六进制摘要>/archive.oci.tar`，复制到本次操作的私有目录。交接根目录、制品子目录和文件都必须对服务只读。路径中有符号链接、文件有多个硬链接、文件类型异常、归档缺失或内容损坏时都会停止，不会改走网络。先核对原操作并恢复原归档。
- 未设置该变量时，只有在 Hub 存档的 Release 可使用经过认证的 HTTPS 下载。节点保留镜像的 Release 在 Hub 没有可下载的镜像，缺少同机归档时应先恢复原镜像。空字符串会被当作无效路径。

两种方式都要在线领取步骤许可并向 Hub 报告结果。同机读取只改变归档来源。可在 Linux 普通账户下运行 `uv run --locked --offline --no-sync python -B -m scripts.p4_node_artifact_check`，用临时 OCI 文件检查交接过程，不连接真实 Docker 或远端节点。

## 3. 计时协议与本地启动检查

Remote Agent 每轮收到绑定响应时记录 `hub_time` 和本机 `CLOCK_BOOTTIME` 读数。本轮节点状态、探测、部署结果和健康检查时间按 Hub 时间加上收到响应后经过的时间计算，网络回程耗时不计入。双方须配对更新，不修改目标机的系统时间。

以 Hub 数据库接收时间为准。节点状态上报超前不超过 2 秒时，Hub 按首次接收时间排序和检查时效，保留原文及其摘要。重复上报不延长有效期。超前超过 2 秒或已过 60 秒的上报会被拒绝，下一轮重新校时。此修正不会延长已签发的部署许可。

步骤启动许可单独用 Linux `CLOCK_BOOTTIME` 和 `hub-monotonic-us-v2` 协议取在线样本，按 [D04 §8.2.1](../design/04-release-deployment.md#821-许可时间协议) 算往返区间和误差余量（最长 30 秒许可、2 秒最大半区间、60 秒样本有效期、5 秒首次启动窗口）。进程重启切换计时纪元，时钟回拨时立即停止启动新步骤。

每步启动前，节点在本地锁内依次校验许可、存接受记录、查现状/维护锁定/物理资源、落盘步骤 intent，真正调底层前再复核有效期。已有 intent 的步骤只查原结果；失联、前序不明、旧许可没作废或处于维护锁定时不启动新步骤，也不因许可过期强杀正在跑的迁移。

Hub 已签发许可但节点没有收到响应时，同一进程会比对本次请求的摘要、Hub 返回的签发编号和本地账本。只有能确认从未接受且没有启动记录的许可，才可关闭后重新申请。迟到的旧响应无法启动步骤。若进程已重启，按第 2 节处理，不能用新身份继续原计划。

## 4. 部署适配器与执行限制

执行器用获批 Release 的运行规格和环境配置重建步骤，逐项核对计划及输入。执行时直接调用 Docker Engine API。

- **准备归档和加载镜像时**，按第 2.3 节取得归档，核对 SHA-256、manifest、config、平台和各层内容，检查磁盘余量和解包上限。复用归档或从同机交接时，如果专属 `dockerd` 已有镜像且 ID、平台和 RootFS `diff_ids` 全部匹配，就直接打本地标签。需要加载时先检查文件并存所需的空间，加载后再核对镜像身份，禁用 `pull` 和 `build`。
- **检查运行输入时**，复核入口归属与加载后的镜像 ID。镜像与批准记录不符时返回 `remote_loaded_image_identity_mismatch`。若端口被其他进程占用或入口属于另一绑定，先排查 `remote_network_ownership_conflict`，保留原服务并核对原操作。
- **部署观星手册时**，再核对一次镜像 ID 后才替换 `site`，只建内部 `application` 网络，不建数据库卷、不执行迁移。若内部网桥没有发布端口，由 Agent 核对容器和网络归属后在获批的回环地址转发。健康检查持续至少 30 秒，核对首页 `/`、脚本和帮助页 `/help` 的 HTTP 状态与内容类型。首页必须引用 `/app.js`，脚本请求返回 HTML 时即使状态为 200 也会失败。
- **部署 Node 双服务时**，按依赖顺序启动。先核对 API 容器的健康状态和内部端口 3000 的 `/status`，再启动入口。只更新入口时也会先检查保留的 API。两个服务共用镜像时，归档只加载一次，按各自的标签核对镜像。
- **部署便签时**，先核对数据库连接、卷和安装身份，再按 Release 推导线性 Alembic 链。当前验收覆盖便签原始迁移和 `0003_notes_title`。执行器在 PostgreSQL 16.13 上按数据库实例申请会话级建议锁。Alembic 1.20.0 在同一事务内更新结构与版本、检查数据和应用查询，并写入成功记录。锁等待上限为 5 秒，单条语句为 300 秒，整步为 600 秒。

任一步进入 `unknown` 就暂停后续步骤。按原 `operation_id` 查询本机账本和实际运行的容器，重启后按第 2 节核对并补报。便签迁移还要查数据库成功账本、实际 Alembic head 和后置检查。查不清时不重跑或降级。部署完后业务容器依靠 Docker 的 `unless-stopped` 策略自启，容器重启不重跑迁移。
