# 候选版本与构建输入

先冻结并登记候选版本，再按[正式验收说明](p2-verification.md)执行验收。如需人工编辑，先按[写入权说明](p2-handoffs.md)接管并在编辑后交还。首次启动请按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 建立当前开发库。

## 提交流程

1. **冻结工作区源码**：通过 Workspace 接口检出、编辑并提交物理候选。采集会在工作区写锁内锁定源码内容、commit 和写入者盘点结果，随后恢复开发；构建直接读取独立的候选目录。仅支持平台服务作为唯一写入者及已登记的只读 Runner，不支持未经停止/交接的可写 Runner 或任意宿主编辑。
2. **完成离线构建**：对该物理候选发起构建，等待服务端采集到构建执行观测和制品内容核对结果。仅收到 `accepted`、文件存在或单条命令退出码为 0 均不足以登记候选。
3. **登记验证环境**：由内部服务登记目标验证环境的不可变 `EngineeringRef`/`EnvironmentMetadata`，只保存安全描述、修订和支持范围，密钥通过独立版本引用传递。
4. **登记候选版本**：调用 `POST /api/tasks/{task_id}/candidates`，携带 `Idempotency-Key` 及以下请求体（需从当前 Task、原构建和环境记录读取真实值，不可直接提交示例内容）。成功返回 HTTP `201` 和 `candidate_id`；该接口仅记录输入关联，不执行验收。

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

调用者须具备当前 `candidate.submit`、`resource.read` 以及原构建操作的 `operation.query` 权限；已有身份不会自动获得工程权限。请求结构在 HTTP 入口校验一次，内部统一使用类型化模型。

**构建前置检查与异常处理**：

- **存储空间要求**：新构建启动前，平台存储至少需保留 `2 GiB` 可分配余量，不足时 Worker 以 `storage_capacity_unavailable` 拒绝启动。若构建意图已存在，即使余量低于该值，Worker 仍可按原操作 ID 查询并登记结果，但不会重启构建。
- **配方复算与基础镜像**：通过存储和旧操作检查后，Worker 读取已冻结的工作区候选或最终集成提交，按实际源码和内置配方复算构建定义并与原请求比对；不匹配则不申请资源也不写入 Runner 意图。申请新构建前，维护者须先按[固定前端基础镜像说明](p1-engineering.md#43-固定前端基础镜像)准备 Node 与 Nginx 的本地 OCI 布局，Worker 在启动资源组前离线核对索引和 `linux/amd64` 镜像内容，缺失或不符直接拒绝（查询已有构建无需重新准备）。
- **构建超时或中断核对（`0.30.0`）**：当构建意图已存在但结果未知（缺失 `result.json` 或 `observation.json`）时，Runner 通过原资源通道查询匹配请求和进程组的停机回执。确认进程组已移除、tmpfs 与临时磁盘已回收后，Runner 追加最终停止记录（保留原 intent/result/unknown 记录），Hub 核销瞬态占用并登记 `safely_stopped`；构建最终记为 `failed`，无退出码或可用制品，不可登记为候选。若缺少回执、证据冲突或仅观察到“找不到容器”，新尝试在检查旧 journal 和数据库观测链时仍会被拒绝，直至登记匹配的最终停止记录。详见[本轮收尾](../acceptance/p2/p2-4-02-closeout.md)。
- **预留前失败的一次性恢复**：若构建在资源预留前以 `engineering_build_journal_requires_original_installation` 失败，可在原受理后 2 小时内从 Linux Worker 环境登记一次恢复。先按[资源说明](p1-resources.md#受管工程执行)准备同一物理池内新注册的空构建卷、本地基础镜像和可用 Runner 通道，确保同版本 Worker 就绪，然后沿用原数据库与工程登记文件执行：

```bash
uv run --locked --offline --no-sync python -B -m services.hub-worker.build_recovery \
  --operation-id <original-build-operation> --expected-commit <full-frozen-commit> \
  --runner-id <registered-build-runner> --runner-registry-file <private-clean-engineering-registration.json>
```

该命令核对 `operation.reconcile` 权限、原请求资格、原 DBOS 失败与未启动记录、输入、候选及新卷登记；全部通过后在同一事务保存恢复绑定并入队，保留原 BuildRun、原 DBOS `ERROR` 及原启动期限。重复执行会提示已登记。若已有资源预留、交接、原执行日志、证据冲突或已超期，应继续按原操作核对，不能使用此入口重建。

## 冻结内容与有效期规则

`modules/integration/candidates.py` 在单个短事务内保存命令回执、候选记录及事件/Outbox，复用现有命令去重和事件存储。同幂等键同摘要会先检查当前权限再返回原结果，异摘要重用键拒绝。

- **不可变 InputSet**：保留原需求、验收资产与方法、来源/策略、物理候选、构建定义，并追加 BuildRun、3 个制品内容引用及本轮验证环境。相同 commit 搭配不同构建定义、参数、制品、验收资产或环境修订，都会生成独立的输入；后续开发不修改历史记录。
- **登记校验**：登记时校验采集回执、构建执行和制品核对的适用性，以及 Task 的输入/控制修订与推进资格。晚到归档的 `applicable=false` 回执不可作为有效依据；接口不持有开发工作区写锁。
- **查询与证据视图**：`GET /api/tasks/{task_id}/candidates/{candidate_id}` 返回候选记录及 3 条 `EvidenceApplicability`：

|范围|对应记录|证明内容|
|---|---|---|
|`source_snapshot`|Workspace 采集回执|物理候选、源码 commit/快照及冻结输入|
|`build_execution`|BuildRun 执行观测|该次构建的执行状态与输出标识|
|`artifact_content`|制品内容核对回执|3 份 OCI 制品的内容与摘要|

- **有效期说明**：原始记录仍由 `workspaces`/`delivery`/`artifacts` 持有。这里的 `valid` 仅表示上述三类记录与该候选的关联有效，不代表正式验收通过；本轮验证环境是后续验收的输入，不能充当构建执行环境。查询时会按当前 Task 状态及输入/控制修订重新判断，一旦失效即返回 `needs_review`（原历史字节保持不变）。不同环境的旧记录仅适用于原环境。

正式验收及报告失效规则见 [P2.2-02 说明](p2-verification.md)，开发验证记录见 [P2.2-01 记录](../acceptance/p2/p2-2-01.md)。
