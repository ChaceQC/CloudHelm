# 共享宿主资源与 Runner 开发说明

本文对应的 P1 开发基线为源码 `0.9.0`、工作流应用 `cloudhelm-hub/0.7.0` 和业务迁移 `0010_p1_archive_closeout`（早期资源验证记录绑定 `0.5.0` / `0006_p1_3_resource_lifecycle`）。scratch 后端使用 `p1-resources-r1`，分维释放和工程专用后端使用 r2。新安装的迁移目标、环境、依赖和数据库角色见 [Hub 开发说明](p1-hub.md)，宿主查询读数见 [D01 验证记录](../acceptance/d01.md)，远端执行组的资源校验见 [Remote Agent 说明](p1-remote-agent.md)。

## 1. 注册与申请

基础设施维护者需在 Linux 原生文件系统中准备一份私有 JSON 配置文件（目录权限 `0700`、文件权限 `0600`、硬链接数为 1、不能是符号链接），格式须严格匹配 `modules.execution.cli.LocalRunnerConfiguration`，包含 `pool`、`runner` 和预定义 `argv`。该文件禁止存放密钥、数据库 URL 或业务数据；镜像必须预先加载并绑定精确的 image ID，`argv` 不接受任何用户命令或密钥。

`pool` 沿用 P0 `HostResourcePool` 中的宿主标识、资源预算、实测总容量、未知占用上界及核验记录引用，并锁定 Hub 实例标识（incarnation）和资源版本号（generation）。`runner` 绑定同一宿主和资源池、执行器标识、最大资源向量、CPU period、镜像与内置配方摘要以及节点能力记录。每台独立节点须单独实测登记，同一宿主上的全部 Runner 必须归入同一个池。普通字段不能通过重复注册修改；除下文列出的专用维护入口外，系统均拒绝原地重配。

开启预览槽需使用专用维护命令，不能通过直接改 JSON 绕过注册冲突。操作时先停止原 `ResourceHost`，保留原登记文件，再准备一份目标登记文件。目标文件仅允许做以下四处改动：将同一池的预算与实测容量、以及唯一 development Runner 最大资源向量中的 `preview_slots` 从 `0` 改为 `1`；将容量修订号加 1；更新本次实测的容量与 Runner 能力记录引用；指定由 root 管理的预览代理服务 cgroup。其余身份、资源向量、未知占用上界、存储和配方字段必须与原文件完全一致。

```bash
# 使用原 migrator 配置及两份私有登记文件；代理服务和原托管存储须先就绪。
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host enable-preview-slot \
  --registration-file <original-private-host-registration.json> \
  --preview-registration-file <target-private-host-registration.json>
```

命令执行时会依次获取原宿主启动锁、共享本地账本锁和 Hub 资源池行锁，并核对：Hub 与本地账本中所有未释放的配额占用在原操作 ID、摘要和资源向量上一致；存储占用和未知占用上界保持不变；内置配方、当前资源余量和代理 cgroup 全部满足条件。任一前置条件不满足即拒绝执行。

写入顺序为先提交本地 SQLite、再提交 Hub 数据库，两库间不构成原子事务。如果执行结果不明，应保持服务关闭，并用完全相同的原文件和目标文件重试——命令会自动识别当前值、核对配额占用并完成恢复；两端已一致时返回 `already_registered`。成功后改用目标文件启动原 `ResourceHost`，旧文件不再用于启动。该操作仅完成预览槽配额登记，预览网络、时钟与人测流程需另行验证。

常规节点与 Runner 注册使用专用 `migrator` 角色执行：

```bash
# 使用专用 migrator 配置，仅注册已核验的池与 Runner。
$UV run --locked python -m modules.execution.cli register --registration-file /private/runner.json
```

申请资源调用 `POST /api/tasks/{task_id}/resource-reservations`，请求体为 `ReserveResourcesRequest`，要求持有当前有效会话、`operation.request` 权限和 `Idempotency-Key`。申请内容会锁定 Task 版本、控制/输入修订、UTC 截止时间、完整资源向量、预留/操作/资源组标识、目标池与执行器以及冲突键；摘要由 `resource_request_digest` 按规范 JSON 计算。返回 HTTP `202` 表示 Hub 已可靠记下预留，不代表执行器已受理或启动进程。查询占用状态调用 `GET /api/resource-reservations/{reservation_id}`（需 `resource.read` 权限）。

使用相同的 `Idempotency-Key` 和请求体重试可取回原请求回执；新请求禁止复用已释放的 Operation ID 或预留 ID。Hub 在同一宿主池锁内汇总 `reserved`、`active`、`releasing` 和 `orphaned` 四类分配，并结合池登记的未知占用上界核算余量。即使存储 owner 进程已停止，只要其磁盘占用尚未释放，同池其他 Runner 就不能再次预留同一份存储。存储标识按完整登记引用匹配，包含存储 ID、实例修订和用途。

## 2. 执行与状态核对

以下命令供执行器控制进程调用，运行在 `worker` 数据库角色下，不是提供给模型或沙箱的 shell 工具。父级 systemd 资源组由本机特权控制器管理，容器内工作负载以 UID 65534 运行。同机所有 Runner 必须共用同一个服务账户和本地账本目录，禁止通过复制账本来绕过容量限制。

```bash
$UV run --locked python -m modules.execution.cli accept --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli start --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli query --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli stop --registration-file /private/runner.json --reservation-id RESERVATION_ID
```

默认本地账本路径为 `/home/cloudhelm/.local/state/cloudhelm/resources/<observed-host-id>/`。CLI 只输出状态、标识、修订号、配额占用和标准错误分类，不打印配置内容。`register`、`query`、`accept` 不会拉取镜像或启动进程；执行 `start` 前会再次校验当前授权、Task 状态、截止时间、维护基线、节点能力及物理余量。

请求回执丢失时，应先 `query` 原预留 ID，禁止另建新操作 ID。处于 `unknown`、`orphaned`、`releasing` 状态的记录必须继续保留配额占用与冲突锁；`stop` 重试和状态核对沿用原绑定。即使容器或资源组意外找不到，也不能把“未找到”直接判定为未启动而关闭——它可能存在延迟创建。遇到账本丢失、注册冲突、未知磁盘占用或无法确认进程已停止时，应保留现场并暂停分配新资源，不要手动删除 SQLite 账本或资源组来腾出空间。

## 3. 支持范围与验证方式

scratch 后端仅运行预定义配置的只读根容器：默认断网、无宿主卷，`/work` 与 `/dev/shm` 的总字节硬限与父级 cgroup 的内存、PID、CPU 硬限同时生效。项目的构建、持久化数据和缓存使用下文单独登记的工程专用后端；其他写入路径必须先补齐适配并重新核验，不能挪用未登记的空闲容量。

早期 `check_resources` 中针对 PostgreSQL、SQLite 和 cgroup 的联调脚本及专用夹具已从当前分支移除。历史运行结果与适用范围保留在 [P1.3-01 记录](../acceptance/p1/p1-3-01.md)，原始 JSON 可在 Git 历史中查看，复现方式见 [取回历史方法](p0-seams.md#取回历史方法)。

当前决定契约测试保留了资源校验、未知占用调整和物理释放的纯函数逻辑检查，执行命令见 [精简验证入口](checks.md)（不运行真实容器、内核限额或同机竞争）。T-SIM-06 专项的前置条件、路径与兼容说明见 [实施说明](../implementation/t-sim-06-resources.md)，执行记录见 [进度](../../PROJECT_PROGRESS.md#2026-10-25源码简化专项-t-sim-06)。Compose 解析、s2413 独立主机、桌面端原生及人工验收均需按各自前置条件单独验证。

## 工程专用后端执行

新项目需显式创建 r3 规格存储：维护者在 WSL PID 1 的挂载命名空间中执行 `create-pool` 命令并加上 `--managed-docker` 参数，保留实测容量和安全余量记录。旧 backing 存储不原地修改登记；无法识别的历史引用继续保留或计入未知占用上界 `U`，不清理旧数据。

Root host 的私有配置文件对应 `HostConfiguration`，包含 `registrations` 数组。每项沿用 `pool` 与 `runner`，工程专用后端不接受 `argv`，且至少需登记两个 Runner：

- `linux-development-storage-r1`：r2 Runner，绑定真实 storage ref，仅声明磁盘 maximum；内置配方摘要由 `resource_storage.storage_recipe(ref)` 计算，不填写镜像。
- `linux-systemd-docker-development-r1`：同池同宿主的 r2 Runner，绑定同一 storage ref 及对应的 `storage_owner_reservation_id`；配方摘要由 `resource_development.development_recipe(ref, owner_id)` 计算，节点能力须覆盖整组资源向量。

容量、宿主标识、incarnation、版本号（generation）和 capability evidence 必须取自本机实测维护记录，不能复制其他机器的值。池内核算涵盖 backing 全额、瞬态磁盘额度、其他未释放分配以及未知占用上界 `U`。例如 4 GiB 的资源池会拒绝两个总硬上限达 5 GiB 的任务组合，不会把队列数量当作物理并发上限。

配置好数据库角色对应的密钥文件路径并切换到仓库根目录后，维护者使用锁定环境运行：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host register --registration-file <private-host-registration.json>
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host serve --registration-file <private-host-registration.json>
```

这两条均为 root 维护入口，必须与 PID 1 共享挂载命名空间，禁止让普通请求指定文件、命令或宿主目录。`resource_host` 只开放本机 Unix Socket 通道，HTTP 接口不接收物理执行回执。Root host 与本地账本本身的资源开销已计入预先扣除的平台预算。

给现有宿主追加专用构建存储时，先停止 `ResourceHost` 并核对所有在途执行。按上述步骤创建空的 r3 卷后，准备目标登记文件：保留已有 Runner，新增绑定新卷的一对存储 Runner 和构建 Runner；池配置仅追加这两个 Runner ID、将容量修订号加 1 并关联本次实测容量记录。原宿主标识、预算、未知占用上界和历史配额占用继续有效。

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host add-build-storage \
  --registration-file <original-private-host-registration.json> \
  --build-registration-file <target-private-host-registration.json>
```

该命令使用 `migrator` 角色和原宿主锁，比对 Hub 与本地账本，结合已有占用、未知占用上界、新 backing 全额以及一个构建组的资源上限核算可用容量。如果提交回执丢失，应保持宿主停止，并用同一对文件重新核对。登记成功后改用目标文件启动；正式执行时仍需通过资源校验为新卷全额预扣配额。通过回环 Runner 通道可在同一台 WSL 宿主上隔离构建存储，但两个执行器仍共享同一个物理资源池，验证结果仅适用于同机部署。

工程登记改用 `p1-engineering-registration-r2`，保留原 storage 和种子引用，并补充已登记的 `resource_runner_id`、`storage_runner_id` 和 `storage_owner_reservation_id`。API 与 worker 沿用原工程登记入口加载；构建和开发环境按稳定操作 ID 自动申请、下发和查询，缺少登记或存在未知旧占用时拒绝启动。旧的 r1 日志只用于查询、停止和状态核对。

复用同一托管 Docker daemon 时，所有活跃中、PID 非零或配置了自动重启的容器必须归属当前 cgroup；已停止、PID=0 且关闭自动重启的历史容器不占进程配额，但其磁盘仍计入原 backing owner。daemon、containerd 和当前资源组的内核硬限每次执行都会重新核对。Runner 读取本机容器列表时，必须保留 UID 1000 原有的本机附属组配置，切换用户的运行脚本不得丢弃这些组。

运行中调整资源配额调用 `POST /api/resource-reservations/{reservation_id}/adjustments`，请求体为 `ResourceAdjustment`，摘要由 `adjustment_digest` 计算。相同 ID 与摘要返回原结果，摘要不一致则拒绝。当前版本仅支持记录“配额不变”或拒绝原地修改；真正需要变更资源时，必须停止原执行、核对状态后以新操作 ID 重新申请。进程停止后 backing 仍全额占用磁盘配额；当前暂不支持自动 GC、在线扩缩容和完整宿主故障恢复。
