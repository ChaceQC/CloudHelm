# 契约定义（`packages/contracts`）

本目录维护 CloudHelm 跨端和跨模块共享的数据模型、对外接口快照以及内置模型定价数据。所有模型只描述数据结构和纯校验规则，不依赖 `modules/`、`services/` 或数据库实现，模块之间保持单向依赖、无循环导入。

## 目录结构

| 目录 | 职责说明 |
| --- | --- |
| `common/` | 公共基础类型（`Contract`、`Identifier`、`Digest`、`Revision`、`delivery_digest`）与工程引用定义 |
| `workflow/` | 命令持久化信封、业务事件信封与 DBOS 工作流派发参数 |
| `identity/` | 主体、权限范围、规范化摘要、幂等校验规则与当前登录会话、成员角色视图 |
| `projects/` | 项目基本配置、自动化策略、项目描述文件、代码来源与部署需求分析 |
| `tasks/` | 任务生命周期控制、创建与变更请求、状态结果、工作项拆分、返工和协作消息 |
| `workspaces/` | Git 提交与文件视图、工作区记录、文件上传与修改请求、候选提交及人工接管 |
| `integration/` | 候选锁定、多工作项组合、合并队列、正式验收、产品检查、人工测试与 GitHub Actions |
| `releases/` | 容器构建请求与记录、OCI 归档校验、镜像仓库来源、Compose 规格与数据库迁移链 |
| `deployments/` | 发布清单、环境绑定、部署计划与审批、准备与就绪检查、环境密钥、许可、取消与清理 |
| `maintenance/` | 服务重启、数据备份与恢复、本机应急维护与交还审批 |
| `operations/` | 探测策略与报告、配置漂移、运行证据采样、故障单、故障调查、修复回合并与预算排序控制 |
| `agent/` | Agent 轮次输入输出、运行时上下文、会话与流式展示、模型配置与费用、工具协议及各角色工具参数 |
| `execution/` | 宿主机资源池配额、执行器预留与释放协议、开发工作盘引用 |
| `nodes/` | Remote Agent 与独立开发 Runner 的通信通道、SSH 引导安装及节点能力检查 |
| `sandboxes/` | 工作区可变开发环境生命周期、预览访问策略与预览环境实例管理 |
| `queries/` | 面向桌面端的项目概览、游标分页列表与增量同步、收件箱、交付进度、项目运维汇总与运行底座健康视图 |
| `openapi/` | 由 Hub API、Remote Agent 与 Runner 导出的 OpenAPI 快照（`hub.json`、`remote.json`、`runner.json`） |
| `data/model_prices/` | 内置官方模型定价快照（`official-model-prices-r2.json`、`official-model-prices-r3.json`） |

## 校验方式

在 WSL 仓库根目录运行以下命令，分别验证契约规则与对外 OpenAPI 快照：

```bash
.venv/bin/python -B -m tests.contracts.rules
.venv/bin/python -B -m tests.contracts.public_openapi
```

修改 `openapi/hub.json` 后，可在 Windows 端运行以下命令同步或检查桌面端类型定义：

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
```
