# 正式验收与报告失效规则

正式验收由独立的执行服务按项目声明的验收配置运行，生成的只读报告绑定具体候选版本、构建操作和输入集合。代码、依赖、验收配置变更或人工交还工作区都会推进输入版本，选用已有报告前系统会重新核对有效性（见[工作区接管与交还](handoffs.md)）。

## 声明式通用验收配置

仓库根目录的 `cloudhelm.project.json`（协议 `project-descriptor-r2`，定义见 [descriptor.py](../../packages/contracts/projects/descriptor.py)）通过 `acceptance` 字段声明正式验收方式，适用于任意技术栈的多服务项目：

| 字段 | 说明 |
| --- | --- |
| `mode` | 验收模式：`none`（仅校验构建通过，期望检查项为 `build_verified`）、`commands`（执行命令检查）或 `http_checks`（执行 HTTP 接口检查）。当同时填写 `commands` 与 `http_checks` 时依次执行两个阶段 |
| `commands` | 最多 16 项 `ProjectCommandSpec`，每项包含唯一 `id`、`command`（argv 数组，不经宿主 shell）、`working_dir`、可选目标容器 `service` 和 `timeout_seconds`（1～600 秒） |
| `http_checks` | 最多 32 项 `ProjectHttpCheck`，每项包含唯一 `id`、`service` 或 `url`、`path`、`method`（`GET`/`POST`/`PUT`/`PATCH`/`DELETE`/`HEAD`）、自定义 `headers`、`expected_statuses`、`body_contains`、`json_path`（支持点路径与数组下标如 `items.0.id` 或 `$.items[0].id`）与 `json_equals` |
| `protected_paths` | 最多 64 条 POSIX glob 规则，与描述符顶层 `protected_path_globs` 合并后禁止开发 Agent 修改，保证独立验收资产不被被测代码篡改 |

各阶段执行规则（源码见 [reference_acceptance.py](../../modules/integration/reference_acceptance.py)）：

- **`commands` 阶段**：指定 `service` 时在对应运行中服务容器内执行命令，未指定时使用临时隔离容器执行；返回码为 `0` 记为 `passed`，非零记为 `failed`，超时或执行异常记为 `error`。
- **`http_checks` 阶段**：按 `service` 解析隔离候选栈内网地址（或解析指定 `url`），单次请求超时上限 15 秒、响应体读取上限 2 MiB，依次校验状态码、正文包含与 JSON 路径值。
- **日志脱敏与摘要**：每项检查保留最多 4096 字符的脱敏 `stdout_tail`/`stderr_tail` 和中文 `summary`，并对阶段内全部检查结果计算规范化 SHA-256 摘要 `output_digest`。

## 阶段执行与报告归档

正式验收的契约版本为 `verification-r2`（见 [verification.py](../../packages/contracts/integration/verification.py)），核心逻辑位于 [verification.py](../../modules/integration/verification.py)。

1. **绑定候选与构建**：先按[候选版本管理](candidates.md)冻结工作区并完成最终集成构建。系统从构建记录读取 `BuildDefinition.acceptance`，并与已登记的验收元数据核对 `acceptance_mode` 和 `required_check_ids`。
2. **准备隔离实例与证据**：执行服务为候选启动隔离运行栈，并为待测阶段登记准备证据（`EvidenceRecord.result=passed`，绑定同一候选、`InputSet` 与环境，`support_scope` 含当前阶段，`fact_digest` 匹配 `delivery_digest({"base_url": ..., "phase": ..., "candidate_id": ..., "input_set_digest": ...})`）。
3. **执行单阶段**：内部入口 `VerificationApplication.run_phase(actor, task_id, request, base_url=..., idempotency_key=...)`（需匹配启用的 `integration`/`product` 生产者及 `fact.archive` 权限）先写入 `verification.phase_started` 意图并保存命令记录，再在事务外执行检查，最后落盘 `verification.phase_finished`。同一幂等键重放时，若已有意图但缺少完成事件，返回 `verification_phase_outcome_unknown`，需先查清原操作，不自动重跑。
4. **归档只读报告**：调用 `VerificationApplication.finalize(...)` 或 `generate_report(...)` 汇总同候选同轮次的阶段结果（最多 32 个阶段），归档不可变 `VerificationReport` 并生成可读 Markdown 报告。报告结果判定如下：
   - `failed`：存在任意失败或错误检查项；
   - `not_run`：未提供任何阶段且无完整性错误；
   - `unknown`：存在缺失检查项、完整性错误（如阶段重复、验收配置摘要变化、退出码矛盾）或未结束阶段；
   - `passed`：全部期望检查项通过且无完整性错误。

验证运行提交报告时，所有失败、缺项和未知结果会自动送入[反馈返工流程](rework.md)。修复问题后必须提交新候选并重跑完整正式验收。

## 独立验证 Agent

验证 Agent（角色 `verifier`）使用 `agent-r2` 指令和 `named-verify-r1` 工具协议（契约见 [verification_agent.py](../../packages/contracts/agent/verification_agent.py)），经 `POST /api/tasks/{task_id}/verification-runs` 启动或续接（需 `task.command`、`resource.read`、`operation.query`、`fact.archive`）。请求传入 `work_item_id`、`candidate_id`、`round_id` 及可选 `setup`（包含已准备的 `phase`、仅限回环地址的 `base_url` 与 `setup_evidence_ref`）。

| 记名工具 | 作用 |
| --- | --- |
| `task_read` | 读取当前 Task 状态与工作项目标 |
| `candidate_list_directory` | 分页查看已锁定候选提交的目录结构（每页最多 64 项） |
| `candidate_read_file` | 只读查看候选提交中的文本文件（单文件上限 64 KiB、单次最多 160 行 / 8 KiB） |
| `verification_run_phase` | 按服务端绑定的准备证据运行已准备的 `commands` 或 `http_checks` 阶段，保留全部检查项与失败详情 |
| `verification_finalize` | 汇总同候选同轮次的已记录阶段，归档正式报告并返回中文摘要与报告路径 |
| `verification_result` | 按 `report_id` 查询当前候选与轮次的正式报告结论和有效性 |

- **分阶段顺序与超时**：同一 Session 锁定候选、轮次和策略；执行后续阶段前会检查前置阶段已完成且新准备证据晚于上一阶段完成时间。单阶段执行超时取 300 秒与 Run 剩余时长的较小值。
- **交接校验**：模型返回 `VerificationHandoff`（`report_ready` 时必填 `report_id`），服务端在事务内重读原报告核对候选编号、轮次与当前有效性后再写入 Run 结果。
- **中断恢复**：若验证 Run 在工具调用中途中断，续跑时会按原阶段记录和幂等键核对状态；已启动但未结束的 `verification_run_phase` 保持 `verification_phase_outcome_unknown`，不自动重跑。

## 报告查询、选用与逐项确认

| 接口 | 用途 |
| --- | --- |
| `GET /api/tasks/{task_id}/verifications` | 列出当前任务最近 128 份正式验收报告摘要与可用状态 |
| `GET /api/tasks/{task_id}/verifications/{report_id}` | 查询完整 `VerificationView`，含证据引用、`applicability`（`valid`/`needs_review`）与 `usable` |
| `GET /api/tasks/{task_id}/verifications/{report_id}/markdown` | 获取中文可读 Markdown 验收报告 |
| `POST /api/tasks/{task_id}/verification-selection` | 传幂等键、任务三版本与 `report_id`（需 `task.command`），仅当前有效且结果为 `passed` 的报告可选用 |

### 逐项确认工作项交付

合入目标分支并选用本次合入的正式报告后，可调用 `POST /api/tasks/{task_id}/work-items/accept` 逐项确认交付（每次确认一个工作项）。请求需携带幂等键、任务三个版本号、`work_item_id`、`expected_work_item_revision`、`expected_candidate_id`、`report_id` 及报告的 `evidence.input_set_ref`。

- 单人任务使用入队的工作区候选编号；多人任务中，集成项使用组合候选编号，各开发项使用本次组合选定的原始候选编号，多项可共用同一份正式报告。
- Hub 核对合入记录、权限、必需检查与阻塞返工；候选不符时返回 HTTP 409 与 `work_item_acceptance_candidate_mismatch`，请刷新任务核对[合并队列来源](merge-queue.md)后再提交。全部工作项确认后，仍需单独调用任务完成接口标记任务 `completed`。

## 依赖变更与报告失效

任何上游输入、代码版本、构建定义或验收资产变更后，均可通过反向依赖传播使受影响的旧报告失效（源码见 [validity.py](../../modules/integration/validity.py)）：

1. **登记依赖影响**：调用 `POST /api/projects/{project_id}/verification-impacts`（需 `fact.archive` 与 `resource.read`），传入幂等键、被替代的旧引用 `producer_ref`、新变更引用 `change_ref` 和原因 `reason`。
2. **原子分批传播**：Hub 在同一数据库事务中按 `(task_id, report_id)` 游标每批处理 128 条，将依赖该旧引用的全部报告标记为 `needs_review`，并推进所有未终态关联任务的 `input_validity_revision`（无总数上限；响应返回前 128 条样本、`total_reports`、`total_tasks` 与 `truncated`）。尚未归档的新报告在归档时也会核对已登记的失效事件，命中旧引用立刻标为 `needs_review`。
3. **下游复核**：任务完成、创建 Release、部署前预检以及签发远端部署步骤许可都会重新核查报告有效性。当项目 `acceptance.mode` 为 `none` 时，建 Release 校验最终合入构建的 `build_verified` 证据；配置了 `commands` 或 `http_checks` 时，必须覆盖全部 `required_check_ids` 且报告处于有效通过状态。
