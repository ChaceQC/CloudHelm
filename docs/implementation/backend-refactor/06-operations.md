# 监测、故障与修复

[返回总计划](README.md) · 前置 [AUTO-04](00-automation.md#auto-04) · 下一项 [AUTO-05](00-automation.md#auto-05) · 已完成（见[阶段 6 验证记录](../../acceptance/backend-refactor/phase-6.md)）

这一章的目标是让值班人员能够独立完成日常监测、日常维护和故障处置：探针不需要挂在开发任务下就能持续跑，很多线上问题通过改配置、重启或回滚就能恢复，只有确认必须改代码时才进入开发流程。

所有判断都以环境模块确认的线上信息为准——包括每个服务实际运行的版本、配置、部署来源、进行中的变更和观测时间。只要来源还没核对清楚，就直接指出哪些服务尚未确认，不拿最近的开发任务或部署计划硬顶。

```text
探针或容器连续异常 ──→ 新建事故（记录触发样本、受影响服务和线上版本来源）
                         │
                         ├── 通知、人工确认与超时升级（独立追踪，不改业务健康状态）
                         │
                         ├── 只读调查与日志排查（引用 RUN-03 会话，可发起多次）
                         ├── 服务重启 / 应用回滚 / 数据恢复（走 ENV 统一操作入口）
                         └── 确认需要改代码 ──→ 从线上实际提交创建修复任务
                                               ├── 仍未解决：以新处置 ID 发起补充修复
                                               └── 修复上线后：通过回合并单独带回主线
                         │
                         ▼
                监测模块重新观察 ──→ 连续通过恢复窗口 ──→ 确认恢复（resolved）
                                                             │
                                                             └── 再次达到失败阈值 ──→ 新建事故（previous_id 关联旧单）
```

## OPS-01 统一采样规则，修掉 90 秒探针永不告警的问题

前置 [AUTO-04](00-automation.md#auto-04)。监测模块先接收环境生效的版本与探针策略，再接管全部采样调度。

**改前问题**

- [ProbeSettings](../../../packages/contracts/operations/probes.py) 允许把采样间隔设在 15～3600 秒之间，但改前 [Worker](../../../services/hub-worker/runtime.py) 用 `* * * * *` 按整分钟跑维护任务，[采样派发](../../../modules/operations/sampling.py) 计算机外探针下次到期时又把上次观测时间截断到整分钟，导致 90 秒周期的探针实际上每 120 秒才采一次。
- [故障计算](../../../modules/operations/incidents.py) 里的 `_streak` 拿分钟级间隔直接和 90 秒比：120 秒大于 90 秒，每次都会被判成漏采，把连续失败次数重置回 1，永远达不到触发故障的阈值，恢复窗口也同样算不满。15～59 秒以及所有非整分钟间隔的探针都会踩中这个问题。
- 改前 Worker 的 `maintenance` 队列并发只有 1。如果有 20 个探针各自超时 5 秒，整条队列就会被卡住 100 秒，把排在后面的告警通知和其他环境的采样一起堵死。

**已落地改动**

1. 新增 `probe_schedules` 调度表，由监测模块统一维护每条启用策略的下次到期时间、样本序号和在途有效期，按策略修订与探针编号分序列管理。保留 [ProbeSettings](../../../packages/contracts/operations/probes.py) 15～3600 秒的配置范围，机外采样按秒计算到期并改为每 5 秒触发一次（`*/5 * * * * *`），删掉截断到整分钟的换算代码。
2. 采样派发和连续性判断共用同一份计划时间（`scheduled_at`），另外保存实际观测时间（`observed_at`）和接收时间（`received_at`），作业同时携带有效期 `expires_at` 并在过期时自动跳过。试跑只反馈探针配置是否可用，不计入正式样本序列；确实漏采时标记缺口原因（`gap_reason`）并断开连续计数，不补造样本。
3. [运维工作流](../../../modules/operations/workflows.py) 将机外探针独立到 `external_probes` 队列（默认并发 4，可用 `CLOUDHELM_WORKER_PROBE_CONCURRENCY` 调至 1～16），由定时任务 `cloudhelm-external-probe-v1` 按环境领取批次并入队无绑定临时工作流 `operations.external_probe_batch.v1` 并发执行，与通知和维护队列隔离。机内探针由 Remote Agent 后台按环境并发执行并自动跳过过期作业。
4. 同步调整 [探针配置界面](../../../apps/desktop/src/components/EnvironmentProbes.tsx)，分别展示最后观测时间、下次计划采样时间、连续漏采次数和漏采原因（区分节点失联、采样器异常与业务探测失败）。

**怎么验证**

- 用可控测试时钟分别配置 15 秒、60 秒、90 秒周期和连续失败 3 次：在 0、90、180 秒连续采集同一原因的失败样本，确认第 3 次准确创建故障单，恢复窗口也能按同样间隔顺利走满。
- 覆盖关键异常路径：中间漏采一次（连续计数按缺口断开）、重复上报同一序号（只记一次）、停用策略、更换执行器；让某个环境的探针持续超时，确认另一个环境的采样、告警通知和维护操作领取不受阻塞。
- 重启 Worker 后，确认系统读取上次登记的样本序号和到期时间，缺失时段保持未知状态，新样本从实际采集时间继续计算，且能分别查出节点失联、服务探测失败和采样器自身错误。

## OPS-02 分开告警分组、一次事故与恢复条件，修掉复发不告警的问题

前置 OPS-01。涉及 [Incident 定义](../../../packages/contracts/operations/incidents.py)、[事故表](../../../modules/operations/tables.py)、[故障判断](../../../modules/operations/incidents.py)、[保存入口](../../../modules/operations/incident_store.py) 和 [详情查询](../../../modules/operations/queries.py)。

**改前问题**

- 事故连续通过恢复窗口进入 `resolved`、但还没人工关闭时，如果线上故障再次出现，改前 [故障判断](../../../modules/operations/incidents.py) 会走 `reopened` 复用原事故单。但 [保存入口](../../../modules/operations/incident_store.py) 只在 `change == "opened"` 时才派发自动调查，通知队列也只认 `opened`、`resolved`、`closed` 而直接跳过 `reopened`，再加上旧的人工确认和去重键仍绑在原单上。结果值班人员只收到上次的“已恢复”通知，故障复发时既没通知也没调查。
- 改前事故记录里没有固化创建故障单时确认的线上来源，[详情查询](../../../modules/operations/queries.py) 在展示关联部署时按 `created_at <= opened_at` 去猜最近一次部署编号，遇到中途失败或混合版本就会对错记录。

**已落地改动**

1. 用 `group_key` 归类同环境、同监测对象和同类原因的信号，容器异常按受影响服务拆分（`container:<service>:service_not_running`）。一次持续故障对应唯一的 `incident_id`，后续重复信号只更新最后观测时间与影响范围。建单时直接把触发样本引用（`trigger_sample`）、受影响服务和当时环境模块确认的版本来源（`live_source`）写入事故记录。
2. 观察期内再次失败的，留在原事故单继续处理；一旦满足恢复条件进入 `resolved`，之后再次触发失败阈值时，哪怕旧单尚未人工关闭，也直接新建一条事故并用 `previous_id` 关联前一次事故。删掉把 `resolved` 改回 `investigating` 的路径，旧事故的确认、调查、费用和修复任务留在原单供追溯。
3. 故障模块在同一个短事务里写入状态变化、同步事件、需要发送的通知和自动调查入队记录。[详情查询](../../../modules/operations/queries.py) 直接读取建单时存下的来源（`incident_live_source`），与环境当前实际运行态（`current_runtime`）分开展示，删掉按 `created_at <= opened_at` 猜部署编号的逻辑。
4. 明确影响恢复判断的受影响服务和必需信号：从故障发生或处置完成里较晚的时间点开始算观察窗口，连续成功次数和观察时长都满足、现场已核对、且关联变更结果明确后，才确认恢复。无探针环境按现有容器和版本核对判断，并在界面标明缺少业务探针；关闭支持人工关闭和项目策略开关 `auto_close_resolved_incidents`。

**怎么验证**

- A 版 `api` 故障在恢复观察期内再次失败仍留在原单；确认 `resolved` 后再次连续失败，确认创建了新的 `incident_id`、`previous_id` 指向旧单，且自动触发新的通知与调查；B 版后台服务出故障时，不复用 A 版 `api` 的影响描述和历史记录。
- 重复上报同一条观测只登记一次；仅重启或部署成功不会直接关闭事故。
- 观测数据过期时保留最后一次确认结果和缺失信号，暂停恢复判断；进程重启后从已保存的样本继续计算观察窗口，不拿重启时间推断业务已经恢复。

## OPS-03 让通知、人工确认和升级分别可查

前置 OPS-02。沿用现有的 [notification_outbox](../../../modules/operations/tables.py)、[通知派发](../../../modules/operations/notifications.py) 和 [发送适配](../../../modules/operations/webhook.py)，不另建第二套通知库。

**改前问题**

- 改前 `notification_outbox` 用单行覆盖的方式记录发送状态，既没有把每次发送尝试、静默或冷却原因、送达与超时升级过程分别留痕，也没有在界面里把“已送达”“已确认”和“业务尚未恢复”拆开展示。
- 投递超时进入 `unknown` 后，改前 [通知派发](../../../modules/operations/notifications.py) 缺少按原通知 ID 向渠道回查结果的步骤，只能继续重发或判失败；加上按 `(incident_id, change, channel_id)` 去重并受旧单确认状态影响，故障复发时容易被旧确认挡住提醒。

**已落地改动**

1. 事故状态变化时在事务内产生通知请求（涵盖 `opened`、`escalated`、`resolved`、`closed` 与 `remediation_stopped`），通知模块按“事故 + 通知类型 + 渠道”去重，记录策略版本、接收对象、静默状态和冷却/停发原因（`suppression_reason`）。渠道凭据只存引用，日志、事件和诊断记录里只保留脱敏标识。
2. 新增 `notification_attempts` 单独记录每次发送、回查与人工核对尝试，通知派发移至独立 `notifications` 队列（并发 2，每 15 秒触发 `cloudhelm-notifications-v1`）。送达后仍独立判断是否超时未确认；支持单条与事故级人工确认，确认只停止该事故的后续升级，不改变业务健康状态。业务恢复后停止重发过时的旧告警，但保留恢复通知。
3. 同步更新 [故障详情页](../../../apps/desktop/src/components/IncidentDetailPane.tsx)，拆开展示人工确认状态、业务恢复状态和各渠道逐次尝试日志。新事故按当前策略重新计算静默期和冷却期，旧事故的确认不会抑制新事故的提醒。
4. 实际网络请求放到数据库事务之外执行。投递超时或结果不明时保持 `unknown`，支持回查的 `webhook` 渠道先按原通知 ID 发起状态回查；无法自动确认时提供 `reconcile_notification` 人工核对入口（`confirmed_delivered`、`mark_failed`、`retry_query`），不把“请求已发出”当成“已送达”。

**怎么验证**

- 用隔离的本地接收端依次模拟：首次失败后重试送达、送达后超时未确认触发升级、人工确认后停止升级但业务仍未恢复、恢复后停发旧告警并送出恢复通知、冷却期外复发产生新事故并正常收到提醒。核对事故记录、通知记录和接收端收到的次数，再另行核实真实渠道送达。
- 模拟网络超时和响应丢失，确认不会在数据库事务内阻塞连接，也不会把状态不明的投递记成已送达。

## OPS-04 让调查、日常维护和代码修复分别推进

前置 OPS-03。

**改前问题**

- 改前 [调查记录表](../../../modules/operations/investigation_tables.py) 和 [修复任务表](../../../modules/operations/repair_tables.py) 都直接用 `incident_id` 当主键，导致一次事故只能挂一次调查、建一个修复任务，无法在同一事故下补充调查或发起二次修复。
- 改前 [快速修复](../../../modules/operations/repair.py) 还会顺着 `original_task_id` 读取原开发任务的声明；如果线上运行的是导入代码构建、从未经过 AI 开发的 Release，连修复任务都建不出来。

**已落地改动**

1. 新增 [处置表](../../../modules/operations/response_tables.py)（`incident_responses`、`incident_remediation_states`）、[调查轮次表](../../../modules/operations/investigation_tables.py)（`incident_investigation_runs`）并将 `incident_repairs` 改为按独立 `response_id` 主键记录每次处置。处置记录挂在对应事故下面，保存发起人、来源（`manual`/`automatic`）、时间、依据的观测、处置类型和结果引用；[处置查询](../../../modules/operations/responses.py)与 `GET .../responses` 按时间列出各次处置，实时状态直接从各自负责的模块查询。
2. 改造 [线上修复来源](../../../modules/operations/repair_live.py) 和 [任务输入创建](../../../modules/operations/repair_source.py)，直接消费环境模块确认的线上服务版本、Release 里记录的仓库与提交以及当前项目策略。执行前重新核对现场；遇到混合版本时通过 `GET .../repair-source?services=` 与 `target_services` 按受影响服务选定归属同一 Release 的来源，来源不明或跨版本时直接拦截。
3. 彻底删掉读取 `original_task_id` 原任务声明和按事故编号单条复用的限制，让从未用 AI 开发的 Release 也能正常发起修复：按当前项目配置与线上提交的 `cloudhelm.project.json` 确定预算、权限、验收资产和写入范围，通过开发模块创建维护分支与修复任务。重复提交同一次处置返回原任务，主动发起补充修复时新建 `response_id`，并通过 `GET .../repairs` 与 `GET .../priority?task_id=` 支持多修复任务管理。
4. 修复代码走正常的集成、发布和部署流程上线，完成后由监测模块重新观察、故障模块独立判断恢复。需要把修复带回主线时，通过 [回合并入口](../../../modules/operations/backmerge.py)（`create_backmerge`）单独创建回合并任务，避免把未完成的主线改动带进修复版本。同步更新 [修复接口](../../../services/hub-api/routes_repair.py) 和 [桌面修复面板](../../../apps/desktop/src/components/IncidentRepair.tsx)。

**怎么验证**

- 搭建线上运行版本 A、主线已推进到版本 B 的环境：触发事故后依次做只读调查和重启，确认未恢复后再从 A 创建修复任务，核对修复分支起点、构建提交、部署版本和恢复观察窗口。
- 重点验证边界场景：对从未经过 AI 开发的 Release 发起修复；重复提交同一修复处置只产生一个任务；主动发起一次补充修复确认生成新处置 ID 且旧记录仍可查；核对主线 B 上的独立改动没有进入修复版本，回合并任务单独留痕。
- 异常与恢复场景：权限被撤销或线上来源变化时，停止后续写操作并给出差异；Git、重启或部署结果不明时按原操作核对，不叠加发起冲突处置；模型不可用时，采样、告警和已授权的日常维护照常可用。

### 联验保留的证据

每轮运维联验保留一份对照记录，覆盖测试项目、环境、Git 提交、Release、观测样本、事故、各次处置及对应操作 ID，并附上通知尝试和恢复窗口的带时区 UTC 时间线。记录里分别标明模拟响应、真实节点执行和人工操作，不包含密钥或敏感请求正文。
