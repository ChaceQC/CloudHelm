# 候选版本与构建输入

本手册说明如何冻结工作区源码、组合多人开发候选、完成构建并登记只读候选版本（契约 `fixed-candidate-r1`，见 [candidates.py](../../packages/contracts/integration/candidates.py)）。登记候选后按[正式验收](verification.md)执行验收；如需人工编辑代码，先按[工作区接管与交还](handoffs.md)接管再交还。环境初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

## 1. 多人开发时组合候选

在多 Agent 协作任务中，各开发工作项分别提交工作区候选后，由用户或自动推进把各开发项候选组合成集成工作区候选：

1. 调用 `POST /api/tasks/{task_id}/work-plan/compose`（需 `task.command`、`workspace.write`、`candidate.submit`、`operation.query`），携带 `Idempotency-Key`、三个任务版本号及 `candidate_ids`（映射各开发项名称到选定候选编号）。
2. 服务端基于同一任务起始提交逐项核对差异与可写范围归属，写入独立集成工作区并校验全部文件后保存组合候选。
3. 收到 `202` 后刷新任务详情查看 `latest_composition`：
   - `queued`：选择已入队，等待工程队列组合；
   - `ready`：已产出集成候选与 Git 提交，随后进入[项目合并队列](merge-queue.md)；
   - `blocked`：出现文件冲突或范围越界，查看 `conflict_path` 与 `conflict_owners`，由指定开发项提交新候选后重新组合（其余未变的有效候选可继续沿用）。

开发会话可通过 `task_read` 查看 `collaboration.peer_candidates`，并用 `peer_diff` 按同事候选编号分页查阅差异。

## 2. 提交流程与构建前置核对

1. **冻结工作区源码**：通过工作区接口检出、编辑并提交工作区候选。冻结在工作区写锁内锁定文件清单、提交 SHA 与写入者记录，构建读取独立候选快照。
2. **完成通用容器构建**：对候选发起 `build-definition-r6` 容器构建，等待构建记录与各服务 OCI 归档校验全部通过（仅收到 `202` 受理或单步退出码为 0 不足）。
3. **登记验证环境**：内部服务登记目标验证环境的 `EngineeringRef`/`EnvironmentMetadata`，仅保存非敏感描述、版本与支持范围。
4. **登记候选版本**：携带 `Idempotency-Key` 调用 `POST /api/tasks/{task_id}/candidates`（需 `candidate.submit`、`resource.read` 与原构建 `operation.query`），成功返回 HTTP `201` 与 `candidate_id`（仅保存输入绑定，不直接触发验收）：

```json
{
  "expected_version": 12,
  "expected_control_revision": 0,
  "expected_input_validity_revision": 1,
  "build_operation_id": "build-operation-<原命令身份>",
  "environment_ref": {
    "kind": "environment",
    "object_id": "<已登记验证环境>",
    "revision": "<环境修订>",
    "authority": "integration",
    "digest": "sha256:<元数据摘要>",
    "digest_algorithm": "sha256"
  }
}
```

### 构建前置要求与异常恢复

- **存储余量与定义复算**：新构建前开发存储至少需保留 2 GiB 可用空间，不足时返回 `storage_capacity_unavailable`。Worker 会按候选实际文件重新计算构建定义并比对原请求，不符即拒绝。
- **构建超时或中断核对**：已有构建意图但缺少结果或观测记录时，Runner 经原资源通道核对停止记录，确认进程组退出与临时盘回收后追加 `safely_stopped`，并将构建标为 `failed`（无可用制品）；缺少停止证据时继续阻止重跑。
- **预留前失败的一次性恢复**：若构建在资源预留前因 `engineering_build_journal_requires_original_installation` 失败，可在原受理后 2 小时内准备同池新空构建卷与登记文件（见[共享资源说明](resources.md)），在 WSL Worker 侧运行一次恢复命令（需 `operation.reconcile` 权限，沿用原 `BuildRun` 与截止时间）：

```bash
uv run --locked --offline --no-sync python -B -m services.hub-worker.build_recovery \
  --operation-id <original-build-operation> \
  --expected-commit <full-frozen-commit> \
  --runner-id <registered-build-runner> \
  --runner-registry-file <private-clean-engineering-registration.json>
```

## 3. 锁定内容与证据有效期

`modules/integration/candidates.py` 在单个短事务内写入候选记录、命令结果与事件，生成只读 `InputSet`（绑定需求、验收资产、源码/策略、工作区候选、构建定义、`BuildRun`、各服务制品引用及验证环境）。同一提交更换构建参数、制品、验收配置或验证环境都会生成新的 `InputSet`。

调用 `GET /api/tasks/{task_id}/candidates/{candidate_id}` 返回 `FixedCandidateView` 及三条 `EvidenceApplicability` 状态：

| 范围 | 对应记录 | 说明 |
| --- | --- | --- |
| `source_snapshot` | 工作区冻结记录 | 工作区候选提交、文件快照与冻结输入 |
| `build_execution` | `BuildRun` 执行记录 | 构建结果与输出标识 |
| `artifact_content` | 制品内容校验记录 | 全部服务 OCI 归档的内容与摘要校验 |

上述状态为 `valid` 表示三类构建记录与当前任务及候选匹配；查询时会按最新任务状态和版本号重新评估，失效时转为 `needs_review`。正式验收与反向失效传播见[正式验收](verification.md)。
