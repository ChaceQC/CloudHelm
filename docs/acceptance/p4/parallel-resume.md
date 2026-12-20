# P4-09 后端等待构建时，前端能否继续开发

2026-12-20（Asia/Shanghai）在 `dev` 的 `0cadf96` 工作区完成[并行恢复演练](../../../scripts/p4_parallel_resume.py)，退出码为 `0`。调用 Hub 代码的进程被强制结束后，后端仍在等待原构建。前端沿用原 Run 写完第二个文件。构建进程随后被终止，Worker 两次登记同一失败结果，后端只新增一个续接 Run。

## 复现

在 WSL Ubuntu 24.04 的仓库根目录运行以下命令。需要本机 Docker、空闲的 `127.0.0.1:55581` 和[便签示例的 Git 对象](../p3/p01-import.md)。

```bash
.venv/bin/python -B -X utf8 -u -m scripts.p4_parallel_resume
```

本轮使用 Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 16.13、DBOS 3.2.0 和工作流版本 `0.7.0`。脚本复用[双会话环境](../../../scripts/p4_sessions_fixture.py)和[工作区执行代码](../../../scripts/p4_sessions_workspace.py)，在同一任务下创建前端、后端两个工作项。两边通过 Agent 工具写入 P3 第一轮的[前端补丁](../p3/round-1/frontend.patch)和[后端补丁](../p3/round-1/backend.patch)，没有调用模型。

## 中断和恢复

| 时点 | 实际结果 |
| --- | --- |
| 后端提交候选并申请构建 | Hub 冻结两份后端改动，重新读取候选文件并生成构建定义。构建探针编译其中的 `backend/app/routes.py`，在返回结果前等待。前端写入 `frontend/src/api.ts`。 |
| 后端执行 `await_operation`，提交等待后触发 `SIGKILL` | `inspect_hub(switching=True)` 查到原等待和唯一的构建工作流。恢复清单把这次构建列为 `running`，阻止切换版本。 |
| 重建 Hub 连接，构建尚未结束 | 按原操作编号和请求摘要查询，原进程 `77428` 返回匹配的源码摘要。前端原 Run 继续写入 `frontend/src/App.tsx`，工作区只有预期的两份改动，内容摘要与补丁一致。此时后端仍为 `waiting`，没有续接 Run。 |
| 向构建探针发送 `SIGTERM`，等待进程退出 | Worker 按原编号登记退出码 `-15`，构建为 `failed`，没有制品。再次登记同一结果后，库中共 1 次构建、3 个 Run。原等待关闭，后端续接保留原历史摘要，能按原工具调用编号读取失败结果，DBOS 状态为 `ENQUEUED`。前端原 Run 仍为 `running`。 |

本轮候选提交为 `83e2819054520aef67e01069ae3997e36f14af7f`。可用下列编号核对脚本输出。

| 对象 | 本轮编号 |
| --- | --- |
| 后端构建 | `build-operation-4a6322b2981043ae83dcaaaa70eba2c2` |
| 后端等待 | `agent-wait-d012f7215d6d09fa9c7cbed710f2e91d607dff87a60f79b3a75042b3e5781e15` |
| 前端原 Run | `agent-run-d6d83b7c87784decb93e9b09d4b562d6` |
| 后端续接 Run | `agent-cont-acb0fc1a2bed567d0aca442a46767ff495be9ef9494d168c0b723a9fa2db4fb7` |

## 验证范围

这里用独立的 Python 进程模拟容器构建端。探针只编译候选源码，不执行候选代码，也不构建镜像。进程存活、退出码、临时 Git 工作区、PostgreSQL 事务、Worker 的构建结果登记与等待唤醒、DBOS 入队均实际执行。未启动 DBOS Worker 消费队列，也未覆盖容器构建器重启和资源回收。共享宿主实际接管容器的结果见 [P4-06](runner.md)。

首次运行因探针的方法引用缺少内容摘要而停止。补上脚本摘要后，用新的空库重跑，结束时间为 `2026-12-20T02:29:12.009986+00:00`。已按两次 Compose 项目名 `cloudhelm-p1-725b76041043` 和 `cloudhelm-p1-62328ee785f0` 查询，均无残留容器、卷或网络。脚本也确认本轮临时目录已删除。
