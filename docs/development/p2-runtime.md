# Agent 运行时

对应源码位于 `modules/agent_runtime/` 和 `modules/tool_gateway/`。当前软件版本见 [pyproject.toml](../../pyproject.toml)，开发环境按 [Hub 开发说明](p1-hub.md) 初始化新库。

当前运行时支持单轮开发、只读审查、独立验证和返工交接。开发、审查和验证分别使用 `named-r3`、`named-review-r1` 和 `named-verify-r1` 工具协议。相关专题文档与记录：

- 早期端到端工程闭环记录（示例便签项目）：[A11 记录](../acceptance/p2/p2-1-a11.md)
- 早期单 Agent 费用与耗时基线（可用脱敏字段复算费用小计与覆盖率，非 P3.4 正式对照）：[P2.5-02 早期基线](../acceptance/p2/p2-5-02.md)
- 独立验证、只读审查与返工流程：[正式验收说明](p2-verification.md)、[审查说明](p2-review.md)、[返工说明](p2-rework.md)
- 工作区写入权与人工接管：[写入权说明](p2-handoffs.md)。人工接管期间暂停本工作项推进；交还后须先确认输入，后续 Run 会收到人工修改及差异引用，旧 Run 不恢复写入资格。

## 启动与上下文

模型端点、协议、密钥、模型列表、推理强度、服务档位与单价统一通过版本化数据库配置管理（`p2-model-config-r2`）：

- **作用域与默认优先级**：经 `GET/POST /api/model-configs`（全局，需至少拥有一个项目的 owner 身份）和 `GET/POST /api/projects/{project_id}/model-configs`（项目级，需 `project.manage`）维护。未显式指定配置时，默认解析顺序为：**项目级显式默认 > 项目级最新已启用 > 全局显式默认 > 全局最新已启用**。无可用配置时返回 `agent_model_configuration_not_configured`；严禁跨项目选用其他项目的私有配置。
- **双协议与自定义 URL**：同时支持 `openai_responses`（`/responses`）与 `openai_chat_completions`（`/chat/completions`，兼容 DeepSeek、百炼、智谱、OneAPI/NewAPI、OpenRouter、Ollama/vLLM 等）。支持 `https://` 与本机/局域网 `http://` 自定义 Base URL（拒绝内嵌凭据、query 与 fragment）以及可选的非敏感附加请求头。
- **密钥加密与隔离**：API Key 通过 `POST /api/(projects/{project_id}/)model-configs/secrets` 录入或轮换，由服务端主密钥文件 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 使用 AEAD（`hkdf-hmac-sha256-ctr-v1`）绑定 `(scope_kind, project_id, config_id, secret_version_id)` 加密入库，不进入 `commands` 摘要、DBOS 参数、运行历史或桌面端 `commands.sqlite3`。`cloudhelm_api` 对密文列无 `SELECT` 权限，仅 `cloudhelm_worker` 在发起请求前即时解密；本地免密推理服务可选 `auth_mode="none"`。
- **多模型与定价/币种**：每个配置最多定义 64 个模型，含上下文窗口、最大输出上限（最高 1,000,000）、响应模型名匹配策略（`exact`/`prefix`/`any`）、单模型默认 `default_reasoning_effort` 与 `default_service_tier`，以及定价口径（`custom` 每百万 Token 单价、`official_snapshot` 官方 r2/r3 预设、`free` 0 费率、`unpriced` 未定价）和可选 `service_tier_multipliers`（唯一档位倍率表：留空按 1× 计费；填写后仅表内档位参与预扣缩放与自动计费；官方预设 `gpt-6-luna` 内置 `standard=1`，`gpt-6.2-sol` 内置 `standard=1`、`ultrafast=3`）。全链路支持 `USD` 与 `CNY` 预算（需与定价币种一致，`free`/`unpriced` 兼容双币种），可配 `missing_cache_policy="flat_input_rate"` 适配不返回缓存写入字段的端点。
- **推理强度与服务档位**：支持 7 档 `reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）及标准/自定义 `service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 或合规自定义标识，`ultrafast` 通常仅 OpenAI Responses API 支持）。新建开发/审查/验证 Session 时，按 **显式启动参数 > 单模型默认 > Provider 配置默认** 解析并锁定到 `RunPolicy`。同一 Session 续接不可修改推理强度或服务档位（需新建 Session），等待自动续接沿用原策略。`TaskAgentPolicySummary` 展示策略配置，`TaskAgentRequestSummary` 回显每笔请求实测的 `service_tier`。
- **不可变修订**：每次修改生成新修订号，无需重启 API 或 worker。既有 Session 与历史请求继续绑定原 `(model_config_id, model_config_revision, model_name)` 与 `price_revision`；切换模型、推理强度或服务档位需新建 Session。

内部启动入口为 `AgentRuntimeApplication.start(source_command_id, RuntimeStartRequest)`：

- 来源必须是已受理的持久命令，能还原真实调用者且当前仍具备该 Task 命令权限。
- 新 Session 的 `RunPolicy` 锁定 `(model_config_id, model_config_revision, model_name, reasoning_effort, service_tier)` 及可选 `secret_version_ref`（仅版本引用，不含明文或摘要）。
- `RuntimeStartRequest` 携带 `RuntimeInput`、`ContextPackage` 与 `RunPolicy`。Context 仅包含当前 InputSet、工作项修订、需求/验收/源码引用、选定文件摘要与行范围、工具列表以及权限/预算快照，引用摘要须与实际内容一致。
- 初次历史引用以 Session ID 为 `object_id`、`revision` 为 `0`、内容摘要为 UTF-8 `[]` 的 SHA-256；后续续接使用返回的完整历史引用和新 Session 版本。
- 启动在单个短事务内写入 Session、Run、WorkflowBinding 并经 `enqueue_in_transaction` 入队；同 Run 同正文幂等返回原 ID，异正文拒绝。同一 Session 同时最多一个 `queued`/`running` Run。当前 worker 的 `models` 队列并发为 1，并保留原控制队列。

### Task 页面与 HTTP 入口

在 Task 页面启动 Task 后，选择工作项、模型配置与模型（缺省按项目级优先于全局的生效默认解析），填写单次请求预留上限、Run 时长与输出限制，即可点击“启动 Agent Run”。开发推进需具备 `task.command` 和工作区写入权限；项目 owner 默认不含 `workspace.write`，须在项目管理中显式授予。各工具调用时仍独立校验 `workspace.write`、`candidate.submit`、`operation.query` 等当前权限。

|接口|说明|
|---|---|
|`POST /api/tasks/{task_id}/agent-runs`|需 `Idempotency-Key`、Task 三版本、`work_item_id`；新 Session 必填 `per_request_cost_upper_bound`，可选 `model_config_id`、`model_name`、`reasoning_effort`、`service_tier` 及 `human_message`（人类补充说明，≤ 4096 字，作为数据进入上下文）。整轮时限默认 60 秒，输出上限默认 4096（受所选模型上限约束，最高 1,000,000）。服务端自行装配 InputSet、需求/验收/源码、角色工具和预算快照，不接受客户端自报权限、上下文或结论|
|`POST /api/tasks/{task_id}/agent-runs/{run_id}/cancel`|校验 Task 三版本与 `task.command`，仅取消单条 `queued`/`running` Run，不影响整个 Task。`queued` 立即转 `interrupted`（HTTP 200）并尝试取消 DBOS workflow；`running` 写入取消标记返回 `cancel_requested`（HTTP 202），保持活动锁直至 Worker 停止并提交已完成历史和请求记录后再转 `interrupted` 并暂停 Session。已受理的异步物理操作仍须按原 Operation 核对|
|`POST /api/tasks/{task_id}/review-runs` / `verification-runs`|启动或续接只读审查（`named-review-r1`，5 工具，需 `task.command` + `resource.read` + `operation.query`）或独立验证（`named-verify-r1`，6 工具，另需 `fact.archive`，支持可选 `setup` 阶段）Agent Session，绑定候选版本及可选报告/轮次，同样支持 `reasoning_effort` 与 `service_tier`|
|`GET /api/tasks/{task_id}/rework` 及 `POST .../rework/{receive,resolve}`|查询返工队列视图（`open`/`needs_review`/`resolved`），按权限接收问题或凭新候选验证证据关闭返工条目|
|`GET/POST /api/model-configs`、`.../secrets`、`.../test`（含项目级路径）|管理模型配置、默认指针、加密密钥与只读在线探测。`/test` 支持 `GET /models`（响应 ≤ 1 MiB）和流式推理探测（`stream=true` 透传 `reasoning_effort`/`service_tier`/`temperature`/`store`，识别 SSE 错误与 `observed_service_tier`）；永久拒绝云元数据/链路本地/保留地址，项目级默认禁止本机/内网地址（除非设 `CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1`），不跟随重定向、不记命令日志或明文密钥|
|`GET /api/tasks/{task_id}/agent-summary`|需 `resource.read`、`operation.query`。返回 Task 版本、工作项与能力（优先读已检出工作区的 `cloudhelm.project.json`，缺省回退示例项目描述符）、Session 版本、近期 Run（含 `handoff_summary`）、未收尾等待与费用汇总；不读 SDK 历史|
|`GET /api/tasks/{task_id}/agent-runs/{run_id}`|同上权限，先核对 Run 所属 Task。返回终止原因、结构化 `handoff`（摘要、下一步、关联候选/报告、审查发现与未覆盖项）、工具时间线、请求账本摘要、等待及 Operation/证据引用|
|`GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=0`|同上权限，按 `p2-agent-stream-r1` 建立最长 25 秒的 SSE 流，推送脱敏后的实时展示增量（最多 512 帧，含请求启动、思考摘要、输出文本、工具状态与结束信号）。轮询间隔 250ms 且不跨等待占用数据库连接，仅作实时观察，不驱动业务状态|
|`GET /api/tasks/{task_id}/agent-diff/{work_item_id}`|查看指定工作项工作区相对检出基线的当前差异；读取前后复核权限与 binding。仅作开发观察，不作为候选或验收证据|

**启动、续接与中断恢复规则**：

- **初次启动**：自动复用工作区创建服务为当前工作项绑定工作区（不新建工作项）；处于 `pending` 或仅因 `capability_not_enabled` 阻塞的初始项随之进入 `running`。命令回执、工作项/工作区、Session/Run、WorkflowBinding 与 DBOS 入队在同一事务内提交。HTTP `202` 仅表示已受理；API 进程不读模型密钥，也不启动执行器。
- **按原策略继续**：提交原 `session_id` 与 `expected_session_version`，沿已提交历史创建新 Run，不能同时修改策略。存在活动 Run、未完成的异步等待、工作项归属变更、版本冲突或 Task 关闭时服务端拒绝；长耗时工具按原等待自动续接，新 Session 也不能越过同工作项在途的 Run 或等待。
- **前置规格检查**：[B00 工作项规格](../implementation/b00-work-item-run.md)随新开发 Run 登记。启动与等待续接均核对工作项、前置证据、当前权限及至少一次请求的费用余量。缺少已声明产物、有效证明或就绪环境时不创建 Run；预览仅在工作项明确要求时阻塞启动，人测策略按完成条件处理。
- **中断工具核对**：若上次 Run 因中断、超时或人工取消留下未配对的工具调用，手动继续原 Session 时服务端会按原调用核对结果：
  - `build.request` 及所有写命令工具：按原 Run/tool-call 幂等前缀回查，已受理返回原回执，未受理返回 `ToolFailed`。
  - `verification.run_phase` / `verification.finalize`：按原事件与幂等记录核对，已启动未结束保持 `verification_phase_outcome_unknown`，不自动重跑。
  - 只读/检查工具及未登记的 `await_operation`：返回安全中断失败，由模型按需重试。
  - 新 Run 同时接收本轮上下文、交还差异与可选 `human_message`，不隐式重放旧写操作。
- **返工联动**：验证或审查 Run 交接时，同事务保存问题并通知原开发会话；阻塞问题使原工作项回到 `ready` 并推进修订。继续开发时 Context 中的 `rework` 自动带入未关闭或需复核的问题、原候选/证据、受影响检查及复发引用；修复后的重新验证仍由独立验证/复查完成。

**查询限额、费用汇总与工具记录**：

- **返回上限与费用口径**：
  - 摘要接口最多返回 32 个工作项、8 个 Session、每 Session 8 个近期 Run、8 个未续接等待，超出标记 `truncated`。
  - `fees.scope` 为 `listed_runs`，仅汇总本次列出 Run 的最新请求记录，分别返回 `known_calculated_cost`（已知计算费用）、`known_billed_cost`（同币种已核对账单）、`unknown_reserved_cost`（未知请求预扣小计及笔数）以及与预算检查同口径的 `effective_budget_cost`；无对应数据时为 `null`。
  - 单轮明细最多返回 16 条工具事件、最近 12 条请求和 8 条等待（累计请求数按整轮统计）。金额用十进制字符串传输，未知为 `null`，账单币种单独返回。工具事件只含限长摘要与原调用归属，不含原始参数、结果正文、prompt 或 SDK 历史（性能核对见 [C02 定向记录](../acceptance/c02.md)）。
- **Desktop 对接与差异脱敏**：Desktop 与同版本 Hub 配对，先查摘要，展开具体 Run 时再拉取单轮明细并订阅 SSE；状态按钮手动刷新，项目快照变化同步刷新，无后台轮询器。工作区差异上限为 16 文件、单文件 8KiB、合计 32KiB，跳过敏感路径，命中秘密规则的补丁整体显示 `[REDACTED]`（基于规则匹配，不保证覆盖未知秘密格式）。
- **记名工具记录**：Run 保存 `tool_protocol_revision`。单轮明细从 SDK 历史提取调用、返回和重试记录，注明业务动作名、`tool_call_id` 与 `call_run_id`，重试只显示原因码。模型用 `workspace_read_file` 这样的记名工具名直接调用；下文带点的名称（如 `workspace.read_file`）是 Gateway 动作名，两者的对应关系见[工具定义](../../packages/contracts/p2/tool_protocol.py)。
- **API 进程权限**：API 读取工作区差异时须与 worker 共用 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 与平台存储，经 `EngineeringRegistry.admit(0)` 和文件服务访问，不读任意宿主路径也不启动执行器。API 可写入 Session/Run 并更新 Session 状态，模型请求、历史和结果仅由 worker 写入。

## 运行能力与权限预算检查

|能力项|当前实现|
|---|---|
|模型与协议|版本化全局/项目级自定义配置（项目级优先）；PydanticAI 2.55.0，支持 `openai_responses` 与 `openai_chat_completions`、7 档 `reasoning_effort`、标准/自定义 `service_tier` 与 `temperature`。内置官方 Standard r2 和 Ultrafast r3 价格预设，支持自定义模型、在线探测、USD/CNY 定价及档位倍率|
|工具体系|开发 `named-r3`（27 个工具）：Task 与操作查询、工作区读写、环境管理与日志、沙箱自测、Compose 预检、候选提交与构建。审查 `named-review-r1`（5 个工具）：Task、候选差异与证据的只读查询。验证 `named-verify-r1`（6 个工具）：Task 与候选只读查询、执行已准备阶段和查询或生成报告。三种协议均开启 `parallel_tool_calls=True`，Gateway 将只读批次限制为 8 条；写入、提交、等待和验收执行等非只读工具须单独调用|
|单轮限制|开发 Run 默认 60 秒，受预算、输出 token 上限和防死循环限制约束；HTTP 请求体上限 1 MiB。请求逐笔落账，不限制单轮请求次数|
|重试与修复|SDK 500/连接重试与工具参数修复均走同一出站传输层，按实际 HTTP 尝试逐笔登记|
|流式与安全隔离|上游模型调用与推理探测均强制 `stream=true`（Chat Completions 启用 `stream_options.include_usage=true`），中断产生的 `interrupted` 半截响应不入历史；Worker 将脱敏合并后的展示增量写入 `agent_run_stream_chunks`（上限 512 帧）供 API SSE 推送。不开放托管工具、宿主 shell、数据库直连或外部 MCP；`sandbox_exec` 仅限隔离开发容器内以 argv 白名单执行，与正式验收严格分离；拒绝非流式、后台模式或带缓存期限选项的请求|
|缓存与计费|严格按供应商实测 usage 计费；缺项保持 `unknown`；计算费用与有证据的外部账单分别记录|

每次发起 HTTP 模型请求前，运行时都会重新检查 worker 状态、调用者权限、Task 资格、控制/输入修订、Session/Run 状态、截止时间与预算余额，并先落库唯一请求 ID、正文摘要和保守预扣。每次工具调用也独立校验权限和工具白名单，不复用历史成功结论。

**保守预扣规则**：

- `free` 模型预扣下限为 `0`。
- `custom` / `official_snapshot` 模型按 `(最高输入费率 × (请求字节数 + 8192) + 输出费率 × 输出上限) × 生效档位倍率` 预扣，不提前抵扣未知缓存收益：
  - `service_tier_multipliers` 为空时统一按 1× 计费；非空时按表内倍率缩放。
  - 显式 `auto` 取表内最高倍率保守估算；未收录档位按未定价处理，全额占用单次预留上限且计算费用保持 `unknown`。
- 若单次预留上限低于预扣额，请求立即以 `model_reservation_bound_insufficient` 停止。同一 Session 的预留上限、模型配置、推理强度和服务档位不可更改。
- `unpriced` 模型没有价格下限，计算费用保持 `null`，每笔未核对请求持续占满整笔预留。Task 与本 Run 预算均须充足（支持 `USD`/`CNY`，需与定价币种一致）；兼容端点的实际账单须凭独立账单证据核对。

## 工程上下文加载

worker 通过平台存储和 `GitObjectStore` 从精确 commit 加载上下文；加载器未配置、来源不可读或权限失效时在请求模型前直接停止。

|内容|来源与绑定规则|
|---|---|
|需求与验收|读取当前项目登记的需求 statement、必需 check IDs 和 method 正文；需求、验收、源码均须属于当前 InputSet|
|规范、源码与契约|`ContextPackage.source_reads` 指定 path、完整文件 SHA-256、purpose、start_line 与 max_lines；限当前 `source_ref` 的精确 commit，自动加载根目录及所选路径祖先的 `AGENTS.md`|
|决定、未决项与证据|按引用解析登记元数据；源码文件型引用用 `authority=source-files`、`object_id`=相对路径、`revision`=baseline_commit 及文件摘要，并须有对应 purpose 的 `source_reads`；保留完整引用，不调模型总结|
|人工交还|读取原交还变更清单，从原 baseline/returned 冻结快照生成真实文本 diff，不重新扫描可变工作区|
|运行策略|`RunPolicy.role` 为 `developer`、`reviewer` 或 `verifier`，使用 `instruction_revision=agent-r2`；共同协议与角色指令通过 SDK instructions 下发，项目内容只作为数据|

例如源码片段声明：`{"path":"src/main.py","digest":"sha256:<完整文件摘要>","purpose":"source","start_line":1,"max_lines":120}`。

- **容量限制**：默认不加载整仓。每个 Context 最多 8 个显式片段、每片 ≤ 160 行、单文件 ≤ 64KiB、源码返回合计 ≤ 32KiB、路径索引 ≤ 64 条；返回真实摘要、总行数、截断标记及 `next_start_line` 供续读。当前不支持非空 `source_prefix`（子树视图无法读取前缀外继承的 `AGENTS.md`）。人工修改最多加载 32 项可见变更和前 8 项差异（差异合计 ≤ 8KiB）。最终 JSON prompt 上限 64KiB，超限直接拒绝，不会静默丢弃需求、证据或未决项。DBOS 参数仅传 `run_id`，筛选后正文只进入内存请求与 256KiB 上限的业务 SDK 历史表。
- **事务外装配与二次复核**：先在短事务内锁定 Run 的工作项、权限/控制/输入修订、历史引用和读取规格，释放锁后再按摘要校验 SDK 历史、读取 Git 对象和交还差异、核验验收资产并装配 prompt（验证/审查使用候选提交，发送前复核）。首个模型请求发送前再次核对工作项修订与工作区绑定，此前撤权会直接停止且不产生请求记录或费用预扣；运行中每次模型出站和工具调用均重新校验权限、版本与预算（见 [C01 定向记录](../acceptance/c01.md)）。
- **权限隔离与脱敏**：非开发角色不能获得 `submit_operation` 或可变工作区工具；同一 Session 不能切换模型、角色或工具包。拒绝读取 `.env`、凭据目录、私钥等敏感路径；发送前对常见敏感赋值、URL 凭据与 PEM 私钥块做规则式脱敏并保留原摘要和行号（规则匹配不保证覆盖未知秘密格式）。上下文核对见 [A03 记录](../acceptance/p2/p2-1-a03.md)。

## 工作区目录、读取与搜索

这组开发工具均需传入 `workspace_id`，仅限读取当前 Run 所属且已检出的工作区。Gateway 校验当前 Run 与 `resource.read` 后获取 `WorkspaceReadSpec`，由 worker 在读锁下访问平台存储，不接受宿主路径、外部仓库或任意 commit。

|工具|参数与返回|
|---|---|
|`workspace.list_directory`|`path` 默认根目录、`offset` 默认 0、`max_entries` 默认/上限 64；列出直接子目录和文件，返回总数、路径、文件摘要/大小、`truncated/next_offset`|
|`workspace.read_file`|必填相对 `path`；`start_line/start_column` 默认 1、`max_lines` 默认 120/上限 160；单文件上限 64KiB，单次返回最多 8192 字符的安全 UTF-8 文本、文件摘要、总行数、截断标记及 `next_start_line/next_start_column`（支持长行续读）|
|`workspace.search`|`query` 为 1～256 字符、区分大小写的单行字面量；`path` 默认根目录，可限目录或文件；`offset` 默认 0、`max_results` 默认/上限 32；命中行返回首个位置、文件摘要及 ≤ 240 字符片段，按 UTF-8 路径和行号分页|

- 返回结果均附带工作区 `binding`（修订、写入版本号 generation、基线）和当前文件 `manifest_digest`（仅覆盖文件，空目录增删不影响摘要）。续读时传上页摘要作为 `expected_manifest_digest`，文件视图有变即返回 `workspace_manifest_mismatch`，须重新定位。
- 目录与搜索 JSON 响应上限约 32KiB，超限标截断并返回下一页 offset。
- 敏感路径自动过滤，返回和搜索内容均先经脱敏处理（保留原文件摘要）。搜索跳过超过 64KiB 或非文本文件并计数，`skipped_counts_complete=true` 表示已扫完所选范围。读/搜仅作开发观察，详见 [A04 记录](../acceptance/p2/p2-1-a04.md)。

## 文件创建、精确补丁与差异

创建、补丁和删除均需传入 `workspace_id`、相对 `path`，以及来自本轮读取结果的 `expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest`，拒绝宿主路径或任意命令。

|工具|输入与行为|
|---|---|
|`workspace.create_file`|`content_utf8`（≤ 64KiB UTF-8，允许空文件），`mode` 为 `100644`（默认）或 `100755`。目标须不存在且父目录已存在，不隐式建目录|
|`workspace.apply_patch`|需 `expected_file_digest`；支持单处 `old_text`/`new_text` 或最多 16 处顺序原子替换 `edits`，每处旧文本须恰好匹配一次并保留原 `mode`。旧/新文本及结果均限 64KiB，任一处零匹配、多匹配、无变化或非 UTF-8 整批拒绝|
|`workspace.delete_file`|需 `expected_file_digest`；核对当前文件精确摘要后走 `MutateWorkspaceFileRequest(action="delete")` 同事务入队删除，拒绝敏感路径或错摘要|
|`workspace.repo_map`|按路径分页提取 Python AST（类/方法/函数签名）与 TS/JS 导出符号轮廓及文件摘要，自动跳过敏感路径和超限文件|
|`workspace.diff`|传入 `workspace_id`、相对 `path` 和可选 `expected_manifest_digest`，展示相对检出基线的真实 diff（返回 binding、前后元数据及 `binary/truncated/reason_code`，脱敏后 patch ≤ 8KiB）；仅作当前观察|

- **写入事务与并发保护**：每次校验当前 Run、工作项归属及 `workspace.write`；事务外在读锁下核对版本、generation、manifest 与旧文件并暂存内容；正式受理的短事务再次校验 Run 和写入权，同事务保存变更意图并入队 DBOS。人工接管期间、旧 Run、旧版本或旧 generation 均无法覆盖当前文件。
- **异步结果与幂等**：写工具返回 `accepted` 的 Operation 引用，需经 `query_operation`/`await_operation` 获取最终结果。同 Run/tool-call 相同规范参数重投返回原回执，异参拒绝。
- **内容安全**：禁止编辑敏感路径、`.gitmodules`/`.lfsconfig` 或含明显秘密的正文，也不允许用脱敏文本覆盖含秘密的原文件。文件内容不进入命令日志、错误正文或工作流参数。详见 [A05 记录](../acceptance/p2/p2-1-a05.md)。

## 依赖准备、开发环境与实时日志

这组开发工具限当前项目/Task/WorkItem 使用，当前仅支持内置的 `notes-backend-dev-r1`（固定 Python/uv、离线 wheel、原锁及合成 PostgreSQL 数据）。`prepare` 执行依赖准备、迁移、启动和就绪探针；`resume` 核对当前源码与锁文件后复用或重建依赖；不接受自定义命令、镜像或安装源。

|工具|输入与行为|
|---|---|
|`workspace.prepare_environment`|`workspace_id`、`expected_workspace_revision`、`expected_write_generation`；提交环境准备命令，返回 `accepted` 回执|
|`workspace.control_environment`|同上字段加 `environment_id`、`action=suspend/resume/dispose`、`expected_environment_revision`、`expected_data_revision`、`expected_data_generation`；按精确版本控制，Agent 不可调用 `reset_data`|
|`workspace.environment_status`|`workspace_id`；返回最近环境或 `null`，含 binding、环境/数据修订与版本号（generation）、pending 操作及最近带时间戳观测（历史 `ready` 不代表进程此刻仍存活）|
|`workspace.environment_logs`|`workspace_id`、`environment_id`、`service=backend/postgres`、`max_lines`（默认 80，上限 160）；采集运行中非 TTY 容器约 1 秒实时窗口，返回容器 ID、UTC 时间、最多 8192 UTF-8 字节及截断标记|

- **提交与等待**：准备和控制按 Run/tool-call + 规范参数摘要去重，异参或跨工具复用拒绝；长动作单条成批，受理后用 `query_operation`/`await_operation` 跟踪最终状态。
- **实时日志**：返回 `source=live`、`history_available=false`，无输出即返回空文本，不回读启动前日志。Docker 日志驱动为 `none`；原始捕获上限 64KiB/160 行，仅在内存中脱敏；关闭 socket 不会向容器写 stdin、发信号或停容器。读取后复核当前 Run 与操作主体权限（需写入和查询权限，撤权拒绝）。详见 [A06 记录](../acceptance/p2/p2-1-a06.md)。

## 候选构建与结果查询

|工具|参数|作用|
|---|---|---|
|`workspace.submit_candidate`|`workspace_id`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest`|冻结当前工作区并提交候选版本，返回原 Operation 的 `accepted` 回执|
|`build.request`|`workspace_id`、`candidate_id`|对当前工作项已登记的候选版本发起真实 BuildRun，返回构建 Operation 回执|
|`build.result`|`operation_id`；可选 `log_role=backend/frontend`、`log_offset=0`、`max_bytes=8192`（4～8192）|返回 `BuildView` 与限长日志/诊断信息|

- **操作顺序**：先提交候选，按需 `await_operation` 取得 `candidate_id`，再发起构建并等待同一 Operation。构建成功、失败及退出码以 `BuildView` 为准。
- **构建预检与可变范围**：仅接受当前工作项的候选版本；服务端根据候选实际字节计算示例便签项目的离线构建声明，模型不能传入命令、宿主路径或自定义配方。工作项面板“参照构建支持 · 已登记”展开后可查看[配方允许修改的既有文件](../../packages/contracts/p1/reference_build_scope.py)（后端 `backend/app/` 原 7 个 Python 文件、`backend/openapi.json` 及 `frontend/index.html`），`build.request` 工具说明中也会给出同一清单。前后端构建输入不可增删成员，锁文件、迁移和其余固定文件按原规则校验；若改动了前端锁文件，入队前即返回 `{"status":"rejected","code":"frontend_fixed_source_digest_mismatch"}`。
- **后端构建隔离**：后端 OCI 内容逐文件对照候选源码摘要；变体 `fixed-notes-python-offline-r3` 在独立 `runtime-check` 阶段导入候选应用，最终镜像从未执行候选代码的 `candidate-runtime` 层继承并只复制检查结果 JSON，避免导入副作用污染最终运行环境。
- **结果与日志查询**：`build.result` 校验当前工作项、原主体、`resource.read`、`operation.query` 及 journal intent，读取后复核当前 Run，不启动或重放构建。`build` 是业务记录，`diagnostics` 是读取瞬间的底层 journal，两者可能存在时差，不可用诊断文本覆盖业务状态。命令返回后保存脱敏后的 stdout/stderr（按序拼接，每条命令末尾 ≤ 64KiB），记录退出码、UTC 时间和截断标记，支持按 UTF-8 字节偏移 `next_offset` 分页读取；无日志时返回 `unavailable`。
- 此处仅完成构建快照与输入固化，正式验收环境与三类证据的登记仍由 `FixedCandidateApplication.fix` 处理。详见 [A07 记录](../acceptance/p2/p2-1-a07.md)（软件 `0.21.0`）。

## 项目自测与静态检查

`workspace.check` 接收 `workspace_id`、`environment_id`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest` 和单个 `check` 名，不接受自定义脚本或断言。

|检查项|实际执行内容|
|---|---|
|`backend.syntax`|在已登记的 notes 后端容器内编译检查 `backend/app`、`backend/migrations` 下的 Python 源码（不导入、不执行、不写 pyc）。上限 256 文件、单文件 256KiB、合计 2MiB，限时 5 秒；失败返回相对路径、行列号与脱敏错误信息，最多展示 8 项并保留总数|
|`backend.http`|调用内置只读 GET 探针校验 `/health`、`/ready`、`/api/notes` 的状态、结构和合成种子数据。`/devmarker` 同步读取但不计入通过条件；不含 CRUD、前端或任意测试框架|

- **执行流程**：先准备环境；修改代码后调用 `workspace.control_environment(action=resume)` 刷新绑定，再用新 binding 和 manifest 发起检查。检查在事务外执行，Docker 请求限时 8 秒，直接返回结果（不创建 Operation 或异步等待）。
- **返回内容**：包含 `status=passed/failed/unknown`、`exit_code`、UTC 起止时间、binding、源码摘要、检查方法修订/摘要、容器 ID 和 `evidence_digest`。检查前后均复核当前 Run、权限、版本和源码摘要，输入陈旧或被接管时无法返回通过。超时退出码为 `null`，不伪造成功或失败。
- `notes-developer-check-r2` 一并返回 `devmarker_status` 和 `devmarker_digest`，不改变 health/ready/notes 的判定；涉及该接口的需求须单独核对状态和正文摘要。
- 该工具仅提供开发自测反馈，不生成 `VerificationRun` 或正式验收报告；当前仅支持 `notes-backend-dev-r1`（见 [A08 记录](../acceptance/p2/p2-1-a08.md)）。

### 声明式沙箱工具与 Compose 预检（`named-r3`）

开发 Session 使用 `named-r3`（27 个记名工具，含 `workspace_status`）。工作区读/检工具均在数据库短事务外读盘，释放锁后复核 Run 与 binding。项目可通过根目录 `cloudhelm.project.json` 覆盖默认的 `REFERENCE_NOTES_DESCRIPTOR`，并联动构建可变路径校验与 `release_recipe.compile_release_runtime`。

在守住“无宿主 shell、无控制面/秘密直连、正式验收独立隔离”的前提下，开放以下工具：

|工具|能力与安全隔离|
|---|---|
|`workspace_run_test` / `workspace_run_lint`|按 `ProjectDescriptor` 声明的测试套件（`pytest`/`unittest`/`vitest`/`npm_test`；默认示例项目描述符内置 `backend.unittest` 与 `backend.pytest`，`pytest` 自动追加 `-p no:cacheprovider -o cache_dir=/tmp/.pytest_cache` 适配只读挂载）与静态检查（`python_syntax`/`ruff`/`mypy`/`tsc`/`eslint`）在隔离的 `ready` 开发容器内直传 argv 执行；禁止 shell 元字符与路径越界，缺工具/模块时返回 `diagnostic_hint`|
|`workspace_http_probe`|向 `ProjectDescriptor` 声明的本环境内部服务发起只限内网的 HTTP 调试请求（禁跨主机/外网、禁注入 `Host`/`Authorization`/`Cookie`，响应 ≤ 8KiB 且脱敏）|
|`sandbox_exec`|仅限隔离 `ready` 开发容器内（断网、非 root `1000:1000`、只读根、无 Docker socket/秘密挂载、cgroup 硬限、最长 30 秒）以白名单 argv 直传执行诊断/工程命令；拦截 `sh`/`bash`/`curl`/`docker`/`sudo`、路径穿越、秘密路径和 `pip`/`npm` 联网装包，前后核验 `manifest_digest` 未变并截断脱敏。结果均标记 `evidence_scope="developer_self_check_only"`|
|`compose_validate`|只读预检工作区 Compose 文件或草稿文本，支持 r2 安全子集（`depends_on`、`read_only`、`tmpfs`、资源硬限、非 root `user`、只读内联 `configs`、限额 `logging`、五类类型化参数与 `${VAR}` 校验），返回字段路径及修改建议|
|`workspace_dependency_plan`|只读检查项目声明的依赖清单与锁文件摘要，引导走离线缓存刷新流程更新依赖，避免在断网沙箱内盲跑包安装|

## 开发执行循环

开发循环直接复用 PydanticAI `Agent.run` 与 Gateway，无额外调度器或第二套状态机。新建开发 Session 使用 `instruction_revision=agent-r2`，按“读需求与调用关系 → 最小修改与 diff → 刷新环境 → 自测修复 → 冻结候选并构建”顺序推进。

- **防死循环限制**：`RunPolicy.max_no_progress_calls` 默认 2（范围 2～16），随 Run 锁定。同一工具、参数和已见反馈连续重复两次（含首次共三次）即在下次模型请求前停止：
  - `workspace.check` 判重排除起止时间及派生的 `evidence_digest`，保留源码、方法、退出码和失败细节变化。
  - `query_operation` 按原 Operation、业务状态、执行状态和已登记结果判重，忽略仅因轮询刷新的 `observed_at`；依赖操作完成时应使用 `await_operation`。
  - 防死循环限制按单 Run 计数，与时限、预算、输出上限以先触发者为准。
- **结构化交接（`DevelopmentHandoff`）**：含 `reason`、`summary`、`next_action`，仅 `candidate_ready` 必填 `candidate_operation_id`：

|原因|处理与后续状态|
|---|---|
|`candidate_ready`|回查原候选操作的调用者、工作项、回执、workspace binding 及同一 InputSet/控制/输入修订，将 snapshot 与输入引用写入交接；返回 `submitted` 及交接正文 delivery 引用（不含独立验证、审查或 Task 完成结论）|
|`human_decision_required`|保存具体问题、对象/版本、影响与下一步，Session 置 `paused`；需人类决策后按权限手动新建 Run，不支持自动唤醒|
|`no_progress` 或 `agent_no_progress`|保存重复次数、阈值及最近反馈摘要，Session 置 `paused`；排查阻塞后由有权者启动下一 Run|
|`continue_required` 或达输出上限|保存当前进展和原因，不自动入队续跑，也不自动扩额|
|预算、权限、超时或未知失败|记录具体原因、请求 ID、费用预扣和已捕获 SDK 历史，Session 置 `paused`（不可恢复错误标 `failed`）。超时不代表底层操作已停，须先按原操作 ID 核对|

- **延迟工具与历史压缩**：
  - 延迟工具提交 `waiting_condition`，由原 Operation 落库事务触发新 Run 并校验原 `tool_call_id`，不靠模型轮询。交接额外保存最近 4 条工具名、调用 ID 和结果摘要。
  - 超时、达输出上限或遇到未知错误时，归档已捕获的 SDK 新消息，不伪造完整响应或 tool return。
  - SDK 历史及数据库上限为 256KiB（Run 结果 16KiB），内置确定性历史压缩与自动 Epoch 递进（`modules/agent_runtime/compaction.py`，软阈值 196 KiB / 硬上限 256 KiB）：仅在落库前超软阈值时将较早轮次折叠为带 `cloudhelm_history_compaction_v1` 标记的确定性摘要（保留关键文件路径、Operation/Candidate/Report ID 与工具计数，不额外调用模型）并推进 `epoch_id`（同族 `:e1`/`:e2`），时间线查询兼容压缩前后切片。

## 请求结果与费用核对

- **逐笔落账**：传输层在每次 HTTP 请求前分配 `request_record_id`，读完响应后立即调用 `RuntimeBilling.record` 记录供应商请求/响应 ID、实际模型、服务档位和 usage。重试和参数修复分笔登记；失败或取消响应若带回 usage 也会保留；落账失败直接阻断当前调用，不当作网络错误重发。
- **计价规则**：原请求摘要、顺序与预扣不可变，结果按修订追加且幂等。费用使用 `Decimal` 和 Run 绑定的配置修订。官方预设同时使用两份价格快照：
  - [Standard r2](../../packages/contracts/p0/official-model-prices-r2.json) 提供各模型按上下文长度区分的基础费率。`default` 在计价时映射到 `standard`。
  - [Ultrafast r3](../../packages/contracts/p0/official-model-prices-r3.json) 提供 `gpt-6.2-sol` 的 `ultrafast` 档。当前预设将该档配置为 Standard 基础费率的 3 倍。
  - 官方预设根据供应商返回的实际模型、档位和 usage 计算费用；缺少必要字段或档位未定价时保留 `null`。外部账单需同时提供金额、币种和账单证据。
  - 若供应商重复返回 `x-request-id`，按响应顺序取第一个逗号分隔标识，保留字符与长度校验，`provider_response_id` 与 usage 独立记录。
- **超限阻断与迟到核对**：预算检查实时汇总已知费用与未知预扣；未知时较小账单不释放预扣，较大 USD 账单继续占用配额；实际费用超限时仍落库并阻断后续模型与工具请求。迟到核对通过 `await RuntimeBilling(engine).reconcile(request_record_id, result, actor=..., scope=ModelUsageScope(...), evidence_ref=...)` 执行，核对原 Task/Session/Run 及当前权限与修订；Task 取消后仍可归档费用，但不恢复开发推进。

## 长耗时工具与异步等待

当前支持同一授权主体对当前 Task/工作项执行 Workspace 检出、文件变更及开发环境准备/控制（需 `workspace.write`）。记名工具 `task_read({})` 返回当前工作项的 `workspace_id`（无工作区时为 `null`）。下列操作工具直接按各自名称调用：

|动作|参数|行为|
|---|---|---|
|`submit_operation`|`{"workspace_id":"..."}`|复用 P1 应用事务与入队，返回 `operation_id`、摘要、`accepted` 及查询/等待引用；按 Run + `tool_call_id` 去重|
|`query_operation`|`{"operation_id":"..."}`|返回当前状态及 UTC 观测时间；未登记终态时为 `unknown`|
|`await_operation`|`{"operation_id":"..."}`|已有终态直接返回结果；否则结束当前 Run，原子保存历史及绑定原 `tool_call_id` 的 `WaitCondition`|

- **批次与等待唤醒**：提交和等待须单独调用，长动作每批限一条（混入其他调用时先要求模型拆批）；短查询每批最多 8 条。操作终态回执落库与等待唤醒共用事务（若结果先于等待到达，登记等待的事务会直接检查原操作）。
- **自动续接条件**：操作结果已到达、当前权限与 Task/输入修订有效且 Session 无活动 Run 时，按等待 ID 派生唯一新 Run/workflow 并同事务入队。重复通知不重复建 Run；Session 尚有活动 Run 时待其结束后再检查；`unknown` 保持等待，暂停、取消、完成或输入失效时不自动续接。续接直接将已确认的工具结果按原 `tool_call_id` 接回已保存的 SDK 历史，不拼新 prompt，不发送轮询请求。
- 提交操作后可继续做不依赖该结果的工作；一旦调用 `await_operation`，未配对调用须由对应结果续接，拒绝普通新 Run。原检出回执登记仍要求原主体具备 `workspace.write`，撤权后须按 P1 结果核对入口处理。

## 崩溃恢复与结果存储

- **最小工作流载荷**：DBOS workflow/step 仅接收 `run_id`，返回状态、历史引用和最近至多 12 笔请求 ID，完整明细从请求账本读取。合法完整的 SDK 历史存于业务历史表（固定排序 UTF-8 JSON 计算摘要），模型凭据仅存在当次请求内存中，失败不把原始异常或半截消息交给 DBOS。
- **恢复策略**：崩溃后按原 Run/workflow 恢复。已提交结果的直接返回，不重发；已有请求记录但缺少 step 检查点与完整历史时，先按原请求核对费用并停止自动重发（费用已知不等于丢失的模型输出已找回）。
- **Run 与 Task 状态区分**：单轮 Run 成功只代表本轮进展已保存（如返回 `continue_required`），不会自动完成 Task。执行期间若 Task 取消、关闭或输入失效，将立即拒绝新请求和工具调用，晚到结果仅归档待复核。
