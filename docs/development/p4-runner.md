# Runner 资源账本初始化与恢复

一台 Linux 宿主上的 Runner 共用一份 `resources/<physical_host_id>/ledger.sqlite3` 和 `start.lock`。目录相对于 `CLOUDHELM_STATE_ROOT`，默认在运行账号的 `.local/state/cloudhelm` 下。所有命令都要使用原来的状态目录、运行账号和宿主挂载视图。登记文件、物理配额和存储准备见[共享宿主资源说明](p1-resources.md)。

## 首次安装

在 Runner 所在主机上，用 root 运行一次 `initialize`。登记文件采用 `HostConfiguration`，列出同一物理池的全部 Runner。主机须能查询本机 Docker 和 cgroup v2，工程专用工作盘须已按登记挂载。

```bash
.venv/bin/python -B -m services.dev-runner.resource_host initialize \
  --registration-file /etc/cloudhelm/host.json
```

只有资源目录为空、没有遗留的资源组、运行目录或带资源标记的容器，且新工作盘上没有旧构建日志和托管 Docker 数据时，命令才会建账。此命令不连接 Hub。Hub 端的 `register` 只登记资源池和执行器，不能补建本地账本。

整个池只有一个 Runner 并使用 `LocalRunnerConfiguration` 时，也可以用 root 运行 `python -B -m modules.execution.cli initialize --registration-file /private/runner.json`。两种初装入口选一种即可。

## 重启和恢复

同机运行用 `serve`，独立主机用 `serve-independent`。平时重启只运行对应的启动命令。

```bash
.venv/bin/python -B -m services.dev-runner.resource_host serve \
  --registration-file /etc/cloudhelm/host.json
```

1. 控制器只打开已有账本，检查 SQLite 完整性、登记、预留条数、原操作 ID、请求摘要和进程绑定。少了一条预留会影响整台主机的可用额度，所有共用这份账本的 Runner 都要暂停。
2. 控制器把本机容器、cgroup、托管 Docker 运行目录和工作盘与原预留对照。查不到原进程时，启动结果仍可能是 `unknown`。按原 `reservation_id` 查询或停止，不另起同一操作。进程组确认退出后，仍保留的镜像、缓存和工作盘继续占磁盘额度。
3. 同机控制器还会核对 Hub 已收到的执行结果和序号，补报本地较新的结果。独立主机由[常驻进程](p1-independent-runner.md)通过原通道核对登记、查询任务并补报。失联期间，Hub 保留未确认释放的配额。

| 报错或现象 | 处理 |
|---|---|
| `resource_ledger_missing_reconcile_required`、`resource_ledger_corrupt_reconcile_required`、`resource_ledger_incomplete_reconcile_required` | 停止该主机的控制器和轮询进程，保留整个原目录、工作盘和操作日志。核对挂载、宿主身份和备份时间，先在隔离目录检查同版备份。 |
| `resource_local_ledger_behind_hub`、`resource_hub_reservation_missing` | 对照两端的预留、执行器、操作 ID、请求摘要和上报序号，找回与原操作匹配的记录。不能把较旧的接受记录当成允许重启的依据。 |
| `resource_unaccounted_*`、`resource_existing_storage_reconcile_required` | 查明原容器、资源组、运行目录或盘数据归谁所有。用原控制器核对和停止，确认所有子进程都已退出，单独核算保留的磁盘。 |

确认备份包含原执行记录且与现场一致后，由维护人员在原宿主停机状态下恢复私有目录及锁文件，将核对过的 SQLite 副本作为 `ledger.sqlite3`。目录权限为 `0700`，文件权限为 `0600`，归原运行账号所有。用原登记重新启动并查询原操作。缺少可信记录时继续暂停，不能删目录重新初始化。

**旧版安装**缺少记录条数 `configuration.allocation_count`，此版本会拒绝直接打开。保留旧版代码、整份账本和登记文件，使用配套版本核对两端原预留，停止旧操作并核实磁盘归属。新安装需使用独立的空状态目录和新登记，确认旧占用已释放或计入同一物理池的容量扣减后才可调度。不要手填条数或覆盖原账本。

## 还原 Hub 后更换登记

先停控制器和轮询进程。按照 Hub 恢复记录准备新文件，所有 `pool` 和 `runner` 使用恢复后的 `hub_incarnation`，`resource_generation` 加一，其余内容保持原样。所有旧预留都已释放并且宿主核对通过后，才能运行以下命令。

```bash
.venv/bin/python -B -m services.dev-runner.resource_host rebind \
  --registration-file /etc/cloudhelm/host.json \
  --updated-registration-file /etc/cloudhelm/host-recovered.json
```

换绑只修改本机登记，保留旧操作记录。仍有保留磁盘、运行中或结果不明的操作时会拒绝换绑。等待 Hub 完成对应登记和授权，再用新文件启动。独立 Runner 还需更新轮询进程的登记文件路径和通道凭据。

## 回收开发盘

普通停止操作会保留工作盘。确认无需保留时，先停掉使用它的任务并核实备份，再停止控制器。演练的 root 维护进程使用 [`remove_stopped_storage`](../../services/dev-runner/resource_storage.py) 按原预留删除整块盘。

1. 核对预留、工作盘编号和实例修订，取得实例锁和镜像文件的排他锁。检查没有任务或容器使用该盘，卸载文件系统并确认 loop 设备已分离。
2. 核对 `volume.ext4` 的设备号、inode 和大小与登记一致，文件只有一个硬链接，已分配字节数至少达到预留容量。用同一个文件描述符把文件截断到零并执行 `fsync`，再用 `fstat` 确认大小和已分配块数均为零。
3. 删除镜像文件和实例目录，把文件回收前后的大小、已分配字节数和本次回收的预留容量写回原账本。共用宿主上的其他进程也会写入或删除文件，宿主空闲空间的两次读数只供排查。

出现 `storage_backing_reclamation_unconfirmed` 或 `resource_storage_reclamation_unconfirmed` 时，保留原预留和现有记录。按登记的设备号、inode 和容量检查文件及维护结果。仅凭文件路径消失或宿主空闲空间增加，无法确认该盘已回收。

重新查询同一预留时，应看到 `stopped`、`disk_reclaimed=true` 和 `disk_remaining_bytes=0`。Hub 收到这条上报后才显示 `released`。换绑后仍能查询原操作，已删除的实例不能接新任务。实测过程见[独立节点接管与回收](../acceptance/p4/remote-runner.md)。

## 定向检查

在 WSL Ubuntu 中运行 `.venv/bin/python -B -m scripts.p4_runner_check`。检查使用临时 SQLite 账本和模拟的宿主探测、Hub 查询结果，覆盖同机多 Runner、丢账或损坏、还原、重复启动、磁盘保留和换绑。真实 Docker、PostgreSQL 和跨机断线恢复另行验收。
