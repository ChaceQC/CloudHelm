# 验收与审查返工流程

`ReworkApplication` 复用现有 Task/WorkItem、Session/Run、事件/Outbox、工作区和候选表，不新增表或执行器。配套接口为 `GET /api/tasks/{task_id}/rework` 和 `POST /api/tasks/{task_id}/rework/{receive,resolve}`。本流程针对开发工作区候选，最终集成走[合并队列](p2-merge-queue.md)。

## 返工从哪里开始

合入前检查失败，开发者在原工作区接着改。上游候选变动后，依赖它的工作项要重新提交。已经返回的旧结果仍可查看。

合入后，测试人员提交 `changes_requested`，开发者会从这次受测的集成提交获得新工作区。第二轮修改和撤销都以第一轮实际合入的代码为准。任务最初的开发起点、旧工作区和验收记录仍可查。任务已经完成时，反馈会生成关联修复草稿。

## 组合版本的搜索问题

在合并队列仍为 `awaiting_evidence` 时，先按原报告编号接收失败。Hub 会核对队首提交和当时选定的组合。搜索接口失败交给 `backend/app/routes.py` 的负责人。接口已通过、页面检查失败时交给 `frontend/src/App.tsx` 的负责人。缺项或证据不足时先核对环境，不能直接推定哪一项要返工。

确认目标分支没有写入后撤回旧条目。修复方提交新候选，另一方仍有效的候选可以保留。重新选择组合、排队、构建并运行完整验收。关闭问题时平台会核对修复方确实提交了新版本、参与本次组合并通过原失败项。首次失败报告和原提交仍可查。

## 问题接收与继续开发

- **触发**：验证或审查 Run 交接时同事务自动建返工项；也可通过 `ReworkApplication.receive` 对已有交接或正式报告手动接收（传 Task 三版本，在 `source_run_id` 和 `verification_report_id` 中二选一，不能手填问题正文）。
- **提取与复发追踪**：服务端直接从原交接或正式报告抽问题（审查问题带位置、理由、严重度和证据；验证问题记 `failed`/`missing`/完整性错误/`unknown`/`not_run`）。同类问题带稳定指纹，后续复发经 `previous_issue_ids` 关联历史条目。
- 收到 `blocking` 问题后，Hub 清除原工作项的接受记录，递增版本并通知原开发会话。下一轮的 `rework` 会带上待处理的问题。达到项目的 `max_auto_rework_attempts` 后由用户决定下一步。`advisory` 仅作建议。
- **修复与重验**：按常规流程改代码、自测、提候选、构建后，重跑[完整正式验收](p2-verification.md)和[只读审查](p2-review.md)（不设选择性补测）。

## 问题关闭与完成条件

调用 `ReworkApplication.resolve` 时传入任务的三个版本、`issue_id`，以及本轮的 `verification_report_id` 或 `build_operation_id`。Hub 会检查以下条件。
- 同项目、同 Task、同工作项的新候选，且候选 ID 和 SHA 都已变化；
- 正式验收报告覆盖全部必需项和原失败项。使用 `acceptance_mode=none` 时，核对本轮集成构建。
- 需要人工复测时，传本轮 `human_test_session_id`。由有权限的测试人员提交 `passed`，策略允许时也可提交 `skipped`。
- 审查来源问题另需同一新候选的只读审查交接，且无阻塞项、同指纹复发或未覆盖项。

`ReworkApplication.query` 实时按事件和报告有效性汇总 `open`/`resolved`/`needs_review`（单 Task 上限 128 条）。Task 完成时会重查返工状态：有未关阻塞项或报告失效返回 `rework_unresolved`；关闭返工只解返工阻塞，不替代工作项接受、合入、人工审查或人测结论。开发环境初始化见 [Hub 说明](p1-hub.md#2-数据库初始化)，验证见 [P2.5-01](../acceptance/p2/p2-5-01.md)。
