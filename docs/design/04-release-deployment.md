# 04 Release 与远程部署

> 文档版本：v4.14.0
> 对齐总体设计：v4.14
> 修订日期：2026-12-28
> 状态：设计说明；现行组件与协议基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)，操作步骤见[归档交付说明](../development/delivery.md)。

[返回文档索引](README.md)。执行账本见 [D02](02-execution-recovery.md)，构建证据见 [D03](03-workspace-build-resources.md)，身份与凭据见 [D05](05-security-sync-operations.md)。

## 1. 发布对象与项目配置约定

`ReleaseCandidate` 锁定最终集成提交、验证记录与构建输入。`BuildRun` 与必需自动检查通过后，未开人工测试直接生成只读 `Release`；开启则进入 `human_test_pending`，收到测试人员有效 `passed` 或按策略 `skipped` 后再创建 `Release`（自动检查失败不可跳过）。发布、部署审批、许可与核对工作流归 `delivery` 模块，Remote Agent 是在目标机推进部署步骤的唯一执行者。

### 1.1 字段唯一来源

| 来源 | 定义内容 | 约束 |
| --- | --- | --- |
| Compose 支持子集 | `service key`、镜像、启动命令、网络、卷、端口、健康检查、重启策略、资源限制与参数占位 | 运行字段唯一来源 |
| `ProjectDescriptor` | 构建目标、验收入口、预览模式、迁移命令/顺序、配置 schema、备份与发布策略 | 按 `service key` 关联，不重复写 Compose 运行字段 |
| `EnvironmentConfigRevision` | 逐服务环境参数、资源绑定、配置文件版本与只读密钥版本引用 | 独立配置修订，不从验证配置或临时 shell 取值 |
| `Release Manifest` | 锁定制品、参数化运行规格、逐服务配置清单、迁移声明与验证记录 | 与具体环境无关的只读清单 |
| `DeploymentPlan` | `Release`、选定的 `config_revision_id`、起始状态、解析器版本与最终规格 | 审批后只读，密钥只存版本引用 |

导入已登记源码提交时由统一 Compose 编译器核查候选目录、依赖、部署文件与逐服务配置需求；静态报告与运行能力分开标注，不能替代独立验收或直接签发许可。

### 1.2 支持子集与两阶段解析

交付链路支持单目标、多服务、桥接网络、托管命名卷、逐服务配置与密钥引用、健康检查和摘要锁定镜像；部署阶段禁止重新构建，归档模式禁止自动 `pull`。完整支持字段（顶层 6 字段、服务级 29 个核心字段、原生 `secrets`/`env_file` 转换、`networks.egress` 及 `x-cloudhelm` 扩展）与明确拒绝的 14 个危险字段清单统一维护在[支持矩阵 §3～4](../acceptance/support-matrix.md#3-compose-cloudhelmcompose-r3-支持字段清单)（协议版本为 `cloudhelm.compose-r3` / `compose-parser-r3`、`build-definition-r6`、`project-descriptor-r2`、`compose-release-r1`、`compose-deployment-r1`，归档变体按平台选 `compose-archive-linux-amd64-r1` / `compose-archive-linux-arm64-r1`）。

**逐服务配置声明、来源与容器路径分离**：不同服务即使读取同名环境变量也可绑定各自密钥版本，同一服务的同一挂载路径只容许单一来源；新版本新增读取已有密钥的服务、改用途或改挂载目标时须由有权限用户重新确认。

**两阶段解析流程**：
1. **第一阶段（生成 `Release`）**：锁定源 Compose、扩展配置、构建参数与解析器版本，隔离校验字段、路径与参数 schema（拒绝未声明变量、跨服务引用与宿主环境变量回退），构建并核对镜像 ID，用隔离测试配置完成制品验证生成 `Release Manifest`（验证测试输入留在测试环境）。
2. **第二阶段（生成 `DeploymentPlan`）**：明确绑定目标 `Release` 与用户选定的 `config_revision_id`，校验逐服务参数、资源、配置文件、密钥版本引用与目标能力。首次部署缺必填项返回 `config_needed` 保留待办，补齐采用后自动续跑原交付。参数展开后再跑安全校验，防止变量绕过挂载或网络限制，随后绑定环境起始状态提交审批。

### 1.2.1 持久队列与非 HTTP Worker 编排规则

在 `x-cloudhelm.workloads` 中按服务名声明 `ComposeWorkloadSpec`（键必须属于已声明 `services`，否则报 `compose_workload_service_not_found`）：

| 字段 | 类型与默认值 | 说明 |
| --- | --- | --- |
| `kind` | `"http"`（默认）\| `"worker"` \| `"queue"` \| `"database"` \| `"init"` | 声明服务角色 |
| `readiness_command` | `list[str]`（可选，1～32 项） | 容器内就绪探测命令参数数组 |
| `heartbeat_file` | 容器安全绝对路径（可选） | 心跳文件路径，禁止路径穿越和敏感路径 |
| `heartbeat_max_age_seconds` | 整数，默认 `30`（`5..600`） | 允许心跳文件最大滞后秒数 |
| `drain_command` | `list[str]`（可选，1～32 项） | 发停机信号前在旧容器执行的排空命令 |
| `drain_timeout_seconds` | 整数，默认 `30`（`5..300`） | 等待在途消息处理完的最长秒数 |
| `handover_mode` | `"stop_before_start"`（默认） | 旧 Worker 彻底退出并移除后再启新版本 |
| `fail_on_drain_timeout` | 布尔值，默认 `false` | 为 `true` 时排空超时或 `drain_command` 失败在清理旧容器后返回 `failed_known`（`remote_worker_drain_timeout`），暂停启动新版本 |

- **持久队列（`queue`）**：必须挂载至少一个可写命名卷（否则报 `compose_queue_persistence_required`）并配有效原生 `healthcheck`（否则报 `compose_queue_healthcheck_required`）；未指定 `stop_grace_period` 时默认补 `30s`。停机先排空停关联 `worker` 再停队列，启动先等队列 `service_healthy` 再启 `worker`。
- **非 HTTP Worker（`worker`）**：允许 0 端口运行，但必须配置 `readiness_command`、有效原生 `healthcheck`（均生成 `exec` 探针）或 `heartbeat_file`（生成 `heartbeat` 探针，核对运行态、无 OOM、无新增重启及文件时间差）之一（否则报 `compose_worker_readiness_required`）。若单独指定 `stop_grace_period` 则须满足 `>= drain_timeout_seconds`（否则报 `compose_worker_stop_grace_too_short`），未指定按 `drain_timeout_seconds` 补齐。待更新 Worker 的 `drain_timeout_seconds` 之和不得超过 `STEP_LIMITS["service_update"]`（300 秒，超限报 `deployment_worker_drain_exceeds_step_limit`）。停机阶段按 `drain_command` → `stop_signal`（默认 `SIGTERM`）→ 等待 `drain_timeout_seconds` 执行并写入 `worker_drain_results`。

### 1.3 工程引用与部署前可选人测

建 `Release` 前复核制品、来源与人工测试证据有效性。对已有 `Release` 也可部署前起沙箱试用并作为外部关联证据保存，勾选部署前人测时须拿到通过或手动跳过记录后再生成和执行计划。

## 2. 完整 Release Manifest

`Release Manifest` 锁定七组不可变引用：`source`（主仓库、commit、构建输入摘要、`BuildRun`、工具链与执行器）、`services`（各平台只读制品 ID）、`runtime`（参数化运行规格与逐服务配置清单）、`migrations`（迁移制品或自定义命令声明）、`verification`（源码/验收/扫描/运行验证引用）、`descriptor`（源 Compose 与解析器版本摘要）和 `variant_scope`（构建期参数与平台范围）。

每次发布均产出完整新 `Release`（未变服务复用原制品）。同一 `Release` 跨环境晋升保持镜像不变并复用有效证据；只改运行参数、配置文件或换密钥直接基于原 `Release` 和新 `config_revision_id` 编计划；编译期配置变化则建新构建变体。

## 3. Registry 与归档交付

同机交付优先读取目标机只读归档库（按获批 `archive_store_id`，Runner 无权写业务目录，两端不共用 Docker socket）；跨机交付可选 OCI Distribution v2 Registry 或认证 HTTPS 归档下载（支持 `Range` 断点续传与限速）。

部署前统一核对磁盘峰值、归档 SHA-256、OCI manifest/config digest、镜像层、目标平台与容器实际 image ID（归档摘要、config digest 与 manifest digest 三者不混用）。归档模式禁止自动 `pull` 或 `build`，外部手工改标签按漂移处理。

## 4. 环境绑定、命名空间与资源占用

`EnvironmentBinding` 关联 `(project_id, environment_id, target_id, installation_id)`，是单目标部署与执行锁的基本单位；网络、卷、工作目录与标签均由不可变 `installation_id` 生成。环境模块统一维护三项运行态供部署、监测、漂移与修复共用：
1. **上次确认生效的计划与逐服务实际版本**（仅在计划全部步骤、健康检查与现场核对通过后更新，部分失败时逐服务标清来源）；
2. **当前目标版本**（进行中的 `Release` 与 `config_revision_id`）；
3. **当前持锁变更操作 ID**（`active_deployment` 或维护操作）。

主机级端口、共享网络与外部卷由 Remote Agent 在本机锁内核对冲突；宿主机线上占用与同机构建共享 [D03 §4.2](03-workspace-build-resources.md#42-共享宿主资源池与计量) 的物理宿主资源池。

## 5. DeploymentPlan 与起始基线

`DeploymentPlan` 经规范化序列化生成 `plan_digest`，批准后只读，锁定六组信息：目标制品与绑定、起始状态（`expected_environment_revision`、逐服务实际版本向量、库前提与首装空环境核验）、运行输入（`config_revision_id` 与逐服务变量/文件/密钥引用）、执行步骤与按服务实际输入差异（`service_config_digest`）算出的精确停机服务集（无变化服务保持运行）、失败补偿策略以及审批/预授权与许可规则。

## 6. 审批与执行前条件更新

个人项目支持逐次人工审批或环境级预授权自动审批（见[项目交付与权限边界决定](../decisions/project-delivery-boundaries.md)）；自动审批记录预授权版本，执行登记与每次签发许可前均复查授权及授权人当前权限，失效即停新步骤。正常部署、应用回滚和中断恢复全部共用同一套配置解析、计划生成与校验流程（应用回滚不动业务库，数据还原单独审批）。

待审批只存业务记录，批准事务同事务写状态、`WorkflowBinding` 并入队。持锁执行前 Hub 按 `expected_environment_revision` 条件更新登记 `active_deployment`；起始基线已变返回 `replan_required`，须基于最新现状重编重批。

## 7. 期望状态的提交时机

`EnvironmentRevision` 仅用于判断计划是否过期，不推算线上生效版本：预检通过、准备动第一个普通变更前条件更新递增修订并登记操作（按 `Operation` 去重）；全部步骤与健康核对通过后才更新“上次确认生效版本”。控制面崩溃按原 `Operation` 反查目标机，查清前不释放锁。失败补偿跑完后登记指向旧版本的新修订（保留失败记录）；人工接受部分成功或外部改动须建新计划或可追溯记录。

## 8. 完整计划执行、许可与健康检查

### 8.1 Hub 与 Remote Agent 的分工

Hub 审批并下发只读计划、逐步骤在线签发短期许可、接收账本上报并决定 `Deployment` 状态；Remote Agent 持本地锁、写本地账本、按预定义六类 `PlanStep`（`artifact_prepare`、`runtime_input_check`、`database_migrate`、`service_update`、`health_verify`、`approved_compensation`，上限与安全停止规则见[许可时间协议方案](../decisions/permit-time-protocol.md)）推进本地步骤并做后置检查。重复下发按 `operation_id + plan_digest` 去重。

### 8.2 步骤启动许可

每个普通变更步骤均须在线向 Hub 申请短期许可。Hub 复查策略、暂停/取消标记、恢复状态、计划与 Release 有效性、密钥状态、宿主物理资源与前置条件后签发认证许可。Remote Agent 在本地锁内复核全部绑定与维护锁定，先落盘接受记录与步骤 `intent` 再启进程；重发同一许可仅查原步骤。撤销后 Hub 立刻停发新许可并下发取消，许可有效期仅管启动前窗口，到期不强杀正在运行的数据库迁移。

### 8.2.1 许可时间协议

普通部署许可采用 `hub-monotonic-us-v2`（完整误差边界公式、绑定字段与校验入口见[许可时间协议方案](../decisions/permit-time-protocol.md)）：
- Hub 与执行器各自读取本机 Linux `CLOCK_BOOTTIME` 整数微秒时间戳（不读系统墙钟，不要求外部硬件时钟证明），单次许可最长 30 秒且截断在计划与批准截止时间内。
- 执行器携带随机 `sample_nonce` 采样 Hub 时间 `H_s` 并记本地往返单调时刻 `m0`/`m1`（默认策略：两端 `1 µs` 取整余量、`2,000 ppm` 相对速率余量、最大 2 秒 RTT、60 秒样本有效期）。
- 接受与启动前重算保守区间 `[L, U]`，必须同时满足半区间宽度 `<= 2 秒`、`L >= issued_at` 且 `U < expires_at`（`U == expires_at` 直接拒绝）。
- 首次接受写入本地账本，计入误差后从首次接受到真正启动不得超过 5 秒（刷新样本、重发或重连均不重置）；进程重启或时钟回拨立即废弃旧未启动许可。时钟恢复后须先按原 `operation_id + step_id` 查账本与现场，仅在确认未启动并永久作废旧路径后方可申请新 `grant_id`。

### 8.3 失联与重新连接

未拿许可的步骤断网等待（Hub 已取消且本地无许可无启动记录时重连经 `discard_unissued` 清理）；已接受未启动受 5 秒窗口与有效期约束；已启动步骤按安全规则跑完或停到稳定点；下一步变更必须在线再取许可；已运行业务容器不受 Hub 离线影响；结果不明保持 `needs_reconciliation` 与冲突锁。

### 8.4 普通部署执行顺序

1. 校验计划身份、策略、支持步骤、版本号、起始状态与本地账本；
2. 准备并校验全部制品摘要、架构与磁盘空间；
3. 检查配置、密钥版本、挂载权限、端口、卷、备份与数据库前提；
4. 确认新期望修订已登记，每步在线取许可并按步骤最小化领取材料，依次执行迁移与服务更新；
5. 记录各服务实际镜像 ID、真实挂载权限与摘要核对结果，执行就绪与关键业务探针；
6. 观察窗口持续通过后回报，Hub 更新确认生效版本并释放环境锁（窗口内失败判本次部署失败，窗口后异常建 `Incident`）。

### 8.5 本机应急恢复与交还控制权

授权来源与离线撤权窗口见 [D05 §2.2](05-security-sync-operations.md#22-本机应急授权与维护锁定)。仅预授权目标机管理员可在 Remote Agent 本地入口手动触发（Agent 无权调用）：

1. 核验配置、身份、范围与有效期，本地事务写入 `maintenance_id` 与持久维护锁定，立即拦截范围内全部新普通部署与未启动旧许可；
2. 按 [D02](02-execution-recovery.md) 核对旧进程、迁移与资源，旧步骤停稳前不抢占；
3. 基于本地已核验制品生成 `RecoveryPlan`，确认 `plan_digest` 后建关联 Operation 执行（首版仅允许**重启指定服务**或**切回本地兼容制品版本**，禁改配置/密钥、禁宿主 shell、禁回退数据库）；
4. 重连后补报维护记录与现状，Hub 暂停普通计划并核对逐服务版本，不伪造普通许可；
5. Hub 管理员与本机管理员针对同一 `maintenance_id`、恢复摘要与范围完成双向确认：Hub 落库待交还决定，执行器确认无冲突后更新控制身份与版本号、解除维护锁定并回报（交还中途 Hub 通道重启时旧通道决定失效，保留原报告与维护锁，经新通道重报并按新核对编号重新审批确认）。只有交还成功才递增环境修订，旧计划一律重查重编。

## 9. 迁移、失败与补偿

### 9.1 首批交付项目迁移模式与结果查询协议

完整约束、执行锁、后置检查组与超时参数见[数据库迁移与结果查询方案](../decisions/migration-contract.md)。交付项目按声明支持无库模式、**内置线性 Alembic 迁移链校验**（单根单 head、禁 `autocommit_block`、校验 `alembic_version`）和**自定义隔离迁移命令**（`ProjectDescriptor` 声明 `service`、`command` 与可选 `version_command`，兼容多版本 PostgreSQL 及其他数据库）。

迁移查询严格区分五类结果：
- `not_started`：完整账本与数据库共同确认未启动（仅查无记录不算）；
- `running`：账本、锁与数据库/容器状态一致显示运行中，禁止并发重启；
- `succeeded`：目标库实际版本与三项后置检查（`schema_integrity`/`data_integrity`/`application_probe`）全部通过且进程已停；
- `failed_known`：已停止且原因与影响查清，保留失败事实不自动重跑或降级；
- `unknown`：影响或账本完整性存疑，保持阻塞核对。

响应丢失一律按原 `Operation` 反查账本、目标库版本与后置检查，绝不盲目重跑或回滚。

### 9.2 三类迁移职责划分与计划变更

Hub 业务 Alembic、DBOS 系统 schema 与交付项目业务迁移三者独立维护版本、备份与核对依据。`DeploymentPlan` 正文或锁定输入任一变化均须重编重批；取消 `Task` 不自动取消 `Deployment`。

### 9.3 部署失败与补偿

首次副作用前预检失败不动服务并释放确认未用预留；部分服务失败立即停后续步骤并标 `partially_applied`；影响不明标 `needs_reconciliation` 保持占用。计划内获批补偿启动前须在线取许可并复查库兼容性，失败即停禁止递归。事后恢复计划以 `recovery_of` 关联原操作，核实停止、迁移链与配置适用后审批执行（仅发 `approved_compensation` 与 `health_verify` 许可）。取消或撤权后 Hub 继续认证原执行器接收迟到报告，维护命令只核对补报不领新步。

### 9.4 首次安装启动前的手动收尾

首次交付在 `artifact_prepare` 阶段中断且尚未进入迁移或服务更新时，运维人员可对原操作执行手动清理与解锁（不限服务名与来源）：
1. 维护命令与普通启动争抢同一本地锁，先向原账本写入永久作废标记，再核查无活进程/容器且未进入后续步骤；
2. 校验通过后产出只读清理证明（原步骤保留 `unknown`），释放进程配额，隔离文件系统磁盘配额继续保留；
3. Hub 认证通道接收证明（即使原批准已过期）并关闭普通许可入口，保持环境锁直到具备 `deployment.approve` 的用户携带 `plan_digest` 与 `receipt_digest` 幂等确认；
4. 短事务核对绑定仍指向原操作后解锁、递增 `environment_revision` 并保留磁盘容量记录。已进迁移/服务更新、非空环境或旧备份恢复禁止走此入口。

### 9.5 一次性 SSH 远端引导、分步材料与多形态交付规则

1. **SSH 仅用于一次性引导与维护**：经 Desktop 专用秘密通道（见 [D05 §10.3](05-security-sync-operations.md#103-引导秘密通道数据库迁移与底座健康观测)）先验主机密钥 SHA-256 指纹，安装独立 Remote Agent、配额隔离文件系统、cgroup v2 `.slice`、专属 `dockerd` 与 `0600` 凭据，不预写应用密钥；日常运行全走主动出站 HTTPS。
2. **分步按服务最小化领取材料**：`artifact_prepare` 仅领仓库凭据，`runtime_input_check` 与 `health_verify` 不领密钥，初始化/迁移/服务更新凭有效许可调 `bundle-inputs` 仅领涉及服务所需材料；机密文件按 `0400`/`0440` 权限落盘并核对容器运行属主，属主设置失败直接中止，绝不降级放宽为 `0444`。
3. **Remote Agent 重启重登记**：核实安装 ID、环境绑定与已停止操作后暂停领取，远端停旧进程递增 `generation` 重启并经实机进程核验完成登记，保留环境占用。
4. **归档续传与非首次制品准备清理**：`artifact_prepare` 支持同许可内 `Range` 续传与完整 OCI 校验；非首次部署仅在制品准备阶段中断且未动现网服务时同样允许永久作废并保持现网版本不变递增修订。
5. **多形态项目交付**：支持无库单服务、自定义服务名全栈应用、多服务 `depends_on` 拓扑分层更新以及 `queue`/`worker` 先排空停旧再启新交接，未变服务保持运行不重启。

## 10. standalone 与离线重启

从同一 `Release Manifest` 导出的独立部署包（标为可直接运行须绑定 `EnvironmentConfigRevision` 并过安全检查）不含明文 secret 与应急身份。业务容器配 `restart` 策略且目标机 Docker 开机自启，配置与最小权限凭据留本地，业务运行与重启完全独立于 Hub、CloudHelm SDK 与 DBOS；数据库迁移走一次性独立步骤，不随容器重启盲跑。
