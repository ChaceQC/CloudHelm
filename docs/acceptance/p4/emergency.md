# P4-07 本机应急恢复与控制权交还

2026-12-20 在本机 WSL 完成自动演练。Hub 远端通道不可用时，目标机按本机签名命令重启了便签后端，另一次只把前端切回数据库兼容的旧版。两次重连后都完成交还。执行器版本从 1 依次升至 2、3，环境修订经普通部署和两次交还升至 5。

## 复现环境

本次使用 `dev` 的 `0cadf96` 和同批未提交的演练改动。WSL Ubuntu-24.04 上使用 Python 3.12.13、OpenSSL 3.0.13、Docker Engine 29.1.3、PostgreSQL 16.13。运行前准备[便签演练使用的三份镜像](local-delivery.md#如何复现)，确保宿主回环端口 `55531`、`55532` 空闲。从 Windows 仓库根目录执行以下命令，本次已安装项目依赖的 Python 路径为 `/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python`。

```powershell
wsl -d Ubuntu-24.04 -u root --exec unshare --mount --propagation private /home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -u -B -m scripts.p4_live_emergency
```

[目标机环境](../../../scripts/p4_archive_live_host.py)在私有挂载和网络命名空间中启动本次专用的 Docker 和 containerd，使用 4 GiB 的 ext4 临时盘。前端只占用该网络中的 `127.0.0.1:58080`。宿主 Docker 用于导出本机镜像、读取前端首页文件和启动本次 Hub 数据库。

[演练脚本](../../../scripts/p4_live_emergency.py)先通过[临时 Hub](../../../scripts/p4_live_emergency_hub.py)创建环境、配置和部署计划。Hub 使用一次性 PostgreSQL，Remote Agent 使用 SQLite 账本。远端通道只监听 `127.0.0.1:55532`。每次普通部署都经回环 HTTP 下载三份 OCI 归档，依次申请五个步骤的许可，上报执行结果，再核对 Hub 上的部署状态。

每轮维护前，脚本模拟所有者为本轮安装和绑定签发演练授权。脚本停止 Hub 的 HTTP 监听，确认远端轮询返回 `remote_connection_unavailable`，并移除本机执行后端的通道引用。随后经 Unix 套接字逐条发送本机管理员命令，实际检查 UID 和 Ed25519 签名。执行结束后模拟所有者重新校时并续签同一授权，确认维护锁仍有效，再恢复通道补报原步骤结果和恢复报告。

## 运行结果

本次最终复核使用临时 Hub `cloudhelm-p1-8a5f6d2e515f`、专用 Docker 进程 `93445` 和应用环境 `ch-a06b18213083ae60ad1d0883f06dff37`。下表时间为 2026-12-20 UTC。恢复时探针按实际运行的前端来源访问页面，表中列出本次恢复操作 ID。

| 环境修订 | 动作 | 操作 ID | 健康观察时间 | 采样次数 |
|---|---|---|---|---:|
| 1 | 首装 `0002` | `deployment-2b03ed678389cb1e9285719d9c7865dfa7d030beec0f8823cdc3bd0f1d59f6d1` | 02:33:09.052280Z 至 02:33:43.070413Z | 12 |
| 2 | 升级至 `0003` | `deployment-f2ea66363a8d232009f0879966f02091a14e696f9bcb43fe80f3cc7989eef847` | 02:34:01.161310Z 至 02:34:34.470542Z | 12 |
| 3 | 后端重启并交还 | `recovery-2ba72d0567324a8abd8e7821f3c04bc3` | 02:34:41.912667Z 至 02:35:16.104691Z | 12 |
| 4 | 部署 `0003-r2` | `deployment-cab60985653d4cbacf09ac64418de14abe0769485be93c0b3ffdd8f8e1971f56` | 02:35:36.088189Z 至 02:36:10.577247Z | 12 |
| 5 | 前端切回 `0003` 并交还 | `recovery-fef89906b6e6447d88afbf7429e42b5d` | 02:36:14.285182Z 至 02:36:49.801764Z | 13 |

1. 维护 `maintenance-473e0fa4a6954967b05f7e14be441d2e` 只重启后端。容器 ID 前 12 位仍是 `f8a15a0f7b6e`，镜像未变，启动时间从 02:33:58.691143616Z 变为 02:34:36.595866703Z。前端 `256c3c4981dc` 和 PostgreSQL `7d83fa46d3a2` 的 ID、启动时间和镜像都未变。交还后使用执行器版本 2 完成下一次普通部署。
2. 维护 `maintenance-006496771b2045e0bff51b340ffa381e` 先尝试首装版本，因迁移链不同收到 `emergency_source_incompatible`。改用修订 2 中已验证的归档后，前端容器从 `3f3cc99fb18f` 换成 `46f32c897fed`，镜像摘要前 12 位从 `72918603fd25` 变回 `176c23df845c`。首页标题也由 `0003-r2` 变回 `0003`。后端 `c29eaa06a61c` 和 PostgreSQL 均未重启。
3. 两次恢复后，数据库版本仍为 `0003_notes_title`，版本行的 `xmin` 为 `746`，标题索引 OID 为 `16422`，两个索引定义均通过核对。脚本在重启前、重启后、切换后各写入一条便签，最后通过前端的 `/api/notes` 逐项比对三条记录。
4. 修订 5 保留后端和前端各自的操作 ID，整套环境的观测结果中 `release_id` 和 `config_revision_id` 均为空。执行器版本 3 上报现场后，Hub 生成新计划 `plan-ffbf50c98b52d0c417bac61c5e3d490b0033ecf6586267e2d682b5334b20ab84`。该计划未审批或部署。

命令退出码为 `0`。脚本在专用 Docker 中清理容器、卷、网桥和镜像标签，核对容器与卷为空后退出。按本次 Hub 的 Compose 项目名复查，宿主上容器、网络和卷均为零，`55531` 与 `55532` 已释放，临时目录 `/tmp/p4e-nmbs5z3r` 已删除。

## 维护锁与交还

- 脚本持有原部署使用的绑定锁时，可以登记维护，制定恢复计划返回 `remote_binding_busy`。松开绑定锁后，普通部署仍因 `remote_maintenance_active` 无法启动。每次完成恢复后，重复执行都返回 `emergency_action_already_bound`。
- 上报后，Hub 记录 `awaiting_hub`，拒发普通许可，返回 `remote_execution_gate_closed`。Hub 管理员按恢复结果摘要和资源范围审批后，状态变为 `awaiting_local`。这时即使用新执行器版本轮询，结果仍为 `waiting_authorization`。
- 目标机核对交还决定、现场和本机管理员签名后解锁。重复上报返回原记录，Hub 状态为 `handed_back`。原部署因 `remote_control_identity_stale` 不能再启动。

## 排查记录与范围

早期在共享 Docker 上核对现场时，Docker 29 的镜像没有 `Config.User` 字段，容器的同一字段为空字符串，导致默认用户被误判为配置变化。[恢复动作](../../../services/remote-agent/recovery.py)现将缺省用户按空字符串比较，仍核对非默认用户、启动命令和入口。

另一次在普通部署前签发授权，进入维护时遇到 `emergency_clock_untrusted`。单独采样观测到 WSL 系统时间相对 `CLOCK_BOOTTIME` 跳变约 2.93 秒。产品仍按 1 秒阈值拒绝，演练改在每轮维护前签发授权，并覆盖续签后继续交还。

共享 Docker 的一次旧前端切换没有返回恢复报告。当时脚本直接读取 `report`，只留下 `KeyError`，无法从该次记录确定原因。脚本已改为输出本机命令的错误码。随后在专用 Docker 上完整跑通。单独运行 `.venv/bin/python -B -X utf8 -m scripts.p4_emergency_actions_check` 也通过，覆盖模拟的资源、镜像、归档变化及动作中途撤权。

首轮专用 Docker 验证使用 `ch-8c604461eeb2b5ed97d543b9e95a9039` 和 `cloudhelm-p1-b7b775486f07`。该轮在停止 HTTP 监听后、登记维护前模拟所有者签发授权，交还修订为 3、5，命令退出码为 `0`。清理后按 Compose 项目名复查容器、网络和卷均为零，`/tmp/p4e-bwtglzas` 已删除。最后一次复核将签发提前到停止监听之前。

本次实际运行便签前端、后端、PostgreSQL、Hub 远端通道、普通许可和本机签名命令。脚本在同一进程中调用 Hub 管理处理器和 Remote Agent，使用同一 WSL 账号模拟两方管理员。中断期间 Hub 保留原有进程身份和数据库。

[许可演练数据](../../../scripts/p4_permits_fixture.py)提供构建记录、正式验收引用和审批前检查，DBOS 入队只记录操作 ID。归档解包沿用[本机便签演练](local-delivery.md)。本次未覆盖整组配额、跨机 HTTPS、生产安装、独立账号分工、Desktop 操作或人工验收。生产应急入口保持关闭。
