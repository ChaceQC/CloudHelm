# Remote Agent 部署执行器说明

Remote Agent 运行在目标 Linux 主机上，主动连接 Hub 拉取获批的部署计划、重启与备份任务，在本地完成容器编排、迁移、探针采样与日志采集。Hub 初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)，各部署模式验证状态见[支持矩阵](../acceptance/support-matrix.md)。

## 1. 通道职责与接口清单

Hub 侧通道由 `modules.delivery.remote_http:create_app` 提供，使用 `cloudhelm_worker` 角色的独立 `remote` 业务连接池（4 连接）与 `dbos_client` 连接池（2 连接），不占用 Worker 的 `control` 连接池，也不额外启动 DBOS Worker（连接池分配见[Hub 开发与维护](hub.md#1-环境准备与一键运行栈)）。Remote Agent 使用独立的 `chra1_` 不透明令牌认证（与用户登录会话隔离），明文仅保存在目标机私有文件中；通道强制 HTTPS 与证书校验（仅本机回环允许 HTTP 调试），单条请求体上限 512 KiB。

完整 OpenAPI 定义见 [remote.json](../../packages/contracts/openapi/remote.json)（协议版本 `0.16.0`，共 23 条路径，路由前缀 `/remote/v1`）：

| 入口 | 用途 |
| --- | --- |
| `POST /remote/v1/bindings` | 返回当前节点下全部环境绑定、Hub 数据库 UTC 时间 `hub_time` 及按到期时间排序的本批机内探针列表 `probes`（每批最多 64 条，并返回 `has_more_probes`）；每条 `ProbeJob` 携带计划采样时间 `scheduled_at` 与有效期 `expires_at` |
| `POST /remote/v1/observations` | 上报各环境容器状态（含真实挂载源、只读权限位与内容 SHA-256 核对结果）与运行现场 |
| `POST /remote/v1/probes/reports`、`/evidence` | 由 `services/remote-agent/probes.py` 后台并发工作器按环境隔离执行机内探针并自动跳过过期作业，通过独立通道异步上报探针结果与脱敏日志/指标采证，不阻塞停止命令和控制轮询 |
| `POST /remote/v1/poll` | 按 `kind` 判别字段分派获批的部署计划、服务重启、在线备份或数据还原作业（本机应急交还未确认前暂停派发） |
| `POST /remote/v1/sample` | 获取绑定 `nonce` 与计时纪元的在线时间样本（同 `nonce` 重发不刷新） |
| `POST /remote/v1/permits` | 复验批准、权限、时间样本、前序结果与节点状态后签发单步启动许可 |
| `POST /remote/v1/operations/{operation_id}/status` | 节点重连后查询 Hub 上该操作的当前状态；仅在 Hub 确认未发许可且已终止时调用 `discard_unissued` 清理本地 `active` 记录 |
| `POST /remote/v1/operations/{operation_id}/bundle-inputs` | 凭有效许可按步骤与服务最小化拉取密钥、配置文件和仓库凭据（拒绝 `runtime_input_check`/`health_verify`，`artifact_prepare` 仅发仓库凭据，`service_update` 按目标服务与声明槽位下发；响应上限 4 MiB） |
| `GET /remote/v1/artifacts/{operation}/{storage_id}` | 流式下载计划内已校验的 OCI 制品归档，支持 HTTP `Range` 断点续传（`206` / 越界 `416`） |
| `POST /remote/v1/results` | 上报步骤执行结果；遇到 `unknown` 时保持环境占用，已结束操作收到的迟到回报仅归档事件 `deployment.late_step_archived` 不覆盖结果表 |
| `POST /remote/v1/restarts/permits`、`/restarts/results` | 领取按服务重启在线许可并上报重启结果 |
| `POST /remote/v1/backups/permits`、`/backups/results` | 领取在线加密备份许可并上报备份结果与文件摘要 |
| `POST /remote/v1/restores/permits`、`/restores/results` | 领取数据恢复在线许可并上报恢复结果（中断出现部分覆盖时回报 `status="unknown"`、`partial_overwrite=True` 与受影响清单） |
| `POST /remote/v1/stop-requests`、`/stops` | 查询已受理的停止请求并上报各步骤实际停止状态 |
| `POST /remote/v1/closeouts` | 上报迁移前中断的首装/升级清理记录与保留磁盘占用 |
| `POST /remote/v1/emergency/{reports,decision,receipts}` | 上报本机应急恢复记录、拉取管理员交还控制权决定并提交解锁确认记录 |

### 常见远端错误处置

Remote Agent 日志打印 `status`、`code` 和处理建议 `action`：

| `action` | 常见 `code` | 处理方式 |
| --- | --- | --- |
| `check_registration` | `remote_authentication_failed`、`remote_executor_stale`、`delivery_target_unavailable` | 核对安装令牌、目标绑定及进程实例 ID 与 `generation`；重新登记前不启动新步骤 |
| `correct_request` | `remote_request_invalid`、`remote_message_too_large` | 对齐 Hub 与 Remote Agent 软件版本，修正参数并保留原 `operation_id` |
| `reconcile_original` | `remote_gate_unavailable`、`remote_plan_digest_mismatch`、`remote_previous_execution_unresolved` | 核对时间样本、计划摘要与本地账本；已有意图时用 `--reconcile-operation` 补报 |
| `reconnect` | `remote_channel_unavailable`、`remote_connection_unavailable`、`remote_archive_transfer_unknown` | 恢复网络后按原 `operation_id` 查询或补报，已启动步骤不重跑 |
| `check_protocol` | `remote_response_invalid`、`remote_response_too_large` | 检查通道地址、反代配置与软件版本 |

## 2. 单机多环境、SSH 引导与重启重新登记

### 单机多环境隔离

同一台目标机上的单个 Remote Agent 支持同时托管多个环境绑定（不同项目或同一项目的开发/预发/生产环境）：

- **命名空间隔离**：每个环境绑定分配唯一 `namespace`，容器名、业务网络（`<namespace>-<net>`）和数据卷（`<namespace>-<vol>`）均按命名空间隔离。
- **独立回环端口**：`services/remote-agent/loopback.py` 按环境绑定管理 0 个、1 个或多个端口的本地回环转发，并校验宿主机端口不与现有进程或其他环境冲突。
- **共享宿主配额**：Hub 在 `modules/delivery/remote_capacity.py` 中统一核算同一 `physical_host_id` 下全部 Runner 与已部署环境的内存、CPU、磁盘与进程数占用，确保单机总占用不超过宿主机与安装的容量上限。

### SSH 自动引导安装

打包与查询命令位于 [remote_cli.py](../../modules/delivery/remote_cli.py)：

```bash
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli build-bundle
uv run --locked --offline --no-sync python -m modules.delivery.remote_cli list-targets --project-id <project_id>
```

具备 `project.manage` 权限的用户可在 Desktop「发布与环境 → 服务器节点」点击「接入新节点」（对应 `POST /api/projects/{id}/targets/ssh-probe` 与 `/bootstrap-ssh`），核对目标机 SSH 主机 SHA-256 指纹后自动部署限额文件系统、systemd slice、专属 `dockerd` 与 `0600` 配置文件，支持直连 HTTPS 和 SSH 反向隧道（反向隧道同时用于 Desktop「打开已部署应用」）。

应用的环境变量密钥、机密文件和环境配置文件均由 Hub 托管。Remote Agent 在停容器前凭步级许可通过 `bundle-inputs` 按步骤与服务最小化拉取并校验 SHA-256：机密文件严格以 `0400`/`0440` 权限落盘并核对容器运行属主，属主设置失败直接报错停止；机密与配置文件均只读 bind 挂载到容器，断网重启复用本地副本，旧配置副本确认不再使用后安全清理。

### 启动、补报与重启后重新登记

`remote.json` 只保存通道地址、认证 `token_file`、CA 证书、状态目录、Docker socket、容量上限和资源挂载点。首次初始化账本需加 `--initialize-ledger`，后续常驻运行不再携带该参数：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --initialize-ledger --once
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

Remote Agent 启动后优先向 Hub 核对并补报本地未确认的原操作（未发许可且 Hub 已终止时自动 `discard_unissued` 释放占坑；已发许可但响应丢失时保留记录核对），本机应急交还未确认前暂停普通部署与维护派发。每次启动生成新的 `executor_instance`，若重启后出现 `remote_executor_stale`：

1. **补报在途操作**：有未结束部署时先按[恢复手册](recovery.md)补报已执行步骤；若有未启动步骤，由审批人申请取消并用 `--reconcile-operation` 上报停止结果。迁移前归档中断按第 2.1 节清理。
2. **重新登记节点**：由项目管理者在 Desktop 选择「重启后重新登记节点」（或调用 `POST /api/projects/{id}/targets/{target_id}/reconcile-executor`），传入 `expected_installation_id`、`expected_generation` 与主机指纹。系统确认旧进程停止、账本无未决冲突后递增 `generation` 并重启服务，待新实例上报后再推进后续计划。

### 2.1 迁移前中断的首装与升级清理

归档阶段中断或已确认停止且仅完成参数检查时，在配置 `resources` 补充 `closeout_docker_root` 与 `closeout_daemon_unit` 后运行：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --closeout-operation ORIGINAL_OPERATION_ID
```

该命令在锁内写入不可逆的清理作废记录，同时支持 `archive` 与 `registry` 模式、无库静态站、自定义服务名、一次性初始化容器与二次首装失败清理，并核对拉取进程、临时文件与全部已发许可（首装要求修订为 0 且无残留容器/卷、专用 Docker 已停；升级要求原服务和数据库完好无损）。上报返回 `closeout_received` 后，由审批人在 Hub 确认解锁；若服务已进入迁移或部分更新，改用[恢复计划](recovery.md)。

### 2.2 同机只读归档交接

当独立开发 Runner 与 Remote Agent 位于同一宿主机时，使用 `bash scripts/cloudhelm.sh --profile L3 connect-runner` 接入节点会自动为 Remote Agent 生成只读归档 drop-in（`node-artifacts.conf`）并完成 Hub 绑定（参数用法见[独立 Runner 说明](independent-runner.md#使用-connect-runner-接入同机构建节点)）。手工部署时，可在对应 `cloudhelm-remote-agent-<target_slug>.service.d/node-artifacts.conf` 中配置登记好的归档库 ID 与只读目录，避免重复经 Hub 网络下载镜像归档：

```ini
[Unit]
After=cloudhelm-<runner_name>-host.service
[Service]
BindReadOnlyPaths=/var/lib/cloudhelm-runner/<runner_name>/development-storage/<storage_id>/data/archive/artifacts
Environment=CLOUDHELM_NODE_ARTIFACT_ROOT=/var/lib/cloudhelm-runner/<runner_name>/development-storage/<storage_id>/data/archive/artifacts
Environment=CLOUDHELM_ARCHIVE_STORE_ID=<archive_store_id>
```

节点在 `artifact_prepare` 阶段核对 `archive_store_id`、只读权限、普通文件类型（拒绝符号链接/FIFO）、OCI 摘要与磁盘余量后复制到私有工作目录；若专属 `dockerd` 已有匹配镜像（ID、平台和各层 `diff_ids` 一致），直接打本地标签。可用以下测试脚本离线校验交接规则：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.node_artifact_handoff
```

## 3. 计时协议与步骤许可校验

- **状态上报校时**：节点每轮记录 `bindings` 返回的 `hub_time` 与本机 `CLOCK_BOOTTIME`，据此计算本次观测、探针和步骤结果的时间戳。Hub 拒绝超前超过 2 秒或已过期超过 60 秒的上报，不修改目标机系统时间。
- **步级在线许可**：启动部署步骤前使用 `CLOCK_BOOTTIME` 与 `hub-monotonic-us-v2` 协议获取时间样本（最长 30 秒许可、最大 2 秒半区间、60 秒样本有效期、5 秒首次启动窗口）。每步执行前在本地锁内依次校验许可、写入接受记录、核对维护锁定与物理资源、落盘步骤意图；已有意图的步骤只查原结果，时钟回拨或失联时立即停止启动新步骤，不强杀已运行的迁移。

## 4. 通用多服务执行、迁移、监控与在线备份

### 通用多服务 Compose（29 个服务字段）

Remote Agent 按 `cloudhelm.compose-r3` 规范编排任意多服务项目（支持 29 个核心安全服务字段：`image`、`environment`、`networks`、`volumes`、`ports`、`expose`、`command`、`restart`、`healthcheck`、`depends_on`、`read_only`、`tmpfs`、`mem_limit`、`cpus`、`pids_limit`、`deploy`、`shm_size`、`user`、`working_dir`、`entrypoint`、`dns_opt`、`extra_hosts`、`labels`、`init`、`ulimits`、`stop_grace_period`、`stop_signal`、`configs`、`logging`），按依赖拓扑（含 `service_started`、`service_healthy`、`service_completed_successfully`）顺序启动容器，并对所有声明字段、网络和只读挂载做 1:1 漂移比对。此外，Hub 在解析 Compose 前也支持将原生 `secrets` 转为托管文件密钥槽、将 `env_file` 转为配置提示（不读取宿主机本地文件）。

- **禁用隐式拉取与构建**：镜像只来自校验后的 OCI 归档，严格禁止 `docker pull` 与在线 `build`。
- **零端口与多端口健康核验**：有 HTTP/TCP 端口的服务在健康检查阶段校验接口可达性；无端口后台 Worker 与初始化容器通过容器状态与进程存活探针核验（`health_verify` 区分常驻必需服务与允许正常退出 `completed` 的初始化服务），详见[持续运维手册](operations.md)。
- **脱敏容器日志与后台并发探测**：`services/remote-agent/probes.py`（`AsyncProbeWorker`）按环境轮转隔离并发执行机内 HTTP/TCP 探测与日志指标采集（默认最多 4 个环境并发，单环境内最多 2 条探针并发），在领取和执行前按同步后的 Hub UTC 时间自动跳过超过 `expires_at` 的过期 `ProbeJob`，避免单个超时探针拖慢其他环境或阻塞停止请求；启动新步骤前仍同步核对现场。`services/remote-agent/evidence.py` 自动识别多路复用流与 `Tty=true` 容器，按 30 秒批次抓取真实日志并脱敏敏感凭据，保留完整排障堆栈。

### 数据库准备、线性 Alembic 与自定义迁移

- **数据库准备步骤（`database_prepare`）**：`services/remote-agent/database_prepare.py` 排在迁移步骤之前处理数据库初始化（`init`）与凭据轮换（`rotate`），实测 TCP 连通性与 Alembic 版本，避免迁移依赖尚未生效的账号密码。
- **线性 Alembic 与自定义迁移**：`services/remote-agent/migration.py` 支持两类数据库迁移模式，且兼容容器内数据库与外部托管数据库（允许 `postgresql`、`mysql`、`mariadb`、`sqlite`、`mssql`、`oracle`、`mongodb`、`redis`、`rediss` 连接串）：

1. **线性 Alembic 迁移链**：在隔离一次性迁移容器内按 Release 声明的线性版本链执行升级，核对实际数据库版本与后置检查。
2. **自定义迁移命令**：执行 `cloudhelm.project.json` 中 `migrations.command` 声明的任意框架迁移命令（如 Prisma、Flyway、Goose、Django 等），并通过 `migrations.version_command` 读取实际迁移版本号。

迁移结果不明（`unknown`）时暂停后续步骤，保留现场供人工核对，绝不盲目重放或自动降级。

### 在线加密备份与常规回滚

- **在线加密备份与还原**：由 `services/remote-agent/backups.py` 执行，备份与恢复均需先在线领取许可（`/backups/permits`、`/restores/permits`），按许可绑定的服务来源定位目标容器和卷。支持调用 `cloudhelm.project.json` 中 `backup.dump_command`/`restore_command` 导出或还原数据库，以及归档命名的持久化卷。备份文件以 `CHBK1` 分块 AEAD 格式加密（密钥读自 `CLOUDHELM_BACKUP_KEY_FILE`，未指定时自动在状态目录生成 `0600` 权限 `backup.key`），单份上限 4 GiB，执行前核对至少 64 MiB 可用空间。还原前必须精确匹配备份 SHA-256 摘要，不匹配返回 `restore_digest_mismatch`；还原过程逐卷/库持久化进度，中断导致部分覆盖时回报 `status="unknown"`、`partial_overwrite=True` 与受影响清单并阻止互斥操作。
- **常规回滚**：当 Hub 下发跳过前向迁移的回滚 `DeploymentPlan` 时，Remote Agent 按标准部署步骤切换镜像与配置并校验服务健康，不撤销既有数据库结构。完整备份与回滚操作流程见[备份与恢复](backup.md)与[持续运维手册](operations.md)。
