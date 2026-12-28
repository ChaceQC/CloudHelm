# 契约定义（`packages/contracts`）

本目录维护 CloudHelm 跨端和跨模块共享的数据模型、对外接口快照以及内置模型定价数据。所有模型只描述数据结构和纯校验规则，不依赖 `modules/`、`services/` 或数据库实现，模块之间保持单向依赖、无循环导入。

## 目录结构

| 目录 | 职责说明 |
| --- | --- |
| `common/` | 公共基础类型（`Contract`、`Identifier`、`Digest`、`Revision`、`delivery_digest`）与工程引用定义 |
| `workflow/` | 命令持久化信封、业务事件信封与 DBOS 工作流派发参数 |
| `identity/` | 主体、权限范围、规范化摘要、幂等校验规则与当前登录会话、成员角色视图 |
| `projects/` | 项目基本配置、自动化策略、项目描述文件、代码来源与部署需求分析 |
| `tasks/` | 任务生命周期控制、创建与变更请求、状态结果、工作项拆分、返工、协作消息以及公共接口变更提案与处理契约（`proposals.py`） |
| `workspaces/` | Git 提交与文件视图、工作区记录、文件上传与修改请求、候选提交及人工接管 |
| `integration/` | 候选锁定、多工作项组合、合并队列、正式验收、产品检查、人工测试与 GitHub Actions |
| `releases/` | 容器构建请求与记录、OCI 归档校验、镜像仓库来源、Compose 规格与数据库迁移链 |
| `deployments/` | 发布清单、环境绑定、部署计划与审批、准备与就绪检查、环境密钥、许可、取消与清理 |
| `maintenance/` | 服务重启、数据备份与恢复、本机应急维护与交还审批 |
| `operations/` | 探测策略与报告、配置漂移、运行证据采样、故障单、故障调查、修复回合并与预算排序控制 |
| `agent/` | Agent 轮次输入输出、运行时上下文、会话与流式展示、模型配置与费用、工具协议（`named-r6`/`named-coordinator-r3` 等）及各角色工具参数（含简化后的同步编辑 `workspace_edits.py` 与沙箱命令校验 `workspace_sandbox.py`） |
| `execution/` | 宿主机资源池配额、执行器预留与释放协议、开发工作盘引用 |
| `nodes/` | Remote Agent 与独立开发 Runner 的通信通道、SSH 引导安装及节点能力检查 |
| `sandboxes/` | 工作区可变开发环境生命周期、预览访问策略与预览环境实例管理 |
| `queries/` | 面向桌面端的项目概览、游标分页列表与增量同步、收件箱、交付进度、项目运维汇总与运行底座健康视图 |
| `openapi/` | 由 Hub API、Remote Agent 与 Runner 导出的 OpenAPI 快照（`hub.json`、`remote.json`、`runner.json`） |
| `data/model_prices/` | 内置官方模型定价快照（`official-model-prices-r2.json`、`official-model-prices-r3.json`） |

## 近期关键契约说明

- **`tasks/proposals.py`**：定义多 Agent 公共接口与可写路径变更提案契约，涵盖提案提交/等待/查询（`ProposeInterfaceChange`、`AwaitInterfaceProposal`、`ListInterfaceProposals`）、协调与人工处理结论（`InterfaceChangeDecision`、`ResolveInterfaceProposalRequest`）、提案与通知视图（`InterfaceChangeProposalView`、`InterfaceChangeNoticeView`、`InterfaceProposalListView`）及领域事件负载（`InterfaceProposalEvent`）。
- **`agent/workspace_edits.py`**：同步单文件编辑参数（`WorkspaceCreateFile`、`WorkspaceApplyPatch`、`WorkspaceDeleteFile`）精简为仅传 `workspace_id`、`path` 与编辑内容，不再要求调用方手传预期工作区版本、写入版本和清单摘要，由服务端自动核对工作区状态与实时可写范围。
- **`agent/workspace_sandbox.py`**：放宽隔离开发沙箱的常用测试与调试命令白名单（含多语言工具链、`sqlite3`/`psql`/`redis-cli`、常规文本/文件命令以及 `env`、`timeout`、`xargs`、`sh -c`/`bash -c` 和经语法检查的 `python -c`/`node -e`），通过 `SandboxCommandError` 返回脱敏拒绝原因与可用命令列表，继续拦截网络外联、提权、容器逃逸、敏感路径、危险环境变量及越出 `/workspace` 的路径。
- **`agent/turns.py` 与 `agent/tool_protocol.py`**：开发角色工具协议升级至 `named-r6`（28 个基础开发工具 + 8 个多人协作工具 = 36 个），协调角色升级至 `named-coordinator-r3`（7 个只读工具 + 2 个可选联网工具 = 9 个）。

## 校验方式

在 WSL 仓库根目录运行以下命令，分别验证契约规则与对外 OpenAPI 快照：

```bash
.venv/bin/python -B -m tests.contracts.rules
.venv/bin/python -B -m tests.contracts.public_openapi
```

修改 `openapi/hub.json` 后，可在 Windows 端运行以下命令同步或检查桌面端全量类型与路由定义（完整协议版本与路径统计见[支持矩阵 §1](../../docs/acceptance/support-matrix.md#1-当前组件与协议基线)）：

```powershell
node apps/desktop/scripts/generate-hub-contract.mjs --check
```
