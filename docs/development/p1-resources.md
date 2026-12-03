# 共享宿主资源与 Runner 开发说明

本文的 P1 开发基线为 `0.9.0`、工作流应用 `cloudhelm-hub/0.7.0` 和业务迁移 `0010_p1_archive_closeout`。早期资源证据绑定 `0.5.0` / `0006_p1_3_resource_lifecycle`。scratch 使用 `p1-resources-r1`，分维释放和受管后端使用 r2。当前新安装的迁移目标、环境、依赖和数据库角色见 [Hub 开发说明](p1-hub.md)。宿主查询读数见 [D01 定向记录](../acceptance/d01.md)，远端执行组的准入见 [Remote Agent 说明](p1-remote-agent.md)。

## 1. 注册与申请

由基础设施维护者准备 Linux 原生文件系统中的私有 JSON（目录 0700、文件 0600、单链接、无符号链接），严格对应 `modules.execution.cli.LocalRunnerConfiguration`：`pool`、`runner` 和可信固定 `argv`。配置不存秘密、数据库 URL 或业务数据；镜像预先加载并绑定 image ID，argv 不接收用户命令或秘密。

`pool` 沿用 P0 `HostResourcePool` 的宿主、预算、实测总容量、未知占用上界与证据引用，再固定 Hub incarnation/资源代次。`runner` 绑定同一宿主/池、执行器身份、最大向量、CPU period、镜像/配方摘要和能力证据。每个实际独立节点单独核验；同宿主全部 Runner 必须列入同一池。普通注册值不能靠重复调用改变，除以下单用途入口外仍拒绝原地重配。

预览槽有一个单用途维护入口：先停止原 ResourceHost，保留原私有登记文件，另准备目标私有登记文件；目标仅将同一池预算与实测容量、唯一 development Runner 最大向量的 `preview_slots` 从 0 改为 1，容量修订递增一次，并更换绑定本次观察的容量及 Runner 能力证据引用。其余身份、资源向量、未知占用、存储和配方均不变；目标还需固定受 root 控制的实际预览代理服务 cgroup。不是通用重配，也不能用修改 JSON 绕过注册冲突。

```bash
# 使用原 migrator 配置及两份受保护登记；代理服务和原受管存储须先就绪。
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host enable-preview-slot \
  --registration-file <original-private-host-registration.json> \
  --preview-registration-file <target-private-host-registration.json>
```

命令取得原宿主启动锁、共享本地账本锁和 Hub 池行锁，要求两端全部未释放占账按原身份、摘要和向量一致，保留存储占账及未知上界，并检查固定配方、当前资源余量和代理 cgroup；任一前置不满足时拒绝。SQLite 先提交，Hub 再提交；两库不是原子事务。如结果不明，保持服务关闭，使用完全相同的原始和目标文件重试，入口会识别原值或目标值并核对占账后恢复；两端目标一致时返回 `already_registered`。成功后使用目标文件启动原 ResourceHost，旧文件不再用于服务启动。槽登记不代表预览网络、可信时钟、客户端或正式人测验收通过。

```bash
# 使用专用 migrator 配置，仅注册证据已核实的池与 Runner。
$UV run --locked python -m modules.execution.cli register --registration-file /private/runner.json
```

HTTP `POST /api/tasks/{task_id}/resource-reservations` 接受 `ReserveResourcesRequest`，需要真实当前会话、显式 `operation.request` 及 `Idempotency-Key`。申请固定 Task 版本、控制/输入修订、UTC 期限、完整资源向量、预留/操作/组身份、目标池/执行器和冲突键；摘要用 `resource_request_digest` 按规范 JSON 计算。HTTP 202 返回可靠预留，不表示已经接受、启动或完成。`GET /api/resource-reservations/{reservation_id}` 经当前 `resource.read` 返回占账状态。

重投时沿用原幂等键和请求可取回原命令回执。新命令不能重用已释放的 Operation ID 或预留 ID。Hub 在同一宿主池锁内计算 `reserved`、`active`、`releasing` 和 `orphaned` 分配，连同池登记的未知占用上界共同判断余量。存储 owner 即使已停止，只要仍有磁盘占账，同池另一个 Runner 就不能为同一份存储再预留。存储身份按完整登记引用匹配，包含存储 ID、实例修订和用途。

## 2. 受控执行与核对

下列命令属于可信执行器控制进程，使用 worker 数据库角色；不是提供给模型或沙箱的 shell 工具。父级 systemd 资源组需要明确的本机特权控制器；工作负载本身仍为 UID65534。所有同机 Runner 使用同一服务账户及本地账本目录，不复制账本规避容量。

```bash
$UV run --locked python -m modules.execution.cli accept --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli start --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli query --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli stop --registration-file /private/runner.json --reservation-id RESERVATION_ID
```

默认宿主账本在 `/home/cloudhelm/.local/state/cloudhelm/resources/<observed-host-id>/`。CLI 只输出状态、身份、修订、占账和固定错误分类，不输出配置值。注册/查询/接受不会拉取镜像或启动进程；start 再查当前授权、Task、期限、维护基线、能力与物理余量。

回执丢失先 query 原预留，不能创建第二个身份。unknown/orphaned/releasing 必须保留预算与冲突；stop 重试和核对沿用原绑定。容器或组意外消失仍可能有迟到创建，不能将单纯“未找到”改填为未启动封闭。账本丢失、注册冲突、未知磁盘或关闭无法确认时保留现场并停止新准入，不手工删除 SQLite 或原资源组来制造空闲。

## 3. 支持范围与定向方法

scratch 后端只执行配置固定、只读根、断网、无宿主卷的资源组；`/work` 与 `/dev/shm` 总字节硬限同时受父组内存/PID/CPU 硬限约束。固定工程的构建、持久数据和缓存使用下节单独登记的受管后端；其它写入路径须先补齐适配与重新核验，不共用未经登记的空闲额度。

历史 `check_resources` 的 PostgreSQL/SQLite/cgroup 整套方法及专用夹具已从当前分支删除。[P1.3-01 记录](../acceptance/p1/p1-3-01.md)保留实际结果与支持限制；原始 JSON 从 Git 查询，复现时按输入和方法绑定[独立检出](p0-seams.md#取回历史方法)。

当前决定契约检查保留资源准入、未知调整与物理释放的纯函数边界，命令见[精简验证入口](checks.md)；它不运行实际容器、内核限额或共享宿主竞争。T-SIM-06 的资源前置、路径和兼容边界见[实施说明](../implementation/t-sim-06-resources.md)，实际证据见[进度](../../PROJECT_PROGRESS.md#2026-10-25源码简化专项-t-sim-06)。Compose 解析、s2413/独立机器/原生和人工验收仍有各自前置。

## 受管工程执行

新工程使用显式创建的存储 r3：可信维护者在 WSL PID 1 的挂载命名空间执行原 `create-pool` 命令，增加 `--managed-docker`，保留实际容量与安全余量证据。旧 backing 不原地改登记；未知引用仍保留或计入 U，不清理旧数据。

Root host 的受保护 JSON 为 `HostConfiguration`，包含 `registrations` 数组。每项沿用 `pool` 与 `runner`；受管后端不接受 `argv`。至少登记两个 Runner：

- `linux-development-storage-r1`：r2 Runner、真实 storage ref、仅磁盘的 maximum，配方摘要由 `resource_storage.storage_recipe(ref)` 计算，不填写镜像。
- `linux-systemd-docker-development-r1`：同池/同宿主的 r2 Runner、同一 storage ref、固定 `storage_owner_reservation_id`，配方由 `resource_development.development_recipe(ref, owner_id)` 计算；能力须覆盖固定整组向量。

容量、宿主身份、incarnation、代次和 capability evidence 来自实际维护记录；不能复制其它机器的值。池内包括 backing 全额、瞬态磁盘额度、其它未释放分配和 U。4 GiB 池会拒绝两个总硬上限为 5 GiB 的组合，不把队列数量当物理并发。

在原受控数据库角色的秘密文件引用已配置、当前目录为仓库根后，维护者使用锁定环境运行：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host register --registration-file <private-host-registration.json>
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host serve --registration-file <private-host-registration.json>
```

两条均为明确的 root 维护入口，并须与 PID 1 共用挂载视图；不要让普通请求选择文件、命令或宿主目录。host 只开放固定本机 Unix 通道，HTTP 不接收物理回执。Root host 和控制账本的开销属于预先扣除的平台预算。

需要给现有宿主另配专用构建存储时，先停止 ResourceHost 并核对在途执行。按上述方式创建空的受管 r3 卷，然后准备目标登记：保留已有 Runner，追加绑定新卷的一对存储和构建 Runner；池只增加这两个 ID、推进一次容量修订并引用此次容量证据。原宿主、预算、未知上界及历史占账继续有效。

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host add-build-storage \
  --registration-file <original-private-host-registration.json> \
  --build-registration-file <target-private-host-registration.json>
```

此入口使用 migrator 角色和原宿主锁，比对 Hub 与本地账本，以旧占账、未知上界、新 backing 全额及一个构建组的上限核算可用容量。若提交回执丢失，维持宿主停止，用同一对文件重新核对。登记成功后使用目标文件启动；正式执行仍须经资源准入为新卷全额占账。回环 Runner 通道可在同一 WSL 宿主隔离构建存储，两个执行器仍共享原物理池，证据只适用于同机组合。

工程登记改用 `p1-engineering-registration-r2`，保留原 storage/种子引用，并填写已登记的 `resource_runner_id`、`storage_runner_id`、`storage_owner_reservation_id`。API/worker 沿原工程登记入口加载；构建和环境按稳定身份自动申请、投递并查询，缺少登记或未知旧占用时拒绝启动。旧 r1 日志只承接查询、停止和核对。

复用同一受管 daemon 内容时，活跃、PID 非零或配置了自动重启的容器须属于当前 cgroup；已停止、PID=0 且禁止自动重启的历史容器不占进程额度，其磁盘仍计入原 backing owner。daemon、containerd 及当前组的内核硬限额继续逐次核对。受信任 Runner 读取本机容器库存时，保留 UID 1000 原有的本机附属组配置，切换用户的私有运行方法不得遗漏这些组。

运行中调额使用新增 `POST /api/resource-reservations/{reservation_id}/adjustments`，正文为 `ResourceAdjustment`，摘要用 `adjustment_digest` 计算。相同 ID/摘要返回原结果，异输入拒绝。当前只允许记录“不变”或明确拒绝原地变更；真正更改资源须停止核对后用新身份申请。进程停止后 backing 仍全额占账，自动 GC、在线扩额及完整宿主故障恢复不在本后端的支持声明中。
