# Agent 联网、部署密钥/文件与多类型项目预览实施步骤

这份计划解决当前开发和部署的三个实际缺口：

1. **多类型项目预览与人工测试**：放开纯前端、纯后端 API、自定义服务名项目的候选预览，同时修掉非 Web 项目要求人工测试时直接卡死的 Bug。
2. **Agent 联网能力**：在 Hub 侧 `ToolGateway` 增加 `web_search` 和 `web_fetch`，让 Agent 能查资料和文档，同时保持开发容器与构建容器断网。
3. **部署密钥与外部文件**：拆掉便签项目硬编码，打通 Compose `configs` 挂载，在 Hub 统一托管加密环境密钥（环境变量 + 机密文件）和按环境变化的配置文件。

**本轮直接按新结构重构，不做旧代码兼容：**

- 数据库直接修改初装 SQL（`database/migrations/hub_baseline.sql`）与 ORM 表模型，从空库安装当前版本，不写旧库增量迁移。
- 契约、协议版本、Compose 规则、发布变体、预览配置和工具协议统一切换到唯一的新结构，删除旧版本双轨、默认值猜测、便签硬编码特判和双来源合并逻辑。
- 仓库内所有示例项目、测试夹具、检查脚本和桌面端类型同步改到新结构，不为了旧脚本迁就设计。

阶段 A、B、C 互相独立，可以按任意顺序推进或并行开发，每个阶段都能单独合并和验收；阶段 D 的检查和文档更新随各阶段执行。

## 总览

| 阶段 | 要解决的问题 | 做完能看到什么 | 依赖关系 |
| --- | --- | --- | --- |
| [阶段 A](#阶段-a多类型项目预览与人工测试解耦) | 非便签项目打不开预览；非 Web 项目选人工测试会卡死 | 静态站、纯 API、自定义服务全栈统一按项目 `preview` 声明开候选预览；CLI/库项目走产物和报告核验完成人工测试 | 独立 |
| [阶段 B](#阶段-b给-agent-增加联网工具) | Agent 不能搜文档和读网页 | Agent 在项目允许时通过本机 SearXNG（聚合 Google / Bing / DuckDuckGo，免 API Key）调 `web_search` 和 `web_fetch`，开发容器和 BuildKit 依然断网 | 独立 |
| [阶段 C](#阶段-c部署密钥机密文件与外部配置) | 部署密钥靠目标机预置，证书/配置文件传不上去，校验写死便签 | Compose、发布变体与密钥体系全部收口为单一通用模型；开发者在桌面端录入密钥、上传证书和配置文件，部署时由 Remote Agent 凭许可拉取校验并只读挂进容器 | 独立，改动面最大，拆成 C1～C6 推进 |
| [阶段 D](#阶段-d接口同步全量核对与文档更新) | 接口类型、数据库初装脚本和设计文档保持一致 | CI、OpenAPI 类型生成、空库初始化、WSL 后端脚本和 Windows 桌面端全部通过 | 随 A/B/C 各阶段执行 |

---

## 阶段 A：多类型项目预览与人工测试解耦

现有预览流程里残留了多处便签硬编码（固定服务名 `frontend`/`backend`/`postgres`、默认端口 `80`/`8080`、便签专用 `profile` 和默认拓扑兜底），且 `HumanTestSession` 写死了必须开在线预览。本阶段把预览与人工测试彻底改为按 `ProjectDescriptor.preview` 驱动，删掉所有旧便签兼容分支。

### A1. 在项目描述和构建定义中统一声明 `preview`

**修改文件**
- `packages/contracts/p1/project_descriptor.py`
- `packages/contracts/p1/build_requests.py`
- `services/dev-runner/engineering_definition.py`
- `services/dev-runner/site_build_inputs.py`
- `services/dev-runner/node_build_inputs.py`
- `examples/static-site/delivery/cloudhelm.project.json`
- `examples/node-pair/cloudhelm.project.json`
- `examples/renamed-notes/cloudhelm.project.json`

**具体改动**
1. 新增 `ProjectPreviewConfig(Contract)`，挂到 `ProjectDescriptor.preview`，默认值为 `ProjectPreviewConfig(mode="none")`，**不再**在缺省时按便签逻辑或 `delivery` 字段猜测 `web_http` 与端口：
   - `mode`: `Literal["web_http", "api_http", "none"]`
   - `entry_service`: `ServiceKey | None`（`mode != "none"` 时必填）
   - `container_port`: `int | None`（`1..65535`，`mode != "none"` 时必填）
   - `health_path`: `str = "/"`（`api_http` 常设为 `/health` 或 `/ready`）
   - `docs_path`: `str | None = None`（仅 `api_http` 可填，例如 `/docs`、`/swagger` 或 `/openapi.json`）
2. 增加模型校验：
   - `mode == "none"` 时，`entry_service`、`container_port` 和 `docs_path` 必须为空；
   - `mode == "web_http"` 时禁止填 `docs_path`；
   - `mode in {"web_http", "api_http"}` 时，`entry_service` 必须存在于项目的 Compose 服务集合内。
3. 在 `BuildDefinition` 中把 `preview: ProjectPreviewConfig` 作为统一字段随构建定义保存（删除旧版 `preview is None` 推断逻辑）。
4. 同步给仓库里全部示例项目和内置描述符写明 `preview`（`REFERENCE_NOTES_DESCRIPTOR`、`examples/static-site/delivery/cloudhelm.project.json`、`examples/node-pair/cloudhelm.project.json`、`examples/renamed-notes/cloudhelm.project.json`），并更新对应的检查脚本。

**验收标准**
- 单元测试覆盖三种 `mode` 的合法配置与非法组合（如 `mode="none"` 填了端口、`web_http` 填了 `docs_path`、`entry_service` 不在服务集合内）。

### A2. 放开预览模型和代理转发，去掉写死的服务名与默认值

**修改文件**
- `packages/contracts/p2/previews.py`
- `packages/contracts/p2/preview_environments.py`
- `services/hub-api/preview_proxy.py`
- `services/hub-api/preview_page.py`

**具体改动**
1. `packages/contracts/p2/previews.py`：
   - `PreviewUpstream.service` 从 `Literal["frontend", "backend", "hmr"]` 改为 `ServiceKey`；
   - 删除 `check_mapping` 里写死的 `{"frontend": 80, "backend": 8000, "hmr": 5173}` 端口映射，只校验 `1..65535` 和合法 host；
   - `PreviewEnvironmentRecord` 新增必填字段 `preview_mode: Literal["web_http", "api_http"]`、`entry_service: ServiceKey`（不给 `"frontend"` 默认值），以及 `health_path: str = "/"`、`docs_path: str | None = None`，同步补全所有调用方与测试夹具的传参。
2. `services/hub-api/preview_proxy.py`：
   - 直接按 `environment.entry_service` 查找 upstream，删掉 `available.get("frontend") or available.get("backend")` 兜底；
   - 当 `preview_mode == "api_http"` 且用户访问根路径 `/` 时：配了 `docs_path` 返回 302 跳转到 `docs_path`；没配 `docs_path` 时，由 `preview_page.py` 返回轻量接口说明页（展示入口路径、状态和本地代理调用方法）。

**验收标准**
- 用非标准服务名（例如 `web:8080`、`api:3000`）构造 `PreviewEnvironmentRecord`，通过字段校验并把代理请求正确转发到目标容器端口；缺少 `entry_service` 或 `preview_mode` 时校验报错。

### A3. 预览网络 IP 与 iptables 规则改为纯参数驱动，删除兜底拓扑

**修改文件**
- `services/dev-runner/preview_network.py`
- `services/dev-runner/workspace_development_docker.py`
- `services/dev-runner/resource_network.py`

**具体改动**
1. 删除 `preview_network.py` 中写死的 `ROLES` 常量和 `_DEVELOPMENT_FALLBACK_TOPOLOGY` 兜底拓扑。
2. `decode_topology(network)` 强制要求网络标签携带 `cloudhelm.preview-topology`，缺失直接报错，不再根据 `cloudhelm.method` 猜测旧开发环境拓扑。
3. `addresses(network, roles)`、`endpoint(network_id, role, roles)`、`authorize(network, binding, proxy_cgroup, *, roles, entry_target, internal_edges)` 一律要求调用方传入完整有序的 `roles`、`entry_target`（`(entry_service, container_port)`）和 `internal_edges`，删掉 `roles=None` 反推分支：
   - 子网分配检查容量能容纳 `len(roles) + 3`（扣除网络号、网关和广播地址），保留 `Internal: True`、`EnableIPv6: False` 和私网校验；
   - `OUTPUT` / `INPUT` 只放行 `proxy_cgroup` 到 `entry_target` 的 TCP 流量；
   - `FORWARD` 只放行 `internal_edges` 声明的服务间连线（来自 Compose `depends_on` 和目标端口）；
   - 末尾兜底 `DROP` 和禁用 IPv6 保持不变。
4. `workspace_development_docker.py` 与 `candidate_preview_docker.py` 统一在创建预览网络时写入 `cloudhelm.preview-topology` 标签。

**验收标准**
- 分别用 1 服务（静态站）、2 服务（Node 前后端）、3 服务（自定义服务名带 Postgres）生成规则并核对 iptables 链：非入口服务无法从宿主机访问，未声明依赖的容器间互访被丢弃；缺少拓扑标签的网络被直接拒绝。

### A4. 统一候选预览启动流程，删掉旧便签 `profile` 和双轨启动代码

**修改文件**
- `modules/workspaces/preview_profiles.py`
- `modules/workspaces/preview_environments.py`
- `services/hub-api/routes_previews.py`
- `services/hub-worker/engineering_previews.py`
- `services/dev-runner/candidate_preview.py`
- `services/dev-runner/candidate_preview_docker.py`

**具体改动**
1. `modules/workspaces/preview_profiles.py`：
   - 彻底删除 `fixed_preview_inputs`、`PROFILE = "notes-fixed-candidate-preview-r1"`、`CONFIG`、`is_legacy_notes` 分支以及未填 `preview` 时的端口猜测代码；
   - `describe_preview_profile(connection, candidate)` 和 `resolve_preview_profile(connection, candidate)` 统一读取 `definition.preview`、`definition.output_roles` 和 `definition.database_mode`：
     - `preview.mode == "none"` 时返回产物核验配置，`resolve_preview_profile` 明确抛出 `preview_not_applicable`；
     - `preview.mode in {"web_http", "api_http"}` 时按声明的 `entry_service`、`container_port`、`health_path`、`docs_path` 生成统一预览配置；`database_mode == "none"` 时不要求 `migration_revision`。
2. 替换全部 `fixed_preview_inputs` 调用点（`preview_environments.py`、`routes_previews.py`、`engineering_previews.py`、`human_tests.py`）。
3. `services/dev-runner/candidate_preview.py`：
   - 删除 `if self.operation_prefix != "candidate-verification-": raise ...` 拦截，允许无数据库与任意服务组合启动用户候选预览；
   - 删除 `controlled_recipe` 固定三服务特判分支，统一把 `preview_mode`、`entry_service`、`container_port`、`health_path` 和 Compose `services` 传给 `CandidatePreviewDocker`。
4. `services/dev-runner/candidate_preview_docker.py`：
   - 删除写死的 `NOTES_ROLES`、`frontend:80`、`backend:8000`、`reference_notes` 双轨启动代码，改为单一按 Compose `services`、依赖顺序、`database_mode` 和 `preview` 参数驱动的启动与探测路径；
   - 就绪探针按 `health_path` 请求入口服务：`web_http` 接受 2xx/3xx，`api_http` 要求返回 2xx，不再强制检查 `text/html`。

**验收标准**
- 在 WSL 下分别启动三个候选预览并通过代理访问成功：
  1. `examples/static-site`（1 服务静态站）
  2. `examples/node-pair`（2 服务无库 Node 应用）
  3. 仅后端 FastAPI 服务（`mode: "api_http"`，`docs_path: "/docs"`）

### A5. 修复人工测试死锁，统一两种人工测试模式

**修改文件**
- `packages/contracts/p2/human_tests.py`
- `modules/collaboration/project_inputs.py`
- `modules/collaboration/human_facts.py`
- `modules/collaboration/completion_facts.py`
- `modules/integration/human_tests.py`
- `modules/integration/human_test_conclusions.py`
- `modules/integration/human_test_records.py`

**具体改动**
1. `packages/contracts/p2/human_tests.py`：`HumanTestSession` 新增必填字段 `verification_mode: Literal["live_preview", "artifact_review"]` 和 `verification_report_ref: EngineeringRef`（不设默认值迁就旧夹具），同步更新所有构造点与测试脚本。`verification_mode == "artifact_review"` 时禁止绑定 `environment_id`/`environment_ref`，改为绑定验证报告和构建产物引用列表。
2. `modules/integration/human_tests.py`：
   - 开始人工测试时先读取 `describe_preview_profile` 和 `HumanPolicyMetadata`；
   - `profile.mode == "none"` 时自动走 `artifact_review`，跳过预览资源申请直接进入 `awaiting_human`；
   - `profile.mode != "none"` 且存在 `preview_blocker` 时，先检查 `policy.metadata.skip_allowed` 再决定报错还是走跳过流程。
3. `modules/collaboration/project_inputs.py`：不再把 `HumanPolicyMetadata.skip_allowed` 写死成 `False`，改为从项目策略或任务创建参数传入。
4. `human_facts.py`、`human_test_conclusions.py`、`completion_facts.py`：直接按 `verification_mode` 校验人工测试结论（`live_preview` 核对预览环境引用，`artifact_review` 核对验证报告与构建产物引用）并生成完成报告，不写缺少模式字段的旧记录兜底。

**验收标准**
- 对一个 `preview.mode == "none"` 的项目创建带 `human_test="required"` 的任务：不触发预览报错，审核人提交 `passed` 后任务正常生成唯一完成报告并进入 `completed`。

### A6. 桌面端适配多类型预览与产物核验界面

**修改文件**
- `apps/desktop/src/CreateTaskModal.tsx`
- `apps/desktop/src/HumanTestPanel.tsx`
- `apps/desktop/src/HumanTestRound.tsx`
- `apps/desktop/src/components/ArtifactReviewCard.tsx`
- `apps/desktop/src/components/StandalonePreviewCard.tsx`
- `apps/desktop/src/components/StandalonePreviewStartForm.tsx`
- `apps/desktop/src/lib/preview.ts`

**具体改动**
1. 建任务弹窗根据项目 `preview.mode` 直接说明人工测试方式（在线预览测试 / 产物与报告核验）。
2. `StandalonePreviewCard` / `HumanTestRound` 直接按 `preview_mode` 和 `verification_mode` 渲染，不保留字段缺失时的旧全栈默认回退：
   - `web_http`：展示打开预览窗口按钮；
   - `api_http`：按钮文案为“打开接口文档/调试页”，同时显示入口路径和状态；
   - `none` / `artifact_review`：隐藏“启动预览”按钮，直接渲染候选变更摘要、自动验证报告和构建产物列表，保留底部结论提交表单。

**验收标准**
- Windows 上运行 `npm.cmd run build` 通过；三种项目类型在对应界面展示准确，无报错。

---

## 阶段 B：给 Agent 增加联网工具

联网动作全部在 `hub-worker` 内通过 `ToolGateway` 执行。开发容器继续 `Internal: True`，BuildKit 继续 `--network=none`。

### B1. 抽出公共 URL / SSRF 安全检查模块，删除重复实现

**新建/修改文件**
- 新建 `modules/tool_gateway/url_safety.py`
- 修改 `modules/agent_runtime/model_config_probe.py`

**具体改动**
1. 在 `modules/tool_gateway/url_safety.py` 实现 `validate_outbound_url(url, *, allow_private=False, allowed_domains=(), blocked_domains=())`：
   - 只允许 `http` / `https`，禁止用户名/密码内嵌 URL；
   - 解析主机名 DNS，拿到全部 IPv4/IPv6 地址，逐个拦截回环、私网、链路本地、云元数据（`169.254.169.254`、`fd00:ec2::254`、`metadata.google.internal` 等）和保留网段；
   - 提供安全请求封装 `safe_http_get(url, *, timeout_sec=10, max_bytes=524288, max_redirects=3, ...)`：禁用 `httpx` 默认自动重定向，每一跳重定向手动取 `Location` 重新过一遍 `validate_outbound_url`，并在实际发请求时把连接目标固定到已校验的解析 IP + 原 `Host`/`SNI`（防止 DNS 重绑定）。
2. 直接删除 `modules/agent_runtime/model_config_probe.py` 里的 `_check_probe_target`，改为调用 `url_safety.py`，不留两套 SSRF 校验逻辑。

**验收标准**
- 单元测试覆盖 `127.0.0.1`、`10.0.0.1`、`169.254.169.254`、`[::1]`、302 跳内网、超长响应截断、域名白名单/黑名单命中，全部按预期拦截。

### B2. 定义联网工具协议并直接升级协议版本

**修改/新建文件**
- 新建 `packages/contracts/p2/web_tools.py`
- 修改 `packages/contracts/p2/tool_protocol.py`
- 修改 `packages/contracts/p1/task_facts.py`（检查 `ResourcePolicyMetadata.allowed_capabilities` 允许 `web.read`）
- 修改 `modules/agent_runtime/application.py`、`modules/agent_runtime/task_entry.py`

**具体改动**
1. 在 `packages/contracts/p2/web_tools.py` 定义入参与出参：
   - `WebSearchRequest`: `query`（1..256 字符）、`max_results`（1..8，默认 5）、`domains`（可选，最多 5 个域名）。
   - `WebFetchRequest`: `url`（1..2048 字符）、`max_chars`（500..24000，默认 12000）。
   - `WebSearchHit`: `title`, `url`, `snippet`。
   - `WebFetchResult`: `url`, `final_url`, `status_code`, `content_type`, `truncated`, `text`（纯文本/Markdown）。
2. 在 `packages/contracts/p2/tool_protocol.py`：
   - 把 `web.search`（模型名 `web_search`）和 `web.fetch`（模型名 `web_fetch`）注册为 `read_only=True` 的工具声明，放进 `NAMED_FULL_DEVELOPER_TOOLS`（并按需放进 `coordinator` / `deployment_planner` 工具列表）；
   - 将 `NAMED_FULL_TOOL_PROTOCOL_REVISION` 和 `AgentToolProtocolRevision` 中的 `"named-r4"` **直接替换为 `"named-r5"`**，不同时保留 `"named-r4"` 兼容映射，同步更新所有引用和测试脚本。

**验收标准**
- `NAMED_TOOL_PROTOCOLS["named-r5"]` 包含两个新工具且代码中无残留 `"named-r4"`；参数校验拒绝超长 query、非法 URL 和超限 `max_results`。

### B3. 实现 SearXNG 搜索适配与网页正文提取

**新建文件**
- `modules/tool_gateway/web_search_providers.py`
- `modules/tool_gateway/web_tools.py`

**具体改动**
1. `web_search_providers.py` 对接本机 SearXNG JSON 接口（免外部 API Key，内部聚合 Google、Bing、DuckDuckGo 等引擎）：
   - 请求 `GET {CLOUDHELM_SEARXNG_BASE_URL}/search`，查询参数带 `format=json`、`q`（传了 `domains` 时拼接 `site:` 过滤）、`engines`（默认 `google,bing,duckduckgo`，读取自 `CLOUDHELM_SEARXNG_ENGINES`）；
   - 解析 `results[].{title, url, content}` 映射为 `WebSearchHit`（按 `max_results` 截断并去重 URL）；
   - 启动和调用前校验 `CLOUDHELM_SEARXNG_BASE_URL` 只能指向本机回环或运维指定的固定内网地址（不接受模型传入的搜索地址）；SearXNG 不可达、返回非 200 或 403（未开 JSON 格式）时返回结构化错误码 `web_search_provider_unavailable`。
2. `web_tools.py` 实现 `WebToolGateway`：
   - 执行前在短事务内检查 `current_run`、任务是否已取消或超时，以及任务策略 `allowed_capabilities` 是否包含 `"web.read"`；
   - 执行 `web_search` / `web_fetch` 时在事务外发请求，限制单次超时（10s）、单次抓取原始字节（512 KB）、转换后字符数（24 KB）；
   - 边界区分：`web_search` 只调运维配置好的本机 SearXNG 端点；`web_fetch` 必须走 `safe_http_get(..., allow_private=False)`，严禁模型用 `web_fetch` 访问 `127.0.0.1`（包括 SearXNG 端口本身）或任何内网地址；
   - HTML 正文提取：去掉 `<script>` / `<style>` / `<noscript>` 后抽取可读文本（用标准库或轻量依赖，不拉重型浏览器）；纯文本 / JSON / Markdown 直接截断返回；
   - 返回给模型的 `text` 和 `snippet` 经过 `safe_context_text` 处理，并附带来源标记（`source_kind: "untrusted_web_content"`），标明这是外部网页内容；
   - 控制每轮 Run 的联网次数上限（默认单 Run 最多 10 次搜索、15 次抓取，超限返回拒绝码 `web_tool_quota_exceeded`，不直接中断整轮）。

**验收标准**
- 用离线 Mock HTTP Transport 测通 `web_search`（正常返回、空结果、单引擎超时降级、403/5xx 报错处理）、`web_fetch`（HTML 提取、纯文本、超时、大页面截断、访问 `http://127.0.0.1:18080` 被拦截、配额超限、运行中途撤权）。

### B4. 接入 `hub-worker` 运行时与项目开关

**修改文件**
- `modules/agent_runtime/application.py`
- `modules/agent_runtime/task_entry.py`
- `modules/agent_runtime/specialist_entry.py`
- `modules/agent_runtime/context.py`
- `modules/agent_runtime/development.py`

**具体改动**
1. `task_entry.py` / `specialist_entry.py` / `context.py`：只有当项目开启联网（且 `ResourcePolicyMetadata.allowed_capabilities` 包含 `web.read`、服务端已配置搜索后端或允许抓取）时，才把 `web.search` 和 `web.fetch` 放进 `request.context.tool_names`。
2. `application.py`（路由装配区）：把 `web.search` 和 `web.fetch` 注册进 `routes` 字典，交给 `ToolGateway` 统一管理批处理、权限复查和取消中断。
3. `development.py`：`DevelopmentLoop.observe` 对 `web.search` / `web.fetch` 记录结果指纹，避免 Agent 死循环反复搜同一个关键词。

**验收标准**
- 项目关闭联网时：模型拿到的工具列表里没有 `web_search` / `web_fetch`，强行调用也会在 `admission.tool` 被拒。
- 项目开启联网时：模型可正常调用 `web_search` 和 `web_fetch`，记录完整进入工具调用时间线（`task_run_detail.py` 可查到脱敏后的 query/url 和状态）。

### B5. 本机 SearXNG 容器编排、空库表字段与桌面端开关

**修改/新建文件**
- 修改 `infra/runtime/compose.yaml`（增加可选 `searxng` 服务）
- 新建 `infra/runtime/searxng/settings.yml`
- 修改 `scripts/cloudhelm_stack.py`、`scripts/stack_runtime_io.py` 与 `.env.example`
- 修改 `database/migrations/hub_baseline.sql`、`modules/projects/tables.py` 与 `database/permissions.py`
- 修改 `services/hub-api/routes_projects.py`
- 修改 `apps/desktop/src/ProjectSettingsPanel.tsx`

**具体改动**
1. 在 `infra/runtime/compose.yaml` 增加 `searxng` 服务（使用 `profiles: ["web-search"]` 按需启停，和同文件 `postgres` 保持同类资源限制）：
   - 镜像锁定具体版本与 digest（`docker.io/searxng/searxng:<version>@sha256:...`）；
   - 端口只绑定本机回环：`${CLOUDHELM_SEARXNG_BIND_HOST:-127.0.0.1}:${CLOUDHELM_SEARXNG_PORT:-18080}:8080`；
   - 资源与安全限制：`mem_limit: 256m`、`cpus: 0.5`、`pids_limit: 128`、`security_opt: ["no-new-privileges:true"]`、`read_only: true` + `tmpfs: /tmp`，只读挂载 `infra/runtime/searxng/settings.yml:/etc/searxng/settings.yml:ro`，日志走 `local` 驱动并轮转。
2. `infra/runtime/searxng/settings.yml` 核心配置：
   - `search.formats` 开启 `[html, json]`（SearXNG 默认禁用 `json` 会返回 403，必须打开）；
   - 启用 `google`、`bing`、`duckduckgo`（按需加 `github`、`stackoverflow`）；
   - `server.limiter: false`（仅监听 `127.0.0.1` 给本机 `hub-worker` 使用，避免本机请求被误判限流）；
   - `SEARXNG_SECRET` 由 `scripts/stack_runtime_io.py` 在实例私有目录自动生成随机密钥文件并注入，不写死进仓库。
3. `.env.example`、`scripts/stack_runtime_io.py` 与 `scripts/cloudhelm_stack.py` 增加环境变量：
   - `CLOUDHELM_SEARXNG_ENABLED=0`（设为 `1` 时 `cloudhelm.sh up` 一并拉起 `searxng` 并注入地址给 `hub-worker`）
   - `CLOUDHELM_SEARXNG_PORT=18080`
   - `CLOUDHELM_SEARXNG_BASE_URL=http://127.0.0.1:18080`
   - `CLOUDHELM_SEARXNG_ENGINES=google,bing,duckduckgo`
4. 直接在 `database/migrations/hub_baseline.sql` 与 `modules/projects/tables.py` 的 `projects` 表中新增 `web_access_enabled BOOLEAN NOT NULL DEFAULT FALSE` 和 `web_allowed_domains JSONB`（从空库初始化，不写旧库迁移），并在 `database/permissions.py` 放开 `cloudhelm_api` 对这两列的 `UPDATE`。
5. `routes_projects.py` 和 `ProjectSettingsPanel.tsx` 支持读写项目联网开关与可选允许域名列表。

**验收标准**
- 在 WSL 开启 `CLOUDHELM_SEARXNG_ENABLED=1` 跑 `bash scripts/cloudhelm.sh up`，`searxng` 容器健康启动且仅监听 `127.0.0.1:18080`；
- 空库初始化通过；在桌面端切换项目联网开关并保存，新建任务生效。

### B6. 联网功能端到端验证

1. 离线自动测试：走 `scripts/p6_autopilot_check.py` 同款离线模型流，模拟模型依次调 `web_search` → `web_fetch` → 修改代码，验证时间线、审计和取消中断。
2. 真实联调（WSL）：启动本机 SearXNG 容器，确认 `curl 'http://127.0.0.1:18080/search?format=json&q=fastapi'` 返回 JSON 结果；让开发 Agent 调 `web_search` + `web_fetch` 查一份真实框架文档完成改动；同时验证模型传 `web_fetch("http://127.0.0.1:18080/search?format=json&q=test")` 会被 SSRF 规则拦截，且开发容器内执行 `curl` / Python `urllib` 依然全部失败。

> **后置项 B7：Agent 安装新依赖**
> 本轮不开放沙箱直接 `pip install` / `npm install`。后续需要时，在 `services/dev-runner/` 单独做“依赖缓存刷新任务”（只在指定镜像源下更新锁文件并下载离线包到项目缓存目录），由开发 Agent 发起申请、通过策略或审批后执行，不改变开发容器的断网属性。

---

## 阶段 C：部署密钥、机密文件与外部配置

这部分改动跨 Hub、数据库、Remote Agent 和 Desktop，同时彻底收口掉所有旧兼容代码：
- 删掉 `compose-r1` / `compose-r2` 双版本切换、旧的三类专用 `ReleaseManifest.variant`、`archive_runtime()` 硬编码拼装以及 `BuildDefinition` 的 `r1`～`r4` 历史分叉；
- **删掉旧的“目标机本地预置 `secret_files` + SSH 引导写 `application_secrets` + `TargetObservation.available_secret_refs` + `REFERENCE_DATABASE_REFS`”链路**，所有部署密钥和环境配置文件统一在 Hub 加密/版本化托管，由 Remote Agent 在部署时凭有效步级许可拉取、校验 SHA-256 并以 `0400` 原子落盘到目标机私有目录（节点断网重启直接复用本地已落盘版本，不依赖 Hub 在线）。

按 C1～C6 顺序推进：

### C1. 统一 Compose 契约、构建定义与 ReleaseManifest，删除旧版本双轨和便签硬编码

**修改文件**
- `packages/contracts/p1/compose_contracts.py`
- `packages/contracts/p1/build_requests.py`
- `packages/contracts/p1/delivery_records.py`
- `modules/delivery/compose.py`
- `modules/delivery/compose_fields.py`
- `modules/delivery/compose_compiler.py`
- `modules/delivery/compose_delivery.py`
- `modules/delivery/release_recipe.py`
- `modules/delivery/deployment_requirements.py`
- `modules/delivery/deployment_planning.py`
- `modules/projects/deployment_requirements.py`

**具体改动**
1. **收口 Compose 契约版本，扩展文件型密钥与环境配置文件槽位**（`compose_contracts.py`、`compose.py`、`compose_fields.py`）：
   - 删掉 `compose-r1` / `p1-compose-parser-r1` 与 `r2` 的双轨常量和 `uses_r2` 判断，统一为单一现行 Compose 契约版本；
   - `ComposeSecretSlot` 新增 `kind: Literal["env", "file"]`（必填，不留缺省兼容）：`kind == "env"` 时 `target` 校验为 `^environment\.[A-Z][A-Z0-9_]{0,63}$`；`kind == "file"` 时 `target` 校验为容器绝对路径（`^/[A-Za-z0-9][A-Za-z0-9._/-]*$`），同时带只读权限 `mode: Literal["0400", "0440"] = "0400"`；
   - 新增 `ComposeEnvConfigFileSlot`（按环境变化的非机密配置文件槽位）：`service`、`target`（容器绝对路径）、`mode: Literal["0400", "0440", "0444"] = "0444"`、`required: bool = True`；
   - `ComposeEnvironmentConfig` 新增 `config_files: dict[str, EnvironmentConfigFileRef]`（记录槽位名 → `file_version_id` 与 `content_sha256`，不存明文内容）。
2. **统一 `ReleaseManifest.variant` 和 `BuildDefinition`**（`delivery_records.py`、`build_requests.py`、`release_recipe.py`）：
   - `ReleaseManifest.variant` 收口为单一值 `"compose-archive-linux-amd64-r1"`，删除 `ARCHIVE_VARIANT`、`SITE_VARIANT`、`NODE_VARIANT` 以及 `release_recipe.py` 中按服务数量查 `_VARIANTS` 的映射；
   - 删除 `release_recipe.py` 中写死便签服务的 `archive_runtime()`；
   - 收口 `BuildDefinition`，删除 `r1/r2/r3/r4` 多版本分叉和 `compose_source is None` 的旧分支，包括内置便签在内的全部项目统一通过 `cloudhelm.project.json` + `compose.yaml` 编译生成 `ComposeReleaseSpec`。
3. **拆掉便签校验和计划步骤硬编码**（`compose_delivery.py`、`deployment_requirements.py`、`deployment_planning.py`）：
   - 删除 `compose_delivery.py` 的 `_check_notes`、`NOTES_WEB_CHECK`、`NOTES_API_CHECK`、`POSTGRES_CHECK`、`POSTGRES_ENV` 和写死的 `NGINX_WORKER_PROCESSES`、`DATABASE_URL`、`POSTGRES_PASSWORD`、固定端口 `80/8080` 校验；
   - 删除 `deployment_requirements.py` 中缺少 `delivery` 声明时的便签三服务特判（`_check_runtime`）以及禁止使用 `configs`/`x-cloudhelm` 的限制；
   - 改为统一通用规则：每个 `environment` 占位符必须对应已声明的 `parameter_contract` 或 `secret_reference_contract`（`kind == "env"`）；每个内联 `configs`、文件型密钥和环境配置文件挂载必须只读且容器目标路径不冲突；入口允许声明合法回环发布端口（`1..65535`）；允许任意数量的自定义环境变量、密钥槽和配置文件槽；
   - `deployment_planning.py` 删除 `["postgres", "backend", "frontend"]` 硬编码顺序、按项目类型写死的 `_health_checks` 探针以及写死的 `reference_owner`/`reference_app`，全部改为从 `ComposeReleaseSpec`、`ProjectDescriptor` 和数据库声明动态生成。

**验收标准**
- 通过三组 Compose 编译与计划生成测试：带自定义 `OPENAI_API_KEY` + 证书文件槽的 API 项目、带内联 `configs.nginx_conf` 的静态站、以及使用统一 `cloudhelm.project.json` + `compose.yaml` 的多服务数据库项目；代码中不再存在 `ARCHIVE_VARIANT` / `SITE_VARIANT` / `NODE_VARIANT` / `compose-r1` / `_check_notes`。

### C2. Remote Agent 接通只读文件挂载，清理便签数据库硬编码与旧本地 `secret_files` 模式

**修改文件**
- `services/remote-agent/containers.py`
- `services/remote-agent/backend.py`
- `services/remote-agent/observations.py`
- `services/remote-agent/__main__.py`
- `packages/contracts/p1/delivery_records.py`
- `packages/contracts/p1/remote_bootstrap.py`
- `modules/delivery/ssh_bootstrap.py`
- `apps/desktop/src/components/RemoteSshBootstrapModal.tsx`

**具体改动**
1. `services/remote-agent/containers.py`：
   - 新增 `_materialize_readonly_files(base_dir, deployment, role, config_files, secret_files)`：在安装实例私有目录（`<execution>/<namespace>/mounted/<revision>/<role>/`）下写出内联 `configs`、环境配置文件和文件型密钥，核对 SHA-256，设严格权限（普通配置 `0444`/`0440`，密钥文件 `0400`），防止符号链接和路径穿越；
   - 在 `service_payload` 的 `HostConfig.Mounts` 中，为每个 `spec.configs`、文件型密钥和环境配置文件追加只读 bind 挂载（`{"Type": "bind", "Source": host_path, "Target": mount.target, "ReadOnly": True}`）；
   - 容器标签记录已挂载配置摘要，供 `observations.py` 核对运行中配置是否一致；
   - 删掉 `database_service()` 的 `"postgres"` 兜底、强行给 `migration_service` 加 `aliases.append("backend")` 的便签别名补丁，以及 `database_revision()` 中写死的 `psql -U reference_owner -d reference_notes`（改为从计划声明的数据库参数与凭据读取）。
2. `services/remote-agent/backend.py` 与 `services/remote-agent/__main__.py`：
   - 删掉 `_application_url` 里写死的 `username != "reference_app"` 和 `database != "reference_notes"`；数据库 URL 格式检查只针对声明为 `delivery.database` 依赖的槽位执行，校验合法 PostgreSQL 连接串及主机名匹配声明的数据库服务名；
   - 删掉 `remote.json` 里的静态 `secret_files` 配置项、`Backend.available_secret_refs()` 和 `REFERENCE_DATABASE_REFS` 引用；启动容器前统一核对本次计划所需的全部 `env` 密钥、`file` 密钥和环境配置文件均已在节点托管目录落盘且 SHA-256 一致，缺任何一个就拒绝启动。
3. **移除旧 SSH 预置密钥和便签/站点特判**（`remote_bootstrap.py`、`delivery_records.py`、`ssh_bootstrap.py`、`RemoteSshBootstrapModal.tsx`）：
   - 删除 `REFERENCE_DATABASE_REFS`、`RemoteBootstrapRequest.application_secrets`、`RemoteBootstrapResult.secret_refs`、`RemoteBootstrapRequest.site_port` 和 `TargetObservation.available_secret_refs`；
   - 清理 `ssh_bootstrap.py` 中自动生成便签数据库密码写入 `app-secrets/` 的旧脚本和反向隧道端口按 `site_port or 58080` 写死的逻辑；
   - 清理 `RemoteSshBootstrapModal.tsx` 中“带数据库 Web 应用 vs 静态站点”的旧下拉框与 `site_port` 字段，SSH 引导只负责安装和登记通用节点。

**验收标准**
- 在 WSL 本地 Docker 上跑通一次带 `configs`（`nginx.conf`）、自定义 `env` 密钥和 `file` 证书的容器创建，验证容器内路径存在、只读、权限正确、内容摘要匹配；确认 `remote.json` 和 `TargetObservation` 不再包含 `secret_files` / `available_secret_refs`。

### C3. 抽出通用加密模块并新增 Hub 环境密钥与配置文件表

**新建/修改文件**
- 新建 `modules/secret_box.py`
- 修改 `modules/agent_runtime/model_secrets.py`（直接复用 `secret_box.py`，删除重复加解密实现）
- 新建 `modules/delivery/secret_tables.py`
- 修改 `database/migrations/hub_baseline.sql`
- 修改 `database/models.py`、`database/permissions.py`
- 修改 `.env.example`、`scripts/cloudhelm_stack.py`、`scripts/stack_runtime_io.py`

**具体改动**
1. 把 `model_secrets.py` 中的 HKDF + AES-CTR + HMAC + AAD 封装抽到 `modules/secret_box.py`，模型密钥和部署密钥共用底层原语，但各自绑定独立域前缀与主密钥文件。
2. 直接在 `database/migrations/hub_baseline.sql`、`modules/delivery/secret_tables.py` 和 `database/models.py` 中新增三张不可变版本表（按 `binding_id + name + version` 自增版本，不覆写旧版本，确保历史部署计划可追溯）：
   - `cloudhelm.environment_secrets`（元数据表）：
     - `secret_version_id`（主键，形如 `envsec-...`）
     - `project_id`, `binding_id`, `name`, `version`（唯一约束 `(binding_id, name, version)`）
     - `secret_ref`（唯一，形如 `secret://hub/<env>/<name>@v<N>`）
     - `kind`（`env` / `file`）、`content_sha256`、`size_bytes`、`filename`（可选，仅展示用）
     - `created_by`, `created_at`, `revoked_at`
   - `cloudhelm.environment_secret_payloads`（独立密文表）：
     - `secret_version_id`（主键，外键指向 `environment_secrets`）
     - `ciphertext`（加密后的明文字节，上限 256 KiB）
   - `cloudhelm.environment_config_files`：
     - `file_version_id`（主键）、`project_id`, `binding_id`, `slot_name`, `version`
     - `content_sha256`, `size_bytes`, `content_utf8`（非机密文本，上限 64 KiB）
     - `created_by`, `created_at`
3. 独立加密主密钥：单独配置 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE`（服务用户私有的 `0600` 文件，32～4096 字节），与 `CLOUDHELM_MODEL_SECRET_KEY_FILE` 完全隔离，绝不回退复用。未配置时直接返回 `delivery_secret_key_unconfigured`。Hub API 与 Worker 指向同一份 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE`，AAD 绑定 `project_id + binding_id + name + version + kind`，防止密文跨环境替换。
4. `database/permissions.py`（与 `model_config_secrets` 一致）：
   - 对 `cloudhelm_api` 授予 `environment_secrets` 的 `SELECT, INSERT` 和 `environment_secret_payloads` 的 `INSERT`，并执行 `REVOKE SELECT ON cloudhelm.environment_secret_payloads FROM cloudhelm_api`，确保 `hub-api` 读不到密文；
   - `cloudhelm_worker`（含 `/remote/v1` 通道）拥有两张表的 `SELECT` 权限，只在部署步骤许可有效时解密下发。

**验收标准**
- 空库执行 `python -B -m scripts.p1.check_database` 通过；用 `cloudhelm_api` 角色查询 `environment_secret_payloads` 被 PostgreSQL 拒绝，用 `cloudhelm_worker` 角色可以正常读取并解密；未配 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE`（即使配了 `CLOUDHELM_MODEL_SECRET_KEY_FILE`）时明确报 `delivery_secret_key_unconfigured`。

### C4. 增加 Hub 密钥与配置文件管理接口，并将预检/计划/许可切到单一托管来源

**新建/修改文件**
- 新建 `packages/contracts/p1/environment_secrets.py`
- 新建 `modules/delivery/environment_secrets.py`
- 修改 `packages/contracts/p1/deployment_prepare.py`
- 修改 `modules/delivery/environment_commands.py`
- 修改 `modules/delivery/deployment_prepare.py`
- 修改 `modules/delivery/deployment_control.py`
- 修改 `modules/delivery/deployment_planning.py`
- 修改 `modules/delivery/remote_permits.py`
- 修改 `services/hub-api/routes_delivery.py`

**具体改动**
1. Hub API 新增以下接口（需项目对应写权限，写入全部走审计记录）：
   - `POST /api/projects/{project_id}/environments/{binding_id}/secrets`：新增或轮换一个密钥版本（支持 `kind="env"` 传字符串，或 `kind="file"` 传 base64 编码文件 ≤ 256 KiB）。返回 `secret_ref`、`version`、`content_sha256`、`size_bytes`，不回显明文。
   - `GET /api/projects/{project_id}/environments/{binding_id}/secrets`：列出该环境在 Hub 托管的可用密钥元数据（含 `kind`、版本号、摘要、大小和文件名，不再拼接目标机本地列表）。
   - `POST /api/projects/{project_id}/environments/{binding_id}/config-files`：上传或更新一个非机密环境配置文件版本（UTF-8 ≤ 64 KiB），返回 `file_version_id` 和 `content_sha256`。
   - `GET /api/projects/{project_id}/environments/{binding_id}/config-files`：列出环境配置文件元数据及内容。
2. 统一部署预检、配置绑定、计划审批与许可签发校验（`deployment_prepare.py`、`environment_commands.py`、`deployment_control.py`、`deployment_planning.py`、`remote_permits.py`）：
   - 删除 `REFERENCE_DATABASE_REFS` 特殊校验和 `observed.available_secret_refs` 检查，全部改为查 Hub 的 `environment_secrets`（存在、归属同一 `binding_id`、未撤销、且 `kind` 与槽位要求一致）和 `environment_config_files`；
   - 生成的 `DeploymentPlan` 把绑定的每个 `secret_ref` 和 `file_version_id` 及其 `content_sha256` 写进 `step_inputs`，计划批准后不可变。

**验收标准**
- `python -B -m scripts.p1.check_public_contracts` 通过；新增接口测试覆盖权限拒绝、大小超限、类型不匹配（如把 `env` 密钥绑到 `file` 槽）、跨环境引用拒绝、已撤销密钥拒绝和计划预检自动匹配。

### C5. 打通 Remote Agent 拉取 Hub 托管密钥与配置文件，并更新演练脚本

**修改文件**
- `packages/contracts/p1/remote_delivery.py`
- `modules/delivery/remote_http.py`
- `modules/delivery/remote_application.py`
- `services/remote-agent/channel.py`
- `services/remote-agent/backend.py`
- 相关演练与检查脚本（`scripts/p4_*.py`、`scripts/p6_*.py`、`scripts/multi_service/*.py` 等）

**具体改动**
1. 在 `/remote/v1` 新增需要步级许可的拉取接口（`remote_http.py` 现有请求体上限 128 KB，该接口响应体上限单独设为 512 KB，单个文件型密钥上限 256 KiB）：
   - `POST /remote/v1/operations/{operation_id}/bundle-inputs`：请求携带 Remote Agent 的 Bearer Token、当前 `operation_id` 和有效步级 `permit_id`。
   - `RemoteApplication` 校验：操作属于该节点、许可未过期、计划已审批，仅解密并返回**本次计划绑定的**密钥明文与环境配置文件内容（附带各自 `content_sha256`）。
2. `services/remote-agent/channel.py` 与 `services/remote-agent/backend.py`：
   - 在 `artifact_prepare` / `runtime_input_check` 阶段，检查目标机私有目录是否已缓存对应 `secret_ref` / `file_version_id` 与 `content_sha256`；缺失时调 `bundle-inputs` 拉取，校验 SHA-256 后以原子写（临时文件 + `fsync` + `0400` + `os.replace`）落盘到目标机私有目录；
   - 容器启动与重启直接从本地已落盘目录注入环境变量和只读文件，不把明文写进日志、事件或观察上报，断网后重启目标机容器仍可正常拉起。
3. 同步更新所有测试和演练脚本（`scripts/p4_*.py`、`scripts/p6_*.py`、`scripts/multi_service/*.py`），改为通过 Hub 环境密钥接口登记测试密钥，删除旧 `secret_files` 夹具。

**验收标准**
- 跑通完整部署闭环：桌面端录入一个 API Key、上传一个 `.pem` 证书和一份环境配置文件 → 批准计划 → Remote Agent 凭许可拉取并核对摘要落盘 → 容器内读到正确环境变量、只读 `.pem` 文件和配置文件 → 断开 Hub 后重启目标机容器仍可正常拉起。

### C6. 桌面端环境密钥与配置文件管理界面

**修改文件**
- `apps/desktop/src/components/DeliveryConfigFields.tsx`
- 新建 `apps/desktop/src/components/EnvironmentSecretsPanel.tsx`
- 修改 `apps/desktop/src/DeployHubPanel.tsx` / `apps/desktop/src/components/EnvironmentDeployCard.tsx`
- 修改 `apps/desktop/src/types.ts`、`apps/desktop/src/useHub.ts`

**具体改动**
1. 在环境详情区增加“密钥与配置文件”标签或抽屉（`EnvironmentSecretsPanel.tsx`）：
   - 列表展示已登记的环境变量密钥、机密文件（显示文件名、大小、版本号和摘要，不显示明文）以及环境配置文件；
   - 提供“新增/轮换密钥”表单（切换文本 / 上传文件，限制 256 KiB，提交后立即清空组件状态）和“上传/编辑配置文件”表单（支持文本编辑或选本地文件，限制 64 KiB）。
2. 改造 `DeliveryConfigFields.tsx`：
   - 密钥槽按 `env` / `file` 类型列出该环境在 Hub 托管的可用版本，配置文件槽列出可用环境配置文件版本（不展示旧的“目标机本地”来源）；
   - 缺失必需密钥或配置文件时提供快捷内联“去录入/上传”入口，提交完成后自动回填刚生成的版本号。

**验收标准**
- 在 Windows 原生桌面端完整走通：对非便签项目做部署准备 → 界面提示缺密钥和配置文件 → 当场录入文本密钥、上传证书文件和配置文件 → 预检通过并发起部署。

---

## 阶段 D：接口同步、全量核对与文档更新

每完成一个阶段，按实际改动范围跑对应检查，不要攒到最后一起查：

### 1. 后端静态与定向检查（WSL `Ubuntu-24.04`）

```bash
cd /mnt/e/Project/CloudHelm
uv run --locked --offline --no-sync python -B -m scripts.p0.check_decisions
uv run --locked --offline --no-sync python -B -m scripts.p1.check_public_contracts
uv run --locked --offline --no-sync python -B -m scripts.p1.check_workspace_git
uv run --locked --offline --no-sync python -B -m scripts.p1.check_artifact_content
uv run --locked --offline --no-sync python -B -m scripts.p1.check_deployment_requirements
uv run --locked --offline --no-sync python -B -m scripts.p1.check_database
uv run --locked --offline --no-sync python -B -m scripts.p6_autopilot_check
```

每个阶段补充对应的定向验证脚本（新建在 `scripts/` 下或对应模块测试目录），覆盖本阶段新增逻辑和边界错误码。

### 2. 前端类型生成与构建（Windows）

```powershell
# 核对并更新 Hub OpenAPI 生成的 TS 类型
node apps/desktop/scripts/generate-agent-contract.mjs --check
# 如有变更则重新生成并再次 --check

cd apps/desktop
npm.cmd run build
```

需要原生窗口验证时（阶段 A 的预览界面、阶段 C 的密钥文件上传）在 Windows 启动 Tauri 实测，不放到 WSL 里构建。

### 3. 同步文档与进度

按改动的实际范围同步更新：
- 详细设计文档：
  - `docs/design/01-domain-collaboration.md`（Agent 联网工具与 `artifact_review` 人工测试）
  - `docs/design/03-workspace-build-resources.md`（多类型项目预览与统一构建配置）
  - `docs/design/04-release-deployment.md`（删掉 `compose-r1` 历史摘要兼容和 SSH 引导写入 `secret_files` 的旧说明，更新为单一 Compose 契约、Hub 托管密钥/机密文件/配置文件与步级许可下发）
  - `docs/design/05-security-sync-operations.md`（`web.read` 权限、部署密钥隔离与预览代理规则）
- 使用手册：`docs/development/p2-runtime.md`、`docs/development/p2-previews.md`、`docs/development/p1-delivery.md`、`docs/development/p1-hub.md`；
- 进度与支持矩阵：`PROJECT_PROGRESS.md`、`docs/acceptance/support-matrix.md`。
