# 环境、部署与日常维护

[返回总计划](README.md)

以下是根据 `830f893` 源码提出的改动，待评审、未实施。环境模块负责说明期望部署什么、正在变更什么、现场实际运行什么。部署模块负责计划、审批和执行，维护模块负责重启、备份和数据恢复。监测、故障与通知由 OPS-01 起接手。

[部署配置专题](07-deployment-config.md)贯穿本章。用户可以等代码写完，再按版本和服务配置环境变量、密钥与文件。只改运行值时从环境页直接选择线上 Release，无需创建开发任务。

每项在同一版中替换表定义、[初装 SQL](../../../database/migrations/hub_baseline.sql)、权限、Hub 与 Remote OpenAPI、工作流注册及全部调用方。用新空库和隔离的节点台账验证，删除旧实现和协议，不迁移旧数据、不双写。若需撤回平台改动，先停发新操作，核对已启动的进程和现场变化，整套恢复原版组件及其原隔离数据。业务数据库不随平台撤回。

## ENV-01 由环境模块解释每个服务的线上版本

前置为 [AUTO-03](00-automation.md#auto-03)。使用已登记的节点、宿主容量和发布模块提供的版本有效性查询。

1. [begin_deployment](../../../modules/delivery/deployment_control.py) 在首次签发许可时就会把目标版本写入 [environment_bindings](../../../modules/delivery/deployment_tables.py)。将环境绑定、配置修订、密钥引用和观测移入环境模块。分开保存最近一次确认生效的计划、当前目标和在途操作 ID。环境修订号用于判断计划是否过期，不能据此推断哪个版本已生效。
2. 根据 [TargetObservation 和 ObservedService](../../../packages/contracts/p1/delivery_records.py) 逐项核对执行器、采集时间、容器镜像、配置修订、来源操作和数据库版本。由 [observe](../../../services/remote-agent/observations.py) 提供现场记录，Hub 按操作追溯计划和 Release。保留沿用旧容器的来源，区分计划允许的复用、更新中断和计划外变化。过期、缺失或无法确认的字段标明原因，不用目标版本补齐。
3. 改写 [EnvironmentView 的组装](../../../modules/delivery/deployment_application.py)，统一向环境详情、[Desktop 环境卡片](../../../apps/desktop/src/components/EnvironmentDeployCard.tsx)、部署、维护和[故障修复](../../../modules/operations/repair_live.py)提供上述结果。移除 [effective_plan_id](../../../modules/operations/drift.py) 及调用方按最近修订自行推算的逻辑。只有计划要求的步骤、健康验证及现场核对均通过时，才更新生效计划。
4. 查询同时返回上次确认时间、当前观测编号和每个服务的来源版本。新执行器接手后，旧执行器最后一次上报只供追溯。若服务来源无法确认，指出缺少哪项记录，暂停依赖该来源的变更和修复，等节点重新采集后再判断。
5. [密钥与文件面板](../../../apps/desktop/src/components/EnvironmentSecretsPanel.tsx)按实际来源标明哪个服务在用哪个版本。最近上传、用户选用和线上生效分别展示。将[计划对比](../../../apps/desktop/src/components/PlanReleaseComparison.tsx)的起点改为各服务最后确认的配置。只上传证书不应改变线上标记。

已有 [观测检查](../../../scripts/p4_observation_check.py) 覆盖部分容器更新。补验从 A 升到 B 的两种中断。替换容器前终止并确认现场未变，仍显示 A，解除占用后可维护 A。若后端已换成 B、前端仍是 A，页面逐项显示来源，整套版本留空。保留原操作，待新观测和恢复计划核对。

## ENV-02 部署和应用回滚共用计划与审批

依赖 ENV-01。

1. 把 [post_create_rollback](../../../services/hub-api/routes_backups.py) 从备份路由移到部署入口。保留选择历史成功部署或指定 Release 的操作，核对项目、环境和目标是否一致。历史配置只用于建议参数，由 [prepare_deployment](../../../modules/delivery/deployment_prepare.py) 按当前环境生成适用配置，缺少参数或密钥引用时返回待补项。
2. 删除 [回滚专用的计划构造](../../../modules/operations/rollback.py)。将部署、回滚和中断后的恢复请求交给 [create_plan 与 plan_steps](../../../modules/delivery/deployment_planning.py)。统一核对 Release、各服务取件路径、平台、执行器、端口、宿主余量和现场版本。将解析后的配置、受影响服务、停机范围、迁移策略、风险和期限写入只读的 `DeploymentPlan`，纳入审批摘要。
3. 对照线上数据库版本和目标迁移链。应用回滚保留现有数据库，列出兼容风险并要求用户确认。无法核实版本或已知不兼容时阻止执行。恢复备份另走 ENV-04。
4. Desktop 展示差异，用户可通过 [approve_plan](../../../modules/delivery/deployment_control.py) 批准计划。AUTO-04 同步接通按环境授权执行的入口。两种来源均按具体计划记录授权依据，在同一事务保存决定、事件并向 [DBOS 部署工作流](../../../modules/delivery/deployment_workflows.py) 入队。执行前重新核对，受理后按原操作 ID 查询实际步骤和阻塞原因。
5. 让[版本库](../../../apps/desktop/src/DeployHubPanel.tsx)、环境页和待办共用[运行配置入口](07-deployment-config.md#resolve)。从预览、补齐到生成计划都带着所选版本和环境。自动准备、手动部署、回滚和修复共用解析结果。按服务启动输入差异计算 `downtime_services`，保留配置未变且无需一起重启的服务。

已有 [阶段检查](../../../scripts/p1/check_phase4_universal.py) 覆盖回滚风险提示。补验两类入口在目标不符、凭据撤销或版本失效时均拒绝执行。现场变化后重建计划、重新审批，旧审批不得套用。验证回滚后应用版本已换，数据库版本和数据保持原样。

## ENV-03 按原操作核对远端执行、停止和恢复

依赖 ENV-02。

1. 从 [issue_permit](../../../modules/delivery/remote_permits.py) 整理各步许可条件。逐步在线核对权限、预算、控制版本、发布有效性、执行器实例与版本、输入摘要、前一步结果、现场和有效期。首次许可、在途登记和宿主资源预留同事务提交。节点在启动前检查许可并记录执行意图，许可失效就不再启动新步骤。
2. [Agent.advance](../../../services/remote-agent/runtime.py) 在申请许可前已调用 [Ledger.receive](../../../services/remote-agent/ledger.py)。补上此时断线的重连查询。若原操作仍有效，继续用原 ID。只有 Hub 确认已取消或终止且从未签发许可、本机也没有许可和启动记录，才能清掉待执行记录。已签发但响应丢失时，先核对已发许可和本机台账。
3. [取消操作](../../../modules/delivery/cancel_application.py) 后停止发新许可，节点作废未用许可，查询原进程、步骤和现场，回报停止结果。若已开始迁移，按原操作查询数据库版本和后置检查。部分更新走 `recovery_of` 关联的恢复计划，核对停止记录和现场后重新审批。结果不明时继续占用冲突资源，禁止重放，已经结束的操作收到迟到结果只归档。
4. 计划生成的仓库模式是 `registry`，[archive_closeout_scope](../../../packages/contracts/p1/closeout_contracts.py) 目前只识别 `archive`、`ghcr`，升级还写死了三个服务。按当前制品来源和计划服务清单改写[节点清理](../../../services/remote-agent/closeout.py)与 [Hub 核对](../../../modules/delivery/closeout_application.py)。首步失败后核对拉取进程、临时文件和容器。确认首装无残留运行对象或升级保留原现场，再由有权限的用户结束操作。未回收的磁盘继续计入占用。
5. 同步改造 `bundle-inputs` 的下发范围和[节点实际注入](07-deployment-config.md#apply)。让服务、迁移和初始化步骤分别取得计划允许的变量和文件。核对运行账号、只读权限及实际挂载，删除机密文件无法改属主时改用 `0444` 的分支。逐服务确认旧配置不再使用后再清理。

已有 [许可演练](../../../scripts/p4_permits.py) 覆盖撤权、停止和恢复。补验首个许可前断线后取消、许可响应丢失、无数据库项目拉取镜像失败。重启节点后核对原操作，确认不会重复启动，仍有进程或现场不明时不能开始互斥操作。

## ENV-04 从环境直接发起重启、备份和数据恢复

依赖 ENV-03。

1. [current_plan](../../../modules/operations/restart.py) 依赖调查中的 Incident。将 [重启路由](../../../services/hub-api/routes_restart.py) 改到项目下的 `/environments/{binding_id}/restarts`，以环境和操作 ID 关联申请、审批及结果。删除重启表对故障的必填依赖。Desktop 环境页可选实际部署的常驻服务，[故障页](../../../apps/desktop/src/components/IncidentRestarts.tsx) 调同一入口，故障只关联处置记录。
2. 从 [RestartPlan](../../../packages/contracts/p1/restart.py) 删除故障编号和故障版本，保留环境修订并补上各服务来源。重启复用当前镜像和配置，排除初始化服务。将[备份和恢复](../../../modules/operations/backups.py)及其记录移入维护模块。备份列明数据库和卷，恢复列明备份来源、摘要、覆盖范围与停机影响。
3. 将现有重启所需的 `incident.request` 和 `incident.approve` 调整为环境维护的申请与审批权限，评审时逐角色核对授权范围。由环境授权策略决定是否可自动重启或按计划备份，要求人工审批时等待有权限的用户处理。覆盖业务数据的恢复须单独人工批准。所有执行决定绑定具体操作和有效期。执行前重查权限、目标和环境占用，与部署统一检查冲突。审批过期只能阻止启动，已运行的操作仍要确认结果。
4. 将备份和恢复从轮询后直接执行改为先在线取得许可。[节点执行](../../../services/remote-agent/backups.py) 前保存原操作 ID 和输入摘要，按获批的服务来源定位容器和卷，移除按最近成功计划猜测目标的逻辑。备份完成后核对加密文件摘要，恢复前核实归属和完整性，恢复后复查数据、数据库版本和服务状态。断线后先查本机结果，若已部分覆盖则暂停并报告范围，禁止自动再覆盖。

已有 [重启演练](../../../scripts/p5_restart_drill.py) 从故障进入，[阶段检查](../../../scripts/p1/check_phase4_universal.py) 含备份和还原。补验无故障也能完成三种操作，未审批、备份摘要不符或审批后环境变化时均无写入。维护成功不自动关闭故障。

## ENV-05 分开远端通道、现场探测与本机应急

依赖 ENV-04。

1. 拆开 [RemoteApplication.poll 和 report](../../../modules/delivery/remote_application.py)。通道负责认证、校验节点范围、收发和分派消息。部署和维护分别决定可领取的工作、许可条件与结果处理。轮询返回一种明确的工作类型，逐一替换 [Channel.poll](../../../services/remote-agent/channel.py) 中多组可选字段的组合判断。各模块在自己的事务中写入结果和事件。
2. [Agent.run_once](../../../services/remote-agent/runtime.py) 当前先遍历全部环境探测并上传证据，再轮询控制请求。按[远端协议](../../../packages/contracts/p1/remote_delivery.py)每批最多派发 64 个到期探针，剩余按到期时间续取，将 HTTP、TCP 探测与证据采集移到进程内独立任务，按采集时间和环境上报。停止请求和原操作核对不等待慢探测。启动新步骤所需的现场检查仍同步执行，过期样本不得用来签发许可。
3. 节点台账保存许可、执行意图、进程与结果，重启后先按原操作核对。保留[本机应急入口](../../../services/remote-agent/emergency_workflow.py)，仅允许预先授权的管理员在目标机手动触发，须满足应急验收条件并确认旧操作已经停止。断线不触发接管。重连后由 [Hub 核对报告并审批交还](../../../modules/delivery/emergency_application.py)，双方确认前暂停普通派发。

已有 [本机应急检查](../../../scripts/p4_emergency_local_check.py) 和 [Hub 交还检查](../../../scripts/p4_emergency_hub_check.py)。补验 65 个同时到期的探针分批领取、慢探测期间仍能收到停止请求、节点重启后补报原结果、交还确认丢失后按原记录续办。[OPS-01](05-operations.md) 从此处取得环境及服务来源、样本和处置结果，无需再推断线上版本。
