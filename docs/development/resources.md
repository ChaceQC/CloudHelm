# 共享宿主资源与 Runner 开发说明

同一物理机上的多个开发 Runner 与远端部署环境共享同一份宿主机物理容量池。首次安装请先按[Runner 资源账本手册](runner-ledger.md)运行一次 `initialize`，普通启动直接打开既有账本。契约定义见 [protocol.py](../../packages/contracts/execution/protocol.py) 与 [resources.py](../../packages/contracts/execution/resources.py)，设计规则见[共享宿主资源](../decisions/shared-host-resources.md)。

## 1. 协议版本、宿主池与 Runner 注册

scratch 后端使用 `resources-r1`，支持分维释放与工程持久化存储的后端使用 `resources-r2`（`linux-systemd-docker-development-r1` 与 `linux-development-storage-r1`）。工程主机登记契约使用 `engineering-registration-r2`。

维护者在 Linux 原生文件系统准备私有登记 JSON（目录 `0700`、文件 `0600`、硬链接数 1、禁止符号链接）：

- **资源池（`PoolRegistration`）**：绑定 `physical_host_id`、`host_resource_pool_id`、实测总容量、配置预算上限、未知占用上界 `U`、`hub_incarnation` 与 `resource_generation`。同机全部 Runner 与部署安装共用同一个 `physical_host_id`，通过数据库 `resource_pools` 行锁串行化并发资源扣减。
- **执行器（`RunnerRegistration`）**：绑定同一宿主池、`executor_instance_id`、目标平台（`linux/amd64` / `linux/arm64`）、单次最大资源向量、`cpu_period_us`、后端类型、存储引用 `storage`（`DevelopmentStorageRef`）、`storage_owner_reservation_id` 及可选 `archive_store_id`。

使用 `migrator` 角色向 Hub 注册池或 Runner：

```bash
# 注册仅部署或独立宿主资源池
uv run --locked python -m modules.execution.cli register-pool --registration-file /private/pool.json

# 注册单 Runner 配置
uv run --locked python -m modules.execution.cli register --registration-file /private/runner.json
```

工程专用主机（含托管 Docker 与持久化开发盘）由 root 维护进程在 PID 1 挂载命名空间登记并启动 Unix Socket 服务：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host register \
  --registration-file /private/host-registration.json
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host serve \
  --registration-file /private/host-registration.json
```

### 开启预览槽与追加构建存储

变更宿主机容量（如启用预览槽或追加专用构建存储盘）前，先停止原 `ResourceHost` 并确认两端未释放预留一致，保留原登记文件并准备目标登记文件（递增容量修订号）：

```bash
# 开启开发 Runner 的预览槽（preview_slots 0 -> 1）
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host enable-preview-slot \
  --registration-file /private/host-original.json \
  --preview-registration-file /private/host-preview.json

# 追加专用构建存储与构建 Runner
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host add-build-storage \
  --registration-file /private/host-original.json \
  --build-registration-file /private/host-build.json
```

命令依次获取宿主机启动锁、本地账本锁与 Hub 池行锁，先写本地账本再更新 Hub；若中途结果不明，保持服务停止并用相同两份文件重试。

## 2. 按 `operation_id` 预留与共享宿主配额核算

资源预留统一绑定到全局操作编号 `operation_id`（关联 `engineering_operations` 索引，支持任务工作区、开发/预览环境、构建、独立发布验证与部署等不同归属对象）：

1. **申请资源组**：发起操作的账号携带 `Idempotency-Key` 调用 `POST /api/operations/{operation_id}/resource-reservations`（请求体中 `resources.identity.operation_id` 必须与路径一致），提交 `operation_request_digest`、UTC 截止时间 `expires_at_utc` 和整组硬上限。
2. **原子跨项目核算**：Hub 锁定该宿主机 `physical_host_id` 对应的 `resource_pools` 行，一次核对 CPU（毫核）、内存（MiB）、进程数（PIDs）、磁盘（字节）、并发槽位与互斥约束。可用余量取配置上限与实测总容量的较小值，同时扣除：
   - 同机所有已部署环境与在途部署计划的占用（含首装/升级清理后尚未回收的 `retained_resources` 磁盘）；
   - 同机全部未释放的 Runner 资源预留（`reserved`、`active`、`releasing`、`orphaned`）；
   - 未知占用上界 `U`（若存在未登记资源且无法确定上界则直接拒绝分配）。
   任何一维不足时整组申请失败，保证跨项目并发部署与构建绝不超卖宿主机物理容量。
3. **查询占用**：调用 `GET /api/operations/{operation_id}/resource-reservations` 查询单操作分配结果，或调用 `GET /api/tasks/{task_id}/resource-reservations` 查看任务关联的全部预留（最多 128 条）。

## 3. 执行、核对与磁盘释放规则

执行器控制进程以 `worker` 角色按本地账本推进资源生命周期（同机所有 Runner 共用 `$CLOUDHELM_STATE_ROOT/resources/<physical_host_id>/ledger.sqlite3`）：

```bash
uv run --locked python -m modules.execution.cli accept --registration-file /private/runner.json --reservation-id RESERVATION_ID
uv run --locked python -m modules.execution.cli start  --registration-file /private/runner.json --reservation-id RESERVATION_ID
uv run --locked python -m modules.execution.cli query  --registration-file /private/runner.json --reservation-id RESERVATION_ID
uv run --locked python -m modules.execution.cli stop   --registration-file /private/runner.json --reservation-id RESERVATION_ID
```

- `start` 前重新校验调用权限、操作推进资格、截止时间、`hub_incarnation`、`resource_generation` 和物理余量。
- 响应丢失时始终先 `query` 原 `reservation_id`，不另建新预留；`unknown`、`orphaned`、`releasing` 状态继续计入配额和冲突锁。
- 停止容器进程仅归还 CPU、内存与进程数配额；共享开发盘与残留磁盘在确认物理回收（`disk_reclaimed=true` 且 `disk_remaining_bytes=0`）前持续计入已占容量。取消来源任务不会中断独立的发布验证操作。

## 4. 定向验证

在 WSL 仓库根目录运行资源与执行隔离相关集成测试：

```bash
# 共享宿主容量竞争（跨项目部署与构建并发行锁、保留磁盘扣减）
uv run --locked --offline --no-sync python -B -m tests.integration.execution.host_capacity

# 操作归属、资源查询权限与取消隔离
uv run --locked --offline --no-sync python -B -m tests.integration.execution.resource_access
uv run --locked --offline --no-sync python -B -m tests.integration.execution.operation_isolation

# 独立 Runner 绑定校验
uv run --locked --offline --no-sync python -B -m tests.integration.execution.runner_binding
```
