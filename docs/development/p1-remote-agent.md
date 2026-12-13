# Remote Agent 开发说明与启动检查

当前安装以 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 为准。常规启动使用认证在线时间采样与 Linux 单调计时。独立交付及整机重启的实测覆盖范围见 [支持矩阵](../acceptance/support-matrix.md)。

## 1. 通道和状态所有权

`modules.delivery.remote_http:create_app` 是 Hub 侧的执行器通道，复用 `worker` 角色的限额 `control` 连接池，不额外启动 DBOS worker。DBOS 仍负责可靠暂存已批准的部署计划；Remote Agent 主动上报节点状态、拉取完整计划与原 Operation，并在本地决定下一步要执行的有限步骤。Hub 仅负责授权、接收节点账本状态与汇总业务结果，不逐条下发执行指令。

通道路由前缀为 `/remote/v1`，计时与许可规则见第 3 节，OpenAPI 接口定义见 [remote-openapi.json](../../packages/contracts/p1/remote-openapi.json)：

| 入口 | 用途 |
|---|---|
| `POST /remote/v1/bindings` | 仅返回当前凭据所属项目、目标和安装的绑定信息，用于计划生成前采集节点实际状态 |
| `POST /remote/v1/observations` | 经认证的执行器上报限额内的节点状态；普通 Hub 人类 API 不开放此入口 |
| `POST /remote/v1/poll` | 拉取完整的不可变计划、Manifest、批准记录和原 Operation，或返回明确的等待原因 |
| `POST /remote/v1/sample` | 返回绑定 nonce、两端身份、通道与计时纪元的时间样本；相同 nonce 重投不刷新样本 |
| `POST /remote/v1/permits` | 重新校验当前批准、权限、原设备凭据、时间、前序状态、节点实际状态和资源后，签发具名步骤许可 |
| `POST /remote/v1/results` | 写入步骤状态汇总、业务事件与 Outbox；遇到未知状态时保留 active 绑定 |
| `POST /remote/v1/closeouts` | 通过当前安装通道上报按原操作 ID 封闭、停止与磁盘保留回执（支持首次安装及非首次安装 `environment_revision >= 1` 在仅归档阶段中断时的手动收尾）；人类确认前不释放 Hub 绑定 |
| `GET /remote/v1/artifacts/{operation}/{storage_id}` | 流式下载原计划内已验证的归档文件，支持标准 HTTP `Range` 断点续传（`206 Partial Content`，越界返回 `416`），不接受宿主路径参数 |

执行器使用独立的 `chra1_` 不透明 token，不能与人类用户的 `DeviceSession` 混用。维护角色通过 `enroll_remote` 登记 token 摘要、项目/目标/安装范围、有效期及撤销状态；token 明文只保存在目标节点私有文件中。`worker` 角色仅能更新凭据锁列，无权修改凭据内容、作用范围、期限或撤销状态。维护凭据与不可变的样本、许可、结果分表存储，API 角色不能写入执行结果。通道强制要求 HTTPS 和证书校验（仅 loopback 允许 HTTP 调试），禁止重定向、URL 内嵌凭据或关闭证书验证；请求和响应均设大小上限，错误响应不回显输入内容、内部异常、数据库诊断或密钥。

### 1.1 根据远端响应处置

Remote Agent 的维护日志包含 `status` 字段。当通道拒绝请求或计划处于等待状态时，输出还会附带标准错误码 `code` 和处理建议 `action`（例如 `remote_previous_execution_unresolved` 对应 `reconcile_original`）。排查时按下表处置后再决定原操作能否继续：

| `action` | 典型 `code` | 维护动作 |
|---|---|---|
| `check_registration` | `remote_authentication_failed`、`remote_executor_stale`、`delivery_target_unavailable` | 由有权维护者核对当前安装的凭据、目标绑定以及进程输出的实例标识和版本号（generation）。登记生效前暂停新步骤 |
| `correct_request` | `remote_request_invalid`、`remote_message_too_large` | 修正请求参数，或对齐 Hub 与 Remote Agent 版本后再提交，保持原操作 ID 不变 |
| `reconcile_original` | `remote_gate_unavailable`、`remote_plan_digest_mismatch`、`remote_previous_execution_unresolved` | 核对当前计时纪元、在线时间样本、已批准的计划摘要以及原步骤本地账本。步骤已有 intent 时使用下文 `--reconcile-operation` 补报；数据库迁移还需核查实际修订号与后置条件 |
| `reconnect` | `remote_channel_unavailable`、`remote_connection_unavailable`、`remote_archive_transfer_unknown` | 恢复连接后按原操作 ID 查询或补报，已启动步骤只读取原结果 |
| `check_protocol` | `remote_response_invalid`、`remote_response_too_large` | 检查通道端点、反向代理和版本。客户端会把非法响应体、摘要不匹配的确认或超限 JSON 归类为此项 |

对于 HTTP 200 返回的节点观察、步骤结果和封闭回执，客户端都会校验摘要是否与提交内容一致；步骤结果还须匹配原状态，封闭回执须收到 `received`。如果封闭回执已在本地落盘但未收到匹配的 Hub 确认，维护输出会显示 `closeout_delivery_pending` 并附原回执与摘要，使用原命令重试补报即可。

常驻进程首次等待目标或实例完成登记时，每轮仅查询绑定并保持已打印的实例标识不变。当已批准计划过期或需要核对原执行状态时，进程输出 `waiting_authorization` 并继续轮询后续可用计划。写请求被拒绝且需要人工介入时，进程打印处理建议后退出。`--once` 模式始终只推进一轮。

## 2. 维护、SSH 自动引导与重启后重新登记

先按 [Hub 开发说明](p1-hub.md) 准备当前版空库，或执行 `bash scripts/cloudhelm.sh --profile L3 up` 初始化并启动含 `remote_http` 的服务栈。`CLOUDHELM_REMOTE_ARTIFACT_ROOT` 必须指向满足 `ArtifactStore` 所有权和私有权限要求的归档目录，未配置时归档下载不可用。

独立打包、查询目标与重启后重新登记的维护 CLI 位于 [`modules/delivery/remote_cli.py`](../../modules/delivery/remote_cli.py)：

```bash
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli build-bundle
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli list-targets --project-id <project_id>
```

具备 `project.manage` 权限的用户可在 Windows Desktop「远端节点」页或调用接口（`POST /api/projects/{id}/targets/ssh-probe`、`POST /api/projects/{id}/targets/bootstrap-ssh`）探测并初始化目标节点。Hub 会打包 `remote-agent`，核对 SHA-256 主机指纹，再通过系统 `ssh` / `scp` 在目标机上配置限额存储、systemd slice、专属 `dockerd` 和 `0600` 权限配置文件，支持直连 HTTPS 和 SSH 反向隧道。SSH 仅用于经授权的引导与维护，日常交付全部经 `/remote/v1` 进行。

Remote Agent 进程重启后，使用同版本 Agent 并调用 `POST /api/projects/{id}/targets/{target_id}/reconcile-executor` 完成重新登记。请求需绑定已登记的 `expected_installation_id`、`expected_generation` 和核验过的主机指纹：Hub 会先拒绝存在未收尾操作的目标，并在切换期间暂停该目标领取新步骤；远端确认旧进程已停止后写入下一版本号（generation），并从当前 systemd 进程核实新版本号与实例标识，由 Hub 同步登记。如果远端已完成切换但 Hub 尚未入库，可用原安装 ID、原版本号（generation）和相同请求重试，接口只核对本次切换。旧版本安装包无法提供当前进程的切换凭证时，需先升级到同版本 Agent。CLI 的 `build-bundle` 和 `list-targets` 用于提前打包与查看节点状态。

手动启动 `remote_http` 服务（`modules.delivery.remote_http:create_app` 已收敛为单个 `control` 连接池，不建额外 `normal` 池）：

```bash
uv run --locked --offline --no-sync uvicorn modules.delivery.remote_http:create_app \
  --factory --host 127.0.0.1 --port 58110 --no-access-log
```

目标主机需具备锁定的 Python 3.12 工程环境、Docker Engine、systemd/cgroup v2、专属限额文件系统和私有凭据文件。SSH 引导通过独立通道完成 sudo 认证，安装脚本从标准输入执行；密码错误会在脚本启动前立即失败。安装过程会记录 systemd 实际分配的 `ControlGroup`，部署前置检查会核对 Agent、专属 `dockerd` 以及 CPU、内存和 PID 硬限。目标配置文件必须为服务 UID 所有的 `0600` 普通文件，禁止符号链接。

以下为配置结构示例，容量与路径请按目标机实测值填写，密钥通过独立安全通道分发：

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
    "supported_steps": ["artifact_prepare", "runtime_input_check", "database_migrate", "service_update", "health_verify"],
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

维护入口会先准备好独立执行资源组：Agent、执行命令、专属 Docker daemon 及业务容器均归入同一个限额 cgroup；本地账本、暂存目录、Docker root、业务卷和日志全部位于同一个专属限额挂载点。执行器启动前会实测核对内核硬限、daemon 与自身 cgroup 归属、挂载容量及 Docker root，硬限超过预扣配额即拒绝。Hub 按真实 `installation` 串行核算各项目绑定，遇到未知替换时对新旧配置取逐维较大值保守占用；部署成功后继续保留业务占用。维护入口不会自动迁移已有 Docker root 或分区，也不会修改其他项目的资源组。

初次安装时需显式初始化本地账本，后续正常运行不再带 `--initialize-ledger` 参数：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --initialize-ledger --once
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

每次启动进程都会生成新的 `executor_instance`，必须核对本地账本与进程状态后由维护入口登记，不复用旧进程标识。若尚未生成任何部署计划，维护者需先确认旧进程已退出且目标仍为空，再在原绑定下登记下一版本执行器。收到 `remote_observation_stale` 时，常驻进程会等待下一轮重新采集，不重发旧状态；`--once` 仍只跑一轮。第三条 `--reconcile-operation` 命令只查询和补报原步骤，不会推进下一步。自动接管与完整故障恢复尚未开放；更换身份或计划无法释放旧冲突占用，账本丢失也不会被当作全新的空安装。

同一常驻进程上报步骤结果时若未收到确认，下一轮会优先按原 Operation ID 补报本地账本中未确认的步骤；即使 Hub 已经收齐结果、常规轮询不再返回该计划，也能把本地账本收齐。若进程已重启，维护者应从原批准记录中找到 Operation ID，运行 `--reconcile-operation` 完成核对。数据库迁移返回 `unknown` 时，先查交付库中的原操作记录、实际迁移修订和后置条件，再处理后续步骤。

归档准备在独立的 Linux 进程组内执行，受计划中规定的步骤总时限约束，涵盖下载、OCI 校验与解包、classic 格式转换、Docker CLI 调用和完成凭据写入——即使连接持续缓慢传输，截止时间也不会顺延。子进程会独立重建 HTTP 客户端和资源配置，与主进程的时钟看门狗线程及计时器隔离。超时后会终止整个本地进程组并等待退出，同时保留已下载的部分归档和原步骤意图；但 Docker daemon 的执行结果仍需单独核对，且内核不可中断 I/O 可能导致退出延迟，因此不能在超时瞬间直接判定为安全停止。

下载中断时，同一步骤可在截止时间前按短退避从本地已确认字节偏移发送 `Range` 请求续传，每个归档最多重试 3 次。收齐后统一校验完整 SHA-256、OCI 结构和镜像层。新操作若与同一绑定最近一次成功部署的回执和归档校验一致，可直接复用已落盘字节，但仍需保存自己的归档核验记录；只有归档及专属 Docker 镜像的身份、平台和层完全一致时才跳过加载，缺少核验记录时一律重新下载校验。

归档执行器只有在所有底层调用全部成功后，才会落盘绑定原 Operation、计划及步骤摘要的完成凭据。`Backend.query` 对归档与镜像执行只读核验：缺少凭据、存在残缺文件、身份不符或 daemon 无法查询时均保持 `unknown`，不会自动重传、加载或清理残留。注意 `--reconcile-operation` 并非只读——它会写入本地核对记录并向 Hub 补报，直到全部原步骤成功且补报确认后才标记本地账本完成。原结果回执可原样重投，旧的 `unknown` 不会覆盖同一执行 ID 已确认的终态；缺少完成凭据的残缺归档不会自动生效或释放空间，旧备份也不能直接接入常规 worker 执行。P1/P2 阶段的检查细则见 [P1 出口核对](../acceptance/p1/exit-review.md)。

### 2.1 首次安装运行前按原操作 ID 收尾

源码 `0.9.0` 提供了专用手动收尾命令，详细规则见 [实施约定](../implementation/p1-archive-closeout.md)。该入口仅适用于起始修订为 `0` 且目标为空、且未产生 `artifact_prepare` 之后步骤意图的操作。操作前提是原账本完整，维护人员须先挂载好原安装的专属限额文件系统；命令本身不挂载文件系统、不启停 daemon、也不删除任何文件。如果原文件系统尚未挂载，命令会保留封闭状态与绑定占用，并拒绝签发物理回执。

执行前，需在私有配置的 `resources` 中补充 `closeout_docker_root` 和 `closeout_daemon_unit`，分别指定原专属 Docker root 路径与 systemd service 名称。执行器要求该 service 的 `ExecStart` 使用绝对路径调用 `dockerd` 并显式传入匹配的 `--data-root` 和 `--pidfile`，且 unit 的 `Slice` 须与 `cgroup_parent` 一致。解析过程只在内存中提取必要路径，不打印完整参数也不读取 daemon 配置文件。系统必须能完整观测本机进程；若存在无法排除归属的 `dockerd`/`containerd`、运行中容器、业务卷或归属不清的对象，命令将拒绝执行。

对于已核对过的独立 Docker/containerd 环境，可在维护配置的 `resources` 中显式填写 `closeout_unrelated_docker_socket`。命令会以只读方式检查该 socket 的监听 fd、实际 Docker root、containerd metadata fd、shim 工作目录与卷来源，确认它们与原有专属文件系统、backing 和 cgroup 均无关联后才予以排除；未配置或归属不明仍会拒绝。该豁免仅支持单 `dockerd`/`containerd` 配 moby shim 的标准布局，不会停止其他项目进程，也不会放开常规启动。原 Docker `volumes` 目录下仅允许存在已知的 `metadata.db` 以及与原文件系统设备精确匹配的 `backingFsBlockDev` 元数据，出现其他未知目录项一律阻断。

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --closeout-operation ORIGINAL_OPERATION_ID
```

命令会在原 binding 锁内升级旧版 SQLite 并写入永久封闭标记，不能与 `--initialize-ledger`、`--once` 或 `--reconcile-operation` 同时使用。数据库触发器会阻止旧程序再为该操作插入 grant 或 step 记录；取证失败也不会恢复原有启动权限。成功后会输出同一份不可变 `receipt` 及 `receipt_digest`：若输出 `closeout_delivery_pending`，说明回执已在本地保存但 Hub 尚未确认，用同一命令重试即可重发原回执；收到 `closeout_received` 表示 Hub 已入库，之后仍须按 [交付 API](p1-delivery.md) 由具备批准权限的人类用户确认收尾。原有的 `unknown` 步骤保持不变，例如 `8GiB` 等原磁盘配额继续按绑定保留。

### 2.2 WSL 到独立目标节点的验证连接

WSL 中的 `127.0.0.1` 仅在 WSL 自身网络命名空间内有效，从 Windows 发起 SSH 反向端口转发时不能默认它能连上 WSL 监听端口。应先查看 WSL `eth0` 的实际 IP，将 HTTPS 服务绑定到该地址，再由 Windows SSH 显式转发过去，目标节点侧只监听本地 loopback，例如：

```powershell
ssh -N -o ExitOnForwardFailure=yes -R 127.0.0.1:58112:<WSL_ETH0_IP>:58111 <已授权目标>
```

目标节点继续请求 `https://127.0.0.1:58112`，校验与该地址匹配的证书，并从私有文件加载执行器凭据。该 SSH 隧道仅用于开发阶段的隔离验证，并非生产网络方案；HTTPS、执行器认证和步骤校验仍由 `/remote/v1` 通道独立完成。

历史验证组合中的专用时间采集器还会同时记录目标原始 UTC 时间和已认证的 Hub 响应时间：响应时间早于状态采集，以其保守值作为本次观察起点，仅接受 RAW 计时下往返小于 2 秒、响应到采集间隔小于 5 秒的采样，并保留逐条时间审计。Hub 的 60 秒观察有效期规则保持不变，不会改动任何主机的系统时钟。该采集器仅用于该历史专项验证，未集成到通用 CLI 中。

## 3. 计时协议与本地启动检查

默认情况下，Hub 与 Remote Agent 使用 Linux `CLOCK_BOOTTIME` 和 `hub-monotonic-us-v2` 协议，通过认证通道获取在线时间样本，并按 [D04 §8.2.1](../design/04-release-deployment.md#821-许可时间协议) 计算完整往返延迟与计时余量。协议保持最长 30 秒许可有效期、2 秒最大不确定度和 60 秒样本有效期的约束，无需安装宿主时钟签名见证或硬件证明文件。到达过期边界（含等号）即拒绝；原 grant 及最长 5 秒的首次接受窗口会持久化保存，重试或重新采样不会重开窗口。进程重启会切换新纪元，检测到时钟回拨会立即关闭当前实例；Linux 休眠时长计入经过时间。

将旧操作在旧版本中核对并安全收尾后，再将 Hub 和 Remote Agent 同步升级到同一版本。常规部署通道只处理 v2 时间样本与许可，不再读取旧时域证明字段；预览撤销仍沿用其独立验证输入。

每次执行前，节点在本地绑定锁内依次完成：校验当前许可、持久化不可变接受记录、核对实际状态/维护锁定状态/物理资源、落盘步骤 intent，以及在真正发起底层调用前再次复核有效期窗口。已有 intent 的步骤只核对原结果；遇到失联、前序状态未知、旧许可未关闭或处于维护锁定状态时，一律不启动新步骤。已在运行中的步骤按安全规则收尾：不会因为许可过期而强杀数据库迁移，也不会自动回滚或擅自开启本机应急模式。

## 4. 部署适配器与执行限制

执行器会根据 Release Manifest 和环境配置在本地重建配方及全部步骤输入，任何偏离或未识别的类型、版本都会直接拒绝。精简 Compose 规格会被映射为确定的 Docker Engine API 请求，不执行任意宿主 shell 命令，也不支持规格之外的字段：

- **归档准备与镜像加载**：下载前先检查专属 `dockerd` 本地是否已存在精确匹配 `manifest_digest` / `config_digest` 的镜像，命中则直接 `docker tag` 复用以跳过传输与解包；未命中时使用 `.tar.part` 配合 HTTP `Range` 断点续传，全量校验 archive、manifest、config、platform、解压层字节与磁盘并存空间。classic 模式自动转换镜像格式，containerd 模式保留 manifest 身份；加载完成后核对 loaded image ID 与 RootFS `diff_ids`，禁止 pull 和 build。
- **配置与迁移链推导**：仅解析已声明的参数和 secret 版本引用；根据 Release 动态推导服务角色集合、启动与探针顺序以及线性 Alembic 迁移链（支持 PostgreSQL 16.13+ 和自定义 `0003_*` 等增量修订；参照项目继续强制校验 `notes` 表及索引约束）。密钥只在执行层私下注入，绝不写入计划、SQLite、事件、日志或上报回执。
- **数据库迁移**：基于 PostgreSQL 16.13、Alembic 1.20.0 和已审查脚本执行，按实例获取绑定原操作 ID 的 session advisory lock，并在单事务内提交 DDL、迁移版本和成功账本记录。超时限制为锁等待 5 秒、单条语句 300 秒、整步 600 秒，完成后执行 schema、data、application 三组后置校验。
- **服务更新与健康检查**：仅操作当前 namespace 内的具名服务、网络和卷，设置明确的资源硬限、日志大小上限和 `unless-stopped` 重启策略；服务就绪后需连续通过至少 30 秒健康窗口。任一步骤进入未知状态立即停止后续步骤并保留占用。
- **状态汇总**：Hub 只汇总来自已认证节点账本的状态，所有步骤及最终 30 秒健康窗口全部通过后才标记为 `succeeded`。

数据库迁移丢失回执时，先按原 operation ID 和输入摘要查询数据库成功账本、实际 Alembic head、schema 以及应用只读检查。单事务已经证明的迁移结果不会因为后续正常的业务写入而失效。如果查无完整记录、摘要不符、失联、原进程或锁未核清，或后置校验未通过，状态均保持 `unknown`，不重放也不执行 downgrade。当前支持新安装及同版本 schema 核对；存量数据的 `0001 → 0002` 独立升级因缺少备份恢复与兼容验证，暂未开放。

部署完成后，业务容器依赖目标机 Docker 及其 restart policy 维持运行，不调用 Hub 或 DBOS，容器重启时也不会重复执行迁移。目前独立目标节点的验证仅覆盖了数据库迁移适配器与专属数据库容器重启，完整离线运行、整机与 Remote Agent 重启、独立重装、保留卷卸载以及真实 4 核 8GB 容量场景均需另行实测。
