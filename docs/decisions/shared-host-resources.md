# 共享宿主资源管理方案

> 日期：2026-10-14（Asia/Shanghai）；按阶段 2（RUN-02/04/05）现行实现修准于 2026-12-26
> 协议版本：`decisions-r1`（Hub API `hub-api-r32`）
> 设计依据：[D03 §4.2～4.4](../design/03-workspace-build-resources.md#42-共享宿主资源池与计量)

本文明确同一物理宿主机上的资源池归属、按 `operation_id` 统一预留、Runner 与目标安装同机共享配额、节点与归档库绑定、调整保守计算以及分维释放与磁盘保留规则。Task 的完成条件、唯一报告、人工测试结论与取消传播见 [Task 完成与取消控制方案](task-control.md)。Task 取消、完成、Run 结束或 DBOS 队列槽释放，都不能当作物理资源已释放的依据。

## 1. 适用范围与现行架构原则

依据 [D03 §4.2～4.4](../design/03-workspace-build-resources.md#42-共享宿主资源池与计量) 和阶段 2 [工程操作、Agent 与宿主资源](../implementation/backend-refactor/02-execution.md) 的改造结果，资源管理遵循四项核心约束：

1. **按 `operation_id` 统一预留**：资源预留直接挂到已登记的 `operation_id`，不再要求必填 `task_id`。构建、发布验证、沙箱预览、环境部署与维护均按各自的操作申请资源，来源任务仅在需要追溯时关联，发布验证与人工预览不再借用内部草稿 Task。
2. **按 `physical_host_id` 共享同机配额**：一台物理机对应唯一的 `host_resource_pool_id`（绑定核实后的 `physical_host_id`）。同一宿主机上的多个开发 Runner 与多个 Remote Agent 目标安装共用同一套物理预算，在 Hub 短事务内使用同一把宿主资源池锁一起核算构建预留与线上部署占用（`deployed`）。
3. **明确绑定 Runner、目标安装与归档库**：物理宿主下分别登记 Runner 实例、目标安装和独立归档库（记录所属宿主、允许写入的 Runner 与只读访问的 Remote Agent）。构建按“项目 + 目标安装 + 平台”查找明确绑定，缺绑定或存在歧义时直接拒绝，不再按节点名称前缀、子串或全局环境变量猜节点。
4. **整组静态硬限，不自动吃满余量**：首次部署采用环境指定的资源配额或项目默认配额，两者均未配置时提示用户填写，不再自动占满节点全部剩余容量。运行中原位调额继续保持关闭，需变更配额时先停止释放后再以新 `reservation_id` 申请。保留磁盘占用 `K` 与未知占用上界 `U` 均在账本侧计量。

## 2. 宿主身份、资源向量与硬限

`host_resource_pool_id` 标识一台物理宿主机对应的唯一资源池，`physical_host_id` 经核实后在 Hub 登记；`executor_instance_id` 单独标识 Runner 实例，目标安装独立记录安装 ID、Remote Agent 实例与版本。注册表确保一份物理容量只归属一个池，禁止凭主机名、进程 PID 或 Docker daemon 名称重复登记第二份容量；无法确认宿主归属时拒绝注册与分配。

同一宿主机上的多个 Runner 与目标安装共享物理预算、未释放预留、保留磁盘、未知占用、互斥键和类别槽；增加 Runner 不会增加 DBOS worker、物理内存或重执行槽。默认每池最多 1 个重执行槽，普通预览与人工测试共用最多 1 个预览槽（设为 0 表示关闭该类入口）。

| 字段 | 单位与约束 |
| --- | --- |
| `memory_mib` | MiB 整数；申请量、初始预扣与整组硬限相等（4 GiB = 4096 MiB，不与十进制 GB 混算） |
| `cpu_millicores` | 毫核（1000m = 1 vCPU）；通过整组 quota/period 限制最大消耗，`cpu_period_us` 记录周期，不用 shares/weight 替代硬限 |
| `disk_bytes` | 实际存储分配字节数；包含下载、解包、镜像与共享层、缓存、工作文件、持久卷、日志及并存中间文件的峰值 |
| `pids` | 组级 PID/task 整数；申请量、初始预扣与硬限相等（Linux 下包含线程） |
| `heavy_slots`、`preview_slots` | 重执行槽与共享预览槽整数；由资源准入直接限制，不借 DBOS 队列槽推断 |
| `conflict_keys` | 最多 64 个排序去重的互斥键，独立判重不累加，覆盖工作区写权、环境实例、宿主机端口等互斥资源 |

所有向量字段均为 `0..2^53-1` 范围内的严格整数，拒绝布尔值、字符串与小数；默认值 0 在计算摘要前补齐。`request_vector` 表示申请需求，`accounted_vector` 表示账本预扣额，`hard_limits` 表示实际施加的执行硬限。首次申请与调整目标均须满足逐维 `hard_limits <= accounted_vector`；存在未决调整时，保守预扣额允许高于当前已确认硬限。

`resource_group_id` 与不可变 `resource_group_digest` 绑定完整资源组定义。硬限必须覆盖同时存活的全部服务、数据库、浏览器、构建器、容器及其子进程，以及全部写入路径和构建后端；仅限制单个容器或定时统计目录大小均无效。子组上限之和不得超过父组预扣，新建子进程必须留在同一资源组内。

## 3. Hub 原子整组预留与执行器确认

依据 [D03 §4.3](../design/03-workspace-build-resources.md#43-hub-原子预留与执行器确认)，申请与查询统一绑定 `reservation_id`、`operation_id`、资源池、执行器、`hub_incarnation`、`resource_generation`、资源组与互斥键。`ResourceRequest` 是应用层解析身份后的输入模型，`reservation_id` 由 Hub 分配，调用者、归属范围、租约、权限与控制版本号由外层命令层按操作归属对象（任务、项目或环境）校验。

1. 实时鉴权通过后，在调用者与作用域范围内先查持久幂等记录和规范摘要。同键同摘要直接返回原分配结果；摘要不同则拒绝。初始 `request_digest` 永久不变。
2. Hub 在短事务内同时锁住操作归属对象和所属 `physical_host_id` 的共享资源池，一并核对权限、有效期、操作资格、执行器能力、互斥键和整组容量。同池所有 Runner 的 `reserved`、`active`、`releasing`、`orphaned` 未释放预留，以及该宿主机上所有目标安装的线上环境占用（`deployed`），全部计入已用总量 `A`；同时遵守单安装配额上限，任一项不足即整组拒绝。
3. 在同一事务内写入预留或部署占用记录、领域事件、WorkflowBinding 及同库 DBOS 入队；网络调用、等待和进程或容器启动全部放在事务提交之后。
4. 执行器使用宿主机本地共享账本和文件锁，按原身份、摘要、`hub_incarnation`、`resource_generation` 与执行器 ID 去重，持久化接受或拒绝记录。Hub 事务与本地事务各自原子，不假定跨机原子性。
5. 接受后、真正启动前再次核对当前授权、有效期、操作状态、维护状态、物理余量、冲突键和整组硬限，持久化进程绑定和已确认修订号。若启动前被拦截，在同一启动锁内写入 `closed_unstarted` 并作废所有晚到或重复请求；无法确认时保持 `unknown`。
6. 响应丢失、拒绝或超时先按原 `operation_id` 和 `reservation_id` 查询，不新建第二份分配。HTTP `202 Accepted` 仅表示请求已收到，未看到进程、租约过期或任务终结都不能证明不会晚到启动；释放必须按第 5 节的分维证据执行。

容量计算公式如下（账本记录每笔字节和未知占用的唯一归属，已在实测基线排除的池外开销不再重复计入 `U`）：

```text
A[d] = sum(全部未释放 Runner 预留的 accounted_vector[d]) + deployed[d] + K[d]
C[d] = min(configured_budget[d], measured_allocatable_capacity[d])
A[d] + U[d] + 新整组预扣[d] <= C[d]
```

“实测可分配总量”不能直接取已扣除池内预留的瞬时可用值，避免重复扣减。未归属占用必须有可信上界才计入 `U`，无法给出上界（或发现未登记容器占用）时暂停该池的新分配。出现硬限覆盖不全、实际超额或容量收缩时，立即收紧分配并核对清理，不调高预算掩盖偏差。

## 4. 独立调整身份、修订与保守计算

本模型保留 [D03 §4.3.1](../design/03-workspace-build-resources.md#431-调整身份修订与生效顺序) 的完整语义，字段对应如下：

| 模型字段 | D03 对应概念与含义 |
| --- | --- |
| `ResourceAdjustment.resource_adjustment_id` | `adjustment_id`，独立调整 ID，查询与重投沿用原值 |
| `ResourceAdjustment.request_digest` | `adjustment_digest`，本次调整的规范摘要，不覆盖创建摘要 |
| `ResourceAllocation.creation_request_digest` | 初始不可变 `request_digest`，对应原 `ResourceRequest.request_digest` |
| `allocation_revision`、`expected_allocation_revision` | `reservation_revision`、`expected_reservation_revision`，首次确认分配为 0 |
| `target.accounted_vector`、`target.hard_limits` | 完整的目标预扣向量与目标硬限；内存与 PID 目标预扣等于拟施加硬限 |

摘要采用 [身份认证、操作权限与迁移归属方案](identity-and-permissions.md) 的 UTF-8/JCS 规范，覆盖调用者、作用域、命令类型、原分配与执行器身份、预期修订号和完整目标；创建摘要另覆盖资源组、目标池、需求、预扣、硬限、CPU 周期及互斥键。

由于目前尚未开放运行中原位安全调额，**改动现有预扣或硬限的原位请求直接拒绝**（错误码 `in_place_resource_adjustment_unsupported_stop_then_reallocate`）。如需变更配额，须先停止旧分配并按第 5 节核对（保留残留磁盘占用），再以新的 `reservation_id` 重新申请。

`PendingAdjustmentAccounting` 预先明确未决调整期间的保守计算规则，供纯逻辑校验和后续版本复用：

```text
B_hold[d] = max(B_old[d], B_target[d])
本次需新预留的增量[d] = B_hold[d] - B_old[d]
```

扩额须先在 Hub 短事务内预扣增量，再由执行器落实上限提升，不能用一维缩额抵扣另一维扩额；缩额须先拿到覆盖整组、全部子进程和后续入口的生效证据后再减账。发生部分生效、响应丢失或两端修订不一致时，保持 `pending` 或 `unknown`，逐维按 `B_hold` 保守计算占用并维持原已确认修订号。

## 5. 分维释放与连续磁盘保留

依据 [D03 §4.4.1](../design/03-workspace-build-resources.md#441-分维释放与磁盘保留)，释放操作绑定完整 `AllocationIdentity` 与已确认修订号。`closure_evidence_ref` 必须指向同一启动锁和账本下的完整进程组停止或 `closed_unstarted` 记录，证实所有子进程和晚到启动路径已关闭；停止状态未知或缺少证据时，保留全量占用。

确认进程组停止后，可归还 CPU、内存、PID 和运行槽；互斥键还须确认对应写入者或服务已终止，且保留对象不再占用该互斥资源后才可解除。历史硬限留在不可变记录中，停止后的有效执行硬限归零。

磁盘配额独立按存储后端实际分配字节与引用关系核算。进程已停止且无法再写入后，未实际消费的预留部分可归还；若仍有镜像、缓存或中间文件占用磁盘，账本必须继续计入剩余字节。发起 GC、删除接口返回 `202`、容器退出或卷名移除都不能减少占用，需核对打开的文件描述符、共享层和实际回收结果。

需要关闭原分配但磁盘字节仍需留存时，将全部剩余字节一次性转为账本保留记录 `K`（由 `retained_object_id` 指向不可变的字节归属清单）。`DiskRetentionTransfer` 记录 `transfer_id`、规范摘要、来源分配与修订、保留对象、池 ID、字节数、保留上限、UTC 观测时间与转记证据；同 ID 异摘要拒绝，同 ID 重投查询原记录。

Hub 与执行器各自在共享池账本事务内原子建立 `K` 并同步扣减原分配，确保不存在“先释放再补记”的空窗，也不在同一端重复计算。保留上限仅核算既有占用，不授予新的写入权；共享物理层只计一次，多个逻辑引用不重复记账。保留字节只有在物理回收完成并确认无剩余引用后才扣减，不因保留期限到期自动释放。

## 6. 数据模型与校验入口

- 共享资源契约与纯逻辑校验：[resources.py](../../packages/contracts/execution/resources.py)（提供 `ResourceVector`、`HostResourcePool`、`ResourceRequest`、`ResourceAllocation`、`ResourceAdjustment`、`PendingAdjustmentAccounting`、`DiskRetentionTransfer`、`ResourceReleaseEvidence` 及 `verified_host_capacity`、`validate_admission`、`validate_new_adjustment`、`project_release`）
- 规则校验：[resources.py（规则测试）](../../tests/contracts/rules/resources.py)
- 集成测试：[host_capacity.py](../../tests/integration/execution/host_capacity.py)、[runner_binding.py](../../tests/integration/execution/runner_binding.py)、[resource_access.py](../../tests/integration/execution/resource_access.py)、[runner_ledger.py](../../tests/integration/execution/runner_ledger.py)

运行契约规则校验：

```bash
uv run --frozen python -B -m tests.contracts.rules
```

实际验证记录见 [阶段 2 验证记录](../acceptance/backend-refactor/phase-2.md)、[支持矩阵](../acceptance/support-matrix.md) 与 [项目进度](../../PROJECT_PROGRESS.md)。
