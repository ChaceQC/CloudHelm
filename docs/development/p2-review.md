# 候选版本只读审查

只读审查 Agent（`reviewer`）使用 `agent-r2` 指令和 `named-review-r1` 工具协议。通过内部入口 `AgentRuntimeApplication.start` 或 HTTP `POST /api/tasks/{task_id}/review-runs` 启动或续接，需 `task.command`、`resource.read` 和 `operation.query`，无需 `workspace.write`。HTTP 请求传入 `work_item_id`、`candidate_id`、可选 `verification_report_id` 和可选 `human_message`；候选来自[候选版本入口](p2-candidates.md)，验证报告只引用[正式验收](p2-verification.md)已生成的报告。

审查上下文加载原需求、验收要求、候选版本/InputSet、构建与制品结果，以及绑定验证报告的真实检查结果和当前适用性：

- 未传入验证报告时明确标为 `missing`；失败、缺项、`unknown` 或失效结果原样保留，不因构建成功推断验收通过。
- 报告必须与候选、构建和源码提交精确匹配；同一 Session 锁定候选和报告绑定，更换时需新建 Session。

|记名工具|参数与行为|
|---|---|
|`task_read`|无参数；读取当前 Task 状态和工作项目标|
|`candidate_list_directory` / `candidate_read_file`|接受相对路径及分页/行范围，从 Run 绑定的工作区冻结或最终集成候选只读获取清单和选定 blob|
|`candidate_diff`|`path` 默认空、`offset` 默认 0、`max_entries` 默认/上限 16；对比候选的 parent commit 与 candidate commit，按 UTF-8 路径顺序分页（非空路径匹配指定文件或目录内变更）|
|`review_evidence`|无参数；返回服务端绑定的构建状态、执行/制品结果、验证结论及可引用的 `evidence_refs`，模型不能自行指定其他报告或编造事实|

**读取限制与分页**：

- 候选页返回源码快照的 `candidate_id`、`candidate_commit`、`baseline_commit` 和 `manifest_digest`；`review_evidence` 中的候选 ID 对应构建后候选，经同一构建 Operation 关联。
- 最终集成候选的基线是该次尝试准备时的目标提交；差异仅包含相对该基线的增删改，附带文件模式和 Git 对象 ID（超限未读取的基线文件无内容摘要）。单条补丁上限 8 KiB，整页约 32 KiB；翻页时将 `next_offset`、`next_cursor` 传回 `offset`、`cursor`，路径、页大小或候选变化后须从首页重新开始。
- 敏感路径自动排除，命中秘密规则的补丁整体遮罩；截断、二进制、遮罩或超限内容按原因记入 `uncovered`。托管 Git 在准备候选时留存与快照摘要绑定的清单，缺清单、缺对象或摘要不符直接失败，不会回退读取活动工作区或当前目标分支；读取前后均核对当前 Run 与绑定。

**结构化反馈与权限范围**：

- 模型返回 [ReviewHandoff](../../packages/contracts/p2/review_agent.py)（状态为 `feedback_ready`、`human_decision_required` 或 `continue_required`，整体上限 8 KiB），包含摘要、下一步、`findings` 和 `uncovered`。每条发现须包含相对路径、行号、`blocking`/`advisory`、标题、理由及来自服务端返回的证据引用。
- 提交反馈前，服务端重查当前权限、控制/输入修订、候选与原报告并核验证据引用，随后将反馈写入原 Run（状态 `submitted / agent_review_feedback_ready`，delivery 引用 `authority=agent-runtime`、`revision=agent-review-r1`、`object_id`=原 Run、digest 绑定交接正文），并可在 Task 查询接口读回。同一事务通过[返工入口](p2-rework.md)将问题关联至原开发工作项并通知会话。
- 审查 Agent 没有工作区写入、构建或验证工具，所有反馈仅作参考建议，不产生 `Review.approved`、证据采用、合入或 Task 完成；正式审批走[合并队列策略](p2-merge-queue.md)。早期开发记录见 [P2.5-04 记录](../acceptance/p2/p2-5-04.md)。
