# 日常检查与测试命令

仓库将全部静态契约校验、领域集成测试与通用端到端测试统一组织在 `tests/` 目录下，本文为全仓唯一的日常检查与测试命令入口。Linux 后端命令在 WSL `Ubuntu-24.04` 仓库根目录运行，Windows Desktop 命令直接在 Windows PowerShell 执行。纯文档改动无需重跑数据库、模型或容器测试。

## 1. CI 必跑静态检查（`仓库验证` / `check`）

GitHub Actions 工作流 [.github/workflows/check.yml](../../.github/workflows/check.yml) 在每次推送与 PR 时运行以下核心检查（可在 WSL 仓库根目录本地复跑）：

| 命令 | 检查内容 |
| --- | --- |
| `uv sync --locked` | 核对根目录 `pyproject.toml` 与 `uv.lock` 一致 |
| `uv run --frozen python -m tests.contracts.rules` | 校验 `packages/contracts/` 源码语法及 `identity`、`resources`、`task`、`permits`、`preview` 五组核心契约规则 |
| `uv run --frozen python -m tests.contracts.architecture_boundaries` | 校验 `modules/` 零反向导入 `services`、零跨域导入私有符号、零跨域直写他域表、零业务域双向循环依赖及全局无环 DAG 拓扑约束 |
| `uv run --frozen python -m tests.contracts.database_migrations` | 校验 Alembic 迁移脚本线性单链（单根、单 head 且与 `BUSINESS_REVISION` 一致）及迁移表/索引与 SQLAlchemy 元数据一致 |
| `uv run --frozen python -m tests.contracts.public_openapi` | 校验 Hub API、Remote Agent 与 Runner 三份 OpenAPI 快照（`packages/contracts/openapi/{hub,remote,runner}.json`）与现行代码完全一致 |
| `uv run --frozen python -m tests.contracts.workspace_git` | 校验 Git 文件视图、安全路径、符号链接防护与读取大小上限 |
| `uv run --frozen python -m tests.contracts.artifact_content` | 校验 OCI 归档结构、摘要计算、成员路径与超限拒绝规则 |
| `uv run --frozen python -m tests.contracts.node_scripts` | 校验 `node_tools`、`node_connect`、`node_builder` 与 `node_services` 的参数与环境变量解析、安全路径约束、默认无头行为及 systemd 单元渲染 |
| `uv run --frozen python -m tests.contracts.remote_bundle` | 校验 Remote Agent 独立归档的重复打包一致性、传递依赖自包含与控制面隔离、`requirements-remote.txt` 完整性，以及解压后在隔离环境运行 `--help` 与导入核心模块 |
| `uv run --frozen python -m tests.contracts.stack_runtime` | 校验 `L1`/`L2`/`L3` 运行栈配置加载、Nginx HTTPS 反向代理模板渲染（回环与 UDS 上游）、实例统一 CA 与 SAN 证书续签、`ResourceHost` 自动配置生成及 `scripts.stack.cli` 子命令参数 |
| `uv run --frozen python -m tests.contracts.docs_consistency` | 校验现行文档相对链接、标题锚点、单一来源基线一致性及禁用阶段代号残留 |
| `uv lock --check --directory examples/standalone-project/backend` | 校验独立示例后端依赖锁未漂移 |
| `npm --prefix examples/standalone-project/frontend run build` | 构建独立示例前端 |
| `node apps/desktop/scripts/generate-hub-contract.mjs --check` | 校验 Desktop 生成的 TS 契约类型与 Rust 路由白名单与 `hub.json` 一致 |
| `npm --prefix apps/desktop run test` | 运行 Desktop 前端单元测试与组件集成测试（Vitest + Testing Library，13 个测试文件 / 96 条用例） |
| `npm --prefix apps/desktop run build` | 运行 Desktop TypeScript 类型检查与 Vite 构建 |
| `git show --format= --check HEAD` | 检查提交空白字符与换行差异格式 |

本地离线复跑上述 Python 契约校验时，可将 `uv run --frozen python` 替换为 `uv run --locked --offline --no-sync python -B`。CI 同时验证仓库必需文件清单、UTF-8 编码、禁用入库路径（`.thesis-work`、`.venv`、`node_modules`、`__pycache__`、`.env` 与私钥文件）、后端全部 Python 模块语法与内部导入完整性、核心模型 JSON Schema 以及独立示例后端 OpenAPI 快照。

## 2. 领域集成测试（`tests.integration.*`）

在 WSL 仓库根目录运行，均使用自动创建并清理的隔离临时数据库或临时目录，按改动范围选跑：

```bash
# 示例前缀
uv run --locked --offline --no-sync python -B -m <模块路径>
```

| 领域 | 模块路径 | 覆盖内容 |
| --- | --- | --- |
| 数据库 | `tests.integration.database.init_and_roles` | 空库 Alembic 初始化、`api`/`worker` 角色权限隔离、并发互斥与事务回滚 |
| 数据库增量迁移 | `tests.integration.database.incremental_migration` | 从 `0001_hub_baseline` 写入真实业务数据后执行 `upgrade_database` 升至最新 head，核对数据保留、表/列/索引对齐、权限刷新、幂等重入与断点续跑 |
| 身份登录与双令牌会话 | `tests.integration.identity.password_and_pairing_login` | 账号密码设置与登录（5 次失败锁定）、双令牌刷新轮换与重放自动吊销、`revoke` 幂等吊销、改密联动吊销其他会话、拒绝旧版 `ch1_` 及误用 `chr1_` 令牌、短令牌 TTL 边界、一次性配对码生成与防重放兑换、登出吊销、统一中文错误响应与单安装节点硬上限校验 |
| 实时同步 | `tests.integration.sync.snapshot_and_stream` | 项目首屏概览（`overview-r1`）、增量游标分发（`sync-r1`）、`modules/sync/` 零反向依赖、权限重建与 SSE |
| 查询一致性与索引 | `tests.integration.queries.consistency` | 交叉验证任务/概览/待办/交付/部署/Release 与单对象详情一致、收件箱截断提示、部署按状态 SQL 游标分页及核心表 `EXPLAIN ANALYZE` 走索引 |
| 查询阶段判定 | `tests.integration.queries.task_awaiting_reply` | 任务 `awaiting_reply`（「等待回复」）阶段纯内存判定矩阵，以及真实数据库下任务单查、批量任务列表与收件箱的阶段一致性校验 |
| 分页查询与无人值守 | `tests.integration.queries.pagination_and_autopilot_e2e` | 大规模分页与双版本配置待办、空闲/活跃日志 SSE 与 1 vs 8 工作区 SQL 实测、全链路 `delivery_id` 反查、7 类等待唤醒及 3 组无人值守端到端场景（含重启 Worker） |
| 全栈联验套件 | `tests.integration.end_to_end_stack`（支持 `--with-unattended`、`--groups`、`--json-out`） | 空库与双空账本联合初始化、独立 API/Worker/Runner/Remote 多进程协作与单实例锁验证，以及十组端到端交付与运维场景（含迁移三态中断核对、本地 Webhook 告警复发链与真实多服务 Docker 换证不重启无关服务） |
| 研发协作 | `tests.integration.collaboration.autopilot_development` | 单/多 Agent 自动推进、验收、返工、合入完成、发布预检与故障处置 |
| 研发协作 | `tests.integration.collaboration.task_start` / `task_resume` / `task_cleanup` | 任务启动、暂停恢复、接管交还后自动续跑与软删除清理 |
| 研发协作 | `tests.integration.collaboration.task_title_and_pin` | 任务占位标题提取、`PATCH /api/tasks/{task_id}` 改名与置顶（含已完成任务、声明不可变与乐观锁）、置顶优先多页游标分页及任务标题与置顶迁移脚本升降级往返 |
| 研发协作 | `tests.integration.collaboration.stream_context_and_tokens` | 实时流去 4096 上限与会话游标滚动清理（含游标过期 `reset`）、尾部优先（`tail`）与向上翻页（`before`）时间线、4 MiB 连续上下文前缀保护压缩，以及会话最近精确请求指标持久化与跨 Run 累计用量统计 |
| 研发协作 | `tests.integration.collaboration.task_workflow_policy` | 任务流程裁剪（`code_only` 跳过构建直接合入、`keep_candidate` 仅保留改动结单、单任务覆写交付终点与 `full` 模式兼容校验） |
| 源码测试与发布 | `tests.integration.releases.source_verifications` | 独立源码测试三模式（`commands` / `acceptance` / `ai_review`）、`GET /source-acceptances`、自动补跑验收与 `stop_after="release"` 只打包不部署 |
| 文件管理服务 | `tests.contracts.file_management_services` | 托管裸仓与任务工作区的树浏览、多格式预览、原子编辑、批量上传/ZIP 解包与并发/路径/敏感文件防护 |
| 研发协作 | `tests.integration.collaboration.task_source_branch` / `git_push` | 源分支切换、跟踪最新提交、托管仓库推送与自动推送核对 |
| 研发协作 | `tests.integration.collaboration.session_steer_and_queue` | 连续会话、运行中引导（`steer`）与流式立即打断、排队消息（`queue`）编辑/撤回/转引导、同会话切模型与多会话并发 |
| 研发协作 | `tests.integration.collaboration.dynamic_subagents` | 动态子 Agent 编排（`write_isolated` / `read_only`）、隔离工作区并行、三方合并与冲突处理、并行子 Agent 后主候选直接入队回归验证、单子 Agent 停止与任务取消级联 |
| 研发协作 | `tests.integration.collaboration.tool_io_and_session_stream` | 工具 64 KiB 完整脱敏 IO 落盘与按需查询、会话时间线分页、会话级实时流（`agent-session-stream-r1`）与定期清理 |
| 研发协作 | `tests.integration.collaboration.writable_paths_and_handoff` | 可写路径隔离、人工接管交还与文件来源追踪 |
| 开发环境清理 | `tests.integration.sandboxes.cancel_task_disposes_dev_env` | 任务取消时自动停止并销毁托管开发环境、核对 ResourceHost 执行结果并确认资源预留释放 |
| 研发协作 | `tests.integration.collaboration.rework_feedback` / `human_retest` / `merge_queue` | 返工闭环、人工测试打回复测与按分支合并队列 |
| 研发协作 | `tests.integration.collaboration.sse_usage_parsing` | SSE 与 JSON 模型用量解析回归，覆盖 OpenAI Responses/Chat Completions 透传 `cache_creation_input_tokens: 0` 防重复计费、Anthropic 原生累加及 20 轮真实缓存原始用量零误差校验 |
| 研发协作 | `tests.integration.collaboration.github_actions` | GitHub Actions 获批工作流只读关联、二次核对触发与原操作查询 |
| 执行与资源 | `tests.integration.execution.host_capacity` / `resource_access` | 共享宿主机物理容量核算、跨项目占用隔离与资源查询权限 |
| 执行与资源 | `tests.integration.execution.operation_isolation` / `runner_binding` / `runner_ledger` | 操作隔离、独立 Runner 绑定、资源预留账本与停止核对 |
| 源码构建与发布 | `tests.integration.releases.source_build_and_release` | 独立仓库与 `SourceRevision`、零任务构建与复用、多副本制品切换、发布验证与测试配置隔离、独立 Release 与证据撤销、三路失败分流及按序部署续跑 |
| 发布验证诊断留证 | `tests.integration.releases.validation_diagnostics` | 发布验证失败删容器前的脱敏状态与日志留证、事件落盘与摘要兼容、操作详情诊断透传、任务单批查摘要一致及错误词典覆盖 |
| 交付与部署 | `tests.integration.delivery.worker_orchestration` | 持久队列持久化卷与 healthcheck 校验、非 HTTP Worker 心跳/exec 就绪探针、在途消息排空、先停旧后启新零重叠交接及排空超时拦停 |
| 交付与部署 | `tests.integration.delivery.environment_deployment_lifecycle` | 逐服务线上版本与三态密钥、统一回滚计划与迁移兼容拦截、按步骤最小化下发密钥与机密文件 `0400`/`0440` 属主校验、独立维护权限与在线许可、分批探针与异步采证、预授权撤权停止与首轮监测唤醒 |
| 交付与部署 | `tests.integration.delivery.deployment_requirements` / `deployment_materials` / `deployment_analysis` | 静态部署要求检查、分析材料脱敏、只读 AI 部署分析与建议采纳 |
| 交付与部署 | `tests.integration.delivery.deployment_authorization` / `release_preview` / `release_request_order` | 环境预授权、发布前验证与请求排序 |
| 交付与部署 | `tests.integration.delivery.secrets_and_mounts` / `dual_env_static_site` / `node_artifact_handoff` / `archive_closeout` | 托管密钥与只读挂载、单机多环境共存、同机只读归档交接与迁移前清理 |
| 应用预览 | `tests.integration.previews.preview_modes_and_review` / `preview_containers` | `web_http`/`api_http`/`none` 预览、产物核验与真实容器预览（容器测试需 WSL root 临时 systemd） |
| 联网工具 | `tests.integration.tool_gateway.web_tools` | URL/SSRF 拦截、302 跳转校验、SearXNG 适配、HTML 提取、配额与防死循环 |
| 运维与保留清理 | `tests.integration.operations.retention` | DBOS 终态工作流与高频业务表按保留窗口清理（含 `sync_streams.retained_from` 同步推进）、数据库服务禁重启降级链及通知摘要重试不丢失 |
| 运维与宿主回归 | `tests.integration.operations.retained_service_and_host_hooks` | 独立资源宿主/构建恢复入口钩子装配、保留服务容器停机不误报配置漂移（真实漂移仍拦截），以及直接源码构建遵循先鉴权后锁 `projects` 全局锁序 |
| 运维与自动处置 | `tests.integration.operations.monitoring_and_remediation` | 秒级探针调度与漏采隔离、事故按服务分组与复发新建、通知尝试留痕与不明状态回查/核对、多轮调查、多次修复及故障自动处置 |
| 运维与备份 | `tests.integration.operations.incident_investigation` | 独立故障只读调查、自动启动、人工重试与费用对账 |
| 运维与备份 | `tests.integration.operations.backup_restore` / `oci_backup` / `oci_selection_backup` | 控制库备份演练、OCI 归档选择性备份与恢复校验 |

## 3. 通用端到端测试（`tests.e2e.*`）

端到端测试在 WSL 下联动真实 PostgreSQL、Docker、Hub API、Dev Runner 与 Remote Agent，运行结束自动清理容器、网络、卷与临时目录：

| 模块路径 | 验证范围 |
| --- | --- |
| `tests.e2e.universal_intake_build` | 通用项目源码导入、`cloudhelm.project.json` 校验与 `build-definition-r6` 容器构建 |
| `tests.e2e.universal_compose_release` | 通用多服务 Compose 编译（29 个安全服务字段及原生 `secrets`/`env_file` 转换）、Release 打包与部署计划生成 |
| `tests.e2e.universal_preview_proxy` | 多入口应用预览、HTTP/WebSocket 反向代理与一次票据撤销 |
| `tests.e2e.universal_monitoring` | 多探针监控、零端口容器故障、多渠道告警、脱敏实时日志流、多服务重启、在线备份还原、常规回滚与本机应急 |
| `tests.e2e.universal_project_matrix` | 多语言/多架构项目矩阵综合验收 |

## 4. 存储维护与参考样例检查

```bash
# WSL：检查开发存储池挂载、配额与保护机制
uv run --locked --offline --no-sync python -B -m services.dev-runner.development_storage_maintenance verify-pool

# 已启动独立示例服务时，运行独立 HTTP 验收脚本（保持脚本原样不改）
uv run --locked --offline --no-sync python -B docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:58080
```

## 5. Windows Desktop 检查

修改 Hub API 或桌面端代码后，在 Windows 仓库根目录核对全量契约产物，运行前端自动化测试、前端构建、Rust 单测，并在发版时构建正式安装包：

```powershell
# 校验 apps/desktop/src/hub-contract.generated.ts 与 src-tauri/src/routes_generated.rs 与 hub.json 一致
node apps/desktop/scripts/generate-hub-contract.mjs --check

# 若提示过期，重新生成后再核对一次
node apps/desktop/scripts/generate-hub-contract.mjs

# 前端单元测试与组件测试（Vitest + Testing Library，当前 13 个测试文件 / 96 条用例）
npm.cmd --prefix apps/desktop run test

# TypeScript 类型检查与 Vite 构建
npm.cmd --prefix apps/desktop run build

# Tauri / Rust 原生层单元测试（锁依赖离线模式，当前 42 条用例）
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline

# 校验正式包内嵌前端资源编译时（先完成上面的前端 build 生成 apps/desktop/dist），加上 --features custom-protocol
cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline --features custom-protocol

# 构建 Windows NSIS 正式安装包
npm.cmd --prefix apps/desktop run desktop:package
```

CI 在 Linux 环境中执行 Desktop 全量契约核对、前端自动化测试（13 个文件 / 96 条用例）与前端构建；Rust/Tauri 编译（含 `--features custom-protocol` 正式包内嵌模式检查）、42 条 Rust 单元测试、正式安装包打包及原生窗口验证须在 Windows 本机完成，详见[Desktop 客户端说明](desktop.md)。
