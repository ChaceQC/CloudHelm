# P4-09 开发版切换前检查

2026-12-20（Asia/Shanghai）在 `dev` 的 `0cadf96` 工作区运行了[切换演练](../../../scripts/p4_switch_check.py)。中断后，同版 Worker 恢复了原工作流，工作项只变为就绪一次。另一个标记为旧版本的工作流保留在队列中，当前 Worker 拒绝启动。

## 如何复现

在 WSL Ubuntu 24.04 仓库根目录执行以下命令。需要本机 Docker、空闲的 `127.0.0.1:55591` 和[便签项目起点](../p3/p01-import.md)对应的 Git 对象。本次使用 Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 16.13、DBOS 3.2.0 和工作流版本 `0.7.0`。

```bash
.venv/bin/python -B -m scripts.p4_switch_check
```

脚本通过[会话演练夹具](../../../scripts/p4_sessions_fixture.py)创建独立的空库、临时账号和 Git 目录。它调用 Hub 应用处理器创建并启动便签任务，关闭写入端的数据库连接后，分别用独立进程运行 `scripts.p4_recovery check-switch` 和 `services.hub-worker`。

## 本次结果

| 检查时机 | 观察结果 |
| --- | --- |
| API 和 Worker 的数据库连接池仍在使用 | `check-switch` 退出码为 1，原因是 `recovery_runtime_still_connected`。 |
| 关闭上述连接，锁住任务行，启动 Worker。DBOS 取出任务后，向该 Worker 发送 `SIGKILL` 并等待它退出，再释放行锁 | `check-switch` 返回 `blocked`，退出码为 1。原工作流为 `PENDING`，版本匹配，在 `in_flight` 和 `unfinished_workflows` 中都能找到，已记录步骤数为 0。 |
| 重启同版 Worker，待原工作流达到 `SUCCESS`，发送 `SIGTERM` 并等待正常退出 | DBOS 只记录了 1 个 `collaboration.task_initial.apply.v1` 步骤。唯一工作项处于 `ready`，任务版本增加 1，`task.initial_work_item_ready` 事件仅 1 条。`check-switch` 返回 `reviewed`，退出码为 0，未完成工作流和阻塞项均为空。 |
| 在演练库中新增一次暂停请求，只在入队时将工作流及业务绑定的版本标成 `0.6.0`，再关闭写入端连接 | `check-switch` 和 `0.7.0` Worker 均报告 `dbos_pending_workflow_incompatible`，退出码均为 1。原暂停工作流仍为 `ENQUEUED`，没有执行步骤。 |

本次恢复的工作流为 `task-initial-1943b20f31a14506b5e48b4555c374b4`，被拒绝的工作流为 `task-control-b665a737c7d641daa8e782da9b33c855`。演练于 `2026-12-20T02:33:52Z` 结束，退出码为 0。夹具已清理临时目录，按 Compose 项目 `cloudhelm-p1-d58bdff22a31` 复查未发现残留容器、网络或卷，端口已释放。

## 验证范围

本次覆盖[切换开发版本](../../../services/hub-worker/README.md#切换开发版本)中的旧版停写检查和一次提交前中断。写入端使用应用处理器，没有启动 HTTP 服务。模拟旧版时只调整发起请求的进程中用于派发的版本值，未运行旧版二进制、改写 DBOS 内部表或迁移历史工作流。新版空库部署与三端联调不在本次范围内。

旧备份还原后的隔离和会话续接分别见[旧库与较新记录比对](restore-compare.md)和[多 Agent 会话中断与恢复](sessions.md)。
