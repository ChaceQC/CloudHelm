# 项目合并队列

合并流程用 `integration.merge_queue.v1`，复用 `engineering` 队列。开发环境按 [Hub 说明](p1-hub.md#2-数据库初始化) 建立。

## 合并流程

创建任务时选好开发起点和合入分支。两个分支即使从同一提交开始，也各自排队。入队时只传候选和任务版本，Hub 从任务声明读取 `target_branch`。

有多人分工的任务只把[组合候选](p2-candidates.md#多人开发时组合候选)排进队列。服务端核对每项的候选、分工、提交和工作区版本。当前组合已有未撤回的排队记录时，重复提交会返回原条目。单人任务仍可直接排入自己的候选。

在队列详情里看 `composition`，可以查回入队时使用的开发候选和提交，即使后来已经改过分工。若某一方重新提交，请先核对旧条目，撤回尚未合入的尝试，再从新组合开始验收。

在「相对目标分支改动的文件」核对 `attempt.changed_paths`，其中包括删除的文件。多人任务按 `composition.file_owners` 找到对应工作项，再从 `composition.sources` 查原始提交和工作区。合并后的路径必须仍在授权范围内，超出时返回 `candidate_path_not_allowed`，保留目标分支不动。

所有写请求都要带当前 Task 的 `expected_version`、`expected_control_revision`、`expected_input_validity_revision` 和 `Idempotency-Key`（同键重发返回上次响应；HTTP `202` 只表示已受理）。

1. **入队**：冻结工作区候选后，调 `POST /api/tasks/{task_id}/merge-queue` 传 `candidate_id`（需 `candidate.submit`）。
2. **FIFO 排队**：`GET /api/projects/{project_id}/merge-queue` 按先进先出列活跃条目，`GET /api/merge-queue/{entry_id}` 查当前尝试和审查。只有队首进入合并准备，其余保持 `queued`；队首合入或撤回后同事务推进下一条。
3. **三方合并准备**：读目标分支当前 tip 做真实三方合并，生成只读 `IntegrationAttempt`。冲突就转 `conflict`（列冲突文件，不动目标分支）；成功转 `awaiting_evidence`，此时 `attempt.snapshot.candidate_id` 就是最终集成候选。
4. **最终候选构建与验收**：对这个最终集成候选重新做构建、候选登记和独立正式验收（原工作区候选的报告不能顶替），见[候选说明](p2-candidates.md)和[验收说明](p2-verification.md)。
5. **人工审查**：调 `POST /api/merge-queue/{entry_id}/review` 传 `attempt_id`、`verification_report_id`、`conclusion=approved|changes_requested` 和 `reason`。项目 owner 可直接审；reviewer 须有 `resource.read` 和 `review.submit`，Agent 不能代填。
6. **条件合入**：调 `POST /api/merge-queue/{entry_id}/advance` 传 `attempt_id`、`action=merge` 和同一 `verification_report_id`。合入前复核权限、输入、队首身份、验收报告和 `approved` 审查，再用预期旧 SHA 条件更新目标分支。

## 合入后确认各项交付

Worker 选用本次合入的正式报告，再[逐项确认交付](p2-verification.md#逐项确认交付)。项目关闭独立验收时，用同一集成提交的成功构建作为依据。集成项的 `expected_candidate_id` 取队列详情中的 `entry.candidate.candidate_id`，开发项按 `work_item_id` 在 `composition.sources` 中找到对应的 `candidate_id`。

平台会重查每个工作区版本、冻结结果和必需检查。未参与验收的候选不能借用这份报告。已移交的旧工作项保留历史，由接手人负责剩余目标。

## 并发冲突、返工与状态核对

- 取消任务时，Hub 撤回排队、等验收和冲突中的条目。处于 `preparing` 或 `applying` 时，先查原合并尝试。已经合入就记下实际提交并停止后续推送，确认没合入就撤回。查不清时保留队首。
- 合入或撤回后，Hub 在同一事务中启动该分支的下一项。取消检查如果还在等合并结果，最后一个阻塞解除时，Worker 会再次检查能否结束任务。
- **目标分支被别人推进**：条件更新会拒绝覆盖，自动基于新 tip 建新尝试重合并；旧验证和旧审查随之失效。
- **重试与撤回**：`advance` 支持 `action=retry`（在当前尝试上重新集成）和 `action=withdraw`（撤回尚未写入目标分支的条目）。`conflict` 必须返工重排或撤回，不会跳过。
- **失效队首清理**：合入受理后，Worker 写目标分支前持项目锁复查输入和报告。如果 `applying` 时发现输入/报告失效或任务已关，只有在 Git 确认原尝试没动笔并写永久作废标记后，才标 `withdrawn` 并推下一条；要继续原任务需重新冻结候选入队。
- **结果不明核对（`action=reconcile`）**：准备或合入结果不明时，传 `action=reconcile` 查原尝试。目标分支已经包含该尝试提交的直接记 `merged`（不恢复已失效证据）；查不清就继续保持 `preparing`/`applying`，并阻塞 Task 完成。

## 推送远端

开发工作区使用托管裸仓库，支持指定源码子目录。合入后自动推送只适用于仓库登记的默认分支。其他分支可在完成报告中选择「推送远端」。

`POST /api/projects/{project_id}/git-source-pushes` 带 `delivery_id` 时推送这次交付的合入提交。项目页不带该字段，推送受理时选定的分支头。任务、分支或远端不匹配时返回 `git_push_delivery_mismatch`。

推送超时后，Worker 先查远端分支。若结果仍不明确，显示 `git_push_result_unknown`，后台按原操作 ID 继续查询。项目选择 `after_push` 时，只有指定提交成功推到项目远端后才开始发布验证。
