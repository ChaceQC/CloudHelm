# 固定候选与输入证据

先固定候选，再按[正式验收说明](p2-verification.md)执行验收。人工编辑前按[写入权说明](p2-handoffs.md)接管，完成后交还。原开发验证使用源码 `0.15.0`、迁移 `0015_p2_handoffs`；当前新库目标见 [Hub 初始化说明](p1-hub.md#2-受控数据库初始化)。

## 使用顺序

1. 通过现有 Workspace 接口物化、修改并提交物理候选。采集在服务写锁中固定内容、commit 和实际写入者核对结果，之后恢复开发；构建读取独立候选目录。支持服务作为唯一写入者及已登记的只读 Runner，不支持未经停止/交接的可写 Runner 或任意宿主编辑。
2. 通过现有构建接口对该物理候选申请构建，等待原操作的受信执行观察和制品内容核对完成。`accepted`、内容存在或单独退出码 0 均不足以固定本轮候选。
3. 由受控生产者登记验证环境的不可变 `EngineeringRef`/`EnvironmentMetadata`。环境引用只保存安全描述、修订和支持范围；秘密使用独立版本引用，不把配置秘密放入元数据。
4. 调用 `POST /api/tasks/{task_id}/candidates`，携带 `Idempotency-Key` 及下列请求。成功返回 `201` 和 `candidate_id`；接口只登记输入与事实关联，不执行正式验收。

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

请求值从当前 Task、原构建和受控环境记录取得，示例数字与摘要不能直接提交。调用者需要当前 `candidate.submit`、`resource.read` 和原操作的 `operation.query` 权限；既有身份不会自动获得工程权限。结构在 HTTP 入口校验一次，内部继续使用类型化契约。

新构建启动前，受管存储须有至少 2 GiB 可分配余量，低于门槛时 Worker 以 `storage_capacity_unavailable` 拒绝启动。已有构建意图时，即使余量低于该门槛，Worker 仍可按原操作、存储和资源绑定核对并登记结果。此路径不重启构建；未核实的结果仍保持未知。

新构建通过存储和旧操作检查后，Worker 先读取固定工作区候选或最终集成提交，用实际候选内容和受控配方复算构建定义，与原请求比对。候选缺失、配方不受支持或定义不匹配时，不申请或启动构建资源组，也不写入 Runner 构建意图。通过后，前后端直接用此次取得的源码和 Dockerfile 字节建立构建上下文。已有意图按原身份核对，无需重新读取候选或配方。

申请新构建前，由维护者按[固定前端基础镜像说明](p1-engineering.md#43-固定前端基础镜像)准备 Node 和 Nginx 的本地 OCI 布局。Worker 在资源组启动前离线核对原始索引和 `linux/amd64` 镜像内容，缺失或不符即拒绝启动；已有构建查询无需重新准备镜像。

原意图在、构建结果仍未知且 `result.json` 或 `observation.json` 缺失时，Runner 沿原预留查询匹配请求和进程组的停机回执。确认组已移除、临时存储已回收后，Hub 核销该预留的瞬态占用，并登记 `safely_stopped`；已登记的未知观察保留在同一记录链中。此时构建显示 `failed`，没有退出码或可用于固定候选的制品。缺少回执或证据冲突时，后续构建仍受阻；新的尝试须等 Hub 登记与原操作匹配的闭合观察。

若原流程在预留前以 `engineering_build_journal_requires_original_installation` 结束，可在原受理后两小时内，从受信 Linux Worker 环境登记一次恢复。先按[资源说明](p1-resources.md#受管工程执行)准备同一物理池内新注册的空构建卷、固定镜像和可用 Runner 通道，并让同版本 Worker 就绪。沿用原 Worker 的数据库和工程登记文件：

```bash
uv run --locked --offline --no-sync python -B -m services.hub-worker.build_recovery \
  --operation-id <original-build-operation> --expected-commit <full-frozen-commit> \
  --runner-id <registered-build-runner> --runner-registry-file <private-clean-engineering-registration.json>
```

入口核对当前 `operation.reconcile` 和原请求资格、原 DBOS 失败与未启动事实、固定输入、当前候选和新卷登记。各项通过才在同一事务保存恢复绑定并入队，保留原 BuildRun、原 DBOS `ERROR` 及原启动期限；恢复绑定固定选定的执行器。重复执行会报告已登记，按原 Build Operation 查询业务结果。有预留、交接、原执行日志、证据冲突或已超期时，继续核对原操作，不使用此入口重建。

## 固定内容与适用范围

`modules/integration/candidates.py` 在同一短事务保存命令回执、固定记录及事件/Outbox。复用现有命令去重与事件存储，不建立第二份构建或执行状态机。同键同摘要先检查当前权限，再返回原结果；异摘要重用键拒绝。

不可变 InputSet 保留原需求、验收资产及方法、来源/策略、精确物理候选、完整构建定义，另加入精确 BuildRun、三个制品内容引用和本轮验证环境。相同 commit 的不同构建定义、参数、制品、资产或环境修订具有不同输入；再次开发不会修改原候选或原记录。新的受控资产进入新的来源输入及构建，不修改旧事实。

固定时检查原采集回执、构建执行和制品核对的适用性，以及 Task 当前输入、控制修订和推进资格。晚到归档的 `applicable=false` 回执不能作为本轮有效事实使用。接口不持有开发工作区写锁执行验证或构建。

`GET /api/tasks/{task_id}/candidates/{candidate_id}` 返回固定记录和三条 `EvidenceApplicability`，分别关联：

|范围|原始事实|能支持的结论|
|---|---|---|
|`source_snapshot`|已登记的 Workspace 采集回执|准确物理候选、源码 commit/快照和冻结输入|
|`build_execution`|原 BuildRun 的受信执行观察|该精确构建的执行及输出身份|
|`artifact_content`|原构建的制品内容核对回执|所列三种 OCI 内容与摘要|

引用摘要绑定原始回执，原始事实仍由 workspaces/delivery/artifacts 持有。这里的 `valid` 仅表示这些事实对该固定输入的关联当前适用，不表示源码测试、镜像运行检查或正式验收通过。已有回执没有完整实际方法/环境证据时，不补造 `EvidenceRecord(result=passed)`；本轮验证环境是后续验收的输入，不能冒充之前的构建执行环境。

查询按当前 Task 状态及输入/控制修订重新判断适用性，变化后返回 `needs_review`，保持原记录字节及历史事实。消费者必须核对准确的候选和 InputSet；不同环境的旧记录只适用于其原环境。正式验收执行、影响索引与消费者门禁见 [P2.2-02 说明](p2-verification.md)；固定候选接口本身不生成验收或完成结论。

开发验证及支持限制见 [P2.2-01 记录](../acceptance/p2/p2-2-01.md)。

`0.30.0` 补齐固定构建超时后的原身份核对：经原资源通道取得绑定相同请求和进程组的真实停止、tmpfs回收及磁盘释放事实后，Runner追加一条闭合观察，保留原intent/result/unknown观察。查询闭合不重放构建，也不会把超时构建变成成功；失败构建仍不能固定候选。新尝试在启动资源组前检查旧journal与数据库同一原操作的观察链，尚未闭合时继续拒绝。没有回执或仅“找不到容器”均不能放行；实际方法及适用范围见[本轮收尾](../acceptance/p2/p2-4-02-closeout.md)。
