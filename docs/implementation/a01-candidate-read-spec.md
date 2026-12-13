# A01 候选版本读取规格

本页对应架构细化方案 §3 与 §10.2，梳理 A01b 解析候选版本读取规格所需的核心数据字段。Run 从服务端分配的候选记录获取项目、Task 与源码标识。A01 交付时，候选读取工具仅支持工作区冻结副本，最终集成源码经现有构建路径读取；A02 的候选工具行为见 [只读审查说明](../development/p2-review.md)。

## 两种源码来源

| 维度 | 工作区冻结候选 | 最终集成候选 |
| --- | --- | --- |
| 候选与生成依据 | 按 Project、Task 与 `candidate_id` 查询 `workspace_candidates`，核对 `snapshot_json`、`snapshot_digest` 与表列一致。通过快照的 `freeze_operation_id` 查找对应的 `workspace.operation_accepted` 与 `workspace.operation_registered`，确认其为同一候选的 `CandidateFreezeReceipt` 且 Operation、请求摘要、快照和绑定均一致。执行器回执通过 `materialization_operation_id`、`runtime_scope_id` 和 `writer_scope_digest` 关联原始工作区检出和冻结证明 | `integration.prepared` 事件记录对应的 `IntegrationAttempt`，可按快照的 `freeze_operation_id` 定位；仅知候选 ID 时，从同项目同候选的准备事件查找。通过尝试的 `entry_id` 关联 `MergeQueueEntry`，核对两者 Project、Task 与条目 ID 一致，且尝试状态为 `prepared` 并包含同一快照。`freeze_operation_id == attempt_id` 对应 Git 集成准备操作，当前读取还要求 `entry.attempt_id` 等于该次尝试 |
| 归属与绑定 | `snapshot.binding` 来自冻结 Operation 与回执，包含项目、Task、WorkItem、Workspace、所有者、`source_id`、`source_revision`、`base_commit`、`workspace_revision` 和 `write_generation`。读取冻结时的版本；Task 控制与输入校验仍按原 Operation 和已分配候选核对，晚到且标记为 `applicable=false` 的回执不可用于本轮 | `snapshot.binding == entry.candidate.binding`，继承原开发候选的 Workspace、所有者、来源与冻结版本信息；`entry.control_revision`、`entry.input_validity_revision` 和 `entry.source_input_set_ref` 用于核对当前 Task |
| Git 与存储位置 | 以绑定的 Project、`source_id`、`source_revision` 核对 `project_git_sources` 中的登记内容与 `source_digest`，从平台托管 Git 仓库读取冻结提交。`snapshot.storage_id` 指向工作区存储中的封存副本，现有读取器按原 Operation 打开并校对回执 | `entry.source` 须与项目登记的 `source_json`、`source_digest` 及候选绑定中的来源 ID、修订完全相符。当前集成支持空 `source_prefix` 的托管 bare 仓库，按登记来源从 Git 存储打开精确对象；集成快照的 `storage_id` 由尝试派生，不指向工作区冻结目录 |
| 候选提交与差异基线 | 读取 `snapshot.candidate_commit`，差异比较基线为 `snapshot.parent_commit`（等于原冻结绑定的 `base_commit`） | 读取 `attempt.snapshot.candidate_commit`（即集成产出的 `integrated_commit`；而 `attempt.candidate_commit` 等于 `entry.candidate.candidate_commit`，是原开发提交）。差异比较基线为 `attempt.base_commit`（即最终快照的 `parent_commit` 及第一父提交，可能不同于继承的 `snapshot.binding.base_commit`） |
| 内容摘要 | `snapshot.manifest_digest` 绑定冻结回执、规范清单与冻结提交内容 | `attempt.snapshot.manifest_digest` 绑定本次集成产出的最终提交内容，不沿用原开发候选摘要 |

工作区侧记录分布在 [Workspace Operation](../../modules/workspaces/operations.py)、[回执登记](../../modules/workspaces/receipts.py)、[候选存储](../../modules/workspaces/candidate_store.py) 与 [当前候选读取](../../services/hub-worker/engineering_verification.py)；集成侧记录分布在 [集成记录](../../modules/integration/merge_records.py)、[准备与快照登记](../../modules/integration/merge_execution.py) 与 [现有集成构建解析](../../modules/integration/merge_builds.py)。项目来源由 [项目 Git 登记](../../modules/projects/source_tables.py) 维护，[Git 对象存储](../../modules/workspaces/git_objects.py) 在 [工程存储注册表](../../services/dev-runner/engineering_registry.py) 的 Git 根目录下按来源 ID 定位仓库。两种来源的 `manifest_digest` 均为 [规范清单](../../packages/contracts/p1/workspace_git.py) 的 SHA-256（按路径排序包含模式、字节数和文件摘要），独立于 Git tree ID 与快照记录摘要。

## 按记录串联 InputSet

| 输入层级 | 权威引用与绑定关系 | A00b 中的实际观测 |
| --- | --- | --- |
| Task 来源 | Task 当前输入修订下的 `task_inputs.input_set_key` 指向已登记的 `source_input_set_ref`；工作区来源取自原冻结 Operation 的 `result.input_set_ref`，集成来源取自 `entry.source_input_set_ref` | 两轮共享同一个已登记的 Task 来源（D1 已锁定），换轮未更换该引用 |
| 构建 | [构建输入解析](../../modules/delivery/commands.py) 生成 `BuildFixedInputs.input_set`，包含来源引用集合、以候选 ID 和精确 commit 标识且带快照摘要的引用，以及构建定义引用；受理构建时随 `BuildRun` 登记并关联构建 Operation | 只读装配了 M1、M2 的 `build-inputs-*`，同一构建定义对应不同候选引用与集合摘要；未登记 `BuildRun`，无物理构建 |
| 构建后候选记录 | [`FixedCandidateRecord`](../../modules/integration/candidates.py) 的 `input_set` 在构建输入基础上追加 BuildRun、执行方法、制品与环境，持有独立的 `fixed-candidate-*` ID、`build_operation_id` 与 `source_input_set_ref`（现有验证/审查 Run 分配的就是此记录） | 未生成该记录及 `candidate-inputs-*`；M1、M2 仅包含集成尝试源码快照 |
| 验证报告 | [验证报告](../../modules/integration/verification.py) 通过 `candidate_id`、`build_operation_id`、`source_ref` 和 `source_input_set_ref` 串联构建后候选、构建、源码提交与 Task 来源，保存本轮 `input_set`、证据输入引用以及方法、资产与环境 | 未生成报告、`verification-inputs-*` 或人类批准；A00b 的独立读断言单独维护，与正式便签验收资产分开 |

Task、构建、构建后候选记录和验证报告各自维护独立的 InputSet，必须按记录 ID、修订号、摘要与引用逐级核对；仅内容清单摘要相同不能互相顶替。

## 当前读取、构建和采纳

- **当前读取**：保留验证/审查角色、Run、Task 与原记录的读取授权。A01b 根据已分配候选解析快照规格，校验归属、当前绑定与输入；若集成候选缺少对应尝试、绑定不一致或 Git 来源未登记，直接返回明确错误。只读解析不需要申请新构建权限，也不触发物理操作，但底层存储仍须是已登记且可读的来源。被替换的旧尝试保留原事实，本阶段不开放历史查询入口。
- **新构建**：[构建准入](../../modules/delivery/commands.py) 继续校验构建权限、Task 推进资格、控制/输入版本号及当前集成尝试。构建从已登记来源按精确 commit 提取整棵源码树并核对清单及逐文件长度/摘要，不依赖候选工具的分页结果。A00b 中观测到 M2 成为当前尝试后，M1 的构建输入解析按预期返回 `integration_attempt_not_current`。
- **结果采纳**：[集成证据检查](../../modules/integration/merge_validity.py) 与 [应用执行](../../modules/integration/merge_execution.py) 另行核对当前适用报告、对应尝试的批准及目标分支旧 SHA。目标分支移动不会改写已冻结候选的文件或差异基线，但旧验证结果不能用来批准新尝试或支持 Task 完成。

## 交给 A02

[A01b 解析入口](../../modules/integration/candidate_read.py) 为 `read_current_candidate_spec(connection, task, inputs)`。调用方在已授权的短事务内传入当前 Task 与该 Run 对应构建的 `BuildFixedInputs`，返回 `CandidateReadSpec`，包含 `snapshot`（含 Project/Task 绑定、候选、提交、基线、清单与存储标识）、`git_source`、`source_input_set_ref`、`build_input_set_id` 和 `build_input_set_digest`；集成来源另附 `integration.entry_id` 和 `integration.attempt_id`。构建后候选记录与验证报告仍由调用方核对，不替代源码规格解析。

错误码约定如下：缺集成尝试返回 `candidate_read_integration_attempt_not_found`，绑定不符返回 `candidate_read_binding_mismatch`，缺可核对的 Git 登记返回 `candidate_read_git_source_unregistered`，尝试已被替换返回 `integration_attempt_not_current`。解析函数只查库核对登记，不直接读取 Git；A02 读取尚未合入目标分支的候选提交时，不能沿用 `open_commit` 的目标分支可达性检查，也不能用目标引用替代候选提交。

A02 在 [验证](../../modules/agent_runtime/verification.py) 与 [审查](../../modules/agent_runtime/review.py) 入口采用“短事务解析规格 → 事务外分页读取 → 返回前复核授权和 Run 绑定”的流程，模型仅提供路径、行范围和分页参数。Worker 按精确 Git 对象列目录、限长读文件和分页读差异，每页返回一致的候选 ID、提交、基线与清单摘要；遇到对象丢失、摘要不符或内容不可安全展示时直接报错，不回退到分支头、原开发提交或可变工作区。继续复用现有候选工具，不新增公开路由。

对照 [A00b 输入](../acceptance/a00b/README.md) 与 [独立断言](../acceptance/a00b/candidate-read-assertions.md)：M1 源码包含 T1 独有文件而 D1 没有，T1 → M1 差异只体现排序改动；M2 以 T2 为基线并合入第二个目标文件。验证覆盖同一尝试的构建输入核对、目标分支移动后旧结果拒绝以及跨 Task 越界读取拦截；完整产品读取与采纳实测记录由 A02e 维护。
