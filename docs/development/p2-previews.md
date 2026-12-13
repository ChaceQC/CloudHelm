# 预览环境与人工测试

11 月 1 日，本机 WSL 与 Windows 组合已登记 1 个预览槽并启动预览代理。**该本机组合仅用于开发验证，正式客户端入口关闭**，详见[本机记录](../acceptance/p2/p2-4-02-closeout.md)和[支持矩阵](../acceptance/support-matrix.md)。

开发环境按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 建立。设计规则依据 D03 §2.1、§2.3～2.3.1、D05 §4 与 [P0 预览决定](../decisions/p0/preview-access.md)；验证见 [P2.4-01](../acceptance/p2/p2-4-01.md)、[P2.4-02 首轮](../acceptance/p2/p2-4-02.md)和[隔离与原生验证](../acceptance/p2/p2-4-02-followup.md)。

## 人工测试流程

- **开启前提**：Task 页的人工测试默认关闭（显示“未执行人工测试”），不创建 Session 或等待。用户显式开启时，服务端要求当前已采用、通过检查且满足最终集成要求的候选版本，并自动推导其正式报告、InputSet、制品、策略、测试配置和合成数据修订；不允许通过请求替换上游地址、验收输入或运行配方。
- **测试者与权限**：指定测试者须具备项目读取和 `human_test.enter/pass/request_changes/skip` 中对应权限（项目 owner 同样受“指定测试者”约束）。可通过维护入口授予 `tester` 角色，Agent 权限不变。界面默认指定开启者，API 可指定其他已登记人类。
- **就绪、期限与续期**：环境准备/排队期间保持 `preparing`，不创建等待也不开始计时。服务与预览访问均就绪后，指定测试者显式开始本轮：服务端用 `ready_at` 锁定环境期限并创建会话等待（不占用 AgentRun 或 DBOS 工作流）。
  - 初始期限为 `ready_at + 4 小时`（原租约不足覆盖时不能开始）。
  - 确认后的硬上限取 `ready_at + 6 小时` 与原租约截止时间中较早者。
  - 有权测试者可在初始期限内申请一次 +2 小时续期（须同一环境及原租约均能覆盖 6 小时总时限；获准不刷新原租约或既有访问授权的截止时间）。活跃操作只重置空闲计时，不延长硬期限。
- **空闲回收**：连续 30 分钟无人类有效活动触发提醒，5 分钟宽限期满或到达硬期限时自动发起撤销和安全停止（健康探测、后台心跳不计为人类活动）。维护队列每分钟巡检一次，因此提醒与回收不保证精确到秒。界面提供活动上报、续期、让出、取消及环境状态查询。
- **提交结论**：由指定且当前有权的测试者提交“通过”“需要修改”或“跳过”。“跳过”须填策略依据与原因并记录 `skipped/not_run`（准备失败或未部署也可明确跳过，不生成通过）。未反馈、超时、失联、故障或取消均不会自动通过。提交时核对 Task、Session、候选及轮次，旧页无法确认新轮次。反馈中不要填写凭据；附件仅支持可核验引用，不提供任意文件上传。
- **打回修复**：选“需要修改”时复用原开发工作项和持久通知；新候选须重新通过自动验收并经新轮次人工测试通过才能关闭问题。若原 Task 已完成，则自动创建绑定实际被测源码的关联草稿修复 Task（保留原完成报告，新 Task 初始预算为 0，后续推进须另配预算与授权）。Task 是否被人测阻塞按策略决定；显式选用候选人测后，Release 也会复核最新结论及适用性。

## 运行环境与资源配额

首批仅支持示例便签项目的内置配方：

- **增量预览**：通过原开发环境命令传入 `preview=true`，成功后以原 `prepare_operation_id` 关联预览记录；目前仅含后端 HTTP，不支持 HMR。
- **候选临时环境**：从构建记录读取前端、后端与 PostgreSQL 镜像，复核 InputSet、OCI 内容和运行配方，在独立数据集内执行迁移、初始化和探活，不写入正式 `EnvironmentBinding` 或交付机器。
- **预览槽位（`preview_slots=1`）**：两类环境均须预留 1 个预览槽并计入宿主配额。若已有环境预留为 0，须先确认该环境停止后再申请带槽位的新环境；Runner 与资源池均须预先登记该能力（维护者先在账本核对占用，再按[本机登记记录](../acceptance/p2/p2-4-02-closeout.md#原账本与受控代理)使用专用入口登记）。
- **租约与维护**：人类等待期间保守占用整组物理配额（与 DBOS 队列槽分开计算）。增量环境沿用原 2 小时期限；候选人测资源自准备申请起定死截止时间（预留准备余量，准备超时即进入停止核对，查询或重试不刷新期限）。

执行意图与 DBOS 入队同事务落库，已有日志只按原操作 ID 观察，不因响应丢失重跑。维护任务每轮最多处理 16 条环境；取消、输入失效、到期或让出时先撤销访问入口再走停止流程。停止结果未知时保持 `stopping` 和原资源占用，待进程组停止、配额释放和磁盘回收分别确认。环境回收不会改写已生成的通过证据。

## 访问隔离与鉴权

- **安装配置**：开放访问前，安装方须在 `CLOUDHELM_PREVIEW_DESCRIPTOR` 中配置公开元数据 `management_origin`、独立的 `preview_domain` 及通过 P0 校验的 `client_route`，并确认 DNS/TLS、客户端运行时和六组隔离条件适用于当前环境。缺少有效配置时返回 `preview_route_unconfigured`。
- **独立域名与原生容器**：每个实例分配独立且不复用的 HTTPS 主机名；管理入口 `/preview/start/{environment_id}` 仅标识资源不授权。Desktop 按当前轮次环境 ID 打开独立原生容器并向 Hub 重查地址，票据不经过主 WebView、原生命令日志或系统 URL；管理页会话凭据仅用于当前认证请求，不存 Web Storage。
- **一次性票据与 Cookie**：管理页签发有效期 ≤ 60 秒的一次性票据，经顶层表单 POST 到平台路径 `/__cloudhelm/redeem`（票据不进入 URL、通知、模型上下文、普通查询或项目上游）。数据库仅存票据摘要，在授权行锁内原子消费并创建唯一专用会话（并发兑换仅允许一次成功，响应丢失不补发，同申请重投只返回公开记录）。兑换成功后种下 `host-only`、`Secure`、`HttpOnly`、`SameSite=Strict` 的 `__Host-cloudhelm-preview` Cookie，由用户点击同源入口进入。
- **代理转发隔离**：平台路径不透传给项目上游，代理剥离平台 Cookie、`Authorization` 和内部认证头，禁用 Service Worker，首批拒绝 WebSocket/HMR/Worker。HTTP/SSE 走 Runner 固定 IPv4 映射，每次请求及在途流均实时复核权限、实例、候选、轮次与期限。
- **TLS 与 Host 分流**：必须由可信入口提供真实 HTTPS ASGI scheme，不信任客户端 `X-Forwarded-Proto`。配置安装描述后，Hub 按 `management_origin` 和 `preview_domain` 分流：管理地址沿用原 Host 检查（`GET /health/live` 不查预览环境，仅反映 API 进程存活），预览子域在管理 API 前截获并校验授权（查询故障或未登记 Host 均直接拒绝）；未配置描述时沿用原本机入口。
- **撤销与代理确认**：撤销同事务记录原截止时间与代理集合，立即阻断新签发、兑换及授权并关停在途流。本机 ASGI 关闭不能证明独立 TLS 外部连接已断开，缺少逐代理确认时保持 `revoking`（Hub 时基不可用显示 `pending_time_unknown`，时基可用且过截止时间显示超时）；重新授权须先收齐关闭确认。代理先封闭本轮待撤销授权，再由单个后台任务逐条上报关流结果（单条失败或超时不阻塞其他条目或控制轮询，后续轮询按原授权和代理启动 ID 重投同一回执，原截止时间不变）。

## API 与安装要求

- `0.28.1` 修复管理页内嵌脚本转义，并仅对可信管理页设置 `Referrer-Policy: strict-origin`，保证 Edge 顶层 POST 携带精确的管理 Origin；兑换完成页和项目预览仍为 `no-referrer`，拒绝 `null` 来源。控制查询超时缩为 1.5 秒，为 1 秒轮询后的 3 秒控制间隔留出余量。
- `0.29.0` 接入每实例宿主/转发 ACL：root ResourceHost 私有登记可配置 `preview_proxy_cgroup: "system.slice/<固定>.service"`，代理出站进程须由该 root 控制的 systemd 服务启动（普通同 UID 进程无法加入）。缺配置或内核能力时拒绝预览网络放行；规则绑定 bridge ifindex 与 cgroup inode，服务重启后不静默换绑；实例显式禁用 IPv6，不支持 5173 端口。
- 预览 HTTP 入口必须使用 `services.hub-api.preview_transport.PreviewServer`（由 h11 传输报告实际关闭），否则拒绝转发。CLI 的 UDS 或回环入口仅记本地关闭，外部入口通过该 Server 的真实 TLS 监听与回执确认代理关闭。

### 单调时钟校验

- 安装代码通过 `create_app(preview_clock_support=...)` 注入 [`PreviewClockSupport`](../../modules/workspaces/preview_timing.py)，仅接受适用于当前 Linux `CLOCK_BOOTTIME` 的误差、速率及连续性证明（核对宿主启动 ID、时钟源和休眠计数；虚拟化环境须覆盖宿主暂停与见证中断）。实时检查须线程安全、非阻塞，见证失效后不得在同一时钟周期重建基准。普通在线采样、NTP 状态、时钟分辨率及单次读数差均不可替代；默认 CLI、安装描述与 HTTP 请求不提供此证明。
- 同进程内的 Hub 和代理分别维护时钟周期：
  - Hub 以撤销事务提交前读数为起点、接受关闭确认读数为终点，在同一周期内按保守上界核对 10 秒（API 发起的环境停止与显式撤销共用该时钟；跨进程或重启后的旧周期仍可核对关闭，时限标 `pending_time_unknown`，不刷新截止）。
  - 代理用自身读数核对 3 秒控制间隔、首次失败后 2 秒关流和最后有效控制后 5 秒上限；回执的内部 `proxy_timing` 记录上界及未知/超限结果，重投沿用原回执。两者的单调读数不做跨机或跨周期相减。
- 缺少有效证明时，Hub 拒绝签发新票据（`preview_clock_unavailable`），代理封闭新请求并终止已登记的流，撤销和关闭记录仍可查询。当前宿主与取证限制见 [E06c 记录](../acceptance/p2/p2-4-02-e06c.md)。

### Desktop 与 HTTP API

- **协议与候选选项**：Desktop 与 Hub 配对 `p1-hub-api-r4`。人测选项返回 `candidates` 和 `tester_id`：只有当前采用报告可用、最终候选已获批合并并已合入、且预览配方受支持时才列出；有权进入测试的账户看到自身 ID，仅读权限为 `null`；桌面自助开启须同时具备启动与进入测试权限。
- **打开隔离预览**：在“人工测试”页选择轮次后按 `environment_id` 查询环境（历史与终态轮次只读）。最新轮次处于准备、等待人工或测试中，且环境 `ready`、安装方已登记 `tauri_windows_webview2` 时，指定测试者可打开预览。开窗前原生层调用 `GET /api/preview-environments/{id}?for_open=true`，Hub 校验当前测试者、候选、环境与期限后才返回公开地址；管理页在独立容器内认证换票，兑换后容器仅能访问该实例。
- **关闭窗口与清理目录**：主窗口收到 `preview.revocation_requested` 或 `preview.stop_requested`，或切换轮次/项目、离开人测视图、旧订阅失效时，立即关闭预览窗口（在途晚到的开窗请求按窗口 ID 补关）；同一轮从准备转就绪、上报活动或续期时已开窗口可继续使用。原生层释放 WebView 后发 `preview-closed`，再删除隔离数据目录并以 `preview-cleanup` 上报结果；主窗口按窗口 ID 分别展示窗口关闭和目录清理状态（调度关闭不等于完成；清理失败会保留提示且不依赖 Hub 连接，可手动关闭；强退残留目录绝不复用）。
- **撤销状态展示**：环境查询中的 `revocation_status` 汇总已请求撤销的授权及对应代理确认状态（缺失、待确认、时间未知或超时不会显示为全部断开；历史撤销完成不替代重新申请访问的当前校验）。关闭预览窗口、清理隔离数据目录与服务端逐代理断开需分别确认。
- **HTTP 接口一览**：
  - 人工测试：`GET/POST /api/tasks/{task_id}/human-tests`、`GET /human-test-options`、`/api/human-tests/{session_id}/{ready,conclusion,activity,renew,yield,cancel}`。所有写命令携带幂等键与 Task/Session 修订，顶层 `command_id` 复用 Desktop 日志。
  - 普通预览：Task 下 `candidate-previews`、`development-previews` 及 `/api/preview-environments/{environment_id}`（查询与停止，公开返回不含上游地址或凭据）。管理页专用的 `access-request`、`access` 与 `/api/preview-authorizations/{id}/revoke` 不接入 Desktop 票据通道。
- **数据库迁移**：新增人测会话、预览环境、授权、执行意图表并补充 `tester` 角色。旧安装不由 initialize 自动升级，切勿将新源码直接用于旧运行库或私自重启/清理已有操作。
