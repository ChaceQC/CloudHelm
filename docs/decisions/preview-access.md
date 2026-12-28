# 预览入口、票据兑换与撤销方案

> 日期：2026-10-30（Asia/Shanghai）；最近核对：2026-12-28
> 协议版本：`decisions-r1`（项目描述符 `project-descriptor-r2`，完整接口基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)）
> 设计依据：[D05 §4](../design/05-security-sync-operations.md#4-预览域名与浏览器隔离)、[D05 §7.1](../design/05-security-sync-operations.md#71-人工测试交付与访问)

本方案落实 [D05 §4](../design/05-security-sync-operations.md#4-预览域名与浏览器隔离) 的预览安全规则，明确预览模式（`web_http`、`api_http`、`none`）、客户端路线、票据兑换、WebSocket 与端口边界以及基于 `CLOCK_BOOTTIME` 的撤销计时标准。普通部署步骤许可的计时规则见 [许可时间协议与 PlanStep 方案](permit-time-protocol.md)。

## 1. 预览模式与多入口支持

项目通过 `cloudhelm.project.json` 中的 `preview` 字段（模型见 [descriptor.py](../../packages/contracts/projects/descriptor.py) 的 `ProjectPreviewConfig`）声明预览方式：

| 预览模式 | 适用项目类型 | 能力与约束 |
| --- | --- | --- |
| `web_http` | SPA、静态站点、全栈 Web 应用 | 经预览反向代理访问前端与后端入口；支持前端深层路由、静态资源（字体/图片）、二进制上传、保留业务响应头（如自定义 CSP）以及 RFC 6455 WebSocket 双向连接（含子协议协商与开发 HMR）；不可设置 `docs_path` |
| `api_http` | 纯后端 HTTP API 服务 | 声明 `entry_service`、`container_port`、`health_path` 与可选 `docs_path`（如 `/docs`），支持 `Authorization: Bearer ...` 透传与 API 调试 |
| `none` | CLI 工具、库、后台 Worker 或无 HTTP 入口的组件 | 不得填写 `entry_service`、`container_port`、`docs_path` 或 `entries`；不启动预览容器，人工测试改走 `artifact_review` 产物核验模式 |

单预览环境还支持通过 `entries` 列表暴露多个独立入口（最多 8 个，每个入口拥有独立的 `name`、`service`、`container_port`、`mode` 和 `entry_origin`），例如同时暴露 Web 页面入口和 API 文档入口。预览环境只能使用测试专用配置，禁止读取正式部署环境的绑定与线上密钥。

## 2. 客户端路线与域名隔离

正式环境下，管理端与预览实例使用独立的 HTTPS 域名，不通过同主机不同端口做隔离。每个预览实例分配不可复用的独立主机名，重建实例时不得继承旧主机名、旧路由或浏览器存储。域名、证书策略、路由映射和允许访问方登记为版本化 descriptor，缺少任一项时不签发正式预览授权。本机开发调试允许使用 `local_dev_browser` 路线访问 `localhost`、`*.localhost` 或 `127.0.0.1` 的回环地址。

| 路线标识 | 交付方式 | 启用条件与限制 |
| --- | --- | --- |
| `browser_windows_edge` | Windows 11 的 Microsoft Edge，在管理页发起申请后，通过顶层 HTTPS POST 进入平台兑换页 | 绑定具体 Windows/Edge 版本并完成六组隔离验收 |
| `browser_linux_chromium` | Ubuntu 24.04 桌面的 Chromium，采用相同的受保护 POST 流程 | 绑定具体发行版/Chromium 版本并完成六组隔离验收 |
| `external_windows_edge` | Windows Desktop 仅打开管理端资源定位链接；Edge 在自身会话中重新完成管理认证并申请预览 | 链接不含访问凭据，不向系统浏览器传递 Desktop 的管理 Cookie、票据或临时账号 |
| `external_linux_chromium` | Linux Desktop 打开管理端资源链接；Chromium 自行认证、申请与兑换 | 需验证实际 Linux 桌面环境、拉起方式和浏览器运行时 |
| `tauri_windows_webview2` | 独立、无 Tauri capabilities/IPC 的 WebView2 容器，使用全新隔离数据分区，容器内先登录管理页再 POST 兑换 | 不从主窗口复制认证信息，不向项目页面注入桥接接口；分区隔离、导航拦截和 Cookie 写入均须原生实测 |
| `tauri_linux_webkitgtk` | 独立、无 Tauri capabilities/IPC 的 WebKitGTK 容器，在独立数据分区内自行认证与 POST 兑换 | 缺少可靠独立分区或原生隔离能力时保持关闭，不降级到主窗口 |
| `local_dev_browser` | 本机开发调试浏览器，仅接受 `localhost`、`*.localhost` 或 `127.0.0.1` 回环 Origin | 仅限本地开发测试，不用于正式公网预览 |

两种原生 WebView 容器内始终禁用全部原生能力。兑换前只允许访问平台管理认证页和本次指定的兑换地址；兑换后锁定到该实例 origin，拦截跳回管理端、访问带原生能力页面、其他协议 scheme 和弹窗。如需重新认证，直接关闭容器并由主界面重新创建，禁止项目脚本触发票据交付。销毁实例或撤销权限时清理对应分区数据，但浏览器清理不代替服务端撤销。

正式 HTTPS 预览 Cookie 统一采用 `__Host-ch-preview`，属性为 host-only、`Path=/`、`Secure`、`HttpOnly`、`SameSite=Lax`，不设置 `Domain`，不滚动续期（本机回环 HTTP 调试时签发 `ch_preview_session`，属性为 `Path=/`、`HttpOnly`、`SameSite=Lax`）。使用 `SameSite=Lax` 可兼容跨站 OAuth 回调的顶层 GET 导航，同时阻止跨站 POST 等非安全请求携带该 Cookie。

## 3. 无 URL 票据的交付路线

1. 通知、待办事项和系统“打开浏览器”动作仅携带不含权限的资源 ID。管理端 `/preview/start` 可通过查询参数接收资源 ID，但访问时仍须通过实时认证。票据、会话凭据、临时账号或替代访问码严禁出现在任何 URL 的路径、query 或 fragment 中，也不得进入剪贴板、通知或模型上下文。
2. 已认证的管理页面向 Hub 提交受 CSRF 保护的预览申请。Hub 在短事务内校验实际主体、项目与实例归属、权限、策略修订、候选版本、InputSet、测试轮次及有效期；相同申请重投直接返回原记录，不新建授权或延长期限。一次性票据有效期最长 60 秒，且不超过授权和环境有效期，仅在可信管理页内存中短暂保存，不写入 Web Storage、日志、诊断或页面文本。
3. 管理页通过顶层 HTML 表单 `POST https://实例主机/__cloudhelm/redeem` 在请求体中提交票据。兑换接口仅接受 `/__cloudhelm/redeem` 路径、POST 方法与指定表单内容类型，拒绝其他方法、多余路径段、query、fragment，以及缺失、`null` 或非登记管理端 origin 的请求。服务端同时核对一次性申请、CSRF 绑定、目标 origin 与服务端票据绑定，不接受客户端指定的上游地址。HTTP 入口、重定向和错误响应不得回显或编码票据。
4. 可信管理交付文档设置 `Referrer-Policy: strict-origin`，使跨站顶层 POST 携带公开的管理端 origin（不带路径），避免管理页设为 `no-referrer` 导致 `Origin` 头变为 `null` 而被来源校验拒绝。平台兑换完成页和项目预览响应保持 `no-referrer`。
5. `/__cloudhelm/` 为平台保留命名空间，由入口代理在所有项目路由前截获，请求与响应绝不转发给项目应用。兑换成功后返回不含密钥、不可缓存的平台完成页并下发专用 Cookie，用户点击该页中的同源“进入预览”链接访问应用。采用二次同源跳转而非跨站 POST 自动重定向，确保跨站 POST 响应写入 `SameSite=Lax` Cookie 后，浏览器能以稳定的同源顶层 GET 请求进入预览。
6. 完成页不加载项目脚本或第三方资源；认证与兑换响应统一设置 `Cache-Control: no-store`、严格 CSP 与禁止 iframe 嵌入。管理页不得将票据交给项目页面的 `fetch`、消息监听或脚本。兑换完成后立即丢弃票据，重复提交 POST 会触发已消费拒绝。
7. 预览入口禁止 Service Worker。实例主机首次使用前不得存在残留注册；代理拦截 Service Worker 脚本请求、禁止对应 worker 来源并过滤 `Service-Worker-Allowed` 头，项目响应不得放宽平台 CSP。

平台管理 Cookie 仅限管理域名使用，绝不发往预览代理或项目应用。预览代理验证专用预览 Cookie 后，剥离该保留 Cookie 及平台内部认证头再向项目上游转发（业务应用自身的 `Authorization: Bearer ...` 鉴权头按规则透传），并过滤上游尝试覆盖保留 Cookie 的响应头。管理 API 禁止来自预览 origin 的带凭据跨源请求，所有写命令和人工测试反馈各自执行实时权限、CSRF 与版本校验。

## 4. 绑定、原子兑换和一次会话

`PreviewBinding` 绑定 `authorization_id`、授权修订号、实际主体、项目、环境实例 `EngineeringRef`、策略 `EngineeringRef`、`preview.access` 权限及单实例作用域。开发预览必须绑定工作区；候选版本和人工测试预览必须绑定候选版本、InputSet 与制品的 `EngineeringRef`；人工测试还须绑定 `HumanTestSession` 和测试轮次。主体、权限、策略、候选、InputSet、制品、环境或轮次任一变更，都不能沿用旧会话。

Hub 仅保存票据校验摘要与状态，真实票据和会话密钥不出现在公开数据模型中。`ticket_id`、`redemption_id`、`session_ids` 仅作追踪关联，不具备访问权限，也不能用来反查凭据。

兑换在同一个应用事务与授权行锁下执行：核对当前授权修订且票据未被消费，原子写入票据消费状态、唯一 redemption 和唯一 `preview_session`。数据库建立“票据 → 兑换”和“兑换 → 会话”的唯一约束，并与撤销事务竞争同一把授权锁，禁止先建会话再异步消耗票据。预览会话继承完整 binding，绝对过期时间不超过授权和环境期限，后续访问不自动续期。每次普通请求或 WebSocket 协议升级在转发前都会核对当前授权与路由映射，并先登记客户端及上游连接再转发流量。

| 异常或并发场景 | 处理规则 |
| --- | --- |
| 事务未提交或整体回滚 | 不生成新会话，票据保持未消费；票据仍有效且校验通过时可按原身份重试 |
| 并发兑换同一票据 | 最多一个事务成功，其余全部拒绝，不签发第二份会话 |
| 提交成功但响应或 `Set-Cookie` 丢失 | 票据保持已消费，重投不补发凭据也不新建会话；已收到 Cookie 的客户端可按原会话访问，仅凭关联 ID 无法恢复 |
| 提交结果未知 | 先按原申请和兑换记录查询核对，不把未知状态当作未提交 |
| 丢失响应后主动重新授权 | 先撤销原申请、未消费票据与可能存在的会话，并收齐相关代理的关闭确认，再创建新授权；普通重试不会静默变成重新授权 |
| 提交成功但在响应送达前被撤权 | 即使客户端拿到 Cookie，后续请求也会在实时授权检查中被拦截 |

人工测试反馈接口由所属服务再次校验主体、`HumanTestSession`、轮次、候选、InputSet 与当前授权，无需等待预览连接断开即可立即拒绝已撤权用户的反馈；旧页面及重连不会被静默切到新候选版本。

## 5. 原始端口、WebSocket 与网络边界

正式预览入口仅启用 IPv4/TCP：客户端访问实例的 HTTPS 入口为 TCP 443，TLS 在平台入口终止；不开放 HTTP 80 重定向、UDP/HTTP3、IPv6 或其他入口。IPv6 必须在实例网络、端口发布和可达路径上做禁用验证。网络地址、上游端口和授权代理身份由 Runner 登记清单决定，项目配置或用户请求不能指定上游地址。

| 目标与服务端口 | 允许访问方与范围 | 预览代理职责 |
| --- | --- | --- |
| 项目前端/入口 HTTP（如 TCP 80/8080/3000） | 绑定该实例的已登记预览代理 | 经实时授权入口转发页面、静态资源与二进制上传；容器端口不直接暴露到宿主机公网或其他沙箱 |
| 项目后端 API（含 SSE、RFC 6455 WebSocket） | 该实例已登记代理，以及同实例前端组件 | 代理登记普通请求、WebSocket 协议升级（含子协议头）与双向长连接，撤销时强制断开两端连接 |
| 开发 HMR HTTP/WebSocket（如 TCP 5173） | 仅绑定该实例的预览代理，且仅限 `development` 用途 | HMR 经同一授权入口的 WebSocket 转发；正式候选构建和人工测试环境关闭 HMR |
| 数据库端口（如 PostgreSQL TCP 5432、Redis 等） | 仅同实例后端服务 | 不映射为预览路由；数据库迁移走独立的迁移授权与网络路径 |
| 平台控制 HTTPS TCP 443 | 已登记代理至 Hub 控制端的认证连接 | 用于实时鉴权、失联检测与撤销确认；不对项目容器开放控制身份或控制 API |

隔离依赖双重保障：Runner 通过实例级网络、iptables 规则与端口限制封锁未授权的原始入口；预览代理在转发前执行实时授权校验。`PreviewRawPortAccess` 负责校验来源与目标属于同一实例、端口范围合法以及访问方角色在允许清单内，不接受外部请求自填角色获取访问权。

## 6. 基于 `CLOCK_BOOTTIME` 的撤销时限与逐代理确认

Hub 撤销事务提交后，立即拒绝新的票据签发、兑换与后续请求授权；对于跨代理入口与已建立的长连接（含 HTTP 流、SSE、WebSocket 与 HMR），采用有限时长内的关闭目标，收齐全部相关代理确认前界面显示“撤销待确认”。

| 参数 | 设定值与计时起点（不可重置） | 超时或失败行为 |
| --- | --- | --- |
| `preview_revoke_timeout` | 10,000 ms；自 Hub 撤销事务提交时的 `revoke_requested_at` 起，至所有相关代理拒接新流量、关闭客户端与上游连接并回报有效确认 | 持久保存原始截止时间；超时仍缺确认时显示“撤销待确认/超时”，保持拒绝状态，不标记成功 |
| `preview_control_max_gap` | 3,000 ms；自代理最近一次完整验证控制通道与 Hub 授权状态起（TCP 存活、发 ping 或收到旧修订重复包均不刷新） | 达到上限即拒接新流量并触发断开连接；若通道明确断开、认证失败或无法确认当前授权，则更早启动关闭 |
| `preview_connection_cleanup` | 2,000 ms；自首次触发关闭起（最晚起点为上述 3 秒上限） | 先封锁新入口，再终止已登记的客户端与上游连接；超时仍有残留连接视为关闭失败，不得回报确认 |

3 秒失联检测加 2 秒连接清理最多耗时 5 秒，其余 5 秒留给消息传播、确认上报与测量误差余量。

两套计时均基于 Linux `CLOCK_BOOTTIME` 单调计时与默认策略误差余量（相对速率 2,000 ppm、读写余量各 1 µs），无需外部硬件时钟证明：

- **Hub 撤销计时**：Hub 基于本次启动周期的 `CLOCK_BOOTTIME` 记录提交点（`revocation_started_boottime_ns`）与各确认到达点，计算同一 `hub_clock_epoch` 下的保守耗时上界 `elapsed_upper_ms` 与 `received_elapsed_upper_ms`，严禁用代理时钟减 Hub 时钟。`requested_at` 与 `deadline_at = requested_at + 10s` 作为带时区 UTC 时间落库审计。
- **代理控制计时**：各代理基于本机 `CLOCK_BOOTTIME` 记录最后有效控制时刻、首次检测到失败时刻与当前时刻，计算同一代理时基下的保守时间差 `control_age_upper_ms` 与 `failure_age_upper_ms`。满 3 秒关闭新入口，首次失败满 2 秒或最后有效控制满 5 秒强制清空存量连接；重投失败记录不刷新首次失败时刻。

时钟连续性未知或发生回拨时，代理立即关闭新入口并断开存量连接。Hub 重启后保留原撤销记录和原截止时间，不得从新启动零点重新计算 10 秒；若无法确认原计时连续性，则转入 `pending_time_unknown` 并继续核对关闭范围。代理重启后默认关闭入口且不恢复旧连接，须先向 Hub 同步当前授权修订、路由和撤销列表。

撤销事务递增授权修订号，锁定当时所有可服务该实例的代理集合（按 `proxy_id + boot_id` 唯一标识）；恢复、替换或新增的代理须追加到核对集合 `additional_possible_proxies`，绝不通过剔除失联代理缩减待确认列表。

| 状态 | 成立条件与界面展示 |
| --- | --- |
| `pending` | 仍有代理未确认、路由未全关闭或存在未断连接，且尚未超时；显示“撤销待确认” |
| `timed_out` | 已过截止时间仍未收齐关闭确认；显示“撤销待确认/超时”，列出未确认代理和剩余连接 |
| `pending_time_unknown` | 计时依据或 Hub 时基连续性未知；保持关闭并继续核对，不重置截止时间 |
| `effective` | 原始与新增的全部相关代理均确认禁用了路由和会话、两侧连接数归零，且最后确认到达耗时上界 ≤ 10 秒 |
| `effective_late` | 全部代理最终确认关闭，但最后确认耗时上界超过 10 秒；显示“已撤销，关闭超时”，本次时限验收记为失败 |

只有收齐全部确认后才写入撤销生效时间。单个代理断开、删除 DNS、清除浏览器 Cookie 或 Hub 写库完成，都不能证明全局已撤销。

## 7. 数据模型、验证脚本与当前限制

- 预览策略与纯逻辑校验：[preview_policy.py](../../packages/contracts/sandboxes/preview_policy.py)（提供 `PreviewBinding`、`PreviewClientRoute`、`PreviewRawPortAccess`、`PreviewExchange`、`PreviewProxyControl`、`PreviewRevocation` 及 `check_client_route`、`check_redemption`、`check_preview_request`、`check_proxy_access`、`check_proxy_shutdown`、`revocation_status`）
- 预览环境与多入口模型：[previews.py](../../packages/contracts/sandboxes/previews.py)（`PreviewEnvironmentRecord`、`PreviewEntryEndpoint`、`PreviewAuthorizationRecord` 等）
- 规则与集成测试：[preview.py](../../tests/contracts/rules/preview.py)、[preview_modes_and_review.py](../../tests/integration/previews/preview_modes_and_review.py)、[preview_containers.py](../../tests/integration/previews/preview_containers.py)、[universal_preview_proxy.py](../../tests/e2e/universal_preview_proxy.py)

运行基础规则校验：

```bash
uv run --frozen python -B -m tests.contracts.rules
```

当前本机测试已覆盖多模式声明、容器与 iptables 隔离、本机回环 TLS 代理、WebSocket 双向转发和撤销状态机；正式公网域名、正式 TLS 证书链以及 Windows WebView2 / Linux WebKitGTK 原生六组隔离验收尚未全部完成，对应正式客户端预览入口继续保持关闭。实际进展见 [项目进度](../../PROJECT_PROGRESS.md) 与 [支持矩阵](../acceptance/support-matrix.md)。
