# P5-15a 独立 Runner 断线核对与跨机重建工作区

2026-12-21，代理受托在独立 Debian 节点和 WSL Ubuntu 24.04 上运行了[双机演练](../../../scripts/p5_runner_trial.py)，退出码为 `0`。两端均拒绝超出 Runner 能力的申请，控制器中断后查回了原容器。Debian 停止原进程并交还写入权后，WSL 从同一份 Git 提交重建了工作区，拒绝旧版本的写入，新版本试写成功。

使用 `dev` 分支 `fb06c55` 的工作区及本轮未提交的脚本。两端运行真实的 [serve-independent 控制器](../../development/p4-runner.md)、Docker、cgroup v2 和 SQLite 账本。[演练脚本](../../../scripts/p5_runner.py)通过 `HostChannel` 申请资源并检查启动条件。[工作区脚本](../../../scripts/p5_runner_workspace.py)用内存登记本轮写操作，实际读写使用 `WorkfileStore` 和 `WorkspaceFileService`。生产环境的 Git 仓库和工作区仍按[独立开发 Runner 手册](../../development/p1-independent-runner.md)留在 Hub 宿主机。

## 复跑

先确认两端可用 root 操作，systemd、cgroup v2 和 Docker 正常。在两端分别检查 `docker ps -a --filter label=cloudhelm.resource-binding`、`/sys/fs/cgroup/cloudhelmresource*.slice` 和 `/root/p5-runner-*`，有其他任务或遗留资源时先查归属。保留其他服务和原有账本。

在 WSL 仓库根目录用 root 运行。沿用 [P4 节点工具](../../development/p1-independent-runner.md#p4-演练的节点工具)，设置 `P4_NODE_TOOLS`、`P4_SFTP_TARGET`、`P4_SFTP_IDENTITY_FILE` 和 `P4_SFTP_CLIENT=windows`。Windows OpenSSH 须已核对目标主机公钥。用 `docker image inspect --format '{{.Id}}' <本机已有的 Python 镜像>` 分别查两端镜像 ID。本轮命令如下。

```bash
.venv/bin/python -X utf8 -B -u -m scripts.p5_runner_trial \
  --source-image sha256:acf8897bf01a3a0ea273a50a58fc10b6317a3e360bd29aa7c9246a54d7c63e88 \
  --destination-image sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2
```

启动脚本经 SSH 发送本轮源码，使用节点已有的 Python 环境。两端各建私有临时目录、独立控制套接字和空账本。原节点的脚本退出成功后，启动脚本才把停止记录、工作区信息和 Git 对象经标准输入交给 WSL。不要从外部文件或公开请求向这个 root 演练入口提交数据。

## 断线与交接

资源池给本轮留出 96 MiB 内存。每个 Runner 最多使用 64 MiB 内存、100 毫核、8 个 PID 和 64 MiB 临时存储，禁止使用 swap。申请 65 MiB 时，`match_runner` 返回 `resource_group_exceeds_runner_capability`，控制器也拒绝受理。按拒绝的预留编号查询为空，未创建容器。

| 核对项 | 原节点 Debian | 接收端 WSL |
| --- | --- | --- |
| 被拒绝的操作 | `op-50cbb830e3414aaca86f61cf8395661a` | `op-48d84d2de71c4a5dbf774524796020f5` |
| 正常操作 | `op-3aca163d9e5b494ab48f3d9a7a605c13` | `op-9ade87a2135c47dfb5b7cc7c51106464` |
| 控制器 PID 变化 | 2849275 → 2849355 | 2488 → 2631 |
| 容器 ID 前缀与进程 PID | `4ef6697f9f0e`，2849327 | `387dadf0ced8`，2597 |
| 容器启动时间（UTC） | 2026-12-21T05:47:35.541425327Z | 2026-12-21T05:47:50.935789352Z |
| 控制器退出后首次查询失败耗时 | 0.054 毫秒 | 0.211 毫秒 |
| 从控制器退出到查回原进程 | 1.208 秒 | 3.122 秒 |

1. 任务运行时，脚本向控制器发送 `SIGKILL`，原套接字查询失败。Docker 仍查到原进程。新控制器打开同一账本，按原 `reservation_id` 查回同一操作。两次查询的完整容器 ID、PID、启动时间及序号为 `3` 的 `running` 记录均一致。未再次启动任务。
2. 按原容器 ID 停止进程。两端依次查到 `populated 0` 和序号 `4` 的 `stopped`，此时 `disk_reclaimed=false`。再按原预留执行 `stop`，重复查询得到同一条序号 `5` 的记录，`disk_reclaimed=true`，容器及父 cgroup 已删除。
3. 原节点用文件服务在 `version.txt` 留下一次未提交改动。进程停止并回收后，在工作区锁内撤掉唯一的写操作登记。重试被拒绝，错误为 `workspace_operation_unregistered`，未决写操作数为 0。原端目录清理完成时间为 `2026-12-21T05:47:39.986747Z`。
4. WSL 核对原端已停止且存储已回收，并确认两端宿主标识不同。工作区 `workspace-387efce6212d4bf6afa8d7678de40f52` 的修订从初始 1 经试写变为 2，重建后为 3，写入版本从 1 变为 2。用版本 1 写入返回 `workspace_generation_stale`。用版本 2 试写成功，重读清单与写操作结果一致。WSL 完成清理的时间为 `2026-12-21T05:47:57.747262Z`。

**锁定输入**　原端在创建可写目录前就按提交 `63d3738e2a1d9eaa38d691a3baddd0406d73d440` 打好 283 字节 Git 包。两端都将测试分支推进到 `c4b276a9e4cdc7571e2eba0f59feed32be482137`，该提交只有新版 `version.txt`。重建后仍得到锁定的 `version.txt` 和 `deps.lock`，两端初始文件清单均为 `sha256:3cae9e892d9676fd8d7249506604aaf9de8a33c6cef21a8233a17019e1eeb380`。未带入原端未提交的改动。两个断网容器各自在 tmpfs 写入这两份公开样例，脚本逐文件对照工作区摘要，结果一致。

## 资源与清理

| 项目 | 原节点 Debian | 接收端 WSL |
| --- | --- | --- |
| Linux 内核 | 6.12.107+deb13-amd64 | 6.18.33.2-microsoft-standard-WSL2 |
| Docker、Python | 26.1.5+dfsg1、3.12.10 | 29.1.3、3.12.13 |
| 逻辑 CPU、内存、Swap | 6、15,881 MiB、12,595 MiB | 16、7,531 MiB、2,048 MiB |
| 清理后根分区可用字节 | 20,030,197,760 | 939,198,291,968 |
| 查回原进程时任务组内存峰值 | 10,481,664 字节 | 23,019,520 字节 |
| 同时读取的任务组 CPU 累计用时 | 119,276 微秒 | 148,671 微秒 |
| SQLite 初始化后 → 回收后 | 24,576 → 24,576 字节 | 24,576 → 24,576 字节 |
| `allocations` 新增行数及请求和最终结果的 JSON 合计大小 | 1 行，1,743 字节 | 1 行，1,763 字节 |
| 节点脚本用时 | 9.225 秒 | 13.456 秒 |

首次在 WSL 单端预跑时，容器刚启动，文件尚未生成，立即读取触发 `FileNotFoundError`。改成等待文件就绪并逐个校验后完成上述双机演练。随后复查两端带资源标记的容器、父 cgroup、systemd 临时单元和私有临时目录，均无残留。本轮没有拉取或删除镜像，没有改动既有服务和账本。

**未执行**　这次中断发生在 Runner 和本机控制器之间。未切断 `runner/v1` 网络，未连接 Hub PostgreSQL 或 DBOS，未测 Hub 资源增量、自动迁移和 Runner 断线通知延迟。[首场演练](incidents.md)的业务故障从建单到 HTTPS 接收约 59 秒，单独记录。表中断线耗时只统计本机查询和恢复。
