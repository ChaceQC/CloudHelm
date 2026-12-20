# P4 目标机构建、验收与同机交付

2026-12-20，WSL Ubuntu 24.04 上的临时 Hub 交给独立 Debian 13 目标机上的 Runner 构建便签应用。Runner 领取锁定源码，在专用盘内构建镜像、验收候选并验证归档。Remote Agent 用另一份凭据领取部署计划，通过 systemd 只读挂载取得本机归档。用户委托代理审查和审批，未进行独立人工验收。

**[从空库完整复跑](#从空库完整复跑)退出 0。** 三版应用各领取一次候选源码。项目镜像上传和下载均为 0 字节。首轮项目为 `p4-85273bd575ca`，完整复跑项目为 `p4-7392628844bd`。

## 构建和验收

| 版本 | 候选提交 | 构建操作 | 正式检查 | 发布前健康采样 | 数据库修订 |
| --- | --- | --- | --- | --- | --- |
| 使用提示 | `6b01f00f2a14fd00a487fee7f51cc9de1af97e56` | `build-operation-436c0d4722fd4ede80542f4ee192c44b` | 50 项通过 | 11 次 | `0002_add_updated_at_index` |
| 标题索引 | `9c388c87827f4c0b1563c0d6570e6f3bc07576e3` | `build-operation-faa4de459dcb49dd912d785f14c0607b` | 53 项通过 | 12 次 | `0003_notes_title` |
| 首页标题 | `e2600b51227234dd45eef808f84dd12e20c16b75` | `build-operation-f9474ba656634f03b6812bc71c089ed1` | 51 项通过 | 12 次 | `0003_notes_title` |

三次验收各跑四个阶段。第二版另外检查空库、已有数据升级和 ORM，第三版在目标机用 Microsoft Edge 155.0.4283.62 和 Playwright 1.59.0 检查标题、新增、编辑、刷新和删除。每次发布前重新加载三份归档，执行迁移，核对服务、数据库和至少 30 秒的健康观察结果。重复创建请求只得到一条 Release，模型请求数为 0。

在 Hub 只读查询 `build_runner_dispatches`，三条记录的执行器均为 `p4-node-builder`，制品去向均为 `node`，状态均为 `closed`。含三份制品记录的回报在数据库中最长 6,243 字节。三轮正式验收和三轮发布前验证共 33 个步骤，均已登记对应结果。预热及三版构建、验收、运行验证共 10 组计算资源均已释放。保留归档的工作盘在部署结束后回收。

## 首次部署中断与重新审批

第一次部署 `deployment-05f3feffa190f3b150e21b79eed706c34304953a1721ebe9ddaa96cebce131af` 已从节点归档导入镜像，前两步成功。目标机上有 48 个 Docker 网络，默认可分配的网段已用尽。创建项目网桥失败后，查询迁移结果的容器也无法启动，Remote Agent 报 `remote_docker_command_unresolved` 并退出。核对原账本可见迁移状态为 `unknown`，该环境没有容器、网桥或数据库卷。后续修正了数据库尚未启动时的查询，保留未知结果，停止重复启动查询容器。

另选目标机上未占用的内部网段，使用 `scripts.p4_node_redeploy` 在仍在线的原 Hub 中创建新环境，逐版重新审批。保留三份原 Release 和构建节点，不重跑迁移旧操作。指定新通道回环端口 58090，独立临时安装 ID 为 `7c8fc30cc3a443abb3dd5b3ad89b5345`。该脚本退出 0，原脚本在首次部署等待处由操作员中止，完成清理后退出 1。

| 新环境操作 | 核对结果 |
| --- | --- |
| `deployment-e3d046d8b891044fea7112c5a174b2883deaef614af9e5341203002c4c60dd81` | 断开通道后审批，6 秒后五步均未启动。重连后首版部署成功，写入并读回第一条便签。systemd 重启 Remote Agent 后，执行器版本从 2 变为 3，环境修订仍为 1。 |
| `deployment-a3d8dbd76f0e03a3076959c50b77d3dd6227a9a172a85c847194aaf936a54b47` | 迁移运行中撤销审批会话，1.424 秒确认进程退出，11.644 秒确认 Hub 收到停止结果。迁移已提交，服务更新和健康检查均未启动。 |
| `deployment-03e35b2939dc6e88b31b03f54ec0911b2b7fc23b5f079d301f1cee77539234f4` | 重新审批后只补服务更新和健康检查，第二条便签可读写。 |
| `deployment-b6d03421c9450cad82146895a73f03dc4222d7b5b3158833eaa0f697c18bdd8c` | 第三版读回三条便签。PostgreSQL 容器仍为 `4b48db2bd3fd`，版本行为 `0003_notes_title`，第二版和第三版的 `xmin` 均为 747，标题索引 OID 均为 16422。 |

新环境没有发起镜像下载请求。原脚本在部署中断前尚未打印构建上传计数，因此另外将上传统计提前到三版构建结束时。

## 从空库完整复跑

使用 `P4_NODE_SUBNET` 指定演练网段，再从空库创建项目 `p4-7392628844bd`。构建工作盘和操作均重新创建，未沿用前一轮的候选或检查结果。独立安装 ID 为 `2761b07dffcf4cb3bc6cc48a689e2450`。

| 版本 | 构建操作 | 验收报告 | Release |
| --- | --- | --- | --- |
| 使用提示 | `build-operation-be59524acdc344249ad5551c6eb7d6c7` | `verification-ea2b90f80a1945599dbfe87ba15ef3f2` | `release-96f4c264a71330dec362a1aebf2412d5252bd4b00d685179d13a6eb9dfc204af` |
| 标题索引 | `build-operation-39d32e5dd16f44f7bcbf5912ac3b031e` | `verification-1261a5263e0745c3970b8d5a953d15e2` | `release-9de3e37b56016a1b6b2e63cb701ddd187b168df7c63af81d9dba84bec9f7a806` |
| 首页标题 | `build-operation-a654f07332b4440e974a3efecf6d4a70` | `verification-9785a19b9f46433a8c8b77444e334cf5` | `release-3a82a3a7309edfe591bef2a5f90cf490f0a49be4d66a84a67ff922d6f8ff960f` |

正式检查通过数依次为 50、53、51，发布前健康采样数为 11、12、12。Hub 的源码接口收到 3 次领取请求。三次构建结束后核对 Hub 制品目录无 `archive.oci.tar`，镜像上传接口收到 0 次请求。Remote Agent 的归档下载接口同样收到 0 次请求。两条通道的项目镜像传输量均为 0 字节，不含首次准备的公开依赖、源码、命令和状态消息。

| 阶段 | 部署操作 | 实测结果 |
| --- | --- | --- |
| 断线后首装 | `deployment-f45942f2486fe6d6131e8b096279c79eb76232278fbcc1c37a9ce32e19e7d899` | 断线期间未启动任何步骤，重连后五步成功，读回第一条便签。重启后登记版本从 2 变为 3。 |
| 迁移中撤权 | `deployment-70e8fa6b486b1135dc758928a1b677270bbdc6803f089cec9cddd51039ae4a62` | 迁移容器已启动。撤权后 2.685 秒确认原进程退出，13.943 秒确认 Hub 收到停止记录。前三步成功，后两步未启动。 |
| 第二版恢复 | `deployment-5530335d2eed1a4a194784b0714ad42c35a8a4dba6c6c36c2c91a9c14751b362` | 新计划仅含服务更新和健康检查，读回两条便签。 |
| 第三版升级 | `deployment-61ba6114e949fe3ab712ae53f52bcfd85b6967925423bbb4f2f57264879bb018` | 读回三条便签。沿用首装的 PostgreSQL 容器 `12d080b04deb`，版本行 `xmin=747`、标题索引 `OID=16422` 与第二版一致。 |

演练命令退出 0。目标机 10 组计算资源和工作盘的预留均为 `released`。核对本轮容器、镜像标签、卷、网桥、监听端口、挂载、临时服务和 AppArmor 规则已清理，删除本轮工具目录。目标机仍有原来的 18 个容器运行，磁盘可用约 22 GiB。WSL 临时盘已卸载并删除，复查没有对应的 loop 设备或目录。WSL 清理时可用空间即时增量仅为 4,096 字节，未据此认定宿主磁盘回收了整盘容量。

## 备份核对

在目标机用 `scripts.p4_node_oci_check` 读取已结束构建的制品库。三版复用相同的 PostgreSQL 归档，7 份不同归档总计 426,907,648 字节。按 tar 成员去重后用 age 加密，密文为 284,331,992 字节。备份用时 4.366 秒，取回、解密、还原并逐字节核对用时 26.388 秒。清单 SHA-256 为 `b9ffc0711fd88cd5624a33779666db1db57c624146afe9a20dc2424953e150da`。这次还原在同一目标机的隔离目录中进行。

## 演练环境与复核入口

1. 按[独立 Runner 说明](../../development/p1-independent-runner.md)准备公开离线依赖。WSL 使用离线 Python 3.12.13 环境，目标机用 Python 3.12.10、systemd 257 和 cgroup v2。两台机器都有单独的临时盘。目标机构建盘为 9 GiB，构建组限制为 3 核、4 GiB 内存、512 个进程。部署演练通过项目专用标签、网络、数据库卷及临时凭据隔离，用目标机已有的 Docker 26.1.5，没有模拟生产部署专用磁盘和整机配额。
2. 先核对 SSH 主机公钥。用 `P4_SFTP_TARGET` 和 `P4_SFTP_IDENTITY_FILE` 指定演练节点与私钥文件路径。WSL 调用 Windows OpenSSH 时设 `P4_SFTP_CLIENT=windows`。在 WSL 以 root 运行 `python -X utf8 -B -u -m scripts.p4_node_tools`，准备本次独立工具目录。预置的 Python、PostgreSQL、BuildKit 基础镜像共 327,922,176 字节。传输中断后以 `--resume-bases` 指定原目录，核对已有 231,538,688 字节后续传成功。这些是离线构建依赖，项目镜像传输另行统计。
3. 目标机需预装 Edge、uv、setfacl 和 apparmor_parser。在该目录的 `runtime` 私有 Python 下安装 `playwright==1.59.0`，核实专用 UID、GID 58537 均空闲。使用 `P4_NODE_TOOLS` 指向该目录，WSL 以 root 运行 `python -X utf8 -B -u -m scripts.p4_release_host`。仅在可清理的测试项目与安装上执行，预留回环端口 58080、58088 和 58089。构建和部署使用不同 HTTPS 通道及不同的 SSH 反向隧道。若默认网段不足，先核对宿主路由和现有 Docker 网络，将 `P4_NODE_SUBNET` 设为不冲突的私有 IPv4 网段。该选项只影响演练内部网桥。
4. 前几次排查发现容器引擎版本不配套、AppArmor 拒绝创建用户命名空间、工作盘目录过长导致 containerd 使用相对镜像层路径。分别改用临时目录中的 Docker 29.1.3 和 containerd 2.2.1、仅对构建容器加载的[专用规则](../../../infra/p1/p4-buildkit.apparmor)、较短的工作盘路径。保留原挂载校验。创建工作盘前测量容量，避免重复扣减该盘的空间。工具目录供同一轮排查复用，演练全部结束后，确认没有服务和挂载再按本轮目录清理。
