# Agent 运行时

对应源码位于 `modules/agent_runtime/` 与 `modules/tool_gateway/`，契约位于 [packages/contracts/agent/](../../packages/contracts/agent/)。开发环境请先按[Hub 开发与维护](hub.md)从空库初始化。

## 角色与工具协议

平台支持主会话连续开发、动态并行写代码/只读子 Agent、代码审查、正式验收、只读部署分析与独立故障调查。各角色绑定独立的工具协议（定义见 [turns.py](../../packages/contracts/agent/turns.py) 与 [tool_protocol.py](../../packages/contracts/agent/tool_protocol.py)）：

| 角色 / 会话类型 | 归属对象 | 工具协议 | 工具范围与说明 |
| --- | --- | --- | --- |
| `developer`（`primary` 主会话） | `task_id` | `named-r7` | 基础开发工具（只读、同步编辑、开发环境、沙箱自测、Compose、依赖、候选/构建与可选联网）及 6 个动态子 Agent 编排工具（`agent_spawn`/`agent_send`/`agent_status`/`agent_wait`/`agent_integrate`/`agent_cancel`） |
| `subagent_write`（写代码子 Agent） | `task_id` | `named-subagent-write-r1` | 在主会话分配的独立隔离工作区与 `writable_globs` 内执行读写、同步编辑与沙箱自测，不可调用 `agent_spawn` |
| `subagent_readonly`（只读子 Agent） | `task_id` | `named-subagent-readonly-r1` | 共享只读视角查阅源码、搜索、差异与目录结构映射，无文件写入权限 |
| `reviewer`（`specialist`） | `task_id` | `named-review-r1` | 5 个只读候选代码与证据审查工具，详见[代码审查](review.md) |
| `verifier`（`specialist`） | `task_id` | `named-verify-r1` | 6 个候选只读与正式验收工具，详见[正式验收](verification.md) |
| `deployment_planner`（`specialist`） | `analysis_id` | `deployment-tools-r2` | 4 个只读部署分析工具（`deployment_read_source`、`deployment_check_spec`、`deployment_read_target`、`deployment_read_result`），独立于 `Task` |
| `operator`（`specialist`） | `incident_id` | `operations-tools-r2` | 3 个只读故障调查工具（`incident_read`、`incident_version`、`incident_evidence`），独立于 `Task`，详见[持续运维手册](operations.md) |

## 模型配置、三协议与凭据隔离

模型地址、协议、API Key、模型目录、推理强度、服务档位和单价由版本化数据库配置管理（契约 `model-config-r2`，见 [model_configs.py](../../packages/contracts/agent/model_configs.py)）：

- **作用域与默认解析**：全局配置通过 `GET/POST /api/model-configs` 管理（需至少是一个项目的 owner），项目级配置通过 `GET/POST /api/projects/{project_id}/model-configs` 管理（需 `project.manage`）。启动未指定配置时，依次按 **项目级默认 → 项目级最新启用 → 全局默认 → 全局最新启用** 解析，不跨项目借用配置。
- **三种协议与自定义地址**：支持 `openai_responses`（`/responses`）、`openai_chat_completions`（`/chat/completions`）与 `anthropic_messages`（`/messages`）。支持 `https://` 与本机/私网 `http://` Base URL（拒绝内嵌凭据、query 和 fragment；项目级默认拒绝私网地址，除非设置 `CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1`），支持最多 16 个非敏感附加请求头；本地免密推理服务可选 `auth_mode="none"`。
- **密钥加密隔离**：API Key 经 `POST /api/(projects/{project_id}/)model-configs/secrets` 写入或轮换，使用服务端主密钥文件 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 做 AEAD 加密入库，不进入命令摘要、DBOS 参数、对话历史或桌面端 SQLite。`cloudhelm_api` 数据库角色不可读密文列，仅 `cloudhelm_worker` 发起请求前即时解密。Hub API 与 Worker 须指向同一主密钥文件。
- **多模型、档位与定价**：每个配置最多 64 个模型，支持 7 档 `reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）、`service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 等）、`temperature`（0.0～2.0），以及 `custom`、`official_snapshot`、`free`、`unpriced` 四种定价模式（`USD`/`CNY`）。官方预设源自 [official-model-prices-r2.json](../../packages/contracts/data/model_prices/official-model-prices-r2.json) 与 [official-model-prices-r3.json](../../packages/contracts/data/model_prices/official-model-prices-r3.json)。
- **版本锁定与删除**：新建 Session 时按「启动参数 > 单模型默认 > 配置默认」锁定 `RunPolicy` 中的配置修订、模型名、推理强度、档位和密钥版本；后续改配置生成新修订且不重启服务，旧 Session 仍沿用原修订。有活跃 Run 或未完等待引用时禁止删除配置（返回 `model_config_in_use`）。

## 只读部署分析与故障调查

只读部署分析（`analysis_id`）和故障调查（`incident_id`）使用 `ReadonlyRuntimeInput`，各自创建独立只读会话并单独计费，只开放只读查询与校验工具。

### 部署分析（`deployment_planner`）

从已登记源码发起，单次 `max_output_tokens` 默认 4096（1～1,000,000），可按需传入 `binding_id`（核对目标环境）和/或 `result_id`（核对构建、验收或部署结果）：

- `deployment_read_source`：读取本次提交下过滤后的文档、依赖清单和部署文件（默认 120 行、上限 160 行 / 8 KiB），自动屏蔽敏感路径并脱敏凭据文本。缺少 `cloudhelm.project.json` 时，输入上下文附带系统自动探测的 `suggested_descriptor` 供参考。
- `deployment_check_spec`：校验 Compose（`cloudhelm.compose-r3`）或 `cloudhelm.project.json` 草稿并返回字段路径与错误码。
- `deployment_read_target`：读取所选 `binding_id` 的目标平台、资源上限、支持步骤及最近一次节点上报。
- `deployment_read_result`：按 `result_id` 读取构建操作、正式验收报告、部署计划或部署操作的结构化详情。

服务端校验 `DeploymentHandoff` 中每条发现的文件行号均落在本轮实际读过的范围内，仅允许对应用目录内的 `Dockerfile`、`Containerfile`、`.dockerignore`、Compose 和 `cloudhelm.project.json` 提出完整文件内容，并自动生成统一 Diff 供用户审查与采纳。

### 故障调查（`operator`）

由故障创建时自动触发或在故障页手动启动，使用 `operations-tools-r2` 的 `incident_read`、`incident_version`、`incident_evidence` 三个工具，核对故障现场与 15 分钟证据窗口，完成后可在 `OperatorHandoff` 中给出 `request_restart` 或 `request_repair` 建议，详见[持续运维手册](operations.md)。

## 任务启动、连续会话与动态子 Agent

本节核心源码分布在以下模块，HTTP 接口对齐 `hub-api-r44`（完整定义见 [hub.json](../../packages/contracts/openapi/hub.json)）：

| 模块路径 | 职责 |
| --- | --- |
| `modules/agent_runtime/harness_loop.py` | 外层 Turn Loop（连续消费排队输入）+ 内层 PydanticAI `agent.iter()` 步进循环，处理步前准入、流式输出、步间 `steer` 注入、流式打断与无进展纠偏 |
| `modules/agent_runtime/session_inputs.py` | 会话输入队列（`agent_session_inputs`）的发消息、编辑排队、撤回排队、排队转引导、步间认领 `steer` 与结尾认领 `queue` |
| `modules/agent_runtime/subagents.py` | 主会话动态子 Agent 编排网关，实现 `agent_spawn`、`agent_send`、`agent_status`、`agent_wait`、`agent_integrate`、`agent_cancel` |
| `modules/agent_runtime/tool_io_store.py` | 按 `(session_id, tool_call_id)` 将脱敏后的工具完整入参、输出（每侧 64 KiB 上限，留 2 KiB 安全余量按 62 KiB 裁剪）与 `display_kind` 写入 `agent_tool_io` |
| `modules/agent_runtime/stream_store.py` | 取消 4096 限制的会话级单调递增实时流写入器（`session_seq`），每段思考/正文携带 `(request_sequence, part_index)` 步骤键，流式 `metrics` 心跳只在内存缓存不写库打断文本合并 |
| `modules/agent_runtime/session_timeline.py` | 支持正序（`after`）、倒序翻旧（`before`）与尾部优先（`tail`）读取连续对话时间线并返回 `stream_cursor`，按需查询单次工具完整 IO，以及基于 `session_seq` 的 SSE 增量读取（游标过期时触发 `reset`） |
| `modules/agent_runtime/sdk_transport.py` | 请求前准入与配额校验（`AdmittedTransport`），以及 `ObservedSSEStream` 按 0.5 秒节流推送实时指标并在请求结束时将最近一次精确请求明细与上下文/TPS 写回 `agent_sessions` |
| `modules/agent_runtime/billing_totals.py` | 按会话跨 Run 聚合累计请求数与输入、缓存命中、缓存写入、输出及总 Token 用量（`AgentSessionCumulativeUsage`），缺 usage 的请求单独计数 |
| `modules/agent_runtime/context.py` | 按角色组装四套精简系统提示词、稳定缓存前缀与无 JSON 信封的自然文本首轮及续跑消息 |

### 主要 HTTP 接口

| 接口 | 说明 |
| --- | --- |
| `PATCH /api/tasks/{task_id}` | 修改任意未删除任务的自定义展示标题（`display_title`）与置顶状态（`pinned_at`），请求体为 `UpdateTaskMetadataRequest`（需携带乐观锁 `expected_version`）；不改变任务运行状态、控制版本与原始任务声明 |
| `GET /api/tasks/{task_id}/agent-sessions/{session_id}/timeline` | 支持正序（`after`）、向上翻旧（`before`）与尾部优先（`tail=true`，旧对话打开默认拉取最新 50 条）读取连续对话时间线（`limit` 1～256，默认 100），同时返回待消费排队消息（`pending_inputs`）、`prev_cursor`/`has_older`、`latest_turn_seq` 与实时流衔接水位 `stream_cursor` |
| `GET /api/tasks/{task_id}/agent-sessions/{session_id}/stream` | 会话级实时 SSE 流（`agent-session-stream-r1`，取消 4096 条硬上限，按会话级单调递增 `session_seq` 游标读取），由 PostgreSQL 频道 `cloudhelm_agent_stream` 与 `cloudhelm_agent_inputs` 唤醒，跨 Run 衔接并推送带 `(request_sequence, part_index)` 步骤键的思考/正文、脱敏工具预览、排队状态、子 Agent 进度与指标；当已归档旧分片被滚动清理导致游标落后于 `stream_retained_from` 时，推送 `reset`（`stream_cursor_expired`）引导重拉时间线；空闲期释放数据库连接并按退避复核，每次发新批次前重新检查读取权限 |
| `POST /api/tasks/{task_id}/agent-sessions/{session_id}/messages` | 向会话发消息（可附 `model_override`）：会话空闲时立即续聊启动新 Run；运行中按 `mode`（`steer` 引导或 `queue` 排队，`steer` 可选 `interrupt_streaming=true`）写入输入队列 |
| `PATCH / DELETE /api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}` | 修改尚未消费的排队消息内容、切换为 `steer` 或调整模型覆盖，或直接撤回该条排队消息 |
| `GET /api/tasks/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}` | 按需查看单次工具调用脱敏后的完整入参、输出、展示类型（`display_kind`）与耗时 |
| `POST /api/tasks/{task_id}/agent-sessions/{session_id}/stop` | 停止指定会话当前正在运行或排队的执行（不影响所属任务状态）；排队中的执行直接停下，运行中的执行写入停止标记待安全落盘后停下 |
| `POST /api/tasks/{task_id}/agent-sessions/{session_id}/delete` | 无活跃 Run 和未完等待时软删除会话并解除工作项绑定，保留历史审计与已发生费用 |
| `POST /api/tasks/{task_id}/review-runs` / `verification-runs` | 启动或续接只读审查（`named-review-r1`）或独立验证（`named-verify-r1`） |
| `GET /api/tasks/{task_id}/rework` 与 `POST .../rework/{receive,resolve}` | 查看返工队列、接收或凭新候选验证证据关闭返工 |
| `GET/POST /api/(projects/{project_id}/)model-configs` 等 | 管理模型配置、默认项、加密密钥、在线测试（`/test`）和删除（`/{config_id}/delete`） |
| `GET /api/tasks/{task_id}/agent-summary` | 返回任务版本、工作项能力与预算、最多 32 个 Session 会话树（每 Session 最多 8 个 Run）、8 个未完等待与费用汇总（需 `resource.read`、`operation.query`） |
| `GET /api/tasks/{task_id}/agent-runs/{run_id}` | 返回单轮终止原因、专员结构化交接（如有）、最多 256 条工具事件、128 条请求摘要与 64 条等待/证据引用 |
| `GET /api/tasks/{task_id}/agent-diff/{work_item_id}` | 查看工作区相对检出提交的当前差异（最多 16 文件、单文件 8 KiB、总计 32 KiB，脱敏敏感内容） |

### 提示词设计、实时指标与历史压缩

- **四套精简提示词与无信封对话**：`modules/agent_runtime/context.py` 按角色维护四套精简提示词，分别面向主会话（`PRIMARY_AGENT_INSTRUCTIONS`）、写代码子 Agent（`SUBAGENT_WRITE_INSTRUCTIONS`）、只读子 Agent（`SUBAGENT_READONLY_INSTRUCTIONS`）以及审查/验收等专员（`REVIEW_INSTRUCTIONS`、`VERIFICATION_INSTRUCTIONS`）。稳定前缀由角色提示词、项目描述符摘要、`AGENTS.md` 与初始仓库文件概览组成，不含动态时间戳和版本号，维持高 Prompt Cache 命中率。
- **任务标题自动生成**：创建任务时先由首条消息内容自动提取占位标题（去除 Markdown 前缀并在自然标点处截断）。主会话首次启动时，运行时会并行调用模型生成简短的任务标题并自动写入 `display_title`；若用户在自动标题写回前已通过 `PATCH /api/tasks/{task_id}` 手动改名，则保留用户标题不被覆盖。
- **连续会话与原生追加**：用户首轮需求、后续追问、`steer` 引导与 `queue` 排队消息均直接以纯文本 `UserPromptPart` 进入对话历史，不套 JSON 信封。用户可在同一会话中直接切换模型、推理强度与服务档位，每次请求独立计费。
- **实时上下文窗口与本会话累计消耗**：流式传输期间，`modules/agent_runtime/sdk_transport.py` 的 `ObservedSSEStream` 在收到首个内容分片时记录首字耗时（`ttft_ms`），按 0.5 秒节流生成实时指标（`live=true`，由 `stream_store.py` 缓存在内存而不高频写库，避免打断文本分片合并）；请求结束时按实测 usage 与模型 `context_window_tokens` 计算精确的上下文长度、占用比例与 `output_tps`，并将 `last_context_tokens`、`last_context_window_tokens`、`last_output_tps` 及最近一次请求明细（`last_input_tokens`、`last_cached_input_tokens`、`last_cache_write_tokens`、`last_output_tokens`、`last_ttft_ms`、`last_generation_ms`）写入 `agent_sessions`。同时 `modules/agent_runtime/billing_totals.py` 按会话跨 Run 聚合累计请求数与输入、缓存命中、缓存写入、输出及总 Token（`AgentSessionCumulativeUsage`，缺 usage 的请求单独计入 `unknown_usage_request_count`，不自行估算），清晰拆开「当前上下文窗口」与「本会话累计消耗」。
- **4 MiB 连续上下文与前缀保护压缩**：`agent_histories` 的 PostgreSQL `jsonb::text` 存储上限由 256 KiB 提升至 **4 MiB**（`4,194,304` 字节，含 6 KiB 安全余量 `HISTORY_JSONB_SAFE_MARGIN_BYTES`，软阈值 **3 MiB**）。`modules/agent_runtime/compaction.py` 不额外调用模型，先做无损瘦身（剥离历史 `ModelRequest` 重复携带的 `instructions`，并清理已结束早期轮次的 `ThinkingPart.signature` 与 `provider_details`）；当历史体积接近 3 MiB 软阈值或模型输入达到 `context_window_tokens` 的 **80%** 时，带迟滞余量一次性压缩（例如按窗口触发时压缩至约 55% 目标、按字节触发时压缩至约 65%，避免反复触发）。压缩优先裁剪早期超长工具输出而不改写 `messages[0]`，保护 Prompt Cache 稳定前缀；仅在裁剪工具输出后仍超限时才折叠最早完整工具调用块并写入语义摘要（`cloudhelm_history_compaction_v1`，保留 `task_goal`、`modified_files`、`read_files`、`recent_errors` 与 `key_findings`），保持工具调用与返回配对完整并推进 `epoch_id`，`agent_session_turns` 中的展示记录始终完整。
- **思考输出截断保护**：模型在思考阶段触及 `max_output_tokens` 且未产生工具调用或正文时，保留已生成的思考摘要供下一轮续跑接力。

### 运行中插话、动态子 Agent 编排与并行执行

1. **运行中引导（`steer`）与排队（`queue`）**：用户输入经 `session_inputs.py` 存入 `agent_session_inputs` 并触发 PostgreSQL 频道 `cloudhelm_agent_inputs` 通知。`steer` 在工具返回后立刻注入上下文纠偏（勾选 `interrupt_streaming=true` 且无在途工具时立即中断流式输出生效）；`queue` 支持发送前编辑、撤回和一键转为 `steer`，并在当前执行停下前由外层 Turn Loop 原地连续消费。
2. **并行模型 Worker**：`models` 队列默认并发为 `4`（可通过 `CLOUDHELM_WORKER_MODEL_CONCURRENCY` 在 `1～16` 调整），支撑主会话与多个子 Agent 并行推进。
3. **动态子 Agent 与三方合并**：主会话在需要多模块并行开发、大范围调研或独立代码审查时，调用 `subagents.py` 提供的 `agent_spawn` 创建写代码子 Agent（`write_isolated`，检出独立隔离工作区和分支 `cloudhelm/subagent/<short_id>`）或只读子 Agent（`read_only`，共享只读视角）。主会话可通过 `agent_send` 复用同一子会话继续沟通、用 `agent_status` 查看进展、用 `agent_wait` 等待阶段完成、用 `agent_integrate` 执行 Git 三方合并回主工作区（有冲突则返回冲突文件与片段由主 Agent 解决），以及用 `agent_cancel` 停止子会话。
4. **工具完整脱敏 IO**：工具调用完整保留业务代码与命令输出，仅对密钥字段（API Key、Token、密码、Cookie、`Authorization`、私钥）和敏感路径脱敏。脱敏后的入参与输出（数据库每侧上限 64 KiB）连同 6 种 `display_kind`（`diff`、`terminal`、`code`、`search`、`subagent`、`json`）由 `tool_io_store.py` 落盘 `agent_tool_io` 供按需查看，默认保留 7 天（可通过 `CLOUDHELM_RETENTION_TOOL_IO_DAYS` 调整）。
5. **任务暂停、恢复与取消**：`POST /api/tasks/{task_id}/pause` 停止后续派发并排队核对在途操作；`POST /api/tasks/{task_id}/resume` 复查已满足的等待与暂停会话，过期输入、撤权或余额不足时记录 `resume_blocked_reason`；取消任务时级联停止主会话及所有子会话并释放工作区锁。

## 流式调用、同 Run 自动重试与费用结算

- **流式与正文上限**：全部模型调用与在线探测强制 `stream=true`（Chat Completions 开启 `stream_options.include_usage=true`），单次请求正文上限 4 MiB（`MAX_REQUEST_BYTES`），单流空闲超时 600 秒。禁止宿主 shell、直连数据库、外部 MCP、非流式与后台模式。
- **同 Run 自动重试**：OpenAI Responses、OpenAI Chat Completions 与 Anthropic Messages 遇到网络抖动、超时、408/409/429/5xx 或 SSE 断流时，由 `harness_loop.py` 配合 `sdk.py` 的 `run_turn()` 原地执行退避重试（单步最多 3 次、单轮最多 6 次，指数退避并遵守 `Retry-After`）。每次重试均经过 `AdmittedTransport` 重新核对当前权限、任务控制版本、Session/Run 状态和剩余预算。
- **0 费用结算与未知对账**：建连前未送达（如连接失败、连接超时、连接池超时）或服务端返回 HTTP ≥ 400 且响应中无 usage 时，立刻写入 `no_charge_reason` 按 0 费用结算并释放该次预留。若 HTTP 200 SSE 流中途断开且未返回 usage，则保持 `unknown` 并保留预留额等待对账。
- **精确计费与预算**：使用 `Decimal` 按 Run 锁定的配置修订、实测 usage、长上下文阈值与 `service_tier_multipliers` 计算费用，计算费用与外部账单分开存储；`free` 模型不扣预算，计费任务要求配置可计价（缺单价返回 `model_pricing_unavailable`）。每次请求前按请求字节加 8192 与 `max_output_tokens` 计算保守预留，超预算时仍记录本次费用并停发后续请求；迟到账单走 `RuntimeBilling.reconcile(...)` 核对补记。

## 通用开发环境与沙箱工具

### 通用容器开发环境

开发环境支持通用单容器配置 `container-dev-r1` 与多服务配置 `compose-dev-r1`（定义见 [workspace_development_recipe.py](../../services/dev-runner/workspace_development_recipe.py)）：

- 优先按项目根目录 `cloudhelm.project.json` 的 `dev_environment`（`image` / `dockerfile` / `setup_commands` / `start_services`）构建或拉起隔离开发容器。
- 未配置 `dev_environment` 时，按仓库清单自动匹配默认语言镜像：Go（`golang:1.23`）、Rust（`rust:1.83`）、Node（`node:22`）、Python（`python:3.12`）、Java（`eclipse-temurin:21`）、PHP（`php:8.3-cli`）、Ruby（`ruby:3.3`），其余默认 `alpine:3.20`。
- 自动按生态挂载离线缓存卷（`/cache/uv`、`/cache/npm`、`/cache/gomod`、`/cache/cargo`、`/cache/maven`、`/cache/composer`、`/cache/bundler`、`/cache/nuget`）。

### 主会话开发工具（`named-r7`）

内循环开启 `parallel_tool_calls=True`，单轮最多批量调用 8 个工具（`MAX_READ_ONLY_BATCH = 8`）。`ToolGateway` 支持纯只读工具并发、同轮多个工作区文件写操作（`workspace_create_file` / `workspace_apply_patch` / `workspace_delete_file`）、**「只读 + 写文件」混合批次**（通过顺序屏障隔离并发只读，再按序逐一落盘写操作），以及同批多个 `agent_spawn` 按序派生；沙箱执行、提交候选、构建和等待工具须单独调用，不能与其他工具合并。模型侧使用下划线记名工具名，Gateway 内部动作名带点分隔（写代码子 Agent 使用 `named-subagent-write-r1` 仅开放工作区读写、同步编辑与沙箱自测，只读子 Agent 使用 `named-subagent-readonly-r1` 仅开放工作区只读工具）：

| 分类 | 工具（内部动作名） | 能力与约束 |
| --- | --- | --- |
| 工作区只读 | `workspace.list_directory`、`workspace.read_file`、`workspace.search`、`workspace.status`、`workspace.diff`、`workspace.repo_map` | 只读当前工作项已检出工作区；单文件 ≤ 64 KiB、单次读 ≤ 160 行 / 8 KiB；`search` 支持字面量、正则、glob 与大小写开关；`repo_map` 输出多语言符号摘要；自动跳过敏感路径并脱敏 |
| 同步文件编辑 | `workspace.create_file`、`workspace.apply_patch`、`workspace.delete_file` | 服务端自动核对工作区状态与实时 `writable_globs`，直接同步原子落盘并返回变更行数（`lines_added`/`lines_removed`/`total_lines`）与最新工作区版本、文件摘要及清单摘要（落盘异常时自动入队 DBOS 兜底）。`create_file` 支持 `create_parents=true`，`apply_patch` 支持最多 16 处顺序唯一替换，拒绝写入明显密钥或修改 `.gitmodules`/`.lfsconfig` |
| 开发环境 | `workspace.prepare_environment`、`workspace.control_environment`、`workspace.environment_status`、`workspace.environment_logs` | 异步准备、暂停（`suspend`）、恢复（`resume`）或销毁（`dispose`）隔离开发环境（需配合 `await_operation`），查询状态和脱敏实时日志（Agent 不可调用 `reset_data`）。共享主机上调用 `build_request` 前须先 `dispose` 开发环境释放重型资源 |
| 沙箱自测与调试 | `workspace.run_test`、`workspace.run_lint`、`workspace.http_probe`、`sandbox.exec` | 在断网、非 root、只读根、无 Docker socket/密钥、带 cgroup 限额的 `ready` 容器内执行测试、静态检查、内部 HTTP 探针或白名单命令。`sandbox_exec` 支持常见多语言工具链、`sqlite3`/`psql`/`redis-cli`、常规文本/文件调试命令以及 `env`、`timeout`、`xargs`、`sh -c`/`bash -c` 和经检查的 `python -c`/`node -e`（支持项目通过 `dev_environment.allowed_executables` 补充，仍拦截外联、提权、容器逃逸、`pip install`、危险环境变量与越出 `/workspace` 路径）。纯源码改动自动增量同步进现有开发容器（自定义常驻服务自动重启），无需重建；锁文件、Dockerfile、构建镜像、迁移或服务配置变动时提示调用 `workspace_control_environment(action='resume')` 刷新。自测结果供开发排查，正式通过结论由[正式验收](verification.md)产出 |
| 规格与依赖 | `compose.validate`、`workspace.dependency_plan` | 按 `cloudhelm.compose-r3` 预检仓库内 Compose 或草稿并给出字段修改建议；检查依赖清单与锁文件摘要，引导离线缓存更新 |
| 候选与构建 | `workspace.submit_candidate`、`build.request`、`build.result` | 异步冻结工作区生成只读候选版本、提交容器镜像构建（均需配合 `await_operation`），并分页查看构建诊断日志（单次 4～8192 字节） |
| 动态子 Agent 编排 | `subagent.spawn`、`subagent.send`、`subagent.status`、`subagent.wait`、`subagent.integrate`、`subagent.cancel` | 仅主会话（`named-r7`）开放：派生隔离写代码或只读子 Agent 并行执行、向子会话续发消息、查询状态、等待完成、将写代码子 Agent 改动三方合并回主工作区，以及停止子会话 |
| 联网查阅 | `web.search`、`web.fetch` | 仅项目开启联网且任务具备 `web.read` 权限时开放；搜索经本机 SearXNG（`CLOUDHELM_SEARXNG_ENABLED=1`，`127.0.0.1:18080`），抓取经 `url_safety.py` 拦截回环、私网、云元数据与 302 内网跳转。默认每轮限 10 次搜索、15 次抓取，结果带 `untrusted_web_content` 标记；开发和构建容器始终断网 |

### 工具报错现场线索

工具调用被拒绝时，网关通过 `modules/agent_runtime/tool_errors.py` 返回脱敏后的现场线索，便于模型一次定位并修正：

- **补丁失配与歧义**：`workspace_patch_no_match` 返回失配块序号（`hunk_index`/`hunk_number`）、当前 `file_digest`、总行数、换行符或缩进差异提示以及最相近代码段的脱敏行号片段（`nearest_match`）；`workspace_patch_ambiguous` 返回命中次数与行号列表（`match_lines`）。
- **路径权限与文件缺失**：`workspace_path_not_assigned` 明确区分命中受保护规则（`reason="protected_path"`）与超出当前工作项可写范围（`reason="outside_writable_globs"`），并附当前 `writable_globs`；文件不存在时附同目录相近文件（`nearby_files`），缺少父目录时提示传入 `create_parents=true`。
- **沙箱命令被拒**：返回具体拒绝原因与提示（如禁止命令、敏感路径、越出 `/workspace` 或非法子命令）；命令不在白名单时附当前可用命令列表（`allowed_executables`）。

## 工程上下文加载、执行循环与崩溃恢复

- **上下文装配**：Worker 从精确基准 commit 通过 `GitObjectStore` 装配需求、验收配置、祖先目录 `AGENTS.md`、最多 8 段 `source_reads`（每片 ≤ 160 行、单文件 ≤ 64 KiB、合计 ≤ 32 KiB）及人工交还差异（最多 32 项变更、前 8 项 diff ≤ 8 KiB），总 prompt 上限 64 KiB。在事务外装配并做敏感路径过滤与脱敏，发首个模型请求前再次复核权限与工作项绑定。
- **执行循环与自然停顿**：`RunPolicy.max_no_progress_calls` 默认 8（2～16），相同工具、参数和有效反馈连续重复达上限即提示纠偏或停下。开发会话可直接输出自然 Markdown 回复进入 `waiting_input` 等用户继续对话；需要提交交付时调用 `workspace_submit_candidate` 冻结只读候选；遇 `continue_required` 或输出 token 上限时，按项目 `max_auto_continue_rounds`（默认 8，可设 0～32）自动续跑。
- **异步等待**：`submit_operation`、`query_operation`、`await_operation` 将提交与等待解耦。操作尚未终态时，`await_operation` 保存历史并登记绑定 `tool_call_id` 的 `WaitCondition` 后结束当前 Run；操作终态落库时在同一事务检查并唤醒，建新 Run 把工具结果接回原 `tool_call_id`。
- **崩溃恢复与未配对工具核对**：DBOS 工作流仅传递 `run_id` 等最小引用，完整历史存于业务表。Worker 崩溃后沿原 Run 恢复；已有请求记录但缺少响应时停止自动重发并要求对账。手动续跑若发现上轮中断残留未配对工具调用，写命令与 `build.request` 按幂等前缀回查原记录，已启动的正式验收阶段保持 `verification_phase_outcome_unknown`，只读工具返回安全中断失败供模型按需重查。

## 相关测试

连续会话、动态子 Agent 编排与工具完整 IO 的集成测试入口见[日常检查与测试命令](checks.md)，在 WSL 仓库根目录可按需定向运行：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.session_steer_and_queue
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.dynamic_subagents
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.tool_io_and_session_stream
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.stream_context_and_tokens
```
