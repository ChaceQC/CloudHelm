# 云舵 CloudHelm 毕设设计书

> 文档版本：v4.14
> 修订日期：2026-12-28
> 配套专题的版本与规则归属见[详细设计索引](docs/design/README.md)；现行软件、协议与数据库基线见[支持矩阵](docs/acceptance/support-matrix.md#1-当前组件与协议基线)；实际开发进展见[项目进度](PROJECT_PROGRESS.md)。

## 1. 项目定位与文档分工

**云舵 CloudHelm** 是一套面向多 Agent 协作开发、远程交付与持续运维的研发运维平台，对应论文题目《基于多 Agent 协作的远程软件开发与运维平台设计与实现》。

用户通过 Desktop 提交需求、审查改动、试用预览并批准上线；Linux Ops Hub 负责源码管理、协作调度、版本登记和步骤许可签发；开发 Runner 在隔离环境中完成构建与验收（远程交付优先使用目标机独立 Runner，镜像留在本地）；Remote Agent 在目标机核对并部署获批镜像，业务服务脱离 Hub 独立运行。

本文只说明产品目标、三端职责、核心架构决策与研究主线；各领域的协议字段、状态流转、安全细则与验收标准归属对应的专题文档，不在本文重复展开：

| 文档 | 唯一规则归属 |
| --- | --- |
| [详细设计索引](docs/design/README.md) | 阅读顺序、版本规则、规则归属与专题决策索引 |
| [D01 领域模型与 Agent 协作](docs/design/01-domain-collaboration.md) | 状态归属、统一事务、Runtime、证据有效性、Task 完成与取消 |
| [D02 可靠执行与恢复协议](docs/design/02-execution-recovery.md) | DBOS 接入、跨层身份与幂等、队列分工、取消传播、核对与恢复 |
| [D03 开发环境、构建与资源](docs/design/03-workspace-build-resources.md) | 增量环境、人工接管、人工测试时限、构建证据与物理宿主资源池 |
| [D04 Release 与远程部署](docs/design/04-release-deployment.md) | Compose 两阶段解析、逐服务配置与密钥挂载、许可计时、迁移核对与本机应急 |
| [D05 安全、同步与持续运维](docs/design/05-security-sync-operations.md) | 动作权限、联网防护、应急授权、预览隔离与撤销、同步、监控修复与灾备 |
| [D06 实施计划与验收](docs/design/06-implementation-validation.md) | 验收规格、SDK 验证卡、两档容量测量、代码结构与对照实验设计 |

系统采用模块化单体架构，以 PydanticAI 运行 Agent，以 DBOS Python + PostgreSQL 持久化工作流执行。软件版本、DBOS SDK 版本、工作流应用版本、数据库迁移版本与接口协议各自独立管理，完整基线统一维护在[支持矩阵](docs/acceptance/support-matrix.md#1-当前组件与协议基线)和[Hub 开发与维护](docs/development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

### 1.1 核心演进决策

- **v4.14**：去掉静态单/多 Agent 模式选择、只读协调者与静态分工计划，升级为以 `AgentSession` 为核心的连续会话树。每个开发任务从主会话起步，由主会话按需动态派生隔离工作区写代码子 Agent 和只读子 Agent 并行推进，并通过 Git 三方合并整合代码；运行中随时支持用户发送引导（`steer`）或排队（`queue`）消息，自然回复停在 `waiting_input` 并在同一会话连续续聊；工具调用保留脱敏后的完整输入输出，采集实时上下文占用与生成速率（TPS），桌面端任务页重构为三栏对话式工作台。
- **v4.13**：确立以软件项目和长期运行环境为中心的交付边界（见[项目交付与权限边界决定](docs/decisions/project-delivery-boundaries.md)）：支持按环境提前授权；提需求时只需选择交付目标，代码完成后按逐服务清单补齐运行配置；部署分析与故障调查脱离 `Task` 独立运行；工程操作与宿主资源池按物理宿主机（`physical_host_id`）统一核算。
- **v4.12**：支持多服务项目、自定义服务名与依赖分层更新；支持内置线性 Alembic 与自定义迁移命令及迁移结果核对；补齐 Hub 侧只读联网与 SSRF 防护，并收口 Compose 与环境密钥/配置文件分步只读挂载链路。
- **v4.8～v4.11**：远程交付改由目标机独立 Runner 构建验收，同机只读归档交接、Hub 备份与镜像副本分开管理；支持单服务无库站点与只读部署分析。
- **v4.5～v4.7**：确立跨模块统一事务、增量开发与人工接管、长工具提交与等待分离、独立验收资产、物理宿主原子预留、Task 唯一完成报告、无 URL 票据预览隔离、Linux 单调时钟步骤许可及本机应急与分级灾备。

各端保持同版配对；平台数据库采用线性 Alembic 迁移支持空库初始化和平滑增量升级，工作流恢复兼容规则见 [D02 第 12 节](docs/design/02-execution-recovery.md#12-当前版本与工作流恢复)。

## 2. 产品范围与端到端流程

平台覆盖仓库接入、需求分析、多 Agent 协作开发、独立开发环境、代码集成、正式验收、构建发布、远程交付、持续运维与灾备恢复。Desktop 关闭后，Hub 继续推进已授权工作，仅在需要新人工决策时可靠等待。

1. **接入与授权**：创建项目并接入 Git 仓库，配置技术约束、预算、验收方式、交付目标环境与环境预授权（提交需求时不必提前填齐业务参数与密钥）。
2. **动态多 Agent 协作与接管**：每个任务从主会话起步，主会话可直接改代码并自测，也可按需派生隔离工作区的写代码子 Agent 或只读子 Agent 并行推进，完成后经三方合并汇入主工作区。运行中支持随时引导或排队续聊；确认执行器交出写入权后，用户可随时接管编辑，交还后按差异重核证据。
3. **合并集成与验收**：开发产出进入项目级合并队列，基于目标分支最新提交重新集成并绑定独立验收资产执行验证与审查。
4. **候选构建与可选人测**：按最终提交核对逐服务配置清单、构建只读制品并执行发布前验证；若策略开启人工测试，测试人员在隔离沙箱完成在线试用（`live_preview`）或产物核验（`artifact_review`），提交 `passed` 或按策略 `skipped` 后生成 `Release`。
5. **环境配置与审批部署**：Hub 按目标环境匹配逐服务运行配置与起始状态（缺必填配置时保留待办，补齐采用后自动继续）；符合环境预授权的计划自动批准，超出范围或要求独立审批的计划等待审批人批准。
6. **远端执行与持续运维**：Remote Agent 按步申请在线短期许可完成部署并上报逐服务实际版本；探测发现异常时创建 `Incident`，通过独立队列发送并升级告警；在预授权与预算范围内可执行只读调查、自动重启、符合条件的回滚或从线上实际版本拉分支修复上线，持续通过观察窗口后恢复关闭。

端到端验收覆盖单服务静态站、前后端分离无库双服务、自定义服务名应用与带数据库迁移的全栈应用（详见 [D06 §2.1](docs/design/06-implementation-validation.md#21-首条交付链路实施规格)），实测覆盖范围和明确拒绝项见[支持矩阵](docs/acceptance/support-matrix.md)。Kubernetes、多云编排、跨区域高可用与任意远程终端不在当前交付范围内。

## 3. 三端职责与物理部署

| 端 | 核心职责 | 严格禁止的行为 |
| --- | --- | --- |
| Desktop（Windows / Linux） | 三栏对话式开发工作台（实时流、运行中引导/排队、代码差异、工具 IO 与上下文/TPS 展示）、预览入口、审批、部署与运维展示 | 不执行 Git、依赖安装、项目测试、镜像构建或 Agent 模型循环 |
| Ops Hub 控制面 | HTTP API、领域规则、授权、DBOS 持久调度、模型适配与证据索引 | 不以控制面身份运行生成的业务代码或仓库脚本 |
| 开发 Runner | 隔离工作区、开发环境、自测、构建、验收与预览（远程交付优先目标机独立 Runner） | 不访问 Hub 数据库、共享 Git 元数据、生产部署凭据、业务卷或生产 Docker socket |
| Remote Agent | 执行获批只读部署计划、管理业务容器与数据、维护本地 SQLite 账本与现场观测 | 不执行源码构建，不把业务容器交给开发 Runner 控制 |

控制面由 `hub-api`（FastAPI + DBOSClient）、单个加载 DBOS 运行时的异步工作进程 `hub-worker`、受信任 Runner、PostgreSQL、系统 Git、制品目录和反向代理组成。Hub 业务表（`cloudhelm`）与 DBOS 系统表（`dbos`）放在同一个 PostgreSQL 库的不同 schema 中；业务工作流归属各自领域模块，公共 `workflow` 层只管 DBOS 接入、`WorkflowBinding` 与恢复前检查。增加 API 进程或独立 Runner 不会拉起第二个 DBOS worker，默认不部署 DBOS Conductor。

Desktop 通过 HTTPS REST 提交命令、经 SSE 接收增量同步与日志流，经鉴权代理访问预览；Remote Agent 主动出站建立认证通道拉取计划与上报状态。SSH 仅用于一次性引导安装和预授权管理员的本机应急登录，不作为日常部署通道。三端关系见[系统架构图](docs/architecture/CloudHelm-architecture.png)（[SVG](docs/architecture/CloudHelm-architecture.svg) / [draw.io](docs/architecture/CloudHelm-architecture.drawio)）。

## 4. 领域划分与状态归属

系统按身份授权、项目协作、工程执行、发布交付和持续运维划分领域。写命令由所属业务模块的 application 处理器统一管理 `UnitOfWork` 短事务，参与命令的领域服务共用事务、不各自 `commit`；业务状态、事件、`Outbox`、`WorkflowBinding` 与 `DBOSClient.enqueue_in_transaction` 同事务提交。

| 层次 | 核心对象 | 责任归属 |
| --- | --- | --- |
| 业务目标与结果 | `Task`、`Release`、`Deployment`、`Incident` | 生命周期各自独立，仅由所属领域服务校验与修改 |
| 内部协作与分析 | `WorkItem`、`ContractRevision`、`Review`、`WaitCondition`、`DeploymentAnalysis`、`IncidentInvestigation` | 维护工作项边界、证据、等待及脱离 `Task` 的只读分析/排查 |
| 执行与尝试 | `AgentSession`、`AgentRun`、`ModelRequestRecord`、`Operation`、`ExecutionAttempt`、`StepExecution` | 以 `AgentSession` 组织主/子连续会话树，`AgentRun` 记录单次调度与计费；远端步骤以执行器本地账本为准 |
| 基础设施记录 | DBOS 工作流/队列/检查点、`WorkflowBinding`、`ResourceReservation`、`agent_session_inputs`、`agent_tool_io`、事件游标 | DBOS 负责持久运行，平台管理业务关联、会话输入队列、脱敏工具 IO、物理预留与增量同步 |

- **Task 完成**：须在短事务内校验权限、前置状态、控制版本、输入有效性、必需工作项与验收结果（含策略要求的人工测试 `passed`/`skipped` 结论），并确认所有受影响写操作均已结束、停止或永久作废；通过后生成唯一只读完成报告，阻止后续新步骤与新 Run。详见 [D01 §2.1](docs/design/01-domain-collaboration.md#21-首条链路的-task-完成条件)与 [D02 §7.2](docs/design/02-execution-recovery.md#72-task-完成关闭与在途执行收尾)。
- **Task 取消**：通过取消请求字段和递增的 `control_revision` 阻断后续调度，按归属停止本任务操作、对共享操作仅解除引用、不动独立 `Deployment`；存在结果不明且可能仍在运行的外部进程时保持核对。详见 [D01 §2.2](docs/design/01-domain-collaboration.md#22-task-取消命令与终态判定)与 [D02 §7.1](docs/design/02-execution-recovery.md#71-task-取消传播与独立控制流程)。

## 5. 多 Agent 协作与版本化输入

- **连续会话树与动态子 Agent**：去掉静态单/多模式和只读协调者，开发任务统一从主会话（`primary`）起步。主会话按任务规模决定直接编码，或调用子 Agent 工具动态派生隔离工作区写代码子 Agent（`subagent_write`）和只读子 Agent（`subagent_readonly`）并行执行，再经 Git 三方合并整合代码。用户可随时发送引导（`steer`）纠偏或排队（`queue`）续聊，Agent 自然回复后停在 `waiting_input` 并在同一会话携带原上下文继续。部署分析（`analysis_id`）与故障调查（`incident_id`）作为独立只读专员会话（`specialist`）脱离 `Task` 独立计费与鉴权。
- **步进执行、工具 IO 与长工具拆分**：同一 Session 同时最多有一个活跃 `AgentRun`（作为内部单次调度与计费单元，对话对外保持连续）。执行引擎采用外层 Turn Loop 与内层步进循环，每步前实时核对权限、取消与预算，采集实时上下文占用和生成速率（TPS）；长耗时工具拆成“提交受理（`submit_operation`）”和“按需等待（`await_operation`）”；带副作用操作统一经 `tool_gateway` 鉴权并登记 `Operation`，工具输入输出仅做密钥和敏感路径脱敏后持久化供完整查看。
- **版本化输入与证据失效**：用统一的 `EngineeringRef`、`InputSet`、`EvidenceRecord` 与 `DependencyLink` 追踪输入和验证范围。上游需求、接口约定、代码或构建参数变更时，沿依赖链将受影响项标记为 `needs_review` 并保留历史记录，避免拿过期证据解锁下游任务。模型缓存通过稳定前缀与原生追加历史优化，接近窗口上限时原地压缩模型历史而不动展示记录，撤权时立即切换 `ConversationEpoch`。详见 [D01](docs/design/01-domain-collaboration.md)。

## 6. 统一可靠执行与物理宿主资源

- **跨层幂等与核对**：外部操作统一登记在 `engineering_operations`，按稳定操作 ID 和 RFC 8785（JCS）规范请求摘要去重（同 ID 异摘要直接拒绝）。执行器在本地 SQLite 账本先写意图再拉进程；租约过期、取消或响应丢失时先查询真实进程与数据库状态，查不清保持 `needs_reconciliation`，不盲目重放或回滚。详见 [D02](docs/design/02-execution-recovery.md)。
- **共享物理宿主资源池**：资源池按物理宿主机（`physical_host_id`）唯一划分，同机上的开发 Runner、Remote Agent 目标安装与归档库共用一份资源池预算与锁。Hub 在短事务内原子预留整组资源，执行硬上限始终不超过已预留额度；所有 `reserved`/`active`/`releasing`/`orphaned` 预留、线上环境占用与未回收磁盘均计入已占容量。磁盘空间须拿到存储后端回收证明或转入单独管理的保留记录后才释放。详见 [D03 §4.2～4.4](docs/design/03-workspace-build-resources.md#42-共享宿主资源池与计量)。

## 7. 源码、构建与交付部署

- **源码与合并队列**：每个项目绑定唯一主 Git 来源（托管 bare 仓库或外部远端）。开发沙箱默认只访问不含 `.git` 的工作文件视图；采集候选前短暂冻结写入者或取一致性快照。正式验收资产独立版本化并只读挂载，防止被测代码放宽标准。项目级合并队列基于目标分支最新提交三方合并、复验并条件更新。详见 [D03](docs/design/03-workspace-build-resources.md)。
- **Compose 两阶段解析与分层交付**：支持 `cloudhelm.compose-r3` 受支持子集（29 个安全服务字段、原生 `secrets`/`env_file` 转换及 `x-cloudhelm.workloads` 持久队列与非 HTTP Worker 编排），`project-descriptor-r2` 补充构建、预览、验收、迁移与备份声明。`Release` 锁定不可变制品与参数化规格，环境配置修订锁定逐服务参数、配置文件与密钥版本，`DeploymentPlan` 绑定 Release、选定配置修订与环境起始状态，按逐服务输入差异精确计算停机范围。修改运行参数或密钥复用原镜像；编译期差异建独立构建变体。
- **在线步骤许可、多模式迁移与本机应急**：日常远端部署的每个变更步骤均须在线获取基于 Linux `CLOCK_BOOTTIME` 单调时钟的短期许可（`hub-monotonic-us-v2`），并按步骤和服务最小化领取密钥与配置文件（机密文件按 `0400`/`0440` 权限落盘并核对容器运行属主）。业务迁移支持内置线性 Alembic 校验与自定义隔离迁移命令，均以目标库实际版本和后置检查为准。本机应急仅由预先授权的目标机管理员本地手动触发，先写持久维护锁定拦截普通部署，重连后经双方确认交还控制权。`standalone` 与 `managed` 模式共用制品，业务重启与运行脱离 Hub 独立自治。详见 [D04](docs/design/04-release-deployment.md)。

## 8. 安全、预览隔离与持续运维

- **权限与密钥隔离**：用户、Desktop 会话、Agent、Runner、Remote Agent 与本机应急管理员各自独立认证，服务端按 `system`/`project`/`environment` 实时鉴权。密钥明文与数据库连接凭据经加密保管并分权隔离，严禁进入模型上下文、聊天记录、客户端缓存、日志或公开制品。Agent 联网统一在 `hub-worker` 的 `tool_gateway` 执行并做 SSRF 与重绑定防护，开发与构建容器始终断网。
- **预览隔离与增量同步**：管理端与预览端分离域名，每个预览实例独立 origin，一次性票据绝不进入 URL，经独占兑换端原子换取专用 Cookie；代理支持 HTTP/SSE/WebSocket，撤销权限同时拦截新请求并强断已有长连接，逐代理确认关闭。Desktop 通过一致性概览（`overview-r1`）、游标分页与增量事件流（`sync-r1`）无缺口恢复，撤权即断开订阅并清理本地缓存。
- **监控、故障修复与灾备恢复**：Remote Agent 定期上报容器状态、脱敏日志与指标，机内/机外探针支持 15～3600 秒周期与缺口记录。告警通知把送达、人工确认与升级分开记录；故障持续通过观察窗口后才转 `resolved`，恢复后复发新建事故并关联 `previous_id`。修复任务从线上实际版本拉维护分支，合入后独立创建主分支回合并任务。灾备按控制面、单项目业务数据与执行器账本分级管理，恢复旧 Hub 备份前必须以隔离 `recovery` 模式核对远端现状后再恢复调度。详见 [D05](docs/design/05-security-sync-operations.md)。

## 9. 技术路线与容量规划

- **桌面端**：Tauri 2、React 19、TypeScript（当前支持 Windows，规划扩展 Linux）。
- **控制面与数据层**：FastAPI、Pydantic、SQLAlchemy、PostgreSQL 16（`cloudhelm` 与 `dbos` 分 schema）、Alembic 线性迁移。
- **Agent 与持久工作流**：PydanticAI + DBOS Python（单 Worker 10 队列与 6 项定时调度，完整配置与连接池预算见[Hub 开发与维护](docs/development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)）。
- **执行与交付端**：系统 Git、Docker、Docker Compose、BuildKit、独立/同机 Runner 与 Remote Agent。

平台支持“同机 light”和“独立 Runner”两种部署档位，Ops Hub 标准规划起点均为 **4 核 8GiB Linux 主机**：
- **同机 light**：控制面、PostgreSQL 与开发 Runner 同机运行，调用外部模型 API，重执行串行、预览按需启停；初始内存按常驻平台 `2GiB`（2048MiB）、系统与缓存 `1GiB`、突发余量 `1GiB`、开发执行共享 `4GiB`（CPU 总限 `3000m`）划分，实际可分配上限取配置预算与实测可用容量的较小值。
- **独立 Runner**：4 核 8GiB Hub 搭配独立开发执行节点，节点资源单独统计。具体 24 小时容量测试方法见 [D06 §10](docs/design/06-implementation-validation.md#10-两档部署容量测量方法)。

## 10. 实施主线、研究评估与风险控制

平台按能力域推进实现与端到端验收，具体任务排期见[项目计划](PROJECT_PLAN.md)，实测覆盖见[项目进度](PROJECT_PROGRESS.md)和[支持矩阵](docs/acceptance/support-matrix.md)：

| 能力域 | 核心范围 | 验收标准 |
| --- | --- | --- |
| 底座与可靠执行 | 身份授权、统一事务入队、DBOS 10 队列、操作索引、跨层幂等与取消/完成收尾 | 跨模块写入失败整体回滚；丢响应按幂等键返回原结果；任务完成产出唯一只读报告，未结束写操作阻断完成 |
| 开发环境与多 Agent 协作 | 隔离工作区、增量环境、人工接管交还、合并队列、连续会话树、动态子 Agent 编排、运行中引导/排队与独立分析/调查会话 | 人工接管确认旧写入停稳，交还差异触发复核；并行子 Agent 在隔离工作区修改并通过三方合并收敛；分析与调查脱离 `Task` 且只读隔离 |
| 构建、验收与发布 | 隔离 Runner 构建、第三方白名单镜像、独立验收资产、发布验证与 `Release` 清单 | 同机交付镜像不经 Hub 往返；源码无法修改正式验收标准；编译期差异建新变体，运行配置变更复用镜像 |
| 远程交付与环境配置 | Compose 两阶段解析、逐服务配置与密钥只读挂载、预授权审批、单调时钟许可与迁移核对 | 首次部署不带入验证参数；机密文件按 `0400`/`0440` 权限落盘并核对容器属主，失败即中止；支持线性 Alembic 与自定义迁移；业务离线自治 |
| 安全与预览隔离 | 服务端实时鉴权、Hub 联网 SSRF 防护、无 URL 票据预览代理（含 WebSocket）、逐代理撤销 | 六组预览隔离实测通过；原始端口禁止直连；撤销同时阻断新请求并强断已有 SSE/WebSocket 连接 |
| 持续运维与灾备恢复 | 多周期探针、环境统一版本视图、故障复发新建关联、预授权自动处置、本机应急与分级备份 | 观测与业务健康分离；`resolved` 后复发新建事故并关联 `previous_id`；自动修复从线上版本拉分支；旧备份还原先隔离核对 |
| 客户端集成与综合评估 | Windows/Linux 正式安装包、双档 24 小时容量实测、版本化证据与单/多 Agent 对照实验 | 纯用户机器无需开发工具链走完主流程；两档容量与对照实验数据可复算，如实披露限制与未占优场景 |

**论文研究主线**聚焦于：在需求、接口约定、源码和构建输入持续变化的多 Agent 开发中，版本化输入与证据有效性规则如何减少错误解锁和无效返工，并影响交付质量、总成本与人工介入。实验分为“隔离事件轨迹对照”“真实单/多 Agent 交付对照”和“Prompt 缓存辅助对照”，正式开跑前冻结任务集、独立验收标准、可复算指标字典、重复顺序和预算上限，被测系统自报状态不充当评分标准，未知费用与失败样本全部如实入表（详见 [D06 §11](docs/design/06-implementation-validation.md#11-多-agent-与版本化证据实验设计)）。

核心工程风险（多 Agent 共享错误假设、验收标准被放宽、环境参数污染、低配宿主机争抢、未知结果误重试、离线撤权窗口、不可逆迁移与凭据泄露）均通过状态归属隔离、独立验收资产、物理资源池锁、操作核对与分级备份演练控制，最终边界严格以实测结果为准。
