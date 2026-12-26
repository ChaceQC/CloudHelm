# 工程操作、Agent 与宿主资源

[返回总计划](README.md) · 前置 [AUTO-02](00-automation.md#auto-02) · 下一项 [LAY-01](03-layout.md) · 已完成（见[阶段 2 验证记录](../../acceptance/backend-refactor/phase-2.md)）

这一章把工程操作、资源预留、只读分析与调查 Agent 从 `Task` 下解放出来，并把物理宿主机、Runner、Remote Agent 和归档库的归属登记清楚，解决同机资源超卖和首次部署默认占满整机配额的问题。

## RUN-01 把工程操作从开发任务里拆出来

前置 [AUTO-02](00-automation.md#auto-02)。`Task` 管的是开发需求、工作项和完成报告；构建、发布验证、部署、备份各有自己的 `Operation`。分清谁真正控制操作、谁只是引用结果，才能在取消任务时不误伤独立操作。

**现在的问题**

原项目操作查询（`modules/operations/project_operations.py`，阶段 7 已迁入[operations.py](../../../modules/queries/operations.py)）目前靠 `_PREFIX_ORDER` 按 ID 前缀逐个试查各个表，不同操作的归属和停止规则也散落在各处。

**怎么改**

1. 顺着[项目操作查询](../../../modules/queries/operations.py)把所有工程操作逐类理清，标明所属模块、归属对象（比如候选构建归任务，发布验证归项目，部署归目标环境的绑定与计划）、授权动作、输入版本、结果来源和停止入口。来源 `task_id` 仅用于追溯时，取消任务不能停掉独立操作。
2. 各模块受理命令时，在同一个短事务里登记统一操作索引（稳定 `operation_id`、项目、类别、归属对象类型及 ID、命令 ID、请求摘要和领域记录引用），连同事件和 DBOS 入队一起提交。按项目和 `operation_id` 直接查索引，删掉按前缀逐个试查的代码。构建、工作区、部署和备份仍各自维护详细状态与证据，索引不另存第二套状态；接口返回 `202` 只代表已受理，最终结果按操作 ID 查询。
3. 同步更新[项目操作协议](../../../packages/contracts/queries/project_operations.py)、Hub 查询和 Desktop 操作详情。查询、启动、停止各自按归属对象（任务、项目或环境）核对当前权限。[任务关闭检查](../../../modules/collaboration/engineering_operations.py)在事务内查未结束的任务写操作：共享操作只解除本任务关联，结果不明的任务写操作继续阻止任务完成。

**怎么验证**

复用[任务规则校验](../../../tests/contracts/rules/task.py)的独立操作与共享操作取消规则，补充验证跨项目直接查操作被拒、相同请求只受理一次、同一 ID 换内容被拒。模拟执行成功后响应丢失，按原 ID 向对应模块查询并补记结果，确认没有跑第二遍。

## RUN-02 按工程操作整组预留资源

前置 RUN-01。

**现在的问题**

[资源预留表](../../../modules/execution/tables.py)把 `task_id` 设为非空外键，[预留命令](../../../modules/execution/commands.py)和[启动检查](../../../modules/execution/application.py)都要先锁 Task。为了申请资源，[发布验证](../../../modules/integration/product_checks.py)被迫用 `_resource_draft` 创建一个预算为 0 的内部草稿 Task，身份模块还要留一个按 `release-draft-%` 前缀跳过检查的授权后门 `_allow_bound_internal_resource_task`；已完成任务的人工预览又得靠原 `modules/execution/preview_admission.py` 跨四张表打补丁。

**怎么改**

1. 让资源预留直接挂到已登记的 `operation_id`，去掉必填的 `task_id`。分清业务操作、资源组和执行器核对用的预留 ID；长期存储由独立操作持有，同一块磁盘只算一次占用。同步修改 `ReserveResourcesRequest`、资源查询路由、[Worker 资源申请](../../../services/hub-worker/engineering_resources.py)和 Runner 上报。事件从操作取项目，任务页按关联查询。
2. 在 `reserve_in_uow` 里同时锁住操作归属对象（任务、项目或环境）和资源池，一次性检查 CPU、内存、进程数、磁盘、槽位和冲突项，只要有一项不够就整组拒绝，提交事务后再联系执行器。启动前按操作归属复核权限、输入版本、取消请求和期限（开发任务继续检查 `control_revision`）。
3. 删掉[发布验证](../../../modules/integration/product_checks.py)的 `_resource_draft`、`resource_task_id` 和[授权模块](../../../modules/identity/authorization.py)的 `_allow_bound_internal_resource_task`。同步调整自动发布、[验证执行](../../../modules/releases/validation.py)（原 `modules/delivery/release_validation.py`）和[独立 Runner 检查](../../../modules/execution/node_checks.py)，改用验证操作自己申请资源，来源任务只提供追溯依据。
4. 人工预览改由人工测试会话授权，绑定发起人、已验证候选和期限，删掉资源层对已完成任务的特判（`modules/execution/preview_admission.py`）。按 `DEV-05` 拆好的环境接入工程沙箱：开发环境、独立预览和验收实例各申请一组资源，借用开发环境的预览和[沙箱命令](../../../modules/agent_runtime/workspace_sandbox.py)沿用原组，结束时分别确认进程停止和磁盘回收。

**怎么验证**

复用[资源规则校验](../../../tests/contracts/rules/resources.py)的容量计算和释放用例，补充验证三件事：跑发布验证不会多出任何开发 Task；任务完成后开人工预览不启动新 Run；沙箱资源不足时整组回滚、没有残留预留。断开 Runner 后按原预留 ID 查询，在确认停止前继续保留占用。

## RUN-03 把部署分析和故障调查的 Agent 挂到业务对象

前置 RUN-02。

**现在的问题**

[部署分析](../../../modules/projects/deployment_analysis.py)用 `create_bound_task` 建内部 Task 并直接写 `work_items`，结束时靠原 `modules/collaboration/analysis_completion.py` 伪造验收证据结案；[故障调查](../../../modules/operations/investigation.py)直接复制原开发任务声明建调查任务并写 `work_items`。为了让这两条路径通过，[授权模块](../../../modules/identity/authorization.py)还留了 `_allow_bound_incident_investigation` 和按 `project-task-deploy-rework-%` 前缀绕过检查的 `_allow_bound_deployment_rework_task` 两个后门。

**怎么改**

1. 部署分析按 `analysis_id` 保存项目、源码版本、应用目录、所选环境和结果引用；故障调查按 `incident_id` 绑定故障、线上 Release 和诊断证据。两者各自保存预算金额、币种和授权命令（手动与自动调查共用同一份预算），删除对 Task 和 `work_items` 的依赖，顺手把 `DEV-01` 留下的最后两处 `work_items` 写入删干净。
2. 修改[会话表](../../../modules/agent_runtime/tables.py)、[会话登记](../../../modules/agent_runtime/registration.py)、运行输入和 Worker 恢复逻辑，把必填的 `task_id` 外键改成三选一的互斥归属：开发工作项、部署分析或故障调查。保留“每个会话同时最多一个活跃 Run”的约束，分析和调查会话只能调用各自的只读工具。
3. 每次模型请求、重试和工具执行前都复核权限、输入和剩余预算。[计费与核对](../../../modules/agent_runtime/billing.py)按请求追溯到实际归属对象，缺用量或单价时保留未知不自行估算。删掉 `_allow_bound_incident_investigation`，改按 [PRE-01](README.md#pre-01) 确定的项目分析权限（新增独立动作或沿用 `project.manage`）以及 `incident.respond` 授权。同步调整自动调查、收件箱和 Desktop 费用详情。
4. [采纳部署建议](../../../modules/projects/deployment_adoption.py)改查分析结果和源码版本，删掉原 `modules/collaboration/analysis_completion.py` 专用完成逻辑。需要改代码时另行授权创建开发 Task，故障修复继续从实际线上版本开始；由任务创建命令记录新任务授权，删掉按幂等键前缀判断权限的 `_allow_bound_deployment_rework_task`。

**怎么验证**

复用[部署分析检查](../../../tests/integration/delivery/deployment_analysis.py)，并按现行入口补齐故障调查验收场景。确认全仓 `collaboration` 之外不再有任何 `work_items` 写入；跑完部署分析和故障调查都不增加开发任务；权限被撤销后下一次调用立刻被拒；预算互不挪用；中断后沿用原 Run 恢复，费用按原请求核对，迟到回调只归档。

## RUN-04 登记物理宿主、执行器和归档库关系

前置 RUN-03。

**现在的问题**

[构建目标选择](../../../modules/delivery/target_build.py)目前靠猜选构建节点——拿安装 ID 哈希前缀或子串匹配，找不到就回退全局环境变量 `CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID`，实在不行只要同平台只登记了一个 Runner 就直接选它。多节点部署时很容易选错机器或读错归档目录。

重构后的基础设施层级关系如下：

```text
物理宿主 Host（physical_host_id，统一管理整机容量、存储与网络）
├── Runner（负责开发、构建与验收，向指定归档库写入）
├── Remote Agent / 目标安装（负责部署、观测与运维，只读指定归档库）
└── 归档库（独立 ID，明确允许写入的 Runner 和只读的 Remote Agent）
```

**怎么改**

1. 沿用[资源池登记](../../../modules/execution/registry.py)“一台物理宿主机对应一个池”的规则，用 `physical_host_id` 标识宿主，池下登记多个 Runner。为[目标安装](../../../modules/delivery/target_facts.py)登记所属宿主、安装 ID、Remote Agent 实例和版本，维护端按宿主身份和上报核对关联。
2. 给归档库分配独立 ID，登记所属宿主、写入方和只读方。按“项目 + 目标安装 + 平台”明确保存构建绑定。修改节点安装、Hub 登记和 `resolve_build_runner`，删掉按名称前缀、子串、环境变量或“唯一候选”猜节点的逻辑；缺绑定或存在歧义时，在发起构建前就明确报出缺了哪项配置。
3. 同步更新 Runner 构建记录、Release 清单、部署准备和 [Remote Agent 归档读取](../../../services/remote-agent/archives.py)。保留来源 Runner 供追溯，节点读归档前核对库读取权限、制品 ID 和内容摘要，只读访问交接目录并复制到自己目录后使用。Runner 和 Remote Agent 的凭据、进程、Docker、写目录和本地台账各自隔离。

**怎么验证**

复用[节点归档检查](../../../tests/integration/delivery/node_artifact_handoff.py)的只读复制和内容损坏场景，补充验证三件事：不同宿主机哪怕同名也被拒绝；随机命名的节点只要绑定正确就能选对；同平台有多个 Runner 且未绑定时不会随便挑一个。换机时先核对旧操作和归档位置再登记新绑定，不自动改读别的归档库。

## RUN-05 同宿主机统一核算构建和线上资源

前置 RUN-04。

**现在的问题**

- 两套账互不相通：[Runner 预留](../../../modules/execution/commands.py)锁 `resource_pools` 只算 Runner 占用，[目标容量检查](../../../modules/delivery/remote_capacity.py)按 `installation_id` 只算该安装的线上环境占用。同一物理机上两头各自通过，整机仍然超卖。
- 第一个环境直接吃光整机剩余容量：[创建计划弹窗](../../../apps/desktop/src/components/CreatePlanModal.tsx)默认不传资源配额，后端[部署准备](../../../modules/delivery/deployment_prepare.py)发现没有历史配置就直接 `resources = remaining`，把节点全部剩余 CPU、内存、磁盘全塞给第一个环境。一台 8 核 16 GiB 的节点哪怕只部署一个静态网站，第二个项目再部署就会直接报容量不足。而且 `CreatePlanModal.tsx` 和[缺项配置表单](../../../apps/desktop/src/components/MissingConfigForm.tsx)目前都没有资源配额输入框和余量展示。

**怎么改**

1. 让工程构建预留和[远端步骤许可](../../../modules/delivery/remote_permits.py)共用同一把宿主资源池锁。在短事务里按 `physical_host_id` 汇总这台机器上所有项目、Runner 和安装的占用，写下预留或部署占用后再提交。远端每个新步骤仍在线复核计划、现场和许可有效期，同一部署的后续步骤复核已有占用，避免重复累加。
2. 逐项核对配置上限和实测可分配量，同时遵守各安装的独立配额。未确认释放的 `reserved`、`active`、`releasing`、`orphaned`、运行中环境、保留磁盘和未知占用上限全部计入已占容量；上限无法确认时暂停新增分配；调整结果未确认时逐项取旧值和目标值的较大者，并存的两组容器分别计入。
3. 改造[部署准备](../../../modules/delivery/deployment_prepare.py)：采用环境明确指定的配额，首次部署可用项目默认配额，两者都没有就提示用户填写；删掉 `resources = remaining` 自动填满节点余量的逻辑。同步在[计划弹窗](../../../apps/desktop/src/components/CreatePlanModal.tsx)和[缺项配置表单](../../../apps/desktop/src/components/MissingConfigForm.tsx)补上配额输入与节点余量展示。
4. 保留 [Runner](../../../services/dev-runner/resource_development.py) 和 [Remote Agent](../../../services/remote-agent/resources.py) 在 cgroup、Docker 和独立存储上的检查，容器实际硬上限不超过已预留额度。队列空闲、租约过期或收到取消请求都不代表资源已经释放。

**怎么验证**

复用[通用发布与容量检查](../../../tests/e2e/universal_compose_release.py)的多环境容量场景，补充验证同机跨安装竞争：假设宿主可分配 8 GiB，线上已用 5 GiB，此时构建和另一安装的部署各申请 2 GiB，无论谁先到都只有一方能拿到资源；第一个静态站部署不会自动占满整机剩余容量。

断连恢复验证：断连后先暂停冲突操作，按原 ID 查询 [Runner 记录](../../../services/dev-runner/resource_recovery.py)和[远端台账](../../../services/remote-agent/ledger.py)，再核对真实进程、容器、挂载和环境版本。确认停稳后释放计算资源，磁盘实际回收或移入独立保留区后才扣减磁盘占用；仍有疑点就继续保留占用，不盲目重发操作。
