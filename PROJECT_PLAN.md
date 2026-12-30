# CloudHelm 项目执行计划

> 修订日期：2026-12-30（Asia/Shanghai）
> 设计依据：[云舵 CloudHelm 毕设设计书](云舵%20CloudHelm%20毕设设计书.md)（`v4.14`）与[详细设计索引](docs/design/README.md#2-版本规则)（`v4.14.0`）
> 实际进展与验证记录见[项目进度](PROJECT_PROGRESS.md)，组件基线与实测覆盖范围见[支持矩阵](docs/acceptance/support-matrix.md)。

## 1. 当前基线

| 维度 | 当前基线 | 参考入口 |
| --- | --- | --- |
| 日常开发分支 | `dev`（合入 `main` 须经 PR 且 CI `仓库验证 / check` 通过） | [GitHub 协作与合并流程](docs/GitHub协作与合并流程.md) |
| 软件版本 | `0.35.0` | [pyproject.toml](pyproject.toml) |
| 工作流应用版本 | `0.21.0`（DBOS Python `3.2.0`，单 Worker 10 队列） | [Hub Worker 说明](services/hub-worker/README.md) |
| 对外接口协议 | Hub API `hub-api-r44`、Remote `0.16.0`、Runner `0.4.0`、`overview-r1`、`sync-r1`、`inbox-r1`、`agent-session-stream-r1` | [契约目录](packages/contracts/README.md) · [OpenAPI 快照](packages/contracts/openapi/) |
| 数据库与迁移方式 | 线性 Alembic 增量迁移（基线 `0001_hub_baseline` → 当前 `0008_dual_token_sessions`，8 步线性链，业务表 `cloudhelm` 127 张 / 111 索引，与 `dbos` 分 Schema） | [Hub 数据库初始化与增量迁移](docs/development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列) |

各组件保持同版配对；平台数据库支持空库初始化与标准 Alembic 线性增量升级（`database.manage upgrade`），保留原有项目、任务和运行数据。业务应用数据库按 Release 绑定的线性迁移链升级，与平台迁移互不影响。

## 2. 已完成的架构演进与工程治理

系统已全面完成以“软件项目和长期运行环境”为中心的后端架构治理、桌面端体验重塑与三端真实跨机实测，相关长期架构边界定案见[项目交付与权限边界决定](docs/decisions/project-delivery-boundaries.md)：

| 主题 | 状态 | 核心交付与验收入口 |
| --- | --- | --- |
| 查询状态统一、数据库索引与数据保留清理 | 已完成 | 消除查询与领域判定漂移，补齐核心表索引、连接池预算与 15 分钟窗口清理任务 |
| Agent 内循环优化与多 Agent 接口提案协同 | 已完成 | 只读工具并发、同步原子单文件编辑、报错现场线索、语义压缩与真模型开发闭环 |
| 后端严格 DAG 架构治理、增量迁移与非 HTTP Worker 编排 | 已完成 | 25 域 17 层严格无环 DAG、拆分超千行模块、Alembic 线性增量迁移与 `x-cloudhelm.workloads` 零重叠排空交接 |
| 桌面端全量契约生成、双层体验与 Windows 安装包 | 已完成 | 建立基于 `hub.json` 的全量 TS 契约与 Rust 路由白名单生成机制，完成账号密码/配对码登录、日常/专家双层体验与 Windows NSIS 安装包构建流程 |
| 文档单一来源瘦身、CI 防漂移与全量跨机实测 | 已完成 | 删除过时重构过程草稿、接入 `tests.contracts.docs_consistency` 防漂移与阶段标记拦截、全量 5 套 E2E 全绿（[通用验收](docs/acceptance/universal-dev.md)）与 `O-02`～`O-06` 实机闭环（[跨机实测记录](docs/acceptance/cross-host-verification.md)） |
| 真实 LLM 对照实验、双机半小时容量压测与最终收口 | 已完成 | 完成 3 类冻结任务单/多 Agent 实跑、20 判定点版本化证据拦截与 Prompt 缓存对照（[LLM 实验报告](docs/acceptance/llm-experiment-report.md)），在 `10.8.0.88` + `10.8.0.4` 完成 31 分钟五类混合负载压测并修复 4 项现场暴露缺陷（[容量压测报告](docs/acceptance/capacity-soak-report.md)），同步交付[答辩演示脚本](docs/acceptance/defense-demo-script.md)与 Windows 安装包全量核验 |
| Agent Harness 与对话式协作桌面端改造（步骤一～步骤七） | 已完成 | 按[改造计划](docs/implementation/agent-harness-conversational-ui-plan.md)完成全部 7 步：移除静态单/多模式与只读协调者，落地步进执行循环、运行中 `steer`/`queue` 插话、主会话动态子 Agent 并行与隔离合并、工具完整脱敏 IO、会话级时间线与 `agent-session-stream-r1`、全 5 界面 Apple HIG 减噪重构、远端 Hub 平滑升级与真实模型上线闭环 |

### 步骤七交付核对（已完成）

- [x] **远端 Hub 升级与节点重连**：`10.8.0.88`（`https://10.8.0.88:19444`）先做全量二进制数据库备份，再从 `0003_user_login_and_pairing` 平滑升至 `0004_agent_harness_threads`（5 条历史会话完整保留），远端节点 `10.8.0.4` 自动重连。
- [x] **真实模型端到端交付验证与缺陷修复**：原生 Windows 桌面端直连 `deepseek-flash` 跑通流式对话、工具 IO、`queue`/`steer` 流式打断，以及双模块并行子 Agent（2 写隔离 + 1 只读审查）合并、验收、合入并真实部署上线 `10.8.0.4:58180`；同步修复任务取消未清理开发环境与可选子工作项阻塞主候选入队 2 项后端缺陷并补齐回归测试。
- [x] **桌面端 Apple HIG 全面打磨、原生打包与动态巡检**：完成任务工作台互斥右侧功能栏与多标签子 Agent 侧边栏、其余 4 界面减噪重构及浏览器行为屏蔽；产出 `CloudHelm_0.35.0_x64-setup.exe`（`6.09 MiB`），在最新版原生 `cloudhelm-desktop.exe` 上完成全 5 界面 `1440×900` 浅/深色与 `1100×800` 窄屏零溢出动态巡检。
- [x] **任务自动标题、改名与置顶**：提供 `PATCH /api/tasks/{task_id}`（`UpdateTaskMetadataRequest`）修改任意未删除任务的展示标题与置顶状态；新建任务空态移除手动标题栏，先由首条消息提取占位标题并在主会话首次启动时由 AI 并行生成简短标题（已手动改名不覆盖），左侧任务栏支持置顶优先排序与右键/快捷菜单「置顶任务 / 取消置顶」「修改标题」行内编辑，并去除输入框内多余的蓝色聚焦框。
- [x] **实时流去上限、本地加密缓存、4 MiB 上下文与等待回复阶段**：取消实时流 4096 硬上限并改用会话级单调递增 `session_seq` 游标、步骤键去重与归档旧分片滚动清理（游标过期推送 `reset`），新增旧对话尾部优先（`tail`）与上滑分页（`before`）加载、Desktop Rust 按账号隔离的 AES-256-GCM + DPAPI + SQLite 本地加密对话缓存、4 MiB 连续上下文前缀保护压缩与跨 Run 累计用量统计、工作空间同轮多文件写与读写混合批次，以及 `TaskStage` 新增 `awaiting_reply`（「等待回复」）。
- [x] **按需流程裁剪、独立测试/发布与项目文件工作台**：新增源码测试、按需任务流程裁剪与项目/工作区文件工作台，支持新建任务选择全流程/只改代码/只测试/只发布、独立源码测试与自动补测、项目裸仓与任务工作区文件树/预览/在线读写/原生上传下载、本地目录建仓，以及对话内粘贴上传与美化下载链接。
- [x] **双 Token 认证、多账户一键登录与旧令牌文件清理（`0008_dual_token_sessions` / `hub-api-r44`）**：新增第 8 步线性迁移 `0008_dual_token_sessions`（127 张业务表、111 个索引），OpenAPI 升级至 `hub-api-r44`（226 条路径 / 276 个操作 / 536 个模型，桌面端同步 `536` 个 TS 模型 + `3` 别名与 `229` 条 Rust 路由）；全面切至短 Access（15 分钟，`cha1_`）+ 长 Refresh（30 天，`chr1_`）双令牌认证，支持刷新轮换、重放自动吊销与免 Bearer 吊销；彻底移除桌面端与运行栈脚本的旧版会话令牌文件兼容，客户端实现 QQ 风格多账户保存、自动登录、侧边栏一键切号及 Rust 全通道无感刷新。
- [x] **文档与测试整理**：删除过时测试并迁移修复 10 个历史测试与夹具模块，同步刷新全仓手册、支持矩阵与进度记录，定向清理 WSL 临时测试容器与悬空旧镜像，跑通全量契约检查（9 项非文档 + `docs_consistency` 53 份文档 0 违规）及核心/历史集成回归。

### 当前执行入口与回归命令

- 上一轮 Agent Harness 与对话式工作台改造已完成，已交付范围见上表。原生 4 核 8 GiB 主机 24 小时压测、Linux 桌面安装包和公网商业证书仍按需补充验证。
- **本轮待评审的工作**见 [Agent Harness 完整重构方案](docs/implementation/agent-harness-refactor.md)。方案覆盖开发命令写回、部署草稿试跑、跨会话交接，以及无人登录时的定期 AI 巡检和故障复查。当前仅完成现状分析与方案编写。
- 下一步先评审[总体设计与 D01～D06 涉及的变更](docs/implementation/agent-harness-refactor.md#116-需要同步评审的设计变更)，通过后按[实施清单](docs/implementation/agent-harness-refactor.md#11-实施清单)推进。交付时分别核对[独立用例](docs/implementation/agent-harness-refactor.md#131-独立验收用例)、[关闭客户端后的持续运维](docs/implementation/agent-harness-refactor.md#132-后台持续运维必须单独验收)和[真实模型对照](docs/implementation/agent-harness-refactor.md#133-如何判断-ai-的能力真的提升了)。
- **测试基线**：WSL 端全套非文档契约检查 + `docs_consistency`、核心与历史集成回归及 `tests.integration.identity.password_and_pairing_login`、`tests.integration.database.{init_and_roles,incremental_migration}`、`tests.integration.collaboration.{task_title_and_pin,stream_context_and_tokens}`、`tests.integration.queries.task_awaiting_reply`；Windows 桌面端契约校验 `generate-hub-contract.mjs --check` 已对齐 `hub-api-r44`（536 个 TS 模型 + 3 别名、229 条 Rust 路由），其余前后端构建与打包核验状态以[项目进度](PROJECT_PROGRESS.md)为准。
- **日常回归命令**：全部静态契约、架构/文档防漂移校验、领域集成测试与通用端到端测试入口见[日常检查与测试命令](docs/development/checks.md)，多进程全链路综合套件入口为 `uv run --locked --offline --no-sync python -B -m tests.integration.end_to_end_stack --with-unattended`。

## 3. 已完成的正式实验与答辩交付归档

按 [D06 实施计划与验收](docs/design/06-implementation-validation.md) 已完成以下正式评估实验与交付材料归档：

### 3.1 真实 LLM 单 Agent vs 多 Agent、版本化证据与 Prompt 缓存对照实验（已完成）

- 协议与样本冻结于 [experiment_package.json](docs/acceptance/datasets/llm-evaluation/experiment_package.json)（`exp-r2`），完整统计与客观结论见[真实 LLM 对照实验报告](docs/acceptance/llm-experiment-report.md)及脱敏原始数据集（[delivery_runs.json](docs/acceptance/datasets/llm-evaluation/delivery_runs.json)、[evidence_ablation.json](docs/acceptance/datasets/llm-evaluation/evidence_ablation.json)、[prompt_cache_control.json](docs/acceptance/datasets/llm-evaluation/prompt_cache_control.json)）。
- 实测结论：单 Agent 3/3 首轮过检、多 Agent 2/3 首轮过检（揭示小任务固定协作开销与 `T2-multi` 3 路并发特征）；版本化证据规则将错误允许率从 `100.0%` 降至 `0.0%`、局部定向复核额外开销 `0.0%`；稳定前缀 Prompt 缓存实测命中 `87.93%`、节约费用 `64.09%`，并借实测修复了 `sse_parser.py` 兼容网关重复计费缺陷。

### 3.2 双机半小时混合负载容量压测（已完成）

- 按本次验收要求将压测时长由 24 小时调整为连续 30 分钟以上，在 `10.8.0.88`（6 核 15GiB）与 `10.8.0.4`（6 核 46GiB）实际连续跑满 **31 分钟（`1862.04s`）** 五类混合负载，完整指标与 4 核 8GiB（[D03 §5.1](docs/design/03-workspace-build-resources.md#51-4-核-8gib-同机-light-初始预算)）预算对照见[双机半小时容量压测报告](docs/acceptance/capacity-soak-report.md)及 [meta.json](docs/acceptance/datasets/capacity-soak-30m/meta.json)。
- 实测结论：修复 `resource_host` 缺钩子、`observations.py` 保留服务停机误报与 `builds` 逆序加锁死锁三项现场缺陷后，31 分钟内实现 76,730 次并发读 **0 死锁、0 HTTP 500**、4 路 SSE 零重置、2 次定时清理稳态锯齿平衡、4 轮构建发布 8/8 预留归零回收及 10/10 跨机 HMAC 告警送达，常驻平台精确内存峰值 `1,380.53 MiB`（占 4 核 8GiB 常驻预算 67.4%）。原生 4 核 8GiB 实机 24 小时压测留待后续补充。

### 3.3 最终收口与答辩交付（已完成）

- 已完成全仓 Linux CI 项、全套契约校验、核心与迁移修复后端集成回归测试，以及 Windows Desktop 契约校验、`13` 个 Vitest 测试文件（`96` 条前端用例）、`42` 条 Rust 单元测试、`539` 模块生产构建、NSIS 正式安装包（`6.09 MiB`）与全 5 界面原生动态视觉巡检，核实敏感文件与密钥零入库。
- 最终交付索引：[支持矩阵](docs/acceptance/support-matrix.md)、[真实 LLM 对照实验报告](docs/acceptance/llm-experiment-report.md)、[双机半小时容量压测报告](docs/acceptance/capacity-soak-report.md)、[跨机实测记录](docs/acceptance/cross-host-verification.md)、[毕业答辩演示脚本](docs/acceptance/defense-demo-script.md)与[项目进度](PROJECT_PROGRESS.md)。

## 4. 未决项与实测核销台账

- **当前阻塞**：无。`O-02`～`O-06`、真实 LLM 与版本化证据对照实验、双机半小时混合负载压测与答辩交付收口均已完成核销；仅保留原生 4 核 8GiB 24 小时实机压测、公网商业 CA、第三方 SaaS 告警平台与 Linux 桌面安装包作为外部部署延伸项。

| 编号 | 项目 | 当前状态与边界说明 |
| --- | --- | --- |
| O-02 | 独立 Runner 跨机编译中断与断网核对 | **已完成**：已在独立纯 cgroup v2 宿主跨机连接 `10.8.0.88:19443` 实测编译中途 `kill -9` 重启与 `iptables` 断网取消/恢复回收，并补齐冷重挂恢复、同机部署池复用、未暂存安全打包与纯 cgroup v2 预检（[跨机实测记录 §3.3](docs/acceptance/cross-host-verification.md#33-o-02独立-runner-跨机编译中断与断网核对)） |
| O-03 | 受信任 TLS 与隔离预览全链路 | **内网 CA 实测完成**：已用实例受信任 CA 完成三端 TLS 验签、通配符 HTTPS 预览、`__Host-ch-preview` Cookie 隔离、活跃 `wss://`/SSE 撤销 21.3ms 强断与代理失联滞留保护（[跨机实测记录 §3.2](docs/acceptance/cross-host-verification.md#32-o-03受信任-ca-httpstls-与隔离预览)）；外部公网商业域名/CA 证书留作部署环境可选配置 |
| O-04 | 多真实账号分工、跨机告警与真实模型账单 | **已完成**：已用双真实账号密码登录完成独立分工审批与 403 越权拦截、跨机双通道 HMAC Webhook 送达/超时升级/`ack` 抑制/恢复关闭，以及 22 条真实调用与供应商 API 零误差费用复算（[跨机实测记录 §3.1](docs/acceptance/cross-host-verification.md#31-o-04多账号分工跨机告警与真实模型账单核对)）；外部第三方 SaaS 值班平台与无余额接口供应商保留现有边界 |
| O-05 | 持久队列与非 HTTP Worker 编排支持 | **已完成**：已落地 `x-cloudhelm.workloads` 契约、Compose 校验、步骤规划与 Remote Agent 排空交接/心跳探针，并通过 `tests.integration.delivery.worker_orchestration` 真实 Docker 集成测试 |
| O-06 | 本机应急交还与加密备份/隔离还原 | **已完成**：已在 `10.8.0.4` 实测默认关闭拒止、`cross_reboot` 授权与 `lock→plan→execute→report→approve→decision→handback` 全流程并恢复默认关闭；在 `10.8.0.88` + `10.8.0.4` 打通在线 `CHBK1` 备份/错摘要拒收/等就绪还原、远端独立 venv 原生 `backup ledger`/`target_inventory` 及 Hub 离线备份异库 `recovery inspect`（[跨机实测记录 §3.4](docs/acceptance/cross-host-verification.md#34-o-06本机应急交还在线加密备份与离线隔离恢复)） |

## 5. 常用配套文档

- **架构与规范**：[系统架构图](docs/architecture/CloudHelm-architecture.png) · [仓库开发规范](AGENTS.md) · [支持矩阵](docs/acceptance/support-matrix.md)
- **关键设计决定**：[项目交付与权限边界](docs/decisions/project-delivery-boundaries.md) · [身份与权限](docs/decisions/identity-and-permissions.md) · [任务控制](docs/decisions/task-control.md) · [共享宿主资源](docs/decisions/shared-host-resources.md) · [许可时间协议](docs/decisions/permit-time-protocol.md) · [迁移协议](docs/decisions/migration-contract.md) · [预览访问隔离](docs/decisions/preview-access.md) · [Agent 复用](docs/decisions/agent-reuse.md)
- **日常开发与验证**：[Hub 开发](docs/development/hub.md) · [Desktop 客户端](docs/development/desktop.md) · [Agent 运行时](docs/development/agent-runtime.md) · [持续运维](docs/development/operations.md) · [日常检查脚本](docs/development/checks.md)
- **专项改造计划与规范（已完成）**：[Agent Harness 与对话式工作台改造计划](docs/implementation/agent-harness-conversational-ui-plan.md) · [桌面端 UI 与 UX 规范（Apple HIG）](docs/implementation/desktop-ui-ux-hig-spec.md)
