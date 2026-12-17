# 候选版本只读审查

只读审查 Agent（`reviewer`）用 `agent-r2` 指令和 `named-review-r1` 工具，通过 `POST /api/tasks/{task_id}/review-runs` 启动或续接（需 `task.command`、`resource.read`、`operation.query`，不需 `workspace.write`）。请求传 `work_item_id`、`candidate_id`、可选 `verification_report_id` 和 `human_message`；候选来自[候选说明](p2-candidates.md)，报告来自[正式验收](p2-verification.md)。

审查上下文加载需求、验收要求、候选与 `InputSet`、构建与制品结果，以及绑定验证报告的真实结果：没传报告标 `missing`，失败、缺项、`unknown` 或失效原样展示。报告必须和候选、构建、提交严格匹配；同一 Session 锁定绑定，换候选或报告要新建 Session。

|记名工具|作用|
|---|---|
|`task_read`|读当前 Task 状态和工作项目标|
|`candidate_list_directory` / `candidate_read_file`|从工作区冻结或最终集成候选只读看目录和文件|
|`candidate_diff`|`path`、`offset`（0）、`max_entries`（上限 16），对比候选的 parent commit 和 candidate commit 按路径分页|
|`review_evidence`|读服务端绑定的构建状态、制品结果、验证结论和可引用 `evidence_refs`（模型不能自选别的报告）|

**读取与分页限制**：
- 最终集成候选对比准备时的目标分支提交；单条补丁上限 8 KiB，整页约 32 KiB，翻页传回 `next_offset`/`next_cursor`（条件变了从首页重来）。
- 敏感路径自动跳过，命中秘密规则的补丁整块遮罩；截断、二进制、遮罩或超限文件记进 `uncovered`。缺清单、缺 Git 对象或摘要不符直接报错，不回退读可变工作区。

**结构化反馈**：
- 模型输出 [ReviewHandoff](../../packages/contracts/p2/review_agent.py)（`feedback_ready`/`human_decision_required`/`continue_required`，上限 8 KiB），含摘要、下一步、`findings`（相对路径、行号、`blocking`/`advisory`、标题、理由和证据引用）与 `uncovered`。
- 提交前服务端重查权限、版本、候选和证据引用，写入 Run 并在同一事务里走[返工流程](p2-rework.md)通知原开发会话。
- 审查 Agent 没有写文件、构建或验证权限，所有意见仅作参考，不能替代[合并队列](p2-merge-queue.md)的人工 `approved`。记录见 [P2.5-04](../acceptance/p2/p2-5-04.md)。
