# 候选版本只读审查

只读审查 Agent（角色 `reviewer`）使用 `agent-r2` 指令和 `named-review-r1` 工具协议，通过 `POST /api/tasks/{task_id}/review-runs` 启动或续接（需 `task.command`、`resource.read`、`operation.query`，不需要 `workspace.write`）。请求传入 `work_item_id`、`candidate_id`、可选 `verification_report_id` 与补充说明 `human_message`；候选来源见[候选版本](candidates.md)，报告来源见[正式验收](verification.md)。

审查上下文加载需求、验收要求、候选与 `InputSet`、构建与制品结果及绑定验收报告的真实状态（未传报告标 `missing`，失败、缺项、`unknown` 或失效原样呈现）。同一 Session 锁定候选与报告，更换候选或报告需新建 Session。

## 1. 只读工具（`named-review-r1`）

| 记名工具 | 用途 |
| --- | --- |
| `task_read` | 读取当前 Task 状态与工作项目标 |
| `candidate_list_directory` | 分页查看已锁定候选提交的目录结构（每页最多 64 项） |
| `candidate_read_file` | 只读查看候选提交中的文本文件（单文件上限 64 KiB，单次最多 160 行 / 8 KiB） |
| `candidate_diff` | 传 `path`、`offset`（默认 0）、`max_entries`（上限 16），分页对比候选与基准提交的差异 |
| `review_evidence` | 读取服务端绑定的构建状态、制品校验、验收结论与可引用 `evidence_refs` |

- 最终集成候选对比准备时的目标分支提交；单条补丁上限 8 KiB，整页约 32 KiB，翻页携带返回的 `next_offset` 与 `next_cursor`。
- 敏感路径自动跳过，命中密钥规则的补丁整块脱敏；被截断、二进制、脱敏或超限文件记入 `uncovered`。缺少清单、Git 对象或摘要不符时直接报错，绝不回退读取可变开发工作区。

## 2. 结构化审查反馈

模型返回 [ReviewHandoff](../../packages/contracts/agent/review_agent.py)（`feedback_ready` / `human_decision_required` / `continue_required`，总大小上限 8 KiB），包含摘要、下一步、`findings`（相对路径、行号、`blocking`/`advisory` 严重级别、标题、理由和选定的 `evidence_refs`）与 `uncovered`。

提交前服务端在事务内复核权限、版本号、候选与证据引用，写入 Run 结果并在同一事务走[返工流程](rework.md)通知原开发会话。审查 Agent 无写文件、构建或验收权限，其反馈供审批人参考，合入仍需在[项目合并队列](merge-queue.md)由有权限的用户提交 `approved`。
