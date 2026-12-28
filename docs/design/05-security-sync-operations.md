# 05 安全、同步与持续运维

> 文档版本：v4.14.0
> 对齐总体设计：v4.14
> 修订日期：2026-12-28
> 状态：设计说明；现行接口基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)，运维与备份操作见[持续运维手册](../development/operations.md)和[备份与恢复](../development/backup.md)。

部署分析（`analysis_id`）与故障调查（`incident_id`）脱离开发 `Task` 独立运行：部署分析校验 `project.manage` 与 `resource.read`，故障调查校验 `incident.respond` 与 `resource.read`，每次模型与工具调用前均复核授权、取消状态与独立预算；采纳代码建议另查 `workspace.write`。线上持续采样、漂移核对与应用访问均以环境模块确认的生效服务为准。

[返回文档索引](README.md)。执行账本见 [D02](02-execution-recovery.md)，资源与构建见 [D03](03-workspace-build-resources.md)，部署协议见 [D04](04-release-deployment.md)。

## 1. 身份、权限与隔离

| 身份 | 职责 | 隔离要求 |
| --- | --- | --- |
| User / Desktop Session | 发起项目操作、审查、人工测试与部署审批 | 会话令牌存操作系统密钥库，不进 SQLite 普通缓存 |
| Agent 身份 | 代表委托用户及互斥归属对象（`task_id`/`analysis_id`/`incident_id`）调工具 | 权限取用户、归属对象与策略交集，不可代批或代填人测结论 |
| `hub-api` / `DBOSClient` | 命令受理、入队、查询与预览代理 | 经领域层鉴权，不下发数据库直连凭据 |
| `hub-worker` / PydanticAI / DBOS | 运行步进式 Agent 会话循环与领域工作流 | 模型输出无宿主权限，DBOS 管理口不对普通用户开放 |
| Git 服务 / Runner | 仓库操作、沙箱、资源计量与隔离构建 | 禁跑仓库 hooks，宿主控制接口不对 Agent 或业务代码开放 |
| `Remote Agent` / 本机应急管理员 | 目标机部署、观测与预授权本机恢复 | 机器身份独立；应急认证独立于 Hub 普通会话，Agent 无权调用 |

系统采用 `system` / `project` / `environment` 三级 RBAC（角色含 `owner`、`developer`、`reviewer`、`operator`、`deployment_approver`、`tester`、`auditor`），全部鉴权在服务端执行。完整动作权限、规范请求摘要与去重细则见[身份认证与操作权限方案](../decisions/identity-and-permissions.md)。

### 1.1 首条链路动作权限矩阵

每次读写、反馈、审批与执行均现查身份、资源归属、对象版本与生效策略。设置、修改或撤销环境预授权要求登录用户同时具备 `project.manage` 与 `deployment.approve`；新服务读取已有密钥或改变用途/挂载路径须用户重新确认。

| 身份 | 允许动作与范围 | 校验时机与典型拒绝 |
| --- | --- | --- |
| 项目所有者 | 管理项目配置与成员、发起部署分析、控制授权 `Task`；个人项目可自批候选与部署计划 | 每次读写与发许可前重查；重要环境要求独立审批人 |
| 开发者 | 在授权工作区开发、提交候选、控制授权 `Task`（默认无部署审批权） | 每次写入与提交核对写权、版本与归属；写权交出或输入过期即拒 |
| 审查者 | 只读锁定产物并提交审查意见（无执行许可签发权） | 核对分配、候选一致与证据有效 |
| 指定测试者 | 在线测试或核验产物，提交 `passed`/`changes_requested` 或策略允许的 `skipped` | 核对指定身份、轮次、候选、策略与预览授权 |
| 部署批准者 | 批准具体 `plan_digest`、起始状态、目标环境与配置修订 | 审批、发许可与启动前复查批准或预授权有效且目标未漂移 |
| Agent | 在委托与互斥归属对象范围内调只读/命令/`Operation`；严禁代填人工结论或审批 | `tool_gateway` 每次调用及副作用前复查委托、对象状态与 `control_revision` |
| 执行器 | 仅执行绑定本机身份的获批步骤并记账 | 收许可、启动前与每步副作用前查许可、期限、撤销、摘要与维护锁 |
| 本机应急管理员 | 确认预定义本机恢复动作并在重连后双向交还控制权 | 默认关闭（`emergency_mode_disabled`）；启用后核对 OS 身份、Profile 完整性与有效期 |

DBOS 的 `application_name`/`queue_name`/`workflow_id` 仅作路由标识，查/恢复工作流须先经 `WorkflowBinding` 鉴权；PydanticAI 内置回调与外部 MCP 均不得绕过 `tool_gateway`。

### 1.2 Agent 联网边界与 SSRF 防护

Agent 联网仅在 `hub-worker` 的 `tool_gateway` 执行，开发容器（`Internal: True`）与 BuildKit（`--network=none`）始终断网：
- **双层开关**：项目 `web_access_enabled`（默认关闭）+ 可选白名单 `web_allowed_domains` + 任务/分析具备 `web.read`；每次调用前短事务复核 Run 状态与开关，中途关闭立即生效。
- **搜索与抓取隔离**：`web_search` 仅访问本机或运维指定 SearXNG（默认 `127.0.0.1:18080`）。`web_fetch`（及模型连通探针）共用 `modules/tool_gateway/url_safety.py`：仅允许 `http`/`https`、禁内嵌凭据、解析全部 IPv4/IPv6 并拦截回环/私网/链路本地/云元数据（`169.254.169.254`、`fd00:ec2::254`、`metadata.google.internal` 等）、禁用自动重定向并逐跳复查（最多 3 跳）、按校验后解析 IP 配合原 `Host`/TLS `SNI` 连接防 DNS 重绑定。
- **配额与脱敏**：单次超时 10 秒、原始响应上限 512 KiB、正文提取上限 24,000 字符；每轮 Run 默认最多 10 次搜索、15 次抓取（超限报 `web_tool_quota_exceeded`），返回标 `source_kind: "untrusted_web_content"` 并脱敏。

### 1.3 部署密钥隔离与数据库分权

模型密钥与部署密钥共用 `modules/secret_box.py` 认证加密原语但使用独立域前缀与 `0600` 主密钥文件（`CLOUDHELM_DELIVERY_SECRET_KEY_FILE` 与 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 互不回退，缺配置报 `delivery_secret_key_unconfigured`），密文 AAD 绑定 `project_id + binding_id + name + version + kind`。数据库层面，`cloudhelm_api` 对 `environment_secret_payloads` 仅具 `INSERT` 权限并被 `REVOKE SELECT`，仅 `cloudhelm_worker`（含 `/remote/v1`）可在步级许可有效时按步骤和服务解密下发。

## 2. 配对、通道与能力

新节点配对使用短期单次挑战码生成独立机器身份，Desktop、Runner、Remote Agent 与 Hub 间均经双向认证与 TLS 校验。SSH 仅用于一次性引导与预授权管理员应急登录。撤权后 Hub 立刻停发新许可并下发取消，离线撤权存在有限窗口，全部使用留审计。

### 2.1 计划与步骤许可的信任机制

完整计划经认证通道下发并用规范摘要锁定，步骤许可绑定计划、`Operation`、输入摘要、执行器、版本号与有效期。Hub 发许可前重查权限、取消标记、恢复状态、密钥与前置条件；执行器动手前复核本地账本、维护锁定与有效期，审计不落明文凭据。

### 2.2 本机应急授权与维护锁定

本机应急默认关闭（返回 `emergency_mode_disabled`），仅可在可信安装或配对时由部署所有者授权目标机管理员并在目标机确认启用。`EmergencyAccessProfile` 锁定配置版本、安装/执行器 ID、允许资源与动作、管理员身份、认证方式、有效期与撤销记录（恢复旧 Hub 备份不会复活应急权限）。

本地入口对操作人执行 OS 身份 + 预登记认证材料双重校验，网络 API、Agent 与 Desktop 会话均无法访问。断网期间按本地最后有效配置判定，已送达撤销立刻生效，未送达撤销在原到期前不可见。通过认证后先在本地账本写入维护锁定拦截范围内全部新普通部署，再按 [D04 §8.5](04-release-deployment.md#85-本机应急恢复与交还控制权) 确认计划执行并在重连后双向确认交还控制权。

## 3. 凭据版本与秘密材料

`SecretReference` 记录用途、所属项目与环境、提供方、只读 `version_id`、状态和策略；轮换生成新版本并标明旧版本状态，`DeploymentPlan` 绑定具体版本引用，不静默替换或回滚到已撤销凭据。密钥明文绝不进入模型上下文、聊天记录、客户端 SQLite、公开制品、日志或 DBOS 检查点（仅在执行步骤内按引用解密）；权限收紧立即切换 `ConversationEpoch`。

### 3.1 工具输入输出的安全脱敏与展示边界

为了在桌面端完整展示开发过程同时守住凭据边界，工具调用入参与输出不再屏蔽业务代码、文件修改内容或强行截断命令输出，而是走统一脱敏中间件：

- **脱敏范围**：仅屏蔽和替换密钥类字段（API Key、Token、密码、Cookie、`Authorization`、私钥文本）以及敏感路径（`.env`、私钥与凭据目录等）。
- **保留内容**：完整保留代码修改 Diff、命令参数、`stdout`/`stderr`、代码片段与搜索命中结果，供用户核对与排障。
- **落盘与清理**：脱敏后的完整入参 `arguments_json`、输出 `output_json`（每侧上限 64 KiB）与 `display_kind`（`diff`、`terminal`、`code`、`search`、`subagent`、`json`）写入 `cloudhelm.agent_tool_io`，流式事件携带可读预览和 `has_full_io` 标记供按需拉取，超期记录由 `operations.data_retention.v1` 定期分批清理。

## 4. 预览域名与浏览器隔离

管理端与预览端必须使用不同主机名，每个预览实例分配独立 origin（禁同主机不同端口），管理 Cookie 配 `host-only`/`Secure`/`HttpOnly`/`SameSite`/CSRF 且不发往预览域，专用预览 Cookie 由代理校验后剥离不透传上游。Desktop 通过剥离 Tauri 原生能力的独立 WebView 或外部浏览器打开预览，裸 IP 场景正式预览不可用。详细客户端路线、无 URL 票据 POST 表单兑换协议、端口清单与误差计算见[预览入口、票据兑换与撤销方案](../decisions/preview-access.md)。

### 4.1 预览隔离与撤销验证要求

正式开放预览入口须通过六组实测（[D06 §4.1](06-implementation-validation.md#41-预览隔离最低验收标准) 引用本节），普通浏览器结果与 Tauri 原生验证分开记录并汇总于[支持矩阵](../acceptance/support-matrix.md)：
1. **管理会话隔离**：管理 Cookie 与凭据不到达预览代理或上游，预览专用凭据经代理剥离；
2. **跨 origin 写入防护**：预览 origin 发起的跨源管理写请求被 CSRF/CORS 拦截；
3. **Tauri 原生能力隔离**：预览脚本无法调用 Tauri IPC/文件系统或跳转至带原生权限页面；
4. **票据、会话、路由与连接撤销**：并发原子兑换至多出一个会话，丢响应不补发，原始端口无法直连，逐代理拒新并强断已有 SSE/WebSocket 长连接；
5. **锁定版本与旧页面**：可核对实际运行候选，旧轮次页面不能提交新候选结论，重建后旧凭证与重连全失效；
6. **秘密保护**：全路径证实票据绝不进入 URL、通知、日志、诊断包或业务上游。

### 4.2 访问授权、票据交付与原子兑换

预览一次性票据最长 60 秒有效、仅存服务端摘要，绝不出现在 URL 路径、query 或 fragment 中。平台独占端点 `/__cloudhelm/redeem` 接收顶层表单 POST，在单事务授权行锁下按“未用 + 当前 `authorization_revision`”原子消费票据并建唯一 `preview_session`（HTTPS 下签发 `Path=/; Secure; HttpOnly; SameSite=Lax` 的 `__Host-ch-preview` Cookie，本机回环 HTTP 调试为 `ch_preview_session`，均不滚动续期；`SameSite=Lax` 用于兼容跨站 OAuth 回调的顶层 GET 导航）。并发兑换仅一个成功，已提交但丢响应保持已用不补发，重新申请须先撤销旧授权并确认代理断开。

### 4.3 原始端口、WebSocket 与旁路入口

客户端仅经授权预览反向代理（`services/hub-api/preview_proxy.py`）访问预览，支持 HTTP、SSE、HMR 与 WebSocket（升级前验授权并登记双向长连接，撤销时主动关闭：鉴权失败 `1008`、其他异常 `1011`）。Runner 为每个预览分配独立 IPv4 私网、禁 IPv6、不发布宿主端口并写入 `cloudhelm.preview-topology` 标签，结合宿主机 cgroup 与容器间白名单封堵外部与其他沙箱直连原始端口。

### 4.4 撤销生效、连接关闭与代理确认

撤销覆盖新票据、新请求与已建立 SSE/WebSocket 长连接（人测反馈接口同时在事务内直查权限）：
- **提交撤销**：Hub 同事务记 `revoke_requested_at` 与新 `authorization_revision`，锁定需确认代理集合，状态显示“撤销待确认”。
- **逐代理执行与确认**：代理按新版本拒新请求、强关已登记双端长连接并回报（入口拒新且存量归零才算确认）；全部代理确认后写入 `revoke_effective_at`。
- **单调时钟时限**：撤销总时限 `preview_revoke_timeout = 10,000 ms`，代理控制失活上限 `preview_control_max_gap = 3,000 ms`，连接清理上限 `preview_connection_cleanup = 2,000 ms`。两端基于 Linux `CLOCK_BOOTTIME` 单调时钟与默认误差余量核算；失联、时钟异常或重启立刻拒新并强断存量连接，超期或未知显示“撤销待确认/超时”或 `pending_time_unknown`。

## 5. 数据、事件与 API 规范

PostgreSQL 同库分 `cloudhelm` 与 `dbos` schema（角色权限、连接池与清理分开，禁手改 DBOS 表），大对象存 `artifacts`。对外 HTTP 接口协议基线统一维护在[支持矩阵 §1](../acceptance/support-matrix.md#1-当前组件与协议基线)，完整 OpenAPI 快照位于 [hub.json](../../packages/contracts/openapi/hub.json)（远端与 Runner 通道分别位于 `remote.json`、`runner.json`），核心路由域覆盖：认证登录与健康检查（`/api/auth/*`、`/api/health/stack`）、项目源码与部署分析、任务协作、连续会话输入与工具 IO 查询、工作区与预览、合并队列/构建/资源与 GitHub Actions、交付/Release/环境密钥与预授权、运维探针/日志/通知与故障处置，以及概览/分页/待办与增量同步。所有写命令要求 `Idempotency-Key` 与必要 `expected_version`，错误统一返回中文原因与排障建议（`ApiErrorResponse`）。

## 6. 快照与事件流无缺口恢复

写命令同事务写业务表与 `Outbox`，分发器在短事务内分配单调游标写 `DispatchEvent`（协议 `sync-r1`）。项目首屏概览（`overview-r1`）在单个 `REPEATABLE READ` 只读事务内返回最大游标 `C`、权限与摘要，客户端从 `> C` 订阅 SSE（PostgreSQL `LISTEN/NOTIFY` 唤醒）并按聚合版本去重，确保不漏事件。软删除保留至重放窗口结束，业务 ID 不复用；游标超期或 Hub 从旧备份还原换新流 ID 时提示重拉概览；权限收紧立刻断开订阅并清客户端本地缓存。

Agent 对话实时输出采用会话级 SSE 协议 `agent-session-stream-r1`（替代旧的单 Run 流），对同一 `AgentSession` 跨 Run 自动衔接，统一推送思考分片、正文分片、工具调用与脱敏预览、用户消息、排队输入变更、子 Agent 进度、实时上下文占用与 TPS 指标以及会话状态帧。服务端同时监听 PostgreSQL `cloudhelm_agent_stream` 与 `cloudhelm_agent_inputs` 两个通知频道实现即时唤醒，空闲期释放数据库连接并按退避复核；每次下发新批次前重新检查读取权限，撤权后立刻停发并断开连接。

## 7. Desktop 产品行为

Desktop 提供日常/专家双层视图，任务页采用三栏对话式工作台（左栏展示进行中任务与折叠的已收尾任务，中栏提供新建空态大输入框、连续对话流、全对话 GFM Markdown 语法高亮、分类型工具 IO 卡片与底部引导/排队及实时上下文/TPS 状态栏，右栏提供可折叠的代码改动、分支与合并队列、验收与预算面板），底层模型请求耗时、Token/缓存账单与同步明细归入专家运维视图。主状态全在 Hub，本地 SQLite 仅存未确认写命令日志、偏好与可重建缓存，不装项目构建工具链。界面清晰区分会话停在 `waiting_input`、外部工具等待、物理完成与验收通过，以及环境目标版本与逐服务实际生效版本。本机应急仅在目标机执行，Desktop 仅展示状态与交还进度。

### 7.1 人工测试交付与访问

Desktop 展示候选版本、自动检查结果、指定测试人员与有效期；在线测试按第 4 节隔离换票与撤销，产物核验展示已通过检查与产物清单。提交结论在事务内复核指定测试人员、权限、最新轮次与候选输入（策略允许且具 `human_test.skip` 时可填理由跳过）；已提交结论不可改写，环境故障或超时不会自动提交结论。

## 8. 观测、漂移与 Incident

Remote Agent 定期上报服务容器状态、实际镜像、非敏感配置摘要、挂载核对结果、密钥版本、健康状态、最近操作与版本号；Hub 分开存 `observed_at` 与 `received_at` 防止乱序覆盖。环境模块维护目标版本与逐服务生效版本，`ObservedState` 与 `DriftRecord` 不改历史 `Release`。

日志本地轮转并按 30 秒批次脱敏采集（默认单次查询限 500 行 / 1 MiB，保留 2 小时），指标按 60 秒/300 秒聚合留 7 天（缺采集标 `gap=true`）。`ProbePolicyRevision` 支持 15～3600 秒任意周期与机内/机外 HTTP/TCP 探测，零端口服务监控容器运行态；漏采标 `gap_reason` 不补造样本。Hub 至少配一条独立于自身进程和数据库的外部存活监测，未配置时界面明确提醒。

### 8.1 通知、确认与恢复判定

`Incident` 建单时固化触发样本、受影响服务与当时线上版本来源。通知支持多渠道并经独立 `notifications` 队列异步投递，分开记录待发送、渠道已接收、失败/`unknown`（支持回查或人工核对）与人工已确认，超时自动升级，关闭 Desktop 不影响告警。

业务观察期须所有必需信号持续达标、观测新鲜且无未核实变更才转 `resolved`（再按策略或人工转为 `closed`）。**故障复发规则**：观察期内再次失败留在原事故单继续处置；一旦进入 `resolved` 后再次触发失败阈值（无论旧单是否关闭），均新建一条 `Incident` 并用 `previous_id` 关联前单，重新触发通知与调查。

### 8.2 从 Incident 到紧急修复

在项目策略与环境预授权交集及预算限额内，自动处置支持只读调查及每起事故最多各 1 次自动重启（自动跳过库/初始化服务并按 `restart -> rollback -> repair` 顺位检查）、自动回滚或从线上实际版本拉维护分支自动修复上线；超限、缺授权、触及预算或覆盖业务数据的恢复停手告警并转人工审批。紧急修复从线上实际对应提交切 `cloudhelm/repair-...` 维护分支，避免带入主线未发布改动；合入发布后独立建主分支回合并任务，与事故关闭解耦。

## 9. 备份与旧控制面恢复

控制面备份一致性覆盖 `cloudhelm` 业务 schema、`dbos` 系统 schema、托管 Git、配置与制品索引（凭据材料单独保管；日常 Hub 备份默认不含镜像归档，需保原镜像的节点另做内容去重 `oci` 备份）。

**恢复旧 Hub 备份严禁直接走普通 `DBOS.launch`**，须按 `recovery` 隔离模式执行：
1. 停旧控制面写入，新 Hub 以 `recovery` 模式启动（不启动 DBOS、不消费队列、不重放）；
2. 核对业务/DBOS schema、代码兼容性、制品引用与凭据，生成新 `incarnation`；
3. 按最后停写清单（`export-inventory`）与目标机盘点核对差异，仅在唯一差异为已验收合入任务完成时允许批准 `restore-completion` 补记；
4. 重建执行器新 `incarnation` 信任并保留目标机既有维护锁定，按原操作 ID 对账所有运行中/未明操作；
5. 换发新事件流 ID（强制客户端重拉概览），登记批准恢复的工作流白名单，复核所有副作用前置校验后再放开 DBOS 启动。

Remote Agent 丢失本地账本时必须以新执行器 ID 重连并先盘查宿主机存量资源，期间业务容器保持运行。

### 9.1 分级备份、恢复目标与演练

控制面（平台管理员）、单项目业务数据（项目数据负责人，先隔离库还原验数再审批切回，不回滚整台 Hub）与执行器状态（目标机管理员）分级定义 `BackupPolicy`（负责人、频率、保留期、异地加密与 RPO/RTO）并通过真实演练验证；直接拷运行中 PostgreSQL 目录不算有效备份。

## 10. 升级、卸载与验证

各端保持同版配对，Hub 业务表通过线性 Alembic 迁移脚本支持空库初始化和平滑增量升级（详见[Hub 开发与维护 §2](../development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)），平台升级与业务项目迁移独立。卸载单个业务项目只清本环境平台资源，默认保留数据卷与审计。

### 10.1 平台自身开发、诊断与隔离回放

仓库通过 `scripts/cloudhelm.sh` 提供 `L1`/`L2`/`L3` 隔离运行栈，支持按 `command_id`/`Task`/`Run`/`Operation`/`workflow_id` 导出脱敏诊断包（不含完整对话或明文凭据）。隔离行为复现仅用脱敏记录、隔离库与可控时钟，绝不触碰真实目标或复用旧许可。

### 10.2 版本升级与切换

1. 停收新任务，核对运行中操作并确认旧版 Worker 完全退出（运行 `scripts.ops.recovery check-switch` 只读核查）；
2. 部署新版 Hub、Desktop 与执行端，在维护锁下运行 `database.manage upgrade`（或由 `scripts/cloudhelm.sh up` 自动执行）沿线性 Alembic 迁移链平滑升级并保留原有数据；
3. 核对查询、写命令事务、工作流恢复、执行器通信与权限后再对外提供服务。

### 10.3 引导秘密通道、数据库迁移与底座健康观测

1. **引导秘密通道**：Desktop 原生桥将携带一次性 SSH 私钥、口令与 sudo 密码的路由划入 `is_secret_route` 单次直传，不写入 `commands.sqlite3`、缓存、事件流或日志；服务端用临时 `0600` 文件传给子进程并在 `finally` 立即删除。
2. **数据库初始化、增量迁移与最小权限**：`database.manage initialize` / `upgrade` 由 `cloudhelm_migrator` 在维护锁下跑线性 Alembic 迁移、同步 DBOS、更新 `runtime_baseline`、写入 `schema_migration_history` 并刷新 `api`/`worker` 最小权限（两者均无 DDL 权限）。
3. **底座健康汇总**：`GET /api/health/stack` 只读汇总数据库版本、单 Worker 进程锁、`ResourceHost` 状态与远端节点心跳新鲜度，供运维和客户端快速识别底座异常。
