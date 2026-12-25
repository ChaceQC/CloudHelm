# 预览环境与人工测试

11 月 1 日，本机 WSL 与 Windows 组合已登记 1 个预览槽并跑通预览代理。**该本机组合仅用于开发调试，正式客户端预览入口保持关闭**，详见[本机记录](../acceptance/p2/p2-4-02-closeout.md)和[支持矩阵](../acceptance/support-matrix.md)。

开发环境按 [Hub 说明](p1-hub.md#2-数据库初始化) 建立。设计规则见 D03 §2.1/§2.3～2.3.1、D05 §4 和 [P0 预览决定](../decisions/p0/preview-access.md)；验证见 [P2.4-01](../acceptance/p2/p2-4-01.md)、[P2.4-02 首轮](../acceptance/p2/p2-4-02.md) 和 [隔离与原生验证](../acceptance/p2/p2-4-02-followup.md)。

## 人工测试流程

- **开启条件**：Task 页的人工测试默认关闭（显示“未执行人工测试”）。用户手动开启时，服务端要求候选已通过自动检查并满足最终集成条件，自动带出正式报告、`InputSet`、制品、策略、测试配置和合成数据版本；不允许请求里自行替换上游地址、验收输入或配方。
- **测试者与权限**：指定测试者须有项目读权限及对应的 `human_test.enter/pass/request_changes/skip` 权限（项目 owner 也受“指定测试者”限制），可用维护入口授 `tester` 角色。界面默认填开启者，API 可指定其他已登记用户。
- **就绪、期限与续期**：排队准备期间保持 `preparing`，不建等待也不计时。服务和访问授权都就绪后，由指定测试者点开始，服务端记下 `ready_at` 并建业务等待（不占 AgentRun 或 DBOS 工作流）：
  - 初始期限为 `ready_at + 4 小时`（原租约覆盖不了时不能开始）；
  - 单轮总上限取 `ready_at + 6 小时` 和原租约截止中较早者；
  - 初始期限内可由有权限的测试者申请一次 +2 小时续期（须原租约覆盖得住 6 小时，获批不顺延原租约或已有访问授权）。操作页面只重置空闲计时，不延长硬期限。
- **空闲回收**：连续 30 分钟无人工操作触发提醒，5 分钟宽限期满或到硬期限时自动撤销权限并安全停止（探活和心跳不算人工操作）。维护队列每分钟扫一次，不保证精确到秒。
- **提交结论**：由有权限的指定测试者提交“通过”“需要修改”或“跳过”。“跳过”须填策略依据和理由并记 `skipped/not_run`。未反馈、超时、失联、故障或取消都不算通过。旧页面不能给新轮次交结论；反馈里不要贴密钥，附件只支持可核验引用。
- **打回修复**：选“需要修改”退回原开发工作项，新候选重过自动验收并经新一轮人工测试通过后才能关闭。如果原 Task 已经完成，自动建绑定被测源码的关联草稿修复 Task（保留原完成报告，新任务预算默认 0，需另配预算和权限）。

## 运行环境与预览配置

预览入口由项目根目录 `cloudhelm.project.json` 的 `preview` 字段决定（默认 `mode: "none"`）：

- `web_http`：网页应用预览，必填 `entry_service` 和 `container_port`（1～65535），`health_path` 默认 `/`，不能填 `docs_path`。
- `api_http`：API 服务预览，必填 `entry_service` 和 `container_port`，可设 `health_path`（如 `/health`）和 `docs_path`（如 `/docs`）。访问根路径 `/` 时，配了 `docs_path` 会 302 跳转，没配则显示轻量接口说明页。
- `none`：不启动在线预览。单独启动候选预览返回 `preview_not_applicable`；发起人工测试时自动进入 `artifact_review`（产物与验证报告核验），直接核对代码改动、自动验证报告和构建产物列表，不占用预览槽。

环境类型与网络隔离：

- **开发预览**借用已有开发环境。准备开发环境时传 `preview=true`，再用原 `prepare_operation_id` 申请预览。停止预览只撤销访问，开发环境继续运行，工作区文件和资源预留都保留。重新申请会得到新的预览 ID 和地址。要释放开发环境的资源，请单独销毁开发环境。
- **候选临时环境**：按 Compose `services`、依赖顺序、`database_mode` 和 `preview` 参数启动，支持单服务静态站、多服务无库应用、纯后端 API 和带 PostgreSQL 迁移的应用。预览网络创建时写入 `cloudhelm.preview-topology` 标签，宿主侧只放行代理 cgroup 访问入口端口，容器间只放行声明的依赖端口。
- **预览槽位（`preview_slots=1`）**：在线预览与在线人工测试共用 1 个预览槽。已有环境没配槽位时，要先停掉再申请；Runner 和资源池须提前登记槽位（见 [本机记录](../acceptance/p2/p2-4-02-closeout.md#原账本与受控代理)）。
- **租约与维护**：等待测试期间在线环境继续占整组物理配额。增量环境沿用 2 小时期限；候选人测自申请准备起定死截止时间。

### 候选预览和人工测试的输入

预览可以在尚未创建部署环境时启动。候选预览请求里的 `binding_id` 和项目描述里的 `preview.env_binding_id` 都不能指向部署环境。提供任一非空绑定时，服务端拒绝启动在线预览并返回 `preview_environment_binding_forbidden`。

普通参数只接受 Compose 已声明的变量。依次取本次候选预览请求的 `parameters`、项目的 `preview.parameters` 和 Compose 默认值。缺少必填值时补充测试参数，密钥和 `secret://` 引用都不能填在这里。临时数据库连接串和随机凭据只供当前预览使用。

需要测试证书、指定测试令牌或单独的配置文件时，由管理员将测试材料放到仓库外的专用只读目录，在 Hub Worker 设置 `CLOUDHELM_PREVIEW_TEST_INPUTS_FILE`。它指向该目录下 UTF-8 JSON 清单的绝对路径。清单按项目 ID 和候选 ID 选择文件，示例如下。

```json
{
  "<项目 ID>": {
    "<候选 ID>": {
      "secrets": { "<密钥声明名>": "test-credential.bin" },
      "config_files": { "<配置文件声明名>": "test-settings.json" }
    }
  }
}
```

只填写同目录文件名，不允许子目录、绝对路径或符号链接。密钥变量从 UTF-8 文件读取，去掉末尾换行。机密文件按原始字节挂载，服务、挂载位置和权限沿用该候选的 Compose 声明。每个密钥文件最多 256 KiB，普通配置文件最多 64 KiB。不要把线上凭据放到测试目录。

缺必填文件时预览保持准备中，补齐后由维护任务重新检查。首次启动时记录文件摘要，观察和停止现有实例时不再读取这些文件。已开始准备后如需更换测试材料，请停止预览，再发起一次新预览。

### 本地验证与停止

- 契约、代理路由、防火墙规则与产物核验端到端：`uv run --locked --offline --no-sync python -B -m scripts.p1.check_preview_stage_a`
- 真实 Docker 容器、iptables 隔离和 TLS 代理（在 WSL root 下通过临时 systemd 单元运行 `scripts.p1.check_preview_containers`）：覆盖静态站、Node 双服务和纯 FastAPI API。

预览请求和 DBOS 入队在同一事务内写库，维护任务每轮最多检查 16 个环境。取消、失效、到期或让出时先禁止兑换和新请求，等待所有代理确认已断开连接。只要有代理未确认，预览就保持 `stopping`，原因显示 `preview_proxy_revocation_pending`。收齐确认后，只清理本次候选预览或人工测试创建的实例，按原操作和预留核对进程停止与磁盘回收。环境回收保留已提交的测试结论。

## 访问隔离与鉴权

- **安装配置**：开放前须在 `CLOUDHELM_PREVIEW_DESCRIPTOR` 配好 `management_origin`、独立 `preview_domain` 和通过 P0 校验的 `client_route`，并确认 DNS/TLS 和六组隔离条件就绪；缺配置返回 `preview_route_unconfigured`。
- **独立域名与原生容器**：每个实例给独立且不复用的 HTTPS 主机名；`/preview/start/{environment_id}` 只标识资源不授权。Desktop 按轮次环境 ID 开独立原生窗口并向 Hub 重查地址，票据不经过主 WebView、命令日志或系统 URL。
- **一次性票据与 Cookie**：管理页发有效期 ≤ 60 秒的一次性票据，经顶层表单 POST 到 `/__cloudhelm/redeem`（绝不进 URL、通知、模型上下文或业务上游）。数据库只存摘要，在授权行锁内原子消费并建唯一专用会话（并发兑换只成功一次，丢响应不补发）。兑换成功后种 `host-only`、`Secure`、`HttpOnly`、`SameSite=Strict` 的 `__Host-cloudhelm-preview` Cookie，由用户点同源入口进入。
- **代理隔离**：平台路径不透传上游，代理剥离平台 Cookie、`Authorization` 和内部头，禁 Service Worker，首批拒 WebSocket/HMR/Worker。HTTP/SSE 走 Runner 固定 IPv4 映射，每次请求和长连接都实时复核权限、实例、候选、轮次和期限。
- **TLS 与 Host 分流**：必须由可信入口提供真实 HTTPS ASGI scheme，不信客户端 `X-Forwarded-Proto`。配好描述后按 `management_origin` 和 `preview_domain` 分流：管理 `/health/live` 不查预览环境，预览子域在管理 API 前拦下并验权。
- **撤销权限与断开连接**：发起撤销时，Hub 同事务记下截止时间和代理列表，立刻禁新签发/兑换并要求代理关已有连接。因为本机 ASGI 关闭不代表外层 TLS 连接已断，所有代理确认断开前状态保持 `revoking`（时钟异常显示 `pending_time_unknown`，超时显示超时），收齐确认前不能重新授权。代理先停放新请求并断已有连接，再由后台任务逐条上报结果（单条失败不卡住其他条目，后续轮询用原授权和代理实例 ID 重发，原截止时间不顺延）。

## API 与安装要求

- `0.28.1` 修复管理页脚本转义，只对可信管理页设 `Referrer-Policy: strict-origin` 保证 Edge 顶层 POST 带精确管理 Origin；兑换页和项目预览仍为 `no-referrer`，拒 `null` 来源。控制查询超时缩为 1.5 秒，给 1 秒轮询 + 3 秒失联窗口留余量。
- `0.29.0` 接入每实例宿主机/转发 ACL：root ResourceHost 可配 `preview_proxy_cgroup: "system.slice/<固定>.service"`，代理进程须由该 systemd 服务启动；规则绑定 bridge ifindex 和 cgroup inode，重启不自动换绑；禁用 IPv6，不开 5173 端口。
- 预览 HTTP 入口必须用 `services.hub-api.preview_transport.PreviewServer`（由 h11 传输回报实际断连），否则拒绝转发。

### 单调时钟校验

- [`PreviewClock`](../../modules/sandboxes/preview_timing.py) 使用 Linux 的 `CLOCK_BOOTTIME` 单调时钟。两端各留 `1 µs` 的误差和 `2,000 ppm` 的速率余量。不支持 `CLOCK_BOOTTIME` 或检测到时钟回拨时，当前时钟周期立刻作废。
- 同进程内的 Hub 和代理分别维护自己的计时周期（不做跨机或跨周期相减）：
  - Hub 从撤销提交前读数算到收齐确认，在同周期内按保守上界核对 10 秒上限（跨进程或重启后仍可核对关闭，时限标 `pending_time_unknown`，不刷新截止）。
  - 代理用自身读数核对 3 秒控制间隔、首次失败后 2 秒断连和最后有效控制后 5 秒上限；上报里的 `proxy_timing` 记上界与异常，重发沿用原记录。
- 本机单调时钟不可用或异常时，Hub 拒绝发新票据（`preview_clock_unavailable`），代理拦截新请求并断掉已登记流。早期接线记录见 [E06c 记录](../acceptance/p2/p2-4-02-e06c.md)。

### Desktop 与 HTTP API

- **选项与开窗**：人测选项只列已有通过报告、已批准合入且支持预览的候选，以及有测试权的账户。选定可操作轮次且环境 `ready`、已登记 `tauri_windows_webview2` 时，指定测试者可开隔离预览窗；原生层先调 `GET /api/preview-environments/{id}?for_open=true` 校验并取公开地址。
- **关窗与清目录**：收到 `preview.revocation_requested`/`preview.stop_requested`，或切轮次/项目、离开页面、订阅失效时立刻关预览窗；原生层释放 WebView 后发 `preview-closed`，再删隔离目录并发 `preview-cleanup`（强退残留目录绝不复用）。
- **状态展示**：`revocation_status` 汇总各代理断开确认进度；关预览窗、删本地目录和服务端逐代理断开分开展示。
- **HTTP 接口**：
  - 人工测试：`GET/POST /api/tasks/{task_id}/human-tests`、`GET /human-test-options`、`/api/human-tests/{session_id}/{ready,conclusion,activity,renew,yield,cancel}`（写命令带幂等键和版本号）。
  - 普通预览：Task 下 `candidate-previews`、`development-previews` 和 `/api/preview-environments/{environment_id}`（查询与停止）。管理页专用的 `access-request`、`access` 和 `/api/preview-authorizations/{id}/revoke` 不走 Desktop 票据通道。
- **数据库**：开发版请从空库安装，不要直接把新源码跑在旧结构库上。
