# 预览环境与人工测试

本手册说明隔离应用预览（含 HTTP、SSE 与 WebSocket 转发）及人工测试流程。开发环境初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)，隔离与撤销设计见[预览访问决定](../decisions/preview-access.md)，当前平台覆盖范围见[支持矩阵](../acceptance/support-matrix.md)。

## 1. 人工测试流程

- **开启条件**：任务的人工测试默认关闭。需要开启时，候选须已通过自动验收并满足最终集成条件；服务端自动绑定正式报告、`InputSet`、制品、策略与测试输入，不允许在请求中自行替换上游地址或验收材料。
- **指定测试人员与权限**：测试人员须拥有项目读权限及 `human_test.enter`、`human_test.pass`、`human_test.request_changes`、`human_test.skip`（通过项目成员管理授予 `tester` 角色；项目 owner 同样受指定测试人员限制）。
- **就绪、期限与续期**：环境准备中保持 `preparing` 不计入测试时长。就绪后由指定测试人员确认开始，服务端记录 `ready_at` 并建立业务等待（不占用 AgentRun）：
  - 初始期限为 `ready_at + 4 小时`（原资源租约不足时不能开始）；
  - 单轮总上限取 `ready_at + 6 小时` 与原租约截止时间较早者；
  - 初始期限内测试人员可申请一次 +2 小时续期（不顺延原租约）。页面交互只刷新空闲计时，不延长硬期限。
- **空闲回收**：连续 30 分钟无人工操作发出提醒，5 分钟宽限期满或到达硬期限时自动撤销访问并停止环境（探活和心跳不重置空闲计时）。维护任务每分钟巡检一次。
- **提交结论与打回返工**：指定测试人员提交 `passed`、`changes_requested` 或 `skipped`（跳过须填理由并记 `skipped/not_run`）。选「需要修改」会把问题摘要、复现步骤、预期和实际结果退回原开发工作项返工；若原任务已完成，则自动新建绑定被测源码的修复任务草稿（默认预算 0，需另配预算）。

## 2. 预览模式、多入口与测试输入

预览配置由项目根目录 `cloudhelm.project.json` 的 `preview` 段声明（见 [descriptor.py](../../packages/contracts/projects/descriptor.py)），默认 `mode: "none"`：

| 模式 | 行为与配置要求 |
| --- | --- |
| `web_http` | 网页应用在线预览；填写 `entry_service` 与 `container_port`（1～65535），`health_path` 默认 `/`，不填 `docs_path`。可通过 `entries` 声明最多 8 个命名预览入口（如前端与后端 API 共存） |
| `api_http` | API 服务在线预览；填写 `entry_service` 与 `container_port`，可选 `health_path` 与 `docs_path`（访问 `/` 时配了 `docs_path` 则 302 跳转，否则展示接口说明页） |
| `none` | 不启动在线预览（直接申请候选预览返回 `preview_not_applicable`）；人工测试自动进入 `artifact_review` 产物核验界面，直接核对代码差异、正式验收报告与制品列表，不占用预览槽 |

- **开发预览与候选临时环境**：开发预览复用已有开发环境（准备时传 `preview=true`），停止预览只撤销访问不销毁开发环境；候选临时环境按 Compose 拓扑与依赖顺序隔离拉起，预览网络标记 `cloudhelm.preview-topology`，宿主机防火墙仅允许代理 cgroup 访问声明的入口端口，容器间仅允许访问声明的依赖端口。
- **禁止绑定线上环境**：候选预览请求与项目描述中的 `preview.env_binding_id` 均不得指向部署环境绑定，否则返回 `preview_environment_binding_forbidden`。
- **测试参数与材料**：普通参数依次读取本次请求 `parameters`、项目 `preview.parameters` 与 Compose 默认值，禁止填写密钥或 `secret://` 引用。如需专用测试凭据或配置文件，由管理员将材料放到仓库外只读目录，并在 Hub Worker 配置 `CLOUDHELM_PREVIEW_TEST_INPUTS_FILE` 指向同目录 JSON 清单（单密钥文件 ≤ 256 KiB、配置文件 ≤ 64 KiB，拒绝子目录与符号链接）：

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

## 3. 访问隔离、WebSocket 代理与撤销断连

预览代理实现在 [preview_proxy.py](../../services/hub-api/preview_proxy.py) 与 [preview_transport.py](../../services/hub-api/preview_transport.py)，须经 `PreviewServer` 启动：

- **安装与分流**：正式环境在 `CLOUDHELM_PREVIEW_DESCRIPTOR` 配置 `management_origin`、`preview_domain` 与校验通过的 `client_route`；本机联调支持非 443 端口的回环 HTTP 模式。每个实例使用独立不复用的主机名，管理接口与预览子域按 Host 分流。
- **一次性票据与 Cookie**：管理页签发有效期 ≤ 60 秒的一次性票据，仅允许经顶层表单 `POST /__cloudhelm/redeem` 兑换（严禁出现在 URL 路径、查询参数或片段中，发现即拒绝）。数据库仅存摘要并在行锁内原子消费，兑换后在 HTTPS 下签发 `host-only`、`Path=/`、`Secure`、`HttpOnly`、`SameSite=Lax` 的 `__Host-ch-preview` Cookie（本机回环 HTTP 调试时签发 `Path=/`、`HttpOnly`、`SameSite=Lax` 的 `ch_preview_session` Cookie），不滚动续期；使用 `SameSite=Lax` 以兼容跨站 OAuth 回调的顶层 GET 导航。
- **HTTP / SSE / WebSocket 代理能力**：
  - 支持标准 HTTP、大文件流式上传（默认正文上限 32 MiB，可通过 `CLOUDHELM_PREVIEW_MAX_BODY_BYTES` 调整，超限返回 413）、SSE 事件流以及 **RFC 6455 WebSocket**（双向文本帧、二进制帧与子协议透传）。
  - 保留业务侧 `Authorization`（Bearer）、`X-Forwarded-*`、跨源 OAuth 302 跳转和自定义 `CSP`/`Cache-Control` 响应头，同时剥离平台 Cookie 与内部头，阻止平台路径透传上游。
  - 并发请求使用无锁只读认证缓存（上限 4096 项），每次请求与长连接均实时复核授权状态、实例、候选、轮次和期限。
- **撤销权限与强断连接**：发起撤销时，Hub 在事务内记录截止时间与在线代理列表，立即禁止新票据签发与兑换；所有代理停止新请求并主动断开已有 HTTP/SSE/WebSocket 连接（对活跃 WebSocket 触发 `SO_LINGER` 强断），确认全部代理回报断开前状态保持 `revoking`（`preview_proxy_revocation_pending`），收齐确认后才清理临时实例并允许重新授权。
- **单调时钟校验**：[`PreviewClock`](../../modules/sandboxes/preview_timing.py) 使用 Linux `CLOCK_BOOTTIME` 单调时钟核对撤销截止（10 秒）、代理控制间隔（3 秒）和失联断连窗口（首次失败后 2 秒、最后有效控制后 5 秒）；时钟回拨或不可用时立即拒发新票据并断开现有流。
- **宿主机转发 ACL**：root ResourceHost 可配置 `preview_proxy_cgroup` 将转发规则绑定到代理服务的 cgroup inode 与网桥接口。

## 4. Desktop 集成与 HTTP 接口

- **隔离窗口管理**：指定测试人员在 Desktop 任务页「验证与测试 → 人工测试」打开隔离预览窗口；原生层调用 `GET /api/preview-environments/{id}?for_open=true` 核对权限并加载独立 WebView。收到撤销/停止事件、切换项目/轮次或会话失效时立刻关闭预览窗并清理临时 WebView 数据目录。
- **主要接口**：
  - 人工测试：`GET/POST /api/tasks/{task_id}/human-tests`、`GET /api/tasks/{task_id}/human-test-options`、`POST /api/human-tests/{session_id}/{ready,conclusion,activity,renew,yield,cancel}`；
  - 预览环境：`POST /api/tasks/{task_id}/candidate-previews`、`POST /api/tasks/{task_id}/development-previews`、`GET/POST /api/preview-environments/{environment_id}` 及 `/api/preview-authorizations/{id}/revoke`。

## 5. 验证命令

在 WSL `Ubuntu-24.04` 仓库根目录运行现行预览与代理验证：

```bash
# 预览模式声明、代理路由、防火墙规则与 artifact_review 核验
uv run --locked --offline --no-sync python -B -m tests.integration.previews.preview_modes_and_review

# 真实容器预览、iptables 隔离与 TLS 代理（需 WSL root 临时 systemd 环境）
uv run --locked --offline --no-sync python -B -m tests.integration.previews.preview_containers

# 端到端多服务多入口预览、HTTP/SSE/WebSocket 双向代理、大文件上传与强断撤销
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_preview_proxy
```
