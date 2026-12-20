# P4-14 独立节点上的 Runner 接管与资源回收

2026-12-20 通过 SSH 在一台独立的 Debian 13 x86_64 节点运行[演练脚本](../../../scripts/p4_remote_runner.py)。控制器被强制结束后，新控制器接管了同一个容器进程。工作盘停止后仍占用 64 MiB，按原预留删除并核对可用空间后，另一个 Runner 才能重新申请这部分容量。

## 环境与执行

使用 `dev` 分支 `35ad797` 上的工作区，包含当时尚未提交的 `resource_storage.py`、`resource_recovery.py` 和 `development_storage_maintenance.py`。核对了三个文件和两个演练脚本在两端的 SHA-256。目标机为 Linux 6.12.107、systemd 257、cgroup v2、Docker 26.1.5、Python 3.12.10，使用已安装的 `python:3.12.10-slim-bookworm` 镜像。未拉取镜像或改动标签。

运行前确认节点上没有 CloudHelm 任务容器、资源组或独立 Docker 运行目录。两个容器 Runner 和一个工作盘 Runner 共用一份临时 SQLite 账本，资源池上限为 64 MiB 内存、100 毫核、8 个 PID 和 64 MiB 磁盘。脚本复用[本机演练](../../../scripts/p4_runner_live.py)的进程接管和工作盘保留检查，增加工作盘删除、重复查询与换绑后的再申请。

复现时，由 root 用 `mktemp -d /var/tmp/ch-p414-runner-XXXXXXXX` 创建私有目录，记为 `$work`。本次将 `database`、`modules`、`services/dev-runner`、`packages/contracts` 下的 Python 源码、两个演练脚本和 WSL Ubuntu 24.04 虚拟环境中的 Linux Python 3.12 依赖通过 SCP 传入，解包在 `$work/src`。下列命令仅在临时服务的私有挂载空间内将 `$work` 映射到 `/var/tmp`，让账本路径的各级目录仅允许所有者写入。宿主原有的 `/var/tmp` 权限和挂载保持不变。

```bash
systemd-run --unit="${work##*/}" --wait --pipe --collect --working-directory="$work" \
  --property=UMask=0077 --setenv=PYTHONDONTWRITEBYTECODE=1 --setenv=LANG=C.UTF-8 \
  --setenv=DOCKER_CONFIG=/nonexistent /usr/bin/unshare --mount --propagation private /bin/sh -ec '
    mount -n --bind . /var/tmp
    cd /var/tmp/src
    exec /root/.local/share/uv/python/cpython-3.12.10-linux-x86_64-gnu/bin/python3 \
      -B -X utf8 -u -m scripts.p4_remote_runner \
      --image sha256:acf8897bf01a3a0ea273a50a58fc10b6317a3e360bd29aa7c9246a54d7c63e88'
```

临时服务 `ch-p414-runner-iGlfuRbF.service` 运行 23.057 秒，内存峰值 110.5 MiB。远端脚本于 `2026-12-20T07:32:51.068860Z` 完成，退出码为 `0`。随后用 SSH 核对时间，Windows 发起和收到响应的 UTC 时间分别为 `07:33:05.1843604` 和 `07:33:05.7727883`，节点返回 `07:33:08.707587377`。当时远端时钟约快 3 秒，以下事件按节点时间和原操作上报序号核对。

## 操作与结果

1. 控制器 `1716147` 在断网容器内启动 `sleep 300`，操作 ID 为 `op-0480f01200b34333951be0f2a887f1af`。向控制器发送 `SIGKILL` 后，第二个 Runner 无法通过原套接字查询，Docker 仍查到原进程。
2. 移走、损坏或换成任务登记前的 SQLite 副本，分别返回 `resource_ledger_missing_reconcile_required`、`resource_ledger_corrupt_reconcile_required` 和 `resource_unaccounted_group_reconcile_required`。原目录仍在时重做初始化返回 `resource_ledger_existing_state_reconcile_required`。恢复正确账本后，任务尚在运行，换绑返回 `resource_rebind_occupancy_unresolved`。
3. 控制器 `1716405` 按原预留查询并再次请求启动，仍返回序号 `3` 的 `running` 记录，没有再次请求启动许可。中断前后及接管时容器 ID 均为 `6b00099a95368e7155b9fc9ca17dc7b2f7e14712c93866490e0a6d73b8db4166`，PID 为 `1716299`，启动时间为 `2026-12-20T07:32:31.849401077Z`。第二个 Runner 的申请返回 `closed_unstarted`。
4. 再次结束控制器，按 ID 停止本次容器。控制器 `1716466` 查到资源组的 `populated 0` 和序号 `4` 的 `stopped` 记录，磁盘尚未回收，第二个 Runner 仍无法申请。按原预留调用 `stop` 后，序号增至 `5`，`disk_reclaimed=true`，容器和资源组均已删除。随后换绑成功，旧登记启动返回 `resource_local_registration_conflict`。
5. 控制器 `1716582` 查到原停止记录。工作盘预留 `015df2828b824d21a4968f40d18d6af1` 启动后停止，仍保留 `67,108,864` 字节，换绑再次被拒。重启为控制器 `1717083` 后，保留记录与文件实际占用匹配，第二个 Runner 仍无法超额申请。
6. 停止控制器后，按原预留调用 `remove_stopped_storage`，删除工作盘 `dev-storage-ee10e67650c842ff88c938588fcfc2c5` 并确认 loop 设备已分离。宿主可用空间增加 `67,121,152` 字节，上报序号由 `4` 增至 `5`，`disk_remaining_bytes=0`。重复调用返回同一记录。再次换绑后，控制器 `1717574` 查到原回收记录，第二个 Runner 可以申请额度并在启动前取消。

按本次绑定、工作盘 ID 和单元名复查，容器、父 cgroup、临时单元文件和 loop 挂载均已清除。已删除远端临时目录和本地传输包。

本次通过 SSH 启动临时 systemd 服务，服务中的脚本直接结束和重启独立控制器进程。预留和启动许可由脚本通过 `HostChannel` 提供。未连接 Hub 或 PostgreSQL，未执行跨机轮询、宿主重启、共享 Docker 重启或网络故障注入。日常恢复步骤见[Runner 资源账本初始化与恢复](../../development/p4-runner.md)。
