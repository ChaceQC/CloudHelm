# 验收与审查返工流程

`0.27.0` 提供 `ReworkApplication`，复用现有 Task/WorkItem、Session/Run、事件/outbox、工作区和候选版本模型，不新增数据库表、迁移或执行器。配套接口 `GET /api/tasks/{task_id}/rework` 和 `POST /api/tasks/{task_id}/rework/{receive,resolve}` 供桌面端返工面板调用。本流程只处理开发工作区候选，最终集成仍走[合并队列](p2-merge-queue.md)。

## 问题接收与继续开发

- **触发方式**：独立验证与只读审查 Run 成功交接时，同事务自动接收返工问题；内部调用方也可对已有交接或正式报告调用 `ReworkApplication.receive(actor, task_id, request, idempotency_key=...)`。[ReceiveReworkRequest](../../packages/contracts/p2/rework.py) 须携带当前 Task 三版本，并在 `source_run_id` 与 `verification_report_id` 中指定一项，不能上传问题正文或自填结论。
- **提取与复发关联**：服务端直接从原交接或正式报告读取候选、SHA、证据和所属工作项。审查问题保留位置、理由、严重性和证据；验证问题记录 `failed`、`missing`、完整性错误及 `unknown`/`not_run`。全部通过且无问题的来源不会建单，原 SHA 的历史结论保持不变。问题按来源与条目位置去重，同类 check 或相同位置/标题带有稳定指纹，后续反馈经 `previous_issue_ids` 关联历史问题以追踪复发。
- **状态更新与继续开发**：`rework.issue_received` 与 outbox 记录问题及 `owner_session_id`。`blocking` 问题会清除原工作项的旧接受依据、推进工作项修订并将状态置回 `ready`（保留原会话与工作区）；`advisory` 仅作建议，不阻止完成。开发者在 Task 页基于原会话继续时，下一轮 Context 的 `rework` 会带入未关闭或需复核的问题；接收动作本身不启动物理操作。
- **修复与重验**：开发使用现有的编辑、自测、候选提交和构建流程修复后，通过[候选版本](p2-candidates.md)、[独立正式验证](p2-verification.md)和[只读审查](p2-review.md)产出新证据（须重新通过完整的正式验收报告，不设选择性补测）。

## 问题关闭与完成条件

调用 `ReworkApplication.resolve`（请求体 `ResolveReworkRequest`）提交 Task 三版本、`issue_id` 及新候选的 `verification_report_id`；审查来源还必须提供 `review_run_id`。关闭须同时满足：

- 同项目、Task、原工作项的新候选版本，且候选 ID 与 SHA 均已变化；
- 当前适用且完整通过的独立正式验收报告，覆盖全部必需项及原问题受影响检查，无失败、缺项或完整性错误；
- 对审查来源问题，还需同一新候选的独立只读审查交接，且无阻塞问题、同指纹问题或未覆盖项。

**状态汇总与完成检查**：

- `rework.issue_resolved` 记录新候选、构建、报告和复查 Run 引用，不覆盖历史记录。`ReworkApplication.query` 实时根据事件和报告适用性汇总状态（`open`、`resolved`、`needs_review`），不另存独立状态表。单 Task 上限 128 条问题，达上限拒绝新增。
- Task 完成在短事务与行锁内重查返工状态：存在未关闭阻塞问题或报告失效时返回 `rework_unresolved`；Task 取消或关闭后不能新建返工。关闭返工仅解除返工阻塞，不替代工作项接受、最终集成、人工审核或人测结论。

有权限的调用方可显式接收当前环境中仍然有效的来源。开发环境按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 建立，开发验证见 [P2.5-01 记录](../acceptance/p2/p2-5-01.md)。
