# 03 开发环境、构建与资源

> 文档版本：v4.14.0
> 对齐总体设计：v4.14
> 修订日期：2026-12-28
> 状态：设计说明；现行基线与队列清单见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)和[Hub 开发与维护](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

开发任务的可写文件由当前版本输入确定，保护路径优先，写代码子 Agent 的 `writable_globs` 只能在允许范围内继续缩小；主会话开发、子 Agent 隔离工作区、人工接管交还与最终集成按同一来源检查。部署分析与故障调查会话无写文件权限，采纳建议后另建授权开发任务实施。

[返回文档索引](README.md)。执行与接管见 [D02](02-execution-recovery.md)，制品交付见 [D04](04-release-deployment.md)，预览隔离见 [D05](05-security-sync-operations.md)。

## 1. 主 Git 仓库与项目接入

每个 `Project` 绑定唯一主 Git 来源、目标分支和访问策略（同机 light 新建项目默认使用平台托管 bare 仓库，已有项目接入外部远端）。只有拉取权、无推送权时界面标明“只读接入”。更换主 Git 来源须按“冻结写入 → 同步核对 refs → 更新来源版本 → 恢复写入”顺序执行，失败保持原来源不动。

接入预检检查依赖锁文件、Dockerfile、Docker Compose 支持子集、`ProjectDescriptor`、构建命令、目标架构、配置 schema、数据库迁移与健康检查接口，同时识别 Git LFS、submodule 等特殊需求，不支持的项目直接拒绝并说明原因。

## 2. 工作文件与 Git 元数据

每个 `WorkItem` 从精确 `base_commit` 检出独立 worktree，`Workspace` 记录仓库、commit、归属者、`workspace_revision`、写入权状态与写入版本号、配额与保留策略。紧急修复按 [D05 §8.2](05-security-sync-operations.md#82-从-incident-到紧急修复) 从线上实际版本切基线。

默认由 Runner 向开发沙箱提供不含 `.git` 目录的工作文件视图，受信任 Git 服务提供 `status`/`diff`/`commit` 与候选提交接口，禁用仓库 hooks/filters/外部 diff 并解析符号链接防范路径穿越与 TOCTOU。采集候选源码前，短暂冻结该工作区全部写入进程或取一致性快照，锁定后再恢复开发；既冻不住写入者又拿不到快照时直接拒绝。需要完整 Git 功能的项目选隔离 clone 模式，依赖缓存采用只读共享或受信任服务写入，禁止不可信沙箱共享写同一依赖目录。

### 2.1 开发、候选与制品环境生命周期

| 环境用途 | 输入特点 | 输出与回收 |
| --- | --- | --- |
| 日常开发 | 可变 Workspace + 锁定工具链（归 `modules/sandboxes/`） | 快速调试，不算最终验收，空闲可休眠 |
| 候选验证 | 精确 commit/快照、`AcceptanceSuiteRevision`、测试配置与数据集 | 独立干净环境产出正式验证报告，用后回收 |
| 制品验证 | 最终镜像 ID、参数化运行配置与测试输入 | 产出制品级验证报告，与目标环境检查分开记录 |

环境状态分为 `preparing`、`ready`、`suspended`、`failed`、`disposed`（进程存活且健康检查通过才标 `ready`）。依赖缓存按项目、工具链、OS/架构、锁文件和安装参数分键，锁文件变化即失效。测试数据用版本化脚本生成并与预览隔离；导入业务数据须审批并脱敏，禁止复制生产密钥。休眠前先关路由并确认整个进程组退出再释放进程配额，磁盘残留继续计入磁盘配额。三类环境共用开发执行总预算，普通预览不抢占正式验证资源。

### 2.2 人工接管与交还写入权

工作区写入权状态分为 `agent_owned`、`handoff_pending`、`human_owned`、`return_pending`，交接携带稳定 `handoff_id` 与 `expected_workspace_revision`：

1. 进入 `handoff_pending` 阻止新 Agent 写操作，停止或冻结现有写入进程；确认停稳后锁定接管基准并递增写入版本号转为 `human_owned`（进程不明持续核对）。
2. 接管期间用户经服务端编辑接口修改文件（Desktop 本地不跑 Git 或工具链），每次核验身份、路径、`base_revision` 与写入版本号。
3. 交还先停人工写入、冻结修改后快照与 diff、递增写入版本号交回 `agent_owned`，按 [D01 §9](01-domain-collaboration.md#9-工程引用输入集合与证据有效性) 重判受影响工作项与证据并注入差异引用。

用户关页面、断网或超时不会自动交还写入权。

### 2.3 候选预览与人工测试

开发环境与候选预览环境统一归 `modules/sandboxes/` 管理。Hub 从候选构建记录读取 `cloudhelm.project.json` 的 `preview`（未声明默认 `mode: "none"`）：
- `web_http` / `api_http`：声明 `entry_service`、`container_port`（1～65535）、`health_path`（默认 `/`）及可选多入口 `entries`（`api_http` 可另设 `docs_path`）。
- `none`：不填端口与服务名，启动预览返回 `preview_not_applicable`，人工测试走 `artifact_review`。

候选预览严禁绑定正式环境或注入线上密钥（命中报 `preview_environment_binding_forbidden`）。人工测试默认关闭；开启时 `integration` 核对候选与有效自动验证报告后创建 `HumanTestSession`，状态（`preparing`/`awaiting_human`/`testing`/`completed`/`expired`/`cancelled`）与结论分开存储：
- **在线测试（`live_preview`）**：`sandboxes` 建预览环境与访问授权，`execution` 按该预览操作 ID 预留配额并启动候选镜像，就绪后进入 `awaiting_human`。
- **产物核验（`artifact_review`）**：`mode="none"` 时直接进入 `awaiting_human`，绑定验证报告与候选产物引用，无需预览容器或预览槽。

指定测试人员可提交 `passed`、`changes_requested` 或按策略填理由提交 `skipped`，结论作为独立 `EvidenceRecord` 绑定制品、配置、数据版本与范围，任一输入变化须重判。等测试期间不占活跃 Run 或模型槽，但运行中的预览容器持续计入物理资源与预览槽。

### 2.3.1 人测期限、续期与资源让出

进入 `awaiting_human` 记 `ready_at` 起算有效期（排队等资源时间不计）：

| 策略项 | 初始值 | 说明 |
| --- | --- | --- |
| 空闲提醒 | 连续 30 分钟无人工操作 | 发回收提醒（自动探活与心跳不重置计时） |
| 提醒宽限 | 5 分钟 | 期满安全停止 |
| 初始硬期限 | `ready_at` 起 4 小时 | 到期前提醒，到期安全停止，不自动顺延 |
| 手动续期 | 最多 1 次，延长 2 小时 | 指定测试人员在到期前申请，在线测试另查容量与紧急排队 |
| 单轮总上限 | `ready_at` 起 6 小时 | 界面展示原期限、新期限与总上限 |
| 预览槽共享 | 普通预览与在线测试共用 1 槽 | 展示当前占用者与预计让出时间 |

资源紧张时按“已结束/已过期 → 空闲未开始 → 空闲测试中 → 活跃测试中（先提醒并给宽限）”顺序让出，仅获批紧急任务可要求普通环境让出。回收环境保留已提交反馈与有效 `passed` 记录；换新候选必须开新轮次。

## 3. 沙箱与构建执行器

远程发布按“项目 + 目标安装 + 平台”在 `project_build_bindings` 绑定目标宿主机上的构建 Runner 与归档库（`archive_store_id`），缺绑定或有歧义直接拒绝。同机交付时 Runner 在节点归档库写入并校验各服务归档，仅回报服务键、摘要、大小与平台，镜像不经 Hub 往返；正式检查与发布前验证在持有归档的节点使用独立验收资产执行。多服务构建按服务键锁定目录与配方，共享配方复用构建，第三方白名单镜像（PostgreSQL、Redis/Valkey、RabbitMQ、MySQL/MariaDB、MongoDB、Nginx 等）锁定 `@sha256:` 摘要导出并校验 OCI 归档。

开发沙箱在 Docker 内施加 CPU、内存、PID、非 root、只读根文件系统、挂载边界、时长与断网（`Internal: True`）硬限，不触碰控制面数据库、宿主机 Docker socket 或生产凭据。就绪容器内允许按 `ProjectDescriptor` 与白名单执行只读诊断（`sandbox.exec`）、测试/静态检查和容器内 HTTP 探针，执行前后核对 `manifest_digest`。按需镜像构建优先 rootless BuildKit（校验内核、cgroup 与 `infra/runtime/buildkit.apparmor`），拉私有依赖使用短期凭据或专用代理，不复用生产部署凭据。

## 4. 资源预留与组合任务

4 核 8GiB 同机 light 初始并发上限为：4 并发模型请求（`models` 队列默认并发，可按需在 1～16 调整）、2 活跃开发 Task、1 重执行槽、1 按需预览（均受实测物理余量约束）。DBOS 队列分工见[Hub 开发与维护 §2](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)；队列槽与物理资源分开核算，结束 Run 不释放仍在跑的外部 `Operation` 资源。

`resource_reservations` 通过 `operation_id` 外键直接挂到 `engineering_operations.operation_id`（不要求 `task_id`），构建、发布验证、预览和独立维护各自按自身操作预留释放。状态分为 `reserved`、`active`、`releasing`、`orphaned`、`released`：前四种未确认释放前均计入已占容量；租约过期转核对，绝不直接标 `released`。全栈联调等组合任务一次性预留整组资源，子步骤共用父级预留防止死锁；单任务超单机上限直接报错。控制面查询、取消与心跳保留独立连接池与事件循环配额。

### 4.1 紧急修复的优先级与预算

紧急优先级与 `EmergencyBudget` 须由有权限用户或预批 `Incident` 策略授予（Agent 只能申请）。`emergency` 队列仅调已就绪任务的排队顺序，设防饿死保护与连插次数上限，不增加物理并发槽，也不强杀迁移或状态不明的操作。未知模型费用继续挂账核对，不借切换预算池抹除。

### 4.2 共享宿主资源池与计量

每台物理宿主机有唯一 `physical_host_id` 与对应 `host_resource_pool_id`，统一绑定三类对象并共用同一把 `resource_pools` 锁与预算：
- **Runner 实例（`resource_runners`）**：以 `executor_instance_id` 标识，向指定归档库写入；
- **Remote Agent 目标安装（`delivery_targets`）**：登记所属宿主、安装 ID 与执行器，只读访问指定归档库；
- **归档库（`delivery_archive_stores`）**：以 `archive_store_id` 绑定宿主、可写 Runner 与只读 Remote Agent。

首次部署采用环境指定配额或项目默认配额（均缺失时提示补填），绝不自动占满节点余量。

#### 4.2.1 计量规则

`request_vector`（申请量）、`accounted_vector`（账本预留额）与 `hard_limits`（执行器施加硬限）均采用整数单位，初始申请与调额目标均须满足逐维 **`hard_limits <= accounted_vector`**：

| 资源维度 | 单位 | 预留与硬限规则 |
| --- | --- | --- |
| 内存 | MiB（`4GiB = 4096MiB`） | 覆盖服务、测试库、浏览器、构建器及全部子进程硬上限 |
| CPU | 毫核（`1000m` = 1 vCPU） | 组级 CPU quota/period 硬上限并记周期，不用 `shares`/`weight` 顶替 |
| 磁盘 | 字节 | 覆盖下载、解包、镜像层、缓存、工作文件与中间产物并存峰值 |
| 进程数 | PID/task 整数 | 组级硬上限（Linux `pids` 含线程） |
| 并发槽 | 整数槽数 | 同机重执行槽总上限 1，预览与在线测试共用 1 槽 |
| 互斥资源 | 稳定冲突键 | 单独判冲突（工作区写权、环境实例、宿主端口等） |

#### 4.2.2 配额预留计算项

每个物理宿主资源池的每个数值维度 `d` 须满足：

```text
B_r[d] = 预留 r 当前未释放的 accounted_vector[d]
A[d] = sum(全部未释放预留的 B_r[d]) + 运行中线上环境占用 + 单独计量的保留占用 K[d]
C_base[d] = min(配置预算[d], 宿主可分配实测总容量[d])
C_effective[d] = C_base[d] - 在容量侧扣减的占用 D[d]
H_r[d] <= B_r[d]
A[d] + 尚未计入账本或 D 的未知占用 U[d] + 新申请预留 N[d] <= C_effective[d]
```

线上运行环境占用含更新期并存的新旧容器；采用 `stop_before_start` 的 `worker` 服务在 `drain_timeout_seconds` 排空期继续占旧配额，旧容器退出移除后再启新版本。未知占用 `U[d]` 估不出上界时暂停该维度新准入。

#### 4.2.3 容量核算与释放条件

宿主机可分配总容量先扣系统、常驻平台与池外占用按总量算，每份未知占用或保留磁盘严格只记一次（`U`/`K` 或 `D` 二选一），既不双扣也不漏算。实测超限或硬限失效时暂停新准入并按安全规则停止现存任务。

### 4.3 Hub 原子预留与执行器确认

1. Hub 短事务同时锁操作归属对象与 `resource_pools`，核验幂等与 `request_digest`、权限、期限、整机容量与冲突键，一次性预留整组资源，同事务写入 `ResourceReservation`、事件、`WorkflowBinding` 与 DBOS 入队。
2. 执行器在绑定 `host_resource_pool_id` 的本地锁与账本中按原身份、摘要、`hub_incarnation` 与 `resource_generation` 幂等落库确认。
3. 启动前再核对权限、期限、归属状态（开发任务查 `control_revision`）、维护锁定、实测容量与冲突键；若启动前拒启，在同一启动锁内写入 `closed_unstarted` 永久作废。
4. 丢响应或拒启一律按原 `reservation_id` 反查，不新建第二份预留。

#### 4.3.1 调整身份、修订与生效顺序

在线调额沿用原 `reservation_id`（不改初始 `request_digest`），每次调额使用独立 `adjustment_id`、`expected_reservation_revision`、`target_accounted_vector`、`target_hard_limits` 和 `adjustment_digest`（同一预留同时最多一个未决调整）：
- 扩容须先在 Hub 短事务按 `B_hold[d] = max(B_old[d], B_target[d])` 预扣增量，再由执行器提硬限；
- 缩容须先由执行器确认新硬限覆盖整组及全部子进程安全生效后，再通知 Hub 减预留（一维缩容不可提前抵扣另一维扩容）；
- 异常或丢响应按原 `adjustment_id` 反查，期间始终按 `B_hold` 保守计算。

当前版本尚未开放运行中原位安全调额，改动已有配额须停整组进程、作废旧预留、核对或转记磁盘后以新 `reservation_id` 重新申请。

### 4.4 Hub 与执行器差异核对及证据

丢接受响应按原 `reservation_id` 反查补回；拒启须持启动锁写 `closed_unstarted`；Hub 误判结束但执行器仍有活进程时标 `releasing`/`orphaned` 继续占配额；未登记占用按 `U`/`D` 单次扣减并限准入。

#### 4.4.1 分维释放与磁盘保留

| 资源类型 | 允许释放的前置条件 |
| --- | --- |
| 内存、CPU、PID 与运行槽 | 确认整个资源组及全部子进程退出，且旧启动路径已永久作废（未启动看本地锁下的 `closed_unstarted`） |
| 互斥冲突键 | 确认对应写入者、服务或端口已终止且残留对象不再冲突 |
| 磁盘空间 | 拿到存储后端实际回收证明，或通过 `transfer_id` 在事务内将剩余字节连续转入同池保留占用 `K`（或 `D`），再减原预留 |

进程退出只释放尚未落盘的磁盘预算，已落盘的镜像、缓存或卷字节在拿到真实回收证明前持续计占（仅触发异步 GC 或删卷名返回 200 均不算已释放）。

#### 4.4.2 最小验收证据

共享宿主核心验收覆盖：4GiB 池拒 5GiB 硬限组合、同物理机多 Runner 与线上部署并发竞争不超配、首装不吃满余量、独立发布验证与预览按 `operation_id` 预留、创建/调额幂等与修订冲突、扩容丢响应按 `max(旧值, 目标值)` 保守算、未开放原位调额直接拒绝、退出后残留 7GiB 磁盘继续计占且 GC 不算释放，以及作废与磁盘转记丢响应核对。

## 5. 部署档位与容量预算

平台支持**同机 light**（控制面、PostgreSQL 与开发 Runner 共处一台 4 核 8GiB Linux 主机）和**独立 Runner**（4 核 8GiB Hub + 独立执行节点，分开统计资源）。Runner 注册时上报并实测核验 `executor_instance_id`、`host_resource_pool_id`、`physical_host_id`、OS/架构、硬限能力与协议版本。

### 5.1 4 核 8GiB 同机 light 初始预算

| 预算项 | 初始规划值 | 说明 |
| --- | --- | --- |
| 常驻平台 | 2GiB（2048MiB） | API/DBOSClient、单 worker、PostgreSQL、Docker/Runner、反代与连接池 |
| 系统与文件缓存 | 1GiB（1024MiB） | 宿主机基础占用与页缓存 |
| 突发余量 | 1GiB（1024MiB） | 控制请求、检查点与短时峰值，不提前分配 |
| 开发执行共享预算 | 4GiB（4096MiB） | 全部开发构建、服务、测试库、浏览器、预览及子进程总和（CPU 初始上限 `3000m`） |
| Swap / 磁盘 | Swap 仅缓冲峰值；建议 SSD 按项目实测 | Swap 不计常规容量 |

同机跑不下的重型项目按实测划归独立 Runner 档位，不强调纸面配额掩盖 OOM 或磁盘不足。

## 6. 构建输入与验证证据

`BuildRun` 绑定只读 `InputSet`（源码 commit、源 Compose、`ProjectDescriptor`、构建步骤、工具链与基础镜像摘要、依赖锁、目标架构与构建参数）；同一 commit 更换构建参数或架构属不同构建变体，不可直接复用旧产物。源码测试/审查、构建来源与最终镜像运行验证三类证据分开记录，制品摘要由宿主机受信任采集器计算。

### 6.1 正式验收资产与结果完整性

`AcceptanceSuiteRevision` 由 `integration` 管理，锁定脚本来源、执行入口、关键断言、允许跳过规则与测试数据集，以只读方式挂载进验证环境，被测候选无法篡改入口或降低通过标准。修改正式验收标准须提交新修订并按策略审批。受信任采集器核对报告完整性：缺失必需检查、异常跳过或未跑均判不通过，大日志存制品库。

## 7. 集成与项目合并队列

任务内 `IntegrationAttempt` 锁定候选组合；项目级合并队列按 `(project_id, source_id, target_branch)` 基于目标分支最新提交三方合并、复验、审查后以“预期旧目标分支 SHA”条件更新远端分支。期间若目标分支推进或策略重写 commit，队列基于新提交重新集成验证，不套用旧 SHA 报告。

## 8. 费用核算与未知 usage

每次真实模型请求（含参数修复、SDK 重试与压缩）先登记请求并校验预算。完成后按真实 `usage` 和 `packages/contracts/data/model_prices/` 版本化价格表用精确十进制算费用，计算费用与厂商账单分开存储；缺 `usage` 或定价记 `unknown`/`null`，不按 0 估算。按 `ModelRequestRecord` ID 去重，重放不重复记账；任务暂停时禁止发保缓存空请求。

## 9. 保留、清理与交付

清理工作区前确认 commit、patch、报告与恢复引用已归档；制品与缓存按第 4.4.1 节算入宿主磁盘，大对象只存制品存储。垃圾回收采用“标记 + 延迟删除”并跳过活跃工作流、`WaitCondition`、`InputSet`、证据及恢复引用，确认存储后端删完再改账本。制品落盘按“临时文件 → 校摘要 → 原子重命名”执行。两档 24 小时容量测试见 [D06 §10](06-implementation-validation.md#10-两档部署容量测量方法)。
