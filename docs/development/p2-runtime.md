# Agent 运行时

对应源码在 `modules/agent_runtime/` 和 `modules/tool_gateway/`。当前软件版本见 [pyproject.toml](../../pyproject.toml)，开发环境按 [Hub 说明](p1-hub.md) 从空库初始化。

开发、审查、验证和协调分别使用 `named-r5`、`named-review-r1`、`named-verify-r1` 和 `named-coordinator-r1`。运维调查使用 `p5-operations-tools-r2`，只读部署分析使用 `deployment-tools-r2`。

- 早期单 Agent 端到端记录（便签项目）：[A11 记录](../acceptance/p2/p2-1-a11.md)
- 早期单 Agent 费用与耗时数据（非 P3.4 正式对照）：[P2.5-02 早期基线](../acceptance/p2/p2-5-02.md)
- 验证、审查与返工：[正式验收](p2-verification.md)、[代码审查](p2-review.md)、[反馈返工](p2-rework.md)
- 工作区接管与交还：[写入权说明](p2-handoffs.md)（人工接管期间暂停本工作项，交还后新 Run 会拿到人工修改差异，旧 Run 不能再写）

## 只读部署分析

从[项目源码入口](p1-engineering.md#分析部署要求与采纳文件建议)启动 `deployment_planner`。每次只排入一个分析 Run。`max_output_tokens` 默认 4096，可填 1～1,000,000 的整数，包含本轮推理和多次工具调用。每次模型请求和工具调用都检查当前授权、任务取消和输入版本，请求另按模型定价检查并预留预算。已停止的分析保留请求与费用记录。

- `deployment_read_source` 从本次提交和目录中读取过滤后的文档、清单与部署文件。默认读取 120 行，一次最多 160 行、8 KiB。模型不能指定其他提交、凭据路径或工作区。
- `deployment_check_spec` 检查 Compose 和项目描述草稿，返回问题位置和原因。工具不执行仓库脚本，也不连接目标机。
- `deployment_read_target` 按本轮指定的 `binding_id` 读取目标平台、资源上限、支持的步骤、当前执行器最近一次上报的时间和服务状态。尚无上报时返回 `target_observation_missing`。
- `deployment_read_result` 按本轮指定的 `result_id` 读取一条结构化结果。可按 `service` 缩小范围，检查编号 `check_id` 的用法见下表。

| `result_id` 的来源 | 可查询的内容 |
|---|---|
| 构建操作 | 候选提交、构建状态、产出服务和退出码。此项不接受 `check_id` |
| 正式验收报告 | 对应提交、构建操作、检查结果和失败详情。可查 `site.entry_asset` 等检查项 |
| 部署计划或部署操作 | 计划编号、当前状态、服务、步骤进度和审批前检查。可按步骤编号或检查代码筛选 |

两个编号都可省略。只允许查本项目本轮指定的记录，部署计划或操作还须与同时填写的环境相符。工具不接收任意地址或宿主命令，不返回连接资料或原始日志。分析详情的 `handoff.observed_refs` 列出实际读到的节点上报和结果编号。诊断时分别核对线上版本、报告对应的提交和这次选择的源码。

Hub 按[结构化输出](../../packages/contracts/p2/deployment.py)核对引用是否落在本轮读过的行内，补充缺失文件、原文件摘要和差异。采纳文件建议后，新开发任务只收到所选文件中的本工作项部分，仍按工作区权限写入。

自动推进时，队首构建失败会把构建操作编号交给开发。正式验收明确失败时，返工说明带上报告编号、失败或缺失的检查项和各阶段失败详情。沿用项目的返工次数和预算限制，修复后提交新候选并重跑原检查。结果不明时先查原操作。分析工具不能发起返工或批准上线。

## 启动与上下文

模型端点、协议、密钥、模型列表、推理强度、服务档位和单价统一由版本化数据库配置管理（`p2-model-config-r2`）：

- **作用域与默认选择**：通过 `GET/POST /api/model-configs`（全局，需至少是一个项目的 owner）和 `GET/POST /api/projects/{project_id}/model-configs`（项目级，需 `project.manage`）维护。没指定配置时按 **项目级默认 > 项目级最新已启用 > 全局默认 > 全局最新已启用** 解析；无可用配置返回 `agent_model_configuration_not_configured`，绝不跨项目借用别的项目配置。
- **双协议与自定义地址**：支持 `openai_responses`（`/responses`）和 `openai_chat_completions`（`/chat/completions`，兼容 DeepSeek、百炼、智谱、OneAPI/NewAPI、OpenRouter、Ollama/vLLM 等）。支持 `https://` 及本机/局域网 `http://` Base URL（拒绝内嵌凭据、query 和 fragment）和可选非敏感附加头。
- **密钥加密与隔离**：API Key 经 `POST /api/(projects/{project_id}/)model-configs/secrets` 录入或轮换，用服务端主密钥文件 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 做 AEAD（`hkdf-hmac-sha256-ctr-v1`）加密入库，绑定 `(scope_kind, project_id, config_id, secret_version_id)`，不进命令摘要、DBOS 参数、运行历史或桌面端 SQLite。`cloudhelm_api` 读不了密文列，只有 `cloudhelm_worker` 发请求前即时解密；本地免密推理服务可选 `auth_mode="none"`。
- **多模型与定价**：每个配置最多 64 个模型，设上下文窗口、最大输出（最高 1,000,000）、响应模型名匹配（`exact`/`prefix`/`any`）、默认 `reasoning_effort` 和 `service_tier`，以及定价模式（`custom` 每百万 token 单价、`official_snapshot` 官方 r2/r3 预设、`free` 免费、`unpriced` 未定价）和 `service_tier_multipliers`（留空按 1× 算，填写后按表内倍率缩放；预设 `gpt-6-luna` 含 `standard=1`，`gpt-6.2-sol` 含 `standard=1`、`ultrafast=3`）。支持 `USD`/`CNY`（须与定价币种一致，`free`/`unpriced` 通用），可设 `missing_cache_policy="flat_input_rate"` 兼容不回缓存写入字段的端点。
- **推理强度与档位**：支持 7 档 `reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）和标准/自定义 `service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 等）。新建 Session 时按 **启动参数 > 单模型默认 > Provider 默认** 锁定进 `RunPolicy`，同一 Session 续接不能改配置（换配置新建 Session）。
- **版本化修改**：改配置生成新修订，不用重启 API 或 worker；老 Session 和历史请求继续绑原修订。

内部启动入口 `AgentRuntimeApplication.start(source_command_id, RuntimeStartRequest)` 要求来源命令已落库且调用者仍有权限。新 Session 的 `RunPolicy` 锁定配置修订、模型名、推理强度、档位和密钥版本引用。启动在同一个短事务里写 Session、Run、`WorkflowBinding` 并经 `enqueue_in_transaction` 入队。同一 Session 同时最多一个 `queued` 或 `running` Run。

### 隔离任务中试用双开发会话

1. 新任务尚未开始写代码时，在“Agent 推进”里选择“请协调 Agent 建议分工”。这会以 `role=coordinator` 启动一轮只读会话，不创建工作区。它能看起始代码、任务进度、依赖和返工记录，不能批准或修改文件。
2. 核对并按需修改建议中的接口、目标、文件、依赖和单项预算，再保存分工。也可以[手工分工](../acceptance/p3/p02.md)。分工保存后分别选择两个开发项启动，每次使用最新任务版本。重复发送同一次启动命令要沿用原 `Idempotency-Key`。
3. Worker 默认每次执行一个模型工作流。只在隔离库启动 Worker 时添加 `--experimental-parallel-models`，可把 `models` 队列的本机和全局并发调到 2。工程队列仍一次执行一项。在集成等待期间可另请协调 Agent 检查返工依据。实际执行记录见 [P03](../acceptance/p3/p03.md)。

### 开发会话间的提问和回复

开发会话统一使用 `named-r5`。只有保存分工后才向开发者提供下面五个工具，原有单人会话可在加人后继续使用。协调、审查和验证会话没有这些工具。

| 工具 | 用法 |
| --- | --- |
| `message_send` | 用 `recipient_key` 指定同任务的开发项。传本会话内的短编号 `message_id`、正文和可选路径。回复时用 `reply_to` 引用平台返回的问题编号。重试沿用同一短编号和同一内容。 |
| `message_inbox` | 读取本会话收到的消息，将新消息标为已送达。 |
| `message_process` | 将已处理的来信标为已处理。回复原问题时会自动标记。 |
| `message_await` | 传问题编号 `question_id`。已有回复就直接取回，否则先保存历史并结束本轮。回复到达时按当前权限、输入、分工和预算检查能否继续。 |
| `peer_diff` | 用 `task_read` 查到同事的候选编号，按该编号只读查看差异。对方换版后要重新查询。 |

“Agent 推进”展示最近 16 组问答和处理时间。点击回复里的问题编号可以回看原问题。开发会话在新一轮或读取任务时能看到当前可联系的同事和未处理消息数。发送问题不会启动整组开发者，只有已登记等待并符合条件的会话会因回复自动继续。

保存分工时可调整回复提醒时间 `reply_timeout_minutes`（默认 30 分钟）和无进展返工次数 `rework_limit`（默认 3）。超时仍会等原回复。互相等待时最后试图加入等待的会话会暂停。连续收到同一阻塞问题且代码和测试证据没变时，对应工作项暂停。可以在原开发会话点“补充意见并继续”，说明先由谁回答或改用哪种检查方法。

任务页的暂停和恢复分别调用 `POST /api/tasks/{task_id}/pause` 和 `POST /api/tasks/{task_id}/resume`，要求 `task.command`、当前三个任务版本和幂等键。暂停返回 202，停止派发并排队核对已有操作。已经在途的回复仍可保存。恢复返回 200，Hub 会复查已满足的等待，过期输入、撤权或预算不足都不会启动新一轮。

暂停保留 `control_revision`。模型生成中被暂停时，原会话会记下 `task_paused`。恢复时先接收已经返回的结果，再继续其他能独立开发的工作项。一个会话等工具结果时，其他会话可以继续。

如果结果已到但会话无法继续，在「开发与会话」查看 `resume_blocked_reason`。按提示检查模型、成员权限或预算，处理后暂停再恢复任务。需要核对写操作时，使用原操作 ID 查询。

### 中途更改便签需求或调整分工

在“Agent 推进”选择本轮适用的独立检查。标题搜索和标题加正文搜索都用 `q`，另有单独的 `keyword` 参数演练。提交前核对新目标、接口说明、每个开发项的处理方式和已发出的写入。任务可以保持暂停，确认新要求不会自动恢复任务。

下列 POST 请求都带 `Idempotency-Key` 和当前任务的三个版本。需要有权限的用户操作，检查 `task.command`、`workspace.write`、`operation.query` 及读取权限。

| 接口 | 处理方式 |
| --- | --- |
| `/api/tasks/{task_id}/work-plan/revise` | 另需 `project.manage`、`fact.archive`。提交 `profile`、`goal`、`contract` 和覆盖全部在岗开发项的 `changes`。单人只传一项，`key` 为 `solo`，`action` 为 `modify`，`goal` 写变更后的开发目标。多人按实际分工填写 `key`、`goal` 及 `action`。修改代码用 `modify`，保留并复查用 `recheck`，确实无关才用 `unchanged`。 |
| `/api/tasks/{task_id}/work-plan/expand` | 单人工作区已有改动时，请协调者建议或手动提交 `plan`。排在第一位的开发者继续使用原会话和工作区，必须保留已写过的文件。先核对剩余预算和未结束的操作。 |
| `/api/tasks/{task_id}/work-plan/consolidate` | 传接手人所在工作项 `target_key` 和原因 `reason`。接手人在自己的工作区逐份合并已有成果，旧工作区和差异保留供查看，旧项不能再写。请先处理仍须原工作区提供证据的阻断返工。 |

搜索的 `profile` 可用 `title`、`body` 或 `keyword`。从便签原有 50 项验收开始，文案依次用 `copy-initial`、`copy-revised`，迁移依次用 `migration-initial`、`migration-revised`。跨题、跳过初版或重复追加会返回 `revision_checks_mismatch`。文案初版修改两个标题，追加时修改首页标题。迁移两轮都修改 ORM 和迁移脚本，路径见[验收说明](p2-verification.md#文案和迁移验收)。

任务详情的 `latest_requirement_change` 记录原要求、新要求、确认人、确认时间和各项安排。需要复查或修改的工作请用原开发会话重新读取当前文件和差异。只有逐轮确认不受影响、目标与依赖未变的开发项能沿用原候选。组合时还会核对候选编号、工作区和代码来源。新组合统一使用本轮任务输入和验收要求。

### Task 页面与 HTTP 入口

在 Task 页启动任务后，选好工作项、模型配置和输出 token 上限即可点“启动 Agent Run”。开发推进需 `task.command` 和 `workspace.write`（项目 owner 默认没有 `workspace.write`，需在项目管理里授予）；每次调工具还会单独验对应权限。

|接口|说明|
|---|---|
|`POST /api/tasks/{task_id}/agent-runs`|传 `Idempotency-Key`、Task 三版本、`work_item_id`；可选 `model_config_id`、`model_name`、`reasoning_effort`、`service_tier`、`max_output_tokens`（默认 4096，最高 1,000,000）和 `human_message`（补充说明，≤ 4096 字）。不设单轮时长上限和单次预留上限。上下文、工具和预算由服务端装配|
|`POST /api/tasks/{task_id}/agent-runs/{run_id}/cancel`|校验三版本和 `task.command`，只取消单条 Run。`queued` 直接转 `interrupted`（200）；`running` 写取消标记返回 `cancel_requested`（202），等 Worker 停流并存完已完成历史和请求记录后再转 `interrupted` 并暂停 Session|
|`POST /api/tasks/{task_id}/agent-sessions/{session_id}/delete`|校验三个任务版本、`expected_session_version` 和 `task.command`。会话没有活跃 Run 和未结束的等待时可以删除，删除后清空 `work_items.owner_session_id`。保留历史审计，已发生的费用仍计入任务预算|
|`POST /api/tasks/{task_id}/review-runs` / `verification-runs`|启动或续接只读审查（`named-review-r1`，5 工具）或独立验证（`named-verify-r1`，6 工具，需额外 `fact.archive`，支持可选 `setup`），绑定候选及可选报告/轮次|
|`GET /api/tasks/{task_id}/rework` 及 `POST .../rework/{receive,resolve}`|查返工队列（`open`/`needs_review`/`resolved`），接收问题或凭新候选验证证据关闭返工|
|`GET/POST /api/model-configs`、`.../secrets`、`.../test`、`.../{config_id}/delete`（含项目级）|管理模型配置、默认项、加密密钥和只读探测。Run 还在排队、执行或等待结果时，删除所用配置会返回 `model_config_in_use`。删除时追加带 `deleted_at` 的修订、吊销密钥，只有被删项是默认配置时才清空默认选择。重用 ID 不会恢复旧会话的调用权限。`/test` 支持 `GET /models`（≤ 1 MiB）和流式推理探测，拒绝云元数据和保留地址，项目级默认拒绝内网（除非设置 `CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1`）|
|`GET /api/tasks/{task_id}/agent-summary`|需 `resource.read`、`operation.query`。返回 Task 版本、工作项与能力（优先读工作区 `cloudhelm.project.json`）、Session、近期 Run、未完等待和费用汇总。`work_items` 带最近的 `handoff_id` 和 `handoff_state`。任务与工作项的 `budget.known_calculated_cost`、`budget.known_billed_cost` 各自汇总所有请求，缺金额时返回 `null`。协调者费用只计入任务，`fees` 仍限已列轮次|
|`GET /api/tasks/{task_id}/agent-runs/{run_id}`|同权限，核对 Run 归属后返回终止原因、结构化 `handoff`、工具时间线、请求摘要、等待和引用|
|`GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=0`|建立最长 25 秒的 SSE 流（`p2-agent-stream-r1`，最多 512 帧，每 250ms 轮询且不占 DB 连接），推脱敏实时展示增量|
|`GET /api/tasks/{task_id}/agent-diff/{work_item_id}`|查看工作区相对检出基线的当前差异（只作开发观察，不算候选或验收证据）|

**启动、续接与中断恢复**：
- **首次启动**：自动复用工作区创建服务给当前工作项绑工作区，把 `pending` 初始项推进到 `running`，全部写入和 DBOS 入队在同一事务提交。
- **继续原 Session**：传 `session_id` 和 `expected_session_version` 接着已提交历史开新 Run，不能同时改策略；有活跃 Run、未完等待、版本冲突或任务已关闭时拒绝。非空历史续跑不再重发首轮全量上下文：末尾为未获回复的原请求且无新补充意见时直接重发原请求；有补充意见或衔接上一轮回复时只发精简增量，必要时合并末尾未回复用户请求避免连续 `user` 消息。协调会话同样支持原会话续跑，任务级 `/resume` 也会恢复因瞬时失败、超时或任务暂停进入 `paused` 的会话。
- **前置检查**：按 [B00 工作项规格](../implementation/b00-work-item-run.md) 校验前置证据、权限和预算余量，缺必需产物或就绪环境时不建 Run。
- **上次中断留下未配对工具调用**：手动续跑时服务端自动按原调用核对——写命令和 `build.request` 按幂等前缀回查（已受理回原结果，未受理回 `ToolFailed`）；`verification.run_phase`/`finalize` 已启动未完保持 `verification_phase_outcome_unknown` 不自动重跑；只读工具返回安全中断失败让模型按需重试。
- **返工联动**：验证或审查交接时同事务写问题并通知原开发 Session，阻塞问题让原工作项回到 `ready`；续跑时上下文自动带入未关闭问题。

**查询限额与费用汇总**：
- 摘要最多返回 32 工作项、8 Session、每 Session 8 近期 Run、8 未完等待（超限标 `truncated`）；`fees.scope = "listed_runs"` 汇总列出 Run 的最新请求，分开返回 `known_calculated_cost`、`known_billed_cost`、`unknown_reserved_cost` 和 `effective_budget_cost`。单轮明细最多 16 条工具事件、12 条请求、8 条等待（金额用十进制字符串，未知为 `null`）。
- Desktop 折叠只查摘要、展开才拉明细并订 SSE；工作区 diff 限 16 文件、单文件 8KiB、总计 32KiB，跳过敏感路径，命中秘密规则的补丁显示 `[REDACTED]`。
- 模型直接调 `workspace_read_file` 这类记名工具名，Gateway 内部动作名带点（如 `workspace.read_file`），映射见 [tool_protocol.py](../../packages/contracts/p2/tool_protocol.py)。API 读 diff 须与 worker 共用 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 与平台存储。

## 运行能力与权限预算检查

|能力项|当前实现|
|---|---|
|模型与协议|全局/项目级版本化配置；PydanticAI 2.55.0，支持 `openai_responses`/`openai_chat_completions`、7 档 `reasoning_effort`、`service_tier` 和 `temperature`；内置 Standard r2 / Ultrafast r3 预设、自定义模型、在线探测和 `USD`/`CNY` 计价|
|工具体系|开发 `named-r5`（29 个开发工具含可选 `web_search`/`web_fetch`，有分工时另加 5 个协作消息/差异工具）、审查 `named-review-r1`（5 工具）、验证 `named-verify-r1`（6 工具）、协调 `named-coordinator-r1`（1 基础工具 + 可选联网工具）。开启 `parallel_tool_calls=True`，只读批次最多 8 条；写入、提交、等待和验收等非只读工具须单独调|
|单轮限制|不限单轮运行时长和单次预留上限；受 Task 总预算、输出 token 上限和防死循环限制约束；HTTP 请求体限 1 MiB，逐笔记账不限次数|
|重试与修复|OpenAI Responses、OpenAI Chat 与 Anthropic Messages 的偶发网络、429/5xx 和断流重试统一收口在 `run_turn()` 内原地执行（单步最多 3 次、单轮最多 6 次，指数退避并尊重 `Retry-After`），每次重试仍经过 `_AdmittedTransport` 复查权限与预算。建连前未送达或 HTTP >=400 且无 usage 的失败尝试按 0 费用结算释放预留；200 SSE 流中途断开无 usage 时保持 `unknown`|
|流式与隔离|上游调用和探测强制 `stream=true`（Chat Completions 开 `stream_options.include_usage=true`），中断半截响应不入历史；Worker 把脱敏增量写进 `agent_run_stream_chunks`（上限 512 帧）供 SSE 推送。不开宿主 shell、数据库直连或外部 MCP；`sandbox_exec` 只在隔离容器里白名单执行，拒非流式和后台模式|
|缓存与计费|按厂商实测 usage 算费，缺项留 `unknown`；计算费用与外部账单分开存|

每次发 HTTP 模型请求前，都重查 worker 状态、权限、任务状态、控制/输入版本、Session/Run 状态和 Task 总预算余额，并先落库请求 ID 与正文摘要；每次工具调用也单独验权限和白名单。

**预算与计费规则**：
- `free` 模型不扣 Task 预算。
- `custom` / `official_snapshot` 要求计价币种和 Task 预算币种一致（`USD`/`CNY`），按实测 usage、上下文档位和 `service_tier_multipliers` 算费，累计花费达到或超过 Task 总预算后停发新请求。
- 协调和已分工工作项要能计算预留费用。缺单价或档位时，启动返回 `model_pricing_unavailable`。每次发请求前，按请求字节数加 8192、输出上限和费率计算预留，检查任务、工作项和本轮剩余额度。单人任务使用 `unpriced` 模型时仍只记次数，费用待核。
- `agent-summary` 中的 `budget` 覆盖整项历史，各工作项也有自己的 `budget`。协调费用只计入任务。未返回用量时保留该次预留，返回用量后按计算费用和同币种账单的较大值扣减。预算不足会停止新请求，已有工作区和历史仍可查看。

## 工程上下文加载

worker 通过平台存储和 `GitObjectStore` 从精确 commit 装配上下文，加载器未配、源码不可读或权限失效就在发请求前直接停下：

|内容|来源与规则|
|---|---|
|需求与验收|读当前项目登记的需求 statement、必需 check IDs 和 method 正文（均须属当前 `InputSet`）|
|规范、源码与契约|`ContextPackage.source_reads` 指定 path、文件 SHA-256、purpose、start_line 和 max_lines；限当前 `source_ref` commit，自动带根目录及祖先目录的 `AGENTS.md`|
|决定、未决项与证据|按引用读登记元数据；源码文件型引用用 `authority=source-files` 并配 `source_reads`，不调模型总结|
|人工交还|从原 baseline/returned 冻结快照算真实 diff，不重扫可变工作区|
|运行策略|`role` 为 `developer`/`reviewer`/`verifier`，`instruction_revision=agent-r2`；指令走 SDK instructions，项目内容当数据|

例如源码片段：`{"path":"src/main.py","digest":"sha256:<完整文件摘要>","purpose":"source","start_line":1,"max_lines":120}`。

- **容量限制**：默认不拉整仓。最多 8 片段、每片 ≤ 160 行、单文件 ≤ 64KiB、源码合计 ≤ 32KiB、路径索引 ≤ 64 条（支持 `next_start_line` 续读；暂不支持非空 `source_prefix`）。人工修改最多 32 变更、前 8 项 diff（≤ 8KiB）。最终 prompt 上限 64KiB，超限直接报错不偷偷丢内容。DBOS 参数只传 `run_id`。
- **事务外装配与复核**：先短事务锁工作项、版本和读取规格，放锁后再校验 SDK 历史、读 Git 和组装 prompt；发首个请求前再复核一次权限和绑定（撤权立刻停，不记请求也不扣费，见 [C01 记录](../acceptance/c01.md)）。
- **脱敏**：拒读 `.env`、凭据目录、私钥等敏感路径；发送前对常见密钥赋值、URL 凭据和 PEM 块做规则脱敏并保留原摘要和行号。

## 工作区目录、读取与搜索

这组工具都要传 `workspace_id`，只读当前 Run 所属且已检出的工作区（不接宿主路径或任意 commit）：

|工具|参数与返回|
|---|---|
|`workspace.list_directory`|`path`（默认根）、`offset`（0）、`max_entries`（上限 64）；列直接子项、总数、摘要/大小和分页标记|
|`workspace.read_file`|必填相对 `path`；`start_line`/`start_column`（1）、`max_lines`（默认 120、上限 160）；单文件 ≤ 64KiB，单次返回 ≤ 8192 字符 UTF-8 文本、摘要、总行数和续读位置|
|`workspace.search`|`query`（1～256 字符区分大小写单行字面量）、可选 `path`、`offset`、`max_results`（上限 32）；返回首个命中位置、摘要和 ≤ 240 字符片段|

返回结果带工作区 `binding` 和 `manifest_digest`（仅计文件）；续读传 `expected_manifest_digest`，文件变了报 `workspace_manifest_mismatch`。目录和搜索 JSON 上限约 32KiB；敏感路径自动跳过，内容先脱敏，超过 64KiB 或非文本文件跳过并计数。

## 文件创建、精确补丁与差异

新建、补丁和删除都要传 `workspace_id`、相对 `path` 以及本轮读到的 `expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest`：

|工具|参数与行为|
|---|---|
|`workspace.create_file`|`content_utf8`（≤ 64KiB，允许空文件），`mode` 为 `100644` 或 `100755`；目标不能已存在且父目录须存在|
|`workspace.apply_patch`|需 `expected_file_digest`；单处 `old_text`/`new_text` 或最多 16 处顺序原子替换 `edits`，每处旧文本须唯一匹配且 ≤ 64KiB，任一处失败整批拒|
|`workspace.delete_file`|需 `expected_file_digest`，走 `MutateWorkspaceFileRequest(action="delete")` 同事务入队删除|
|`workspace.repo_map`|按路径分页提取 Python AST（类/方法/函数签名）和 TS/JS 导出符号及文件摘要|
|`workspace.diff`|传 `workspace_id`、相对 `path` 和可选 `expected_manifest_digest`，看相对基线的真实 diff（脱敏后 ≤ 8KiB）|

每次写先在事务外核对版本/摘要并暂存内容，再在短事务里复查 Run 和写入权并入队 DBOS；返回 `accepted` 后用 `query_operation`/`await_operation` 追结果，同 Run/tool-call 相同参数重发返回原响应。禁止改敏感路径、`.gitmodules`/`.lfsconfig` 或写含明显密钥的正文。

## 依赖准备、开发环境与实时日志

当前仅支持内置 `notes-backend-dev-r1`（固定 Python/uv、离线 wheel、原锁和合成 PostgreSQL 数据），不接自定义命令或镜像：

|工具|参数与行为|
|---|---|
|`workspace.prepare_environment`|`workspace_id`、`expected_workspace_revision`、`expected_write_generation`；准备依赖、迁移、起服务并探活，返回 `accepted`|
|`workspace.control_environment`|同上加 `environment_id`、`action=suspend/resume/dispose`、`expected_environment_revision`、`expected_data_revision`、`expected_data_generation`（Agent 不可调 `reset_data`）|
|`workspace.environment_status`|`workspace_id`；查最近环境、binding、修订、pending 操作和带时间戳的观测|
|`workspace.environment_logs`|`workspace_id`、`environment_id`、`service=backend/postgres`、`max_lines`（默认 80、上限 160）；抓运行中容器约 1 秒实时日志（≤ 8192 字节，Docker 日志驱动为 `none`，只读实时不回看启动前日志，内存中脱敏）|

## 候选构建与结果查询

|工具|参数|作用|
|---|---|---|
|`workspace.submit_candidate`|`workspace_id`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest`|冻结工作区并提交候选版本，返回 `accepted`|
|`build.request`|`workspace_id`、`candidate_id`|对当前工作项已登记候选发起 `BuildRun`|
|`build.result`|`operation_id`；可选 `log_role=backend/frontend`、`log_offset=0`、`max_bytes=8192`（4～8192）|查 `BuildView` 和分页日志（每条命令末尾 ≤ 64KiB，按 `next_offset` 翻页）|

先提交候选，用 `await_operation` 取得 `candidate_id`，再发起构建。默认便签项目可修改[清单](../../packages/contracts/p1/reference_build_scope.py)中的 11 份既有文件，另可新增 `backend/migrations/versions/0003_notes_title.py`。新增脚本必须声明 `revision = "0003_notes_title"`、`down_revision = "0002_add_updated_at_index"`。构建会核对原两份脚本和 `env.py` 的内容。错误的迁移声明会返回 `build_migration_chain_unsupported`。

没有新增脚本时继续使用原来的 0002。追加脚本后，开发环境、候选预览和正式验收按 0003 准备数据库并核对实际版本。要改写尚未发布的同名脚本，先销毁旧开发环境，再准备新库。重置便签数据不会重跑已经执行的迁移。

变体 `fixed-notes-python-offline-r3` 在独立 `runtime-check` 阶段导入候选应用，最终镜像从未跑过候选代码的层继承。`build` 是业务状态，`diagnostics` 是底层即时记录，两者可能有时差。正式验收环境登记仍走 `FixedCandidateApplication.fix`。

## 项目自测与静态检查

`workspace.check` 接收工作区/环境 ID、三版本参数和单个 `check` 名：

|检查项|内容|
|---|---|
|`backend.syntax`|在 notes 后端容器内编译检查 `backend/app`、`backend/migrations` 的 Python 源码（不执行、不写 pyc；上限 256 文件 / 单文件 256KiB / 合计 2MiB / 5 秒），失败返回最多 8 条位置与脱敏报错|
|`backend.http`|内置只读 GET 探针查 `/health`、`/ready`、`/api/notes`（同步读 `/devmarker` 但不计入通过条件）|

改代码后先 `resume` 刷新绑定再跑检查（事务外直接返回，Docker 请求限时 8 秒）。返回 `passed`/`failed`/`unknown`、`exit_code`、时间戳和 `evidence_digest`，只作开发自测，不生成正式验收报告。

### 声明式沙箱工具、Compose 预检与联网查阅（`named-r5`）

项目可用根目录 `cloudhelm.project.json` 覆盖默认 `REFERENCE_NOTES_DESCRIPTOR`，联动构建可变路径和 `release_recipe.compile_release_runtime`。在禁宿主 shell、禁直连控制面/秘密、开发自测与正式验收分离的前提下开放：

|工具|能力与限制|
|---|---|
|`workspace_run_test` / `workspace_run_lint`|按 `ProjectDescriptor` 在隔离 `ready` 开发容器里直传 argv 跑测试（`pytest`/`unittest`/`vitest`/`npm_test`；默认内置 `backend.unittest` 和 `backend.pytest`，`pytest` 自动加 `-p no:cacheprovider -o cache_dir=/tmp/.pytest_cache`）和静态检查（`python_syntax`/`ruff`/`mypy`/`tsc`/`eslint`）；禁 shell 元字符和越界，缺工具返回 `diagnostic_hint`|
|`workspace_http_probe`|只向本环境内部服务发调试 HTTP 请求（禁外网、禁注 `Host`/`Authorization`/`Cookie`，响应 ≤ 8KiB 且脱敏）|
|`sandbox_exec`|在隔离 `ready` 容器内（断网、非 root `1000:1000`、只读根、无 Docker socket/秘密、cgroup 硬限、≤ 30 秒）按白名单 argv 跑诊断命令；拦 `sh`/`bash`/`curl`/`docker`/`sudo`、路径穿越、秘密路径和联网装包，前后核对 `manifest_digest` 未变，结果标 `developer_self_check_only`|
|`compose_validate`|只读预检 Compose（r2 安全子集、五类类型化参数和 `${VAR}`），返回字段路径和修改建议|
|`workspace_dependency_plan`|只读检查依赖清单与锁文件摘要，引导走离线缓存刷新流程|
|`web_search` / `web_fetch`|仅在项目设置开启联网且任务策略带 `web.read` 时提供。`web_search` 调用本机 SearXNG JSON 接口（默认 `CLOUDHELM_SEARXNG_ENABLED=1` 时启用，`127.0.0.1:18080`）；`web_fetch` 经 `url_safety.py` 拦截回环、私网、云元数据、302 跳内网与 DNS 重绑定后提取纯文本/HTML 正文。每轮 Run 默认限 10 次搜索、15 次抓取，结果带 `untrusted_web_content` 来源标记，开发和构建容器始终保持断网|

## 开发执行循环

复用 PydanticAI `Agent.run` 和 Gateway，新建开发 Session 用 `instruction_revision=agent-r2`。

- **防死循环**：`RunPolicy.max_no_progress_calls` 默认 2（范围 2～16），同一工具、参数和反馈连续重复两次（含首次共 3 次）即停。`workspace.check` 判重忽略时间戳和 `evidence_digest`；`query_operation` 忽略轮询刷新的 `observed_at`。
- **结构化交接（`DevelopmentHandoff`）**：含 `reason`、`summary`、`next_action`（`candidate_ready` 必填 `candidate_operation_id`）：

|原因|处理与后续状态|
|---|---|
|`candidate_ready`|回查候选操作、binding 和当前 InputSet 后写入交接，返回 `submitted`（不含验证、审查或 Task 完成结论）|
|`human_decision_required`|保存具体问题和影响，Session 置 `paused`，等用户决定后手动开新 Run|
|`no_progress` / `agent_no_progress`|记重复次数和最近反馈，Session 置 `paused`，排查后手动继续|
|`continue_required` 或达输出上限|按项目的 `max_auto_continue_rounds` 继续，默认 8 轮，可设 0～32。设为 0 或达到上限后等用户决定。手动继续后重新计数，等待外部结果后继续不占轮数|
|预算、权限、超时或未知失败|记原因、请求 ID、费用和已捕获历史，Session 置 `paused`（不可恢复标 `failed`）；超时不代表底层操作已停|

- **历史压缩**：SDK 历史和数据库上限 256KiB（Run 结果 16KiB），`modules/agent_runtime/compaction.py` 在落库超 196KiB 软阈值时把早先轮次折叠为确定性摘要（标记 `cloudhelm_history_compaction_v1`，保留文件路径、关键 ID 和工具计数，不额外调模型）并递增 `epoch_id`（`:e1`/`:e2`）。

## 请求结果与费用核对

- **逐笔记账**：每次 HTTP 请求前分 `request_record_id`，读完响应立刻调 `RuntimeBilling.record` 记厂商请求/响应 ID、实际模型、档位和 usage；落账失败直接阻断当前调用。
- **计价**：用 `Decimal` 和 Run 绑定的配置修订。官方预设用 [Standard r2](../../packages/contracts/p0/official-model-prices-r2.json)（`default` 映射到 `standard`）和 [Ultrafast r3](../../packages/contracts/p0/official-model-prices-r3.json)（`gpt-6.2-sol` 的 `ultrafast` 为 3×）。缺字段或未定价档位留 `null`；外部账单须带金额、币种和证据。厂商返回多个 `x-request-id` 时按顺序取第一个逗号分隔值。
- **超限与迟到核对**：超预算仍落库本次费用并停发后续请求。迟到账单走 `RuntimeBilling.reconcile(...)` 核对权限和版本；任务取消后仍可补记费用，但不会恢复开发。

## 长耗时工具与异步等待

`task_read({})` 返回当前工作项的 `workspace_id`。操作工具如下：

|动作|参数|行为|
|---|---|---|
|`submit_operation`|`{"workspace_id":"..."}`|同事务建/复用 `Operation` 并入队，返回 `operation_id`、摘要、`accepted` 和查询/等待引用（按 Run + `tool_call_id` 去重）|
|`query_operation`|`{"operation_id":"..."}`|查当前状态和 UTC 观测时间，没终态返回 `unknown`|
|`await_operation`|`{"operation_id":"..."}`|已有终态直接返回；否则结束当前 Run，原子存历史和绑定 `tool_call_id` 的 `WaitCondition`|

提交和等待各自单独成批（短查询每批最多 8 条）。操作终态落库和等待唤醒共用事务（结果早到时登记等待的事务会直接查到）。条件满足、权限有效且 Session 空闲时，按等待 ID 建唯一新 Run 并同事务入队，把工具结果按原 `tool_call_id` 接回已保存的 SDK 历史，不发轮询请求；`unknown` 保持等待，暂停/取消/完成/输入失效时不唤醒。

## 崩溃恢复与结果存储

- **精简工作流载荷**：DBOS workflow/step 只传 `run_id`，返回状态、历史引用和最多 12 笔请求 ID；完整历史存业务表，模型凭据只留在当次请求内存，失败不把原始异常或半截输出塞给 DBOS。
- **恢复策略**：崩溃后沿原 Run/workflow 恢复。已提交结果的直接返回；已有请求记录但缺检查点和历史时，先对账并停止自动重发。单轮 Run 成功只说明本轮进展存好了，不会自动完成 Task。
