# 云舵 CloudHelm

云舵 CloudHelm 是一款面向多 Agent 协作开发、远程交付与持续运维的平台。

## 当前可用能力

目前可以从源码启动 Hub 和 Windows 开发版 Desktop，尚未打包正式安装包。开发环境使用同版组件和独立空库；安装步骤见 [Hub 开发与维护](docs/development/p1-hub.md#2-数据库初始化)。当前软件版本见 [pyproject.toml](pyproject.toml)，总体设计书版本为 `v4.13`。

在本地开发环境中，目前已支持以下流程：

- 在 WSL 启动 Hub API 与单个后台 Worker，管理用户、项目和成员角色，并通过 [Windows Desktop](docs/development/p1-desktop.md) 提交、跟踪或取消任务。
- 在任务页启动或继续 Agent 运行，查看文件改动、工具调用结果和等待状态。每轮运行都受时长、输出上限、防死循环规则和费用预算约束；所有模型请求逐笔记录，模型调用与工具执行分别做权限校验，详见 [Agent 运行时说明](docs/development/p2-runtime.md)。
- 在隔离环境中编辑并构建示例项目或已导入的 Git 仓库，将产出锁定为可复现的[候选版本](docs/development/p2-candidates.md)。可对候选版本执行[自动验收](docs/development/p2-verification.md)、[代码审查](docs/development/p2-review.md)和[退回返工](docs/development/p2-rework.md)，也可由[人工接管修改后交还](docs/development/p2-handoffs.md)。进入[合并队列](docs/development/p2-merge-queue.md)后，系统会对最终合入结果重新构建、验收和审查。
- 为[静态站点](examples/static-site/README.md)、[Node 双服务](examples/node-pair/README.md)和[便签应用](examples/renamed-notes/README.md)打包归档 Release 并制定部署计划，在 Desktop 中核对摘要后审批。远端节点实际部署流程见 [Remote Agent 说明](docs/development/p1-remote-agent.md)。
- 开发环境支持[应用预览与可选人工测试](docs/development/p2-previews.md)。正式客户端的预览入口默认关闭，当前支持范围见[支持矩阵](docs/acceptance/support-matrix.md)。

## 开发与验证入口

| 用途 | 说明 |
|---|---|
| [Hub 开发与维护](./docs/development/p1-hub.md) | 在 WSL 安装依赖、配置数据库角色、初始化用户与项目，一键或手动启停 API 与 Worker |
| [Agent 运行时说明](./docs/development/p2-runtime.md) | 配置模型与密钥，了解每轮 Agent 运行的权限、工具和预算限制 |
| [Windows Desktop 工作台](./apps/desktop/README.md) | 构建和启动 Windows 桌面客户端，连接 Hub 执行研发、审批与诊断操作 |
| [Git、工作区与隔离构建](./docs/development/p1-engineering.md) | 代码导入、工作区读写、离线镜像构建的入口与限制 |
| [共享宿主资源与 Runner](./docs/development/p1-resources.md) | 资源池注册、资源预留与释放、执行结果核对 |
| [归档交付与部署审批](./docs/development/p1-delivery.md) | 创建 Release、管理环境配置、生成与审批部署计划 |
| [日常检查脚本](./docs/development/checks.md) | 接口定义校验、Git 与镜像检查，以及按需运行的数据库和集成验证脚本 |
| [P0 历史对接验证复现](./docs/development/p0-seams.md) | 按历史提交复现早期框架验证；兼容版本见[组件基线](./docs/decisions/p0/component-baseline.md)与[验证总结](./docs/acceptance/p0/seam-summary.md) |
| [核心模型与接口定义](./docs/development/p0-decisions.md) | 查看 [P0 领域模型与 Schema](./packages/contracts/p0/README.md) 及 [Hub 接口与内部类型](./packages/contracts/p1/README.md) |
| [全栈便签示例项目](./examples/standalone-project/README.md) | 使用 Compose 在 WSL 运行 React + FastAPI + PostgreSQL + Alembic 的示例应用，配套说明见[首链规格](./docs/implementation/reference-chain.md) |
| [五套 HTML 界面原型](./examples/desktop-examples.md) | 任务看板、部署航线、对象工作台、事件卷宗与命令中心，本地直接打开浏览交互方案 |

## 技术栈

- **后端控制面（Hub）**：FastAPI、Pydantic、SQLAlchemy、PostgreSQL、Alembic。
- **持久工作流与 Agent 运行时**：DBOS Python + PydanticAI（单 Agent 开发/验证/审查/返工链路已接入，多 Agent 协作与持续运维按计划推进）。
- **桌面端**：Tauri 2、React、TypeScript（当前支持 Windows）。
- **构建与交付环境**：Docker、Docker Compose 与系统 Git。

> 权限提示：写代码、提交候选和申请执行等工程操作都需要单独授权；已有项目所有者或角色不会自动获得新增的工程权限，详见[工程开发说明](./docs/development/p1-engineering.md)。

## 文档导航

- [总体设计书：云舵 CloudHelm 毕设设计书 v4.13](./云舵%20CloudHelm%20毕设设计书%20v4.12.md)
- [详细设计索引](./docs/design/README.md)
- [D06：实施计划与验收标准](./docs/design/06-implementation-validation.md)
- [项目执行计划](./PROJECT_PLAN.md)
- [架构图与评审记录](./docs/architecture/)
- [仓库开发规范](./AGENTS.md)
- [项目进度记录](./PROJECT_PROGRESS.md)
- [GitHub 协作与合并流程](./docs/GitHub协作与合并流程.md)

## 仓库协作

公开仓库地址：[ChaceQC/CloudHelm](https://github.com/ChaceQC/CloudHelm)。默认主分支为 `main`，日常开发在 `dev` 进行，具体规则见 [GitHub 协作与合并流程](./docs/GitHub协作与合并流程.md)。
