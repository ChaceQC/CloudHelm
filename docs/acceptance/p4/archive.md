# P4-02 首装和升级时中断归档下载

2026-12-20 在本机 WSL Ubuntu-24.04 上完成演练。首次下载中断后，确认空环境并重新审批，便签项目成功安装。升级下载中断后，原有三个容器继续运行，原便签仍可读取，还能新增便签、重新编制升级计划。

## 复现

在仓库根目录运行[演练脚本](../../../scripts/p4_archive_live.py)。本次使用 `dev` 的 `0cadf96` 工作区及同批未提交的脚本、Python 3.12.13、Docker Engine 29.1.3 和 PostgreSQL 16.13。命令退出码为 `0`。

```bash
sudo unshare --mount --propagation private /home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -u -B -m scripts.p4_archive_live
```

- 需要 systemd、cgroup v2、loop 设备、ext4 和本地 Docker。使用[本机升级演练](local-delivery.md)列出的三个镜像，保留本机 `127.0.0.1:55541` 和 `55542` 给临时 Hub 数据库和 HTTP 服务。便签前端的 `58080` 位于独立网络命名空间。
- [目标环境脚本](../../../scripts/p4_archive_live_host.py)在私有挂载空间内挂载 4 GiB 的临时磁盘。目标 Docker 有自己的数据目录、PID 文件、套接字和网络。脚本在该挂载空间内用临时文件系统遮住 `/run/containerd`，并在创建容器前核对 Docker 使用的 containerd 地址。
- 首装检查会确认系统中其他 Docker 是否与这块磁盘无关。请避开其他专用 Docker 演练。多套守护进程同时存在时，实际遇到过 `remote_closeout_daemon_scope_unverified`。出现这种情况先核对其他演练的运行情况，保留已有服务。

## 结果

临时 Hub 的 Compose 项目为 `cloudhelm-p1-46d2fffd0d0b`，目标命名空间为 `ch-b4ae9469ee61d477e737010f99a5cac6`。下表时间为当日 UTC。

| 操作 | 结果 | 环境修订 |
|---|---|---:|
| 首装 `deployment-a214d0f8f3d3faeaf0997a2046e5c5fa962870c57b47163a5e91f6e6e6b6d5cd` | 02:24:18.634465 生成 `first_install_before_runtime` 清理记录。归档共 106,567,680 字节，保留 262,144 字节 | 1 |
| 重新审批首装 `deployment-6f1a7aafbd3525aa491ea6c851c38cd21f8eb6849913137af512b63eb3bac2ba` | 数据库升至 `0002_add_updated_at_index`，02:25:07.529005 至 02:25:42.089901 完成 11 次健康采样 | 2 |
| 升级 `deployment-8b9441e441a52b82356e41a5f8a70868c0ea72ef1d7a7fafd0ec3208eb34ec75` | 02:25:45.339735 生成 `upgrade_before_runtime` 清理记录。归档共 106,577,920 字节，保留 196,608 字节，未开始 `0003_notes_title` 迁移 | 3 |

两次中断都发生在 `artifact_prepare`。脚本在 HTTP 客户端读到首块数据后断开套接字，首次请求得到 `200`，接着两次从 `bytes=65536-`、`bytes=131072-` 续传，均得到 `206` 后再次断开。脚本比对了 `.tar.part` 和原归档开头的内容。实际保留长度受断开时已到达的数据影响。

Remote Agent 用原操作 ID 查询得到 `unknown`，Hub 显示 `needs_reconciliation`。维护入口读取同一个 SQLite 账本，封闭原许可，重复调用返回相同的清理记录。此后原操作查询收到 `remote_operation_sealed`。

同一记录向 Hub 连续提交两次，部署处于 `closeout_pending`，环境仍由原操作占用。演练审批账号提交确认后，状态变为 `closed_retained`。脚本查询 PostgreSQL 确认原操作不再占用环境，Release 和配置恢复到操作前的值，原步骤仍为 `unknown`，下载片段长度未变。两次均保留 4,294,967,296 字节磁盘额度，实测文件系统大小为 4,143,677,440 字节。

### 首装空环境

仅停止本次启动的专用 Docker。清理时扫描了 105 个进程，专用 cgroup 内没有运行进程，Docker 数据目录中没有容器和业务卷。临时单元 `p4archivef73910c9fbaa4d2f8e6b336b4993d1e8.service` 的状态为 `disabled` 和 `inactive`。

脚本直接启动专用 Docker 进程，在 `/run/systemd/system` 下临时登记了同一条启动命令，供 `systemctl show` 核对。该单元禁止手动启动，演练未通过 systemd 启停它。首装现场记录摘要为 `sha256:8100eba4c048d8878021bf42d55cc354b2780634d544027785cf1e32a3addc35`。

### 升级保留旧服务

专用 Docker 在清理期间持续运行。清理逻辑核对数据库容器挂载的 `ch-b4ae9469ee61d477e737010f99a5cac6-database` 卷、原服务和数据库版本。脚本对比中断前和确认后的完整容器 ID、启动时间及镜像摘要，三项均相同。表中 ID 和摘要只列前 12 位。

| 服务 | 容器 ID | 启动时间（UTC） | 镜像摘要 |
|---|---|---|---|
| PostgreSQL | `eaa44da394fd` | 02:24:49.751101952 | `3102b2114b39` |
| 后端 | `c0fd1abc6ff6` | 02:24:59.876762302 | `dc924d57fc9c` |
| 前端 | `126508e657cb` | 02:25:03.258622193 | `251cbc7dffc8` |

升级现场记录摘要为 `sha256:0103eba438b8fec529a69f3935c70644815f8b80de591fb1f05ccc0c774c5769`。通过前端 `/api/notes` 读回升级前的便签，新增一条后再读回并比对两条完整记录。Hub 创建了新计划 `plan-0acced6db9d998f589160f3747cc23fc7e00f7375eb07185499ed594c86a6204`，本次到此结束，未批准或执行该计划。

## 环境清理和验证范围

首次调试时，Docker 29 自动连接了宿主 containerd，导致后续重装时无法挂载专用盘上的容器根目录。按本次调试命名空间 `ch-ff2a8a1a5b693375f30282ac6e98c9e7` 核对并移除了三个临时镜像标签，原有三个镜像标签保留。上面的通过记录来自隔离 containerd 后的完整重跑。

演练结束后，脚本按创建时的资源标识移除应用、数据卷、网桥和临时镜像标签，核对专用 Docker 已无容器和卷。随后停止专用 Docker，卸载磁盘并移除临时 Hub。再次核对时，临时单元、cgroup、loop 挂载、`/tmp/p4a-u85e4oa8` 和临时 Compose 项目均已清理。宿主 Docker 仍在运行。

本次使用真实的临时 PostgreSQL、SQLite、Hub 远端 HTTP 接口、逐步许可、归档下载和 Docker 服务。构建与正式验收记录、审批账号和工作流入队沿用[临时 Hub](../../../scripts/p4_live_emergency_hub.py) 的演练输入，部署确认由脚本调用应用处理器。归档解包和数据库凭据使用本机演练后端。未覆盖独立目标机、生产资源组总配额、DBOS 调度和 Desktop 人工操作，也未操作 G01f 原环境。
