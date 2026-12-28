# 验收与审查返工流程

`ReworkApplication` 复用既有任务、工作项、会话、工作区与候选记录管理返工闭环，对外接口为 `GET /api/tasks/{task_id}/rework` 与 `POST /api/tasks/{task_id}/rework/{receive,resolve}`（契约见 [rework.py](../../packages/contracts/tasks/rework.py)）。环境初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)，最终集成流程见[项目合并队列](merge-queue.md)。

## 1. 返工起点与多人组合处理

- **合入前失败**：开发、组合构建、正式验收或只读审查未通过时，开发者在原工作区继续修改；上游工作项更换候选后，依赖它的下游工作项需重新提交。历史报告与旧候选保留可查。
- **合入后人工测试打回**：测试人员在人工测试提交 `changes_requested` 后，若任务尚未完成，系统基于受测的集成提交为开发者准备新工作区（后续修改与差异均以该提交为基准）；若任务已完成，则自动新建绑定受测源码的关联修复任务草稿（预算默认 0，需另配预算）。
- **多人组合验证失败**：在合并队列 `awaiting_evidence` 阶段发现验证失败时，按原报告编号接收返工；系统结合 `changed_paths`、各工作项的 `file_owners` 及检查输出（`stdout_tail`/`stderr_tail`）定位责任工作项。确认目标分支未被写入后撤回旧队列条目，仅需修改方提交新候选，未受影响的其他工作项候选可保留并重新组合、构建与完整验收。

## 2. 问题接收与继续开发

- **自动与手动触发**：验证或审查 Run 交接时在同一事务自动创建返工问题；也可调用 `POST /api/tasks/{task_id}/rework/receive`（传任务三版本，并在 `source_run_id` 与 `verification_report_id` 中二选一）手动接收。
- **稳定指纹与复发追踪**：服务端直接从原交接或正式报告提取问题（审查问题含路径、行号、严重级别与证据引用；验证问题含 `failed`/`missing`/完整性错误/`unknown`/`not_run` 与截断日志尾），按指纹识别复发并通过 `previous_issue_ids` 关联历史记录。
- **阻塞推进与上限**：收到 `blocking` 问题时，Hub 清除原工作项接受记录、递增版本并把待处理问题注入原开发会话下轮上下文；达到项目 `max_auto_rework_attempts` 后交由用户决定下一步。`advisory` 问题仅作提示，不阻塞推进。
- **修复重验**：开发者修改代码、自测并提交新候选完成构建后，必须按项目要求重跑[完整正式验收](verification.md)和[只读审查](review.md)。

## 3. 关闭返工与任务完成复核

调用 `POST /api/tasks/{task_id}/rework/resolve` 时传入任务三版本、`issue_id` 及本轮 `verification_report_id`（`acceptance_mode="none"` 时传 `build_operation_id`），Hub 校验以下条件：

- 属于同项目、同任务、同工作项的新候选，且候选 ID 与提交 SHA 均已变化；
- 新正式验收报告覆盖全部必需检查项及原失败项（无独立验收模式则核对本轮集成构建成功）；
- 策略要求人工复测时，传入本轮 `human_test_session_id` 并确认测试人员已提交 `passed`（或策略允许时的 `skipped`）；
- 来自只读审查的问题，还须提供同一新候选的审查交接，且无阻塞项、同指纹复发或未覆盖项。

`GET /api/tasks/{task_id}/rework` 实时按事件和报告有效性汇总 `open`、`resolved`、`needs_review`（单任务最多返回 128 条）。任务标记 `completed` 前会重查全部返工项，存在未关闭阻塞项或依赖报告失效时返回 `rework_unresolved`。

## 4. 集成测试入口

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.rework_feedback
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.human_retest
```
