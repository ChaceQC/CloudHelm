# Runner 资源账本初始化与恢复

同一台 Linux 宿主上的全部 Runner 共用一份 `resources/<physical_host_id>/ledger.sqlite3` 与 `start.lock`（相对 `CLOUDHELM_STATE_ROOT`，默认位于运行账号的 `~/.local/state/cloudhelm`）。所有维护操作都必须使用原来的状态目录、运行账号和宿主机挂载视图。登记文件、物理配额与存储配置见[共享宿主资源说明](resources.md)。

## 1. 首次安装

在 Runner 所在宿主机以 root 运行一次 `initialize`。登记文件采用 `HostConfiguration`，列出同一物理池内的全部 Runner；执行前宿主机需能访问本机 Docker 与 cgroup v2，工程专用工作盘已按登记挂载：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host initialize \
  --registration-file /etc/cloudhelm/host.json
```

只有状态目录为空、不存在遗留资源组/运行目录/带资源标记的容器且新工作盘上无旧构建日志和托管 Docker 数据时，命令才会建账。该命令不连接 Hub；Hub 端的 `register` 仅登记资源池和执行器，不会补建本地账本。

若整个池仅含一个 Runner 且使用 `LocalRunnerConfiguration`，也可以 root 运行 `python -B -m modules.execution.cli initialize --registration-file /private/runner.json`（两种入口二选一）。

## 2. 重启与异常恢复

日常重启只需按原部署形态运行 `serve`（同机）或 `serve-independent`（独立主机），不要再次运行 `initialize`：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host serve \
  --registration-file /etc/cloudhelm/host.json
```

启动时控制器依次完成三项核对：

1. 检查 SQLite 完整性、登记信息、预留条数（`allocation_count`）、原操作 ID、请求摘要与进程绑定；缺少任一预留都会影响整机余量，所有共用该账本的 Runner 同步暂停。
2. 将本机容器、cgroup、托管 Docker 运行目录及工作盘与原预留逐项比对。查不到进程时启动结果仍可能为 `unknown`，应按原 `reservation_id` 查询或停止，不重跑同一操作；进程退出后残留在盘上的镜像、缓存与工作盘继续计入磁盘占用。
3. 同机控制器与 Hub 核对已收到的结果和序号并补报较新记录；独立主机由[Runner 常驻进程](independent-runner.md)经 `/runner/v1` 核对并补报，失联期间 Hub 保留未确认释放的配额。

| 报错码 | 处置方法 |
| --- | --- |
| `resource_ledger_missing_reconcile_required`、`resource_ledger_corrupt_reconcile_required`、`resource_ledger_incomplete_reconcile_required` | 停止该宿主控制器与轮询进程，完整保留原目录、工作盘与日志。核对挂载点、宿主身份与备份时间，先在隔离目录验证同版账本备份 |
| `resource_local_ledger_behind_hub`、`resource_hub_reservation_missing` | 比对两端预留、执行器、操作 ID、请求摘要与上报序号，找回与原操作一致的记录，严禁拿旧接受记录直接重启 |
| `resource_unaccounted_*`、`resource_existing_storage_reconcile_required` | 查清未登记容器、资源组、运行目录或盘数据的归属，经原控制器核对并确认全部子进程退出，单独核算保留磁盘 |

确认备份包含原执行记录且与现场一致后，在停机状态下恢复 `0700` 目录与 `0600` 的 `ledger.sqlite3`（归原运行账号所有），用原登记重启并核对原操作；缺少可信记录时保持停机，绝不删目录重建空账本。旧版缺少 `configuration.allocation_count` 的账本会被拒绝直接打开，须用对应旧版结清旧操作后在新状态目录全新安装。

## 3. 还原 Hub 后换绑登记

当 Hub 从备份还原并更换 `hub_incarnation` 后，先停止控制器与轮询进程，准备更新后的登记文件（全部 `pool` 与 `runner` 使用新 `hub_incarnation`，`resource_generation` 加 1，其余字段不变）。确认所有旧预留已释放、无保留磁盘且宿主机核对通过后运行：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host rebind \
  --registration-file /etc/cloudhelm/host.json \
  --updated-registration-file /etc/cloudhelm/host-recovered.json
```

换绑只更新本机登记、保留历史操作记录；仍有运行中、结果不明或保留磁盘占用时会拒绝换绑。独立 Runner 换绑后还需同步更新轮询进程的登记文件路径与通道凭据。

## 4. 回收开发盘

普通停止仅释放计算配额，工作盘保持保留。确认不再需要且已核实备份、停止相关任务与控制器后，root 维护进程通过 [`remove_stopped_storage`](../../services/dev-runner/resource_storage.py) 按原预留回收整块盘：

1. 核对预留、工作盘编号与实例修订，获取实例锁与映像排他锁，确认无容器占用后卸载文件系统并确认 loop 设备分离。
2. 核对 `volume.ext4` 的设备号、inode、硬链接数（必须为 1）及大小，用同一文件描述符截断到 0 并 `fsync`，再经 `fstat` 确认已分配块数为 0 后删除文件与目录，将回收记录写回账本。
3. 出现 `storage_backing_reclamation_unconfirmed` 或 `resource_storage_reclamation_unconfirmed` 时保留原预留并按设备号/inode 核查，不凭路径消失或宿主机剩余空间变化推定已回收。

回收成功后重新查询原预留将返回 `stopped`、`disk_reclaimed=true` 与 `disk_remaining_bytes=0`，Hub 收到上报后将预留标记为 `released`。

## 5. 定向检查

在 WSL `Ubuntu-24.04` 仓库根目录运行本地账本集成测试（使用临时 SQLite 与模拟宿主/Hub 状态，覆盖多 Runner、丢账/损坏、还原、防重放、磁盘保留与换绑）：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.execution.runner_ledger
```
