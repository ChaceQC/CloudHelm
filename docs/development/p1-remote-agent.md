# Remote Agent 开发说明与启动检查

Hub 初始化见 [Hub 开发说明](p1-hub.md#2-数据库初始化)。常规步骤使用认证在线时间采样和 Linux 单调时钟；独立主机和整机重启的实际覆盖范围见[支持矩阵](../acceptance/support-matrix.md)。

## 1. 通道和状态归属

`modules.delivery.remote_http:create_app` 是 Hub 侧的执行器通道，复用 `worker` 的限额 `control` 连接池，不再另起 DBOS worker。Remote Agent 主动上报节点状态、拉取完整部署计划和 `Operation`，在目标机本地按步骤推进；Hub 只管审批、签许可、收账本上报和汇总业务状态，不逐步远程下发命令。

路由前缀 `/remote/v1`，接口定义见 [remote-openapi.json](../../packages/contracts/p1/remote-openapi.json)：

| 入口 | 用途 |
|---|---|
| `POST /remote/v1/bindings` | 返回当前凭据所属项目、目标和安装的绑定，用于计划前采集状态 |
| `POST /remote/v1/observations` | 执行器上报限额节点状态（普通用户 API 不开放） |
| `POST /remote/v1/poll` | 拉取完整的只读计划、Manifest、批准和 `Operation`，或返回等待原因 |
| `POST /remote/v1/sample` | 返回绑定 nonce、两端 ID、通道和计时纪元的在线时间样本（同 nonce 重发不刷新） |
| `POST /remote/v1/permits` | 重查批准、权限、凭据、时间、前序和节点状态后签发步骤启动许可 |
| `POST /remote/v1/results` | 写入步骤结果、事件和 Outbox；遇未知状态保留 active 绑定 |
| `POST /remote/v1/closeouts` | 上报按原操作 ID 作废、停止和磁盘保留回执（支持首次安装及非首次 `environment_revision >= 1` 仅在归档阶段中断时的手动清理）；审批人确认前不解 Hub 绑定 |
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

Remote Agent 重启后，用同版 Agent 调 `POST /api/projects/{id}/targets/{target_id}/reconcile-executor` 重登记，传入 `expected_installation_id`、`expected_generation` 和核对过的主机指纹：Hub 会先拒绝有未结束操作的目标，暂停领取新步骤；远端确认旧进程已停后写入下一 `generation` 并重启，Hub 从运行中进程核实新 `(executor_instance, generation)` 后入库并恢复。如果远端已切好但 Hub 没写库，用原参数重试即可。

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

Agent、执行命令、专属 `dockerd` 和业务容器都在同一个限额 cgroup 里，本地账本、暂存、Docker root、业务卷和日志都在同一个限额挂载点里；启动前会实测核对内核硬限和归属，超限直接拒绝。

首次安装加 `--initialize-ledger` 建本地账本，之后正常启动不再带这个参数：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --initialize-ledger --once
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

每次起进程都会生成新的 `executor_instance`，核对完本地账本再由维护入口登记。常驻进程上报结果没收到确认时，下一轮会自动补报；进程重启后用 `--reconcile-operation` 按原 `operation_id` 补查补报（注意该命令会写本地核对记录并向 Hub 补报，不是纯只读，不会推进下一步）。

归档准备在独立 Linux 进程组里跑，受步骤总时限约束（含下载、OCI 校验、解包、格式转换、Docker 加载和写完成凭据，慢速传输不顺延）。超时杀整个进程组并留着部分下载和步骤意图；Docker daemon 结果另查。中断时可在截止前按字节偏移发 `Range` 续传（每归档最多重试 3 次），收齐后全量校验 SHA-256、OCI 和各层；与同绑定最近成功部署完全一致的本地镜像可直接复用。`Backend.query` 做只读核验，缺完成凭据、文件残缺或 daemon 查不到都保持 `unknown`，不自动重传或清理。

### 2.1 首次安装运行前按原操作 ID 收尾

源码 `0.9.0` 起提供手动清理与解锁命令（规则见 [实施说明](../implementation/p1-archive-closeout.md)），仅适用于起始修订 0、空环境、还没进入 `artifact_prepare` 之后步骤的操作。运行前原账本必须完整且已挂好原专属限额文件系统（命令不自动挂盘、不启停 daemon、不删文件）。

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

## 3. 计时协议与本地启动检查

Hub 与 Remote Agent 默认用 Linux `CLOCK_BOOTTIME` 和 `hub-monotonic-us-v2` 协议取在线样本，按 [D04 §8.2.1](../design/04-release-deployment.md#821-许可时间协议) 算往返区间和误差余量（最长 30 秒许可、2 秒最大半区间、60 秒样本有效期、5 秒首次启动窗口），不要求外部硬件时钟证明。进程重启切新纪元、时钟回拨立刻停启新步骤。

每步启动前，节点在本地锁内依次校验许可、存接受记录、查现状/维护锁定/物理资源、落盘步骤 intent，真正调底层前再复核有效期。已有 intent 的步骤只查原结果；失联、前序不明、旧许可没作废或处于维护锁定时不启动新步骤，也不因许可过期强杀正在跑的迁移。

## 4. 部署适配器与执行限制

执行器按 Release Manifest 和环境配置本地重建步骤输入，把精简 Compose 映射成确定的 Docker Engine API 调用，不跑宿主 shell：

- **归档准备与镜像加载**：先查专属 `dockerd` 本地有没有完全匹配 `manifest_digest`/`config_digest` 的镜像，命中直接 `docker tag` 复用；否则 `.tar.part` + `Range` 续传并全量校验 archive、manifest、config、平台、层字节和并存空间，加载后核对 image ID 和 RootFS `diff_ids`，禁 `pull`/`build`。
- **配置与迁移链推导**：只解析声明的参数和 secret 引用；按 Release 推导服务顺序和线性 Alembic 链（支持 PostgreSQL 16.13+ 及自定义 `0003_*` 修订），密钥只在执行层私下注入。
- **数据库迁移**：PostgreSQL 16.13 + Alembic 1.20.0，拿绑定原 `operation_id` 的 session advisory lock，单事务提交 DDL、版本和成功账本记录（锁等待 5 秒、单语句 300 秒、整步 600 秒），跑完做 schema/data/application 三组后置检查。
- **服务更新与健康检查**：只动当前 namespace 里的服务、网络和卷，设硬限、日志上限和 `unless-stopped`，就绪后连续跑满 30 秒健康窗口；任一步进 `unknown` 立刻停后续步骤。

迁移丢了响应时，先按原 `operation_id` 和摘要查数据库成功账本、实际 Alembic head 和后置检查；查不清保持 `unknown`，不重跑也不 downgrade。部署完后业务容器靠目标机 Docker 自启维持运行，容器重启不重跑迁移。
