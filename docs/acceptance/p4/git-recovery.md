# P4-09 Git 已合入，Hub 尚未登记

2026-12-20（Asia/Shanghai）在 `dev` 的 `1f413e0` 工作区完成[合并队列](../../development/p2-merge-queue.md)中断演练。Git 已更新临时仓库的目标分支，Hub 仍显示 `applying`。新进程按原尝试核对后，队列条目变为 `merged`。再次投递核对消息和原合入消息，目标分支没有重写，库中只有一条 `integration.merged` 事件。

## 如何复现

在 WSL Ubuntu-24.04 仓库根目录运行以下命令。本次使用 Python 3.12.13、Git 2.43.0、Docker Engine 29.1.3、PostgreSQL 16.13、DBOS 3.2.0 和工作流版本 `0.7.0`。脚本退出码为 `0`。

```bash
uv run --locked --offline --no-sync python -B -m scripts.p4_git_recovery
```

[演练脚本](../../../scripts/p4_git_recovery.py)在 `127.0.0.1:55553` 启动临时数据库。它复用[组合候选演练](sessions.md#组合候选和用户接管)的便签源码和前后端补丁，生成两个开发候选和一个组合候选。合并队列按组合候选执行三方合并准备，生成集成提交。Git 的写入只发生在临时 bare 仓库内。

## 中断和恢复

| 阶段 | 实际结果 |
| --- | --- |
| 设置中断条件 | 脚本在临时库构造 `applying` 状态，同一事务保存命令并将合入操作排入 DBOS。脚本直接调用 `MergeGitStore.apply`，按预期旧提交更新目标分支。返回 `merged` 后，子进程在向 Hub 登记前收到 `SIGKILL`。 |
| 离线检查 | `inspect_hub(switching=True)` 把该队列条目列为 `unknown`，原合入工作流为 `ENQUEUED`。新进程查询到队列仍在 `applying`，尚无合入事件。Git 原尝试显示 `applied`，分支指向准备阶段生成的集成提交。 |
| 登记一次 | 新进程通过 `MergeQueueApplication.advance(action="reconcile")` 请求核对，按入队的操作编号调用 Worker 合并处理器。核对后再次投递核对消息和原合入消息，两次均返回同一条目的 `merged` 状态。 |
| 复查 | 尝试编号、集成提交、分支引用文件的 inode 和纳秒修改时间保持不变。只有一条对应的合入事件，队列无活跃条目，`pending_merges` 为空。 |

本次队列条目为 `merge-entry-d4497945dcd04235b41a95e31d516e5c`，尝试为 `merge-attempt-d4497945dcd04235b41a95e31d516e5c`，集成提交为 `aabfca5123657097c2d876cbad1e5057d5ef8af6`。脚本结束后按临时项目 `cloudhelm-p1-7f6837c39cb9` 的标签检查，容器、卷和网络均已清理，端口已释放。

## 验证范围

本轮聚焦 Git 写入与 Hub 登记之间的中断。脚本直接设置受理状态，未执行最终构建、正式验收、人工审查或合入前的审批检查，恢复后也没有新增验收报告和审查结论。DBOS 负责持久化入队记录，脚本直接调用 Worker 处理器，未启动 DBOS 消费循环。中断时 PostgreSQL 和 Git 文件保留在本机，未模拟整机断电或恢复旧备份。
