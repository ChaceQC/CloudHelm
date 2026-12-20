# P4-06 共享宿主上的 Runner 重启与接管

2026-12-20 在 WSL Ubuntu 24.04 上完成[本机演练](../../../scripts/p4_runner_live.py)。控制器被强制结束后，原容器继续运行。缺失、损坏和过旧的账本都使整个资源池暂停。还原正确副本后，新控制器接管了原进程。工作盘仍保留时，其他 Runner 无法重复使用这部分容量。

## 如何复现

在仓库根目录用 PowerShell 运行以下命令。需要空闲的 WSL 测试宿主、已安装依赖的 Linux 虚拟环境、本机 Docker、systemd、cgroup v2 和可用的 loop 设备。若宿主上已有 CloudHelm 的资源组或任务容器，请另选测试宿主。启动时会检查整台宿主的资源归属，不能为了通过检查而清除其他任务。

```powershell
wsl -d Ubuntu-24.04 -u root -- unshare --mount --propagation private .venv/bin/python -B -X utf8 -u -m scripts.p4_runner_live
```

本次使用 `dev` 的 `1f413e0` 工作区、Python 3.12.13、Docker Engine 29.1.3 和本机镜像 `python:3.12.13-slim-bookworm`，镜像 ID 为 `sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2`。命令于 `2026-12-20T01:59:14.897088Z` 结束，退出码为 `0`。

脚本在私有挂载命名空间内准备临时目录、登记文件和 Unix 套接字。两个容器 Runner 和一个工作盘 Runner 共用同一份 SQLite 账本，池上限为 64 MiB 内存、100 毫核、8 个 PID 和 64 MiB 磁盘。一个容器任务就会用满池内的预留额度。工作盘单独申请 64 MiB 磁盘，使用全额分配的 ext4 文件。

## 运行中丢失账本

第一个 Runner 启动断网容器执行 `sleep 300`，预留 ID 为 `804d4c9a606a46bb939cdcdb341afc3d`。脚本向控制器进程 `14546` 发送 `SIGKILL` 后，第二个 Runner 无法通过原套接字查询。此时 Docker 仍能查到原进程。

| 操作 | 实际结果 |
|---|---|
| 移走临时账本，运行 `serve-independent` | 拒绝启动，返回 `resource_ledger_missing_reconcile_required` |
| 保留原目录和锁文件，重新运行 `initialize` | 返回 `resource_ledger_existing_state_reconcile_required`，未创建空账本 |
| 用损坏文件替代账本 | 拒绝启动，返回 `resource_ledger_corrupt_reconcile_required` |
| 换成初装后、任务登记前的完整 SQLite 副本 | 查到没有对应预留的 cgroup，返回 `resource_unaccounted_group_reconcile_required` |
| 恢复原账本，尝试更换 Hub 登记 | 原任务仍在运行，返回 `resource_rebind_occupancy_unresolved` |
| 用原登记启动控制器 `15305`，查询并再次请求启动原预留 | 返回同一份 `running` 记录，序号仍为 `3`。第二个 Runner 的新申请返回 `closed_unstarted` |

中断前、中断期间和接管后，按原绑定查询都只有一个容器。容器 ID 为 `2a402ab6f6d25b848a3b143a03fde61fcb3f61cf45c0738913f0d09020a2c93a`，进程 PID 为 `14657`，Docker 记录的启动时间始终为 `2026-12-20T01:58:33.615011442Z`。

## 停止、换绑和工作盘保留

1. 再次结束控制器，按容器 ID 调用 Docker 停止本次任务。控制器 `15661` 启动后查到 `cgroup.events` 中的 `populated 0`，上报序号 `4`、状态 `stopped`、`disk_reclaimed=false`。第二个 Runner 仍无法申请同一份磁盘额度。
2. 按原预留 ID 调用 `stop`，上报序号增至 `5`，`disk_reclaimed=true`。重新查询确认容器和父资源组均已删除。此后 `rebind` 成功，旧登记启动返回 `resource_local_registration_conflict`。控制器 `16114` 用新登记查到原停止记录，第二个 Runner 可以申请资源。脚本在启动该任务前取消了预留。
3. 工作盘 Runner 启动并停止预留 `d7185824f36e452d9362f662900ef2aa`，上报 `stopped`、`disk_reclaimed=false`、`disk_remaining_bytes=67108864`。此时换绑返回 `resource_rebind_occupancy_unresolved`。重启为控制器 `16462` 后，原记录和文件实际分配的空间仍匹配，第二个 Runner 的申请返回 `closed_unstarted`。

脚本结束时卸载并删除测试盘 `dev-storage-fcbac28e8c9d45279fcb7d893ddb984e`，确认 loop 设备已分离。宿主可用空间在清理前后增加 67,121,152 字节。用 Docker、cgroup 文件系统和 `losetup` 复查，未发现本次容器、资源组、loop 挂载或临时目录残留。

本次使用 `HostChannel` 连接真实的 `serve-independent` 控制器，由演练脚本提供预留和启动许可。未连接 Hub、PostgreSQL 或跨机轮询进程，未重启宿主或 Docker。工作盘的最后删除属于演练环境清理，未验证生产环境保留盘的在线释放。日常恢复步骤见[Runner 资源账本初始化与恢复](../../development/p4-runner.md)。
