# 候选版本与构建输入

先冻结并登记候选版本，再按[正式验收说明](p2-verification.md)跑验收。需要人工改代码时先按[写入权说明](p2-handoffs.md)接管，改完交还。初始化环境见 [Hub 说明](p1-hub.md#2-数据库初始化)。

## 提交流程

1. **冻结工作区源码**：通过 Workspace 接口检出、改代码并提交工作区候选。采集在工作区写锁内锁定源码、commit 和写入者清单，之后恢复开发；构建读独立候选目录。
2. **完成离线构建**：对候选发起构建，等服务端收齐构建执行结果和三份制品校验记录（只收到 `accepted` 或单命令退出码 0 不够）。
3. **登记验证环境**：内部服务登记目标验证环境的 `EngineeringRef`/`EnvironmentMetadata`，只存非敏感描述、版本和支持范围，密钥单独传引用。
4. **登记候选版本**：调 `POST /api/tasks/{task_id}/candidates`（带 `Idempotency-Key`，字段从当前 Task、构建和环境记录取真实值），成功返回 HTTP `201` 和 `candidate_id`（只记录输入绑定，不触发验收）：

```json
{
  "expected_version": 12,
  "expected_control_revision": 0,
  "expected_input_validity_revision": 1,
  "build_operation_id": "build-operation-<原命令身份>",
  "environment_ref": {
    "kind": "environment",
    "object_id": "<已登记验证环境>",
    "revision": "<固定修订>",
    "authority": "integration",
    "digest": "sha256:<元数据摘要>",
    "digest_algorithm": "sha256"
  }
}
```

调用者须有 `candidate.submit`、`resource.read` 和原构建的 `operation.query` 权限。

**构建前置检查与异常恢复**：
- **存储余量**：新构建前平台存储至少剩 `2 GiB`，不够时 Worker 返回 `storage_capacity_unavailable`（已有意图的旧构建仍可按原操作 ID 查询登记结果）。
- **配方复算与基础镜像**：Worker 按实际源码复算构建定义并比对原请求；新构建前须按[前端基础镜像说明](p1-engineering.md#43-前端基础镜像离线种子)备好本地 Node/Nginx OCI 布局，缺失或不符直接拒绝。
- **构建超时或中断核对（`0.30.0`）**：已有构建意图但缺 `result.json`/`observation.json` 时，Runner 通过原资源通道核对停机记录，确认进程组移除、tmpfs 和临时盘回收后追加停止记录，Hub 核销瞬态占用并记 `safely_stopped`，构建记 `failed`（无可用制品）。缺证据或只看到“找不到容器”时继续阻止新尝试，详见[本轮记录](../acceptance/p2/p2-4-02-closeout.md)。
- **预留前失败的一次性恢复**：若构建在预留前以 `engineering_build_journal_requires_original_installation` 失败，可在原受理后 2 小时内从 Linux Worker 登记一次恢复（先按[资源说明](p1-resources.md#工程专用后端执行)备好同池新空构建卷、本地基础镜像和 Runner 通道）：

```bash
uv run --locked --offline --no-sync python -B -m services.hub-worker.build_recovery \
  --operation-id <original-build-operation> --expected-commit <full-frozen-commit> \
  --runner-id <registered-build-runner> --runner-registry-file <private-clean-engineering-registration.json>
```

命令核对 `operation.reconcile` 权限、原 DBOS 失败和未启动状态、输入、候选与新卷后同事务入队，保留原 `BuildRun` 和截止时间。已有预留、交接、日志或已超期时不能走此入口。

## 锁定内容与有效期规则

`modules/integration/candidates.py` 在单个短事务里写命令结果、候选记录和事件/Outbox（同幂等键同摘要先验权再返回原结果，摘要不同拒绝）。

- **只读 `InputSet`**：含原需求、验收资产、来源/策略、工作区候选、构建定义，加上 `BuildRun`、3 份制品引用和本轮验证环境。同 commit 换了构建参数、制品、验收资产或环境都会建新 `InputSet`。
- **查询与证据状态**：`GET /api/tasks/{task_id}/candidates/{candidate_id}` 返回候选和 3 条 `EvidenceApplicability`：

|范围|对应记录|说明|
|---|---|---|
|`source_snapshot`|Workspace 采集记录|工作区候选、commit/快照和冻结输入|
|`build_execution`|BuildRun 执行记录|构建状态和输出标识|
|`artifact_content`|制品内容校验记录|3 份 OCI 制品的内容与摘要|

这里的 `valid` 只表示三类构建记录与当前候选匹配（不代表正式验收通过）；查询时按当前 Task 状态和版本号重判，失效即返回 `needs_review`。正式验收和失效传播见 [正式验收说明](p2-verification.md)，开发记录见 [P2.2-01](../acceptance/p2/p2-2-01.md)。
