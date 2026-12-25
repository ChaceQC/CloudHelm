# 工程操作、Agent 与宿主资源

[返回总计划](README.md)

以下五项均待实施。源码链接指向重构前的入口。每项同步修改初装表、协议和调用方，用同版组件从空库验证。要退回旧版，先停止派发并核对在途操作，再整组恢复旧版组件及其隔离保存的运行数据。新旧版本不共用数据库、执行器记录或工作目录。

## RUN-01 区分工程操作和开发任务

前置为 [AUTO-02](00-automation.md#auto-02)。Task 管开发目标、工作项和完成报告。一次构建、一次发布验证或一次部署各有自己的 Operation。判断谁能停止操作时，要分清谁负责执行、谁只引用结果。

1. 从 [项目操作查询](../../../modules/operations/project_operations.py) 的列表和详情逐类查回创建命令。给每类操作列出所属模块、控制对象、授权动作、输入版本、结果来源和停止入口。例如候选构建由开发任务控制，发布验证由项目控制，部署由目标环境的绑定和计划控制。来源任务 ID 只用于追溯时，取消该任务不得中断独立操作。
2. 在各模块受理命令的短事务内登记稳定的 `operation_id`、项目、类别、控制对象类型及 ID、命令 ID、请求摘要和领域记录引用，与事件和需要的 DBOS 入队一起提交。用这份索引按项目和 ID 查详情，删除 `_probe_order` 的前缀猜测。保留构建记录、工作区操作、部署步骤和备份结果各自的状态与证据，索引不维护第二套执行状态。受理后返回的 `202` 只用于告知请求已登记，调用方按操作 ID 查询最终结果。
3. 同步[项目操作协议](../../../packages/contracts/p1/project_operations.py)、Hub 查询和 Desktop 详情。查询、启动、停止各按控制对象检查当前权限。[任务完成和取消检查](../../../modules/collaboration/engineering_operations.py)在同一事务内读取未结束的任务写操作。共享操作只解除本任务的订阅，结果不明的任务写操作继续阻止完成。

**验收与恢复**　已有[任务决策检查](../../../scripts/p0/check_decision_task.py)覆盖独立操作和共享操作的取消规则。补测跨项目直查被拒、相同请求只受理一次、同一 ID 换内容被拒。模拟执行成功后响应丢失，按原 ID 向所属模块查询并补记结果，确认没有第二次执行。

## RUN-02 按操作整组预留资源

前置为 RUN-01。当前[资源表](../../../modules/execution/tables.py)要求每条预留关联任务，[预留命令](../../../modules/execution/commands.py)和[启动检查](../../../modules/execution/application.py)都先锁 Task，导致发布验证还要新建草稿任务。

1. 让预留引用已登记的操作，去掉必填的 `task_id`。区分业务操作、资源组和预留 ID，保留执行器核对用的稳定标识。长期存储由独立操作持有，同一块磁盘只计一次。修改 `ReserveResourcesRequest`、查询路由、[Worker 资源申请](../../../services/hub-worker/engineering_resources.py)和 Runner 上报。事件从操作取项目，任务页按关联查询。
2. 在 `reserve_in_uow` 内锁定控制对象和资源池，一次检查 CPU、内存、进程数、磁盘、槽位和冲突项，任何一项不足都不写入整组预留。提交后才联系执行器。启动前按操作归属复核权限、输入版本、取消请求和期限，开发任务仍检查 `control_revision`。
3. 删除[发布验证](../../../modules/integration/product_checks.py)的 `_resource_draft`、`resource_task_id` 和授权例外 `_allow_bound_internal_resource_task`。同步修改自动发布、[验证执行](../../../modules/delivery/release_validation.py)和[独立 Runner 验收](../../../modules/execution/node_checks.py)。以验证操作申请资源，继续核对合并记录、构建及所需报告，来源任务只提供依据。
4. 由人工测试会话授权预览，绑定发起人、已验证的候选和期限，删除[资源层对已完成任务的特判](../../../modules/execution/preview_admission.py)。按 DEV-05 划分的环境接入工程沙箱。新建开发环境、独立预览或验收实例时各申请一组资源，借用开发环境的预览和[沙箱命令](../../../modules/agent_runtime/workspace_sandbox.py)沿用原组。执行命令前核对工作区写入权和环境版本，结束时分开核对进程停止和磁盘回收。

**验收与恢复**　已有[资源检查](../../../scripts/p0/check_decision_resources.py)覆盖容量计算和释放。补测发布验证不增加 Task、完成后人工预览不启动新 Run、沙箱资源不足时无残留预留。断开 Runner 后按原预留 ID 查询，未确认停止前保留占用。

## RUN-03 将分析和调查的 Agent 绑定到业务对象

前置为 RUN-02。[部署分析](../../../modules/projects/deployment_analysis.py)用 `create_bound_task` 创建任务和工作项，[故障调查](../../../modules/operations/investigation.py)复制原开发任务声明再建调查任务。两处都要去掉这条路径。

1. 部署分析按 `analysis_id` 保存项目、源码版本、应用目录、所选环境和结果引用。调查按 `incident_id` 绑定故障、线上 Release 和诊断证据。两者各自保存预算金额、币种和授权命令，手动与自动调查共用同一份预算。删除相关表对任务和工作项的依赖。
2. 修改[会话表](../../../modules/agent_runtime/tables.py)、[会话登记](../../../modules/agent_runtime/registration.py)、运行输入和 Worker 恢复逻辑。将必填的任务外键改为三种互斥的归属关系，分别指向开发工作项、部署分析或故障调查。保留每个会话同时最多一个活跃 Run 的约束。分析和调查只能调用各自的只读工具。
3. 在模型请求、重试和工具执行前复核权限、输入和剩余预算。[计费与核对](../../../modules/agent_runtime/billing.py)按请求记录追到所属对象，缺少用量或价格时保留未知金额。从[授权模块](../../../modules/identity/authorization.py)移除 `_allow_bound_incident_investigation`，按项目分析权限或 `incident.respond` 授权。同步自动调查、收件箱和 Desktop 费用详情。
4. [采纳部署建议](../../../modules/projects/deployment_adoption.py)改查分析结果和源码版本，删除分析专用的任务完成逻辑。需要改代码时另行授权创建 Task，故障修复仍从实际线上版本开始。由任务命令记录新任务的授权，删除按幂等键前缀判断权限的 `_allow_bound_deployment_rework_task`。

**验收与恢复**　复用[部署分析检查](../../../scripts/p1/check_deployment_analysis.py)的输入思路。[自动调查脚本](../../../scripts/p6_autopilot_operations_check.py)依赖已删除的参考项目模块，按 [CUT-01](06-integration.md#cut-01) 另备验收场景。核对 DEV-01 留下的两个写入点已删除，两个流程均不增加开发任务，撤权后下一次调用被拒，预算互不挪用。中断后恢复原 Run，按原请求核对费用，迟到结果只归档。

## RUN-04 登记宿主、执行器和归档库的关联

前置为 RUN-03。[构建目标选择](../../../modules/delivery/target_build.py)目前从安装 ID 派生前缀、查找子串，还可能选中唯一登记的 Runner。重构后应能从项目目标直接查出允许构建的 Runner 和允许读取的归档库。

1. 沿用[资源池登记](../../../modules/execution/registry.py)中一台物理宿主对应一个池的约束。以 `physical_host_id` 标识 Host，池下登记多个 Runner。为[目标安装](../../../modules/delivery/target_facts.py)登记所属 Host、安装 ID、Remote Agent 实例和版本标识。维护端根据宿主身份和执行器上报核对关联。
2. 为归档库分配独立 ID，登记所属宿主、写入方和只读方。按项目、目标安装和平台保存构建绑定。修改节点安装、Hub 登记和 `resolve_build_runner`，取消按名称、全局配置或唯一候选推断。缺少绑定或存在歧义时，在创建构建前指出缺哪项配置。
3. 同步 Runner 构建记录、Release 清单、部署准备和 [Remote Agent 归档读取](../../../services/remote-agent/archives.py)。保留来源 Runner 供追溯，按库的读取权限、制品 ID 和内容摘要检查节点归档。Remote Agent 只读交接目录，复制到自己的存储后使用。双方凭据、进程、Docker、写目录和本地操作记录分别管理。

**验收与恢复**　已有[节点归档检查](../../../scripts/p4_node_artifact_check.py)覆盖只读复制和内容损坏。补测同名不同机被拒、随机名称按绑定选对、多 Runner 不误选。换机后先核对旧操作和归档位置，再登记新绑定，禁止自动改读其他库。

## RUN-05 统一核对同机构建和线上资源

前置为 RUN-04。当前 `_reserve_group` 按池检查 Runner，[目标容量检查](../../../modules/delivery/remote_capacity.py)按安装 ID 汇总环境。两条路径各自通过时，整机仍可能超额。

1. 让构建预留和[远端步骤许可](../../../modules/delivery/remote_permits.py)使用同一宿主资源池锁。短事务内按 Host 汇总全部项目、Runner 和安装的占用，写入预留或部署占用后提交。每个远端新步骤仍在线核对计划、实际环境和许可期限。同一部署后续步骤复核已有占用，避免重复累计。
2. 逐项核对配置预算和实测可分配量，同时执行各安装的额度限制。计入 `reserved`、`active`、`releasing`、`orphaned`、运行环境、保留磁盘和未知占用上限。上限无法确认时暂停新增分配。调整未确认时逐项取旧值和目标值的较大者，实际并存的两组资源分别计入。
3. 在[准备部署](../../../modules/delivery/deployment_prepare.py)时使用环境明确指定的配额，首次部署可采用项目默认值。若两者都没有，提示补充配额。同步[计划表单](../../../apps/desktop/src/components/CreatePlanModal.tsx)与[补充配置入口](../../../apps/desktop/src/components/MissingConfigForm.tsx)，展示本次申请和节点余量。删除用全部余量自动填充单个环境的逻辑。
4. 保留 [Runner](../../../services/dev-runner/resource_development.py) 和 [Remote Agent](../../../services/remote-agent/resources.py) 对 cgroup、Docker 和独立存储的检查，实际硬上限不得超过预留。队列空闲、租约过期或取消请求都不能证明资源已释放。

**验收与恢复**　已有[多环境容量场景](../../../scripts/p1/check_phase3_universal.py)覆盖同一安装内的竞争。补测同机跨安装竞争。假设宿主可分配 8 GiB，线上环境已用 5 GiB，构建和另一安装的部署各申请 2 GiB。无论哪条请求先到，都只有一方能取得资源。

断联后先暂停冲突操作，按原 ID 查询 [Runner 记录](../../../services/dev-runner/resource_recovery.py)和[远端记录](../../../services/remote-agent/ledger.py)，再核对实际进程、容器、挂载和环境版本。确认停止后释放计算资源，磁盘实际回收或转入单独管理的保留区后才扣减原占用。仍有疑点就保留占用，不重发操作或改写 DBOS 表。
