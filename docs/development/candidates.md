# 候选版本与构建输入

本手册说明如何冻结工作区源码、组合多人开发候选、完成构建并登记只读候选版本（契约 `fixed-candidate-r1`，见 [candidates.py](../../packages/contracts/integration/candidates.py)）。登记候选后按[正式验收](verification.md)执行验收；如需人工编辑代码，先按[工作区接管与交还](handoffs.md)接管再交还。环境初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

## 1. 并行子 Agent 改动合并

当主会话派生多个写代码子 Agent（`subagent_write`）在独立隔离工作区并行修改代码时，由主会话负责把各子工作区的改动合并回主工作区后再冻结候选：

1. 各写代码子 Agent 在各自隔离分支与 `writable_globs` 范围内完成修改与自测，进入 `waiting_input` 并汇报改动清单。
2. 主会话调用 `agent_integrate` 对指定子工作区执行 Git 三方合并回主工作区：无冲突时直接落盘并返回改动统计；存在冲突时返回冲突文件列表和冲突片段，由主会话解决冲突并补跑自测。
3. 全部并行改动在主工作区合并验证完成后，统一冻结只读候选版本并进入[项目合并队列](merge-queue.md)。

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
