# Remote Agent 开发入口与启用门禁

本说明原来的开发基线是源码 `0.10.0`、业务迁移 `0011_p1_archive_maintenance`。当前安装基线见
[Hub 初始化说明](p1-hub.md#2-受控数据库初始化)。普通启动使用认证在线采样和 Linux 单调计时。
独立交付和整机重启的验证情况见[支持矩阵](../acceptance/support-matrix.md)。

## 1. 通道和状态所有权

`modules.delivery.remote_http:create_app` 是 Hub 的执行器通道，使用现有 worker 角色的有界 control 连接池，
不启动额外 DBOS worker。DBOS 仍可靠暂存批准计划；Remote Agent 主动报告观察、拉取完整计划和原 Operation，
在本地选择下一有限步骤。Hub 只授权、接收账本事实和计算业务结果，不逐步下发执行。

通道路由前缀为 `/remote/v1`，许可时间域见第 3 节，当前快照为 [remote-openapi.json](../../packages/contracts/p1/remote-openapi.json)：

|入口|用途|
|---|---|
|`POST /remote/v1/bindings`|仅返回凭据所属项目/目标/安装的绑定，用于计划生成前采集实际状态|
|`POST /remote/v1/observations`|受认证执行器报告有界事实；普通人类 Hub API 不提供此入口|
|`POST /remote/v1/poll`|完整不可变计划、Manifest、批准及原 Operation，或明确等待原因|
|`POST /remote/v1/sample`|绑定 nonce、两端身份、通道和纪元的原始样本；同 nonce 重投不生成新鲜样本|
|`POST /remote/v1/permits`|重查当前批准/权限/原设备凭据、时间、前序事实、实际状态和资源，签发具名许可|
|`POST /remote/v1/results`|追加步骤投影、业务事件和 Outbox；未知保留 active 绑定|
| `POST /remote/v1/closeouts` | 当前安装通道追加原身份封闭/停止/磁盘保留回执（支持首次安装及非首次安装 `environment_revision >= 1` 仅归档阶段中断受控收尾）；人类确认前不释放 Hub 绑定 |
| `GET /remote/v1/artifacts/{operation}/{storage_id}` | 仅流式传输原计划内的已验证归档，支持标准 HTTP `Range` 断点续传（`206 Partial Content` / `416` 越界拒绝），不接受宿主路径 |

执行器使用独立 `chra1_` 不透明 token，不能混用人类 DeviceSession。维护角色通过 `enroll_remote` 登记
摘要、项目/目标/安装、期限与撤销状态；token 值只放目标私有文件。worker 只有凭据锁列的更新权，
不能改凭据/范围/期限/撤销。新表分别保存维护凭据和不可变样本/许可/结果，API 角色不能写执行事实。
HTTPS 和证书验证为必需，仅 loopback 允许 HTTP 调试。禁止重定向、URL 凭据和关闭证书验证；
正文/响应有界，拒绝时不回显输入、异常、数据库诊断或秘密。

### 1.1 根据远端响应处置

Remote Agent 的维护输出包含 `status`。识别到通道拒绝或原计划等待原因时，还会给出固定的 `code` 和 `action`。例如 `remote_previous_execution_unresolved` 对应 `reconcile_original`。按下表处理后，再决定原操作能否继续。

| `action` | 典型 `code` | 维护动作 |
|---|---|---|
| `check_registration` | `remote_authentication_failed`、`remote_executor_stale`、`delivery_target_unavailable` | 有权维护者核对当前安装的凭据、目标绑定和进程输出的实例标识、代次。登记生效前封闭新步骤。 |
| `correct_request` | `remote_request_invalid`、`remote_message_too_large` | 修正输入或配对 Hub 与 Remote Agent 版本后再提交。保留原操作身份。 |
| `reconcile_original` | `remote_gate_unavailable`、`remote_plan_digest_mismatch`、`remote_previous_execution_unresolved` | 核对当前计时纪元、在线样本、批准的计划摘要及原步骤账本。步骤已有 intent 时使用下文的 `--reconcile-operation` 补报。数据库迁移还须核对实际修订及后置条件。 |
| `reconnect` | `remote_channel_unavailable`、`remote_connection_unavailable`、`remote_archive_transfer_unknown` | 恢复连接后按原身份查询或补报。已开始的步骤只取原结果。 |
| `check_protocol` | `remote_response_invalid`、`remote_response_too_large` | 核对通道端点、代理及版本。客户端将未知正文、不匹配的确认和超限 JSON 收为固定诊断。 |

HTTP 200 的观察、步骤结果和封闭回执均须匹配提交摘要。步骤结果还须匹配原状态，封闭回执须得到 `received`。封闭回执已在本地落盘但没有匹配确认时，维护输出为 `closeout_delivery_pending`，附原回执和摘要。使用原命令补报即可。

常驻进程首次等待目标或实例登记时，每轮只查绑定并保留已打印的实例标识。已批准计划过期或等待原执行核对时，常驻进程显示 `waiting_authorization`，继续轮询后续可用计划。写请求遭拒且需要维护者介入时，进程输出动作后退出。`--once` 始终只推进一轮。

## 2. 维护、SSH 自动引导与重启换代

先按 [Hub 入口](p1-hub.md) 准备同版库或通过 `./scripts/cloudhelm.sh up`（`CLOUDHELM_PROFILE=L3`）拉起含 `remote_http` 的运行栈；旧安装可使用 `python -m database.manage upgrade` 受控线性升级。
维护配置 `CLOUDHELM_REMOTE_ARTIFACT_ROOT` 指向满足 ArtifactStore 所有权/私有权限的真实归档存储，未配置时归档入口不可用。

独立打包、查询目标与重启换代维护 CLI 位于 [`modules/delivery/remote_cli.py`](../../modules/delivery/remote_cli.py)：

```bash
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli build-bundle
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli list-targets --project-id <project_id>
```

具备 `project.manage` 权限的用户可在 Windows Desktop「远端节点」页或经专用秘密路由探测并初装目标（`POST /api/projects/{id}/targets/ssh-probe`、`POST /api/projects/{id}/targets/bootstrap-ssh`）。Hub 打包 `remote-agent`，核对 SHA-256 主机指纹，经系统 `ssh`/`scp` 安装有界存储、systemd slice、专属 `dockerd` 和 `0600` 配置。支持直连 HTTPS 和受限 SSH 反向隧道。SSH 只用于获准的引导及维护，日常执行经 `/remote/v1`。

Remote Agent 进程重启后，使用同版 Agent 和 `POST /api/projects/{id}/targets/{target_id}/reconcile-executor`。请求绑定已登记的 `expected_installation_id`、`expected_generation` 和核验过的主机指纹。Hub 拒绝未收尾操作，并在换代中暂停该目标领取新步骤；远端确认旧进程已停，写入固定下一代次并从当前 systemd 进程核对代次和实例，Hub 据此一起登记。远端已切换而 Hub 尚未登记时，用原安装、原代次和相同请求重提；只核对该次切换。旧包不能提供当前进程的换代证据时，先更新同版 Agent。CLI 的 `build-bundle` 和 `list-targets` 供准备及查询。

手动启动 `remote_http` facade（`modules.delivery.remote_http:create_app` 已收敛为单 `control` 连接池，不建额外 `normal` 池）：

```bash
uv run --locked --offline --no-sync uvicorn modules.delivery.remote_http:create_app \
  --factory --host 127.0.0.1 --port 58110 --no-access-log
```

目标需要锁定的 Python 3.12 工程环境、Docker Engine、systemd/cgroup v2、专属有界文件系统和私有凭据文件。SSH 引导用独立通道完成 sudo 认证，安装脚本从原标准输入执行；错误密码会在脚本启动前失败。安装保存 systemd 实际分配的 `ControlGroup`，部署准入核对 Agent、专属 `dockerd` 及有限的 CPU、内存和 PID 上限。
SSH 只承担获授权引导/诊断，不成为日常通道。目标配置为服务 UID 所有的 `0600` 普通文件，拒绝符号链接。
以下仅为结构示例，容量与路径不构成实际预留证明；真实秘密经独立受控通道提供：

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

维护入口先准备真实执行组：Agent、命令、专用 Docker daemon、容器均处于同一有界 cgroup；账本、暂存、
Docker root、业务卷和日志均处于同一专属有界挂载。执行器实际核对内核硬限、daemon/自身归属、挂载容量和
Docker root；硬限超过占账即拒绝。Hub 按真实 installation 串行核算各项目绑定，未知替换保留新旧配置逐维较大值。
成功后的业务占用继续保留。本入口不自动迁移现有 Docker root、分区或修改其他项目的资源组。

初次安装显式建立账本，之后不再带初始化开关：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --initialize-ledger --once
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

进程启动生成新 executor_instance，需核对实际账本/进程后由维护入口登记，不复用旧进程的启动身份。
尚未生成任何部署计划时，维护方确认旧进程已退出、目标仍为空，再在原绑定下登记下一代执行器。
收到 `remote_observation_stale` 时，常驻进程等待下一次重新采集，不重投旧观察；一次性命令仍只运行一轮。
最后一条命令只查询/补报原步骤，不启动下一步。自动接管、重新登记和完整恢复仍受后续恢复工作包约束；
换身份或计划不释放旧冲突占用，账本缺失也不被解释成新空安装。

同一常驻进程向 Hub 上报步骤结果时若失去确认，下一轮会先按原 Operation 补报本地账本中的步骤。即使 Hub 已收齐结果、普通轮询中已看不到该计划，也能完成本地账本。若进程已重启，维护者从原批准记录取得 Operation ID，使用上述 `--reconcile-operation` 命令核对。迁移得到 `unknown` 时，先查交付库中的原操作、实际修订和后置条件，再处理之后的步骤。

归档准备使用独立 Linux 进程组和计划内的步骤总时限，覆盖下载、OCI 核验/解包、classic 转换、
Docker CLI 调用及完成凭据写入；持续缓慢响应不刷新截止窗口。子进程独立重建 HTTP 客户端和资源配置，
与主进程的时钟看门狗线程及既有计时器分离。截止时终止本地进程组并等待退出，保留部分归档和原步骤意图；
Docker daemon 的结果仍须核对，内核不可中断 I/O 也可能延迟本地退出，不能据此提前报告安全停止。

传输中断时，同一步骤在原截止前按短退避从已确认的本地字节偏移发送 `Range`，每个归档最多请求三次。归档收齐后核对整个 SHA-256、OCI 内容和层。新操作可从同一绑定最近一次成功部署的回执和归档核对后复用字节，并保留自己的归档证据。只有归档及专属 Docker 镜像的身份、平台和层均匹配时，才可跳过加载。缺少归档证据时重新下载并核验。

受监督归档执行器仅在全部物理调用成功后落盘绑定原 Operation、计划及步骤摘要的完成凭据。
`Backend.query` 对归档及镜像执行只读核验，缺凭据、部分文件、身份不符或 daemon 不可查询时保持 unknown，
不重传、不加载、不清理残留。`--reconcile-operation` 还会写本地核对事实并向 Hub 补报，整个命令不是只读；
只有全部原步骤均成功且补报确认后才完成本地账本。原结果回执可以原样重投，旧 unknown 不覆盖同一执行身份的已知终态。
旧部分归档没有完成凭据时不自动取得成功或释放资格；旧备份也不因此获得普通 worker 执行资格。
本轮定向方法及 P1/P2 的实际门禁见 [P1 出口核对](../acceptance/p1/exit-review.md)。

### 2.1 首次安装进入运行前的原身份收尾

源码 `0.9.0` 提供范围有限的维护入口，具体规则见[实施约定](../implementation/p1-archive-closeout.md)。
它只支持原起始修订为 0 且为空、未出现 `artifact_prepare` 之后步骤意图的操作。
原账本必须完整，维护人员先准备原安装同一有界挂载；本命令不挂载文件系统、不停止或启动 daemon、不删除文件。
若原文件系统尚未挂载，命令会保留封闭及绑定占用并拒绝形成物理回执。

在私有配置的 `resources` 中增加 `closeout_docker_root` 和 `closeout_daemon_unit`，分别指定原专属 Docker root 和 systemd service。
执行器要求该 service 的固定 `ExecStart` 使用绝对 `dockerd` 路径，并显式绑定相同的 `--data-root` / `--pidfile`；
原单元的 Slice 也须匹配 cgroup_parent。只在内存解析必需路径，不输出完整参数或读取 daemon 配置。
系统进程必须可完整观测；存在无法排除归属的 dockerd/containerd、运行容器/业务卷或未核实边界时拒绝。

在已核对的独立 Docker/containerd 布局中，可在维护 resources 显式提供 `closeout_unrelated_docker_socket`。
维护入口只读核对实际 socket/监听 fd、有效 Docker root、containerd metadata fd、shim cwd 和卷来源，
确认这些进程与原有界文件系统、backing 和专属 cgroup 无关联后才排除；未配置或归属不清仍拒绝。
该分支只支持已记录的单 dockerd/containerd 与 moby shim 布局，不停止其他项目，也不放开普通启动。
原 Docker volumes 内仅接受已知 `metadata.db` 及与同一有界文件系统设备精确匹配的 `backingFsBlockDev` 元数据；
其他目录项仍按未知运行对象阻断。

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --closeout-operation ORIGINAL_OPERATION_ID
```

此命令会在原 binding 锁内显式升级旧 SQLite 并写永久封闭，不能与 `--initialize-ledger`、`--once` 或 `--reconcile-operation` 混用。
触发器同时阻止旧程序重新插入该操作的 grant/step；取证失败不会恢复旧启动权。
成功后输出同一不可变 `receipt` 及 `receipt_digest`。`closeout_delivery_pending` 表示本地已固定回执、Hub 尚未确认；
同命令重试只重发原回执。`closeout_received` 只表示 Hub 已接收，仍须按[交付 API](p1-delivery.md)由当前有权人类确认收尾。
原 unknown 步骤保持不变，8GiB 等原磁盘额度仍按实际绑定保留；此命令不授予新部署或本机应急权限。

### 2.2 WSL 到独立目标的受控验证连接

WSL 的 `127.0.0.1` 属于 WSL 网络命名空间。Windows SSH 发起反向转发时，不能假定其
`127.0.0.1` 一定能抵达该监听器。先核对 WSL `eth0` 的实际地址，将 HTTPS facade 绑定该地址，
再由 Windows SSH 显式转发到它；目标只监听自己的 loopback，例如：

```powershell
ssh -N -o ExitOnForwardFailure=yes -R 127.0.0.1:58112:<WSL_ETH0_IP>:58111 <已授权目标>
```

目标仍使用 `https://127.0.0.1:58112`，核验匹配该名称的受控证书，并从私有文件提供执行器凭据。
这条 SSH 路由只用于已授权的隔离开发验证；HTTPS、执行器认证和步骤门禁仍由产品通道独立执行，
不构成正式网络安装方案。连接、身份认证、计划批准和物理完成分别核对。

历史固定组合的受控采集器另保存目标原始 UTC 时间和已认证 Hub 响应时间。响应先于实际状态采集，
其保守时刻用作本次观察的采集起点；只接受 RAW 计时下往返小于 2 秒、响应至采集小于 5 秒的输入，
保留逐条时间审计。Hub 的 60 秒新鲜度规则不变，不调整任何主机的系统时间。
该采集器属于本次固定输入，未接入通用 CLI；不据此宣称任意机器时差或网络条件都受支持。

## 3. 时间与本地启动门禁

默认 Hub 与 Remote Agent 使用 Linux `CLOCK_BOOTTIME` 和 `hub-monotonic-us-v2`，通过受认证通道
采集当前样本。按 [D04 §8.2.1](../design/04-release-deployment.md#821-许可时间协议)计算完整往返
及计时余量，最长 30 秒许可、2 秒不确定度和 60 秒样本龄不变。无需安装签名宿主见证或提供硬件证明文件。
过期等号拒绝；原 grant 和最多 5 秒的首次接受窗口持久保存，重投和续样不重开窗口。
进程重启使用新纪元；计时回拨关闭当前实例。Linux 休眠时间计入经过时间。

在原版本核对并收束旧操作后，将 Hub 和 Remote Agent 同版切换。普通部署入口只处理 v2 样本和许可，
不读取旧时域证明字段。预览撤销继续使用自己的受审输入。
本地绑定锁内完成当前许可、不可变接受、实际状态/维护/资源核对、intent 持久化及实际调用前窗口复核。
已有 intent 只查原结果；失联、未知前序、未封闭旧许可或维护门禁均不启动新步骤。
已运行的有限步骤按安全边界收束，不因许可过期杀迁移，不自动回滚或启用本机应急。

## 4. 固定物理适配与证据边界

执行器从 Manifest/配置重新构造配方和全部步骤输入，任何偏离或未知类型/版本都拒绝。
受限 Compose 规格映射为固定 Docker Engine 请求，不接受任意宿主 shell，也不扩大字段支持。

- 归档在下载前优先核查专属 `dockerd` 本地是否已存在精确匹配 `manifest_digest`/`config_digest` 的镜像（命中直接 `docker tag` 复用跳过重复传输与解包）；未命中时支持 `.tar.part` 经 HTTP `Range` 断点续传并全量校验 archive/manifest/config/platform、解压层字节与并存空间；classic 模式受控转换，containerd 模式保留 manifest 身份；加载后核对 loaded image ID 和 RootFS diff_ids，禁止 pull/build。
- 只解析声明参数与 secret 版本引用；动态按 Release 推导服务角色集、启动/探针顺序与线性 Alembic 迁移链（支持 PostgreSQL 16.13+ 及自定义 `0003_*` 等增量修订；参照项目继续强制核验 `notes` 表与索引约束）。秘密仅执行层私下注入，不进计划、SQLite、事件、日志或回报。
- 固定 PostgreSQL 16.13、Alembic 1.20.0 和已审查脚本，按实例取得原身份 session advisory lock；
  DDL、版本和成功账本单事务提交。锁等待 5 秒、语句 300 秒、步骤 600 秒，固定 schema/data/application 三组后置。
- 服务更新只操作 namespace 内的具名服务/网络/卷，保留明确硬限、日志限额和 `unless-stopped`；
  启动就绪后核验至少 30 秒连续健康窗口。未知立即停止后续步骤并保留占用。
- Hub 仅投影受认证账本事实；全部步骤和最后健康窗口齐全才显示 `succeeded`。accepted、DBOS 返回、退出码或
  单个容器 running 都不单独证明部署成功。

迁移丢回执先按原 operation/input digest 查数据库成功账本、实际 Alembic head、schema 和应用只读查询。
单事务已经证明的数据保持事实不因后续合法业务写入而失效。查无完整记录、异摘要、失联、原进程/锁未核清或
后置不满足均保留 unknown，不重放、不 downgrade。当前支持固定新安装和同版 schema 核对；已有数据的
`0001 → 0002` 独立升级仍待备份恢复/兼容证据，不因脚本存在而开放。

业务依赖目标 Docker 和容器 restart policy，不调用 Hub/DBOS，也不在每次应用重启重复迁移。
完整业务离线、整机/Remote Agent 重启、独立重装、保留卷卸载及真实 4 核 8GB 容量须分别实测。
本轮独立目标方法仅验证数据库迁移适配和专属数据库容器重启，不证明这些完整出口。
