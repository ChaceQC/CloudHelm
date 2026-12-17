# 项目合并队列

合并流程用 `integration.merge_queue.v1`，复用 `engineering` 队列。开发环境按 [Hub 说明](p1-hub.md#2-数据库初始化) 建立。

## 合并流程

所有写请求都要带当前 Task 的 `expected_version`、`expected_control_revision`、`expected_input_validity_revision` 和 `Idempotency-Key`（同键重发返回上次响应；HTTP `202` 只表示已受理）。

1. **入队**：冻结工作区候选后，调 `POST /api/tasks/{task_id}/merge-queue` 传 `candidate_id`（需 `candidate.submit`）。
2. **FIFO 排队**：`GET /api/projects/{project_id}/merge-queue` 按先进先出列活跃条目，`GET /api/merge-queue/{entry_id}` 查当前尝试和审查。只有队首进入合并准备，其余保持 `queued`；队首合入或撤回后同事务推进下一条。
3. **三方合并准备**：读目标分支当前 tip 做真实三方合并，生成只读 `IntegrationAttempt`。冲突就转 `conflict`（列冲突文件，不动目标分支）；成功转 `awaiting_evidence`，此时 `attempt.snapshot.candidate_id` 就是最终集成候选。
4. **最终候选构建与验收**：对这个最终集成候选重新做构建、候选登记和独立正式验收（原工作区候选的报告不能顶替），见[候选说明](p2-candidates.md)和[验收说明](p2-verification.md)。
5. **人工审查**：调 `POST /api/merge-queue/{entry_id}/review` 传 `attempt_id`、`verification_report_id`、`conclusion=approved|changes_requested` 和 `reason`。项目 owner 可直接审；reviewer 须有 `resource.read` 和 `review.submit`，Agent 不能代填。
6. **条件合入**：调 `POST /api/merge-queue/{entry_id}/advance` 传 `attempt_id`、`action=merge` 和同一 `verification_report_id`。合入前复核权限、输入、队首身份、验收报告和 `approved` 审查，再用预期旧 SHA 条件更新目标分支。

## 并发冲突、返工与状态核对

- **目标分支被别人推进**：条件更新会拒绝覆盖，自动基于新 tip 建新尝试重合并；旧验证和旧审查随之失效。
- **重试与撤回**：`advance` 支持 `action=retry`（在当前尝试上重新集成）和 `action=withdraw`（撤回尚未写入目标分支的条目）。`conflict` 必须返工重排或撤回，不会跳过。
- **失效队首清理**：合入受理后，Worker 写目标分支前持项目锁复查输入和报告。如果 `applying` 时发现输入/报告失效或任务已关，只有在 Git 确认原尝试没动笔并写永久作废标记后，才标 `withdrawn` 并推下一条；要继续原任务需重新冻结候选入队。
- **结果不明核对（`action=reconcile`）**：准备或合入结果不明时，传 `action=reconcile` 查原尝试。目标分支已经包含该尝试提交的直接记 `merged`（不恢复已失效证据）；查不清就继续保持 `preparing`/`applying`，并阻塞 Task 完成。

## 支持范围

目前支持空 `source_prefix` 和平台托管的可写 bare 仓库，不支持外部 Git 推送、PR 重写提交、子目录仓库或 Desktop 本地 Git。验证记录见 [P2.3-02](../acceptance/p2/p2-3-02.md)。
