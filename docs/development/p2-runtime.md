# 有界 Agent Runtime

实际 Python 包为 `modules/agent_runtime/` 和 `modules/tool_gateway/`。当前软件版本见 [pyproject.toml](../../pyproject.toml)，新库迁移目标见 [Hub 初始化说明](p1-hub.md#2-受控数据库初始化)；自 `0.27.0` 起已覆盖内部 Runtime、工程工具、有界开发循环、既有 Task 页面入口、独立验证、只读审查及反馈返工交接，后续经 A01～D04 补齐了最终集成候选读取、工作项规格、事务外上下文装配、摘要/单轮查询拆分和记名工具试用。固定 notes 需求的早期真实模型工程闭环、候选/构建结果与支持限制见 [A11 记录](../acceptance/p2/p2-1-a11.md)；验证角色的内部启动与受控阶段见[正式验收说明](p2-verification.md)，固定差异、证据及结构化反馈见[审查说明](p2-review.md)，返工入口及关闭依据见[返工说明](p2-rework.md)。

已有单 Agent 尝试、逐请求费用和时间/人工采集缺口归档在 [P2.5-02 早期基线](../acceptance/p2/p2-5-02.md)，可从公开脱敏字段复算费用小计和覆盖率。该记录不是 P3.4 冻结后的正式单/多 Agent 对照。

源码 `0.15.0` 在新 Run、实际请求/工具及结果提交边界读取[工作区写入权](p2-handoffs.md)。接管期间本工作项停止新推进；交还后须先复核输入，后续 Run 收到固定人工修改及差异引用，旧 Run 不恢复普通写入资格。

## 启动与上下文

模型端点、协议、密钥、模型列表、推理强度、服务档位与单价全部通过版本化数据库配置（`0024_p2_model_configs`、`p2-model-config-r2`）动态管理，并按**项目级优先于全局**的顺序生效（无环境变量回退）：

- **全局与项目级作用域及优先级**：通过 `GET/POST /api/model-configs`（全局，需至少拥有一个项目的所有者身份）与 `GET/POST /api/projects/{project_id}/model-configs`（项目级，需 `project.manage`）管理。未显式指定配置时，默认生效顺序固定为：**项目级显式默认 > 项目级最新已启用 > 全局显式默认 > 全局最新已启用**；尚无已启用配置时明确拒绝 `agent_model_configuration_not_configured`；严禁跨项目选用其他项目的私有配置。
- **双协议与自定义 URL**：同时支持 `openai_responses`（`/responses`）与 `openai_chat_completions`（`/chat/completions` 兼容协议，适配 DeepSeek、百炼、智谱、OneAPI/NewAPI、OpenRouter、Ollama/vLLM 等）；允许配置 `https://` 与本机/局域网 `http://` 自定义 Base URL（拒绝内嵌凭据、query 与 fragment）及可选非敏感附加请求头。
- **密钥加密与隔离**：在线录入/轮换 API Key 经专用端点 `POST /api/(projects/{project_id}/)model-configs/secrets` 写入，采用服务端主密钥文件 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 经 AEAD（`hkdf-hmac-sha256-ctr-v1`）加密绑定 `(scope_kind, project_id, config_id, secret_version_id)` 后入库；不进入 `commands` 摘要、DBOS 参数、历史或桌面端 `commands.sqlite3`。`cloudhelm_api` 对密文列无 `SELECT` 权限，仅由 `cloudhelm_worker` 在出站边界即时解密；本地免密推理服务可选用 `auth_mode="none"`。
- **多模型与分档位定价/币种**：每个配置可定义最多 64 个自定义模型及其上下文窗口、最大输出上限（最高 1,000,000）、响应模型名匹配策略（`exact`/`prefix`/`any`）、可选单模型默认 `default_reasoning_effort` 与 `default_service_tier`，以及定价口径（`custom` 自定义每百万 Token 单价、`official_snapshot` 官方 r2/r3 预设、`free` 0 费率或 `unpriced` 未定价）与可选 `service_tier_multipliers`（唯一档位定价表：留空表示不区分档位按 1× 计费；填写后仅表内档位参与预留缩放与自动计费，官方 `gpt-6-luna` 预设内置 `standard=1`，`gpt-6.2-sol` 预设内置 `standard=1` 与 `ultrafast=3`）。全链路同时支持 `USD` 与 `CNY` Task 预算（要求与模型定价币种一致，`free`/`unpriced` 兼容双币种），并可配置 `missing_cache_policy="flat_input_rate"` 使不返回缓存写入字段的兼容端点也能正常核算费用并释放多余预留。
- **推理强度与服务档位（三级解析与不可变固定）**：支持完整 7 档 `reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）与标准/自定义 `service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 或合规自定义档位标识；其中 `ultrafast` 通常仅 OpenAI Responses API 支持）。新建单 Agent（开发/审查/验证）Session 时按 **显式启动参数 > 单模型默认 > Provider 配置默认** 解析生效值并显式固定到 `RunPolicy`；同一 Session 续接不可更改推理强度或服务档位（需新建 Session），等待自动续接继承原策略。`TaskAgentPolicySummary` 直接投影 `RunPolicy` 中的 `reasoning_effort` 与 `service_tier`，`TaskAgentRequestSummary` 回显每笔请求观察到的实际 `service_tier`。
- **不可变修订**：每次修改生成新修订号，既有 Session 与历史请求继续绑定原 `(model_config_id, model_config_revision, model_name)` 与原 `price_revision`，修改配置无需重启 API 或 worker；切换模型、推理强度或服务档位需新建 Session。

内部入口为 `AgentRuntimeApplication.start(source_command_id, RuntimeStartRequest)`。来源必须是已接受、可恢复真实调用者且当前仍具有该 Task 命令权限的持久命令；它不以匿名身份或调用方自报权限启动。新 Session 的 `RunPolicy` 固定所选不可变 `(model_config_id, model_config_revision, model_name, reasoning_effort, service_tier)` 与可选 `secret_version_ref`（仅版本引用，不含明文或摘要）。

`RuntimeStartRequest` 包含既有 `RuntimeInput`、受限 `ContextPackage` 与 `RunPolicy`。Context 只含当前 InputSet、工作项修订、需求/验收/源码等引用、选定文件摘要/行范围、工具和权限/预算快照；上下文引用的摘要必须与实际内容一致。初次历史引用以 Session ID 为 `object_id`，`revision` 为 `0`，内容摘要为 UTF-8 `[]` 的 SHA-256。后续使用返回的完整历史引用与新 Session 版本。

启动在一个短事务内写 Session、Run、WorkflowBinding 并使用公开 `enqueue_in_transaction` 入队；相同 Run/正文返回原身份，异正文拒绝。同一 Session 同时最多一个 queued/running Run。worker 的 `models` 队列并发为 1，仍保留原控制队列；这是当前软件限制，不是容量验收结论。

### Task 页面与 HTTP 入口

在既有 Task 页先启动 Task，再选择工作项、选用模型配置与模型（缺省按项目级优先于全局的生效默认解析）、填写单次请求预留上限、Run 时长和输出限制，点击“启动 Agent Run”。同时支持 `USD` 与 `CNY` Task（要求与所选模型定价币种一致，`free` / `unpriced` 兼容双币种）。开发推进需要当前 `task.command` 和工作区写入权限；项目 owner 默认不含 `workspace.write`，须由项目管理入口明确授予开发动作。工具仍分别执行 `workspace.write`、`candidate.submit`、`operation.query` 等当前授权，不因页面可启动而获得全部工具权限。

|接口|行为|
|---|---|
|`POST /api/tasks/{task_id}/agent-runs`|`Idempotency-Key`、Task 三版本、`work_item_id`；新 Session 明确提供 `per_request_cost_upper_bound`，可选 `model_config_id`、`model_name`、`reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）、`service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 或自定义档位标识）与 `human_message`（人类决策/补充说明，≤ 4096 字，仅作为数据进入本轮上下文），整轮时限默认 60 秒、输出上限默认 4096（上限受所选模型配置约束，最高 1,000,000）。服务端装配真实当前 InputSet、需求/验收/源码、开发角色/工具和预算快照，不接受客户端自报权限、内部 Context 或成功事实|
|`POST /api/tasks/{task_id}/agent-runs/{run_id}/cancel`|按当前 Task 三版本与 `task.command` 权限取消单条 `queued`/`running` Run，不取消整个 Task：`queued` 立即转入 `interrupted`（HTTP 200）并尽力取消 DBOS workflow；`running` 登记持久取消标记并返回 `cancel_requested`（HTTP 202），保持活动锁直至在途 Worker 停止并提交已完成历史与请求记录后转入 `interrupted` 并暂停 Session；已受理的异步物理操作仍需按原 Operation 核对|
|`POST /api/tasks/{task_id}/review-runs` / `verification-runs`|分别启动或续接只读审查（`named-review-r1`，5 工具，仅需 `task.command`+`resource.read`+`operation.query`）与受控验证（`named-verify-r1`，6 工具，另需 `fact.archive`，支持可选 `setup` 准备阶段）专家 Agent Session，绑定固定候选及可选报告/验证轮次，并同样支持可选 `reasoning_effort` 与 `service_tier`|
|`GET /api/tasks/{task_id}/rework` 及 `POST .../rework/{receive,resolve}`|查询 Task 返工队列投影（`open`/`needs_review`/`resolved`），并按权限显式接收或凭新候选验证证据关闭返工条目|
|`GET/POST /api/model-configs`、`.../secrets`、`.../test`（及项目级对应路径）|查询与维护全局/项目级版本化模型配置、默认指针、专用加密密钥登记与只读在线连通性探测（`/test` 支持 `GET /models`（响应体上限 1 MiB）及可选流式推理探测，推理探测以 `stream=true` 透传 `reasoning_effort`/`service_tier`/`temperature`/`store` 并识别 SSE 错误事件与实测 `observed_service_tier`，永久拒绝云元数据/链路本地/保留地址，项目级探测默认禁止本机/内网地址除非显式设置 `CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1`，不跟随重定向、不落命令日志或记录明文密钥）|
|`GET /api/tasks/{task_id}/agent-summary`|按当前 `resource.read`、`operation.query` 返回 Task 版本、工作项及能力（优先读取物化工作区 `cloudhelm.project.json`，缺省回退参照描述符）、Session 版本、近期 Run（含 `handoff_summary` 预览）、未收尾的 Agent 等待和费用摘要；不读取 SDK 历史|
|`GET /api/tasks/{task_id}/agent-runs/{run_id}`|权限相同，先核对 Run 所属 Task。只取该轮所需的历史边界，返回终止原因、结构化 `handoff`（摘要、下一步、关联候选/报告与审查发现/未覆盖项）、工具时间线、请求账本摘要、等待及 Operation/证据引用|
|`GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=0`|权限相同，按 `p2-agent-stream-r1` 以有限 25 秒 SSE 推送该轮脱敏、有界（最多 512 帧）的实时展示增量（流式请求启动、思考摘要、输出文本、工具调用/返回状态与结束信号）；轮询间隔 250ms 且不跨等待持有数据库连接，仅作实时观察，不驱动权威业务状态|
|`GET /api/tasks/{task_id}/agent-diff/{work_item_id}`|按明确 Task/工作项读取其工作区相对物化基线的当前差异；读取前后复核授权与 binding。不是固定候选或验收证据|

初次启动复用工作区创建服务，把缺失工作区绑定到所选现有工作项，不新增第二个工作项；`pending` 或仅因 `capability_not_enabled` 阻塞的初始项在当前命令中进入 running。来源仍须是受控真实工程输入；不把协议夹具升级成产品来源。命令回执、工作项/工作区、Session/Run、WorkflowBinding 与 DBOS 入队同事务提交，失败一起回滚。202 仅表示接受；API 不读取模型密钥或启动模型执行器，worker 配置缺失仍是实际失败。

“按原策略继续”提交原 `session_id` 和 `expected_session_version`，沿已提交历史创建新 Run，不接受同时改写原策略。已有活动 Run、原长工具等待、旧工作项归属、输入/控制版本冲突及 Task 关闭继续由服务端拒绝；长工具沿原等待自动续接，不以手动继续跳过。新 Session 也不能越过同工作项的在途 Run/等待。取消与核对复用原 Task 命令；界面不新增独立暂停或强行重放按钮。

[B00 工作项规格](../implementation/b00-work-item-run.md)随新开发 Run 登记。启动和等待续接都要核对当前工作项与前置证据、适用权限和至少一次请求可用的费用额度；真实出站仍逐次预留费用。缺少已声明的产物、相符证明或仍就绪的必需环境时，不创建 Run。预览只有在工作项要求其支持时才阻塞启动；Task 的人测策略仍按完成门槛处理。

若上次 Run 因工具调用中断、超时或被人工取消而留下未配对调用，手动继续原 Session 时会泛化核对原调用结果：对 `build.request` 与全部受控写命令工具按原 Run/tool-call 幂等前缀回查是否已受理（已受理返回原回执，未受理返回 `ToolFailed`），对 `verification.run_phase` / `verification.finalize` 按原事件与幂等记录核对（已启动但未结束的验证阶段保持 `verification_phase_outcome_unknown` 不自动重跑），对只读/检查工具及未登记的 `await_operation` 返回安全中断失败供模型按需重试。新 Run 同时接收本轮上下文、交还差异与可选人类回复 `human_message`，不再隐式重放旧写操作。

新库的业务迁移目标见 [Hub 初始化说明](p1-hub.md#2-受控数据库初始化)。Hub 和 worker 使用一致的受保护工程登记及正式预览描述；摘要中的能力只报告当前权限、已登记支持和策略门槛，真正的启动和完成仍由各自命令裁决。Desktop 先读摘要，展开 Run 才读单轮并订阅有限展示 SSE 流；客户端与 Hub 以 `p1-hub-api-r9` 配对。G01a 从同版新安装启动，旧 Run 和未确认命令在原安装核对。

摘要最多返回 32 个工作项、8 个 Session、每 Session 8 个近期 Run、8 个未续接等待，超出时标记 `truncated`。`fees.scope` 为 `listed_runs`：只统计本次列出的 Run，使用每笔请求的最新观测，分别返回已知计算费用小计（`known_calculated_cost`）、同币种已核对账单小计（`known_billed_cost`）、未知请求数及其预留小计（`unknown_reserved_cost`），以及与准入扣账同口径的保守占账合计（`effective_budget_cost`）；没有已知计算费用或账单时各自小计为 `null`。单轮明细最多返回 16 条工具事件、最近 12 条请求和 8 条等待，累计请求数仍反映整轮。计算费用、预留和供应商账单按十进制字符串传输，未知保留 `null`，账单币种单独传输。工具事件提供限长摘要及原调用归属，不返回原始参数、工具结果正文、prompt 或 SDK 历史。读量与归属的历史证据见 [C02 定向记录](../acceptance/c02.md)。

[B01 历史方法](../acceptance/b01.md)中的旧聚合探针绑定原交付提交 `d160e0322d88b27daf0b376ff97a1d3df0fb324b`，复核时从该版本取回运行。

验证/审查 Run 提交真实交接时，同事务保存问题及面向原开发会话的事件；阻塞问题使原工作项回到 ready 并推进修订。开发者按上述入口显式继续，Context 的 `rework` 带入未关闭或关闭依据失效的问题、原候选/证据、受影响检查和复发引用；沿原编辑、候选和构建工具推进，新检查交给独立验证/复查。没有新增自动调度或以开发自测关闭问题的权限。

现有 Desktop 的状态按钮显式读取当前持久事实，项目快照变化也刷新 Agent 投影；没有独立轮询器。旧聚合路由 `/api/tasks/{task_id}/agent` 已在 C03 移除，由上文摘要与单轮明细接口取代。工作区差异最多 16 文件、单文件 8KiB、合计 32KiB，敏感路径不展示，识别到秘密的补丁整体显示 `[REDACTED]`。这些限制沿用规则式筛选，不扩大对未知秘密格式的支持结论。

B01 为查询投影保留 Run 的 `tool_protocol_revision`。`dispatch-r1` 使用原工具结果格式；`named-r1` 从已提交 SDK 历史投影调用、返回和重试，以业务动作名及 `tool_call_id`、`call_run_id` 标识原调用。续接返回在当前 Run 下展示，并引用持久等待绑定的原 Operation。调用不展示参数，记名工具重试只展示固定原因码。见 [B01 定向核对](../acceptance/b01.md)。

B02 的只读试用从既有内部启动入口登记新 Session：`RunPolicy` 指定 `tool_protocol_revision="named-r1"`，使用开发角色和 `agent-r2` 指令；`ContextPackage.tool_names` 只含 `workspace.read_file`。来源命令与工作项仍须有当前权限，工作区须已物化，worker 须能读取受管工作区。公开 Task 命令创建的新 Session 仍默认 `dispatch-r1`，客户端不能选择试用协议；同一 Session 继续按固定协议与工具集合运行。

试用 Session 只向模型登记 `workspace_read_file`。传入工作区 ID 和相对文件路径，可沿用下面的行范围和 manifest 摘要参数。SDK 校验后，现有读取入口核对当前 Run、权限及工作区归属，再读取受限文本。每批最多 8 项；超出时整批不读取。现有 Task 查询按业务动作 `workspace.read_file` 展示原调用和结果。试用无写入、提交和等待工具，方法见 [B02 定向核对](../acceptance/b02.md)。

B03 由受控 Python 入口 `TaskAgentApplication.start(..., named_trial=True)` 登记 `named-r2` Session，沿用 Task 版本、工作项绑定和费用准入，另外要求当前读取及查询 Operation 权限。worker 必须具有受管工作区的读、编辑准备和内容暂存能力。普通 HTTP 请求不接受试用开关；同一 Session 的协议和工具集合固定。

|记名工具|用途|
|---|---|
|`workspace_read_file`|读取当前工作区文件，同时取得工作区修订、写入代次和 manifest 摘要。|
|`workspace_create_file`|在已有目录内创建一个 UTF-8 文件。提交时核对当前写入代次、修订和 manifest；旧代次拒绝。|
|`submit_operation`|为当前尚未物化的工作区提交原物化命令。同一 Run 和调用 ID 重投相同输入，返回原回执。|
|`query_operation`、`await_operation`|按原 `operation_id` 分别查询和等待。查询可报告未知；等待只消费已确认的原结果。|

读取和查询可同批，最多 8 项；创建文件、提交物化和等待均单独调用。写入或物化返回 `accepted` 后仍可处理独立事项。只在下一步依赖该结果时调用等待；未决时提交原调用历史与等待并结束当前 Run，结果确认后按当前资格续接一次。续接工具返回仍指向原 Run、调用 ID 和 Operation。定向方法与试用边界见 [B03 核对](../acceptance/b03.md)。

API 进程读取当前差异时需与 worker 使用同一受保护的 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 和受管存储；只通过原 `EngineeringRegistry.admit(0)` 与文件服务读取，未配置/未物化/不可用时显示真实原因，不读取任意宿主路径或启动执行器。自 `0017_p2_agent_entry` 起 API 可插入 Session/Run 及更新 Session state，模型请求、历史与结果仍由 worker 写入。旧安装不由 initialize 自动升级；维护副本仍固定 0011，不能为使用新入口绕过恢复门禁。

## 能力与每次准入

|固定能力|当前支持|
|---|---|
|模型与协议|版本化全局/项目级自定义配置（项目级优先，无环境变量回退）；PydanticAI 2.55.0，支持 `openai_responses` 与 `openai_chat_completions` 兼容协议、完整 7 档 `reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）、标准及自定义 `service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 等）与 `temperature`。内置官方 r2/r3 预设（`gpt-6-luna`、`gpt-6.2-sol` 含 `ultrafast` 3x 倍率）并支持任意自定义模型、在线推理探测与 USD/CNY 单价及档位倍率|
|工具|默认 `named-r3`（27 个开发记名工具，兼容既有 `dispatch-r1`/`named-r1`/`named-r2` 历史会话）及专家原生协议 `named-review-r1`（5 工具）、`named-verify-r1`（6 工具）：含 `task_read`、`submit_operation`、`query_operation`、`await_operation`，工作区目录/读取（256 KiB）/增强搜索（不区分大小写、glob、受限正则与 ReDoS 保护）/状态（`workspace_status`）/差异/轻量仓库地图（`workspace_repo_map`）、创建（128 KiB，支持可选 `create_parents`）/单或多处原子补丁（256 KiB）/删除，环境准备/控制/状态/实时日志，固定检查（`workspace_check`）与声明式沙箱测试/Lint/容器内 HTTP 探针/白名单只读命令，Compose 安全子集预检与依赖规划，固定候选提交/构建/结果，以及验证/审查角色的固定候选只读与受控阶段工具。非 `dispatch-r1` 协议对模型开启 `parallel_tool_calls=True`，网关仍按串行校验强制只读批次 ≤ 8 且写/提交/等待必须独立成批|
|推进限制|整轮默认 60 秒，受预算、输出 token 和无进展门禁约束。真实 HTTP 请求体最多 1MiB。请求次数逐笔记录，不限制单轮推进|
|重试与修复|SDK 500/连接重试和工具参数修复均经同一个传输准入，按真实 HTTP 尝试登记|
|流式/托管工具|上游模型调用与推理探测均强制使用 SSE 流式模式（`stream=true`；Responses 与 Chat Completions 双协议实时透传，后者启用 `stream_options.include_usage=true`），流中断产生的 `interrupted` 半截响应不进入已提交历史；Worker 同步将脱敏合并后的实时展示增量写入 `agent_run_stream_chunks`（上限 512 帧），由 Hub API 经有限 SSE 推送给 Desktop 观察（不驱动业务状态）。不开放托管工具、宿主 shell、控制面数据库直连或外部 MCP；`sandbox_exec` 仅限已隔离开发容器内以 argv 白名单直传执行且与正式验收严格分离；带非流式、后台模式或缓存期限选项的模型请求在准入前拒绝|
|缓存与计费|仅按实际供应商 usage 计算；缺项保持 unknown；计算金额与有证据的账单金额分别保存|

每次实际 HTTP 出站前重新检查 worker 运行门禁、真实来源权限、Task 普通推进资格、控制/输入修订、Session/Run、绝对截止时间和预算，并先持久登记唯一请求身份、正文摘要与保守费用占账。每次工具调用独立检查相同当前资格及工具白名单，历史成功和 Context 快照不授予下一次权限。

保守预留按当前 Run 绑定的不可变模型配置单价及生效 `service_tier` 倍率计算：`free` 费率下限为 0；`custom`/`official_snapshot` 取最高输入费率乘以请求字节数加 8192，加上输出费率乘以输出上限，并乘以生效档位倍率（`service_tier_multipliers` 为空时统一按 1×；非空时按表内倍率缩放，显式 `auto` 取表内最高倍率保守估算，未收录档位按未定价处理并由单次预留上限全额占账且计算费用保持 `unknown`）；未知缓存收益不抵扣。单次预留上限低于该值时，请求以 `model_reservation_bound_insufficient` 停止。同一 Session 的预留上限、模型配置、推理强度与服务档位均不可更改。

标记为 `unpriced` 的模型没有价格下限，计算费用保持 `null`，每笔未核对请求持续占用整笔预留。预算门禁依据这些预留占账，供应商实际费用仍未知。Task 和本 Run 预算均须足够，支持 `USD` 与 `CNY`（定价币种须与 Task 预算币种一致）；兼容端点的实际账单仍须凭独立账单证据核对。

## 工程上下文加载

A03 在现有内部启动入口装配可读内容，不新增 HTTP 路由或 Agent 工具。worker 使用受管存储与 GitObjectStore 加载实际固定 commit；未配置加载器、来源不可读或当前授权失败时，在模型请求前停止。

|内容|实际来源与绑定|
|---|---|
|需求与验收|读取当前项目已登记的需求 statement、必需 check IDs 和 method 正文；需求、验收、源码必须属于该 Context 的 InputSet，不把摘要充当正文或验收通过事实|
|规范、源码与契约|`ContextPackage.source_reads` 明确 path、完整文件 SHA-256、purpose、start_line 与 max_lines；源码限当前 source_ref 的精确 commit，自动加载根及所选路径祖先 AGENTS.md|
|决定、未决项与证据|已登记引用解析其受控 metadata；源码文件型引用使用 `authority=source-files`、object_id=相对路径、revision=baseline_commit 及文件摘要，并须有匹配 purpose 的 source_reads；保留完整引用，不调用模型生成摘要|
|人工交还|读取原交还记录的变更清单，并从原 baseline/returned 固定快照生成真实文本差异；不重新采集可变工作区|
|运行策略|RunPolicy 的 role 默认 developer，instruction_revision 新默认 agent-r2；共同协议及角色指令通过 SDK instructions 提交，r2 开发指令接通有界循环，显式 agent-r1 保留原文本协议；项目正文只作为数据|

例如源码片段为 `{"path":"src/main.py","digest":"sha256:<完整文件摘要>","purpose":"source","start_line":1,"max_lines":120}`。默认不装入整个仓库；每个 Context 最多 8 个显式片段、每片最多 160 行、单文件最多 64KiB、源码返回正文合计最多 32KiB，安全路径索引最多 64 条。返回真实摘要、总行数、截断与 next_start_line；续读时在下一份 Context 中指定同一来源及新起始行。规范未读完整时不得宣称已覆盖其全部约束。非空 source_prefix 尚不支持，因为当前 Git 子树视图无法保证读取前缀外的继承规范，明确拒绝。

人工修改最多装入 32 项可见变更和前 8 项差异，差异正文合计 8KiB；超量、二进制和不可生成正文保留真实标记及原交还查询引用。最终 JSON prompt 上限 64KiB，超出时拒绝；不会静默丢弃需求、证据或未决项。DBOS 参数仍只有 run_id，结果仍是有界引用；经筛选正文仅进入内存请求及既有 256KiB 上限的业务 SDK 历史，不进入工作流参数/step 返回。

C01 在短业务事务内固定 Run 的工作项、权限/控制/输入修订、历史引用，以及受管源码、交还快照或候选读规格。随后释放业务锁，再按摘要读取与校验 SDK 历史、读取固定 Git 对象和交还差异、核验登记的验收资产，并装配 prompt。验证和审查初始目录使用绑定的候选提交；实际发送前还会复核候选规格。

首个实际请求还要复核装配所用的工作项修订和工作区绑定。准入前提交的撤权会使该次请求停止，既不发送 HTTP，也不增加请求记录或费用预留。Run 已出站后，其工具可正常推进工作区和工作项；随后每次模型出站仍核对当前权限、控制/输入/历史边界、候选（如适用）及费用，每次工具调用也独立重新准入。方法和结果见 [C01 定向记录](../acceptance/c01.md)。

非开发角色不能获得 submit_operation 或当前工作区工具；角色名称不额外授予工具或业务权限。当前不支持同一 Session 切换模型、角色/指令或工具包，需使用新 Session；自动 Epoch 切换和历史压缩留在后续接缝。

敏感路径（.env、凭据目录、私钥等）拒绝进入读取或目录投影；明确命名的敏感赋值、URL 凭据和 PEM 私钥块在请求/业务历史前过滤，原文件摘要及行号保留。规则式过滤不构成对任意未知秘密格式的识别保证，来源仍须是受控项目文本。密钥解析继续只在原 provider 出站边界按引用进行。

本次为未发布内部契约的增量字段；调用方按当前 ContextPackage 重新计算 context 摘要。旧模型/工具历史不因升级自动得到新角色能力；原 HTTP 契约、数据库迁移和 DBOS 应用版本不变。上下文开发核对与夹具限制见 [A03 记录](../acceptance/p2/p2-1-a03.md)。A04 的当前工作区读取及 A05 写入见下节；完整工程循环按后续工作包接通。

## 工作区目录、读取与搜索

A04 在原 `dispatch_tool(name, arguments)` 接入三条开发角色路由。调用方在新的 ContextPackage.tool_names 中显式授予工具，并绑定新的 Context 摘要；同一 Session 仍不能更换工具集合，旧 Session 不自动升级。工具参数 JSON Schema 随上下文送达模型。

每条路由均需 `workspace_id`，只允许读取当前 Run 的项目、Task 和 WorkItem 所属且已物化的工作区。Gateway 先按当前 Run 和 `resource.read` 取得既有 WorkspaceReadSpec，再由 worker 在受管存储与原读锁下读取；参数不接受宿主路径、外部仓库、任意 commit 或执行命令。验证/审查角色的固定候选工具由 P2.5 接入，本包不授予它们可变工作区读取。

|工具|参数与返回|
|---|---|
|`workspace.list_directory`|`path` 默认空根、`offset` 默认 0、`max_entries` 默认/最多 64；列出直接子目录和文件，返回总数、路径、文件摘要/大小、`truncated/next_offset`|
|`workspace.read_file`|必填相对 `path`；`start_line/start_column` 默认 1、`max_lines` 默认 120/最多 160；单文件最多 64KiB，返回最多 8192 字符的安全 UTF-8 文本、文件摘要、总行数、截断及 `next_start_line/next_start_column`，长行可继续读取|
|`workspace.search`|`query` 为 1～256 字符、区分大小写的单行字面文本；`path` 默认空根，可限制到目录或文件；`offset` 默认 0、`max_results` 默认/最多 32；每个命中行返回首个位置、文件摘要和最多 240 字符片段，按 UTF-8 路径及行号续读|

结果共同返回工作区 `binding`（含版本、写入代次与基线）和当前文件 `manifest_digest`。续读传入前页摘要作为 `expected_manifest_digest`；文件视图改变即返回 `workspace_manifest_mismatch`，应重新定位，不能拼接成同一版本。目录/搜索 JSON 页面限约 32KiB，超量明确标记截断并提供下页 offset。读取/搜索的行列针对过滤后的安全文本；原文件摘要保留。

敏感路径不会进入目录/搜索结果，也不能直接读取；文本先复用 A03 秘密筛选再返回或搜索。搜索跳过超过 64KiB 或非文本文件并分别计数；分页中计数只覆盖已扫描前缀，`skipped_counts_complete=true` 才表示整个所选范围已扫描。参数、范围及可预期读取拒绝返回固定 code，不回传原始输入或存储异常。

本工具提供当前文件观察，不形成固定候选或验收证据。原 manifest 只涵盖文件，空目录增删不会改变其摘要；规则式秘密筛选不保证识别所有未知格式，来源仍须受控。实际开发核对及夹具范围见 [A04 记录](../acceptance/p2/p2-1-a04.md)。

## 文件创建、精确补丁与差异

A05 在同一 Gateway 接通以下开发角色工具。创建和补丁必须携带 `workspace_id`、相对 `path`、准确的 `expected_workspace_revision`、`expected_write_generation` 及 `expected_manifest_digest`；来源是本轮读取结果的 binding/manifest，不接受宿主路径或任意命令。

|工具|输入与实际行为|
|---|---|
|`workspace.create_file`|`content_utf8` 为最多 64KiB 的 UTF-8 正文，允许空文件；`mode` 为 `100644`（默认）或 `100755`。目标须不存在，父目录须已存在；不隐式新增目录|
|`workspace.apply_patch`|`expected_file_digest`，支持单处 `old_text`/`new_text` 或最多 16 处顺序原子替换 `edits`；每处旧文本须恰好出现一次，保留原 mode。旧/新正文及替换结果均限 64KiB，任一零匹配、多匹配、不变或非 UTF-8 文本整批拒绝|
|`workspace.delete_file`|`expected_file_digest`；核对当前文件精确摘要后走既有 `MutateWorkspaceFileRequest(action="delete")` 同事务入队删除，拒绝敏感路径或错摘要|
|`workspace.repo_map`|按路径分页提取 Python AST（类/方法/函数签名）与 TS/JS 导出符号轮廓及文件摘要，自动跳过敏感路径与超限文件|
|`workspace.diff`|`workspace_id`、相对 `path` 和可选 `expected_manifest_digest`；相对物化时的固定基线显示真实 diff，返回 binding、前后文件元数据、binary/truncated/reason_code。沿原文件服务输入限额，筛选后的 patch 最多 8KiB；这是当前观察，不是固定候选证据|

Gateway 每次取得当前 Run、Task/工作项归属及 `workspace.write`/读取权限；编辑准备在原受管存储与根锁下读取并匹配版本、代次、manifest 和旧文件。内容在短命令事务外沿既有受控存储暂存；真正接受命令时再次检查当前 Run 与领域写入门禁，并在同一事务保存原变更意图和 DBOS 入队。实际执行继续使用原文件日志和发布路径，接管期间、旧 Run、旧版本或旧代次均无权覆盖当前文件。

写工具返回 accepted 的原 Operation 引用；需要结果时用现有 `query_operation`/`await_operation`，不以提交回执表示文件修改成功。变更回执登记同事务通知原等待，完成后取得新的 binding，再继续读取或修改。稳定 Run/tool-call 身份关联规范参数摘要：同次调用同参数返回原回执，异参数拒绝，不重新准备或暂存。修改后沿既有候选采集形成固定快照，不新增另一套 Git 或候选状态。

秘密路径、`.gitmodules`/`.lfsconfig` 和明显秘密正文拒绝编辑；含已被读取工具筛选的秘密正文不能用脱敏文本覆盖。该规则沿用 A03 的筛选范围，可能拒绝含敏感字段名的普通源码，且不保证识别所有未知格式。模型正文只在内存准备/受限 SDK 历史及原受控内容存储流转，命令、工作流参数和结果仍只保存元数据与引用；不写日志或错误正文。支持范围与必要定向结果见 [A05 记录](../acceptance/p2/p2-1-a05.md)。环境、构建和自测分别由 A06～A08 接通，完整真实开发循环由 A09～A11 承接。

## 依赖准备、开发环境与实时日志

A06 在新 ContextPackage 显式授予下列开发工具，限当前项目、Task 和 WorkItem。只支持已登记的 `notes-backend-dev-r1`、固定 Python/uv、离线 wheel 种子、原锁及合成 PostgreSQL 数据。prepare 包含依赖、迁移、启动和就绪探针；resume 复核当前源码/锁并复用或准备准确依赖，不接受命令、宿主路径、镜像或自定义安装源。

|工具|输入与实际行为|
|---|---|
|`workspace.prepare_environment`|`workspace_id`、`expected_workspace_revision`、`expected_write_generation`；提交原 prepare，返回 accepted 回执|
|`workspace.control_environment`|上述字段及 `environment_id`、`action=suspend/resume/dispose`、`expected_environment_revision`、`expected_data_revision`、`expected_data_generation`；按准确版本控制，Agent 不开放 reset_data|
|`workspace.environment_status`|`workspace_id`；返回最近环境或 null，含 binding、环境/数据修订及代次、pending 操作和最近带时间戳观测；历史 ready 不证明进程现在仍活着|
|`workspace.environment_logs`|`workspace_id`、`environment_id`、`service=backend/postgres`、`max_lines`（默认 80，最多 160）；返回准确运行中非 TTY 容器约一秒的实时窗口、容器身份、UTC 时间、最多 8192 UTF-8 字节及截断标记|

准备与控制使用规范参数摘要和稳定 Run/tool-call 身份，同调用同参返回原操作，异参及跨工具身份复用拒绝。可信规格在事务外读取，正式接受的短事务重新检查当前 Run，再经原 Task/写入权/资源门禁写入并同事务 DBOS 入队。长动作单条成批；accepted 仅表示收到，原 `query_operation`/`await_operation` 提供最终 observation，pending/unknown 保留等待，最终回执与原等待通知同事务交接。

日志返回 `source=live`、`history_available=false`，空窗口为真实空文本，不回读启动前输出。Docker 日志驱动仍为 none；原始捕获最多 64KiB/160 行，仅在有界内存中沿 A03 规则筛选，不保证识别任意未知秘密格式。关闭 socket 不写 stdin、不发信号、不停止容器。读取后重新检查当前 Run；原控制器仍要求原操作主体当前具备写入和操作查询权限，撤权时拒绝。状态、停止、分维释放和保留磁盘继续归原 Runner/账本负责。

旧 Context/Session 不自动获得新工具；同一 Session 仍不能换工具集合。本次不改 HTTP、数据库、DBOS 应用或工作流步骤。参数、证据及本机真实 notes 启动被旧执行核对门禁拒绝的范围见 [A06 记录](../acceptance/p2/p2-1-a06.md)。构建、自测接线见下文，完整真实循环由 A09～A11 承接。

## 固定候选构建与结果

A07 在新的开发角色 ContextPackage 中显式授予下列内部工具；参数 Schema 随上下文提供。

|工具|参数|作用|
|---|---|---|
|`workspace.submit_candidate`|`workspace_id`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest`|沿原工作区冻结命令提交准确物理候选；返回原 Operation 的 accepted 回执|
|`build.request`|`workspace_id`、`candidate_id`|对当前工作项已登记的不可变物理候选申请真实 BuildRun；返回原构建 Operation 回执|
|`build.result`|`operation_id`；可选 `log_role=backend/frontend`、`log_offset=0`、`max_bytes=8192`（4～8192）|返回原 BuildView 与有界日志/失败诊断；状态、执行观察、固定输入和制品引用保持原事实|

先提交物理候选，按需 `await_operation` 取得含 snapshot/candidate_id 的最终采集回执，再提交构建；需要构建结果时等待同一 Operation。候选及构建回执在原登记事务中通知可靠等待，新 Run 按原协议续接。pending/running/unknown 不解除等待，accepted 不表示成功；构建成功、失败及退出码以原 BuildView/观察为准，日志的逐命令退出码不替代整次构建结论。

构建请求只接受当前项目、Task 和 WorkItem 的物理候选。服务端从该候选的实际字节计算已支持的 notes 离线构建声明，固定 recipe、锁、工具链、基础镜像、运行契约及验收引用；模型不传命令、宿主路径或构建定义。声明读取在事务外，接受事务重新检查当前 Run，沿原 `accept_build` 同事务入队。构建继续读独立快照，后续工作区编辑不改变该轮输入。同 Run/tool-call/规范参数重投返回原命令，异参或跨工具复用身份拒绝。

工作项面板的“参照构建支持 · 已登记”表示当前安装、权限和资源登记支持使用该配方。展开可见[配方允许修改的既有文件](../../packages/contracts/p1/reference_build_scope.py)：后端 `backend/app/` 中原有的七个 Python 文件、`backend/openapi.json` 和 `frontend/index.html`。开发 Agent 在 `build.request` 工具说明中收到同一清单，开始编辑前即可查阅。旧 Hub 未返回清单时，面板只显示原有支持状态。

对每个冻结候选单独做预检。前后端构建输入不能增删成员，依赖锁、迁移、其余固定文件及受控配方继续按原规则核对；允许修改的文件按候选实际字节计算摘要。参照读取入口仍逐文件核对原版摘要。若候选改了前端锁文件，工具会在入队前返回 `{"status":"rejected","code":"frontend_fixed_source_digest_mismatch"}`，单轮工具时间线也显示该原因。预检通过不代表构建或验收通过。

后端 OCI 内容逐文件对照同一已固定候选的实际源码摘要；运行配置、证据文件、层成员及制品摘要仍沿原规则核验。

后端配方变体 `fixed-notes-python-offline-r3` 在独立 `runtime-check` 阶段导入候选应用，最终镜像从未执行候选代码的 `candidate-runtime` 层继承，只复制该检查的 JSON 结果，避免导入副作用写入最终依赖或增加运行文件。该构建检查继续属于开发证据，独立验证/安全审查由后续受控资产完成。

`build.result` 限当前工作项和原命令主体，并检查当前 `resource.read`、`operation.query`；私有 journal 的 intent 必须等于原 BuildRun，读取后复核当前 Run。查询不创建 Runner、启动命令或重放未知构建。`build` 是业务记录，`diagnostics` 是读取时的原物理 journal，二者可能在构建收尾期间处于不同观察时点；不能据诊断文字提升业务状态。


新构建在实际命令返回后保存筛选过的 stdout、stderr（按该顺序拼接），每条命令最多保留末尾 64KiB；后端运行镜像及依赖检查、前端构建分别记录真实退出码、UTC 捕获时间和截断标记。日志先按 A03 规则筛选再限长入私有文件，不保存新增原始日志；未知秘密格式仍受原筛选限制。返回页按保留文本的 UTF-8 字节偏移续读，使用 `next_offset`；可分别查询 backend/frontend。命令尚未返回、早期失败或旧构建没有日志时如实返回 unavailable，不能补造历史日志。

该工具固定的是构建源码快照及 BuildFixedInputs；后续正式验证环境与三类事实仍由既有 `FixedCandidateApplication.fix` 登记，不因构建工具接通自动形成正式验收或完成报告。现有受限 notes 配方、受管资源/停止核对、内容及输入适用性边界保持原范围。软件 `0.21.0`；无 HTTP、数据库、依赖或 DBOS 应用版本变化。方法与未验证范围见 [A07 记录](../acceptance/p2/p2-1-a07.md)。

## 项目自测与静态检查

A08 在新的开发角色 ContextPackage 中显式授予 `workspace.check`。参数为 `workspace_id`、`environment_id`、准确的 `expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest` 和单个 `check`；不接受命令、脚本、路径、安装源或自定义断言。

|检查|实际执行与覆盖范围|
|---|---|
|`backend.syntax`|在已登记 notes 后端容器用固定 Python 编译检查 `backend/app`、`backend/migrations` 下的 Python 源码；不导入或执行项目代码，不写 pyc。最多 256 文件、单文件 256KiB、合计 2MiB，进程内限时 5 秒；语法失败返回相对文件、行列与筛选后的错误信息，最多展示 8 项并保留失败总数|
|`backend.http`|复用固定 notes 只读 GET 探针，核对 `/health`、`/ready`、`/api/notes` 的状态、数据结构和已登记合成种子；返回响应摘要，失败返回固定原因及已观察到的 HTTP 状态。`/devmarker` 沿原探针读取，不作为通过门槛；不包含 CRUD、前端、任意项目测试框架或正式验收|

先准备环境；工作区编辑后用现有 `workspace.control_environment(action=resume)` 刷新到当前源码/绑定，再读取新 binding 与 manifest 发起检查。Gateway 在执行前后检查当前 Run、`workspace.write`/读取权限、当前 Task/WorkItem、工作区版本/代次、环境绑定/修订及未收尾写入/环境操作。检查在事务外执行，沿原受管存储与登记容器身份，前后观察实际源码摘要；陈旧输入、接管、撤权或环境变化不能返回通过。

每次仅执行一项固定短时只读检查，Docker 请求限时 8 秒，直接返回结果，不创建 Operation 或新的可靠等待链。`status=passed/failed/unknown`、`exit_code`、UTC 起止时间、binding、源码摘要、检查方法修订/摘要、容器身份及 `evidence_digest` 一并返回；传输超时退出码为 null，源文件缺失/限额或执行器异常不冒充测试失败或成功。没有新的原始日志持久化，API 正文不返回模型；语法诊断沿 A03 规则筛选，仍保留其未知秘密格式限制。

这是开发反馈，不登记 VerificationRun、正式验收报告或 Task 完成事实。正式验收继续读取独立受控资产；工具不能修改入口、关键断言或跳过规则。当前仅支持 `notes-backend-dev-r1`；真实受管容器及完整 Agent 循环另取证，方法和限制见 [A08 记录](../acceptance/p2/p2-1-a08.md)。

`notes-developer-check-r2` 将固定探针已读取的 `devmarker_status`、`devmarker_digest` 一并返回；它们不改变 health/ready/notes 的通过门槛。针对该接口的需求须另核对实际状态和期望正文摘要，不能仅据 `backend.http.status=passed` 宣称该需求通过。

### 声明式沙箱工具与 Compose 预检（`named-r3`）

新建开发 Session 默认采用全量原生记名协议 `named-r3`（27 个记名工具，含 `workspace_status`），且工作区读/检工具均在数据库短事务外执行磁盘读取并在释放锁后二次复核 Run 与 binding；在守住“无宿主 shell / 无控制面与秘密直连 / 正式验收独立隔离”的前提下开放以下声明式与容器内自测工具（项目可通过根目录 `cloudhelm.project.json` 覆盖默认 `REFERENCE_NOTES_DESCRIPTOR`，并联动构建输入可变路径校验与 `release_recipe.compile_release_runtime`）：

|工具|安全边界与能力|
|---|---|
|`workspace_run_test` / `workspace_run_lint`|按 `ProjectDescriptor` 声明的测试套件（`pytest`/`unittest`/`vitest`/`npm_test`；默认参照描述符同时内置 `backend.unittest` 与 `backend.pytest`，`pytest` 自动追加 `-p no:cacheprovider -o cache_dir=/tmp/.pytest_cache` 适配只读挂载）与静态检查（`python_syntax`/`ruff`/`mypy`/`tsc`/`eslint`）在已隔离 `ready` 开发容器内直传 argv 执行；禁止 shell 元字符与路径越界，容器缺工具/缺模块时附带 `diagnostic_hint`|
|`workspace_http_probe`|向 `ProjectDescriptor` 声明的本环境内部服务发起受限 HTTP 调试请求（禁止跨主机/外网、禁用 `Host`/`Authorization`/`Cookie` 注入、响应 ≤ 8KiB 并脱敏）|
|`sandbox_exec`|仅限在已隔离 `ready` 开发容器内（断网、非 root `1000:1000`、只读根、无 Docker socket/秘密挂载、cgroup 硬限、最长 30 秒）以白名单 argv 直传执行诊断/工程命令；严格拦截 `sh`/`bash`/`curl`/`docker`/`sudo`、路径穿越、秘密路径和 `pip`/`npm` 联网装包，执行前后核验 `manifest_digest` 未变且输出截断脱敏。结果均标记 `evidence_scope="developer_self_check_only"`|
|`compose_validate`|只读预检工作区 Compose 文件或草稿文本，支持扩充后的 r2 安全子集（`depends_on`、`read_only`、`tmpfs`、资源硬限、非 root `user`、只读内联 `configs`、有界 `logging`、五类类型化参数与受控 `${VAR}`），返回带字段路径和受控改写建议的结构化诊断|
|`workspace_dependency_plan`|只读检查项目声明的依赖清单与锁文件摘要，引导通过受控离线缓存刷新流程更新依赖，避免在断网沙箱内盲跑包安装|

## 有界开发循环

A09 复用同一个 PydanticAI `Agent.run` 和现有 Gateway 路由推进开发，不建立额外调度器或循环状态机。新建开发 Session 使用 `instruction_revision=agent-r2`；明确读取需求与调用关系、最小修改和 diff、刷新环境绑定、必要检查、按实际失败修复，以及固定候选后构建/读结果的顺序。工具未获授予时不能因指令获得权限。模型文字不代替执行结果，开发检查不产生正式验收结论。

`RunPolicy.max_no_progress_calls` 默认 2，范围 2～16，随 Run 固定。相同工具、参数和已见反馈连续重复两次（包括首次共三次）时停止；`workspace.check` 的判定排除本次起止时间及其派生 evidence_digest，保留源码、方法、退出码和具体失败等变化。原结果完整摘要仍保留。该阈值按单 Run 计算，与时限、费用和输出上限以先触发者为准。

B04 对 `query_operation` 按原 Operation、业务状态、执行状态和已登记结果判重。仅查询时生成的 `observed_at` 不算新增反馈；新的确认状态或登记证据仍可推动本轮。原时间戳继续保存在工具回执和 SDK 历史中，交接仍引用完整回执摘要。后续工作依赖结果时，使用 `await_operation` 按需等待。

开发输出 `DevelopmentHandoff` 包含 `reason`、`summary`、`next_action`，以及仅 `candidate_ready` 必填的 `candidate_operation_id`：

|原因|保存及后续行为|
|---|---|
|`candidate_ready`|回查原候选操作的当前主体/工作项、实际注册回执、当前 workspace binding 及同一 InputSet/控制/输入修订；准确 snapshot 和输入引用写入交接。返回 `submitted` 及指向本 Run 持久交接正文的 delivery 引用；不表示独立验证、审查或 Task 完成|
|`human_decision_required`|保存具体问题、对象/版本、影响和下一步，Session paused；真实决定后才可按当前授权新建 Run，未实现人类决策自动唤醒|
|`no_progress` 或运行时 `agent_no_progress`|保存重复次数、阈值及最近反馈摘要，Session paused；先定位实际阻塞再由有权者安排下一 Run|
|`continue_required` 或输出上限|保存当前进展和实际原因，以既有 continue_required 交接，不自动入队普通继续 Run 或自行扩额|
|预算、权限、超时或未知失败|保留准确固定原因、请求身份、费用占账及实际 SDK 历史，Session paused；超时不证明 HTTP 或物理操作已停止，先按原身份核对。不可恢复错误仍保留 failed，不改成候选成功|

每次真实 HTTP 尝试前仍经过请求记录和当前门禁，普通工具也保留原准入；无进展在下一次请求前停止。延迟工具仍提交 `waiting_condition`，由原 Operation 结果事务触发新 Run，并校验原 tool-call ID；不使用模型轮询推进。交接只额外保存最近 4 条工具名、调用 ID 和结果摘要，实际正文沿原 SDK 历史保存。

时间或输出用量到限时保存已实际捕获的 SDK 新消息；未知错误同样携带已有消息归档，不伪造完整模型响应或 tool return。A11 实测完整工程历史会超过原 128KiB，当前软件将 SDK 历史及数据库约束固定为 256KiB（Run 结果 16KiB），并内置确定性、引用保留的历史压缩与自动 Epoch 递进（`modules/agent_runtime/compaction.py`，软阈值 196 KiB / 硬上限 256 KiB）：仅在落库前超软阈值时将较早轮次折叠为带 `cloudhelm_history_compaction_v1` 标记的确定性摘要消息（保留关键文件路径、Operation/Candidate/Report ID 与工具计数，不额外调用模型总结）并推进 `epoch_id`（同族 `:e1`/`:e2`），时间线查询继续兼容压缩前后的历史切片。输出、时限和预算在运行时不会自行扩额。旧 `agent-r1` 保持原文本输出，停止时同样记录原因；原 Run 缺新增字段且原请求也未显式传入时按原字段形状核对摘要，同参返回原身份，异正文拒绝。既有 Session 不能切换 r1/r2，须新建 Session。



内部方法保留 `AgentRuntimeApplication.start`，A10 从既有 Task 页面经同事务注册接入 A09；定向方法与边界分别见 [A09 记录](../acceptance/p2/p2-1-a09.md)及 [A10 记录](../acceptance/p2/p2-1-a10.md)。真实模型工程循环由 A11 取证。

## 请求结果与费用核对

传输层在每次实际 HTTP 尝试前取得 `request_record_id`，完整读取响应后立即交 `RuntimeBilling.record` 记录安全的供应商响应/请求身份、实际模型、服务档位及 usage；模型修复或重试的每个 HTTP 请求分别记录。失败/取消响应也保留其中实际提供的 usage，连接中断或没有字段时仍未知。落账失败阻断当前调用，不把该失败作为网络错误自动重发。

原请求的正文摘要、顺序和预留不可变，关联结果按修订追加，同请求相同结果幂等。计价原则沿用 [P0 决定](../decisions/p0/admitted-runtime.md)：`default` 映射 Standard，全球文本与自定义函数没有供应商托管工具收费；金额使用 `Decimal`，绑定官方价格修订。价格修订 r2 于 2026-11-28 取自官方定价页、两个模型页和提示缓存指南，缓存写入按默认 30 分钟期限的费率计。响应的模型名须与 Run 固定的模型一致。输入总量、缓存读取、缓存写入、输出及适用模型/档位缺少必要字段时，总计算金额保持 null；不从缺失的缓存字段推定 0。兼容提供方的独立账单只有同时提供金额、币种和账单证据才保存。r1 快照保留给按它计价的历史记录。

[价格修订 r3](../../packages/contracts/p0/official-model-prices-r3.json)只给受控请求的已观察 `gpt-6.2-sol / ultrafast` 响应套用全球促销费率，须有供应商请求和响应两个 ID，按原请求登记时间（UTC）选择费率。非适用窗口或档位保持未知。预留仍取 r2，SDK 仍请求 `default`。已有 r2 结果仅在原响应身份和档位已登记、原计算金额未知且补齐后可计算总额时，允许经授权核对追加 r3；原结果和独立账单均保留。

供应商重复发送 `x-request-id` 时，HTTP 边界按响应顺序取第一个逗号分隔的标识，避免 HTTP 客户端合并多个头后污染单标识字段；内部允许字符及长度校验继续执行，`provider_response_id` 和实际 usage 独立保留。

准入实时汇总已知费用及未知预留；未知时较小账单不释放预留，较大 USD 账单继续占账。真实 usage/金额超过预登记上限仍保存事实并阻断 Task 后续模型和工具准入。

迟到核对使用 `await RuntimeBilling(engine).reconcile(request_record_id, result, actor=..., scope=ModelUsageScope(...), evidence_ref=...)`。scope 绑定原 Task/Session/Run 和当前控制、输入有效性及权限修订；核对重新授权，相同事实/证据幂等，异身份、陈旧 scope、冲突 usage 或证据拒绝。Task 取消后仍可在当前授权下归档费用，不能借此恢复普通推进。

## 长工具提交和等待

当前长操作支持当前 Task/工作项、同一授权主体的 Workspace 物化、文件变更及开发环境准备/控制；需要已登记的产品输入、工作区与当前 `workspace.write` 权限。`task.read({})` 返回当前工作项的 `workspace_id`，没有工作区时为 null。通过现有 `dispatch_tool(name, arguments)` 使用：

|动作|参数|结果|
|---|---|---|
|`submit_operation`|`{"workspace_id":"..."}`|复用 P1 应用事务及执行入队，返回原 `operation_id`、摘要、accepted、查询/等待引用；按原 Run + tool-call ID 去重|
|`query_operation`|`{"operation_id":"..."}`|有界状态及 UTC 观察时间；未登记最终回执时为 unknown|
|`await_operation`|`{"operation_id":"..."}`|已有回执直接返回原结果；否则结束当前 Run，原子保存历史与关联原 tool-call ID 的 WaitCondition|

提交与等待各自独立调用，长动作每批仅允许一条；混入其它调用时，在任何工具副作用之前要求模型拆批。短查询批次最多 8 条，每次真实模型请求仍受时长、输出上限、费用预算和无进展门禁约束。accepted 工具返回保留提交语义，不在物理完成后覆写为产物。

物化、文件变更及环境最终回执落库与等待唤醒共用事务；结果早于等待登记时，登记事务重新检查原操作。等待结果已到、当前权限和 Task/输入修订允许、Session 无活动 Run 时，以等待身份唯一派生新 Run/workflow 并事务入队。重复通知不新增 Run；Session 已有活动 Run 时保留等待，在其结束后再检查。unknown 保留等待，暂停、取消、完成或失效输入不自动续接。续接载入完整的已确认工具结果，匹配原调用 ID，使用已保存的 SDK 历史；不额外拼接新 prompt，不发送模型轮询请求。

提交后可以继续不依赖当前操作结果的工作；真正调用 await 后，该 Session 的未配对调用须由对应结果续接，普通新 Run 在模型出站前拒绝。当前未开放跨历史分叉合并、其它领域长工具或长期自动超时维护。P1 原物化回执登记仍要求原主体现有 `workspace.write`，撤权后需按原 P1 受控结果核对入口处理；本包不绕过该权限边界。

## 恢复与结果

DBOS workflow/step 只接收 `run_id`，返回有界状态、历史引用和最近至多 12 笔请求的 ID；完整记录按 `run_id` 在请求账本核对。合法完整 SDK 历史保存在有界业务历史表，摘要使用固定排序的 UTF-8 JSON；模型凭据只存在当前请求的内存。失败不把原 provider 异常或部分消息交给 DBOS。

SDK 内部只返回新增历史消息，错误只传安全码；请求身份及费用占账由持久请求表读取，传输层逐请求核对准入。能力范围以本页能力表和对应实际限制为准，不另维护无人消费的能力描述对象。

恢复沿原 Run/workflow。已提交 Run 结果时返回原结果，不重新请求或再次创建续接；已有实际请求记录而 step 检查点和完整协议历史缺失时，先沿原请求核对费用并停止自动重发。费用已知不证明丢失的模型输出已经恢复。新 Run 和切换 epoch 的新请求仍使用同一传输门禁，本次不开放自动历史压缩调度或写工具重放。

Run 成功只表示本次有界推进保存，返回 `continue_required`，不完成 Task。执行期间 Task 取消、终态或输入失效关闭新请求/工具；晚到结果只保存需复核事实。Task 控制读取实际 Run 边界和未知费用，不把技术成功当业务完成。

Runtime 历史数据库边界在 `0019_p2_history_limit`（线性承接 `0018_p2_agent_environment` 和 `0017_p2_agent_entry`）固定为 256KiB：0018 使 worker 可沿现有 Gateway 登记开发环境/操作及推进 `environment_revision`，业务授权仍由原命令处理器检查。当前软件版本见 [pyproject.toml](../../pyproject.toml)，新库迁移 head 及后续迁移（含 `0020`～`0023`）见 [Hub 初始化说明](p1-hub.md#2-受控数据库初始化)。DBOS 应用继续为 `cloudhelm-hub/0.7.0`，workflow/step 顺序不变，等待续接由结果事务入队。旧安装仍不会由 initialize 自动升级；固定旧快照的受限维护入口继续固定在 `0011`，保持 recovery_required，不能直接运行新 Runtime。
