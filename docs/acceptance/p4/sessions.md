# P4-09 多 Agent 会话中断与恢复

2026-12-19（Asia/Shanghai）在 `dev` 的 `1f413e0` 工作区按 [P4 分析第四节](../../implementation/p4-analysis.md#3-p4-必须覆盖-p3-新增的多-agent-状态)设置了五处中断。两个脚本各用一个独立的临时 PostgreSQL 和 Git 目录，退出码均为 `0`。前端会话只续接了一次。另一组任务保留了组合候选和用户的工作区写入权。

## 如何复现

在 WSL Ubuntu-24.04 仓库根目录运行以下命令。使用 Python 3.12.13、PostgreSQL 16.13、DBOS 3.2.0、工作流版本 `0.7.0` 和本机 Docker Engine 29.1.3。仓库需要包含[便签起点](../p3/p01-import.md)对应的 Git 对象。

```bash
.venv/bin/python -B -m scripts.p4_sessions_check
.venv/bin/python -B -m scripts.p4_sessions_workspace
```

[演练环境](../../../scripts/p4_sessions_fixture.py)用 `scripts.p1.database_fixture` 创建空库、临时账号和设备会话。脚本用签发的会话编号构造测试身份，应用处理器照常校验权限。每个子进程提交后自行触发 `SIGKILL`。父进程通过维护账号调用 `inspect_hub(switching=True)`，下一进程重新建立 API、Worker 数据库连接和 DBOS 客户端。临时库和工程文件在本次演练结束时清理。

## 会话等待、恢复和费用

[会话演练](../../../scripts/p4_sessions_check.py)沿用 [P04](../p3/p04.md) 的开发会话流程。活动任务会在同一事务中保存回复并尝试唤醒会话，所以第二次中断选在任务暂停期间。后端可以回复原问题，前端需等任务恢复。

| 中断位置 | 重启后核对结果 |
| --- | --- |
| 前端问“按标题还是正文搜索？”并提交等待 | 清单保留原问题、会话、Run 和等待编号。前端空闲，后端仍在运行。后端读到了这个问题。 |
| 暂停任务，后端回复“只按标题搜索。” | 回复已保存，等待仍在，模型队列仍有 2 条记录。恢复命令重复提交，再次投递同一回复后，等待关闭。队列增至 3 条，新增的 Run 属于原前端会话，能查回原历史摘要、工具调用编号和回复正文。 |
| 续接 Run 通过模型请求前的预算检查，尚无响应记录 | 恢复清单列出 1 笔未知费用，正在执行的会话阻止切换版本。重复开始原 Run 返回 `model_request_reconciliation_required`。1 美元任务预算继续扣除 0.821 美元预留，后端再申请相同额度返回 `model_budget_exhausted`。库中仍只有原请求。 |

本轮原问题为 `msg-3c5128117adfc4d5d335c39824811b34ffeda0c8c18ed77e36f75011cd852ef9`，唯一续接为 `agent-cont-b255cdeed74604463ddef4b5625f352eae69f2745087fb252bc0faf5226c1987`。费用检查只调用本地准入事务，没有向模型发请求，也没有填入用量或账单。

## 组合候选和用户接管

[工作区演练](../../../scripts/p4_sessions_workspace.py)取消两个尚未执行的 Run，在各自的工作区应用 P3 第一轮[前端补丁](../p3/round-1/frontend.patch)和[后端补丁](../p3/round-1/backend.patch)。临时目录替代本机工程存储登记，工作区写入、冻结、组合和交接均调用 Hub 工程执行代码。

1. **组合完成，正式验收尚未开始。** 重启后按原操作编号再次查询和执行组合，组合记录摘要与原先一致。两个开发候选和一个组合候选共 3 份。集成项仍为 `submitted`，没有验收报告。重新打开 Git 文件清单，32 个文件中有 4 个改动，内容摘要与补丁结果一致。
2. **用户已接管前端。** 重启后清单显示 `human_owned`，已交给用户的工作区没有被列为结果未知的操作。写入版本仍比接管前高 1。原前端会话尝试继续开发时返回 `409 workspace_write_ownership_conflict`。接管账号成功修改了搜索框提示，文件摘要与新内容相符。

本轮组合提交为 `01b054f47ff633acea1b244333a4fcb0c68138cf`，接管编号为 `handoff-3e448434ddab4e44a41b66c783ed431c`。

## 验证范围

这里强制停止的是调用领域代码的测试进程，PostgreSQL 和临时 Git 目录均保留。队列检查只统计 DBOS 持久化记录，未启动 DBOS Worker 消费队列。真实 Worker 的同版中断记录见 [P04.4](../p3/p04.md#p044-两次停止进程)。

本轮没有保留构建现场。12 月 20 日另做了[合入后中断核对](git-recovery.md)和[旧备份与较新任务、部署记录的比对](restore-compare.md)。
