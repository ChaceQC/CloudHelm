# CloudHelm Agent Harness 与对话式工作台改造计划

> 创建日期：2026-12-28（Asia/Shanghai）
> 基准状态：`0.35.0` · `hub-api-r39` · 迁移头 `0003_user_login_and_pairing` · 总体设计 `v4.13`
> 执行分支：`dev`

## 一、改造目标

把 CloudHelm 的 Agent 运行时和桌面端开发界面彻底改成现代 Coding Harness 形态，直接替换旧的静态分工和单轮回放设计，不保留旧兼容分支：

1. **去掉单 / 多 Agent 模式**：删掉任务和项目的单/多模式选择、只读 `coordinator` 和静态 `WorkPlan`。每个任务直接从一条主会话开始，由主 Agent 自己决定直接改代码，还是动态拉起多个并行子 Agent。写代码子 Agent 用独立隔离工作区和分支、干完合并回主工作区；只读子 Agent 共享只读视角。
2. **运行时随时插话（引导 / 排队）**：Agent 跑的过程中随时可以发 `human_message`：
   - **引导（`steer`）**：在当前工具返回后立刻注入上下文纠偏；可选打断当前输出流立即生效。
   - **排队（`queue`）**：先放进待发列表（可编辑、删除、转成引导），等当前执行停下后在同一会话里自动接着跑。
3. **全对话支持 Markdown 渲染**：Agent 正文、思考过程、用户消息、子 Agent 摘要、验收与交接卡片全部用 GFM Markdown + 代码语法高亮渲染。
4. **工具调用完整展示输入和输出**：只做密钥和敏感路径脱敏，不再屏蔽代码内容和截断命令输出。改文件直接显示红绿 Diff，跑命令显示完整参数和 `stdout`/`stderr`，读文件和搜索显示代码片段与命中结果。
5. **持久连续会话 + 多 Agent 真正并行 + 三栏对话工作台**：
   - 每个 Agent 一条持续会话走到底，自然回复停下等用户输入，继续聊直接携带原上下文，不再每停一次就切新轮次或开新会话。
   - Worker `models` 队列默认并发放开（不再默认串行），主会话与多个子 Agent 同时运行。
   - 桌面端任务页重构成三栏对话式工作台（左：任务与已收尾折叠栏；中：新建空态居中大输入框 / 连续对话流 + 底部常驻输入栏；右：可折叠的代码改动、验收与预算面板）。
6. **实时显示当前上下文长度、上下文占比与 TPS**：
   - 在对话底部状态行和右侧面板实时展示当前会话的上下文 Token 数、相对模型 `context_window_tokens` 的占用百分比，以及流式与请求完成后的输出 TPS（tokens/s）。
7. **全面重写和优化系统提示词**：
   - 删掉旧的工单式套话、静态分工规则和 `DevelopmentHandoff` 强制结单指令，重写为现代 Coding Agent 风格的精简提示词；用户发的消息直接以自然文本进入对话历史，不再套 JSON 信封。

---

## 二、真实部署环境与 LLM 凭据位置

后续联调、真模型实测和三端部署验证统一使用以下环境：

| 角色 | 部署位置 | 连接与运行说明 |
| --- | --- | --- |
| **Hub 服务端** | `root@10.8.0.88` | SSH 私钥路径：`E:\文件\id_ed25519`；运行 PostgreSQL 16、Hub API、Hub Worker、Dev Runner / ResourceHost、HTTPS 反向代理与 `/runner/v1`、`/remote/v1` 通道 |
| **远端部署节点** | `root@10.8.0.4` | SSH 私钥路径：`E:\文件\id_ed25519_10_8_0_4`；运行 Remote Agent 及目标业务应用容器环境 |
| **Desktop 客户端** | 本机 Windows | 本地编译运行原生 Tauri 桌面窗口，通过 HTTPS 连接 `10.8.0.88` 的 Hub API |
| **真实 LLM 配置** | `school-docs/key.json` | 存放真实调用所需的 `url`、`key`、`model` 三个字段；`school-docs/` 已被 `.gitignore` 忽略，**严禁将明文密钥写入任何代码、文档、测试或 Git 提交**。联调时从该文件读取后通过 Hub 模型配置加密接口或 Desktop「模型配置」录入 |

---

## 三、Agent Harness 架构与核心设计

### 3.1 Harness 五层架构

整体拆成 5 层，职责单一，直接替换旧的 `agent.run()` 黑盒与静态分工流程：

```mermaid
flowchart TB
    subgraph L5["5. 事件流与前端同步层 (agent-session-stream-r1)"]
        UI["Desktop 三栏对话工作台"]
        SSE["会话级 SSE + 时间线 + 工具完整 IO 接口"]
    end

    subgraph L1["1. 会话树与输入队列层 (PostgreSQL + NOTIFY)"]
        TREE["AgentSession 树\n主会话 / 写子Agent / 只读子Agent"]
        INBOX["agent_session_inputs (steer / queue)\ncloudhelm_agent_inputs 实时唤醒"]
        STORE["agent_session_turns / agent_tool_io / agent_histories"]
    end

    subgraph L2["2. 步进执行引擎层 (harness_loop.py · models 并发队列默认 4)"]
        LOOP["外层 Turn Loop + 内层 agent.iter() 步进循环\n准入检查 → 流式推理 → 工具并发 → 步间 steer 注入 → 结尾 queue 衔接"]
        METRICS["ObservedSSEStream 实时指标\ncontext_tokens / 上下文占比 / ttft_ms / output_tps"]
    end

    subgraph L3["3. 上下文与提示词管线 (context.py + compaction.py)"]
        CTX["稳定缓存前缀(角色提示词+AGENTS.md+仓库概览) +\n原生对话增量 + 80% 阈值自动压缩"]
    end

    subgraph L4["4. 工具注册表与隔离执行层 (tool_gateway + subagents.py)"]
        TOOLS["只读并发组 | 同步编辑组 | 沙箱验证组 | 子Agent编排组 | 交付联网组\n统一中间件: 权限路径校验 → 执行 → 密钥脱敏 → tool_io 落盘 → 错误线索"]
        ISO["隔离开发工作区/分支 + 断网沙箱容器"]
    end

    UI <--> SSE
    SSE <--> TREE
    SSE <--> INBOX
    SSE <--> STORE
    INBOX -- "pg_notify 唤醒" --> LOOP
    TREE --> LOOP
    LOOP <--> CTX
    LOOP --> METRICS
    METRICS --> STORE
    LOOP <--> TOOLS
    TOOLS --> ISO
    TOOLS -- "agent_spawn / send / wait" --> TREE
```

**五层职责分工**：
1. **会话树与输入队列层**：以 `AgentSession` 为一等对象组成主/子会话树，配合 `agent_session_inputs`（引导/排队消息）、`agent_session_turns`（展示归档）和 `agent_tool_io`（脱敏工具完整 IO）。每个会话维护独立历史和上下文指标，互不阻塞。
2. **步进执行引擎层（`modules/agent_runtime/harness_loop.py`）**：
   - 外层 **Turn Loop** 负责承接队列消息，同一协程内连续消费；
   - 内层用 PydanticAI `agent.iter()` 分步驱动：每步开始前短事务核对权限/取消/预算 → 流式推理（监听取消和立即打断引导信号）→ 工具执行 → 步间钩子（注入 `steer`、按需触发上下文压缩、检测死循环并提示纠偏）→ 结束钩子（检查 `queue` 自动衔接，或进入 `waiting_input` / `waiting_external`）。
3. **上下文与提示词管线（`context.py` + `compaction.py`）**：
   - 稳定前缀（角色系统提示词 + `AGENTS.md` + 初始目录树）不含动态时间戳和版本号，保持高 Prompt Cache 命中率；
   - 用户输入、模型回复、工具结果、运行中引导全部以原生消息顺次追加，不再包 JSON 信封；
   - 当历史接近 `context_window_tokens` 的 80% 或 256 KiB 存储上限时，原地压缩发给模型的历史（`agent_session_turns` 里的展示记录不受影响）。
4. **工具注册表与隔离执行层（`modules/tool_gateway/` + `subagents.py`）**：
   - 工具按五组声明（只读并发、同步编辑、沙箱验证、子 Agent 编排、交付联网），一次声明同时生成模型 Schema、并发策略和前端 `display_kind`；
   - 所有调用走统一中间件链：`权限与路径校验 → 执行 → 凭据与敏感路径脱敏 → 写入 agent_tool_io 与预览帧 → 失败附加现场线索`。
5. **事件流与前端同步层（`session_timeline.py` + `routes_agent.py`）**：
   - 通过单一会话级 SSE（`agent-session-stream-r1`）推送 `thinking_delta`、`text_delta`、`tool_call`、`tool_result`、`user_message`、`input_queue`、`subagent`、`metrics` 与 `status` 帧；由 `cloudhelm_agent_stream` 与 `cloudhelm_agent_inputs` 两个 PostgreSQL 频道实时驱动，空闲不占数据库连接。

### 3.2 持久连续会话（不再按 Run 拆碎）

- **对外只有会话（`AgentSession`）**：主会话 `parent_session_id = NULL`，子 Agent 会话指向派发它的会话。`AgentRun` 退回内部，只做单次 Worker 调度和账单记录，前端不再按 Run 切分「第 1 轮 / 第 2 轮」。
- **自然停下等用户**：主 Agent 和子 Agent 都可以直接输出普通 Markdown 回复停在 `waiting_input` 状态，不需要每次停顿都硬凑一个 `DevelopmentHandoff` 结构体；等用户发下一句话时，直接在同一个 `session_id` 上带着已有 `committed_history` 继续执行。
- **允许同会话切模型**：用户随时可以在底部输入框切换模型、推理强度或服务档位，每次请求按当下模型配置独立计费，不用另开新会话。
- **完整历史不丢失**：新增 `agent_session_turns` 按会话顺序记录用户消息、Agent 正文、思考、工具引用和子 Agent 事件；同时提供会话级 SSE 流（`agent-session-stream-r1`），跨批次自动衔接，前端对打开的会话只需维护一条流订阅。

### 3.3 运行时插话：引导（`steer`）与排队（`queue`）

- 新增 `cloudhelm.agent_session_inputs` 表，保存 `mode`（`steer` | `queue`）、`interrupt_streaming`、`content`、`model_override_json` 和 `state`（`pending` | `injected` | `consumed` | `cancelled`）。
- 新增 PostgreSQL 频道 `cloudhelm_agent_inputs`，API 写入或修改输入时触发 `pg_notify`，Worker 实时感知。
- `modules/agent_runtime/sdk.py` 改用 PydanticAI 的 `async with agent.iter(...) as run:` 步进执行：
  - **引导（`steer`）**：每次工具返回、进入下一个模型请求前，取出待处理的 `steer` 消息作为新 `UserPromptPart` 注入历史并推给前端，下一次模型请求立刻看到。如果勾选了 `interrupt_streaming=true`，且当前没有正在执行的工具，直接中断当前流式输出，保留已完成的历史，马上带着新引导进入下一步。
  - **排队（`queue`）**：前端在输入框上方列出待发消息，支持编辑、删除、一键改成引导。当前执行自然停下前，直接取出排队消息在同一协程里继续跑；如果刚好在收尾后才写入，收尾事务直接再排一次延续执行。

### 3.4 主会话动态子 Agent 与并行执行

主会话工具集升级为 `named-r7`，保留现有读写、编辑、沙箱、候选与构建工具，直接加入 6 个子 Agent 工具（由 `modules/agent_runtime/subagents.py` 实现）：

| 工具名 | 动作名 | 只读 | 作用 |
| --- | --- | --- | --- |
| `agent_spawn` | `subagent.spawn` | 否 | 派生子 Agent，传 `title`、`goal`、`access_mode`（`write_isolated` \| `read_only`）、可选 `writable_globs`、`base_from`（`task_base` \| `parent_current`）、可选 `model_name`/`reasoning_effort`。写代码子 Agent 创建独立隔离工作区/分支，只读子 Agent 共享只读视角，立刻入队 `models` 并行执行 |
| `agent_send` | `subagent.send` | 否 | 给运行中或空闲的子会话继续发消息（支持 `steer` / `queue`），复用同一个子会话上下文 |
| `agent_status` | `subagent.status` | 是 | 查看所有子会话状态、当前在跑的工具、改动文件清单和消耗 |
| `agent_wait` | `subagent.wait` | 否 | 等待指定子会话列表完成当前阶段（`all` 或 `any`）；未完成时挂起主会话，满足后自动唤醒带回结果 |
| `agent_integrate` | `subagent.integrate` | 否 | 把指定写代码子 Agent 的隔离工作区改动用 Git 三方合并回主工作区；无冲突直接落盘返回改动统计，有冲突返回冲突文件和片段让主 Agent 解决 |
| `agent_cancel` | `subagent.cancel` | 否 | 停止指定子会话并释放工作区锁 |

Worker 并发改造：
- 删掉 `--experimental-parallel-models`，新增 `CLOUDHELM_WORKER_MODEL_CONCURRENCY`（默认 `4`，范围 `1～16`），`DBOS.register_queue("models", ...)` 直接按该值并发，同步放大 `_executor_threads`。

### 3.5 工具完整输入与输出展示

- `modules/agent_runtime/tool_summaries.py` 删掉对 `content`、`content_utf8`、`old_text`、`new_text`、`edits`、`stdout`、`stderr`、`message` 等业务字段的屏蔽和 6 行强截断；只保留凭据黑名单（API Key、Token、密码、Cookie、`Authorization`、私钥）和敏感路径过滤。
- 新增 `cloudhelm.agent_tool_io` 表，保存每次工具调用脱敏后的 `arguments_json`、`output_json`（各上限 64 KiB）和 `display_kind`（`diff` | `terminal` | `code` | `search` | `subagent` | `json`）。
- 流式推送带可读预览和 `has_full_io` 标记；小内容直接展开，大内容点「展开全部」调 `GET /api/tasks/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}` 加载。
- 前端按工具类型定制展示：
  - `workspace_apply_patch` / `workspace_create_file` / `workspace_delete_file`：红绿行内 Diff；
  - `sandbox_exec` / `workspace_run_test` / `workspace_run_lint`：完整命令、退出码、耗时、`stdout`/`stderr` 终端框；
  - `workspace_read_file` / `workspace_search`：文件路径、行号与语法高亮代码/搜索命中；
  - `agent_*` 工具：内嵌可点击的子 Agent 实时进度卡。

### 3.6 上下文长度、上下文占比与 TPS 指标

- **数据来源**：模型配置表里的 `CustomModelSpec.context_window_tokens` 已经记录了每个模型的上下文窗口上限。
- **后端采集（`modules/agent_runtime/sdk_transport.py` & `stream_store.py`）**：
  - `ObservedSSEStream` 在收到首个思考或正文内容分片时记录 `first_token_at`，流结束时计算并写入 `ttft_ms`（首字耗时）、`generation_ms`（首字到流结束耗时）与 `output_tps`（`output_tokens / (generation_ms / 1000)`，无有效 `generation_ms` 时按 `latency_ms` 计算）。
  - 流式输出期间通过会话 SSE 定期推送当前请求指标帧（含当前上下文长度、模型窗口上限与实时生成速率）；每次模型请求结束后，下发精确的 `context_tokens`（最近一次请求实测 `input_tokens + output_tokens`）、`context_window_tokens`、`context_usage_ratio`（`context_tokens / context_window_tokens`）和精确 `output_tps`，并同步写入会话最新指标供刷新后直接读取。
- **前端展示**：
  - 底部输入框工具栏常驻紧凑指标（例如 `42.6k / 128k (33%) · 68.4 tok/s`），悬停显示输入/缓存/输出明细与首字耗时；
  - 右侧面板进度条区直观展示上下文占比条（高占用时换色提醒）与实时/本轮平均 TPS。

### 3.7 优化系统提示词与上下文拼装

彻底重写 `modules/agent_runtime/context.py` 里的提示词和上下文拼装逻辑（同时删除 `COORDINATOR_INSTRUCTIONS`）：

- **按实际角色拆成四份简洁提示词**：
  - **主会话（`PRIMARY_AGENT_INSTRUCTIONS`）**：
    - 先读后改，读文件/搜代码尽量在一轮内并行批量调用，减少无效来回；
    - 小改动自己直接做完并自测；遇到多模块并行开发、大范围调研或独立代码审查时，自主调用 `agent_spawn` 并行推进（写代码选 `write_isolated` 并划清 `writable_globs`，查代码/审查选 `read_only`），完成后用 `agent_integrate` 合并并验证；需要子 Agent 继续补改时直接 `agent_send` 复用同一子会话；
    - 收到用户运行中插话（`steer`）时立即调整后续方案；需求有歧义时直接用简洁中文提问等用户回复，不乱猜；
    - 结束一轮时用清晰自然的 Markdown 直接汇报改了什么、验证结果和下一步，不复述工具流水账；明确要提交交付时调 `workspace_submit_candidate` 冻结候选。
  - **写代码子 Agent（`SUBAGENT_WRITE_INSTRUCTIONS`）**：专注主会话分配的目标与可写目录，在隔离工作区独立修改并自测，最后简明汇报改动文件、核心变更与验证结果（不再调用 `agent_spawn`）。
  - **只读子 Agent（`SUBAGENT_READONLY_INSTRUCTIONS`）**：并发读取源码、差异和日志，直接输出带精确文件路径与行号的结论。
  - **验收 / 审查 / 故障 / 部署分析提示词**：同步去掉防御套话和冗余格式重复，只保留清晰目标、工具分工和输出要求。
- **去掉用户消息的 JSON 信封**：
  - 首轮需求、后续追问、`steer` 引导和 `queue` 排队消息全部直接以纯文本 `UserPromptPart` 写入历史，不再包进 `{"continuation": true, "human_guidance": {"message": ...}}`；
  - 静态系统提示词 + 仓库 `AGENTS.md` + 初始仓库概览作为稳定前缀不放动态字段（保持高 Prompt Cache 命中率），只有人工改过代码、返工或子 Agent 返回时才在末尾追加一条简短系统变更提示。

### 3.8 全对话 Markdown 与桌面端三栏工作台

- **UI 与 UX 基准**：桌面端遵循 [Apple Human Interface Guidelines](https://developer.apple.com/cn/design/human-interface-guidelines)，编码前先定好三栏布局、色彩、字体与组件交互规范（见步骤五）。
- **Markdown**：`apps/desktop` 引入 `react-markdown`、`remark-gfm`、`prism-react-renderer` 替换手写解析器，支持完整 GFM、代码块深浅色语法高亮、复制按钮、流式未闭合代码块容错和安全外链打开，应用到对话里所有文本块。
- **三栏布局**：
  - **左侧栏**：搜索框 + 新建按钮；上方显示进行中/等待输入的任务（状态点、标题、时间、改动统计 `+N -M`、子 Agent 数量）；下方折叠「已收尾（数量）」；底部保留「发布与环境」「故障」「设置」。
  - **中间主舞台**：
    - 点新建时：居中大标题「要在 `<项目名>` 中构建什么？」+ 居中大输入框（下方轻选仓库/分支、模型、推理强度、预算、高级选项），发一句话一步建任务并开跑。
    - 选中任务时：顶部在有子 Agent 时显示轨道切换条（主会话 / 各子 Agent）；中部是一整条连续对话流（验收/人测/审批以卡片内嵌流中）；底部是常驻输入框（空闲直接发送续聊，运行中可切「引导 / 排队」发送或点停止，底部附当前上下文长度、占比与 TPS，上方显示可编辑/删除/转引导的排队消息条）。
  - **右侧面板（可折叠）**：代码改动统计与 Diff/人工接管入口、当前分支与合并队列入口、开发→验收→合入→发布进度、预算进度条、上下文占比条、TPS 与并发数。
  - **专家运维**：顶栏切到专家模式后，可展开底层请求耗时、Token/缓存账单、Operation ID 与同步事件。

---

## 四、数据库与接口变更清单

### 4.1 Alembic 迁移（`0004_agent_harness_threads.py`）

基于 `0003_user_login_and_pairing` 线性升级：

| 表 | 变更 |
| --- | --- |
| `cloudhelm.agent_sessions` | 新增 `parent_session_id`（自引用外键 + 索引）、`session_kind`（`primary \| subagent_write \| subagent_readonly \| specialist`）、`title`、`last_activity_at`、`last_context_tokens`、`last_context_window_tokens`、`last_output_tps`；`state` 更新为 `idle \| queued \| running \| waiting_input \| waiting_external \| paused \| failed \| completed` |
| `cloudhelm.agent_session_inputs` | 新建：存储 `steer`/`queue` 消息、打断标记、可选模型覆盖与消费状态，建索引 `(session_id, state, created_at, input_id)` |
| `cloudhelm.agent_tool_io` | 新建：按 `(session_id, tool_call_id)` 存脱敏后的完整入参/输出 JSON 与 `display_kind`，按 `created_at` 建索引供清理 |
| `cloudhelm.agent_session_turns` | 新建：按 `(session_id, turn_seq)` 存连续对话归档项 |
| `cloudhelm.tasks` | **直接删除** `collaboration_mode` 列 |
| `cloudhelm.projects` | **直接删除** `default_collaboration_mode` 列 |
| `cloudhelm.interface_change_proposals` / `interface_change_notices` | **直接删除**（不再使用静态分工提案表） |
| `cloudhelm.agent_messages` | **直接删除**（改由主会话 `agent_send` / `agent_wait` 直接驱动） |

同步更新 `database/permissions.py` 新表授权与 `database/tables.py` 的 `BUSINESS_REVISION`。

### 4.2 公开接口变更（`hub-api-r39` → `hub-api-r40`）

**新增 / 替换接口**：
- `GET /api/tasks/{task_id}/agent-sessions/{session_id}/timeline`：分页读取会话完整对话记录；
- `GET /api/tasks/{task_id}/agent-sessions/{session_id}/stream`：会话级持续 SSE（`agent-session-stream-r1`）；
- `POST /api/tasks/{task_id}/agent-sessions/{session_id}/messages`：统一发消息（空闲续聊，运行中按 `mode=steer|queue` 插入）；
- `PATCH /api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}`：编辑排队消息或原地转为 `steer`；
- `DELETE /api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}`：撤回排队消息；
- `GET /api/tasks/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}`：读取单次工具调用的完整脱敏入参和输出；
- `POST /api/tasks/{task_id}/agent-sessions/{session_id}/stop`：停止该会话当前执行。

**直接删除的旧接口**：
- `POST /api/tasks/{task_id}/work-plan`、`work-plan/expand`、`work-plan/consolidate`、`work-plan/transfer`、`work-plan/revise`、`work-plan/compose`；
- `GET /api/tasks/{task_id}/interface-proposals`、`POST /api/tasks/{task_id}/interface-proposals/{proposal_id}/resolve`；
- `GET /api/tasks/{task_id}/agent-runs/{run_id}/stream`（统一换成会话级流）；
- `POST /api/tasks/{task_id}/agent-runs` 与 `POST /api/tasks/{task_id}/agent-runs/{run_id}/cancel`（统一换成 `/agent-sessions/{session_id}/messages` 与 `/stop`）。

---

## 五、具体执行步骤

分 7 步推进，每步改完就跑对应测试并提交到 `dev`。

---

### 步骤一：同步设计文档、数据库迁移与契约模型

**做什么**：
1. 升级总体设计书（`v4.14`）与 `docs/design/`（`v4.14.0`），更新 D01（删静态单/多模式与 `coordinator`，写清动态子 Agent 与连续会话）、D02（并发 `models` 队列与步进循环）、D05（工具 IO 脱敏展示）。
2. 编写 `database/migrations/versions/0004_agent_harness_threads.py`（建 3 张新表、扩 `agent_sessions`、删 `collaboration_mode` / `default_collaboration_mode` / 旧提案与消息表），同步更新 `database/tables.py`、`database/permissions.py`、`modules/agent_runtime/tables.py`、`modules/tasks/tables.py`、`modules/projects/tables.py`。
3. 契约改造：
   - 新增 `packages/contracts/agent/subagents.py`；
   - 更新 `packages/contracts/agent/sessions.py`、`turns.py`、`tool_protocol.py`（`named-r7`、`agent-session-stream-r1`、会话输入/时间线/工具 IO 契约）；
   - 从 `packages/contracts/tasks/requests.py`、`results.py`、`projects/settings.py`、`queries/inbox.py`、`deployments/requests.py`、`operations/repair.py` 删除 `collaboration_mode` 与 `default_collaboration_mode`。

**直接删除**：
- `packages/contracts/tasks/work_plan.py`、`packages/contracts/tasks/proposals.py`、`packages/contracts/tasks/messages.py`；
- `packages/contracts/agent/turns.py` 与 `tool_protocol.py` 中的 `NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION`、`CoordinatorHandoff` 与 `DevelopmentHandoff`；
- `modules/tasks/proposal_tables.py`、`modules/tasks/interface_proposals.py` 与 `modules/agent_runtime/coordinator.py`、`proposals.py`、`inbox.py`、`peer_diff.py`。

**验收**：
- `tests.contracts.database_migrations`、`tests.contracts.rules`、`tests.contracts.architecture_boundaries`、`tests.contracts.docs_consistency` 全通过；
- `tests.integration.database.init_and_roles` 与 `tests.integration.database.incremental_migration` 全通过。

---

### 步骤二：改造 Worker 并发与步进执行循环（连续会话 + 引导/排队）

**做什么**：
1. `services/hub-worker/runtime.py` 与 `__main__.py`：新增 `CLOUDHELM_WORKER_MODEL_CONCURRENCY`（默认 `4`），Worker 启动时初始化共享 `PostgresNotificationHub` 订阅 `cloudhelm_agent_inputs`。
2. `database/notifications.py`：新增 `AGENT_INPUTS_CHANNEL`。
3. 新建 `modules/agent_runtime/session_inputs.py`：实现发消息、编辑排队、撤回排队、排队转引导、步间拉取 `steer` 与结尾拉取 `queue` 的事务方法。
4. 新建 `modules/agent_runtime/harness_loop.py` 并重写 `sdk.py` 与 `sdk_protocol.py`：
   - 落地 §3.1 的两层 Harness 循环（外层 Turn Loop + 内层 PydanticAI `agent.iter()` 步进循环）；
   - 模型直接输出自然文本结束一轮进入 `waiting_input`，不强求结构化交接；
   - 每次工具返回后立即注入待处理 `steer` 消息；`interrupt_streaming=true` 且无在途工具时直接中止当前流、保留已完成历史并转入新引导；
   - 历史接近模型 `context_window_tokens` 的 80% 或存储上限时在步间自动触发压缩（不动展示归档）；
   - 自然停下前原地消费 `queue` 消息继续跑，不重新退回队列；
   - 去掉会话内禁止切换模型/推理强度的旧校验。
5. `modules/agent_runtime/sdk_transport.py` 与 `application.py`：在 `ObservedSSEStream` 记录 `first_token_at`、计算 `ttft_ms`/`generation_ms`/`output_tps` 与最新 `context_tokens`/`context_window_tokens`，通过流式事件实时推送并在请求落库时回写到 `agent_sessions`；在步间和收尾把对话项写入 `agent_session_turns`，并在收尾事务兜底衔接新到达的待发输入。

**直接删除**：
- `--experimental-parallel-models` 开关；
- `modules/agent_runtime/sdk.py` 中旧的 `agent.run()` 封装与 `modules/agent_runtime/development.py` 中围绕 `DevelopmentHandoff` 的旧 `DevelopmentLoop`；
- `modules/agent_runtime/registration.py` 中同会话切换模型的旧阻断判断与 `coordinator` 分支。

**验收**：
- 新增并跑通 `tests/integration/collaboration/session_steer_and_queue.py`（覆盖空闲续聊、运行中 `steer` 步间注入、`interrupt_streaming` 打断引导、`queue` 编辑/撤回/转引导/自动续跑、多会话并行耗时验证）。

---

### 步骤三：实现主会话动态子 Agent 编排与隔离工作区整合

**做什么**：
1. 新建 `modules/agent_runtime/subagents.py`：实现 `agent_spawn`、`agent_send`、`agent_status`、`agent_wait`、`agent_integrate`、`agent_cancel`。
   - `write_isolated` 子 Agent 检出独立隔离工作区和分支（`cloudhelm/subagent/<short_id>`），按 `writable_globs` 隔离修改；
   - `read_only` 子 Agent 直接用共享读锁访问主工作区或基准提交，不物化写工作区；
   - `agent_integrate` 对子工作区改动执行 Git 三方合并回主工作区，冲突时返回冲突文件和片段；
   - 子会话完成阶段任务进入 `waiting_input` 时，自动唤醒 `agent_wait` 等待中的主会话；任务取消时递归取消全部子会话。
2. 在 `modules/agent_runtime/application.py` 与 `modules/tool_gateway/gateway.py` 注册 `named-r7` 的 6 个子 Agent 工具；重写 `modules/agent_runtime/context.py`：
   - 落地 §3.7 的四套精简提示词（主会话、写代码子 Agent、只读子 Agent 与专员提示词）；
   - 改成自然文本 `UserPromptPart` 传用户消息和引导消息，删掉 `build_continuation_prompt` / `_merge_human_guidance` 那套 JSON 信封拼接逻辑，稳定前缀不掺入动态字段以维持 Prompt Cache 命中率。
3. 清理 `modules/agent_runtime/agent_start.py`、`modules/orchestration/development_workflow.py`、`modules/collaboration/` 与 `modules/queries/` 中所有基于 `collaboration_mode` 和静态分工的路由，任务启动统一创建主会话起步。

**直接删除**：
- `modules/collaboration/consolidate_plan.py`、`modules/collaboration/proposal_decision.py` 及静态 `WorkPlan` 拆单/组合处理器；
- `modules/orchestration/development_workflow.py` 与 `development_workflow_steps.py` 中的 `handle_review_interface_proposal`、`handle_coordinator_plan`、`handle_coordinator_proposal_decision`、`continue_developer_for_interface_notices`；
- `services/hub-api/routes_tasks.py` 中 6 个 `work-plan*` 路由与 2 个 `interface-proposals` 路由。

**验收**：
- 新增并跑通 `tests/integration/collaboration/dynamic_subagents.py`（简单任务单主会话直出、双写代码子 Agent + 单只读审查子 Agent 并行执行、`agent_send` 同子会话续聊、`agent_integrate` 正常合并与冲突回报、任务取消级联停止）。

---

### 步骤四：工具完整脱敏 IO、会话级时间线/SSE 与契约刷新

**做什么**：
1. 重写 `modules/agent_runtime/tool_summaries.py` 并新建 `modules/agent_runtime/tool_io_store.py`：仅屏蔽密钥字段和敏感路径，把脱敏后的完整入参/输出与 `display_kind` 写入 `agent_tool_io`（每侧上限 64 KiB），接入 `modules/operations/retention.py` 定期清理。
2. 新建 `modules/agent_runtime/session_timeline.py`：提供分页历史时间线查询、工具完整 IO 查询和会话级 SSE 批次读取（跨 Run 自动衔接、合并 `AGENT_STREAM_CHANNEL` 与 `AGENT_INPUTS_CHANNEL` 通知）。
3. 重写 `services/hub-api/routes_agent.py`：落地 §4.2 全部新端点，删除旧单 Run 流、旧启动和旧取消路由；同步更新 `modules/sync/domains.py`、`services/hub-api/error_catalog.py` 与 `TaskSummaryItem` 轻量改动统计字段。
4. 升级 `services/hub-api/contracts.py` 至 `hub-api-r40`，刷新 `packages/contracts/openapi/hub.json`，在 Windows 运行 `node apps/desktop/scripts/generate-hub-contract.mjs` 更新 `hub-contract.generated.ts` 和 `routes_generated.rs`。

**验收**：
- 新增并跑通 `tests/integration/collaboration/tool_io_and_session_stream.py`（覆盖改文件 Diff 入参、命令完整 stdout/stderr、API Key/密码/敏感路径负向脱敏校验、会话级 SSE 跨批次不中断和撤权断开）；
- `tests.contracts.public_openapi`、`tests.contracts.architecture_boundaries`、`generate-hub-contract.mjs --check` 全部通过。

---

### 步骤五：桌面端 UI 与 UX 设计（遵循 Apple Human Interface Guidelines）

**做什么**：
1. 盘点 `apps/desktop/src/styles/` 现有样式与组件结构，按 [Apple Human Interface Guidelines](https://developer.apple.com/cn/design/human-interface-guidelines) 编写 `docs/implementation/desktop-ui-ux-hig-spec.md`，定清桌面端视觉与交互方案：
   - **三栏布局与自适应**：采用“左侧边栏 + 中间主对话区 + 右侧检查器”拆分视图，突出对话和代码内容；左右两栏支持独立折叠，窗口变窄时自动收起右侧检查器。
   - **色彩与材质**：定义浅色和深色两套语义配色（窗口底色、分组表面、分隔线、主次文字、主强调色，以及运行、成功、警告、错误状态色），文本对比度达到 WCAG AA；侧边栏、顶栏与浮起输入区用柔和半透明材质、细边框和轻阴影区分前后层次。
   - **字体与间距**：确定系统无衬线字体和等宽代码字体的字号、字重与行高，统一 4px/8px 间距网格和圆角大小；对话正文居中限宽方便阅读，代码块和 Diff 按需展宽。
   - **核心页面与组件交互**：明确空态居中启动页、左侧任务列表（进行中与折叠「已收尾」）、子 Agent 轨道切换条、连续对话流、Markdown 代码块、可展开工具卡片（Diff / 终端 / 代码 / 搜索）、子 Agent 进度卡、常驻底部输入框（空闲续聊 / 引导与排队条 / 上下文占比与 TPS）和右侧检查器的排版、状态切换与动效。
   - **信息分层与无障碍**：默认视图只保留高频信息，底层请求、Token 明细和原始事件收入专家模式；补齐快捷键、键盘焦点样式、加载/空态/错误反馈，并支持系统减动效（`prefers-reduced-motion`）。
2. 输出可直接套用的 CSS 变量对照清单（含浅色/深色主题变量和代码块语法高亮配色），并与步骤四的 `hub-api-r40` 接口字段和事件类型对齐。

**验收**：
- `docs/implementation/desktop-ui-ux-hig-spec.md` 覆盖三栏结构、CSS 变量、核心组件状态、快捷键与无障碍规则，字段与 `hub-api-r40` 一致；
- `git diff --check` 与 `tests.contracts.docs_consistency` 通过。

---

### 步骤六：重构 Desktop 三栏对话式工作台、Markdown 高亮与工具卡片

**做什么**：
1. 按步骤五的 `docs/implementation/desktop-ui-ux-hig-spec.md` 重构 `apps/desktop/src/styles/tokens.css` 及布局/组件样式，落地浅色与深色语义配色、三栏材质层次、排版、焦点态和减动效。
2. 安装 `react-markdown`、`remark-gfm`、`prism-react-renderer` 并锁入 `apps/desktop/package-lock.json`；在 `apps/desktop/src-tauri/src/stream.rs` 和 `main.rs` 新增 `hub_subscribe_agent_session` 命令（并删除旧的 `hub_subscribe_agent_run`）。
3. 重写 `apps/desktop/src/components/MarkdownView.tsx`：接入 GFM + 代码深浅色语法高亮 + 复制按钮 + 流式未闭合代码块处理，全对话所有文本统一使用。
4. 新建 `apps/desktop/src/components/agent-conversation/`：
   - `useAgentSessionThread.ts`：加载 `/timeline` + 订阅 `hub_subscribe_agent_session` + 管理 `pendingInputs` 排队消息 + `requestAnimationFrame` 合帧；
   - `AgentThreadFeed.tsx`：单条连续对话流（用户消息、折叠思考、工具卡、子 Agent 卡、Agent Markdown 回复、内联验收/人测/审批卡）；
   - `ToolCallCard.tsx`：默认折叠显示关键参数与耗时；点开按类型渲染红绿 Diff、终端 `stdout`/`stderr`、语法高亮代码或 JSON，超长按需请求 `/tools/{tool_call_id}`；
   - `SubagentCard.tsx`：内联展示并行子 Agent 进度，点击切换查看子会话或直接给子 Agent 发消息；
   - `AgentComposer.tsx`：常驻底部输入框——空闲直接发送续聊并支持切模型/推理强度；运行中切换「引导 / 排队」发送或点停止，底部状态行实时展示当前上下文长度、上下文占比与 TPS，上方展示可编辑/删除/转引导的排队消息条；
   - `NewTaskEmptyStage.tsx`：居中「要在 `<项目名>` 中构建什么？」+ 大输入框 + 仓库/分支/模型/预算轻选条，一步建任务并进入对话流。
5. 新建 `apps/desktop/src/components/workspace/` 并更新 `App.tsx`：
   - `TaskThreadSidebar.tsx`：搜索 + 新建按钮 + 进行中任务 + 折叠「已收尾」任务，保留运维模块导航；
   - `TaskContextRail.tsx`：可折叠右侧检查器面板（代码改动/Diff/人工接管、分支与合并队列、验收与发布、预算进度条、上下文长度与占比条、实时/平均 TPS 与并发数）；
   - 保留「专家运维」切换查看底层请求与账单明细。

**直接删除**：
- `apps/desktop/src/components/AgentReplyModal.tsx`；
- `apps/desktop/src/AgentSessionModal.tsx`；
- `apps/desktop/src/components/AgentSessionsSplit.tsx`；
- `apps/desktop/src/components/AgentPlanningTab.tsx`、`apps/desktop/src/components/AgentMessages.tsx`、`apps/desktop/src/components/CompositionPanel.tsx`；
- `apps/desktop/src/components/agent-stream/AgentRunLiveStream.tsx`（单 Run 流组件）；
- `apps/desktop/src/CreateTaskModal.tsx`、`ProjectSettingsPanel.tsx`、`DeploymentReview.tsx`、`InboxActionCard.tsx`、`PipelineStrip.tsx` 中的 `collaboration_mode` / `default_collaboration_mode` 控件与展示逻辑。

**验收**：
- 新增并跑通 Vitest 测试：`markdownView.test.tsx`、`agentComposerAndQueue.test.tsx`、`toolCallAndSubagentCards.test.tsx`、`conversationalWorkspace.test.tsx`；
- Windows 本机通过 `generate-hub-contract.mjs --check`、`npm run test`、`npm run build`、`cargo test --locked --offline` 与 `npm run desktop:package`。

---

### 步骤七：三端真实部署、真实 LLM 并行闭环实测与文档收口

**做什么**：
1. 将新版本部署到 `root@10.8.0.88`（先备份再执行 `database.manage upgrade` 平滑升到 `0004_agent_harness_threads` 并重启 Hub API / Worker），核对与 `root@10.8.0.4` Remote Agent 在线连接；从本地 `school-docs/key.json` 经加密通道配置模型，在本机 Windows 原生 Tauri 窗口直连 `https://10.8.0.88` 跑通完整场景：
   - 空态一句话建任务自动启动主会话；
   - 查看流式 Markdown 高亮、工具红绿 Diff、命令完整输出，以及实时更新的上下文长度、上下文占比与 TPS；
   - 运行中发 `queue` 排队消息（测试编辑与自动续跑）和 `steer` 引导消息（测试步间生效与打断引导）；
   - 刷新窗口核对整条历史对话（含用户插话和工具 IO）完整回显；
   - 提一个含双模块改动的任务，验证主会话自主 `agent_spawn` 并行跑起 2 个写代码子 Agent（隔离工作区）+ 1 个只读审查子 Agent，最终 `agent_integrate` 合并、自动验收、合入分支并部署到 `10.8.0.4`。
2. 同步刷新权威文档：`docs/acceptance/support-matrix.md`、`docs/development/agent-runtime.md`、`docs/development/desktop.md`、`apps/desktop/README.md`、`docs/development/hub.md`、`docs/development/checks.md`、`packages/contracts/README.md`、`PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`。
3. 清理测试残留与旧开发镜像，在 `dev` 提交推送并跑全套 CI 校验。

---

## 六、全量回归命令

WSL `Ubuntu-24.04`：

```bash
uv run --locked --offline --no-sync python -B -m tests.contracts.rules
uv run --locked --offline --no-sync python -B -m tests.contracts.architecture_boundaries
uv run --locked --offline --no-sync python -B -m tests.contracts.database_migrations
uv run --locked --offline --no-sync python -B -m tests.contracts.public_openapi
uv run --locked --offline --no-sync python -B -m tests.contracts.docs_consistency
uv run --locked --offline --no-sync python -B -m tests.integration.database.init_and_roles
uv run --locked --offline --no-sync python -B -m tests.integration.database.incremental_migration
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.session_steer_and_queue
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.dynamic_subagents
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.tool_io_and_session_stream
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.autopilot_development
```

Windows：

```powershell
node apps/desktop/scripts/generate-hub-contract.mjs --check
npm.cmd --prefix apps/desktop run test
npm.cmd --prefix apps/desktop run build
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
npm.cmd --prefix apps/desktop run desktop:package
```
