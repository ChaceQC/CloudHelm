# 如何执行正式验收，旧报告何时失效

正式 HTTP 验收由独立的执行服务运行，报告绑定具体候选版本及当时的验收输入。人工交还会推进输入修订，采用已有报告前须核对它是否仍适用于当前输入（见[写入权说明](p2-handoffs.md)）。

## 执行与报告

源码 `0.27.0` 的[返工交接](p2-rework.md) 在验证 Run 提交报告时接收失败、缺项和未知问题，也支持受控调用方显式接收已有正式报告。修复使用新候选和当前完整正式验证，原受控资产、方法与报告适用性规则继续生效；不以模型自述或开发自测关闭问题。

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

### 既有受信执行入口

1. 按[固定候选说明](p2-candidates.md)取得不可变候选。正式资产必须是平台受控 checkout 中已登记的固定参照修订，不能指定候选仓库中的入口或测试配置。
2. 由受控执行方准备隔离的本机实例，将准确候选、InputSet、验证环境和准备事实绑定为已登记证据。`seed` 后的实际进程重启、`not-ready` 的真实故障准备由执行方证明；HTTP 检查本身不能证明这些准备确已发生。
3. 受信生产者调用 `VerificationApplication.run_phase(actor, task_id, request, base_url=..., idempotency_key=...)`。`VerificationPhaseRequest` 携带当前三类修订、候选、`round_id`、生产者 `source_id`、阶段及 `setup_evidence_ref`；调用者必须匹配已启用的 integration/product 生产者，并具有当前 `fact.archive`、`resource.read` 及原构建的 `operation.query` 权限。
4. 按 `baseline → seed → 实际重启 → verify-persisted → 实际故障准备 → not-ready` 的顺序收集四份事实。`VerificationApplication.generate_report(...)` 使用同一候选和轮次的 `phase_ids`，归档不可变报告，再返回 `view`、中文 `summary` 和完整 `markdown`。只需归档的现有生产者仍可使用 `finalize(...)`。缺项也能归档，不能被选择为通过。

生产者入口是内部 Python API，不接受公开 HTTP 上传的报告、命令、执行入口或实例地址。验证角色沿上述受控 Gateway 调用该入口；实例准备仍由受控调用方负责，没有新增调度器或持久工作流。

准备证据由已登记的 product 生产者提供，须满足：

- `EvidenceRecord.result=passed`，subject 为准确固定候选，InputSet 为该候选原始完整输入，environment 与候选一致；
- `support_scope` 包含当前阶段，`fact_digest` 为 `delivery_digest({"base_url": origin, "phase": phase, "candidate_id": id, "input_set_digest": digest})`；
- 本机地址仅允许显式端口的 `http://127.0.0.1`、`localhost` 或 `::1`，不带用户信息、查询或片段。实际环境身份与重启/故障事实由受控准备方法负责，摘要本身不证明物理事实。

资产加载复用固定清单及摘要，脚本字节经只读读取后以 Python `-I -S` 执行，使用私有临时工作目录和最小环境。候选无法替换入口、断言、用例或跳过规则；不支持的修订直接拒绝，不自动降低要求。四阶段要求分别为 43、3、2、2 项，共 50 项，来自原独立清单；本包不修改原验收资产。

受信采集器核对实际检查 ID、数量、唯一性、方法/需求/阶段、通过与失败集合和退出码。缺项、跳过、额外检查或输出不完整即使退出码为 0 也不能通过。报告保存预期、实际通过/失败、缺失项、完整性错误、输出摘要及 UTC 观察时间；不保存响应正文、异常文字或实际秘密。

执行前先提交原身份意图，执行后另存事实。相同键重投只返回原事实；存在意图但没有结果时返回 `verification_phase_outcome_unknown`，先核对原执行，不自动再次写入测试实例。正常同输入重试使用明确的新轮次；输入变化重新固定候选。

## 查询与选择

- `GET /api/tasks/{task_id}/verifications/{report_id}` 返回原报告、证据引用、当前 `applicability` 和 `usable`。
- `GET /api/tasks/{task_id}/verifications/{report_id}/markdown` 使用相同的当前会话和读取权限，返回 `text/markdown; charset=utf-8`。可读版先说明当前结论与能否使用，再分阶段显示每项检查的中文场景、判定和通过标准。失败、缺少结果和证据完整性问题分别显示；输入失效时保留历史结论并提示需复核。已存在的报告也可直接读取，不需要重新执行。原 JSON 路径、报告身份及合入门禁保持原契约。
- `POST /api/tasks/{task_id}/verification-selection` 携带 `Idempotency-Key`、`expected_version`、`expected_control_revision`、`expected_input_validity_revision` 和 `report_id`，要求当前 `task.command` 权限。只有当前适用的 passed 报告可以选择；选择、Task 版本、命令及事件同事务保存。

报告完整输入保留原固定候选的源码/构建/制品/环境引用，再加入准确最终源码 commit、固定候选和阶段准备证据；同 commit 的不同构建或环境不会混为同一输入。原始源 InputSet 仍独立保留，不覆盖旧记录。`EvidenceMetadata.check_ids` 声明该报告检查范围，实际执行结果以报告的通过、失败、缺失集合为准，未知或未执行不会因此变为通过。

Task 完成投影只读取显式选中的正式报告及其完整输入。报告选择、合入审查和工作项接受各有独立回执。历史失败、unknown、not_run 报告均保留，不能作为当前通过证据。

项目队列合入且选用同一正式报告后，调用 `POST /api/tasks/{task_id}/work-items/accept`。请求使用 `Idempotency-Key`，正文携带当前 Task 的 `expected_version`、`expected_control_revision`、`expected_input_validity_revision`，以及 Task 查询给出的 `work_item_id`、`expected_work_item_revision` 和报告的 `report_id`、`evidence.input_set_ref`（作为正文 `input_set_ref`）。报告 InputSet 与构建候选或工作区 InputSet 分开。

服务检查当前 `task.command`、Task 读取和原构建的 `operation.query` 权限。活动 Task 下已提交且未被更新的工作项，须与原候选归属一致；准确合入报告须仍可用、覆盖声明的必需检查，并且该工作项无未解决的阻塞返工。成功返回 HTTP 200 和 `work_item_accepted`，同一事务登记接受证据、更新工作项与 Task 版本并写入事件。同键原请求返回原回执，改正文须用新键。通过 `GET /api/tasks/{task_id}` 查询当前状态和该项绑定的 InputSet；输入失效保留原接受事实，旧依据不能用于完成。

接受只解除该工作项的完成门槛。其余必需项、纳入策略的人测或未知写入仍按原规则检查；只有单独的 Task 完成命令可以生成完成报告。

## 变化与消费

`POST /api/projects/{project_id}/verification-impacts` 携带幂等键及 `producer_ref`、`change_ref`、`reason`。前者是**被替代的准确旧引用**，后者是已登记的新变化；不能拿新修订的完整 key 查旧消费者。调用者须具备当前项目及受影响 Task 的 `fact.archive`、`resource.read` 权限。

`verification_dependencies` 保存报告到准确生产者的依赖，并提供正向主键、反向 producer 与 Task 索引。变化在同一事务内把所有命中报告标为 `needs_review`，并推进适用的未终态 Task 输入修订；已完成 Task 的报告及业务结论保持原样，其报告的后续消费者仍受独立失效标记约束。传播有界且同步完成；超出本次 128 条影响范围时整笔拒绝，不能据此宣布变更已生效，需后续受控维护方案处理该范围。

影响命令即使没有命中已归档报告，也记录准确旧引用。归档新报告时，在与失效命令共用的项目锁下，用报告的全部依赖（包括原始 `InputSet` 引用）核对已登记影响。任一完整旧引用命中，原报告和 `EvidenceRecord.result` 照常保存，报告归档时即为 `needs_review`，不能选择。未命中的报告仍按现有门禁判断适用性。原影响命令和报告的幂等重投返回各自原回执；当前适用性通过报告查询获取。

Task 完成、Release 形成、部署预检及每次新步骤许可均重新检查报告适用性。原 grant 的同身份查询及已启动步骤收束仍按原协议处理。Release 另要求准确运行配置的 `artifact_runtime` 证据，固定 HTTP 报告不能替代镜像运行检查；方法、环境及支持范围也须匹配。旧报告和旧 Release 不自动获得新的受控验收门禁通过。

当前只支持已固定的参照 HTTP 方法。新增正式资产、可跳过规则或其它技术栈需独立受控修订；不构成 UI、迁移、独立机器交付、容量或人工验收。开发验证及固定输入见 [P2.2-02 记录](../acceptance/p2/p2-2-02.md)。
