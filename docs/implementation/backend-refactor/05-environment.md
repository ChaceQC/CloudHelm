# 环境、部署与日常维护

[返回总计划](README.md) · 前置 [AUTO-03](00-automation.md#auto-03) · 下一项 [AUTO-04](00-automation.md#auto-04)

本章把环境状态、部署变更和日常维护三条线理顺：环境模块负责说清“期望跑什么、正在改什么、线上实际跑着什么”，部署模块管计划、审批、执行和应用回滚，维护模块管重启、备份和数据恢复。监测、故障和通知从 [OPS-01](06-operations.md) 接手。

[部署配置专题](08-deployment-config.md)贯穿本章。代码写完后再按 Release 和服务为每个环境填环境变量、密钥与文件；平时只改运行参数或换证书时，直接从环境页复用线上 Release 发起更新，不需要新建开发任务。

## ENV-01 由环境模块统一解释线上运行版本

前置：[AUTO-03](00-automation.md#auto-03)（使用已登记的节点、宿主容量和发布模块的版本有效性查询）。

**现在的问题**

线上到底跑着哪一版，目前代码里有三处各自为政的算法，升级一旦中断就会互相打架：

- [begin_deployment](../../../modules/delivery/deployment_control.py) 在签发第一个步骤许可、容器还没动的时候，就把目标版本和配置修订写进了 [environment_bindings](../../../modules/delivery/deployment_tables.py)。
- [drift.py](../../../modules/operations/drift.py) 里的 `effective_plan_id` 自己另推了一套生效计划，被 `drift.py` 本身以及原 `modules/operations/backups.py`（已迁入 [modules/maintenance/backups.py](../../../modules/maintenance/backups.py)）、[incidents.py](../../../modules/operations/incidents.py)、[investigation_report.py](../../../modules/operations/investigation_report.py)、[repair_live.py](../../../modules/operations/repair_live.py) 和 [sampling.py](../../../modules/operations/sampling.py) 共 6 处代码共同依赖。
- [operations/queries.py](../../../modules/operations/queries.py) 的 `incident_detail` 又按时间戳去猜故障发生时的部署编号。

前端页面也跟着失真：[EnvironmentSecretsPanel.tsx](../../../apps/desktop/src/components/EnvironmentSecretsPanel.tsx) 把每个名字下最新未撤销的密钥直接标成“当前生效”，[PlanReleaseComparison.tsx](../../../apps/desktop/src/components/PlanReleaseComparison.tsx) 则拿发布验证配置作为对比起点。

**怎么改**

1. 把环境绑定、配置修订、密钥引用和现场观测收归环境模块，明确分开保存三件事：**上次确认生效的计划**、**当前目标版本**和**正在执行的变更操作 ID**。环境修订号只用来判断计划有没有过期，不能拿来推算线上生效了哪个版本。
2. 依据 [TargetObservation、ObservedService](../../../packages/contracts/deployments/records.py) 和节点 [observe](../../../services/remote-agent/observations.py) 上报的现场记录，逐项核对执行器实例、采集时间、容器镜像、配置修订、来源操作和数据库版本，再由 Hub 反查对应的计划与 Release。例如从 A 升级到 B 中途停下，后端已经换成 B、前端还跑着 A，就逐个服务标清各自的实际来源，整套环境版本留空；清楚区分计划允许的旧容器复用、更新中断和计划外变动。样本过期、缺失或字段无法确认时直接标明原因，不拿目标版本硬顶。
3. 改写 [EnvironmentView 的组装](../../../modules/delivery/deployment_application.py)，由它统一向环境详情、[Desktop 环境卡片](../../../apps/desktop/src/components/EnvironmentDeployCard.tsx)、部署、维护、采样和[线上修复](../../../modules/operations/repair_live.py)提供运行状态。删除 [effective_plan_id](../../../modules/operations/drift.py) 及其 6 处调用和 `incident_detail` 各自推算线上版本的逻辑。只有计划要求的步骤、健康检查和现场核对全部通过，才更新“上次确认生效的计划”。
4. 查询结果同时返回上次确认时间、当前观测编号以及每个服务的来源版本。新执行器接管后，旧执行器最后一次上报只保留用于追溯。只要服务来源无法确认，就指出缺少哪项现场记录，暂停依赖该来源的变更和修复，等节点重新采集后再判断。
5. 同步调整桌面端：[EnvironmentSecretsPanel.tsx](../../../apps/desktop/src/components/EnvironmentSecretsPanel.tsx) 拆开展示“最近上传 / 下次选用 / 线上实际生效”，按真实来源标出哪个服务在用哪个版本（只上传新证书不改变线上标记）；[PlanReleaseComparison.tsx](../../../apps/desktop/src/components/PlanReleaseComparison.tsx) 改为拿各服务上次确认的线上配置作对比起点。

**怎么验证**

- 重点验证从 A 升级到 B 的两种中断情况：
  - **替换容器前中断**：拉取制品或预检阶段停止，核对现场确认服务未动，环境页、漂移检查和维护入口统一显示 A，解除占用后可以正常维护 A。
  - **部分服务更新后中断**：后端已换成 B、前端仍是 A，页面逐个服务标出后端来源 B、前端来源 A，整套环境版本留空，原操作保留记录等待新观测和恢复计划接手。
- 同时验证：只上传新密钥不发起部署时，线上生效标记不变；观测过期或换了新执行器还没完成采集时，依赖线上来源的修复和变更会被暂停并提示缺少观测。

## ENV-02 部署和回滚共用计划与审批

前置：ENV-01。

**现在的问题**

回滚入口 [post_create_rollback](../../../services/hub-api/routes_backups.py) 目前挂在备份路由文件里，容易和应用回滚、数据还原混在一起。

更隐蔽的问题藏在原 `modules/operations/rollback.py`（已迁入 [modules/delivery/rollback.py](../../../modules/delivery/rollback.py)）：没有数据库迁移风险时它走的是标准 `create_plan`，但一旦遇到迁移风险且用户勾选确认，就会改走自建的 `_create_acknowledged_rollback_plan`——里面写死了 `registry_sources=()`，还绕过了 Release 有效性和镜像仓库凭据校验。此外，[DeployHubPanel.tsx](../../../apps/desktop/src/DeployHubPanel.tsx) 等前端入口还没有接通逐服务配置，重启范围也按整套环境修订号粗算，容易让没变配置的服务陪着重启。

**怎么改**

1. 把 [post_create_rollback](../../../services/hub-api/routes_backups.py) 从备份路由移到部署入口。保留“按历史成功部署”和“按指定 Release”两种回滚方式，核对项目、环境和目标版本一致；历史配置只作为建议参数，由 [prepare_deployment](../../../modules/delivery/deployment_prepare.py) 按当前环境生成可用配置，缺参数或密钥引用时返回缺少的配置项。
2. 删除原 `modules/operations/rollback.py` 里的 `_create_acknowledged_rollback_plan` 旁路，让正常部署、应用回滚和中断恢复全部走统一的 [create_plan 和 plan_steps](../../../modules/delivery/deployment_planning.py)。统一检查 Release 是否有效、各服务制品读取路径、镜像仓库凭据、目标平台、执行器、端口、宿主余量和现场状态，将解析后的配置、受影响服务、停机范围、迁移策略、风险提示和有效期锁进只读的 `DeploymentPlan`，一并写入审批摘要。
3. 明确应用回滚不动业务数据库：对照线上数据库版本和目标 Release 的迁移链，把兼容风险清楚列出来等用户确认；无法核实数据库版本或已知不兼容时直接阻止执行。需要还原业务数据走 ENV-04 的恢复入口。
4. Desktop 展示差异，用户通过 [approve_plan](../../../modules/delivery/deployment_control.py) 审批；AUTO-04 同步接通环境预授权自动审批入口。两种来源都按具体计划记下审批或预授权记录，在同一个事务内保存决定、事件并向 [DBOS 部署工作流](../../../modules/delivery/deployment_workflows.py) 入队。真正执行前重新核对现场与权限，接口受理后按原操作 ID 查询步骤进度和阻塞原因。
5. 打通 [DeployHubPanel.tsx](../../../apps/desktop/src/DeployHubPanel.tsx)、环境页和待办的[统一运行配置入口](08-deployment-config.md#resolve)，从预览、补齐配置到生成计划全程带着所选 Release 和环境。自动准备、手动部署、回滚和修复共用同一套配置解析，并按各服务的启动输入差异精确计算 `downtime_services`，配置和镜像都没变的服务不陪着重启。

**怎么验证**

- 已有 [通用运维检查](../../../tests/e2e/universal_monitoring.py) 覆盖回滚风险提示，可继续复用。
- 重点验证：正常部署和勾选迁移风险后的回滚都经过完整校验——目标版本不符、镜像仓库凭据已撤销或 Release 失效时，两条入口都会拒绝执行；现场状态变化后必须重建计划并重新审批，旧审批不能复用；验证回滚完成后容器切回了目标版本，业务数据库的迁移版本和数据原封不动；只改单个服务的运行配置时，其他无关服务没有被重启。

## ENV-03 按原操作核对远端执行、停止和异常清理

前置：ENV-02。

**现在的问题**

远端执行和异常清理存在两个真实的卡死 bug：

1. **首次拿许可前断线并取消，本地台账永久占坑**：[Agent.advance](../../../services/remote-agent/runtime.py) 在申请许可前先调用 [Ledger.receive](../../../services/remote-agent/ledger.py) 在本地 SQLite 写入一条 `status='active'` 的记录（受环境唯一占用索引约束）。如果刚好在这时断线且 Hub 取消了该操作，Hub 见从未签发过许可就直接把操作标成停止、不再下发；节点重连后收不到取消指令，本地永远残留这条 `active` 记录，后续该环境再也部署不了。
2. **异常清理停留在早期三服务示例项目的硬编码里**：[archive_closeout_scope](../../../packages/contracts/deployments/closeout.py) 只认 `delivery_mode` 为 `archive` 或 `ghcr`，而计划生成器对镜像仓库模式写的是 `registry`，导致镜像仓库拉取失败后根本进不了清理流程；升级分支还硬编码要求 `set(state.services) == {"postgres", "backend", "frontend"}` 且必须有数据库版本，静态站、单 API 或自定义服务名的项目一出故障就会卡死。

另外，Hub 当前通过 `bundle-inputs` 把整份计划的密钥一次性发给节点，[remote-agent/containers.py](../../../services/remote-agent/containers.py) 在修改机密文件属主失败时甚至会把权限放宽到全员可读的 `0444`。

**怎么改**

1. 梳理 [issue_permit](../../../modules/delivery/remote_permits.py) 的每步许可条件：在线核对权限、预算、控制版本、Release 有效性、执行器实例与版本、输入摘要、前一步结果、现场状态和有效期。首次签发许可、登记进行中的操作和预留宿主资源同事务提交；节点启动每步前检查许可并写入本地执行意图，许可失效就不再启动新步骤。
2. 修补“首次许可前断线并取消”的卡死问题：节点重连后主动查本地未完成的 `active` 操作，向 Hub 查询其真实状态。如果原操作仍有效，继续沿用原操作 ID；只有 Hub 确认已取消或终止、从未签发过许可，且本机也没有许可和步骤启动记录时，才调用 `discard_unissued` 清理待执行记录。如果 Hub 已签发许可但响应丢失，先核对已签发许可列表和本地台账，不直接删除。
3. 理顺[取消操作](../../../modules/delivery/cancel_application.py)与中断恢复：取消后 Hub 立即停发新许可，节点作废未用许可，查询原进程、步骤和现场后回报停止结果；若已开始数据库迁移，按原操作查询实际数据库版本和后置检查。部分更新通过 `recovery_of` 发起恢复计划，核对停止记录和现场后再审批。结果未确认前继续占用冲突资源，不盲目重放；已结束的操作收到迟到上报只归档。
4. 按当前计划的制品来源和实际服务清单改写 [archive_closeout_scope](../../../packages/contracts/deployments/closeout.py)、[节点清理](../../../services/remote-agent/closeout.py)和 [Hub 清理核对](../../../modules/delivery/closeout_application.py)，同时支持 `archive`、`registry` 等计划来源，去掉写死的三服务名与必填数据库版本限制。首步拉取失败后核对拉取进程、临时文件和容器，确认首次部署无残留运行对象、或升级保留了原现场，再由有权限的用户确认关闭；未真正回收的磁盘继续计入占用。
5. 收紧 `bundle-inputs` 的下发范围并按[节点注入规范](08-deployment-config.md#apply)落实：让服务更新、迁移和初始化步骤分别只拿到计划允许的变量和文件；核对运行账号、只读权限和实际挂载，彻底删掉 [containers.py](../../../services/remote-agent/containers.py) 改属主失败时把机密文件权限放宽到 `0444` 的逻辑；逐服务确认旧配置不再使用后再清理。

**怎么验证**

- 重点验证两个卡死 bug 的修复：
  - 写入本地 `active` 后、尚未拿到首个许可前断线并由 Hub 取消，节点重连后能主动查清状态并调用 `discard_unissued` 清理占坑，随后该环境可以重新部署。
  - 无数据库静态站、单 API 服务和自定义服务名项目在镜像仓库模式（`registry`）拉取失败后，能正常走完进程与临时文件清理并关闭操作。
- 其他关键异常与安全场景：撤销权限后停止签发后续许可；许可响应丢失后按已发许可核对不重复执行；节点重启后按本地台账核对原操作，仍有未确认进程或现场不明时阻止互斥操作；机密文件改属主失败时报错停止，不生成 `0444` 权限文件。

## ENV-04 从环境直接发起重启、备份和数据恢复

前置：ENV-03。

**现在的问题**

重启服务现在被绑死在故障流程上：接口挂在 `/api/projects/{project_id}/incidents/{incident_id}/restarts`（见 [routes_restart.py](../../../services/hub-api/routes_restart.py)），原 `modules/operations/restart.py`（已迁入 [modules/maintenance/restarts.py](../../../modules/maintenance/restarts.py)）的 `current_plan` 强制要求存在一个处于 `investigating` 状态的故障，[RestartPlan](../../../packages/contracts/maintenance/restart.py) 也把 `incident_id` 和 `incident_revision` 设为必填。平时没出故障时，连重启单个服务都做不了。

同时，备份和恢复没有走在线许可：现在由 [remote_application.py](../../../modules/delivery/remote_application.py) 在节点轮询时直接下发，[runtime.py](../../../services/remote-agent/runtime.py) 执行前不拿许可，直接靠 `_current_binding_plan()` 翻本地台账里最新一条成功的部署计划去猜目标容器和卷。

**怎么改**

1. 把[重启路由](../../../services/hub-api/routes_restart.py)改到项目下的 `/environments/{binding_id}/restarts`，按环境和操作 ID 关联申请、审批与结果，删除重启表对故障的必填外键。Desktop 环境页可以直接选择当前已部署的常驻服务发起重启，[故障页](../../../apps/desktop/src/components/IncidentRestarts.tsx)复用同一入口，只把操作结果关联到故障记录。
2. 从 [RestartPlan](../../../packages/contracts/maintenance/restart.py) 删除 `incident_id` 和 `incident_revision`，保留环境修订号并补上各服务的实际版本来源；重启复用原镜像和当前配置，排除初始化服务。把[备份和恢复](../../../modules/maintenance/backups.py)及其记录迁入维护模块：备份列明数据库和卷，恢复列明备份来源、摘要、覆盖范围和停机影响。
3. 把重启所需的 `incident.request`、`incident.approve` 改为独立的环境维护申请与审批权限，在 [PRE-01](README.md#pre-01) 逐角色明确授权范围。由环境预授权策略决定是否允许自动重启或按计划备份，需要人工审批时等待有权限的用户处理；**覆盖业务数据的恢复必须经过单独人工批准**。每次执行决定都绑定具体操作和有效期，执行前再次检查权限、目标和环境占用，与部署统一做冲突检查；审批过期后只阻止启动，已运行的操作仍要核对完结果。
4. 把备份和恢复从轮询直接下发改为先在线取得许可。[节点执行](../../../services/remote-agent/backups.py)前落盘保存原操作 ID 和输入摘要，按获批的服务来源定位容器和卷，删除 `runtime.py` 里靠 `_current_binding_plan()` 猜目标的逻辑。备份后核对加密文件摘要，恢复前核实备份归属与完整性，恢复后重新核对数据、数据库版本和服务状态；断线后先查本机结果，如果已经部分覆盖就立刻暂停并报告范围，不自动二次覆盖。

**怎么验证**

- 已有 [通用运维检查](../../../tests/e2e/universal_monitoring.py) 覆盖备份和恢复主流程，按新接口调整后复用。
- 重点验证：没有活跃故障时也能独立完成重启、备份和恢复三种操作；未审批、备份摘要不匹配或审批后环境状态变化时，节点不做任何写入；维护操作成功不会自动关闭关联故障；恢复中途断线重连后若已部分覆盖，能暂停并准确报告影响范围。

## ENV-05 分开远端通道、现场探测与本机应急

前置：ENV-04。

**现在的问题**

通道耦合加上同步探测，现在会把整台节点的控制指令一起堵死：

- [RemoteApplication.poll 和 report](../../../modules/delivery/remote_application.py) 把部署、重启、备份、恢复全混在一起，[RemotePollResult](../../../packages/contracts/nodes/remote_channel.py) 塞了四个可选字段，[Channel.poll](../../../services/remote-agent/channel.py) 和节点主循环只能靠逐个判空来组合判断。
- [Agent.run_once](../../../services/remote-agent/runtime.py) 每轮先同步跑完所有环境的探针和证据上报，最后才去 `poll()` 领控制命令。同时 [RemoteBindings](../../../packages/contracts/nodes/remote_channel.py) 对 `probes` 设了上限 64 条，而 [sampling.py](../../../modules/operations/sampling.py) 下发时没有分页——节点上只要同时有 65 个到期探针，响应直接触发校验报错，连带着整台节点的部署、维护和停止命令全都领不到。

**怎么改**

1. 拆开 [RemoteApplication.poll 和 report](../../../modules/delivery/remote_application.py)：通道只负责节点认证、校验节点范围、消息收发和分派；部署和维护各自决定可领取的工作、许可条件与结果处理，并在自己的事务中写结果和事件。把 [RemotePollResult](../../../packages/contracts/nodes/remote_channel.py) 中四个可选字段的组合判断改成明确的工作类型，同步替换 [Channel.poll](../../../services/remote-agent/channel.py) 和节点分发分支。
2. 解决探针超限和慢探测阻塞控制通道的问题：Hub 按到期时间分批下发探针（每批最多 64 个，剩余的继续分批领取），避免撑爆 `RemoteBindings.probes`。在节点进程内将 HTTP、TCP 探测和证据采集放到独立任务中，按采集时间和环境异步上报，让停止命令和原操作核对随时可领、不等待慢探测。启动新步骤所需的现场状态检查仍同步执行，过期样本不能用来签发许可。
3. 节点本地台账继续保存许可、执行意图、进程和结果，重启后先按原操作核对。保留[本机应急入口](../../../services/remote-agent/emergency_workflow.py)：只允许预先授权的管理员在目标机手动触发（满足应急条件并确认旧操作已经停止），断线不会自动接管；重连后由 [Hub 核对报告并审批交还](../../../modules/delivery/emergency_application.py)，双方确认交还前暂停普通派发。

**怎么验证**

- 重点验证：节点上同时出现 65 个到期探针时能够按每批最多 64 个分批领取，不触发响应校验报错；在慢探针长时间超时的过程中，节点依然能及时收到并执行停止请求；节点重启后优先补报原操作结果，不重复启动旧步骤。
- 本机应急场景：确认断线不会自动触发接管，管理员在目标机手动接管前会拦截仍在运行的旧操作；重连后走 Hub 核对和审批交还，交还确认响应丢失时能按原记录继续完成，双方确认前普通部署保持暂停。
- 下一章的 [OPS-01](06-operations.md) 将直接消费这里提供的环境与服务来源、探针样本和处置结果，不再自行推断线上版本。
