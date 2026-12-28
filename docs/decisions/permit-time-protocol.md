# 许可时间协议与 PlanStep 方案

> 日期：2026-10-14（Asia/Shanghai）；最近核对：2026-12-28
> 协议版本：`decisions-r1` / `hub-monotonic-us-v2`（完整组件与接口基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)）
> 设计依据：[D04 §8.1～8.2.1](../design/04-release-deployment.md#821-许可时间协议)、[D06 §2.3](../design/06-implementation-validation.md)

本文明确普通远端部署步骤许可的单调时间域、误差边界公式、数值上限、启动校验以及六类 `PlanStep` 的执行与安全停止规则。预览客户端路线、票据兑换、网络入口与逐代理撤销确认见 [预览入口、票据兑换与撤销方案](preview-access.md)。

## 1. 单调时间域与身份绑定

普通远端部署统一使用 `time_domain = "hub-monotonic-us-v2"`，即同一 Hub 授权纪元内的相对单调微秒时间。`issued_at`、`expires_at` 与 Hub 时间样本 `H_s` 均为整数微秒，不含 Unix epoch 或 UTC 含义。协议拒绝旧版 `hub-monotonic-us-v1` 及额外的硬件时钟证明字段，不在签发、接收或启动时混用时间域。

Hub 与执行器两端均读取本机 Linux `CLOCK_BOOTTIME` 整数微秒时间戳：Hub 以当前进程启动时刻为原点生成 `time_epoch` 与单调微秒值，执行器记录同一进程连续性范围内的本地 `CLOCK_BOOTTIME` 读数。`CLOCK_BOOTTIME` 会计入内核感知的休眠时间，但识别不了虚拟化层对客户机完全隐藏的暂停。

普通系统墙钟仅用于日志关联、界面展示和人工审计（运行事件记录带时区 UTC 时间戳，业务日期按 `Asia/Shanghai`）。校对墙钟、NTP 显示已同步、修改时区或读数相近，都不能用来建立或恢复许可有效时间。

| 字段 | 含义与更新条件 |
| --- | --- |
| `hub_incarnation` | 当前获授权的 Hub 控制实例 ID，独立于时基纪元与资源 generation |
| `time_epoch` | Hub 连续单调时基的不可复用 ID；Hub 进程或主机重启、时基来源变更时更新 |
| `executor_instance` | 当前已注册的执行器进程实例 ID；重启后不能沿用原单调接收时刻 |
| `clock_continuity_id` | 执行器本地时钟连续性 ID；进程或主机重启、休眠/暂停恢复、时钟回拨或跳变时更新 |
| `mapping_id` / `sample_nonce` | 不可变时间样本记录 ID 及其 32 位十六进制随机请求 nonce；续样生成新值，重复响应不覆盖原样本 |
| `mapping_epoch` | 连续可信映射序列的纪元 ID；正常续样保持不变，发生时钟异常、样本超龄或依据失效时作废旧纪元并新建 |
| `channel_binding_id` | 认证通道上 Hub 与执行器身份及信任修订的绑定标识，不由客户端自填 |
| `generation` | 资源执行版本号，独立于时间身份，启动时须与当前资源事实精确匹配 |

认证与撤销规则遵循 [身份认证、操作权限与迁移归属方案](identity-and-permissions.md)。时间采样和许可复用已认证且受完整性保护的 Hub—Remote Agent 通道：请求携带唯一 `sample_nonce`；响应认证绑定 nonce、Hub 与执行器身份、通道绑定、时间域、`time_epoch`、执行器当前 `mapping_epoch`/`clock_continuity_id` 以及处理区间内采集的 `H_s`。执行器自行记录发出和收到时刻 `m0`/`m1`，不以服务端回填值代替本地读数；重复收到原响应时只查询原样本，不覆盖为新的 `m1`。

## 2. 默认参数与误差边界公式

下表为 `hub-monotonic-us-v2` 的默认策略余量与协议上限，实测超限时直接拒绝对应样本或许可，不截断观测值：

| 参数 | 默认值与上限配置 | 规则与拦截条件 |
| --- | --- | --- |
| 许可有效期 | `0 < expires_at - issued_at <= 30,000,000 µs`（常规 30 秒，且不超过计划与批准剩余有效期） | 禁止续写或延长原 grant |
| 不确定度 `u` | `u <= 2,000,000 µs`（即 `U - L <= 4,000,000 µs`） | 无法计算或超限直接拒绝 |
| 首次接收到实际启动 | 含误差上界 `<= 5,000,000 µs`（5 秒） | 写入本地队列不算启动 |
| 最大样本龄 | 含误差经过时间上界 `<= 60,000,000 µs`（60 秒） | 超过 60 秒即作废当前映射 |
| 完整往返读数差 | `0 <= m1 - m0 <= 2,000,000 µs`（2 秒） | 覆盖去程、处理与回程等待，不假定链路对称；超限丢弃样本 |
| Hub 样本误差 `e_s` | 默认 `1 µs`（允许配置范围 `1..10,000 µs`） | 覆盖读取位置、接口精度及微秒取整余量 |
| 本地单端读数误差 `e_m` | 默认 `1 µs`（允许配置范围 `1..1,000 µs`） | 两端各计一次，覆盖采样位置与微秒取整余量 |
| 两端相对速率余量 `ρ` | 默认 `2,000 ppm`（允许配置范围 `0..2,000 ppm`） | 无需外部硬件晶振报告，按保守速率偏差线性累加 |

记请求发出时本地 `CLOCK_BOOTTIME` 读数为 `m0`，收到响应时为 `m1`，认证 Hub 样本为 `H_s`（单位均为整数微秒，`ceil` 为向上取整）。代码全程采用整数乘除，避免浮点舍入破坏开区间边界：

```text
upper_elapsed(x, e, ρ) = ceil((x + e) × (1 + ρ / 1,000,000))
r_bound = upper_elapsed(m1 - m0, 2e_m, ρ)
L0 = H_s - e_s
U0 = H_s + e_s + r_bound

Δm = now_mono - m1
e_elapsed = 2e_m
d_age = ceil((Δm + e_elapsed) × ρ / 1,000,000)
age_upper = Δm + e_elapsed + d_age
L = L0 + Δm - e_elapsed - d_age
U = U0 + Δm + e_elapsed + d_age
```

`r_bound` 保守覆盖整个往返链路与处理延迟（不把 RTT/2 当单程延迟），`e_elapsed` 覆盖两端读数与换算余量，`d_age` 覆盖相对速率偏差随样本年龄累积的扩张；各项保守累加而不相互抵消。

首次接收与实际启动前均须重算 `[L, U]`，同时满足 `U - L <= 4,000,000`、`L >= issued_at` 和 `U < expires_at`。采用端点直接比较保留精度，恰好 `U == expires_at` 时必须拒绝。

5 秒启动窗口计算方式为：`upper_elapsed(now - a, e_a + e_c, max(ρ_a, ρ_c)) <= 5,000,000`，其中 `a` 为首次接收时的本地读数 `first_accepted_mono_us`，`e_a`/`ρ_a` 和 `e_c`/`ρ_c` 分别为首次映射与当前映射的误差参数（新样本更小的误差不能抹去首次接收时的误差）。名义经过恰好 5 秒且存在正误差时已判定超限。

## 3. 许可绑定、首次接受与异常恢复

`StepPermit` 绑定 `grant_id`、`operation_id`、`plan_digest`、`step_id`、`input_digest`、执行器实例、Hub 控制实例、资源 generation、`environment_execution_id`、`environment_config_revision_id`、`expected_environment_revision_id`、控制及授权版本号、前序结果摘要和当前实际状态摘要，并认证绑定时间域、`time_epoch`、`mapping_epoch`、`clock_continuity_id` 与通道标识。请求许可时携带当前映射纪元和本地连续性 ID，由 Hub 原样签入许可；一旦映射切换新纪元，尚未接收的旧 grant 自动失效。

`environment_config_revision_id` 表示环境配置与密钥引用修订，`expected_environment_revision_id` 表示该步期望的目标环境执行状态版本，二者分别核对。首步核对计划起始状态，后续步骤基于前序真实结果和允许的中间状态推进。

`PermitGate` 是执行器在本地事务和启动锁下汇总的实时校验集合，包括通道认证（`authenticated`）、在线获取原 grant（`obtained_online`）、当前授权（`authorized`）、前置条件（`prerequisites_met`）、资源预留（`resources_reserved`）、原步骤确未启动（`step_known_unstarted`）、其他旧 grant 路径已关闭（`other_grants_closed`）以及未处于维护锁定（`maintenance_active=False`），默认全部为拒绝状态。

执行器在唯一启动锁内查询本地账本：首次接收校验绑定和时间区间后，持久保存不可变的原 grant、首次映射和 `first_accepted_mono_us`；同一 `grant_id` 重复投递只查询原记录（`accept_grant(..., previous=原记录)` 不重算首次接收时刻，同 ID 内容不符直接拒绝）。实际启动进程或执行变更前，再次核对原 grant 时间、5 秒窗口、控制与授权版本、generation、维护锁定和前置条件，先持久化该步 `intent` 再启动。正常续样只更新 `mapping_id`/`sample_nonce` 与当前时间区间，不改变原有效期或原首次接收时刻；若 `intent` 已存在、步骤已启动或结果未知，则直接按原操作 ID 查询，不再走启动流程。

| 异常事件 | 必须作废的范围与处理规则 |
| --- | --- |
| Hub 进程或主机重启、时基来源或连续性变化 | 停止旧纪元签发并更换 `time_epoch`；执行器获知后废弃旧映射与未启动许可，不因数值相近换算旧 grant |
| 执行器进程或主机重启 | 更新 `executor_instance` 或 `clock_continuity_id` 并切换 `mapping_epoch`；本地账本不能令旧单调时刻继续有效 |
| 单调时钟回拨、样本超龄或映射失效 | 废弃受影响映射并阻止当前进程启动新步骤，作废未启动旧 grant；校墙钟或重发请求不能复活过期许可 |
| 已运行步骤遇到时间异常、许可到期、失联或撤权 | 不开启后续步骤；当前步骤按第 4 节安全停止并核对，结果未知时保持冲突锁与资源占用，不因许可到期强杀迁移 |

重新拿到合法时间样本后，先按原 `operation_id + step_id` 查询执行器账本、物理进程、服务与数据库状态：已启动的步骤只查询结果或安全结束，未知状态保持 `needs_reconciliation`；只有确认原步骤未启动并在启动锁内永久标为作废、重新核对审批或预授权、输入、权限与资源后，才可为原 `operation_id + step_id` 申请新 `grant_id`。已部署运行的业务按自身运行规格继续服务；普通许可失效不会自动开启本机应急模式。

## 4. PlanStep 类型与执行上限

协议支持以下六类 `PlanStep`（`type_revision="1"`）。每步包含 `step_id`、输入引用与摘要、前后置条件摘要、`max_runtime_seconds`、`stop_mode`、原结果查询引用 `result_query_ref` 及失败处理分支。遇到未知类型、超限时长或不支持的停止模式时，计划编译直接拒绝整份计划；执行器也须声明对该类型和版本的支持。

| 步骤类型 | 最大运行预算 | 到期或取消时的安全处理 | 按原操作 ID 查询需核对的事实 |
| --- | --- | --- | --- |
| `artifact_prepare` | 600 秒 | 仅下载和校验制品，不执行其中内容；取消传输并核对进程与临时文件，确认停止和回收前保留占用 | 制品 digest、已验字节与完整性、缓存路径与传输记录 |
| `runtime_input_check` | 60 秒 | 停止后续只读检查，记录已发出检查的结果，不输出密钥明文 | 配置与密钥引用版本、服务、端口、卷、备份与数据库前提的检查结果 |
| `database_migrate` | 600 秒 | 仅执行声明的线性 Alembic 或受支持的隔离迁移命令；超限时停止后续动作并按数据库协议取消，核对真实影响（不以杀进程当回滚） | 原迁移 Operation、目标库实际版本与后置检查（规则见 [迁移方案](migration-contract.md)） |
| `service_update` | 300 秒 | 仅对计划内服务执行 Compose 更新；取消不代表 daemon 已停止，须核对实际服务状态，不自动反向回滚 | 原步骤 intent、容器与服务实际镜像和配置、执行版本及后置检查 |
| `health_verify` | 300 秒 | 停止后续探测并保存已有观测；未满完整连续成功窗口不记成功 | 原观察窗口、探测时间及连续成功或失败事实 |
| `approved_compensation` | 300 秒 | 仅限预先批准且具备兼容依据的服务恢复或重启；需重新在线取许可，失败即停并核对，禁止递归补偿 | 原补偿 Operation/step、可信制品与服务状态；不支持数据库降级、任意 shell、改权限或凭据 |

上述秒数为主动执行的编译上限，不等于许可有效期，也不保证超时瞬间物理进程已彻底消失。到期时若无法确认安全停止或结果，保持超时记录、`needs_reconciliation`、互斥锁和资源占用。每步可配置更短预算，失败默认 `stop_and_reconcile`；若配置 `approved_compensation`，必须引用同一计划内预先批准的补偿步骤且不能自引用，补偿步骤自身只允许停止。

## 5. 数据模型与校验入口

数据模型与纯逻辑校验位于 [permits.py](../../packages/contracts/deployments/permits.py)，提供 `PlanStep`、`PermitBinding`、`TimeMapping`、`StepPermit`、`PermitGate`、`GrantAcceptance` 及 `time_bounds`、`accept_grant`、`check_start`。

规则校验位于 [permits.py（规则测试）](../../tests/contracts/rules/permits.py)，覆盖正常接收与启动、`U == expires_at` 拦截、旧纪元拦截、5 秒启动窗口边界以及拒绝旧时间域 `hub-monotonic-us-v1` 和废弃的 `support_evidence_digest` 字段。在仓库根目录运行：

```bash
uv run --frozen python -B -m tests.contracts.rules
```

实际运行与端到端验证记录维护在 [项目进度](../../PROJECT_PROGRESS.md) 与[支持矩阵](../acceptance/support-matrix.md)。
