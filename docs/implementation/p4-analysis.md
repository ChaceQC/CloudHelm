# P4 阶段分析与实施建议

> 本文保存了基于 `dev` 提交 [`9a51e0c`](https://github.com/ChaceQC/CloudHelm/commit/9a51e0c2655c53c56e812e3b0b9c8dae7033a861) 的分析原文。文中的“当前”指该版本。P4-01～P4-10 是建议编号，正式安排以[项目计划](../../PROJECT_PLAN.md)为准。

结合当前 `dev` 分支最新提交 `9a51e0c`，我建议**重新制定 P4 的执行计划，保留原设计的可靠性目标，按照当前代码的实际缺口重新拆分任务。**

目前 CloudHelm 已经具备相当多的可靠性基础，包括操作去重、执行账本、部署许可、资源预留、工作流恢复和 Agent 等待续接。

但这些能力之间还存在一个比较明显的问题。

**系统知道什么时候应该停下来，却还没有完整解决停下来以后怎么办。**

例如部署执行到一半失败、数据库已经升级、部分服务仍然运行旧版本，此时系统能够阻止重复执行，却缺少一条完整的恢复路径，让用户查清现状、批准恢复、继续执行，最终重新获得一个可正常部署的环境。

我认为这应该是 P4 最核心的任务。

---

## 一、先明确当前项目实际上走到了哪里

我核对了现有源码、接口定义、桌面端实现、验收记录和项目进度。

| 能力 | 当前实际情况 | P4 应做的事情 |
|---|---|---|
| 单 Agent 开发 | 已有真实模型开发、构建、验证和返工链路 | 验证故障后的任务恢复 |
| 多 Agent 协作 | 已完成双开发会话、需求变更、组合候选、人工接手及联合交付演示 | 验证整套协作状态在灾难恢复后仍能继续 |
| Release 创建 | 已有制品、验收依据、运行验证和发布流程 | 补齐连续版本交付实测 |
| 远端部署 | 已实现五步部署流程、动态迁移链、归档续传和目标机登记 | 补齐真实完整部署及失败恢复 |
| 部署许可 | 已有逐步在线授权、有效期、时钟检查 | 补撤权、取消和实际停止 |
| 数据库迁移 | 已有事务迁移、原操作查询和后置检查 | 加强迁移结果核对及失败处置 |
| 执行资源 | 已有共享资源池、硬上限、停止确认和磁盘保留 | 补账本损坏、宿主重启和执行器接管 |
| DBOS 工作流 | 已有同版本崩溃恢复 | 补旧备份恢复和版本切换 |
| 本机应急 | 只有协议定义和部分维护检查 | 实现实际功能并专项验收 |
| 备份与恢复 | 有演示实例恢复脚本和数据库启动检查 | 建立正式备份、还原及跨端核对机制 |

其中有两个情况尤其值得注意。

### 1. P3 的核心功能已经比较完整

P08 已经实际完成原生客户端接手、双会话协作、组合候选、52 项正式验收和隔离项目合入。

P09 也已经跑通文案和数据库迁移两类需求的构建与验收。

目前主要剩余的是正式对照研究、实验条件统一和独立判定等工作。

我建议将 **P3 产品功能完成情况与 P3 研究实验完成情况分开管理**。研究实验可以作为独立工作继续推进，是否允许提前进入 P4，需要在阶段计划中明确调整。按照现有计划，P3 尚未正式结束。

依据：[P09 实际验收记录](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/docs/acceptance/research/p09-platform.md#L3)

### 2. 远端交付仍然缺少完整实测

这是进入 P4 前最重要的技术问题。

G01f 已经在独立目标机上拿到真实部署批准和首个步骤许可，但归档传输中断。后来又补充了 SSH 初装、资源检查、执行器重新登记、连续迁移与归档续传等功能。

这些功能已经有分项验证，但目前仍然缺少完整的独立目标机部署和连续升级记录。

依据：[G01f 实际进展](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/PROJECT_PROGRESS.md#L186)、[当前支持矩阵](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/docs/acceptance/support-matrix.md#L58)

因此我建议 P4 增加一个正式的前置阶段，先把正常交付跑通，再验证交付失败后的恢复。

---

## 二、从实际源码中发现的关键缺口

下面这些问题比原 PLAN 中比较宽泛的任务描述更值得优先解决。

### 1. 部分部署失败后，环境可能长期无法继续部署

**优先级最高。**

当前 Remote Agent 更新应用服务时，按照后端、前端的顺序执行停止、删除和重新创建。

实际实现见 [backend.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/remote-agent/backend.py#L279)。

假设发生这样的情况。

| 组件 | 原版本 | 目标版本 | 故障后的实际情况 |
|---|---|---|---|
| PostgreSQL 数据库 | 0002 | 0003 | 已升级至 0003 |
| 后端 | V1 | V2 | 已更新为 V2 |
| 前端 | V1 | V2 | 创建失败或仍为 V1 |

当前系统能够观测各服务的实际镜像和数据库版本，但只有全部服务符合预期时，才将环境识别为新版本。

接下来会出现几个问题。

- 更新步骤进入 `unknown`。
- Hub 将部署显示为 `needs_reconciliation`。
- 原操作继续占用环境。
- 新部署计划受到 `environment_execution_pending` 阻止。
- 已有手动清理入口不能处理执行过迁移或服务更新的部署。
- 用户缺少针对当前实际状态发起恢复的入口。

相关源码：

- [实际服务状态采集](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/remote-agent/observations.py#L53)
- [部署状态计算](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/deployment_queries.py#L35)
- [新部署条件检查](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/deployment_planning.py#L83)
- [手动清理的适用范围](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/closeout_application.py#L142)

**P4 首先应该解决这种部署停在中间的情况。**

系统需要向用户展示每个服务实际运行的版本、数据库实际修订、已经完成的步骤，以及还能采取哪些恢复措施。

---

### 2. 补偿机制实际上尚未接通

设计文档已经描述了预先批准的补偿步骤，底层许可协议也定义了 `approved_compensation`。

但是当前正式部署计划的数据模型仍然限定为：

```python
compensation: Literal["stop_and_reconcile"] = "stop_and_reconcile"
```

见 [delivery_records.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/packages/contracts/p1/delivery_records.py#L135)。

远端执行器也只支持五种普通执行步骤。

- `artifact_prepare`
- `runtime_input_check`
- `database_migrate`
- `service_update`
- `health_verify`

见 [远端步骤执行实现](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/remote-agent/backend.py#L154)。

因此，P4 需要真正实现以下恢复能力。

- 已批准的服务恢复步骤。
- 重新部署尚未成功更新的服务。
- 在数据库兼容的情况下切回旧制品。
- 恢复前重新检查权限、配置和现场状态。
- 每个恢复步骤重新获取执行许可。
- 保留原失败记录及恢复结果。

数据库已经成功升级时，默认保留升级后的数据库，优先完成向前修复。只有具有明确兼容依据时才允许切换旧应用版本。

不建议实现通用数据库自动回滚。

---

### 3. 非首次部署的归档清理存在跨端不一致

这是本次阅读中发现的一处具体实现问题。

远端代码已经区分首次安装和非首次部署，允许非首次部署在归档阶段中断后保留原有服务。

见 [closeout.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/remote-agent/closeout.py#L119)。

Hub 的清理处理器也已经处理恢复原 Release 和配置的情况。

见 [closeout_application.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/closeout_application.py#L152)。

但是其他组件仍然保留首次安装的限定。

| 位置 | 当前限制 |
|---|---|
| [清理接口数据模型](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/packages/contracts/p1/closeout_contracts.py#L14) | `scope` 仅允许 `first_install_before_runtime` |
| [Hub 部署查询](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/deployment_queries.py#L89) | 只有起始环境修订为 0 才返回待确认的清理依据 |
| [Desktop 清理组件](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/apps/desktop/src/components/PlanCloseout.tsx#L17) | 操作判断及提示仍以首次安装为主 |
| [远端清理实现](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/remote-agent/closeout.py#L123) | 非首次分支使用已有计划信息构造记录，仍需补充实际运行状态核对 |

这意味着目前非首次升级时发生归档中断，即使远端完成了部分清理处理，Desktop 也可能无法正常引导用户完成确认。

建议将这个问题放在 P4 的第一批修复任务中，先完成一个范围明确、可以独立验证的恢复流程。

---

### 4. 撤销权限可能同时导致已执行结果无法上报

当前 Hub 在签发下一步许可前会重新检查审批人的权限，这是正确的。

但是尚未关闭的部署操作，在接收远端步骤结果时，同样调用 `approved_operation()`，而该函数会重新检查原审批人的当前权限。

调用关系如下。

```text
Remote Agent 上报已执行结果
    ↓
RemoteApplication.report()
    ↓
approved_operation()
    ↓
delivery_context()
    ↓
authorize_current()
```

相关源码：

- [远端结果上报](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/remote_application.py#L182)
- [原审批操作查询](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/remote_store.py#L29)
- [当前权限检查](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/deployment_application.py#L55)

假设审批人在数据库迁移过程中被撤销部署审批权限，迁移可能已经成功，而结果上报可能因为原审批人权限失效而受到阻止。

P4 需要分别处理两种行为。

| 行为 | 撤权后的处理 |
|---|---|
| 启动新的部署步骤 | 拒绝 |
| 上报已经执行的步骤结果 | 验证执行器身份和原操作绑定后允许归档 |
| 查询原操作实际状态 | 允许经过授权的核对 |
| 发起恢复或补偿 | 重新取得当前有效授权 |

现有代码中已有可复用的 [original_remote_operation()](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/delivery/closeout_application.py#L16)，可以作为实现参考。

此外，目前正式部署 API 已有审批、查询、预检和归档清理入口，尚缺少完整的部署取消与停止确认操作，见 [routes_delivery.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/hub-api/routes_delivery.py#L116)。

---

### 5. 旧备份恢复可能触发过期工作流自动执行

这是我认为 P4 中风险最高的恢复问题。

当前数据库启动检查已经验证：

- 数据库为 `ready`。
- DBOS 已初始化。
- 业务数据库版本匹配。
- 工作流应用版本匹配。
- DBOS SDK 版本匹配。

见 [readiness.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/database/readiness.py#L45)。

检查通过后，Worker 将正常执行 `DBOS.launch()`。

见 [runtime.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/hub-worker/runtime.py#L112)。

问题在于，同版本的旧备份完全可能满足上述条件。

例如：

```text
10:00  Hub 完成数据库备份
10:05  向远端下发数据库迁移
10:06  远端完成数据库迁移
10:07  Hub 所在机器损坏
10:20  使用 10:00 的备份恢复 Hub
```

此时：

- 恢复后的 Hub 可能不知道迁移已经完成。
- 远端数据库已经进入新版本。
- 旧备份中的审批和任务可能仍处于有效状态。
- DBOS 队列中可能存在尚未执行的旧工作流。

当前的 [stack_restore.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/scripts/stack_restore.py#L124) 主要用于恢复原演示实例，核对安装信息、资源登记和制品等内容。它还不能承担完整的灾难恢复。

P4 需要提供专门的恢复模式。

```text
恢复数据库和文件
        ↓
以恢复模式启动 Hub
        ↓
禁止自动出队、重放和新写操作
        ↓
检查备份完整性与组件版本
        ↓
重新建立执行器信任
        ↓
核对远端运行状态和原操作
        ↓
核对工作流、Agent 会话及等待条件
        ↓
确认允许恢复的任务
        ↓
启动正常 Worker
```

现有数据库已经预留 `recovery_required` 状态，可以在此基础上继续实现。

---

### 6. Runner 和 Remote Agent 对账本丢失的处理还不一致

Remote Agent 在普通启动时发现执行账本不存在，会拒绝启动。

见 [Remote Agent 账本](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/remote-agent/ledger.py#L31)。

开发 Runner 的资源账本则会创建 SQLite 文件和初始化资源表。

见 [Runner 资源账本](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/dev-runner/resource_ledger.py#L69)。

Hub 现有资源处理已经能在查询失败时将资源标为 `orphaned`，保留原占用。

见 [资源核对实现](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/execution/dispatch.py#L44)。

这里需要重点验证和补充的场景是：

- Runner 账本删除或损坏，但原容器仍然存在。
- Hub 重启后无法联系旧 Runner。
- Runner 重新登记，但旧构建进程尚未停止。
- 进程已经停止，磁盘上仍有大量镜像和缓存。
- 多个 Runner 共用同一物理宿主时，其中一个 Runner 丢失记录。

P4 需要让系统能够重新确认实际资源占用，并在核对完成后恢复正常调度。

已有资源池、硬上限、停止记录和磁盘保留机制可以继续使用，无需重新设计一套资源管理系统。

---

## 三、我建议重新拆分 P4

原计划只有 P4.1～P4.5 五个工作包，每个工作包包含的内容都比较多，实际实施时容易出现做到一半才发现前置条件不足的问题。

建议拆成以下十个执行阶段。编号是本次分析建议，尚未写入仓库。

| 阶段 | 主要工作 | 完成标准 |
|---|---|---|
| **P4-01** | 正常远端交付与连续升级 | 独立目标完成首次安装和后续版本升级，业务数据保留，健康检查通过 |
| **P4-02** | 归档中断与原操作恢复 | 首次安装、非首次升级的中断均可核对和处理 |
| **P4-03** | 部分部署与迁移异常 | 准确识别数据库和每个服务的实际版本，区分已知失败与结果不明 |
| **P4-04** | 恢复计划与补偿执行 | 支持批准后继续修复、兼容制品恢复和结果核对 |
| **P4-05** | 部署取消、撤权与停止确认 | 撤权阻止新步骤，原操作仍能上报，资源按实际停止情况释放 |
| **P4-06** | Runner 与执行账本恢复 | 账本损坏、重启、失联和接管后不会重复执行或超额分配资源 |
| **P4-07** | 本机应急恢复 | 本地管理员可执行预先授权的恢复动作，维护锁定和双方交还有效 |
| **P4-08** | 备份与灾难恢复 | Hub、单项目数据、执行器账本均完成隔离还原演练 |
| **P4-09** | Agent、DBOS 恢复与版本切换 | 等待状态能够正确续接，旧工作流不会被新代码错误执行 |
| **P4-10** | Desktop 恢复功能和综合验收 | 用户能通过界面完成查询、审批、恢复和结果确认，形成操作手册 |

其中 Desktop 界面应该随各阶段同步增加，P4-10 主要负责整合和最终验收。

### 推荐执行顺序

```text
P4-01  正常交付与连续升级
  │
  ├── P4-02  归档中断恢复
  │      │
  │      └── P4-03  部分部署与迁移异常
  │             │
  │             └── P4-04  恢复计划与补偿
  │
  ├── P4-05  撤权、取消与停止
  │
  └── P4-06  资源与账本恢复
                 │
                 ▼
          P4-07  本机应急
                 │
                 ▼
          P4-08  备份与灾难恢复
                 │
                 ▼
          P4-09  工作流与 Agent 恢复
                 │
                 ▼
          P4-10  综合验收
```

P4-05、P4-06 可以与部分部署恢复并行开展。备份清单和恢复模式的设计也可以提前进行。

---

## 四、P4 中几个需要单独考虑的设计问题

### 1. 本机应急应该控制功能范围

目前应急配置仍然是：

```python
enabled: Literal[False] = False
```

见 [emergency_contracts.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/packages/contracts/p0/emergency_contracts.py#L11)。

现有 Remote Agent 已经能够检查本地维护标记，但还没有完整的管理员认证、应急执行和控制权交还流程。

建议第一版只支持两种操作。

- 重启指定服务。
- 切换到本机已经存在、经过验证且与当前数据库兼容的旧制品。

典型使用场景是 Hub 所在机器故障，而部署目标机仍然可以正常访问，管理员需要在目标机恢复应用服务。

暂时不需要提供：

- 任意 Shell 操作。
- 离线执行数据库迁移。
- 自动数据库降级。
- 修改密钥或运行配置。
- Agent 自主开启应急模式。

这些限制与目前的 [D04 本机应急设计](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/docs/design/04-release-deployment.md#L181) 一致。

### 2. 工作流升级需要重新确定范围

原 PLAN 中的 P4.4 包含旧版本兼容、历史格式升级和 `waiting_upgrade`。

但当前项目已经调整为开发阶段各组件同版配对、Hub 从空库安装。

实际代码中的工作流版本也是统一登记。

见 [version.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/workflow/version.py#L6)、[dispatch.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/workflow/dispatch.py#L19)。

我建议根据当前开发策略重新确定这一阶段的目标。

**P4 必须完成的内容：**

- 同版本崩溃恢复。
- 从旧备份恢复时的执行隔离。
- 能识别不兼容工作流并拒绝自动执行。
- 切换版本前停止接收新任务、核对在途操作。
- 证明升级前后的执行状态不会丢失或重复。

**可以暂缓的内容：**

- 任意历史版本升级到最新版。
- 多个历史版本 Worker 同时运行。
- 通用工作流历史转换框架。
- 无停机滚动升级。

这部分建议同步修订原计划与设计文档，避免为已经放弃的开发版兼容方式增加大量代码。

### 3. P4 必须覆盖 P3 新增的多 Agent 状态

当前多 Agent 已经具有完整的等待、消息和续接逻辑。

例如：

- [等待结果检查与续接](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/agent_runtime/operations.py#L247)
- [新 Run 入队及有效性检查](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/agent_runtime/registration.py#L194)
- [模型费用记录和补充核对](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/modules/agent_runtime/billing.py#L242)

这些已有能力应当直接复用。

P4 应增加跨故障恢复验证。

| 故障场景 | 正确恢复结果 |
|---|---|
| 前端 Agent 等待后端回复时 Hub 崩溃 | 等待条件保留，收到回复后继续 |
| 后端已经回复，但前端尚未创建新 Run | 恢复后只创建一次续接 Run |
| 一个 Agent 正在构建，另一个 Agent 正在开发 | 核对构建实际状态，不阻塞无关工作项 |
| 用户已经接管工作区时 Hub 故障 | 恢复后保留用户写入权 |
| 两份候选已经组合，但尚未正式验收 | 保留组合输入和验收进度 |
| Git 已完成合入，但 Hub 未记录结果 | 查询实际 Git 提交，避免重复合入 |
| 模型请求已发出，但响应丢失 | 保留原请求与未知费用，重新检查预算 |
| Task 已完成，但旧备份显示仍在运行 | 核对完成记录，禁止重新派发开发任务 |

这是结合 P3 当前实现后，原 P4 计划需要重点细化的部分。

---

## 五、P4 最终应该交付什么用户功能

从产品角度看，P4 完成后，CloudHelm 应当具备以下四组用户可以实际使用的功能。

### ① 部署故障处理

用户打开部署详情，可以看到：

- 期望部署版本。
- 各服务实际运行版本。
- 当前数据库版本。
- 已完成、失败和待核对的步骤。
- 当前受到影响的服务。
- 可以采取的恢复措施。

可以根据权限执行重新核对、申请恢复、批准补偿、取消部署等操作。

### ② 执行节点与资源恢复

用户可以查看：

- Runner 和 Remote Agent 的连接情况。
- 原操作是否还在执行。
- 哪些资源仍然被占用。
- 为什么无法继续调度。
- 需要重新登记还是重新核对执行器。

### ③ 备份与恢复管理

提供：

- Hub 控制面备份。
- 单项目业务数据备份。
- 备份完整性检查。
- 恢复点选择。
- 恢复影响说明。
- 恢复执行记录。
- 最近一次恢复演练结果。

需要分别确定允许丢失多少数据（RPO）和允许多长时间恢复（RTO），通过真实演练给出结果。现有资料中还没有可以直接采用的实测目标值。

### ④ 本机应急与控制权交还

在 Hub 不可用时，提前授权的目标机管理员能够通过本机入口执行有限恢复动作。

Hub 恢复连接后，双方核对实际运行情况，确认恢复结果，再交还普通部署控制权。

---

## 六、哪些内容不建议放进 P4

考虑到目前项目规模和毕业设计目标，我建议控制 P4 的范围。

| 内容 | 建议 |
|---|---|
| 多 Hub 自动故障转移 | 暂缓 |
| 多 DBOS Worker 高可用集群 | 暂缓 |
| PostgreSQL 主从自动切换 | 暂缓 |
| Kubernetes 部署与恢复 | 暂缓 |
| 通用任意数据库回滚 | 不纳入 |
| 完整历史版本兼容系统 | 暂缓 |
| 自动故障诊断 Agent | P5 |
| 业务持续监控、告警与通知升级 | P5 |
| Agent 自动发起线上修复任务 | P5 |
| 大规模性能与整机容量评估 | P6 |

优先保证当前已经选定的单 Hub、单 Worker、独立 Runner 和 Remote Agent 架构能够可靠恢复。

---

## 七、我最建议先做的第一项任务

具体来说，我会将 P4 的第一个实际开发目标定为：

### 在独立目标机上完成一次能够从故障中恢复的便签项目升级

直接复用 P09 已经验证过的便签索引迁移思路。

当前代码已经支持默认便签项目追加 `0003_notes_title`，见 [engineering_definition.py](https://github.com/ChaceQC/CloudHelm/blob/9a51e0c2655c53c56e812e3b0b9c8dae7033a861/services/dev-runner/engineering_definition.py#L113)。

建议按以下顺序开展后续工作。

1. 在新的隔离目标机部署使用 `0002` 的便签项目。
2. 写入几条用于检查的业务数据。
3. 使用已完成正式验收及合入的 `0003` 候选创建新 Release。
4. 完整执行一次正常升级，确认服务、数据及健康观察窗口。
5. 在独立的故障演练环境中模拟迁移已提交但响应丢失。
6. 验证原操作查询能够识别迁移已成功。
7. 模拟后端更新成功、前端创建失败。
8. 让 Desktop 准确展示部分更新的实际情况。
9. 通过获批恢复计划完成剩余服务更新。
10. 确认数据库没有重复迁移、数据没有丢失、环境可以继续部署下一版本。

这里需要重新准备满足 Release 创建条件的输入。P09 当前记录只执行到待审查，临时库也已经清理，不能直接将之前的验收报告当作现成的发布依据。

这个场景能够同时检验发布、部署、许可、数据库迁移、故障核对、恢复审批和桌面端交互，适合作为 P4 的第一条完整业务主线。

---

## 八、最终结论

原 PLAN 将 P4 概括为“可靠性与恢复完善”，方向仍然成立。但根据当前源码，我建议将它进一步明确为四个目标。

1. **部署能够恢复。** 部署中途失败后，能够查明实际状态并继续完成修复。
2. **执行能够停止。** 取消、撤权或失联后，能够确认真实进程状态，正确释放资源。
3. **平台能够还原。** Hub、数据库或执行账本损坏后，能够找回数据并重新建立执行关系。
4. **任务能够继续。** 恢复之后，已经完成的工作不会重复执行，尚未完成的 Agent 任务能够正确续接。

其中，**最优先的是补齐正常远端交付、非首次归档清理、部分部署恢复和撤权后的结果核对。** 这四项都有当前实现作为基础，也都有明确的实际缺口。

原计划的 25～40 人日估算建议暂时保留作历史参考，等正常独立交付跑通、恢复范围重新确定后再估算。

本次基于当前源码和已有验收记录进行了只读分析，两位子代理均使用 `gpt-6.3-astra / xhigh` 独立核查。未运行测试、未连接实际部署目标、未修改文件、未提交代码。上述代码缺口属于静态分析结论，尚未进行新的故障复现。
