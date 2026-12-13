# P0.3 共享宿主资源管理与 Task 控制方案入口

> 日期：2026-10-14（Asia/Shanghai）
> 工作包：P0.3-02a
> 修订：方案 `p0-resources-r1`；数据模型版本 `p0-decisions-r1`
> 设计依据：D03 v4.7.1 §4.2～4.4.2；身份与摘要沿用 D02 v4.7.0 §1.4
> 说明：本文确定共享宿主资源计量、预留、调整与释放规则，持久化账本与执行器实现归属后续 P1 工作包。

本文覆盖资源管理；Task 的完成条件、唯一报告、人工测试结论、取消传播与晚到事实归档见 [Task 控制方案](task-control.md)（依据 D01 §2.1～2.2 与 D02 §7/§11）。Task 取消、完成、Run 结束或 DBOS 队列槽释放，都不能当作物理资源已释放的依据。

## 1. 已有记录与适用范围

[D03 §4.2～4.4](../../design/03-workspace-build-resources.md#42-共享宿主资源池与计量) 是资源计量、申请审批、调整和释放的规则依据。[Compose/Remote 集成验证](../../acceptance/p0/compose-remote.md) 仅包含 WSL 隔离实验的进程与回执观测，尚未覆盖多 Runner 共享账本、整组硬配额与真实磁盘回收。

[实际拓扑记录](topology.md) 保留了 r1 阶段对 WSL 和 s2413 的观测；用户随后决定由 s2413 同机承担 Hub、开发 Runner 与当前交付验证，对应的实测快照和规划分别维护在 [s2413 快照](../../acceptance/p0/topology-s2413-r2.md) 与 [s2413 同机规划方案](s2413-development-envelope.md)。宿主机瞬时空闲内存、磁盘余量或 Docker 版本不能充当已分配配额；文中的 4 GiB、7 GiB 为校验样例，D03 的 4 核 8 GiB（开发共享 4 GiB / 3000m）为设计初值，实际容量须在部署后测量确认。

首版采用单一共享池账本、整组静态硬配额，**运行中原位调整资源一律拒绝**（须停止释放后再重新申请）。保留磁盘占用 `K` 与未知占用上界 `U` 均在账本侧计量，本修订不开放容量侧扣减转记（`D = 0`）。

## 2. 宿主身份、资源向量与硬限

`host_resource_pool_id` 标识一台物理宿主机对应的唯一资源池，`physical_host_id` 由基础设施负责人核实后在 Hub 登记；`executor_instance_id` 单独标识 Runner 实例（对应 D02 的 `executor_id`）。注册表必须确保一份物理容量只归属一个池，严禁凭主机名、Runner PID、Docker daemon 或 WSL 发行版名重复记出第二份容量；无法确认宿主归属时拒绝注册与分配。

同一宿主机上的多个 Runner 共享预算、未释放预留、保留磁盘、未知占用、互斥键和类别槽；增加 Runner 不会增加 DBOS worker、物理内存或重执行槽。首版每池最多 1 个重执行槽，普通预览与人工测试共用最多 1 个预览槽（设为 0 表示关闭该类入口）；提高并发须经后续实测与评审。

| 字段 | 单位与首版约束 |
| --- | --- |
| `memory_mib` | MiB 整数；申请量、初始预扣与整组硬限相等（4 GiB = 4096 MiB，不与十进制 GB 混算） |
| `cpu_millicores` | 毫核（1000m = 1 vCPU）；通过整组 quota/period 限制最大消耗，`cpu_period_us` 记录周期，不用 shares/weight 替代硬限 |
| `disk_bytes` | 实际存储分配字节数；包含下载、解包、镜像与共享层、缓存、工作文件、持久卷、日志及并存中间文件的峰值 |
| `pids` | 组级 PID/task 整数；申请量、初始预扣与硬限相等（Linux 下包含线程，具体口径由执行器验证绑定） |
| `heavy_slots`、`preview_slots` | 重执行槽与共享预览槽整数；由资源准入直接限制，不借 DBOS 队列槽推断 |
| `conflict_keys` | 最多 64 个排序去重的互斥键，独立判重不累加，覆盖工作区写权、环境实例、宿主机端口等互斥资源 |

所有向量字段均为 `0..2^53-1` 范围内的严格整数，拒绝布尔值、字符串与小数；默认值 0 在计算摘要前显式补齐。`request_vector` 表示申请需求，`accounted_vector` 表示账本预扣额，`hard_limits` 表示实际施加的执行硬限。首次申请与调整目标均须满足逐维 `hard_limits <= accounted_vector`；存在未决调整时，保守预扣额允许高于当前已确认硬限。

`resource_group_id` 与不可变 `resource_group_digest` 绑定完整资源组定义。硬限必须覆盖同时存活的全部服务、数据库、浏览器、构建器、容器及其子进程，以及全部写入路径和构建后端；仅限制单个容器或定时统计目录大小均无效。子组上限之和不得超过父组预扣，新建子进程必须留在同一资源组内。

## 3. Hub 原子整组分配与执行器职责

依据 [D03 §4.3](../../design/03-workspace-build-resources.md#43-hub-原子准入与执行器确认)，申请与查询统一绑定 `reservation_id`、`operation_id`、资源池、执行器、`hub_incarnation`、`resource_generation`、资源组与互斥键。`ResourceRequest` 是应用层解析身份后的输入模型，`reservation_id` 由 Hub 分配，调用者、归属范围、租约、权限与控制版本号由外层命令层校验，不从向量合法反推授权。

1. 实时鉴权通过后，在调用者/作用域范围内先查持久幂等记录和规范摘要。同键同摘要直接返回原分配结果；异摘要拒绝，不以版本冲突掩盖幂等重投。初始 `request_digest` 永久不变。
2. Hub 在短事务内锁定共享池账本（或做条件版本检查），一并核对权限、有效期、Task 推进资格、执行器能力、互斥键和整组容量。同池所有 Runner 的 `reserved`、`active`、`releasing`、`orphaned` 未释放维度全部计入已用总量 `A`；整组容量不足则整体拒绝，子步骤共享父组额度，不重复占用重执行槽。
3. 在同一事务内写入预留记录、领域事件、Outbox、WorkflowBinding 及同库 DBOS 入队；网络调用、等待和进程/容器启动全部放在事务提交之后。
4. 执行器使用宿主机本地共享账本和文件锁，按原身份、摘要、`hub_incarnation`、`resource_generation` 与执行器 ID 去重，持久化接受或拒绝记录。Hub 事务与本地事务各自原子，不假定跨机原子性。
5. 接受后、真正启动前再次核对当前授权、有效期、推进资格、维护状态、物理余量、冲突键和整组硬限，持久化 `ProcessBinding` 和已确认修订号。若启动前被拦截，在同一启动锁内写入 `closed_unstarted` 并封闭所有晚到或重复请求；无法封闭则保持 `unknown`。
6. 回执丢失、拒绝或超时先按原操作 ID 查询，不新建第二份分配。`accepted` 仅说明请求已收到，没看到进程、租约过期或任务终结都不能证明不会晚到启动；释放必须按第 5 节的分维证据执行。

容量计算公式如下（账本记录每笔字节和未知占用的唯一归属，已在实测基线排除的池外开销不再重复计入 `U`）：

```text
A[d] = sum(全部未释放分配的 accounted_vector[d]) + K[d]
C[d] = min(配置预算[d], 排除系统/平台必要保留和池外占用后的实测总量[d])
A[d] + U[d] + 新整组占账[d] <= C[d]
```

注意“实测总量”不能直接拿已扣除池内预留的瞬时可用值，避免重复扣减。未归属占用必须有可信上界才计入 `U`，无法给出上界时关闭该池的新分配。出现硬限覆盖不全、实际超额或容量收缩时，立即收紧准入并安全收尾，不调高预算掩盖偏差。`validate_admission` 仅做快照级纯校验，唯一宿主登记、事务锁和真实性核查由 P1 服务端实现。

## 4. 独立调整身份、修订与未知结果

本模型保留 [D03 §4.3.1](../../design/03-workspace-build-resources.md#431-调整身份修订与生效顺序) 的全部语义，字段对应如下：

| 本模型字段 | D03 对应概念与含义 |
| --- | --- |
| `ResourceAdjustment.resource_adjustment_id` | `adjustment_id`，独立调整 ID，查询与重投沿用原值 |
| `ResourceAdjustment.request_digest` | `adjustment_digest`，本次调整的规范摘要，不覆盖创建摘要 |
| `ResourceAllocation.creation_request_digest` | 初始不可变 `request_digest`，对应原 `ResourceRequest.request_digest` |
| `allocation_revision`、`expected_allocation_revision` | `reservation_revision`、`expected_reservation_revision`，首次确认分配为 0 |
| `target.accounted_vector`、`target.hard_limits` | 完整的目标预扣向量与目标硬限；内存与 PID 目标预扣等于拟施加硬限 |

摘要采用 [身份认证与权限方案](identity-permissions-migrations.md) 的 UTF-8/JCS 规范，覆盖调用者/作用域、命令类型、原分配与执行器身份、预期修订号和完整目标；创建摘要另覆盖资源组、目标池、需求/预扣/硬限、CPU 周期及互斥键。密钥仅保存版本引用。

两端在实时鉴权后先查原调整 ID，再校验新请求的预期修订号：同 ID 同摘要返回既有结果或核对进度；异摘要拒绝；新 ID 携带旧修订号返回冲突；同一分配已有 `pending`/`unknown` 调整时拒绝并发发起新调整；目标无变化则登记可重投的无变化结果，不递增修订号。`validate_new_adjustment` 仅在完成持久去重后校验新请求。

由于首版尚未验证任何维度的运行中安全调额，**所有改动现有预扣或硬限的原位请求直接拒绝**，不先修改 Hub 账面数字，也不假装成功。如需变更配额，须先停止旧分配并按第 5 节核对（保留残留磁盘占用），再以新的 `reservation_id` 重新申请。禁止通过调整替换原有 operation、资源池、执行器、incarnation、generation、资源组或冲突键，也不能另起新分配绕过未决调整。

虽然首版关闭在线调额，但 `PendingAdjustmentAccounting` 已预先明确未决期间的保守扣减规则，供纯逻辑校验和后续版本实现复用：

```text
B_hold[d] = max(B_old[d], B_target[d])
本次需新准入的增量[d] = B_hold[d] - B_old[d]
```

扩额须先在 Hub 短事务内预扣增量，再由执行器落实上限提升，不能用一维缩额抵扣另一维扩额；缩额须先拿到覆盖整组、全部子进程和后续入口的生效证据后再减账，临时用量偏低不代表硬限已生效。磁盘目标不得低于当前实际已用字节与后续并存峰值，且进程未确认停止前不得缩减磁盘额度。

发生部分生效、回执丢失或两端修订不一致时，保持 `pending`/`unknown`、逐维按 `B_hold` 保守占账并维持原已确认修订号。新申请的容量快照必须包含所有未决调整，不能只按扩额前的旧值计算。只有全部目标确认生效后才推进至 `expected_allocation_revision + 1`，重复回执不重复减账。结果未知时只查询原调整记录：只有证实从未生效且晚到路径已封闭，或证实已安全回退到旧上限并封闭调整，才恢复旧预扣额；否则维持保守占用，只允许核对或安全停止。

## 5. 分维释放与连续磁盘保留

依据 [D03 §4.4.1](../../design/03-workspace-build-resources.md#441-分维释放与磁盘保留)，释放操作绑定完整 `AllocationIdentity` 与已确认修订号。`closure_evidence_ref` 必须指向同一启动锁和账本下的完整进程组停止或 `closed_unstarted` 记录，证实所有子进程和晚到启动路径已封闭；停止状态未知或缺少证据时，保留全量占用。

确认进程组闭合后，可归还 CPU、内存、PID 和运行槽；互斥键还须确认对应写入者或服务已终止，且保留对象不再占用该互斥资源后才可解除。历史硬限留在不可变记录中，闭合后的有效执行硬限归零。

磁盘配额独立按存储后端实际分配字节与引用关系核算。进程已停止且无法再写入后，未实际消费的预留部分可归还；若仍有 7 GiB 镜像、缓存或中间文件，账本必须继续计 7 GiB。发起 GC、删除 API 返回 `accepted`、容器退出或卷名移除都不能减少占用，需核对打开的文件描述符、共享层和延迟回收状态。如果实际占用超出原预扣额，须先做偏差核对并限制新准入，不能直接按正常释放处理。

需要关闭原分配但磁盘字节仍需留存时，本修订只允许将全部剩余字节一次性转为账本保留记录 `K`（由 `retained_object_id` 指向不可变的字节归属清单）。`DiskRetentionTransfer` 记录 `transfer_id`、规范摘要、来源分配与修订、保留对象、池 ID、字节数、保留上限、UTC 观测时间与转记证据；同 ID 异摘要拒绝，同 ID 重投查询原记录。

Hub 与执行器各自在共享池账本事务内原子建立 `K` 并同步扣减原分配，确保不存在“先释放再补记”的空窗，也不在同一端重复计算。跨端回执丢失时，Hub 保持原占用并查询原 `transfer_id`，核对前不提前释放。首版不支持部分转记或容量侧模式。保留上限仅核算既有占用，不授予新的写入权（后续新增、复制或写时复制须重新申请配额）；共享物理层只计一次，多个逻辑引用不重复记账。

`project_release` 仅根据已核实事实推算剩余分配、有效硬限与转记字节，不执行停止、删文件或写库。存在未决调整时须先保留完整占账，停止后再按原调整 ID 核对闭合，不能用停止状态抹掉未决调整。`validate_admission` 会继续计入保留记录并拦截同一来源的重复计量。保留字节只有在物理回收完成并确认无剩余引用后才减账，不因保留期限到期自动释放。

## 6. 数据模型、验证脚本与待落地项

数据模型与校验实现位于 [resource_contracts.py](../../../packages/contracts/p0/resource_contracts.py)，复用 `decision_common.py` 的不可变 `Contract` 基类与公共标识类型，由 `P0ResourceContracts` 聚合导出 Schema。所有嵌套向量和记录均不可变且有长度上限，不包含持久化存储、权限管理或真实执行逻辑。

校验脚本 [check_decision_resources.py](../../../scripts/p0/check_decision_resources.py) 的 `run_checks() -> dict[str, bool]` 使用合成样例测试 4 GiB 正常分配、5 GiB 硬限拦截、实测总量封顶、多 Runner 四种未释放状态汇总、未知上界拒绝、未决调整逐维取大、首版原位调整拒绝，以及停止后 7 GiB 磁盘留账/转记继续限制新分配。运行命令：

```powershell
wsl.exe -d Ubuntu-24.04 --cd /mnt/e/Project/CloudHelm -- /home/cloudhelm/.local/bin/uv run --locked --offline python scripts/p0/check_decision_resources.py
```

实际执行记录见 [PROJECT_PROGRESS.md](../../../PROJECT_PROGRESS.md)。以下能力留待后续阶段按分工实现和实测：

| 待落地项 | 责任角色 | 阻塞入口与复核阶段 |
| --- | --- | --- |
| 宿主唯一映射、Hub/Runner 角色登记、容量基线与系统保留核算 | 基础设施、资源负责人；项目负责人确认角色 | 未核验前关闭池注册与分配；P1.3 前结合拓扑与注册事实复核，同机与独立 Runner 分列 |
| 整组 CPU quota、内存/PID、全量磁盘写入路径、目录配额与后端实测 | 执行器、构建、存储负责人 | 任一维度无法施加硬限则整组拒绝；P1.3 实测 4 GiB/5 GiB、共享 Runner 与 7 GiB 残留 |
| Hub 事务、本地共享账本与启动锁、持久去重、晚到封闭、未知上界与转记一致性 | 资源、执行器、数据库负责人 | P1.3 验证核心链路，P4 补齐重启、账本损坏、接管与 generation 恢复测试 |
| 运行中安全资源调整 | 执行器、资源负责人 | 本修订保持关闭，待实测对应维度安全调额并评审后再开放 |
| 宿主机目录、Hub→Runner/目标网络、DNS/TLS 与独立目标隔离 | 基础设施、安全、交付负责人 | 远端分配、部署与预览按各自前置要求开放 |
| Task 完成/取消资格与共享 Operation 归属联动 | Task、权限与执行器负责人 | 按 [Task 控制方案](task-control.md) 接入启动、调整与核对；未知写阻塞完成，取消后资源按物理事实释放 |
