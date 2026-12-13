# P1 原部署核对与首次安装收尾 r1

> 日期：2026-10-28（Asia/Shanghai）。本轮候选版本为 `0.9.0`，工作流应用版本保持 `cloudhelm-hub/0.7.0`，新隔离库迁移版本为 `0010_p1_archive_closeout`。
> 规则依据：[D02](../../design/02-execution-recovery.md) v4.7.2、[D04 §9.4](../../design/04-release-deployment.md#94-首次安装进入运行前的受控收尾) v4.7.2；实施分工见[实施约定](../../implementation/p1-archive-closeout.md)。
> 说明：以下结论仅对应本文列出的原始资产、测试输入与环境，不代表完整交付、通用恢复能力或人工产品验收。详细进度与运行记录见 [PROJECT_PROGRESS.md](../../../PROJECT_PROGRESS.md#2026-10-28原部署事实核对与受控收尾-c06c07)。

## 原操作标识与只读取证方法

本次核对沿用原 Operation `deployment-e7cf429d83b9dd9f5cd8b1a7473bf02c94f5c257f5ff55eceab80cc2249c4d0b`、计划摘要 `sha256:e7cf429d83b9dd9f5cd8b1a7473bf02c94f5c257f5ff55eceab80cc2249c4d0b` 以及安装 ID `installation-3c8559b10db945dc8edb66507b0e1723`，没有新建替代操作。

远端取证窗口为 `2026-10-28T04:16:27.284583+00:00`～`04:17:06.078281+00:00`，目标主机内核为 `6.12.107+deb13-amd64`（x86_64）。脚本通过只读 `debugfs` 和 `O_NOATIME` 从原 ext4 镜像中提取 SQLite 主文件与 WAL，先保存为只读副本，再复制到临时目录供 SQLite 读取 WAL。整个过程未挂载原镜像、未直接打开原库、未启动原服务；取证前后校验原镜像的 SHA-256 及 atime/mtime/ctime 均未变化。

本机脚本与脱敏结果保存在被 Git 忽略的 `.thesis-work/p1-closeout-audit/capture-20261028T041625Z/`。远端采集脚本 SHA-256 为 `866c8d1cb13177cb47fa2c04bb51d69eddee5a0d27be117b9f64f9704ebe29fe`，隔离收集脚本为 `45b80cb083cba9b4f0cabc4e52acaaf4aadbc21761b5741e194c19136089d112`。副本分析环境为 WSL Ubuntu-24.04、Python `3.12.13`、SQLite `3.53.1`。

| 原始资产 | 字节数 | SHA-256 |
| --- | --- | --- |
| 8GiB ext4 镜像 | 8,589,934,592 | `21e9ae56c0c819bcf927147f4ce61b57320deb4a2466fab631a985b4a0170232` |
| SQLite 主文件 | 4,096 | `0ab48b25cba617ed3a4acca0161813b314c095ef63544bb4af60769eb1012977` |
| SQLite WAL | 144,232 | `e09a4fd1a5add418b2e17ab80a6a47329a356eb880b6b1a241efc9d75c489b65` |
| backend 部分归档 | 49,152,000 | `78f2416ac477752b17dc291910881f326c83dc33b0815e55daba25ccc08bd52f` |

## 原始账本与宿主机状态

| 核对项 | 实际状态 | 收尾处理结论 |
| --- | --- | --- |
| 完整主文件与 WAL | `integrity_check` 为 `ok`；`lineage` 唯一且匹配原安装；Operation payload、绑定关系和计划摘要一致 | 必须同时读取主文件和 WAL 才能完整核对原操作，不能只看 4KiB 主文件 |
| Operation 与许可 | 原 Operation 仍为 `active`；有 1 个已接受的 `artifact_prepare` 许可（`closed=0`），关联已启动意图 | 许可过期不代表操作已永久关闭，此时还不能释放冲突绑定 |
| 意图与结果 | 有 1 条状态为 `unknown` 的 `artifact_prepare` 意图，本地 `result` 为 0 条；后四步无意图和已接受许可 | 无证据表明归档已完成，必须保留原 `unknown` 状态 |
| 物理进程 | 前后两次排查均无原 Agent、专属 dockerd/containerd、其他安装引用或打开原镜像的 fd；`/proc` 扫描无缺漏 | 原执行进程已停止，但仍需永久关闭旧启动路径 |
| systemd / cgroup | daemon 为 `inactive`、`disabled`；原专属 cgroup 不存在，进程数为 0 | 不能把“已发停止请求”等同于进程已停，也不得自动拉起 daemon 取证 |
| 存储与运行残留 | 镜像未挂载且无 loop 引用；容器目录与 overlay2 image ID 目录为空；部分归档仍在且无完成凭据 | 8GiB 镜像和部分归档仍归属原安装与原 Operation，磁盘空间尚未回收 |
| 批准与期限 | 计划 `start_before=2026-10-25T09:08:19.705220Z`，批准 `expires_at=2026-10-25T08:40:05.145318Z`，均已过期 | 不能继续执行原计划，新交付需重新生成计划并获取批准 |

此外，在 `2026-10-28T04:21:24.059210+00:00`～`04:21:24.273546+00:00` 期间，只读提取了保留的 Hub `pg_dump` 中已知表的非敏感列，全程未恢复也未连接数据库。该快照保存于 `2026-10-25T07:31:30.136820+00:00`，大小 443,582 bytes，SHA-256 为 `62218f8cba31cf914d83ab6977321c735425efc005d87e5a10b586cf72e30932`，与留存索引一致且提取前后未发生变化。

在这份**旧快照**中，原 Operation 对应 1 条 `grant`、0 条 Hub `result`，绑定仍指向原 `active` Operation，environment 和 config revision 均为 1，业务迁移版本为 `0008_p1_4_remote`。这与远端账本“已接受许可但未完成”的记录一致，但不能当作当前在线 Hub 的状态。提取脚本 SHA-256 为 `78ddddb371bb49c14ac91f3bff0b8b856d09858d546f629505e84fbb02a1d04d`，使用系统 Python `3.12.3` 和 `pg_restore 16.15` 读取归档（不代表产品运行环境版本）。

补充的只读存储核对确认：Docker 仓库/标签、镜像 ID 和容器数均为 0，overlay2 下只有空的 `l` 目录。原镜像文件在宿主机已分配 `123,695,104` bytes，ext4 已用块为 `291,631,104` bytes（含元数据），部分归档的逻辑大小及 inode 已分配空间为 `49,152,000` bytes。这三种统计方式互不叠加，也不代表可回收空间；后续容量核算仍按原镜像文件的完整大小 `8,589,934,592` bytes 计入占用。补充核对前后，镜像文件元数据与首轮一致。

## 新收尾入口的验证与适用范围

本次新增的收尾入口通过定向脚本验证，使用合成的部署输入、真实临时 SQLite 和新建隔离 PostgreSQL。最终 Hub 验证运行于 `2026-10-28T04:33:43.888506+00:00`～`04:33:57.171907+00:00`，42 项断言全部通过；输入摘要为 `sha256:ae8dc571e3c30ed9e506b9049d0c5617e73ce1731bea884dbb137a61001961e6`，234 个源码、依赖与夹具文件的集合摘要为 `c35eb27db2d390cfbc523a77d53be74dcf3444c1dcc66345c8d0def77f269a4a`。

验证过程使用真实认证、HTTP 接口、PostgreSQL 迁移/角色/命令事务以及 SQLite 历史数据，覆盖了回执不误释绑定、人工幂等收尾、事件与事实唯一性、保留原 `unknown`、后续绑定重投隔离以及残留磁盘占用核算。由于远端物理回执、原计划/许可和时钟参数为合成数据，该验证不能等同于真实目标机的收尾执行。

原目标机的只读取证结果不代表新收尾命令已经执行；原 SQLite、WAL、Hub 快照、8GiB 镜像和部分归档均保持封存。前期脚本修正、未复现的身份查询拒绝、远端 SQLite 验证、UTC 记录及具体覆盖项详见本轮进度记录。

该收尾入口仅支持 `expected_state.environment_revision=0` 的空环境首次安装，且本地意图尚未进入 `runtime_input_check`。已进入数据库迁移或服务更新、非空原环境、账本损坏或缺失、存在不明物理写入以及任意旧备份恢复场景，均不在本轮支持范围内。

本轮未原地改写原 Hub 或远端账本，也未代填人工收尾确认。后续需先准备好受支持的当前控制面和原安装维护输入，再按原操作 ID 执行关闭与收尾；完成后，才能基于新的时钟校对结果、当前版本号（generation）和完整的新计划申请交付批准。P1 整体收尾及进入 P2 的条件仍以[出口评审](exit-review.md)为准。
