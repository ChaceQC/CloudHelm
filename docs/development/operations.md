# 持续监控、故障处理与修复交付

本手册覆盖任意多服务项目上线后的运行监控、日志与指标查询、告警通知、故障调查、按服务重启、版本回滚、修复交付及应急资源控制。

## 查看当前环境与健康状态

在 Windows Desktop 侧边栏打开「发布与环境」，选择目标环境卡片进入详情（也可从「故障」页直接跳回对应环境）。查看环境和故障信息需要当前项目的 `resource.read` 权限。

环境详情按以下顺序核对运行状况：

1. **节点心跳**：Hub 只读取当前登记执行器的上报，按节点 UTC 采样时间判断是否在最近 60 秒内。超过 60 秒视为上报过期，仍可查看历史记录。
2. **各服务容器状态**：对照当前生效部署计划的容器清单、配置修订、镜像摘要与数据库迁移版本（无库项目为空）。尚未核清状态时显示「待核对」。
3. **探针覆盖与结果**：每个命名探针分别显示最近结果、耗时、覆盖状态（`current` / `stale` / `missing`）和上次成功时间。机内通过但机外失败时，优先排查外部入口与转发链路。
4. **版本核对（漂移检测）**：分别标识正常一致（`matched`）、部署进行中（`planned`）、已知部分应用（`partial`）和计划外变化（`unexpected`）。

## 配置通用多探针与零端口监控

同一环境可按 `probe_key` 配置多条命名探针，覆盖项目内的任意服务与端口，支持 4 种探测来源：`internal_http`、`external_http`、`internal_tcp`、`external_tcp`。项目管理者（`project.manage`）可在环境详情的「日志与监控」页签保存、试跑或删除探针策略。契约定义见 [probes.py](../../packages/contracts/operations/probes.py)。

| 参数 | 规则说明 |
| --- | --- |
| `probe_key` / `service` / `port` | 探针唯一标识、目标 Compose 服务名和容器/服务端口（1～65535） |
| `source` / `kind` | 机内 HTTP/TCP 由目标机 Remote Agent 执行；机外 HTTP/TCP 由 Hub Worker 定期执行、Hub API 执行单次试跑 |
| HTTP 检查项 | 支持 `GET` / `HEAD`、自定义 `headers`（最多 16 个）、`expected_statuses`（最多 16 个状态码）、`body_contains` 与 `json_assertions`（最多 16 条点路径精确匹配）。不跟随重定向，单次响应体上限 64 KiB |
| TCP 检查项 | 检查目标端口连通性，结果区分 `ok`、`tcp_refused`、`timeout`、`unreachable`；不接受 HTTP 专属字段 |
| `external_url` | 仅机外探针必填（`http://`/`https://` 或 `tcp://`），保存和执行前均校验 SSRF，拒绝云元数据地址、内嵌凭据和非法协议 |
| 频率与超时 | 采样间隔 `interval_seconds` 为 15～3600 秒；超时 `timeout_seconds` 为 1～30 秒 |
| 告警与恢复阈值 | 连续失败 `failure_threshold` 为 1～10 次触发告警；持续成功窗口 `recovery_seconds` 为 15～3600 秒且不得小于 `interval_seconds` |
| 试跑与停用 | 试跑不参与故障判断；机内试跑由节点下次轮询领取，超过 120 秒未返回即过期。删除探针通过写入 `enabled=false` 新修订逻辑停用，保留历史样本 |

**零端口与无探针服务监控**：对于后台任务（Worker）或未配置 HTTP/TCP 探针的服务，Remote Agent 仍会持续上报全部服务容器状态。只要必需长驻服务未处于 `running`（初始化服务允许 `completed` 或 `running`），Hub 就会自动创建 `source="container"`、`reason="service_not_running"` 故障单；检测到计划外镜像或配置变化时自动创建 `source="drift"` 故障单。无探针环境在容器恢复运行、上报新鲜且版本核对恢复 `matched` 后自动判定恢复。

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
3. **投递与升级**：后台每分钟处理到期通知。送达后显示「已送达」（`delivered`），值班人员在故障页确认收到（`acknowledge`）；超时未送达或送达后超过 `ack_seconds` 仍无人确认，自动向 `backup_id` 发送升级通知（`escalated`）。静默期内仍建故障单，冷却期内同分组新故障不重复发首条告警。

## 故障处置与独立故障调查

在桌面端侧边栏点击「故障」进入项目故障中心（或在「工作台」点击待处理的故障卡片）。故障列表支持按「全部 / 活跃 / 观察中 / 已关闭」筛选，在线时每 25 秒自动刷新。

- **认领、确认与关闭**：需要 `incident.respond` 权限。故障满足全部恢复条件（无未核实重启、近 60 秒有新鲜上报、所有必需服务运行正常、版本核对为 `matched`、全部启用探针持续通过完整恢复窗口）后转入 `resolved`，由值班人员点击关闭（`closed`）。关闭后同类问题再次出现会建新故障并关联 `previous_id`。
- **预设诊断**：故障创建或复发时，Hub 先按当时探针、版本和容器状态自动生成规则诊断 `DiagnosisReport`，不消耗模型额度。
- **独立只读 AI 调查**：故障调查独立于开发 `Task`，直接绑定 `incident_id`（见 [investigation.py](../../packages/contracts/operations/investigation.py)）。
  - 项目配置了调查预算时，新故障会自动排队一轮只读调查；处于 `investigating` 或 `observing` 且诊断关联 Release 仍在线时，有 `resource.read` 与 `incident.respond` 权限的用户也可手动再次启动。自动与手动调查共用该故障的调查预算。
  - 运维 Agent 使用 `operations-tools-r2` 只读工具集（`incident_read`、`incident_version`、`incident_evidence`），每次查单个服务 15 分钟窗口（截止取当前时间与诊断生成后 5 分钟较早者），最多返回最近 12 行日志、12 条事件和 30 条指标。
  - 调查完成后，Agent 可在结构化结果中提出 `request_restart` 或 `request_repair` 建议，由有权限的用户核对现场后再提交实际操作。Agent 无权直接重启容器、改代码或批准部署。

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

1. 故障处于 `investigating` 或 `observing` 时，调用 `GET .../repair-source` 核对当前线上各服务镜像、配置、数据库版本与源码提交（无库项目或服务已停机也可核对来源部署与提交）。
2. 填写复现步骤和预期结果的 `acceptance_criteria`，提交 `POST .../repair`（或用 `POST .../repair/quick-start` 自动认领故障、确认通知并立即启动修复）。Hub 从核实的线上提交在托管仓库创建 `refs/heads/cloudhelm/repair-...` 维护分支，并新建关联的修复任务草稿，保留项目主分支尚未发布的改动。
3. 修复任务在维护分支完成开发、验收、审查与[合并队列](merge-queue.md)合入后，Hub 自动基于主分支最新提交创建独立的回合并草稿（不阻塞故障关闭）。
4. 按[归档交付说明](delivery.md)对维护分支的合入提交完成发布验证、生成 Release 并审批上线。上线健康检查通过后，`GET .../repair-progress` 会显示修复版本与部署时间，待环境持续恢复后即可关闭故障。

## 优先排队与应急预算

在故障详情的「排队与预算」面板（对应 `/priority` 与 `/budgets` 接口），可查看项目合并队首及共享构建主机的实时占用情况：

- **优先排队**：审批人（`incident.approve`）填写理由和 1～30 分钟有效期，批准修复任务优先进入 `engineering` 与 `validation` 队列。优先权只影响后续就绪作业，不打断正在运行的任务，也不改变项目合并队列顺序；同一普通队首最多被越过 2 次。
- **应急预算**：修复任务草稿的普通模型预算默认为 0。申请人（`incident.request`）提交与任务同币种的正数金额、截止时间和理由，由审批人批准或拒绝。普通额度耗尽时，单次模型请求选用最早到期且能覆盖预留额的有效应急预算；故障恢复或预算过期后停止新增支出。

## 核心接口汇总

以下路径均挂载在 `/api/projects/{project_id}` 下，所有写操作（`POST`）需带 `Idempotency-Key`（通知渠道增删测接口除外）。

| 路径 | 方法与用途 |
| --- | --- |
| `/environments/{binding_id}/probes` | `GET` 查全部命名探针与版本漂移；`POST` 保存新版本策略 |
| `/environments/{binding_id}/probes/{probe_key}/delete` | `POST` 逻辑停用指定探针 |
| `/environments/{binding_id}/probes/trials` | `POST` 提交一次探针试跑（返回 202） |
| `/environments/{binding_id}/evidence/{service}/{minutes}/{end_epoch}` | `GET` 查询服务历史脱敏日志、事件与指标窗口 |
| `/environments/{binding_id}/services/{service}/logs` | `GET` 查询脱敏日志尾部或建立实时 SSE 日志流（`follow=true`） |
| `/environments/{binding_id}/notification-channels` | `GET`/`POST` 管理通知渠道；`.../{channel_id}/test` 与 `/delete` 测试或删除渠道 |
| `/environments/{binding_id}/notification-policy` | `GET`/`POST` 查看或保存环境通知策略 |
| `/environments/{binding_id}/rollbacks` | `POST` 生成常规版本回滚部署计划（归属交付路由，含统一校验与数据库迁移兼容检查） |
| `/environments/{binding_id}/restarts` | `GET`/`POST` 查或申请环境常驻服务重启（可按 `incident_id` 关联或筛选）；`.../{operation_id}/approve` 或 `/quick-approve` 审批 |
| `/incidents`、`/incidents/{incident_id}` | `GET` 查询项目故障列表与单条详情 |
| `/incidents/{incident_id}/actions` | `POST` 执行 `claim`、`acknowledge` 或 `close` |
| `/incidents/{incident_id}/investigation` | `GET` 查预设诊断与调查状态；`POST` 启动独立只读调查（202） |
| `/incidents/{incident_id}/repair-source`、`/repair`、`/repair-progress` | `GET` 核对线上版本与修复进度；`POST /repair` 或 `/repair/quick-start` 创建修复任务 |
| `/incidents/{incident_id}/priority`、`/budgets` | 管理优先排队与应急预算（审批走 `/budgets/{budget_id}/decision`） |

## 自动验证命令

在 WSL `Ubuntu-24.04` 仓库根目录，使用隔离临时数据库和 Docker 运行现行运维集成与端到端测试（运行结束后自动清理容器、网络、卷与临时目录）：

```bash
# 独立故障调查、自动触发、人工重试与费用核对
uv run --locked --offline --no-sync python -B -m tests.integration.operations.incident_investigation

# 通用多服务多探针、零端口容器故障、多渠道告警、实时脱敏日志、重启、回滚、备份与本机应急全链路验证
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_monitoring
```

更多检查与测试入口见[日常检查与测试命令](checks.md)。
