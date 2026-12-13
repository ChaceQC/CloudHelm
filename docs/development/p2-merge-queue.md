# 项目合并队列

合并流程使用 `integration.merge_queue.v1`，复用 `engineering` 队列。开发环境按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 建立。

## 合并流程

所有写请求都须携带当前 Task 的 `expected_version`、`expected_control_revision`、`expected_input_validity_revision` 和 `Idempotency-Key`。同键重投返回原回执；HTTP `202` 仅表示已受理，实时状态需另行查询。

1. **入队**：冻结工作区候选后，调用 `POST /api/tasks/{task_id}/merge-queue` 传入 `candidate_id`（需 `candidate.submit` 权限）。队列记录原候选、Task 输入及 Git 来源，不接受任意 commit 或执行命令。
2. **FIFO 排队**：`GET /api/projects/{project_id}/merge-queue` 按先进先出返回项目未收尾条目，`GET /api/merge-queue/{entry_id}` 查看当前尝试与审查。仅队首进入集成准备，其余保持 `queued`；队首合入或撤回后同事务派发下一项。
3. **三方合并准备**：读取目标分支当前 tip，执行真实三方合并并生成不可变 `IntegrationAttempt`。存在冲突时转入 `conflict`（返回冲突路径、截断标记和原因，不改目标分支）；成功则转入 `awaiting_evidence`，此时 `attempt.snapshot.candidate_id` 即为最终集成候选。
4. **最终候选构建与验收**：针对该最终集成候选依次执行构建、候选登记与独立正式验收（原工作区候选的构建或报告不能替代）。详见[候选说明](p2-candidates.md)与[验收说明](p2-verification.md)。
5. **人工审查**：调用 `POST /api/merge-queue/{entry_id}/review`，传入 `attempt_id`、`verification_report_id`、`conclusion=approved|changes_requested` 和 `reason`。审查精确绑定最终提交及报告 InputSet。项目 owner 可直接审查；reviewer 须经角色接口显式授予 `resource.read` 与 `review.submit`（旧 reviewer 不自动拥有），Agent 不可代填。
6. **条件合入**：调用 `POST /api/merge-queue/{entry_id}/advance`，传入 `attempt_id`、`action=merge` 及同一 `verification_report_id`。执行前复核权限、Task/输入、队首身份、完整正式验收和 `approved` 审查，再用预期旧 SHA 条件更新目标分支。Task 完成、Release 形成及部署重验均会核查该合入记录。

## 并发冲突、返工与状态核对

- **目标分支竞争**：若外部提交改变了目标 SHA，条件更新会拒绝覆盖并将原条目自动重排为新尝试。新基线产出新的最终提交与构建/InputSet，旧验证和旧审查失效（历史记录不变）。队列串行化不替代 Git 旧 SHA 条件更新，也不自动 rebase 其他开发分支。
- **重试与撤回**：`advance` 支持 `action=retry`（在当前已知尝试上显式重新集成）和 `action=withdraw`（撤回尚未进入合入写入阶段的条目）。`conflict` 不会被静默跳过，须返工后重新入队或撤回；构建每次新副作用都会核对当前尝试，已被替换的尝试无法继续开启新执行。
- **失效队首收尾**：合入已受理后，Worker 在写入目标分支的窗口内持项目锁重查输入和证据。若队首处于 `applying` 时发现输入或报告失效、或 Task 已关闭推进，仅当 Git 确认原尝试尚未启动并在同一启动引用上持久封闭后，才将条目标为 `withdrawn` 并同事务派发下一条（迟到尝试无法再获取启动权）。如需继续原 Task，应按当前输入重新冻结候选并入队。
- **未知回执核对（`action=reconcile`）**：准备或合入回执未知时，传 `action=reconcile` 和当前 Task 修订核对原尝试（可收尾卡住的失效队首，不发起目标分支写入）。若目标分支历史已包含该尝试的精确提交，则按原结果记为 `merged`（即使证据后来失效，但不恢复证据适用性）；若无法证明已写入或未启动封闭，继续保持 `preparing`/`applying`，未知分支写入仍阻塞 Task 停止或完成。

## 数据模型与支持范围

本模块新增一张项目 FIFO 表，尝试、审查及合入记录复用不可变事件表。构建候选支持由 Workspace 或 `integration` 产生（移除了单一 Workspace 候选外键，改为在命令入口按项目、Task、生产者记录及当前输入校验；BuildRun 的项目/Task 及输入修订外键继续保留）。

当前仅支持空 `source_prefix` 和平台托管的可写 bare 仓库，不支持外部 Git 托管、PR 重写提交、任意子目录仓库或 Desktop 本地 Git。开发验证记录见 [P2.3-02 记录](../acceptance/p2/p2-3-02.md)。
