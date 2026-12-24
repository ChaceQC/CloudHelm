# 日常定向检查

仓库当前只保留日常开发所需的核心检查。已完成阶段的 SDK 与远端框架对接验证、全链路工程脚本、故障注入和历史候选重验脚本都已移除，不再留在工作树中维护。

下表中的 Linux 后端检查在 WSL `Ubuntu-24.04` 的仓库根目录运行，使用已锁定的 Python 环境；Windows Desktop 相关命令在后文单独列出，直接在 Windows 执行。纯文档改动无需重跑业务、数据库、模型或容器检查。

| 入口 | 检查内容 | 何时运行 |
|---|---|---|
| `python -B -m scripts.p0.check_decisions` | 完整决定 JSON Schema 与七类核心纯函数校验 | CI 或修改相关契约时 |
| `python -B -m scripts.p1.check_public_contracts` | Hub、Remote 与 Runner 三份 OpenAPI 接口定义校验（不进入数据库 lifespan） | CI 或修改 HTTP 接口时 |
| `python -B -m scripts.p1.check_workspace_git` | Git 文件视图、安全路径、符号链接与读取大小限制 | CI 或修改文件/Git 逻辑时 |
| `python -B -m scripts.p1.check_deployment_requirements` | 临时 PostgreSQL、Git 导入登记和 Hub 只读查询。核对提交归属、权限、项目描述缺失与无效、手动选文件、草稿试查和执行限制 | 修改源码部署检查时。使用本地 Git 传输、临时存储目录和测试会话，不依赖外网或模型 |
| `python -B -m scripts.p1.check_deployment_materials` | 文件范围、脱敏、草稿检查、依据行号和差异生成 | 修改部署分析材料或输出检查时，离线运行 |
| `python -B -m scripts.p1.check_deployment_analysis` | 临时 Hub 和托管 Git 上的只读分析、费用、撤权、取消、重复提交、采纳、切换提交及开发输入 | 修改分析、采纳或开发任务入口时，使用离线模型响应 |
| `python -B -m scripts.p1.check_project_writable_paths` | 临时工作区接管、交还、跨项写入限制、新增文件及组合与合并候选的文件来源 | 修改开发范围或分工时，停在待验收的合并候选 |
| `python -B -m scripts.static_site.check_inputs` | 单站点与便签构建声明、范围、锁文件变更、错误服务键、镜像与平台 | 修改构建定义或制品绑定时。完整的 WSL 和独立 Runner 重放见[第三批验收记录](../acceptance/static-site-release.md) |
| `python -B -m scripts.p1.check_artifact_content` | 合成 OCI tar 的内容、摘要、文件列表与超限拒绝 | CI 或修改制品打包逻辑时 |
| `python -B -m scripts.p1.check_database` | 临时 PostgreSQL 实例初始化、角色权限、并发互斥与事务回滚 | 按需（自动创建并清理独立临时库） |
| `python -B -m scripts.p1.check_preview_stage_a` | `web_http`/`api_http`/`none` 预览声明、代理路由、防火墙规则、预览配置解析及 `artifact_review` 产物核验完成流程 | 修改多类型预览或人工测试逻辑时 |
| `python -B -m scripts.p1.check_preview_containers` | 临时 systemd 下的静态站、Node 双服务和纯 FastAPI 真实容器预览、iptables 隔离与 TLS 代理 | 需在 WSL root 临时 systemd 环境下按需运行 |
| `python -B -m scripts.p1.check_web_tools_stage_b` | URL/SSRF 拦截、302 跳内网、`named-r5` 协议、SearXNG 适配、HTML 提取、项目开关、配额、撤权与防死循环 | 修改 Agent 联网工具或安全检查时 |
| `python -B -m scripts.p1.check_secrets_stage_c` | `compose-r2` 收口、主密钥隔离、Hub 密钥与配置文件接口、步级许可下发、容器只读挂载（`0400`/`0444`）、纯 API `/health` 探测与断网重启 | 修改部署密钥、配置文件挂载或远端健康探测时 |
| `python -B -m scripts.p1.check_sync` | 快照、持久化分发回滚/去重、流与权限重建及短窗口 HTTP SSE | 同步逻辑改动时按需（仅用独立临时库，不启动 worker、模型或远端服务） |
| `python -B -m scripts.p6_autopilot_check` | 单/多 Agent 全自动开发、验收、返工、合入完成、Release 与部署预检、边界刹停及故障自动调查/一键处置 | 自动推进或待办聚合改动时按需（单隔离临时库 + DBOS + 离线模型流，不启动 Docker 或外部网络） |
| `python -B -m scripts.p6_autopilot_resume_check` | 暂停后恢复、接管后交还和 gzip 模型流 | 自动续跑逻辑改动时按需 |
| `python -B -m scripts.p6_autopilot_release_check` | 本机 HTTPS 通道与三份归档的自动预检 | 使用隔离库和合成镜像，跨机源码交付按[演示流程](demo-workflow.md)另测 |
| `python -B -m services.dev-runner.development_storage_maintenance verify-pool` | 开发存储维护检查（底层调用 `scripts.p1.probe_development_storage`） | 按需在 WSL 环境执行 |
| `python -B docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:58080` | 独立示例便签项目 HTTP 验证脚本（保持原文件不变） | 已启动示例服务时按需执行 |

前四项可以加上 `uv run --locked --offline --no-sync` 前缀运行。数据库与存储检查不属于日常静态检查，不用在每次改动后重复执行。示例项目的独立 HTTP 验证脚本和 manifest 被工程源码校验引用，不要随意改动。

CI（工作流名称“仓库验证”，必需检查 `check`）覆盖仓库结构、UTF-8 编码、忽略规则、锁定依赖、源码语法、契约与示例项目 OpenAPI、Git/OCI 检查、依赖锁及前端构建。旧的三套 Tauri 示例已移除；HTML 界面原型不引入额外的 npm 或 Rust 工具链。

## Windows Desktop

修改 Hub 的 Agent 或 GitHub Actions 项目概览接口后，先在仓库根目录运行 `node apps/desktop/scripts/generate-agent-contract.mjs --check`，核对 Agent 与 GitHub Actions 项目概览的生成类型都与 Hub OpenAPI 一致。若提示类型过期，按同一脚本不带 `--check` 时输出的内容更新 [Agent 与 Actions 类型](../../apps/desktop/src/agent-contract.generated.ts)，再核对一次。CI 在安装前端依赖前执行这项检查，单独运行 `npm.cmd run build` 不会检查生成文件与 OpenAPI 是否一致。

正式桌面端工程在 `apps/desktop/`。在 Windows 下运行 `npm.cmd ci --no-audit --no-fund`、`npm.cmd run build` 及所需的 Tauri 构建命令，详细说明见[客户端说明](p1-desktop.md)。CI 只构建前端，Rust/Tauri 与 WebView2 的原生运行检查在 Windows 本机单独完成，不在 WSL 中构建桌面端。

## HTML 界面原型

直接打开 `examples/p1-5-html/index.html`，即可从总览页切换查看五套独立布局的静态原型。页面全部采用原生 HTML、CSS 和 JavaScript，无需安装依赖；本地 HTTP 预览方式见[示例入口](../../examples/desktop-examples.md)。

需要核对视觉和基础交互时，可用 Windows Edge Playwright 检查页面渲染、链接、脚本语法和界面状态展示，不调用后端接口、数据库、模型或容器。

## 历史脚本与覆盖范围

完整的 P0、P1.1、P1.2 和 P1.3-01 验证脚本已归档在历史提交中。之前移除的 80 份历史 JSON 记录可从提交 `b20a5e30fd0f3ddea50b7a7dc9b8e0fc3fbe1df1` 查回，并按其记录的源码提交与环境独立检出复现，具体做法见[取回历史脚本](p0-seams.md#取回历史脚本)。示例项目的 InputSet 和独立验收脚本仍在仓库中保留；历史文档里已失效的源码相对链接请切回对应提交查看。

当前保留的日常检查未覆盖完整 SDK 组合、真实 HTTP/worker/构建链路、Task 并发故障和物理资源执行回归。改动涉及这些高风险路径时，需按实际风险另行做定向验证。
