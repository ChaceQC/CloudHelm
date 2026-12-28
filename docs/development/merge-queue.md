# 项目合并队列

合并队列按 `(project_id, source_id, target_branch)` 独立排队执行（工作流 `integration.merge_queue.v1`，使用 `engineering` 队列，契约版本 `project-merge-r2`，见 [merge_queue.py](../../packages/contracts/integration/merge_queue.py)）。开发环境初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

## 1. 排队、三方合并与合入步骤

同一项目下指向不同 `target_branch`（如 `main` 与 `release/v1`）的任务各自拥有独立 FIFO 队列，互不阻塞。主会话直接入队工作区候选；若派生了写代码子 Agent 并行修改，先按[并行子 Agent 改动合并](candidates.md#1-并行子-agent-改动合并)把子工作区改动合并回主工作区后再冻结候选入队。所有写接口均需携带当前任务三版本（`expected_version`、`expected_control_revision`、`expected_input_validity_revision`）和 `Idempotency-Key`。

1. **入队**：冻结或组合候选后调用 `POST /api/tasks/{task_id}/merge-queue`（需 `candidate.submit`），传 `candidate_id`；Hub 从任务声明读取 `target_branch`。
2. **分页查询队列**：调用 `GET /api/projects/{project_id}/merge-queue`（支持按 `source_id`、`target_branch`、`state` 筛选，以及 `cursor`、`limit` 1～128 游标分页），调用 `GET /api/merge-queue/{entry_id}` 查看当前 `IntegrationAttempt`、组合来源、冲突文件与审查记录。只有队首进入准备阶段，其余保持 `queued`。
3. **三方合并准备**：Worker 基于目标分支最新提交执行真实三方合并（支持多提交历史、双父合并提交与 Monorepo `source_prefix`），产出只读 `IntegrationAttempt`：
   - 出现冲突转 `conflict`（列出最多 128 条 `conflict_paths`，目标分支不动；超出 `source_prefix` 的冲突归类为 `git_conflict_outside_prefix`）；
   - 路径越界返回 `candidate_path_not_allowed`；
   - 成功转 `awaiting_evidence`，`attempt.snapshot.candidate_id` 即为最终集成候选，`attempt.changed_paths` 列出相对目标分支的全部改动（含删除文件）。
4. **最终集成构建与验收**：对最终集成候选执行构建并按项目验收配置完成验证——`acceptance_mode` 为 `commands` 或 `http_checks` 时须通过[正式验收](verification.md)获得有效报告；`acceptance_mode` 为 `none` 时以最终集成构建成功（`build_operation_id`）为依据。
5. **人工审查**：调用 `POST /api/merge-queue/{entry_id}/review`，传 `attempt_id`、`verification_report_id` 或 `build_operation_id`、`conclusion`（`approved` / `changes_requested`）及 `reason`。项目 owner 或具备 `resource.read` + `review.submit` 的审查者可提交，Agent 不能代填。
6. **条件合入**：调用 `POST /api/merge-queue/{entry_id}/advance`，传 `attempt_id`、`action="merge"` 及同一报告或构建 ID。合入前服务端复核权限、输入版本、队首身份、验收/构建依据与 `approved` 审查，再用预期旧 SHA 条件更新目标分支，随后同事务推进队内下一条目。

## 2. 合入后逐项确认交付

合入完成后，系统或用户按[逐项确认工作项交付](verification.md#逐项确认工作项交付)确认各工作项：集成项使用队列详情中的 `entry.candidate.candidate_id`，各开发项按 `work_item_id` 取 `composition.sources` 中对应的 `candidate_id`。`acceptance_mode="none"` 时以最终合入构建为依据。未参与本次集成验收的候选不能借用该报告。

## 3. 并发冲突、取消与结果核对

- **目标分支已推进**：条件更新拒绝覆盖，自动基于最新分支头创建新 `IntegrationAttempt` 重新合并，旧验收与旧审查随之失效。
- **重试与撤回**：`advance` 支持 `action="retry"`（在当前尝试重做集成）与 `action="withdraw"`（撤回尚未写入目标分支的条目）。`conflict` 必须返工重排或撤回，不会跳过队首。
- **取消任务与失效清理**：取消任务时自动撤回 `queued`/`awaiting_evidence`/`conflict` 条目；处于 `preparing`/`applying` 时先查 Git 实际结果，确认未写入并写入永久作废标记后才标 `withdrawn` 并推进下一项。
- **结果不明核对（`action="reconcile"`）**：准备或合入结果不明时提交 `action="reconcile"` 核对原尝试；若目标分支已包含该尝试提交则直接记 `merged`，查不清时保持现状并阻塞任务完成。

## 4. 推送回远端仓库

托管裸仓库支持将合入提交推回项目远端仓库（协议 `source-git-push-r2`）：

- 开启合并后自动推送（`POST /api/projects/{project_id}/git-push-config`）时，合入仓库登记的默认分支后自动推送；其他分支可在任务完成报告中手动触发「推送远端」。
- 调用 `POST /api/projects/{project_id}/git-source-pushes` 传 `delivery_id` 时仅推送该次交付的合入提交（不传则推送受理时选定的分支头）。推送超时后 Worker 先查远端分支核对状态，结果不明显示 `git_push_result_unknown` 并继续按原操作 ID 轮询。项目配置 `after_push` 触发发布时，须等指定提交确认推送成功后才发起发布前验证。

## 5. 集成测试入口

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.merge_queue
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.git_push
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.task_source_branch
```
