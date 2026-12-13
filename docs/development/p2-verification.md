# 正式验收与报告失效规则

正式 HTTP 验收由独立的执行服务运行，报告绑定具体候选版本及当时的验收输入。人工交还会推进输入修订，采用已有报告前须核对它是否仍适用于当前输入（见[写入权说明](p2-handoffs.md)）。

## 执行与报告

验证 Run 提交报告时会自动将失败、缺项和未知结果转入[返工交接](p2-rework.md)，也支持内部调用方显式接收已有正式报告。问题修复后必须使用新候选版本重新通过完整正式验证，不能以模型自述或开发自测关闭问题。

### 独立验证 Agent

独立验证 Agent（`verifier`）使用 `agent-r2` 指令和 `named-verify-r1` 工具协议。通过 HTTP `POST /api/tasks/{task_id}/verification-runs` 启动或续接，需 `task.command`、`resource.read`、`operation.query` 和 `fact.archive`。请求传入 `work_item_id`、`candidate_id`、`round_id` 和可选的 `setup`（已准备阶段、实例本机地址及准备证据引用）。内部调用方通过 `AgentRuntimeApplication.start` 在 `ContextPackage.verification` 中传入同样的候选、轮次和准备信息。启动需有持久命令、当前权限和预算；执行阶段时，服务端核对实例地址和阶段是否与验收资产登记者的 `product` 准备证据一致。参数定义见[验证契约](../../packages/contracts/p2/verification_agent.py)。

|记名工具|参数与行为|
|---|---|
|`task_read`|无参数；读取当前 Task 状态和工作项目标|
|`candidate_list_directory` / `candidate_read_file`|仅接受相对路径、分页或行范围；从原构建绑定的工作区冻结或最终集成提交只读获取文件内容|
|`verification_run_phase`|仅传入 `phase`；执行当前已准备的阶段，地址、证据和来源由服务端绑定，内部调用 `run_phase` 并保留检查 ID、失败项、输出摘要和未知结果|
|`verification_finalize`|无参数；汇总同候选/轮次的各阶段结果及未完成意图，生成正式报告与可读 Markdown 报告，返回中文结论、报告路径、原状态和证据引用|
|`verification_result`|仅传入 `report_id`；按当前权限核对候选和轮次，返回中文结论、报告路径、当前适用性与证据|

- **结果交接**：上下文加载原需求、候选版本/InputSet、验收资产、方法与环境；模型输出 `VerificationHandoff`。`report_ready` 仅表示提交了交接，服务端会重读原报告并核对候选、轮次与适用性，再将结构化结果和证据引用写入 Run（失败或缺项报告也按实际状态交接，模型自述不会生成通过或批准结论）。
- **分阶段推进与超时**：四阶段顺序见下文。Gateway 校验前序阶段已完成，且重启与故障准备的证据时间晚于前序执行。每个 Run 仅执行一个已准备阶段：执行服务在 `seed` 后重启实例、在 `verify-persisted` 后注入故障，再以新 Run 传入新证据。同一 Session 锁定候选/轮次与策略，切换须建新 Session；结果未知时按原意图核对而不重放；关闭一轮后重验需开新轮次。同步检查子进程超时取正式方法 300 秒上限与 Run 剩余时间的较小值，超时记 `unknown`。
- **只读候选访问**：候选分页返回提交、基线与清单摘要，目录通过 `next_offset` / `next_cursor` 翻页。文件读取核对 blob 长度和摘要，最多读 64 KiB 原始文件、返回 8 KiB UTF-8 文本；二进制、超限或命中秘密过滤时返回原因。读取前后均校验当前绑定，差异与分页细则见[只读审查](p2-review.md)。早期记录见 [P2.5-03 记录](../acceptance/p2/p2-5-03.md)。

### 内部 Python 执行入口

1. 按[候选版本说明](p2-candidates.md)获取候选版本。正式验收资产须来自平台内部检出的示例项目已登记修订，不能使用候选仓库自带的入口或测试配置。
2. 由执行服务准备隔离的本机运行实例，并将候选、InputSet、验证环境和准备过程登记为证据（`seed` 后的进程重启与 `not-ready` 的故障注入须由执行服务证明）。
3. 内部生产者调用 `VerificationApplication.run_phase(actor, task_id, request, base_url=..., idempotency_key=...)`。`VerificationPhaseRequest` 携带 Task 三修订、候选、`round_id`、生产者 `source_id`、阶段及 `setup_evidence_ref`；调用者须匹配已启用的 `integration`/`product` 生产者，并具备 `fact.archive`、`resource.read` 及原构建的 `operation.query` 权限。
4. 按 `baseline → seed → 实际重启 → verify-persisted → 实际故障准备 → not-ready` 收集四阶段结果后，调用 `VerificationApplication.generate_report(...)` 传入同候选/轮次的 `phase_ids`，归档不可变报告并返回 `view`、中文 `summary` 与完整 `markdown`（仅需归档可调用 `finalize(...)`）。缺项报告可以归档，但不能选作通过证据。

直接运行阶段和归档报告的入口只在服务内部使用。HTTP 启动入口只负责启动或续接验证 Run，不能直接执行阶段、上传报告或指定未经登记的实例。

**准备证据要求**（由已登记的 `product` 生产者提供）：

- `EvidenceRecord.result=passed`，subject 为对应候选版本，InputSet 与 environment 一致；
- `support_scope` 包含当前阶段，`fact_digest` 为 `delivery_digest({"base_url": origin, "phase": phase, "candidate_id": id, "input_set_digest": digest})`；
- 本机地址仅允许带显式端口的 `http://127.0.0.1`、`localhost` 或 `::1`，不能带用户信息、query 或 fragment。

**隔离执行与幂等保护**：

- 验收脚本按清单摘要只读加载，使用 Python `-I -S` 在私有临时目录与最小环境中执行，候选代码无法篡改入口、断言或跳过规则。四阶段依次包含 43、3、2、2 项，共 50 项检查。
- 采集器逐项校验检查 ID、总数、唯一性、方法/需求/阶段、通过/失败集与退出码；只要出现缺项、跳过、额外检查或输出不完整，即使退出码为 0 也判失败。报告保存预期项、通过/失败/缺失集、完整性错误、摘要和 UTC 时间，不存响应正文、异常文本或秘密。
- 执行前先落库操作意图，执行后保存结果。同键重投返回原结果；存在意图但无结果时返回 `verification_phase_outcome_unknown`，须先核对原执行，不会自动重跑。同输入重试须使用新轮次，输入变化须重新冻结候选。

## 报告查询与采用

- `GET /api/tasks/{task_id}/verifications/{report_id}`：返回原报告、证据引用、当前 `applicability` 和 `usable`。
- `GET /api/tasks/{task_id}/verifications/{report_id}/markdown`：同会话与读权限，返回 `text/markdown; charset=utf-8` 可读 Markdown 报告。开头给出当前结论与是否可用，随后分阶段展示每项检查的中文场景、判定与通过标准，并分别列出失败、缺项和完整性问题；输入失效时保留历史结论并提示复核。已有报告可直接读取，无需重跑。
- `POST /api/tasks/{task_id}/verification-selection`：携带 `Idempotency-Key`、`expected_version`、`expected_control_revision`、`expected_input_validity_revision` 和 `report_id`，需 `task.command` 权限。仅当前适用的 `passed` 报告可选用，选择记录与 Task 版本、命令和事件同事务保存。

报告完整输入在候选版本原输入上追加最终源码 commit、候选 ID 及阶段准备证据（不覆盖原始源 InputSet）。`EvidenceMetadata.check_ids` 声明检查范围，实际结论以报告的通过、失败与缺失集合为准；历史失败、`unknown` 和 `not_run` 报告均保留但不可作为通过依据。

**接受工作项**：项目队列合入并采用同一正式报告后，调用 `POST /api/tasks/{task_id}/work-items/accept`，携带 `Idempotency-Key`、Task 三修订、`work_item_id`、`expected_work_item_revision`、`report_id` 及报告的 `evidence.input_set_ref`（作为请求体 `input_set_ref`）。

- 服务端核对 `task.command`、Task 读取和原构建 `operation.query` 权限，并确认活动 Task 下该工作项与候选归属一致、合入报告仍可用且覆盖全部必需检查、且无未关闭的阻塞返工。
- 成功返回 HTTP `200` 和 `work_item_accepted`，同事务落库接受证据、更新工作项与 Task 版本并写事件（同键原请求幂等，改正文须换新键）。
- 通过 `GET /api/tasks/{task_id}` 可查看当前状态与绑定的 InputSet。接受仅解除该工作项的前置条件，其余工作项、人测策略或未收尾写入仍由独立的 Task 完成命令统一裁决。

## 依赖变更与报告失效

- **登记失效影响**：调用 `POST /api/projects/{project_id}/verification-impacts`，带幂等键、`producer_ref`（**被替代的旧引用**）、`change_ref`（已登记的新变更）与 `reason`，需项目及受影响 Task 的 `fact.archive`、`resource.read` 权限。注意不要拿新修订的 key 去查旧消费者。
- **同步传播**：`verification_dependencies` 保存报告到生产者的依赖（含正向主键、反向 producer 与 Task 索引）。变更同事务将命中报告标为 `needs_review` 并推进未终态 Task 的输入修订（已完成 Task 的结论保留原样，但报告后续消费者仍受失效标记约束）。单次同步传播上限 128 条，超限整笔拒绝。
- **提前登记与归档拦截**：即使当前尚未命中旧报告，失效命令也会记录旧引用。归档新报告时会在共用项目锁下用全部依赖（含原始 `InputSet` 引用）核对已登记影响：只要命中任一旧引用，报告照常保存但立即标记 `needs_review` 且无法选用。
- **下游复核**：Task 完成、Release 形成、部署预检及每次新步骤许可均会重新检查报告适用性。Release 另需对应运行配置的 `artifact_runtime` 证据，HTTP 验收报告不能替代镜像运行检查。

当前正式验收仅支持示例便签项目的 HTTP 验收方法，开发验证记录见 [P2.2-02 记录](../acceptance/p2/p2-2-02.md)。
