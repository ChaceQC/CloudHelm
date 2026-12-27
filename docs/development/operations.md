# 持续监控、故障处理与修复交付

本手册覆盖任意多服务项目上线后的运行监控、日志与指标查询、告警通知、故障调查、按服务重启、版本回滚、修复交付及应急资源控制。

## 查看当前环境与健康状态

在 Windows Desktop 侧边栏打开「发布与环境」，选择目标环境卡片进入详情（也可从「故障」页直接跳回对应环境）。查看环境和故障信息需要当前项目的 `resource.read` 权限。

环境详情按以下顺序核对运行状况：

1. **节点心跳**：Hub 只读取当前登记执行器的上报，按节点 UTC 采样时间判断是否在最近 60 秒内。超过 60 秒视为上报过期，仍可查看历史记录。
2. **各服务容器状态**：对照当前生效部署计划的容器清单、配置修订、镜像摘要与数据库迁移版本（无库项目为空）。尚未核清状态时显示「待核对」。
3. **探针覆盖与结果**：每个命名探针分别显示最近结果、耗时、覆盖状态（`current` / `stale` / `missing`）、最后观测时间、下次计划采样时间（`next_scheduled_at`）、上次成功时间以及漏采原因（`gap_reason`）与连续漏采次数。系统把节点失联（`node_unreachable`）、采样器异常（`sampler_error`）与业务探测失败分开展示；机内通过但机外失败时，优先排查外部入口与转发链路。
4. **版本核对（漂移检测）**：分别标识正常一致（`matched`）、部署进行中（`planned`）、已知部分应用（`partial`）和计划外变化（`unexpected`）。

## 配置通用多探针与零端口监控

同一环境可按 `probe_key` 配置多条命名探针，覆盖项目内的任意服务与端口，支持 4 种探测来源：`internal_http`、`external_http`、`internal_tcp`、`external_tcp`。项目管理者（`project.manage`）可在环境详情的「日志与监控」页签保存、试跑或删除探针策略。契约定义见 [probes.py](../../packages/contracts/operations/probes.py)。

| 参数 | 规则说明 |
| --- | --- |
| `probe_key` / `service` / `port` | 探针唯一标识、目标 Compose 服务名和容器/服务端口（1～65535） |
| `source` / `kind` | 机内 HTTP/TCP 由目标机 Remote Agent 领取后在后台按环境并发执行；机外 HTTP/TCP 由 Hub Worker 的独立 `external_probes` 队列分环境并发执行，单次试跑由 Hub API 直接执行 |
| HTTP 检查项 | 支持 `GET` / `HEAD`、自定义 `headers`（最多 16 个）、`expected_statuses`（最多 16 个状态码）、`body_contains` 与 `json_assertions`（最多 16 条点路径精确匹配）。不跟随重定向，单次响应体上限 64 KiB |
| TCP 检查项 | 检查目标端口连通性，结果区分 `ok`、`tcp_refused`、`timeout`、`unreachable`；不接受 HTTP 专属字段 |
| `external_url` | 仅机外探针必填（`http://`/`https://` 或 `tcp://`），保存和执行前均校验 SSRF，拒绝云元数据地址、内嵌凭据和非法协议 |
| 秒级调度与并发 | `probe_schedules` 按秒维护每条探针的下次到期时间、样本序号与在途有效期，覆盖 15～3600 秒任意周期（含 15 秒、90 秒等非整分钟间隔）；超时 `timeout_seconds` 为 1～30 秒。机外定时任务 `cloudhelm-external-probe-v1` 每 5 秒触发，分环境入队临时工作流 `operations.external_probe_batch.v1` 并发执行（默认并发 4，可用 `CLOUDHELM_WORKER_PROBE_CONCURRENCY` 设为 1～16），避免慢探针阻塞通知或其他环境采样 |
| 缺口与过期处理 | 作业携带计划时间 `scheduled_at` 与有效期 `expires_at`，过期作业自动跳过。确实漏采时在样本和调度记录中标出原因（`missed_window`、`node_unreachable`、`sampler_error`、`worker_restart`、`executor_changed`、`policy_disabled`、`expired`）并断开连续计数，不补造样本 |
| 告警与恢复阈值 | 连续失败 `failure_threshold` 为 1～10 次触发告警；持续成功窗口 `recovery_seconds` 为 15～3600 秒且不得小于 `interval_seconds` |
| 试跑与停用 | 试跑不参与故障判断和正式样本序列；机内试跑由节点下次轮询领取，超过 120 秒未返回即过期。删除探针通过写入 `enabled=false` 新修订逻辑停用，保留历史样本 |

**零端口与无探针服务监控**：对于后台任务（Worker）或未配置 HTTP/TCP 探针的服务，Remote Agent 仍会持续上报全部服务容器状态。只要必需长驻服务未处于 `running`（初始化服务允许 `completed` 或 `running`），Hub 会按受影响服务拆分独立分组（`container:<service>:service_not_running`）创建 `source="container"` 故障单；检测到计划外镜像或配置变化时创建 `source="drift"` 故障单。无探针环境在容器恢复运行、近 60 秒上报有效且版本核对为 `matched` 后判定恢复，并在详情页提示未配置业务探针。

## 查看运行日志与资源指标

在环境详情的「日志与监控」页签，可选择任意已部署服务查看实时日志流或历史证据窗口（需 `resource.read`）。相关契约见 [evidence.py](../../packages/contracts/operations/evidence.py)。

| 数据类别 | 采集与保留规则 |
| --- | --- |
| 容器日志批次 | Remote Agent 按完整 30 秒时段采集 `stdout`、`stderr` 与 `tty` 真实输出，每服务每批最多 256 行、单行最多 2048 字符。保留完整报错堆栈，同时对 `Authorization`、连接串密码、API Key 等敏感文本做二次脱敏，统一替换为 `[REDACTED]` |
| 保留周期 | 脱敏日志保留最近 2 小时；服务与探针指标近 24 小时按 60 秒聚合，此前按 300 秒聚合，共保留 7 天 |
| 指标读法 | 容器状态取时段内末次上报，CPU（毫核）、内存（字节）和探针耗时取峰值，探针失败次数按段累加；缺失采集或新容器未满两次读数时标记 `gap=true` |
| 历史窗口查询 | `GET /api/projects/{project_id}/environments/{binding_id}/evidence/{service}/{minutes}/{end_epoch}`，向前查 1～120 分钟（`end_epoch=0` 查最新），单次最多 1000 行（1 MiB）日志与 100 条事件 |
| 尾部与实时日志流 | `GET /api/projects/{project_id}/environments/{binding_id}/services/{service}/logs?tail=200&follow=false&level=...&stream=...`。`follow=false` 返回 JSON 尾部；`follow=true` 建立 SSE 实时流（推送 `log`、`heartbeat`、`end` 事件，单连接最长 300 秒，可按日志级别和输出流过滤） |

## 配置告警渠道与通知策略

项目管理者可在环境设置中登记多个告警渠道并绑定通知策略，契约见 [incidents.py](../../packages/contracts/operations/incidents.py)。

1. **登记通知渠道**：支持 `webhook`、`slack`、`feishu`、`dingtalk`、`wecom`、`email_smtp` 六种类型。
   - HTTP 类渠道支持 `signing_mode`（`none`、`hmac_sha256`、`feishu_v2`、`dingtalk_v2`）和自定义认证头 `auth_header_name`；通用 `webhook` 请求附带 `Idempotency-Key`、`X-CloudHelm-Delivery-Id`，启用 HMAC 时附带 `X-CloudHelm-Signature-256`。
   - 渠道密钥（Webhook Secret、签名密钥或 SMTP 密码）经 `CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE`（未设置时依次回退 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE`、`CLOUDHELM_MODEL_SECRET_KEY_FILE`）加密存储在独立密文表，`cloudhelm_api` 数据库角色无权读取明文或密文列，仅 Worker 投递前解密。
   - 保存后可调用测试接口 `POST .../notification-channels/{channel_id}/test` 验证连通性。
2. **保存通知策略**：填写不同的主接收人 `recipient_id` 与备用接收人 `backup_id`、发送超时 `delivery_seconds`（60～3600 秒）、人工确认时限 `ack_seconds`（60～86400 秒）、重试间隔 `retry_seconds`（60～3600 秒）、冷却时间 `cooldown_seconds`（0～86400 秒）、可选 UTC 静默截止时间 `silence_until` 及绑定的 `channel_ids`（最多 16 个）。
3. **投递、尝试留痕与不明状态核对**：
   - 后台由独立 `notifications` 队列（并发 2）的定时任务 `cloudhelm-notifications-v1` 每 15 秒处理到期通知，所有外发与回查网络请求都在数据库事务外执行。
   - 通知事件覆盖 `opened`、`escalated`、`resolved`、`closed` 与 `remediation_stopped`（自动处置停止告警）。通知附带的业务摘要（如自动处置停止原因）保存在独立字段 `message_detail`，失败重试或回查改写 `last_detail` 不会冲掉原始摘要。每次发送、状态回查和人工核对都在 `notification_attempts` 单独记录时间、类型、结果、状态码与操作人；命中静默、冷却、停用渠道、已确认或已恢复而停发的通知直接写入枚举字段 `suppression_reason`。
   - 投递超时或响应丢失时保持 `unknown`（送达情况未知），不会默认标为已送达。支持回查的 `webhook` 渠道先按原 `notification_id` 发起状态回查（`GET` 带 `delivery_id` 参数与 `X-CloudHelm-Query: status` 请求头）；无法自动确认时转为待人工核对，由值班人员通过 `POST .../actions`（`action="reconcile_notification"`）提交 `confirmed_delivered`、`mark_failed`（按策略触发升级）或 `retry_query`。
4. **人工确认、升级与独立重算**：
   - 值班人员可按单条已送达通知确认，也可不传 `notification_id` 执行事故级确认。人工确认只停止该事故后续告警重发与升级，不改变业务恢复状态。
   - 发送失败、人工标为失败或送达后超过 `ack_seconds` 无人确认时，自动向 `backup_id` 发送升级通知（`escalated`）。
   - 复发新建的事故按当前通知策略重新计算静默期与冷却期，旧事故的人工确认不会屏蔽新事故提醒。

## 故障处置、多轮调查与自动处置

在桌面端侧边栏点击「故障」进入项目故障中心（或在「工作台」点击待处理的故障卡片）。故障列表支持按「全部 / 活跃 / 观察中 / 已关闭」分页筛选，由 `sync-r1` 事件流驱动自动刷新。

### 事故分组、复发与恢复判断

- **分组与建单来源**：探针故障按来源、探针标识与失败原因分组，容器故障按单个服务分组。建单时固化触发样本（`trigger_sample`）和当时确认的线上版本来源（`incident_live_source`），详情页将其与环境当前实际运行态（`current_runtime`）分开展示。
- **观察期与复发新建**：故障处于观察期（`observing`）时若再次失败，留在原事故单退回 `investigating`；一旦通过恢复窗口进入 `resolved`，之后再次达到失败阈值（无论旧单是否关闭）都会新建一条事故单并用 `previous_id` 关联旧单，重新触发通知与自动调查。
- **恢复窗口与关闭**：恢复观察从故障发生或处置完成（重启、部署、恢复）中较晚的时间点起算。所有必需信号满足连续成功次数和恢复时长、无未核实变更与采样缺口后进入 `resolved`。若项目设置开启 `auto_close_resolved_incidents`，恢复后自动关闭；否则由有 `incident.respond` 权限的用户手动关闭。未配置业务探针的环境会在详情页给出明确提示。

### 统一处置时间线与多轮只读 AI 调查

- **统一处置时间线（`responses`）**：调查、重启、回滚、数据恢复、代码修复和回合并均分配独立 `response_id` 并写入 `incident_responses`。通过 `GET .../responses` 和事故详情按时间列出各次处置，实时状态由各自负责模块查询返回。
- **预设诊断**：故障创建时，Hub 先按当时探针、版本和容器状态生成规则诊断 `DiagnosisReport`，不消耗模型额度。
- **多轮独立只读 AI 调查**：故障调查独立于开发 `Task`，直接绑定 `incident_id`，每轮运行独立记录在 `incident_investigation_runs`（见 [investigation.py](../../packages/contracts/operations/investigation.py)）。
  - 项目配置了调查预算且启用 `investigate` 时，每起新故障最多自动排队 1 轮只读调查；故障处于 `investigating` 或 `observing` 且当前线上版本可核实时，具备 `resource.read` 与 `incident.respond` 权限的用户可随时在原预算内发起新一轮调查。
  - 运维 Agent 使用 `operations-tools-r2` 只读工具集（`incident_read`、`incident_version`、`incident_evidence`），每次查单个服务 15 分钟窗口（截止取当前时间与诊断生成后 5 分钟较早者），最多返回最近 12 行日志、12 条事件和 30 条指标。
  - 调查完成后，Agent 可在结构化结果中提出 `request_restart`、`request_rollback` 或 `request_repair` 建议，Agent 无权直接重启容器、修改代码或批准部署。

### 故障自动处置（`AUTO-05`）

项目可在「设置 → 基本与自动化」的 `delivery_policy.incident_actions` 中勾选允许自动执行的处置动作（`investigate`、`restart`、`rollback`、`repair`）。除只读调查外，自动重启、自动回滚和自动修复必须同时满足目标环境的有效预授权（取项目策略与环境预授权的交集）。

- **编排与次数上限**：自动调查完成后（或模型不可用时按预设诊断降级），系统入队 `incident.auto_remediate` 并在 `incident_remediation_states` 记录进度与限额。每起事故的自动重启、自动回滚和自动修复**各自最多执行 1 次**。
- **各动作安全边界**：
  - **自动重启**：按受影响服务申请预授权重启，自动排除数据库和初始化服务。如果受影响服务全属于数据库或初始化服务、无法自动重启，系统会记下跳过记录，并继续按 `restart -> rollback -> repair` 顺位检查策略与预授权是否允许自动回滚或自动修复，只有在没有可用降级动作时才停手告警。
  - **自动回滚**：走统一回滚计划与数据库迁移兼容检查；若缺少可回滚版本、缺少环境配置、存在未确认的迁移风险或超出预授权，立即停下等待人工处理。
  - **自动修复**：从核实的线上提交创建修复任务并继承本起事故的剩余修复预算和返工次数上限（`max_auto_rework_attempts`），不重置限额，也不代填人工告警确认。
- **暂停与超限停手告警**：遇到本机应急模式、结果不明的数据恢复、监测断连或冲突操作时暂停自动写入；本机应急和覆盖业务数据的恢复始终仅走人工审批。达到动作次数上限、返工上限、修复预算耗尽、存在未结算模型费用或缺少授权时，系统停止自动处置并向告警渠道发送 `remediation_stopped` 通知，列出停止原因和已尝试动作，交由值班人员接手。

## 按服务重启、版本回滚与修复交付

处置权限按职责拆分：环境服务重启、在线备份与数据恢复使用独立权限 `maintenance.request`（申请）与 `maintenance.approve`（审批）；事故关联的修复任务、优先排队与应急预算使用 `incident.request` 与 `incident.approve`；批准版本上线或回滚部署需要 `deployment.approve`。

### 按原镜像重启指定服务

支持在任意时刻（无需存在活跃故障）对环境内 1～16 个已部署常驻服务按原镜像重启，自动排除初始化服务，兼容有数据库和无数据库项目（契约见 [restart.py](../../packages/contracts/maintenance/restart.py)，接口挂载在 `/api/projects/{project_id}/environments/{binding_id}/restarts*`）。

1. 环境无未核清的部署或维护操作时，提交 `POST /api/projects/{project_id}/environments/{binding_id}/restarts`（传 `services` 及可选 `incident_id`），生成 10 分钟有效的重启计划。
2. 环境预授权包含 `restart` 且范围匹配时可自动审批；否则由具备 `maintenance.approve` 权限的审批人核对目标机、环境修订、逐服务实际版本来源与镜像摘要后，调用 `POST .../restarts/{operation_id}/approve` 提交 `plan_digest` 签发许可，或通过 `POST .../restarts/quick-approve` 一步申请并批准。
3. 请求响应丢失时，沿用原 `operation_id` 刷新查询状态（`approved` / `issued` / `unknown`），不要重复发起重启。节点校验容器身份、镜像未变及重启前后启动时间变化后回报 `succeeded`；关联故障时，重启成功不会自动关闭故障。

### 常规版本回滚

无需紧急修复代码时，可在环境详情的「备份与回滚」或调用交付路由 `POST /api/projects/{project_id}/environments/{binding_id}/rollbacks`（需 `project.manage`）回滚至历史成功部署（`target_deployment_id`）或指定 Release（`target_release_id`）。

- 应用回滚与正常部署、中断恢复共用同一套配置解析、计划生成和校验逻辑，缺参数或密钥时返回 `config_needed`。
- 应用回滚不动业务数据库。Hub 核对线上当前数据库版本与目标 Release 的迁移链：缺少库版本或迁移链不兼容时直接返回 409；若目标版本迁移较旧但链前缀兼容，首次请求返回 `outcome="migration_risk_confirmation_required"`（HTTP 200）并说明风险。
- 建议先按[备份与恢复](backup.md)创建在线备份，再勾选确认（`acknowledge_migration_risk=true`）重新提交。Hub 将通过标准 `create_plan` 生成跳过前向 `database_migrate` 步骤的只读 `DeploymentPlan`，走常规部署审批和执行流程上线。

### 从线上版本创建修复任务

修复任务直接依据环境确认的线上版本、Release 记录和当前项目配置创建，不再依赖原开发任务（`original_task_id`）。从已有源码导入构建发布、从未经过 AI 开发的 Release 同样可以直接发起修复。

1. 故障处于 `investigating` 或 `observing` 时，调用 `GET .../repair-source` 核对当前线上各服务镜像、配置、数据库版本与源码提交（无库项目或服务已停机也可核对来源部署与提交）。环境处于混合版本时，传入 `?services=`（提交时传 `target_services`）按受影响服务选定归属同一 Release 的修复范围；来源未核实或所选服务跨多个 Release 时直接拦截。
2. 填写复现步骤和预期结果的 `acceptance_criteria`，提交 `POST .../repair`（或用 `POST .../repair/quick-start` 补齐人工认领与告警确认并立即启动修复）。Hub 按线上提交的 `cloudhelm.project.json` 与项目策略生成任务输入，在托管仓库创建 `refs/heads/cloudhelm/repair-...` 维护分支，保留主分支尚未发布的改动。
3. 同一故障支持发起多次或补充修复：重复提交同一幂等请求返回原任务，主动发起补充修复会分配新的 `response_id` 与维护分支，完整保留历史记录（可通过 `GET .../repairs` 和 `GET .../repair-progress` 查看全部列表）。
4. 修复任务在维护分支完成开发、验收、审查与[合并队列](merge-queue.md)合入后，Hub 自动基于主分支最新提交创建独立的回合并草稿（不阻塞故障关闭）。
5. 按[归档交付说明](delivery.md)对维护分支的合入提交完成发布验证、生成 Release 并审批上线。上线健康检查通过后，`GET .../repair-progress` 会显示修复版本与部署时间，待环境持续通过恢复窗口后确认恢复。

## 优先排队与应急预算

在故障详情的「关联与预算」页签（对应 `/priority` 与 `/budgets` 接口），可查看项目合并队首及共享构建主机的实时占用情况；同一故障存在多条修复任务时，可按具体修复任务切换查看和审批（`GET .../priority?task_id=...`）：

- **优先排队**：审批人（`incident.approve`）填写目标 `task_id`、理由和 1～30 分钟有效期，批准该修复任务优先进入 `engineering` 与 `validation` 队列。优先权只影响后续就绪作业，不打断正在运行的任务，也不改变项目合并队列顺序；同一普通队首最多被越过 2 次。
- **应急预算**：申请人（`incident.request`）针对具体修复任务提交与任务同币种的正数金额、截止时间和理由，由审批人批准或拒绝。普通额度耗尽时，单次模型请求选用最早到期且能覆盖预留额的有效应急预算；故障恢复或预算过期后停止新增支出。

## 核心接口汇总

以下路径均挂载在 `/api/projects/{project_id}` 下，所有写操作（`POST`）需带 `Idempotency-Key`（通知渠道增删测接口除外）。

| 路径 | 方法与用途 |
| --- | --- |
| `/environments/{binding_id}/probes` | `GET` 查全部命名探针（含下次计划时间与漏采原因）及版本漂移；`POST` 保存新版本策略 |
| `/environments/{binding_id}/probes/{probe_key}/delete` | `POST` 逻辑停用指定探针 |
| `/environments/{binding_id}/probes/trials` | `POST` 提交一次探针试跑（返回 202） |
| `/environments/{binding_id}/evidence/{service}/{minutes}/{end_epoch}` | `GET` 查询服务历史脱敏日志、事件与指标窗口 |
| `/environments/{binding_id}/services/{service}/logs` | `GET` 查询脱敏日志尾部或建立实时 SSE 日志流（`follow=true`） |
| `/environments/{binding_id}/notification-channels` | `GET`/`POST` 管理通知渠道；`.../{channel_id}/test` 与 `/delete` 测试或删除渠道 |
| `/environments/{binding_id}/notification-policy` | `GET`/`POST` 查看或保存环境通知策略 |
| `/environments/{binding_id}/rollbacks` | `POST` 生成常规版本回滚部署计划（归属交付路由，含统一校验与数据库迁移兼容检查） |
| `/environments/{binding_id}/restarts` | `GET`/`POST` 查或申请环境常驻服务重启（可按 `incident_id` 关联或筛选）；`.../{operation_id}/approve` 或 `/quick-approve` 审批 |
| `/incidents`、`/incidents/{incident_id}` | `GET` 查询项目故障列表与单条详情（含建单来源、当前运行态、处置时间线与自动处置进度） |
| `/incidents/{incident_id}/responses` | `GET` 查询故障关联的全部处置记录及各负责模块实时状态 |
| `/incidents/{incident_id}/actions` | `POST` 执行 `claim`、`acknowledge`（单条或事故级确认）、`reconcile_notification`（人工核对不明状态通知）或 `close` |
| `/incidents/{incident_id}/investigation` | `GET` 查预设诊断与多轮调查记录；`POST` 启动新一轮独立只读调查（202） |
| `/incidents/{incident_id}/repair-source` | `GET` 核对线上版本来源（混合版本可传 `?services=` 指定目标服务） |
| `/incidents/{incident_id}/repair`、`/repairs`、`/repair-progress` | `GET /repair` 查最新修复、`GET /repairs` 查全部修复、`GET /repair-progress` 查修复与回合并进度；`POST /repair` 或 `/repair/quick-start` 创建或补充修复任务 |
| `/incidents/{incident_id}/priority`、`/budgets` | `GET /priority` 支持 `?task_id=` 按修复任务查队列与占用；管理优先排队与应急预算（审批走 `/budgets/{budget_id}/decision`） |

## 自动验证命令

在 WSL `Ubuntu-24.04` 仓库根目录，使用隔离临时数据库和 Docker 运行现行运维集成与端到端测试（运行结束后自动清理容器、网络、卷与临时目录）：

```bash
# 高频业务表与 DBOS 历史工作流保留窗口清理、禁止重启降级链及通知摘要重试验证
uv run --locked --offline --no-sync python -B -m tests.integration.operations.retention

# 阶段 6 运维专项集成验证：秒级探针调度与漏采隔离、事故分组与复发新建、通知留痕与回查/核对、多轮调查与多次修复及 AUTO-05 自动处置
uv run --locked --offline --no-sync python -B -m tests.integration.operations.phase6_operations

# 独立故障调查、自动触发、人工重试与费用核对
uv run --locked --offline --no-sync python -B -m tests.integration.operations.incident_investigation

# 通用多服务多探针、零端口容器故障、多渠道告警、实时脱敏日志、重启、回滚、备份与本机应急全链路验证
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_monitoring
```

更多检查与测试入口见[日常检查与测试命令](checks.md)。
