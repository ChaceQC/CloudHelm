# P4-08、P4-09 旧 Hub 备份与较新的任务、部署记录

2026-12-20（Asia/Shanghai）在 `dev` 的 `cf59a23` 工作区完成隔离演练。两个场景分别改变任务记录和目标机状态。两次都列出全部待恢复工作流并确认目标机安装 ID，授权均被拒绝。还原库保持 `recovery_required`，API 和 Worker 仍无连接权限。

## 复现

在 WSL Ubuntu 24.04 的仓库根目录运行[演练脚本](../../../scripts/p4_restore_compare_check.py)。本次使用 Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 16.13、DBOS 3.2.0 和工作流版本 `0.7.0`。命令于 `2026-12-20T02:10:25Z` 结束，退出码为 0。

```bash
.venv/bin/python -B -m scripts.p4_restore_compare_check
```

演练使用两个无外部网络的临时 PostgreSQL 容器和私有 Unix 套接字，不映射宿主端口。第一个容器保存 Hub 演练库和还原库，第二个运行便签业务库。演练使用临时 Git 仓库、空制品目录和独立 SQLite 账本，结束后已清理两个容器和临时目录。

## 实际结果

| 场景 | 检查结果 |
|---|---|
| 备份及还原 | 通过任务和会话入口创建便签开发任务，前后端各有一个待执行 Run。演练部署计划审批后，任务初始工作流、两个 Run 和部署工作流均已进入 DBOS。使用 `p4_backup hub` 备份，分别还原到两个新库。 |
| 缺少独立资料 | 首次 `inspect` 同时返回 `task_inventory_missing` 和 `target_inventory_scope`。补齐资料后，相同状态的任务与空环境通过检查。 |
| 只有任务已完成 | 在独立对照库构造较新的 `completed` 状态和报告索引 `drill-report`，现场仍为空环境。唯一阻塞项为 `changed_tasks`，显示备份中的 `active` 和当前的 `completed`。用先前的检查摘要授权返回 `recovery_review_changed`，用本次摘要授权返回 `recovery_unresolved`。 |
| 只有远端已迁移 | 保持任务记录与备份一致。目标机在原操作下执行便签项目真实的两份 Alembic 脚本，迁移至 `0002_add_updated_at_index`，账本保留结果未知的步骤。现场盘点从实际 PostgreSQL 读取版本，报告 `changed_environments` 和 `target_unresolved`。新旧摘要分别因未解决的问题、检查内容变化而被拒绝。 |
| 核对未重放 | 拒绝授权后，4 个 DBOS 工作流仍为 `ENQUEUED`，2 个 Run 仍为 `queued`。目标库中迁移操作仍为 1 条。原操作 ID、输入摘要、数据库版本以及迁移记录和版本行的 `xmin` 均未改变。 |
| 状态一致的对照组 | 另一份还原库使用前一次还原的目标机盘点文件时返回 `target_inventory_mismatch`。按本次请求重新盘点后，授权返回 `ready`。 |

## 范围

脚本在同一 Python 进程内调用命令入口，未启动 API 或 DBOS Worker。重派和重放由启动前的隔离检查拦住。任务完成记录为演练构造的状态和报告索引，未执行正式验收或生成完整任务完成报告。部署制品和就绪检查使用许可演练夹具，账本中的迁移开始记录模拟结果丢失，实际运行了数据库迁移和版本查询。未部署前后端服务，也未验证跨主机文件传递、找回丢失的原库或恢复业务流量。

人工操作步骤和资料来源要求见[启动前比对任务和目标机](../../development/p4-backup.md#6-启动前比对任务和目标机)。
