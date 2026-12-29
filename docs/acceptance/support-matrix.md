# CloudHelm 支持矩阵

> 修订日期：2026-12-29（Asia/Shanghai）
> 本文第 1 节是仓库唯一的组件与协议版本基线总表；队列、定时调度与数据库迁移操作清单以[Hub 开发与维护](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)为准；检查与测试入口以[日常检查与测试命令](../development/checks.md)为准。

本文基于现行代码与实测记录，汇总各功能域已经验证的能力、当前边界和明确拒绝的输入。

- 版本与接口源码：[pyproject.toml](../../pyproject.toml)、[Desktop package.json](../../apps/desktop/package.json)、[Hub 边界契约](../../services/hub-api/contracts.py)、[Compose 解析器](../../modules/compose/compose.py)、[通用 OCI 镜像仓库客户端](../../modules/delivery/registry.py)
- 验收与进度记录：[通用开发与运维验收](universal-dev.md)、[跨机实测记录](cross-host-verification.md)、[真实 LLM 对照实验报告](llm-experiment-report.md)、[双机半小时容量压测报告](capacity-soak-report.md)、[毕业答辩演示脚本](defense-demo-script.md)、[三端首轮联调记录](real-world-three-tier-pilot.md)、[日常检查与测试命令](../development/checks.md)、[项目进度](../../PROJECT_PROGRESS.md)
- 配套开发手册：[Hub 开发与维护](../development/hub.md)、[Desktop 说明](../development/desktop.md)、[Agent 运行时](../development/agent-runtime.md)、[归档交付](../development/delivery.md)、[Remote Agent](../development/remote-agent.md)、[预览与人测](../development/previews.md)、[持续运维](../development/operations.md)、[资源管理](../development/resources.md)

## 1. 当前组件与协议基线

| 组件或接口 | 版本 / 协议标识 | 说明 |
| --- | --- | --- |
| CloudHelm Hub（API 与 Worker） | 软件 `0.35.0` / 工作流 `cloudhelm-hub/0.21.0` | 模块化单体（25 业务域 17 层无环 DAG），DBOS SDK `3.2.0`，单 Worker `10` 队列 + `6` 定时调度（清单见[Hub 开发与维护](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)），Python 3.12 |
| 平台数据库与线性迁移 | PostgreSQL 16.x / Alembic 头 `0005_task_title_and_pin` | `cloudhelm` schema 共 **125 张业务表 / 107 个索引** + 同库 `dbos` schema，支持空库初始化与标准 Alembic 线性增量升级（`0001_hub_baseline` → `0005_task_title_and_pin`，5 步线性迁移链） |
| Hub 公开 OpenAPI | `hub-api-r41`（`0.21.0`） | **209 条路径 / 257 个操作 / 518 个模型**，快照位于 [hub.json](../../packages/contracts/openapi/hub.json) |
| Remote Agent 公开 OpenAPI | `0.16.0` | **23 条路径 / 23 个操作 / 115 个模型**，快照位于 [remote.json](../../packages/contracts/openapi/remote.json) |
| Dev Runner 公开 OpenAPI | `0.4.0` | **13 条路径 / 13 个操作 / 76 个模型**，快照位于 [runner.json](../../packages/contracts/openapi/runner.json) |
| Windows Desktop | `0.35.0` | Tauri 2.12 + React 19 + TypeScript，Apple HIG 全 5 界面减噪重构（左任务栏支持置顶优先与右键改名 + 中主会话 + 右侧互斥的多标签子 Agent 侧边栏或功能栏），新建任务空态移除手动标题栏并由 AI 自动生成简短标题；全量契约（518 个 TS 模型）与 Rust 路由白名单（219 条）已同步 `hub-api-r41` |
| 核心业务与同步协议 | `decisions-r1`、`overview-r1`、`sync-r1`、`inbox-r1`、`agent-session-stream-r1` | 覆盖规范摘要与幂等、项目首屏概览、游标增量同步、待办聚合与 Agent 会话级实时输出流 |
| Agent 工具与构建发布契约 | `named-r7`、`named-subagent-write-r1`、`named-subagent-readonly-r1`、`deployment-tools-r2`、`operations-tools-r2`、`build-definition-r6`、`release-manifest-r2` | 覆盖主会话开发、写代码/只读子 Agent、专员工具协议、通用容器构建定义与独立 Release 清单 |
| Compose 发布规范 | `cloudhelm.compose-r3` / `compose-parser-r3` | 顶层 6 字段、服务级 29 个核心字段、原生 `secrets`/`env_file` 转换、网络 `egress` 控制、`x-cloudhelm` 参数/密钥/配置文件槽及 `workloads` 持久队列与非 HTTP Worker 编排 |
| 项目描述符 | `project-descriptor-r2` | 声明服务、开发环境、预览模式、验收、迁移、备份与可写路径范围 |

## 2. 各功能域已验证能力与当前限制

| 功能域 | 已验证能力 | 当前边界与未测范围 |
| --- | --- | --- |
| 核心契约、数据库、认证与同步 | 5 组契约规则、25 业务域架构边界与 DAG 守卫、三份 OpenAPI 一致性、125 表空库初始化与 `0001_hub_baseline` → `0005_task_title_and_pin` Alembic 线性增量迁移（107 个索引，保留原数据与 `api`/`worker` 分权隔离）、账号密码登录（含 5 次失败锁定）与一次性配对码登录、统一中文错误体、`overview-r1`（1/8/110 任务稳定 22 条 SQL）、6 类游标分页（任务列表置顶优先）、PostgreSQL `LISTEN/NOTIFY` 唤醒、1 vs 8 工作区摘要 0 SQL 增长，以及独立 API/Worker/Runner/Remote 多进程协作与单实例锁；远端 Hub `10.8.0.88`（`https://10.8.0.88:19444`）已实测先做全量二进制备份，再经 Alembic 线性增量迁移平滑升级（5 条历史会话完整保留），远端节点 `10.8.0.4`（`node-10-8-0-4-791c3941`）自动重连 | 不支持多机高可用 Hub，暂不支持数据库自动降级 |
| 开发协作、返工与合并队列 | 对话式连续会话开发、新建任务占位标题提取与主会话首次启动 AI 并行生成简短标题（用户已手动改名时不覆盖）、`PATCH /api/tasks/{task_id}` 修改任意未删除任务标题与置顶状态、任务启动回滚、Worker 重启找回原 Run、非默认分支流式输出中途暂停再继续、主会话动态派生与整合写代码（`write_isolated`）/只读（`read_only`）子 Agent（含并行子 Agent 后主候选直接入队）、任务取消自动销毁托管开发环境并确认资源释放、人工接管交还、合入后人工测试退回沿用受测提交返工、旧验收失效拦截、推送锁定提交、跟进分支最新提交自动登记 `SourceRevision` 与唯一只读完成报告；已完成双模块并行子 Agent 端到端交付闭环实测（任务 `c2832e01...`）：主会话并行派生 2 个隔离写代码子 Agent 与 1 个只读审查子 Agent，零冲突合并回主工作区、沙箱 12 条单测通过、冻结候选版本、通过正式验收（3/3）与人工测试、合入 `main` 生成 `release-12d8b97e...`，并经部署计划 `plan-d4e02a7a...` 真实部署至 `10.8.0.4:58180`（`health_verify` 通过，`/health`、`/api/info`、`/api/metrics` 与首页 `data-module="status-view"` 实测生效）；[真实 LLM 对照实验](llm-experiment-report.md)已完成 3 类冻结任务单/多 Agent 实跑对照（单 Agent 3/3 首轮过检、多 Agent 2/3 首轮过检，全栈 3 路并行峰值只读并发 4）及 20 判定点版本化证据拦截对照（错误允许率 `0.0%`、局部复核额外开销 `0.0%`） | 对照实验与端到端闭环基于真实模型（`deepseek-flash`）本地与内网环境实测；跨模型大样本统计检验与公网 Git 推送留待后续扩展 |
| Agent 运行时与联网查阅 | 单 Session 最多一个活跃 Run、精确十进制计费与未知用量保留；已实现对话式连续会话、步进执行循环、运行中 `queue`（编辑/转引导/撤回）与 `steer`（步间引导及 `interrupt_streaming` 流式立即打断）、动态子 Agent 并行（`write_isolated` / `read_only`，`models` 队列默认并发 4，工具协议 `named-r7` / `named-subagent-write-r1` / `named-subagent-readonly-r1`）、工具 64 KiB 脱敏 IO 存储与按需拉取、会话级时间线与 `agent-session-stream-r1` 实时流；Windows 原生桌面端实测真实大模型（`deepseek-flash`，128k 上下文，连通性 `HTTP 200` / `301ms`），完成流式输出、实时上下文占比与 TPS（最高 `276.3 tok/s`）、运行中 `queue` 编辑、`steer` 步间与流式立即打断及窗口重载恢复完整历史；[跨机实测](cross-host-verification.md#31-o-04多账号分工跨机告警与真实模型账单核对)核对 22 条真实模型调用与供应商原始 `usage` 零误差复算；[Prompt 缓存对照](llm-experiment-report.md#4-实验-3prompt-缓存辅助对照)实测稳定前缀+增量追加全段命中 `87.93%`、节约费用 `64.09%`，并已修复兼容网关透传 `cache_creation_input_tokens: 0` 的 SSE 用量误判（[sse_usage_parsing.py](../../tests/integration/collaboration/sse_usage_parsing.py) 20 轮真实样本 0 误差）；[联网查阅测试](../../tests/integration/tool_gateway/web_tools.py)验证 SSRF 拦截、302 跳内网拒绝、域名白/黑名单、SearXNG 搜索、HTML 提取、配额与撤权；详见[Agent 运行时](../development/agent-runtime.md) | 缺少 usage 或定价时保留 `unknown`/`null` 不估算；WSL 使用 TUN Fake-IP 代理时需开启 `CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS=1`；无余额查询接口的供应商保留 `billed_amount=null` |
| 源码版本、独立构建、多副本制品与发布 | 零模型配置直接从 `SourceRevision` 构建与验证（全库零 Task / Run）、同输入构建复用、多副本制品位置解析与坏副本自动切换、隔离测试输入不流入正式环境、独立无任务 Release（`release-manifest-r2`）双环境部署、撤销 `source_acceptance` 或 `release_validation` 立刻阻断新许可，以及三路失败分流 | 跨机公网镜像仓库推拉与多平台同时构建尚未实测 |
| 工程操作、只读分析与同机宿主资源 | 操作索引与跨项目隔离、按操作预留资源、只读部署分析与故障调查脱离 Task 独立计费、按“项目 + 目标安装 + 平台”绑定 Runner 与归档库、同宿主机下构建与部署双向容量竞争；[跨机实测](cross-host-verification.md#33-o-02独立-runner-跨机编译中断与断网核对)已验证独立纯 cgroup v2 Runner 编译中途 `kill -9` 重启不重复构建、`iptables` 断网取消不提前释放配额、恢复连通后对账回收 `released`、冷重启重挂及 `node_tools` 纯 cgroup v2 预检 | 独立 Runner 要求目标宿主机为纯 cgroup v2（不支持开启 `systemd.unified_cgroup_hierarchy=0` 的 cgroup v1/hybrid 节点）；运行中原位调额保持关闭 |
| 环境配置、托管密钥与真实容器挂载 | 不填配置提交需求、缺证书期间另发 V2 且重启 Worker 后补齐仍只部署原 V1、`bundle-inputs` 按步骤按服务最小下发、同名环境变量按声明槽位隔离、真实多服务 Docker 容器实测 `0400` 只读证书挂载与属主失败直接中止部署，以及单独换证书复用原镜像且无关服务容器不重启 | 机密文件严格按 `0400`/`0440` 权限落盘并核对容器运行属主；非 root WSL 宿主机对与当前用户不同 UID 的容器无法执行 `chown` 时直接中止部署，托管 Linux 节点使用 root 或授权账号完成属主设置 |
| 通用 OCI Distribution v2 镜像仓库 | [registry.py](../../modules/delivery/registry.py) 支持符合 OCI Distribution v2 的镜像仓库，覆盖 Bearer/Basic 认证挑战、匿名拉取、加密托管凭据、HTTPS 校验、跨域重定向剥离 `Authorization`、`manifest_digest`/`config_digest` 校验与 OCI 归档拼装 | 仅接受 `@sha256:` 摘要锁定镜像，默认 `linux/amd64`；拒绝明文 HTTP、可变标签与跨仓库凭据复用 |
| 远端部署、许可计时、迁移中断与独立维护 | 环境级预授权与撤权即停、`hub-monotonic-us-v2` + `CLOCK_BOOTTIME` 步级在线许可、首步许可前断线取消与 `discard_unissued` 清理、替换前与部分替换后混合版本同源一致、数据库 `database_prepare` 与迁移三态中断核对、无故障单直接重启常驻服务；[跨机实测](cross-host-verification.md#34-o-06本机应急交还在线加密备份与离线隔离恢复)已验证 `10.8.0.88` ↔ `10.8.0.4` 真实部署、在线 `CHBK1` 加密备份/错摘要拒收/等待就绪还原、远端独立 venv 原生 `backup ledger`/`target_inventory` 及 Hub 离线备份异库 `recovery inspect` | 自动 `downgrade` 与非事务 DDL 保持关闭；应用回滚不动业务库，数据还原强制人工审批；物理整机掉电级跨机演练留待持续压测阶段 |
| 监测、告警、故障自动处置与全流程无人值守 | 15～3600 秒（含 90 秒）精确采样与缺口记录、`external_probes`/`notifications` 队列隔离、人工确认与恢复窗口解耦、恢复后复发新建事故关联 `previous_id`、基于线上提交隔离主线改动自动修复上线、观察窗未满不关单、独立 `backmerge` 留痕、触及限额停手告警、3 组无人值守主流程与 7 类等待唤醒；`tests.integration.delivery.worker_orchestration` 验证持久队列与非 HTTP Worker 零重叠排空交接；[跨机实测](cross-host-verification.md#31-o-04多账号分工跨机告警与真实模型账单核对)验证双真实账号分工审批与跨机双通道 HMAC Webhook；[双机半小时容量压测](capacity-soak-report.md)在 `10.8.0.88` + `10.8.0.4` 连续运行 31 分钟（`1862.04s`），实测 76,730 次并发读 0 死锁 0 HTTP 500、4 路 SSE 零重置、2 次定时清理使 DBOS 表进入稳态锯齿平衡、4 轮构建发布 8/8 预留归零回收、10/10 跨机 HMAC 告警送达与 30.4s 观察窗自动关单，平台常驻内存峰值 `1,380.53 MiB`（占 4 核 8GiB 预算 67.4%） | 外部第三方 SaaS 值班告警平台未接入测试账号；容量压测按本次验收要求执行 31 分钟（主机为 6 核 15GiB / 6 核 46GiB），原生 4 核 8GiB 主机 24 小时连续压测留待后续环境补充；新版本 30 分钟回滚窗内停机场景会因顶层 `release_id` 置空返回 `409 replan_required`，须先重启恢复后再部署或回滚 |
| 通用多技术栈项目与预览人测 | [通用验收](universal-dev.md)在现行代码基线 5/5 全通过（覆盖 SPA、Go+Redis+PG18、Node 全栈 WebSocket、5 服务 + 0 端口 Worker 及 4 套专项 E2E）；[跨机实测](cross-host-verification.md#32-o-03受信任-ca-httpstls-与隔离预览)已验证内网受信任实例 CA 的三端 TLS 验签、一次性票据防 URL 携带与防重放、`__Host-ch-preview` Cookie 隔离、活跃 `wss://`/SSE 撤销 21.3ms 强断与代理失联滞留 `revoking`；详见[预览方案](../decisions/preview-access.md) | 缺少公网商业域名与商业 CA 证书，公网客户端预览入口保持按需配置开启 |
| 本机应急恢复 | 隔离演练与[跨机实测](cross-host-verification.md#34-o-06本机应急交还在线加密备份与离线隔离恢复)均已覆盖 `10.8.0.4` 默认关闭拒止、准入 cgroup 校验、`cross_reboot` Ed25519 授权、`lock→plan→execute→report→approve→decision→handback`（控制版本与环境修订推进）及撤销恢复关闭；详见[应急恢复手册](../development/emergency-recovery.md) | 生产应急入口默认关闭（返回 `emergency_mode_disabled`），仅允许预先授权的管理员在目标机手动启用并触发 |
| Windows / Linux Desktop | Windows `0.35.0` 已按 Apple HIG 完成全部 5 个界面减噪重构：任务对话工作台采用左任务栏（支持置顶优先排序、右键/快捷菜单「置顶任务 / 取消置顶」与「修改标题」行内编辑，底部 4 项模块入口）+ 中主会话（新建任务空态移除手动标题栏，先提取占位标题再由 AI 并行生成简短标题，已手动改名不覆盖；去除输入框内多余的蓝色聚焦框），右侧功能栏（`TaskContextRail`）与多标签子 Agent 侧边栏（`SubagentSidePane`）各自独立开关且互斥展示（打开子 Agent 侧边栏自动隐藏右侧功能栏，切回右侧功能栏自动隐藏子 Agent 侧边栏并保留已打开标签，可在功能栏「会话关系」卡和轨道条一键恢复，隐藏子 Agent 侧边栏后回到宽敞双栏；窄屏 `< 1120px` 均以独立浮层抽屉展示，`Escape` 分层关闭）；工作台（`InboxPanel` 去重分组列表与居中限宽 `960px`）、发布与环境（单行头部、三格概览条、单行已部署应用入口、默认折叠环境运维与防长标题溢出的键值网格）、故障（二行极简列表卡、收敛页头与关联条、已关闭隐藏恢复横幅与空卡、折叠诊断证据）与设置中心（居中限宽 `860px`、Apple 分组表单、模型配置单行空态提示、代码仓库单层对齐）同步重构。配备折叠式工具汇总组（`ToolActivityGroup`）、右对齐用户消息气泡、6 类工具原地展开、`system`/`light`/`dark` 三态主题，并在原生 WebView2 与前端屏蔽浏览器右键及打印/缩放快捷键，同时保留对话正文、气泡、代码与工具输出区域的可划选复制。覆盖账号密码/配对码登录、日常/专家双层视图、游标分页首页、统一交付进度抽屉、配置预览与三态密钥、计划审批、环境维护、故障处置时间线与 GitHub Actions 面板。全量契约（518 个 TS 模型）与 219 条 Rust 路由白名单已同步 `hub-api-r41`；前序 `0.35.0` 版本已完成 NSIS 安装包 `CloudHelm_0.35.0_x64-setup.exe`（`6.09 MiB`）构建，并在最新版原生 `cloudhelm-desktop.exe` 上直连远端 Hub（`https://10.8.0.88:19444`）与真实大模型（`deepseek-flash`），完成空态建任务、流式 Markdown/Prism/Diff/终端输出、实时上下文占比与 TPS（最高 `276.3 tok/s`）、运行中 `queue` 编辑、`steer` 步间与流式立即打断、窗口重载恢复完整历史、双模块并行子 Agent 端到端交付闭环，以及全 5 界面在 `1440×900` 浅/深色与 `1100×800` 窄屏的动态真机视觉巡检（`0` 横向溢出，互斥侧边栏、正文选区与快捷键屏蔽断言全过）；详见[Desktop 说明](../development/desktop.md) | 纯用户机器覆盖升级走查与 Linux 安装包/WebKitGTK 尚未完成 |

## 3. Compose `cloudhelm.compose-r3` 支持字段清单

以下字段对应 [modules/compose/compose.py](../../modules/compose/compose.py) 与 [packages/contracts/releases/compose.py](../../packages/contracts/releases/compose.py)：

| 层级 | 支持字段 | 关键约束 |
| --- | --- | --- |
| 顶层（6 个） | `name`、`services`、`networks`、`volumes`、`configs`、`x-cloudhelm`（另在解析前受理顶层 `secrets` 转换） | 服务最多 16 个，网络/卷/配置对象各最多 32 个；拒绝 YAML anchor/alias/tag/merge |
| 服务级（29 个核心字段 + 原生槽转换） | `image`、`environment`、`networks`、`volumes`、`ports`、`expose`、`command`、`restart`、`healthcheck`、`depends_on`、`read_only`、`tmpfs`、`mem_limit`、`cpus`、`pids_limit`、`deploy`、`shm_size`、`user`、`working_dir`、`entrypoint`、`dns_opt`、`extra_hosts`、`labels`、`init`、`ulimits`、`stop_grace_period`、`stop_signal`、`configs`、`logging`；解析前将服务级 `secrets` 转为托管只读文件槽、将 `env_file` 转为配置提示 | `image` 须锁定 `@sha256:...` 摘要；`ports` 仅限 `127.0.0.1` 回环 TCP；`volumes` 仅限已声明本地托管卷；`user` 禁止 `0`/`root`；`labels` 禁止 `cloudhelm.*` 前缀；`logging` 仅限 `json-file`；`env_file` 与 `secrets` 均不读取宿主机本地路径 |
| 网络级 | `driver`、`egress`、`internal` | 仅支持 `bridge`；`egress` 支持 `restricted`（默认，`internal: true`）与 `allowed`（`internal: false`），与 `internal` 冲突时拒绝 |
| 扩展 `x-cloudhelm`（6 个） | `contract`、`parameters`、`secret_refs`、`secrets`（别名）、`config_files`、`workloads` | `contract` 必须为 `cloudhelm.compose-r3`；参数支持 `enum`/`string`/`integer`/`boolean`/`url`；密钥支持 `env` 与 `file`（`0400`/`0440`）；外部配置文件支持 `0400`/`0440`/`0444` 且可选；`workloads` 支持声明 `queue`（强制持久化卷与 `healthcheck`）和 `worker`（强制非 HTTP 探针及先停后启排空交接） |

## 4. 明确拒绝的产品入口

下列输入在契约层、解析层或权限层直接拒绝，不做静默剥离或降级：

| 类别 | 明确拒绝项 | 依据 |
| --- | --- | --- |
| Compose 危险或不支持字段（14 个） | `include`、`extends`、`profiles`、`build`、`privileged`、`devices`、`network_mode`、`volumes_from`、`external_links`、`pid`、`ipc`、`cap_add`、`cap_drop`、`security_opt` | 见 [compose_parse.py](../../modules/compose/compose_parse.py) 的 `DENIED_FIELDS`；另拒绝宿主机 `bind` 挂载、`/var/run/docker.sock`、公网监听端口、root 容器用户及未声明插值 |
| 容器镜像来源 | 明文 HTTP Registry、无 `@sha256:` 摘要的标签镜像、跨域重定向携带凭据、未通过摘要校验的镜像 | 见 [registry.py](../../modules/delivery/registry.py) |
| 数据库迁移 | 宿主机任意 shell 脚本、多 root/head 或分叉的 Alembic 链、含 `autocommit_block` 的脚本、跨库迁移、自动 `downgrade` | 见[迁移方案](../decisions/migration-contract.md)与 [migrations.py](../../packages/contracts/releases/migrations.py) |
| 许可与计时 | 旧协议时间域 `hub-monotonic-us-v1`、已废弃的 `support_evidence_digest` 字段、使用系统墙钟替代单调计时、超 30s 有效期或超 5s 启动窗口、到期边界 `U == expires_at` | 见[许可时间协议](../decisions/permit-time-protocol.md)与 [permits.py](../../packages/contracts/deployments/permits.py) |
| 权限与隔离 | 预览 URL 携带票据或凭据、预览读取正式部署环境绑定与线上密钥、机密文件采用超出 `0400`/`0440` 的宽松权限或属主设置失败后继续部署、Agent 代批部署或代填人工测试结论、生产环境调用本机应急接口（`emergency_mode_disabled`） | 见[权限方案](../decisions/identity-and-permissions.md)与[预览方案](../decisions/preview-access.md) |
| 资源管理 | 运行中原位修改已分配资源配额、未核实物理宿主机归属的资源池注册、未确认停止或未回收磁盘即提前释放占用 | 见[共享宿主资源方案](../decisions/shared-host-resources.md)与 [resources.py](../../packages/contracts/execution/resources.py) |
