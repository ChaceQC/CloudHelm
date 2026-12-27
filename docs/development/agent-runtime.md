# Agent 运行时

对应源码位于 `modules/agent_runtime/` 与 `modules/tool_gateway/`，契约位于 [packages/contracts/agent/](../../packages/contracts/agent/)。开发环境请先按[Hub 开发与维护](hub.md)从空库初始化。

## 角色与工具协议

平台支持单 Agent、多 Agent 协作、只读部署分析与独立故障调查，六种角色均使用 `instruction_revision="agent-r2"` 指令框架，并绑定各自独立的工具协议（定义见 [turns.py](../../packages/contracts/agent/turns.py) 与 [tool_protocol.py](../../packages/contracts/agent/tool_protocol.py)）：

| 角色 | 归属对象 | 工具协议 | 工具范围与说明 |
| --- | --- | --- | --- |
| `developer` | `task_id` | `named-r6` | 28 个基础开发工具（含可选联网工具），保存多 Agent 分工后自动增加 8 个协作工具（消息、同事差异与接口变更提案），共 36 个 |
| `reviewer` | `task_id` | `named-review-r1` | 5 个只读候选代码与证据审查工具，详见[代码审查](review.md) |
| `verifier` | `task_id` | `named-verify-r1` | 6 个候选只读与正式验收工具，详见[正式验收](verification.md) |
| `coordinator` | `task_id` | `named-coordinator-r3` | 7 个只读工具（`task_read`、`code_list_files`、`code_read_file`、`code_search`、`code_repo_map`、`proposal_list`、`peer_diff`）及 2 个可选联网工具（`web_search`、`web_fetch`），共 9 个 |
| `deployment_planner` | `analysis_id` | `deployment-tools-r2` | 4 个只读部署分析工具（`deployment_read_source`、`deployment_check_spec`、`deployment_read_target`、`deployment_read_result`），独立于 `Task` |
| `operator` | `incident_id` | `operations-tools-r2` | 3 个只读故障调查工具（`incident_read`、`incident_version`、`incident_evidence`），独立于 `Task`，详见[持续运维手册](operations.md) |

## 模型配置、三协议与凭据隔离

模型地址、协议、API Key、模型目录、推理强度、服务档位和单价全部由版本化数据库配置管理（契约 `model-config-r2`，见 [model_configs.py](../../packages/contracts/agent/model_configs.py)）：

- **作用域与默认解析**：全局配置通过 `GET/POST /api/model-configs` 管理（需至少是一个项目的 owner），项目级配置通过 `GET/POST /api/projects/{project_id}/model-configs` 管理（需 `project.manage`）。启动未指定配置时，依次按 **项目级默认 → 项目级最新启用 → 全局默认 → 全局最新启用** 解析，绝不跨项目借用配置。
- **三种协议与自定义地址**：支持 `openai_responses`（`/responses`）、`openai_chat_completions`（`/chat/completions`）与 `anthropic_messages`（`/messages`）。支持 `https://` 与本机/私网 `http://` Base URL（拒绝内嵌凭据、query 和 fragment；项目级默认拒绝私网地址，除非设置 `CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1`），支持最多 16 个非敏感附加请求头；本地免密推理服务可选 `auth_mode="none"`。
- **密钥加密隔离**：API Key 经 `POST /api/(projects/{project_id}/)model-configs/secrets` 写入或轮换，使用服务端主密钥文件 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 做 AEAD 加密入库，不进入命令摘要、DBOS 参数、对话历史或桌面端 SQLite。`cloudhelm_api` 数据库角色不可读密文列，仅 `cloudhelm_worker` 发起请求前即时解密。Hub API 与 Worker 须指向同一主密钥文件。
- **多模型、档位与定价**：每个配置最多 64 个模型，支持 7 档 `reasoning_effort`（`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）、`service_tier`（`auto`/`default`/`flex`/`priority`/`fast`/`ultrafast`/`scale` 等）、`temperature`（0.0～2.0），以及 `custom`、`official_snapshot`、`free`、`unpriced` 四种定价模式（`USD`/`CNY`）。官方预设源自 [official-model-prices-r2.json](../../packages/contracts/data/model_prices/official-model-prices-r2.json) 与 [official-model-prices-r3.json](../../packages/contracts/data/model_prices/official-model-prices-r3.json)。
- **版本锁定与删除**：新建 Session 时按「启动参数 > 单模型默认 > 配置默认」锁定 `RunPolicy` 中的配置修订、模型名、推理强度、档位和密钥版本；后续改配置生成新修订且不重启服务，旧 Session 仍沿用原修订。有活跃 Run 或未完等待引用时禁止删除配置（返回 `model_config_in_use`）。

## 只读部署分析与故障调查

只读部署分析（`analysis_id`）和故障调查（`incident_id`）均使用 `ReadonlyRuntimeInput`，每次启动创建独立只读会话并单独计费，不占用开发任务预算，且全部工具只读，不修改仓库文件、不执行宿主机命令、不批准部署。

### 部署分析（`deployment_planner`）

从已登记源码发起，单次 `max_output_tokens` 默认 4096（1～1,000,000），可按需传入 `binding_id`（核对目标环境）和/或 `result_id`（核对构建、验收或部署结果）：

- `deployment_read_source`：读取本次提交下过滤后的文档、依赖清单和部署文件（默认 120 行、上限 160 行 / 8 KiB），自动屏蔽敏感路径并脱敏凭据文本。缺少 `cloudhelm.project.json` 时，输入上下文附带系统自动探测的 `suggested_descriptor` 供参考。
- `deployment_check_spec`：校验 Compose（`cloudhelm.compose-r3`）或 `cloudhelm.project.json` 草稿并返回字段路径与错误码。
- `deployment_read_target`：读取所选 `binding_id` 的目标平台、资源上限、支持步骤及最近一次节点上报。
- `deployment_read_result`：按 `result_id` 读取构建操作、正式验收报告、部署计划或部署操作的结构化详情。

服务端校验 `DeploymentHandoff` 中每条发现的文件行号均落在本轮实际读过的范围内，仅允许对应用目录内的 `Dockerfile`、`Containerfile`、`.dockerignore`、Compose 和 `cloudhelm.project.json` 提出完整文件内容，并自动生成统一 Diff 供用户审查与采纳。

### 故障调查（`operator`）

由故障创建时自动触发或在故障页手动启动，使用 `operations-tools-r2` 的 `incident_read`、`incident_version`、`incident_evidence` 三个工具，核对故障现场与 15 分钟证据窗口，完成后可在 `OperatorHandoff` 中给出 `request_restart` 或 `request_repair` 建议，详见[持续运维手册](operations.md)。

## 任务启动、续跑与多人协作

### 主要 HTTP 接口

| 接口 | 说明 |
| --- | --- |
| `POST /api/tasks/{task_id}/agent-runs` | 启动或续接开发/协调 Run（需 `task.command`，开发另需 `workspace.write`）。可选传 `role`、`session_id`、`expected_session_version`、`model_config_id`、`model_name`、`reasoning_effort`、`service_tier`、`max_output_tokens`、`human_message`（≤ 4096 字） |
| `POST /api/tasks/{task_id}/agent-runs/{run_id}/cancel` | 仅取消单条 Run：`queued` 直接转 `interrupted`（200）；`running` 写取消标记（202），待 Worker 停流保存已完成历史和请求记录后再转 `interrupted` 并暂停 Session |
| `POST /api/tasks/{task_id}/agent-sessions/{session_id}/delete` | 无活跃 Run 和未完等待时软删除会话并解除工作项绑定，保留历史审计与已发生费用 |
| `POST /api/tasks/{task_id}/review-runs` / `verification-runs` | 启动或续接只读审查（`named-review-r1`）或独立验证（`named-verify-r1`） |
| `GET /api/tasks/{task_id}/rework` 与 `POST .../rework/{receive,resolve}` | 查看返工队列、接收或凭新候选验证证据关闭返工 |
| `GET /api/tasks/{task_id}/interface-proposals` 与 `POST .../interface-proposals/{proposal_id}/resolve` | 查看多 Agent 公共接口变更提案（需 `resource.read`），或由有权限的用户人工处理已升级/待复核提案（需 `task.command`、`workspace.write`） |
| `GET/POST /api/(projects/{project_id}/)model-configs` 等 | 管理模型配置、默认项、加密密钥、在线测试（`/test`）和删除（`/{config_id}/delete`） |
| `GET /api/tasks/{task_id}/agent-summary` | 返回任务版本、工作项能力与预算、最近 8 个 Session（每 Session 8 个 Run）、8 个未完等待与费用汇总（需 `resource.read`、`operation.query`） |
| `GET /api/tasks/{task_id}/agent-runs/{run_id}` | 返回单轮终止原因、结构化 `handoff`、最多 256 条工具事件、128 条请求摘要与 64 条等待/证据引用 |
| `GET /api/tasks/{task_id}/agent-runs/{run_id}/stream?after=0` | `agent-stream-r1` SSE 实时展示流，25 秒窗口内由 PostgreSQL 通知唤醒读 `agent_run_stream_chunks`，空闲期释放数据库连接并按 5/8/12 秒退避等待（单 Run 上限 4096 帧、每批最多 256 帧） |
| `GET /api/tasks/{task_id}/agent-diff/{work_item_id}` | 查看工作区相对检出提交的当前差异（最多 16 文件、单文件 8 KiB、总计 32 KiB，脱敏敏感内容） |

### 续跑上下文衔接与历史压缩

- **增量续跑**：继续已有非空历史 Session 时，不再重发首轮全量上下文。若历史末尾存在未获模型回复的原用户请求且本轮无新补充意见，直接重发原请求；若有补充说明、接口变更通知或衔接上一轮回复，仅追加精简增量提示，必要时与末尾未回复请求合并，避免产生连续 `user` 消息。
- **语义保留历史压缩**：SDK 历史同时按紧凑 JSON 与 PostgreSQL `jsonb::text` 展开长度校验 **256 KiB**（`262,144` 字节，含 6 KiB 安全余量 `HISTORY_JSONB_SAFE_MARGIN_BYTES`）硬上限和 **196 KiB** 软阈值。超限时，`modules/agent_runtime/compaction.py` 不额外调用模型，分三层渐进压缩：先折叠最早完整工具调用块，再由宽到紧裁剪旧消息正文与过长思考片段（较近消息保留更多正文，错误与日志留尾，源码、差异与搜索留头），仍超限时再折叠本轮已完成块，始终不拆分工具调用与返回配对，也不改动未返回调用。折叠摘要（标记 `cloudhelm_history_compaction_v1`）保留任务目标（`task_goal`）、已修改文件清单（`modified_files`）、已读文件（`read_files`）、近期报错（`recent_errors`）、关键检查与分析发现（`key_findings`）以及涉及路径、操作/候选/环境/报告 ID 和工具计数，并推进 `epoch_id`（如 `:e1`、`:e2`）。
- **思考输出截断保护**：模型在思考阶段触及 `max_output_tokens` 且未产生工具调用或正文时，保留已生成的思考摘要供下一轮续跑接力。

### 多 Agent 协作、接口变更提案与需求修订

1. **分工规划**：新任务尚未动工时，可启动 `coordinator`（`named-coordinator-r3`）只读浏览基准源码并给出分工建议（`WorkPlan`，2～8 名开发者），确认后经 `POST /api/tasks/{task_id}/work-plan` 保存（或用 `work-plan/expand` 在已有单人工作区基础上扩容，用 `work-plan/consolidate` 收敛合并到单一接手人，用 `work-plan/transfer` 移交可写路径）。
2. **并行模型 Worker**：Worker 默认串行执行模型工作流；隔离环境下启动 Worker 时添加 `--experimental-parallel-models` 可将 `models` 队列并发设为 2。
3. **开发者间协作工具**：保存分工后，开发会话自动开放 8 个协作工具：5 个消息与差异工具（`message_send`、`message_inbox`、`message_process`、`message_await`、`peer_diff`）以及 3 个接口变更提案工具（`proposal_submit`、`proposal_await`、`proposal_list`）。`CollaborationSettings` 默认 `reply_timeout_minutes=120`、`rework_limit=3`。
4. **多 Agent 接口变更提案**：开发途中若发现需要修改跨模块公共类型、接口、路由或调整可写路径，活跃开发者可调用 `proposal_submit`（按 `proposal_key` 幂等去重）提交结构化提案，需要等结果再开工时调用 `proposal_await` 挂起，并可随时调用 `proposal_list` 查看历史记录。
   - **轻量复核与增量生效**：提案落入 `interface_change_proposals` 后，系统通过 `task.review_interface_proposal` 排队启动一轮 `coordinator`（`named-coordinator-r3`）轻量复核；协调者读取任务进度和待复核提案，按需通过 `peer_diff` 查看同事已提交候选改动，给出 `approved`、`rejected` 或 `human_decision_required` 结论。批准后在任务锁事务内增量更新共享 `contract`（`contract_revision` 递增）与受影响工作项的 `writable_globs`（支持 `path_grants` 新增授权与 `path_transfers` 路径转移，校验两两不重叠且不越出项目允许范围），只清空受影响项的过期候选，向 `interface_change_notices` 写入变更通知并唤醒等待该提案或需要调整（`modify`/`recheck`）的开发者，未受影响开发项保留原产出。
   - **冲突升级人工处理**：若路径转移涉及原开发者已修改过的文件（`interface_proposal_written_path_conflict`），或协调者判断存在破坏性需求分歧，系统会将提案标为 `escalated` 交由人工拍板。用户可通过 `GET /api/tasks/{task_id}/interface-proposals` 查看列表，并调用 `POST /api/tasks/{task_id}/interface-proposals/{proposal_id}/resolve` 提交人工处理结果。
5. **通用需求修订**：调用 `POST /api/tasks/{task_id}/work-plan/revise`（需 `task.command`、`workspace.write`、`operation.query`、`project.manage`、`fact.archive`），提交新 `goal`、`contract`、可选 `summary`/`affected_paths` 及覆盖全部在岗开发项的 `changes`（`modify` / `recheck` / `unchanged`）。不受影响且依赖未变的开发项可沿用原候选，其余按新输入版本重新开发和组合。
6. **任务暂停与恢复**：`POST /api/tasks/{task_id}/pause` 停止后续派发并排队核对在途操作；`POST /api/tasks/{task_id}/resume` 复查已满足的等待与因瞬时失败/超时/暂停进入 `paused` 的会话，过期输入、撤权或余额不足时记录 `resume_blocked_reason` 而不盲目重启。

## 流式调用、同 Run 自动重试与费用结算

- **流式与正文上限**：全部模型调用与在线探测强制 `stream=true`（Chat Completions 开启 `stream_options.include_usage=true`），单次请求正文上限 4 MiB（`MAX_REQUEST_BYTES`），单流空闲超时 600 秒。不启用宿主 shell、直连数据库或外部 MCP，拒绝非流式与后台模式。
- **同 Run 自动重试**：OpenAI Responses、OpenAI Chat Completions 与 Anthropic Messages 遇到网络抖动、超时、408/409/429/5xx 或 SSE 断流时，由 `modules/agent_runtime/sdk.py` 的 `run_turn()` 原地执行退避重试（单步最多 3 次、单轮最多 6 次，指数退避并遵守 `Retry-After`）。每次重试均经过 `_AdmittedTransport` 重新核对当前权限、任务控制版本、Session/Run 状态和剩余预算。
- **0 费用结算与未知对账**：建连前未送达（如连接失败、连接超时、连接池超时）或服务端返回 HTTP ≥ 400 且响应中无 usage 时，立刻写入 `no_charge_reason` 按 0 费用结算并释放该次预留。若 HTTP 200 SSE 流中途断开且未返回 usage，则保持 `unknown` 并保留预留额等待对账。
- **精确计费与预算**：使用 `Decimal` 按 Run 锁定的配置修订、实测 usage、长上下文阈值与 `service_tier_multipliers` 计算费用，计算费用与外部账单分开存储；`free` 模型不扣预算，协调和已分工工作项要求配置可计价（缺单价返回 `model_pricing_unavailable`）。每次请求前按请求字节加 8192 与 `max_output_tokens` 计算保守预留，超预算时仍记录本次费用并停发后续请求；迟到账单走 `RuntimeBilling.reconcile(...)` 核对补记。

## 通用开发环境与沙箱工具

### 通用容器开发环境

开发环境不再局限于单一语言模板，支持通用单容器配置 `container-dev-r1` 与多服务配置 `compose-dev-r1`（定义见 [workspace_development_recipe.py](../../services/dev-runner/workspace_development_recipe.py)）：

- 优先按项目根目录 `cloudhelm.project.json` 的 `dev_environment`（`image` / `dockerfile` / `setup_commands` / `start_services`）构建或拉起隔离开发容器。
- 未配置 `dev_environment` 时，按仓库清单自动匹配默认语言镜像：Go（`golang:1.23`）、Rust（`rust:1.83`）、Node（`node:22`）、Python（`python:3.12`）、Java（`eclipse-temurin:21`）、PHP（`php:8.3-cli`）、Ruby（`ruby:3.3`），其余默认 `alpine:3.20`。
- 自动按生态挂载离线缓存卷（`/cache/uv`、`/cache/npm`、`/cache/gomod`、`/cache/cargo`、`/cache/maven`、`/cache/composer`、`/cache/bundler`、`/cache/nuget`）。

### 开发者工具（`named-r6`）

内循环开启 `parallel_tool_calls=True`，单轮最多并发 8 个只读工具调用（`MAX_READ_ONLY_BATCH = 8`）；所有写入、沙箱执行、提交、构建和等待工具必须单独调用，不能与其他工具合并。模型侧使用下划线记名工具名，Gateway 内部动作名带点分隔：

| 分类 | 工具（内部动作名） | 能力与约束 |
| --- | --- | --- |
| 工作区只读 | `workspace.list_directory`、`workspace.read_file`、`workspace.search`、`workspace.status`、`workspace.diff`、`workspace.repo_map` | 只读当前工作项已检出工作区；单文件 ≤ 64 KiB、单次读 ≤ 160 行 / 8 KiB；`search` 支持字面量、正则、glob 与大小写开关；`repo_map` 输出多语言符号摘要；自动跳过敏感路径并脱敏 |
| 同步文件编辑 | `workspace.create_file`、`workspace.apply_patch`、`workspace.delete_file` | 不再要求传入预期工作区版本、写入版本或清单摘要；服务端自动核对工作区状态与实时 `writable_globs`，直接同步原子落盘并返回变更行数（`lines_added`/`lines_removed`/`total_lines`）与最新工作区版本、文件摘要及清单摘要（落盘异常时自动入队 DBOS 兜底）。`create_file` 支持 `create_parents=true`，`apply_patch` 支持最多 16 处顺序唯一替换，拒绝写入明显密钥或修改 `.gitmodules`/`.lfsconfig` |
| 开发环境 | `workspace.prepare_environment`、`workspace.control_environment`、`workspace.environment_status`、`workspace.environment_logs` | 异步准备、暂停（`suspend`）、恢复（`resume`）或销毁（`dispose`）隔离开发环境（需配合 `await_operation`），查询状态和脱敏实时日志（Agent 不可调用 `reset_data`）。共享主机上调用 `build_request` 前须先 `dispose` 开发环境释放重型资源 |
| 沙箱自测与调试 | `workspace.run_test`、`workspace.run_lint`、`workspace.http_probe`、`sandbox.exec` | 在断网、非 root、只读根、无 Docker socket/密钥、带 cgroup 限额的 `ready` 容器内执行测试、静态检查、内部 HTTP 探针或白名单命令。`sandbox_exec` 支持常见多语言工具链、`sqlite3`/`psql`/`redis-cli`、常规文本/文件调试命令以及 `env`、`timeout`、`xargs`、`sh -c`/`bash -c` 和经检查的 `python -c`/`node -e`（支持项目通过 `dev_environment.allowed_executables` 补充，仍拦截外联、提权、容器逃逸、`pip install`、危险环境变量与越出 `/workspace` 路径）。纯源码改动自动增量同步进现有开发容器（自定义常驻服务自动重启），无需重新 `resume` 或重建；锁文件、Dockerfile、构建镜像、迁移或服务配置变动时提示调用 `workspace_control_environment(action='resume')` 刷新。自测结果仅作开发线索，正式通过结论由[正式验收](verification.md)产出 |
| 规格与依赖 | `compose.validate`、`workspace.dependency_plan` | 按 `cloudhelm.compose-r3` 预检仓库内 Compose 或草稿并给出字段修改建议；检查依赖清单与锁文件摘要，引导离线缓存更新 |
| 候选与构建 | `workspace.submit_candidate`、`build.request`、`build.result` | 异步冻结工作区生成只读候选版本、提交容器镜像构建（均需配合 `await_operation`），并分页查看构建诊断日志（单次 4～8192 字节） |
| 联网查阅 | `web.search`、`web.fetch` | 仅项目开启联网且任务具备 `web.read` 权限时开放；搜索经本机 SearXNG（`CLOUDHELM_SEARXNG_ENABLED=1`，`127.0.0.1:18080`），抓取经 `url_safety.py` 拦截回环、私网、云元数据与 302 内网跳转。默认每轮限 10 次搜索、15 次抓取，结果带 `untrusted_web_content` 标记；开发和构建容器始终断网 |

### 工具报错现场线索

工具调用被拒绝时，网关通过 `modules/agent_runtime/tool_errors.py` 返回脱敏后的现场线索，便于模型一次定位并修正：

- **补丁失配与歧义**：`workspace_patch_no_match` 返回失配块序号（`hunk_index`/`hunk_number`）、当前 `file_digest`、总行数、换行符或缩进差异提示以及最相近代码段的脱敏行号片段（`nearest_match`）；`workspace_patch_ambiguous` 返回命中次数与行号列表（`match_lines`）。
- **路径权限与文件缺失**：`workspace_path_not_assigned` 明确区分命中受保护规则（`reason="protected_path"`）与超出当前工作项可写范围（`reason="outside_writable_globs"`），并附当前 `writable_globs`；文件不存在时附同目录相近文件（`nearby_files`），缺少父目录时提示传入 `create_parents=true`。
- **沙箱命令被拒**：返回具体拒绝原因与提示（如禁止命令、敏感路径、越出 `/workspace` 或非法子命令）；命令不在白名单时附当前可用命令列表（`allowed_executables`）。

## 工程上下文加载、执行循环与崩溃恢复

- **上下文装配**：Worker 从精确基准 commit 通过 `GitObjectStore` 装配需求、验收配置、祖先目录 `AGENTS.md`、最多 8 段 `source_reads`（每片 ≤ 160 行、单文件 ≤ 64 KiB、合计 ≤ 32 KiB）及人工交还差异（最多 32 项变更、前 8 项 diff ≤ 8 KiB），总 prompt 上限 64 KiB。在事务外装配并做敏感路径过滤与脱敏，发首个模型请求前再次复核权限与工作项绑定。
- **执行循环与交接**：`RunPolicy.max_no_progress_calls` 默认 8（2～16），相同工具、参数和有效反馈连续重复达上限即停并暂停 Session。模型以 `DevelopmentHandoff` 交接（`candidate_ready` 须带已确认的 `candidate_operation_id`，由服务端回查候选记录后再标记工作项为 `submitted`）；遇 `continue_required` 或输出 token 上限时，按项目 `max_auto_continue_rounds`（默认 8，可设 0～32）自动续跑。
- **异步等待**：`submit_operation`、`query_operation`、`await_operation` 将提交与等待解耦。操作尚未终态时，`await_operation` 保存历史并登记绑定 `tool_call_id` 的 `WaitCondition` 后结束当前 Run；操作终态落库时在同一事务检查并唤醒，建新 Run 把工具结果接回原 `tool_call_id`。
- **崩溃恢复与未配对工具核对**：DBOS 工作流仅传递 `run_id` 等最小引用，完整历史存于业务表。Worker 崩溃后沿原 Run 恢复；已有请求记录但缺少响应时停止自动重发并要求对账。手动续跑若发现上轮中断残留未配对工具调用，写命令与 `build.request` 按幂等前缀回查原记录，已启动的正式验收阶段保持 `verification_phase_outcome_unknown`，只读工具返回安全中断失败供模型按需重查。
