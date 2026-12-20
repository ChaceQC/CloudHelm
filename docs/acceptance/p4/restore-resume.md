# P4-11 从还原库启动 Hub API 和 Worker

## P4-15 从独立节点取回日常 Hub 备份

2026-12-20 在 `dev / e5b0251` 工作区使用本轮修改后的脚本。WSL Ubuntu 24.04 的 `cloudhelm` 用户运行 `/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -B -u -m scripts.p4_restore_resume`，按[取回说明](../../development/p4-backup.md#7-取回演练用的加密副本)配置 Windows OpenSSH。Debian 13 节点只收到 `hub.age` 和 `stopped.age` 两份密文，分别为 624,984 和 1,612 字节。上传用时 5.321 秒，清单 SHA-256 为 `5078166c2a3d7f7033374ddf883ea611aaa18c01b02a82a12d5ea6d842ee9682`。

初始工作流入队后停写。此时还没有构建记录，日常备份包含数据库、托管 Git 和空的制品索引。删除 WSL 中的备份、密文、停写记录和托管 Git，开始销毁临时原库时计为故障。解密身份和可信摘要仍在 WSL，Runner 和 Remote Agent 使用演练账本。

| 实测节点 | 时间 |
| --- | ---: |
| 数据库恢复点距故障 | 5.526 秒 |
| 故障至取回、解密并核对备份 | 2.649 秒 |
| 故障至新会话通过 API 查到待办工作项 | 14.086 秒 |
| 故障至两次启动 Worker 并再次查询 API | 39.118 秒 |

恢复编号为 `20ee65be9d5142a7940513f573e76ad2`，还原的 Git 提交 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11` 含 32 个文件。核对并授权后，两台 Runner 和目标机换绑，旧凭据、旧会话和旧事件流均被拒绝。任务 `c6600add7c034f9681c17ecbde13c2d4` 的版本从 3 变为 4。Worker 进程 `11635` 和 `11863` 先后启动，工作流 `task-initial-f57ced5a621f4edfb3e98d3fe5f24377` 只执行一次初始步骤，工作项 `fe257e5790b74306b28ffea7f4bc5026` 只有一条就绪事件。

命令退出 0。临时实例和目录于 `2026-12-20T12:46:24.702789Z` 清理，另行确认远端 SFTP 目录已删除。未测试解密身份丢失或整台 WSL 宿主不可用。

## 扩大停写核对范围后的复核

2026-12-20 在 WSL Ubuntu 24.04 以 `cloudhelm` 执行 `/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -B -u -m scripts.p4_restore_resume`，退出码 0。账号状态、项目权限版本、模型配置命令、目标机、资源池和 Runner 登记已计入对照摘要，隔离时撤销的会话不参与比较。

恢复编号 `37b53b856edb45a6a72217bd714d6f4e`。进程 `28547` 和 `29453` 先后查询任务 `aa275285f55a4b00b7fe9385ecc4f5af`。Worker 进程 `28777` 和 `29155` 先后运行，工作流 `task-initial-e6f596fbd8424b9588b1a436b1cdd7ad` 仅完成一次初始步骤。工作项 `82520c2f64604e8cab763cd6a21e4b9f` 只有一条就绪事件，任务版本从 3 升至 4。临时对象于 `08:28:50.888636Z` 清理。

另以 `.venv/bin/python -X utf8 -B -u -m scripts.p4_restore_compare_check` 验证，管理员只停用项目负责人，任务记录保持不变。此时 `changed_operations` 包含 `users`，授权返回 `recovery_unresolved`。[较新任务与迁移](restore-compare.md)的拒绝检查和无差异对照组也通过。退出码 0。

## 首轮还原

2026-12-20（Asia/Shanghai），在 `dev` 的 `35ad7978baa00a38a9ec40c7275db0cdd2f1b5a6` 工作区运行了[还原演练](../../../scripts/p4_restore_resume.py)，包含当时尚未提交的恢复代码和脚本。销毁原库后，使用另存的停写记录核对还原库，授权后启动了同版 API 和 Worker。原工作流执行成功，重启 Worker 后，初始步骤和工作项就绪事件仍各只有一条。

## 复现与输入

在 WSL Ubuntu 24.04 中以 `cloudhelm` 用户进入仓库根目录运行。使用 Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 16.13、DBOS 3.2.0 和工作流版本 `0.7.0`。

```bash
.venv/bin/python -X utf8 -B -u -m scripts.p4_restore_resume
```

脚本先后启动两个无外部网络的临时 PostgreSQL 容器，各用独立的 Unix 套接字，不映射宿主端口。通过 Hub 应用处理器导入便签项目、启动任务，待初始工作流入队后备份 `hub` 库、Git 仓库和空制品目录。另存的停写记录包含 1 个任务、0 份完成报告。销毁第一个容器后，在第二个容器中还原到 `restored` 库。

| 本次输入和记录 | 编号 |
| --- | --- |
| 便签项目和导入提交 | `p4-notes`，`7ec1ab83bdc963b4d6521d832f7f53f7a874dc11` |
| 任务 | `f4fc026becea4048baa9190a2ee17243` |
| 工作流 | `task-initial-61e68eb0d22e47b3b686c3dc8d2f53b8` |
| 工作项 | `7fd7b8f61d50410e9f138eb39f5cd9aa` |
| 恢复编号 | `5f83ae9360ed4684b6e86cb12c3ef485` |

## 实际结果

| 检查 | 观察结果 |
| --- | --- |
| 还原后隔离 | 状态为 `recovery_required`。使用其他恢复编号查询返回 `recovery_identity_mismatch`。API、Worker 数据库角色都无法连接，实际启动 Worker 返回 `database_unavailable` 并以 1 退出。还原后的 Git 提交、文件树、清单摘要和 32 个文件与导入记录一致。 |
| 核对与授权 | 缺少停写记录和目标机盘点时报告 `task_inventory_missing`、`target_inventory_scope`。篡改停写记录的预期摘要返回 `recovery_inventory_digest_mismatch`。目标机有维护锁时授权返回 `recovery_unresolved`。解除演练锁并重新盘点后，遗漏工作流、遗漏目标机、缺少资源池登记或使用旧登记均被拒绝。补齐后授权返回 `ready`，按恢复编号查询为 `authorized`，原工作流仍为 `ENQUEUED`。 |
| 执行器重新登记 | [共享池](../../../scripts/p4_restore_runner.py) `shared` 的两台 Runner 换绑到本次恢复编号，资源版本从 1 增至 2。旧本地登记、旧凭据和旧版本的连接均被拒绝。重新登记[目标机](../../../scripts/p4_restore_remote.py) `p4-installation` 后，旧凭据和旧执行器身份均被拒绝，新身份轮询返回 `idle`。 |
| 第一次启动 API | 进程 `2506` 读到任务版本 3，唯一工作项为 `pending`。 |
| 启动并重启 Worker | 进程 `2746` 和 `3327` 先后启动并正常退出。两次查询原工作流均为 `SUCCESS`，均只有 1 个 `collaboration.task_initial.apply.v1` 步骤和 1 条 `task.initial_work_item_ready` 事件，事件对应原任务的版本 4。 |
| 再次启动 API | 进程 `3817` 读到同一任务版本 4，工作项编号不变，状态为 `ready`。两次 [HTTP 查询](../../../scripts/p4_restored_api.py)都拒绝备份前的会话（401）。新会话读取任务成功，沿用旧事件流返回 409 和 `snapshot_required`。重新获取的项目快照均与任务一致，新事件流中工作项就绪事件分别为 0 条和 1 条。 |

脚本于 `2026-12-20T07:02:17.563821Z` 报告临时实例和目录已清理，退出码为 0。

## 验证范围

本次在同一台机器上另存停写记录，备份与停写之间没有新增业务变更。已完成任务、备份后发生的合并或迁移、异地取回副本和凭据均未在本次演练中验证。

Runner 使用独立 SQLite 账本，模拟空闲宿主的 Docker 查询和系统目录。目标机账本没有部署环境。两类执行器都通过应用处理器核对身份，未启动独立执行器服务或检查运行中的资源。客户端使用 HTTP 脚本，未运行原生 Desktop 或进行人工验收。
