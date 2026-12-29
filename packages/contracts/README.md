# 契约定义（`packages/contracts`）

本目录维护 CloudHelm 跨端和跨模块共享的数据模型、对外接口快照以及内置模型定价数据。所有模型只描述数据结构和纯校验规则，不依赖 `modules/`、`services/` 或数据库实现，模块之间保持单向依赖、无循环导入。

## 目录结构

| 目录 | 职责说明 |
| --- | --- |
| `common/` | 公共基础类型（`Contract`、`Identifier`、`Digest`、`Revision`、`delivery_digest`）与工程引用定义 |
| `workflow/` | 命令持久化信封、业务事件信封与 DBOS 工作流派发参数 |
| `identity/` | 主体、权限范围、规范化摘要、幂等校验规则与当前登录会话、成员角色视图 |
| `projects/` | 项目基本配置、自动化策略、项目描述文件、代码来源与部署需求分析 |
| `tasks/` | 任务生命周期控制、创建与元数据更新（改名/置顶）请求、状态结果、工作项与返工记录 |
| `workspaces/` | Git 提交与文件视图、工作区记录、文件上传与修改请求、候选提交及人工接管 |
| `integration/` | 候选锁定与组合、合并队列、正式验收、产品检查、人工测试与 GitHub Actions |
| `releases/` | 容器构建请求与记录、OCI 归档校验、镜像仓库来源、Compose 规格与数据库迁移链 |
| `deployments/` | 发布清单、环境绑定、部署计划与审批、准备与就绪检查、环境密钥、许可、取消与清理 |
| `maintenance/` | 服务重启、数据备份与恢复、本机应急维护与交还审批 |
| `operations/` | 探测策略与报告、配置漂移、运行证据采样、故障单、故障调查、修复回合并与预算排序控制 |
| `agent/` | Agent 连续会话树、运行中引导/排队输入、会话级流式展示（`agent-session-stream-r1`）、工具脱敏完整 IO、动态子 Agent 编排（`subagents.py`）、运行时上下文、模型配置与费用、工具协议（`named-r7`、`named-subagent-write-r1`、`named-subagent-readonly-r1` 等）及各角色工具参数（含同步编辑 `workspace_edits.py` 与沙箱命令校验 `workspace_sandbox.py`） |
| `execution/` | 宿主机资源池配额、执行器预留与释放协议、开发工作盘引用 |
| `nodes/` | Remote Agent 与独立开发 Runner 的通信通道、SSH 引导安装及节点能力检查 |
| `sandboxes/` | 工作区可变开发环境生命周期、预览访问策略与预览环境实例管理 |
| `queries/` | 面向桌面端的项目概览、游标分页列表与增量同步、收件箱、交付进度、项目运维汇总与运行底座健康视图 |
| `openapi/` | 由 Hub API、Remote Agent 与 Runner 导出的 OpenAPI 快照（`hub.json`、`remote.json`、`runner.json`） |
| `data/model_prices/` | 内置官方模型定价快照（`official-model-prices-r2.json`、`official-model-prices-r3.json`） |

## 近期关键契约说明

- **`tasks/requests.py` 与 `tasks/results.py`**：新增 `UpdateTaskMetadataRequest`（对应 `PATCH /api/tasks/{task_id}`，校验乐观锁 `expected_version`，支持修改任意未删除任务的自定义展示标题 `title` 与置顶状态 `pinned`，空更新或空白标题返回 `422`）；`ProjectDevelopment.title` 改为可选，留空时由 `derive_task_title_from_goal` 清洗 Markdown 并在标点处自然截断生成占位标题；`TaskView` 新增顶层展示 `title`、`pinned` 与 `pinned_at`，`TaskCommandResult.outcome` 新增 `"updated"`；`TaskStage` 新增 `"awaiting_reply"`（「等待回复」），用于主开发会话已回复完毕停在 `waiting_input` 且无活跃 Run 或后台自动推进任务时与开发中状态明确区分。
- **`agent/subagents.py` 与 `agent/sessions.py`**：定义动态子 Agent 编排参数与结果（`agent_spawn`、`agent_send`、`agent_status`、`agent_wait`、`agent_integrate`、`agent_cancel`），以及连续会话树（`primary`/`subagent_write`/`subagent_readonly`/`specialist`）、运行中插话输入（`steer`/`queue`）与时间线归档契约。`AgentSessionTimelinePage` 新增 `prev_cursor`、`has_older`、`latest_turn_seq` 与 `stream_cursor`，配合 `tail`/`before` 查询参数支持旧对话尾部优先加载、上滑翻页与实时流衔接；`AgentSessionStreamFrame` 通过 `(request_sequence, part_index)` 标记思考/正文步骤键消除重连重复消息；新增跨 Run 累计用量模型 `AgentSessionCumulativeUsage`（缺失用量的请求单独计入 `unknown_usage_request_count`），扩展 `AgentSessionMetrics`（新增 `live`、`cache_write_tokens`、`session_usage`）与 `TaskAgentSessionSummary`（新增 `last_metrics`、`cumulative_usage`），把当前上下文窗口与本会话累计消耗拆开表示；另含会话流状态心跳帧 `AgentSessionStreamStatus.pending_inputs` 及单次工具调用完整脱敏详情 `AgentToolIoView`（含 6 种 `display_kind`：`diff`/`terminal`/`code`/`search`/`subagent`/`json`，与 `truncated` 截断标记）。
- **`queries/pages.py`**：`TaskSummaryItem` 包含置顶字段（`pinned`、`pinned_at`）与轻量统计字段（`subagent_count`、`active_subagent_count`、`changed_files_count`、`lines_added`、`lines_removed`），配合置顶优先分页游标供桌面端左侧任务栏排序展示。
- **`agent/workspace_edits.py`**：工作区文件写操作参数（`WorkspaceCreateFile`、`WorkspaceApplyPatch`、`WorkspaceDeleteFile`）仅需传入 `workspace_id`、`path` 与编辑内容，由服务端自动核对工作区状态与实时可写范围；支持同轮多文件批量写以及与只读工具混批调用（单轮最多 8 个，并发只读后按序落盘写操作）。
- **`agent/workspace_sandbox.py`**：放宽隔离开发沙箱的常用测试与调试命令白名单（含多语言工具链、`sqlite3`/`psql`/`redis-cli`、常规文本/文件命令以及 `env`、`timeout`、`xargs`、`sh -c`/`bash -c` 和经语法检查的 `python -c`/`node -e`），通过 `SandboxCommandError` 返回脱敏拒绝原因与可用命令列表，同时拦截网络外联、提权、容器逃逸、敏感路径、危险环境变量及越出 `/workspace` 的路径。
- **`agent/turns.py` 与 `agent/tool_protocol.py`**：主会话开发角色工具协议升级至 `named-r7`（含基础开发工具与 6 个子 Agent 编排工具），新增写代码子 Agent（`named-subagent-write-r1`）与只读子 Agent（`named-subagent-readonly-r1`）工具协议。

## 校验方式

在 WSL 仓库根目录运行以下命令，分别验证契约规则与对外 OpenAPI 快照：

```bash
uv run --locked --offline --no-sync python -B -m tests.contracts.rules
uv run --locked --offline --no-sync python -B -m tests.contracts.public_openapi
```

修改 `openapi/hub.json` 后，可在 Windows 端运行以下命令同步或检查桌面端全量类型与路由定义（完整协议版本与路径统计见[支持矩阵 §1](../../docs/acceptance/support-matrix.md#1-当前组件与协议基线)）：

```powershell
node apps/desktop/scripts/generate-hub-contract.mjs --check
```
