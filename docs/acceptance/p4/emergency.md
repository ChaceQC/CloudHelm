# P4-07、P4-12 本机应急恢复与控制权交还

## P4-12 销毁原库后在还原库重新交还和部署

2026-12-20，在 `dev` 的 `b5d44c2` 加本批改动上，运行 `wsl.exe -d Ubuntu-24.04 -u cloudhelm --exec .venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restore`，退出码为 0。原库销毁后，所有核对、重新审批、交还和部署都在还原库完成。下文保留早先切回原库的对照记录。

1. 临时项目先部署到环境修订 1，断线后登记维护 `maintenance-fb18215e429d46d48ec192172c56edd4`。模拟重启后端，确认只执行一次。备份时间 `2026-12-20T15:37:49.989828Z`，清单 SHA-256 为 `5f98d119ed429d8f1b521a6c55be9009e022bb6276462f5b45c02b2397108946`。原库在备份后记录审批 `c58d8f3fdfde459fbf773de5216c2f2f`。停写、导出、销毁源库后，从备份还原到另一个临时 PostgreSQL 实例，恢复编号 `2db384a608e34528b991b11008621d7e`。
2. 补记时核对目标机的原 SQLite 账本和停写记录。错误的事件编号和重复提交的旧摘要均被拒绝。补记后只剩维护锁与执行器版本不一致，授权仍被拒绝。另用一份版本相同、自报空闲的盘点文件，也因缺少解锁确认被拒绝。
3. [演练通道](../../../scripts/p4_handback_channel.py)只在进程内处理这次维护，用新凭据核对原步骤结果和报告。重新核对编号为 `f4dc2d59a50e4c0d87fe5499461e94b8`。项目所有者用新会话审批，命令为 `1cc000a1e7b14685b0fcb14512a21276`。本机管理员试用旧决定摘要，收到 `emergency_handback_mismatch`，维护锁仍在。改用新决定确认，重复上报得到原解锁记录，环境修订升到 2。
4. 重新盘点后，隔离库仍为 `recovery_required`，有效用户会话和节点凭据均为 0。换用另一份停写记录，仍报命令和事件不一致。用原停写记录核对，只有本次交还新增的一条命令及三条事件另行列出，其他内容与停写时相符。按最新核对摘要授权，返回 `ready`。
5. 在还原库签发新的普通会话和节点凭据，启动回环 HTTP 通道，查到 `handed_back`。新操作 `deployment-610ff3133b8bf9e442dd361769735e74a14b959f821a596428585814cbcfc0ca` 五步成功，许可全部来自双方刚确认的 Hub 身份。执行器版本为 2，环境修订为 3。

排查中，普通通道另生成身份时，目标机拒绝第一条新许可并报 `remote_control_identity_stale`。改为同一进程沿用还原时新建的身份和时钟，保留目标机校验。另一次原库仍有维护连接，改为先关闭连接池。重试期间曾遇到 `emergency_clock_untrusted`，确认 WSL 已校时后重新演练，未改变时钟检查。

本次使用临时 PostgreSQL、SQLite 和本机签名命令。脚本用同一 WSL 账号模拟两方操作，隔离期间未开放普通 API 和 Worker。业务容器、发布输入和工作流入队沿用许可演练的模拟实现。尚未验证两名独立管理员、跨机交还或生产应急。退出后复查临时目录、两个套接字挂载和端口 `55658` 已清理。

## P4-12 还原库补记原审批

2026-12-20 在 `dev` 的 `1c9461f` 加本批改动上，用下节的 WSL 命令、临时 PostgreSQL、SQLite 和回环通道运行。业务容器由脚本模拟，同一 WSL 账号代两方操作。两轮均补回原审批，解锁前 API 和 Worker 仍无连接权限。

- 第二轮在 `2026-12-20T15:10:05.655990Z` 备份，清单 SHA-256 为 `341def1cf26578d162862e2b74d40703f43961a8ca8c181e1fb396c8abe98ee6`。维护编号 `maintenance-9c54a24c8262415da475ed9f5759dc3a`，审批命令 `5653decf74284569a4379276622e3a61`，恢复编号 `12fa3ea446884e39bb7c46cb8602e7a6`。
- 将停写记录里的事件编号换成另一份报告的编号，重新计算文件摘要和核对摘要后仍收到 `recovery_handback_basis_mismatch`。换回原件后，[补记命令](../../development/p4-backup.md#仅补记一份待本机确认的交还审批)核对了报告和原审批决定，数据库里各有一条上报和审批事件，维护审计与返回内容相符。重用原核对摘要收到 `recovery_review_changed`。
- 再次核对，命令、事件和目标机登记均与停写记录一致。Hub 登记版本 2，目标机持锁并使用版本 1，授权返回 `recovery_unresolved`。另用一份自报空闲且版本为 2 的盘点文件，Hub 缺少解锁记录，仍报告 `handback_unconfirmed`。旧会话和旧通道凭据均保持撤销。
- 本轮销毁还原库后在原库用新通道重新核对，编号 `c19ea46a163e4d338ed4f44c17cba50e`。交还后再次部署到环境修订 3，5 条许可均来自新通道。此轮仅验证原库重新交还。

## P4-12 还原审批前的备份，发现维护锁后保持隔离

2026-12-20，在 `dev` 的 `5b548bd` 和当时的改动上运行[旧备份交还演练](../../../scripts/p4_emergency_restore.py)，退出码为 `0`。**还原库拒绝恢复服务。重新交还和部署在保留的原库上完成。**

从 Windows 仓库根目录执行以下命令。使用 WSL Ubuntu-24.04、Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 服务端 16.13、客户端 16.16 和 OpenSSL 3.0.13。本机已有[备份演练指定的 PostgreSQL 镜像](../../../scripts/p4_backup_drill.py)，两个临时实例各自只挂载私有 Unix 套接字目录，未联网或映射数据库端口。Hub 远端通道只监听 `127.0.0.1:55658`。

```powershell
wsl -d Ubuntu-24.04 -u cloudhelm --exec .venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restore
```

1. 首装后，目标机上报环境修订 1。断开通道，登记维护 `maintenance-1a50e1547950401f92d4f074284b869f`，模拟重启后端。恢复操作 `recovery-a543dbd1d420480598fafacb234e43f8` 只执行一次。重连上报后暂停通道、关闭业务连接池，于 `2026-12-20T14:17:45.703903Z` 用 `pg_dump` 备份原库。清单 SHA-256 为 `f3d53138e887320704f19c1a9eb02975745577209cd7f0d02ef24f82a0baa9e5`。
2. 原库恢复监听，登记审批 `cf75221a40ca4cf5a5f43a015b75e99a`，Hub 将登记的执行器版本升到 2。目标机查询到决定，尚未签名解锁，仍使用版本 1。再次停写，导出最新任务和操作记录，在另一个 PostgreSQL 实例用 `pg_restore` 还原较早的备份，恢复编号为 `c8198dd0c0c74726b28625e98dad3e57`。
3. 还原库中该维护只有原始上报事件，报告内容与目标机一致。旧会话和目标机通道凭据均已撤销。对比停写记录，`changed_operations` 列出 `commands`、`events` 和 `targets`。盘点原 SQLite 账本时，`target_unresolved` 显示 `maintenance=true`，没有待查操作或额外绑定。提交本轮核对摘要和安装编号申请启动，返回 `recovery_unresolved`。复查库内状态仍为 `recovery_required`，API 和 Worker 均无连接权限。
4. 销毁还原库后，Hub 切回原库，目标机重新打开原账本。更换 Hub 通道身份后，查询旧决定收到 `emergency_handback_mismatch`。重报原报告，按核对编号 `ce70c96f19fc489a9ca2ccd092673a8d` 重新审批后，用旧摘要确认仍收到 `emergency_handback_mismatch`，维护锁仍在。
5. 目标机按新决定签名交还，环境修订升到 2。再部署操作 `deployment-a999e45e0c373c245eab1d1f13bbf824bb832cbf39e1d4081b5c4e1225fcc2db` 成功，五步许可都来自新通道，环境修订升到 3。原库继续写入后，本次停写记录已过期。

[还原核对](../../../modules/workflow/recovery_compare.py)发现未解锁的维护记录会阻止[授权启动](../../../modules/workflow/recovery.py)。本轮验证发生在补记审批入口实现之前。

本次使用真实 PostgreSQL、SQLite 账本、签名命令和回环 HTTP。同一 WSL 账号模拟双方管理员，业务容器和现场观测使用模拟响应，发布资料与入队沿用[许可演练](../../../scripts/p4_permits_fixture.py)。未验证独立管理员操作、真实业务容器、整机故障或原库丢失。结束后复查，`/tmp/p4-handback-c3tokgsz` 已删除，两个套接字目录均无关联容器，`55658` 已释放。生产应急入口保持关闭。

同日用上述命令复跑一次，退出码为 `0`。备份时间为 `2026-12-20T14:31:06.933845Z`，清单 SHA-256 为 `612041182220f67f7c79ed09fa4da1a8fc39e74ccf6836c0b6426b4541671743`。本次恢复编号为 `6d13393a47c2486ba3557ee5d3ed5db2`，还原库仍因上述三类差异和维护锁拒绝启动。

切回原库后按核对编号 `3389a24d482d4c68aa7e4ee5b80b2f5e` 重新交还，五步都取得新通道许可，部署成功，环境修订升到 3。复查确认 `/tmp/p4-handback-kbzt3wzy` 已删除，两个套接字目录均无关联容器，端口 `55658` 已释放。

## P4-12 重开目标机账本，重新交还后再部署

2026-12-20，在 `dev` 的 `35ad797` 和本批未提交改动上运行[断点恢复演练](../../../scripts/p4_emergency_restart.py)，退出码为 `0`。从 Windows 仓库根目录执行，使用 WSL Ubuntu-24.04、Python 3.12.13、Docker Engine 29.1.3 和一次性 PostgreSQL。

```powershell
wsl -d Ubuntu-24.04 -u cloudhelm --exec .venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restart
```

本次 Hub 为 `cloudhelm-p1-56966fe23f8b`。脚本在回环地址上运行 Hub 远端通道，使用 Remote Agent、Unix 套接字、Ed25519 签名和 SQLite 账本。普通部署和本机恢复均模拟容器响应。发布资料、验收引用和入队记录沿用[许可演练](../../../scripts/p4_permits_fixture.py)。

1. 初次部署 `deployment-1dfe8d2cdaa09b000d7c61cc9a4aee99059cae5eb12153f939efc9ab4cc54776` 完成后，断开通道，登记维护 `maintenance-d3ffce3382774686b3bc91b1df3d80c9`。模拟后端重启操作 `recovery-5738b54462964439bfc5bca3f69e5c97` 只执行一次，重复确认返回 `emergency_action_already_bound`。
2. 首次审批后关闭账本，重新打开同一文件并新建 Agent，重新核验原签名授权。按原维护编号查询，报告仍在，本机尚未解锁。停掉 Hub 通道后，查询决定返回 `remote_connection_unavailable`。
3. 通道身份从 `hub-2d2f5159aaaf41a594a0c73506048ee7` 变为 `hub-0a8684ae0373428a900431e8f755e872`。查询旧决定返回 `emergency_handback_mismatch`，普通轮询仍为 `waiting_authorization`。重报原报告后，Hub 要求携带核对编号 `c3e2103f81904a1ea7c2ecc2d85bc6dc` 重新审批。审批后用旧摘要确认仍返回 `emergency_handback_mismatch`，本机保持上锁。
4. 本机按新决定签名确认后，Hub 显示 `handed_back`，环境修订和执行器版本都从 1 升到 2。重新编制并审批同一 Release 的部署计划，新操作 `deployment-5d1d2b80ea803553dda8b7af8e9161cf17f64082966bbd41e79ecba97646e25b` 在 Hub 显示 `succeeded`。SQLite 中五个步骤的许可都来自新通道身份，环境修订升至 3。

复查本次 Compose 项目，容器、网络和卷均为零，回环端口 `55649`、`55650` 均已释放。本次由同一 WSL 账号模拟双方管理员，重建了应用对象和通道，保留原 PostgreSQL 数据。未验证整机重启、旧备份还原、独立管理员操作或换身份后的真实业务容器部署。

## P4-12 交还中断后更换 Hub 通道身份

2026-12-20，使用 `dev` 的 `35ad797` 和本批未提交改动，在 WSL Ubuntu-24.04、Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 16.13 和 OpenSSL 3.0.13 上完成三项定向检查。从 Windows 仓库根目录运行，最终退出码均为 `0`。

```powershell
wsl -d Ubuntu-24.04 -u cloudhelm --exec .venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_hub_check
wsl -d Ubuntu-24.04 -u cloudhelm --exec .venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_resume
wsl -d Ubuntu-24.04 -u cloudhelm --exec .venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_local_check
```

[常规交还](../../../scripts/p4_emergency_hub_check.py)和[中断后重新交还](../../../scripts/p4_emergency_resume.py)各自使用一次性 PostgreSQL，通过 FastAPI 的测试客户端调用管理和远端接口。输入为前端切回旧制品、后端保留当前版本的模拟报告。常规交还只写入一次上报、审批和解锁事件。交还后若服务观测与报告不同，Hub 返回 `replan_required`。

中断检查使用临时 Hub `cloudhelm-p1-c453995fbc3f` 和维护编号 `exercise`。原操作为 `deployment-fed5508f2d96f67ab254f2c47980aa6ba50f06080c15f9f38c848e8deded05c6`。首次审批后，脚本关闭测试通道，在同一数据库上重新创建远端应用。通道身份从 `hub-41a2bd2000ba465e92e14eabfea0a656` 变为 `hub-3c4ebc5fb00d4f12bbe1de9e94eab118`。

| 操作 | 实测结果 |
|---|---|
| 查询旧决定、提交按旧决定生成的首次解锁消息 | 两次都收到 `emergency_handback_mismatch`。轮询仍返回 `waiting_authorization`，普通许可被拒绝。 |
| 新通道两次提交原报告 | 原报告内容未变，状态回到 `awaiting_hub`，当前决定为空。只新增一次核对，编号为 `8bc5b9dee3ec4a899b936e424553ab78`。 |
| 原请求按原键重试，再换新键但漏传核对编号 | 原键查回旧审批 `2c273d62dae14efebf24bd743018f771`。新键请求收到 HTTP 409 和 `emergency_handback_mismatch`。 |
| 携带核对编号重新审批 | 新审批为 `c6aa15a3ae6d4d8daf745c3d710c5f34`，执行器版本仍为 2。旧解锁消息仍被拒绝，普通许可仍暂停。 |
| 按新决定构造本机确认并提交两次 | 状态为 `handed_back`，轮询返回 `idle`。恢复操作 `drill-recovery` 写入环境修订 3。 |

数据库按顺序保留 `maintenance.reported`、`maintenance.approved`、`maintenance.rechecked`、`maintenance.approved`、`maintenance.unlocked`。运行后复查，上述临时 Hub 的容器、网络和卷均为零，两个脚本用过的回环端口 `55647`、`55648` 均已释放。

[本机检查](../../../scripts/p4_emergency_local_check.py)使用实际 Unix 套接字、签名校验和 SQLite 账本，模拟 Docker 现场和 Hub。首次执行时，成功报告新增的现场核对访问了模拟后端没有的 `docker` 属性。补齐现场模拟后复跑通过。现场环境修订变化时返回 `remote_actual_state_drift`，原步骤结果和恢复报告都未发出。现场恢复一致后可上报原报告，本机解锁后丢失响应也能重传原解锁记录。

这三项检查分开执行，未重启整台 Hub 或目标机，未从旧备份或丢失的账本恢复，未用两个独立管理员账号操作，也未在换通道后再部署业务容器。目标机已解锁而 Hub 未登记时，若通道身份已变，仍需[双方另行核对](../../development/p4-emergency-hub.md#交还中断后继续)。生产入口保持关闭。

## P4-07 断开通道后恢复业务容器

2026-12-20 在本机 WSL 完成自动演练。Hub 远端通道不可用时，目标机按本机签名命令重启了便签后端，另一次只把前端切回数据库兼容的旧版。两次重连后都完成交还。执行器版本从 1 依次升至 2、3，环境修订经普通部署和两次交还升至 5。

以下记录对应当时保留 Hub 通道身份的脚本。当前脚本在首次审批后还会更换通道身份并重新交还。这一步在上面的 P4-12 演练中使用模拟容器验证，尚未在专用 Docker 上复跑。

### 复现环境

本次使用 `dev` 的 `0cadf96` 和同批未提交的演练改动。WSL Ubuntu-24.04 上使用 Python 3.12.13、OpenSSL 3.0.13、Docker Engine 29.1.3、PostgreSQL 16.13。运行前准备[便签演练使用的三份镜像](local-delivery.md#如何复现)，确保宿主回环端口 `55531`、`55532` 空闲。从 Windows 仓库根目录执行以下命令，本次已安装项目依赖的 Python 路径为 `/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python`。

```powershell
wsl -d Ubuntu-24.04 -u root --exec unshare --mount --propagation private /home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -u -B -m scripts.p4_live_emergency
```

[目标机环境](../../../scripts/p4_archive_live_host.py)在私有挂载和网络命名空间中启动本次专用的 Docker 和 containerd，使用 4 GiB 的 ext4 临时盘。前端只占用该网络中的 `127.0.0.1:58080`。宿主 Docker 用于导出本机镜像、读取前端首页文件和启动本次 Hub 数据库。

[演练脚本](../../../scripts/p4_live_emergency.py)先通过[临时 Hub](../../../scripts/p4_live_emergency_hub.py)创建环境、配置和部署计划。Hub 使用一次性 PostgreSQL，Remote Agent 使用 SQLite 账本。远端通道只监听 `127.0.0.1:55532`。每次普通部署都经回环 HTTP 下载三份 OCI 归档，依次申请五个步骤的许可，上报执行结果，再核对 Hub 上的部署状态。

每轮维护前，脚本模拟所有者为本轮安装和绑定签发演练授权。脚本停止 Hub 的 HTTP 监听，确认远端轮询返回 `remote_connection_unavailable`，并移除本机执行后端的通道引用。随后经 Unix 套接字逐条发送本机管理员命令，实际检查 UID 和 Ed25519 签名。执行结束后模拟所有者重新校时并续签同一授权，确认维护锁仍有效，再恢复通道补报原步骤结果和恢复报告。

### 运行结果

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

### 维护锁与交还

- 脚本持有原部署使用的绑定锁时，可以登记维护，制定恢复计划返回 `remote_binding_busy`。松开绑定锁后，普通部署仍因 `remote_maintenance_active` 无法启动。每次完成恢复后，重复执行都返回 `emergency_action_already_bound`。
- 上报后，Hub 记录 `awaiting_hub`，拒发普通许可，返回 `remote_execution_gate_closed`。Hub 管理员按恢复结果摘要和资源范围审批后，状态变为 `awaiting_local`。这时即使用新执行器版本轮询，结果仍为 `waiting_authorization`。
- 目标机核对交还决定、现场和本机管理员签名后解锁。重复上报返回原记录，Hub 状态为 `handed_back`。原部署因 `remote_control_identity_stale` 不能再启动。

### 排查记录与范围

早期在共享 Docker 上核对现场时，Docker 29 的镜像没有 `Config.User` 字段，容器的同一字段为空字符串，导致默认用户被误判为配置变化。[恢复动作](../../../services/remote-agent/recovery.py)现将缺省用户按空字符串比较，仍核对非默认用户、启动命令和入口。

另一次在普通部署前签发授权，进入维护时遇到 `emergency_clock_untrusted`。单独采样观测到 WSL 系统时间相对 `CLOCK_BOOTTIME` 跳变约 2.93 秒。产品仍按 1 秒阈值拒绝，演练改在每轮维护前签发授权，并覆盖续签后继续交还。

共享 Docker 的一次旧前端切换没有返回恢复报告。当时脚本直接读取 `report`，只留下 `KeyError`，无法从该次记录确定原因。脚本已改为输出本机命令的错误码。随后在专用 Docker 上完整跑通。单独运行 `.venv/bin/python -B -X utf8 -m scripts.p4_emergency_actions_check` 也通过，覆盖模拟的资源、镜像、归档变化及动作中途撤权。

首轮专用 Docker 验证使用 `ch-8c604461eeb2b5ed97d543b9e95a9039` 和 `cloudhelm-p1-b7b775486f07`。该轮在停止 HTTP 监听后、登记维护前模拟所有者签发授权，交还修订为 3、5，命令退出码为 `0`。清理后按 Compose 项目名复查容器、网络和卷均为零，`/tmp/p4e-bwtglzas` 已删除。最后一次复核将签发提前到停止监听之前。

本次实际运行便签前端、后端、PostgreSQL、Hub 远端通道、普通许可和本机签名命令。脚本在同一进程中调用 Hub 管理处理器和 Remote Agent，使用同一 WSL 账号模拟两方管理员。中断期间 Hub 保留原有进程身份和数据库。

[许可演练数据](../../../scripts/p4_permits_fixture.py)提供构建记录、正式验收引用和审批前检查，DBOS 入队只记录操作 ID。归档解包沿用[本机便签演练](local-delivery.md)。本次未覆盖整组配额、跨机 HTTPS、生产安装、独立账号分工、Desktop 操作或人工验收。生产应急入口保持关闭。
