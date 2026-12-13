# P0.3-03a 许可时间协议与 PlanStep 方案

> 日期：2026-10-14（Asia/Shanghai）
> 工作包：P0.3-03a
> 修订：数据模型版本 `p0-decisions-r1`（独立于软件版本及历史 `p0-draft-r1`、`cloudhelm.p0.experimental`）
> 设计依据：总体设计 v4.7、[D04 §8.1～8.2.1](../../design/04-release-deployment.md)、[D06 §2.3](../../design/06-implementation-validation.md)、[PROJECT_PLAN.md](../../../PROJECT_PLAN.md)
> 说明：本文确定单调时间域、误差算法、数值上限与 `PlanStep` 执行规则；实际 Hub—Remote Agent 认证链路与硬件时钟误差实测归属 P1.4。

> 历史说明：本文记录 `hub-monotonic-us-v1` 的原始方案。自 2026-12-03 的 G01f 修订起，当前普通部署计时以 [D04 §8.2.1](../../design/04-release-deployment.md#821-许可时间协议) 为准，不再要求本文的硬件证明；早期实验与旧许可仍按本文规则解释。

预览客户端路线、票据兑换、网络入口与逐代理撤销确认见 [preview-access.md](preview-access.md)。

## 1. 选择与职责

本方案选用 `time_domain = hub-monotonic-us-v1`，即同一 Hub 授权纪元内的相对单调微秒时间。`issued_at`、`expires_at` 与 Hub 时间样本均为整数微秒，不含 Unix epoch 或 UTC 含义。这样只需验证相对签发方的有效时间窗口，无需依赖普通机器墙钟的绝对 UTC 精度。当前协议不提供 UTC 分支，禁止在签发、接收或启动时混用时间域。

首批实现使用 Linux 两端的 `time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)`：Hub 在新 `time_epoch` 建立纳秒起点，与起点的差值向下取整为微秒；执行器记录同一进程连续性范围内的本地原始单调读数。取整、采样位置和调度延迟均计入读数误差上界。`CLOCK_BOOTTIME` 可用于休眠差异排查，但不能单独保证检测到所有虚拟机暂停，也不替代许可时间域。

普通墙钟仅用于日志关联、界面展示和人工审计（运行事件记录带时区 UTC 时间戳，业务日期按 `Asia/Shanghai`）。校对墙钟、NTP 显示已同步、修改时区或读数相近，都不能用来建立或恢复许可有效时间。

| 字段 | 含义与更新条件 |
| --- | --- |
| `hub_incarnation` | 当前获授权的 Hub 控制实例 ID，独立于时基纪元与资源 generation |
| `time_epoch` | Hub 连续单调时基的不可复用 ID；Hub 进程/主机重启、休眠/暂停恢复或时基来源变更时更新 |
| `executor_instance` | 当前已注册的执行器进程实例 ID；重启后不能沿用原单调接收锚点 |
| `clock_continuity_id` | 执行器本地时钟连续性 ID；进程/主机重启、休眠/暂停、时钟回拨/跳变或连续性存疑时更新 |
| `mapping_id` / `sample_nonce` | 不可变时间样本记录 ID 及其 128 位随机请求 nonce；续样生成新值，历史响应或重投不产生新样本 |
| `mapping_epoch` | 连续可信映射序列的纪元 ID；正常续样保持不变，任何失信、样本超龄或依据失效均封闭旧纪元并新建 |
| `channel_binding_id` | 认证通道上 Hub/执行器身份与信任修订的绑定标识，不是客户端可自填的授权标志 |
| `generation` | 资源执行版本号（generation），独立于时间身份，启动时须与当前资源事实精确匹配 |

认证与撤销规则遵循 [身份认证与权限方案](identity-permissions-migrations.md)。时间采样和许可复用已认证且受完整性保护的 Hub—Remote Agent 通道：请求携带唯一 nonce；响应认证绑定 nonce、Hub/执行器身份、通道绑定、时间域、`time_epoch`、执行器当前 `mapping_epoch`/`clock_continuity_id` 以及处理区间内采集的 `H_s`。执行器自行记录发出和收到时刻 `m0`/`m1`，不以服务端回填值代替本地读数；重复收到原响应时只可查询原样本，不得覆盖为新的 `m1`。

## 2. 初始数值与误差公式

下表为启用的数值上限，实际观测超限时拒绝该环境或样本，不截断观测值：

| 参数 | 上限配置 | 规则与拦截条件 |
| --- | --- | --- |
| 许可有效期 | `0 < expires_at-issued_at <= 30,000,000 μs`（常规 30 秒，不超过计划剩余有效期） | 沿用 D04 初值；禁止续写原 grant |
| 不确定度 `u` | `u <= 2,000,000 μs` | 无法计算或超限直接拒绝 |
| 首次接收到实际启动 | 含误差上界 `<= 5,000,000 μs` | 写入本地队列不算启动 |
| 最大样本龄 | 含误差经过时间上界 `<= 60,000,000 μs` | 超过 60 秒即判定映射失信，而不只是拒绝单次请求 |
| 完整往返读数差 | `0 <= m1-m0 <= 2,000,000 μs` | 包含去程、处理与回程等待，不假定链路对称；超限丢弃样本 |
| Hub 样本误差 `e_s` | `1..10,000 μs` | 覆盖读取位置、API 精度及取整编码；10 ms 为配置上限 |
| 本地单端读数误差 `e_m` | `1..1,000 μs` | 两端各计一次，覆盖采样位置、读数精度与微秒取整 |
| 两端相对速率误差 `ρ` | `0..100 ppm` | 须证明适用区间内 `|dH/dM-1| <= ρ/10^6`（含硬件与虚拟化时钟行为） |

记请求发出时本地单调读数为 `m0`，收到响应时为 `m1`，认证 Hub 样本为 `H_s`（单位均为微秒，`ceil` 为向上取整）。实现采用整数乘除，避免浮点误差破坏开区间边界：

```text
upper_elapsed(x, e, ρ) = ceil((x+e) × (1+ρ/1,000,000))
r_bound = upper_elapsed(m1-m0, 2e_m, ρ)
L0 = H_s-e_s
U0 = H_s+e_s+r_bound

Δm = now_mono-m1
e_elapsed = 2e_m
d_age = ceil((Δm+e_elapsed) × ρ/1,000,000)
age_upper = Δm+e_elapsed+d_age
L = L0+Δm-e_elapsed-d_age
U = U0+Δm+e_elapsed+d_age
T = (L+U)/2
u = (U-L)/2
```

完整往返 `r_bound` 保守覆盖整个往返链路与处理延迟（不把 RTT/2 当单程延迟），`e_elapsed` 覆盖两端读数与换算误差，`d_age` 覆盖相对速率偏差随样本年龄累积的扩张；各项保守累加而不相互抵消。当 RTT 与各项误差均在配置上限内且样本未超龄时，算术上 `u` 约小于 1.02 秒，距 2 秒上限留有安全余量。

首次接收与实际启动前均须重算 `[L, U]`，同时满足 `U-L <= 4,000,000`、`L >= issued_at` 和 `U < expires_at`。采用端点直接比较保留半微秒精度，恰好 `U == expires_at`（即 `T+u == expires_at`）时必须拒绝。

5 秒启动窗口计算方式为：`upper_elapsed(now-a, e_a+e_c, max(ρ_a, ρ_c)) <= 5,000,000`，其中 `a` 为首次接收时的本地读数，`e_a`/`ρ_a` 和 `e_c`/`ρ_c` 分别为首次映射与当前映射的误差参数（新样本更小的误差不能抹去首次接收时的误差）。名义经过恰好 5 秒且存在正误差时已判定超限。

时间证据记录需保存上述样本字段、认证绑定与校验结论、运行组合与时钟依据摘要（`support_evidence_digest`），以及可复算的 `r_bound`/`e_elapsed`/`d_age`/`age_upper`/`L`/`U`。

## 3. 许可绑定、首次接受与失信恢复

`StepPermit` 绑定 `grant_id`、`operation_id`、`plan_digest`、`step_id`、`input_digest`、执行器实例、Hub 控制实例、资源 generation、`environment_execution_id`、控制及授权版本号、前序结果和当前实际状态摘要，并认证绑定时间字段、`mapping_epoch`、`clock_continuity_id` 与通道标识。请求许可时携带当前映射纪元和本地连续性 ID，由 Hub 原样签入许可；因此一旦映射失信并切换新纪元，尚未接收的旧 grant 也会自动失效。

需严格区分 `environment_config_revision_id`（环境配置与 secret 引用修订）与 `expected_environment_revision_id`（该步期望的目标环境执行状态版本）。首步核对计划起始状态，后续步骤基于前序真实结果和允许的中间状态推进。

`PermitGate` 是执行器在本地事务和启动锁下汇总的实时校验集合，包括通道认证、在线获取原 grant、时间依据有效、当前授权、暂停/取消与恢复状态、secret/计划/前置条件、资源预留、维护锁定状态，以及原步骤确未启动且其他旧 grant 路径已封闭（默认全部为拒绝）。其中 `obtained_online` 仅表示该 grant 是在线获取的，断连后已接收的许可仍受 5 秒窗口和本地已知状态约束。

执行器在唯一启动锁内查询本地账本：首次接收校验绑定和时间区间后，持久保存不可变的原 grant、首次映射和 `first_accepted_mono_us`；同一 `grant_id` 重投只查询原记录（`accept_grant(..., previous=原记录)` 不重算锚点，同 ID 内容不符直接拒绝）。实际启动进程或执行变更前，再次核对原 grant 时间、5 秒窗口、控制/授权版本、generation、维护锁定和前置条件，先持久化该步 `intent` 再启动。正常续样只更新 `mapping_id`/`nonce` 与时间区间，不改变原有效期、原锚点或已封闭路径；若 `intent` 已存在、步骤已启动或结果未知，则直接按原操作 ID 查询，不再走启动流程。

| 失效事件 | 必须封闭的范围与处理规则 |
| --- | --- |
| Hub 进程/主机重启、休眠/虚拟机暂停恢复、时基来源或连续性变化 | 停止旧纪元签发并更换 `time_epoch`；执行器获知后废弃旧映射与未启动许可，不因数值相近换算旧 grant |
| 执行器进程/主机重启、休眠/虚拟机暂停恢复 | 更新 `executor_instance` 或 `clock_continuity_id` 并切换 `mapping_epoch`；持久账本不能令旧单调锚点继续有效 |
| 时钟回拨/跳变、样本超龄、证明条件变化、失去速率上界或无法检测暂停 | 标记 `time_evidence_valid=false`，废弃受影响映射并封闭未启动旧 grant；校墙钟或单次新样本不能清除失信记录 |
| 已运行步骤遇到时间失效、许可到期、失联或撤权 | 不开启后续变更；当前步骤按 §4 安全停止并核对，结果未知时保持冲突锁与资源占用，不因许可到期强杀迁移 |

失信恢复时，先按原 `operation_id + step_id` 查询执行器账本、物理进程、服务与数据库状态，并重新建立可信时间样本：已启动的步骤只查询结果或安全收尾，未知状态保持 `needs_reconciliation`；只有确认未启动、在启动锁内持久封闭全部旧 grant 路径，并重新核对批准、输入、授权、控制与资源后，才可为原 Operation/step 申请新 `grant_id`。已部署运行的业务按自身运行规格继续服务；普通许可失效不会自动开启本机应急模式。

## 4. PlanStep 类型与执行上限

首批仅允许编译以下六类 `PlanStep`（`type_revision="1"`）。每步包含 `step_id`、输入引用与摘要、前后置条件摘要、`max_runtime_seconds`、`stop_mode`、原结果查询引用 `result_query_ref` 及失败处理分支。遇到未知类型、超限时长或不支持的停止模式时，计划编译直接拒绝整份计划；执行器也须声明对该类型和版本的支持。

| 步骤类型 | 最大运行预算 | 到期或取消时的安全处理 | 按原操作 ID 查询需核对的事实 |
| --- | --- | --- | --- |
| `artifact_prepare` | 600 秒 | 仅下载和校验制品，不执行其中内容；取消传输并核对进程与临时文件，确认停止和回收前保留占用 | 制品 digest、已验字节与完整性、缓存路径与传输记录 |
| `runtime_input_check` | 60 秒 | 停止后续只读检查，记录已发出检查的结果，不输出密钥明文 | 配置/secret 引用版本、服务/端口/卷/备份与数据库前提的检查结果 |
| `database_migrate` | 600 秒 | 仅执行受支持的事务迁移；超限时停止后续动作并按数据库协议取消，核对真实影响（不以杀 CLI 当回滚） | 原迁移 Operation、目标库实际版本链与后置检查（规则见 [迁移方案](migration-contract.md)） |
| `service_update` | 300 秒 | 仅对计划内服务执行受控 Compose 更新；取消不代表 daemon 已停止，须核对实际服务状态，不自动反向回滚 | 原步骤 intent、容器/服务实际镜像与配置、执行版本及后置检查 |
| `health_verify` | 300 秒 | 停止后续探测并保存已有观测；未满完整连续成功窗口不记成功 | 原观察窗口、探测时间及连续成功/失败事实 |
| `approved_compensation` | 300 秒 | 仅限预先批准且具备兼容依据的服务恢复/重启；需重新在线取许可，失败即停并核对，禁止递归补偿 | 原补偿 Operation/step、可信制品与服务状态；不支持数据库降级、任意 shell、改权限或凭据 |

上述秒数为主动执行的编译上限，不等于许可有效期，也不保证超时瞬间物理进程已彻底消失。到期时若无法确认安全停止或结果，保持超时记录、`needs_reconciliation`、互斥锁和资源占用。每步可配置更短预算，失败默认 `stop_and_reconcile`；若配置 `approved_compensation`，必须引用同一计划内预先批准的补偿步骤且不能自引用，补偿步骤自身只允许停止。完整计划编译器还须验证依赖无环与引用存在。

## 5. 数据模型、验证脚本与启用前提

数据模型与纯逻辑校验位于 [permit_contracts.py](../../../packages/contracts/p0/permit_contracts.py)，复用 `decision_common.py`，提供 `PlanStep`、`PermitBinding`、`TimeMapping`、`StepPermit`、`PermitGate`、`GrantAcceptance` 及 `time_bounds`、`accept_grant`、`check_start`（`P0PermitContracts` 用于汇总导出 Schema）。

校验脚本 [check_decision_permits.py](../../../scripts/p0/check_decision_permits.py) 的 `run_checks()` 使用合成数值验证正常接收与启动、`U==expires_at` 拦截、旧纪元/重启/失信拦截、误差扩张与超龄、前置校验、原 grant 与首次锚点不可续期以及步骤类型和时长上限。运行方式：

```powershell
wsl.exe -d Ubuntu-24.04 --cd /mnt/e/Project/CloudHelm -- /home/cloudhelm/.local/bin/uv run --locked --offline python scripts/p0/check_decision_permits.py
```

实际运行记录见 [PROJECT_PROGRESS.md](../../../PROJECT_PROGRESS.md)。普通远端步骤正式启用前，需按以下分工补齐真实链路实测：

| 待补齐的实测项 | 责任角色 | 后续复核阶段 |
| --- | --- | --- |
| 实际 Hub 与执行器注册身份、认证通道与信任绑定 | 基础设施、身份安全、许可协议负责人 | 沿 [topology.md](topology.md) 落实角色与网络，P1.4 验证真实签发、防重放与轮换 |
| `e_s`/`e_m`/`ρ` 的环境实测依据与 60 秒保持期 | 许可协议、执行器、基础设施负责人 | 按目标 Linux/硬件/虚拟化组合确认时钟来源、采样误差与 ≤ 100 ppm 漂移上界（P1.4 复核） |
| 休眠、主机/进程重启、虚拟机暂停与时钟跳变的失效检测 | 执行器、平台、安全负责人 | P1.4 实测启动前封闭旧 grant，P4.2 扩展故障与撤权竞争 |
| 真实接收/启动/过期边界、重复回执、续样与失联恢复 | 许可协议、执行器、独立验收负责人 | P1.4 在真实链路验证 D04 最低场景（不以本地 loopback 替代） |
| 各步骤超时、安全停止、按原操作 ID 查询与资源留账 | 迁移、交付、执行器负责人 | P1.3/P1.4 按支持类型逐项验证，P4 扩展补偿与撤权场景 |
