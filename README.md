# 云舵 CloudHelm

云舵 CloudHelm 是一款面向通用开发、多 Agent 协作、远程交付与持续运维的研发运维平台。

## 当前可用能力

目前可从源码启动 Hub 控制面、执行端组件和 Windows Desktop（已支持构建 Windows NSIS 正式安装包）。各组件保持同版配对，平台数据库支持空库初始化与标准 Alembic 线性增量升级，安装、队列与升级步骤见[Hub 开发与维护](docs/development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。使用 [`scripts/cloudhelm.sh`](scripts/cloudhelm.sh) 可按 `L1`/`L2`/`L3` 档位管理运行栈，搭配 [`infra/runtime/nginx/cloudhelm-hub.conf.template`](infra/runtime/nginx/cloudhelm-hub.conf.template) 以标准 HTTPS 接入远端 Hub，并在 `L2`/`L3` 下自动初始化与管理本地 `ResourceHost`。完整组件与协议基线见[支持矩阵](docs/acceptance/support-matrix.md#1-当前组件与协议基线)，总体设计书为 `v4.14`。

- **通用开发与多 Agent 协作**：在 WSL 启动 Hub API 与单进程 DBOS Worker，通过 [Windows Desktop](docs/development/desktop.md) 管理项目、导入 Git 源码并分析部署要求。支持主会话连续对话、运行中引导与排队、动态并行子 Agent、独立只读部署分析、流式输出与精确计费，所有模型与工具调用分别校验权限和预算（见[Agent 运行时](docs/development/agent-runtime.md)）。
- **候选验收、人工接管与合并队列**：在隔离环境中编写和构建代码，锁定[候选版本](docs/development/candidates.md)并执行[正式验收](docs/development/verification.md)、[代码审查](docs/development/review.md)与[反馈返工](docs/development/rework.md)，支持[人工接管交还](docs/development/handoffs.md)及[应用预览与可选人工测试](docs/development/previews.md)。并行产出统一通过[合并队列](docs/development/merge-queue.md)重新构建验收后合入。
- **发布部署与密钥分权**：支持[全栈便签](examples/standalone-project/README.md)、[静态站点](examples/static-site/README.md)、[Node 双服务](examples/node-pair/README.md)与[自定义服务名便签](examples/renamed-notes/README.md)等项目的 OCI 归档 Release、环境配置、Hub 托管加密密钥与逐环境预授权。由独立或同机 Runner 构建，经 [Remote Agent](docs/development/remote-agent.md) 按在线步骤许可部署。
- **持续运维与可靠恢复**：提供机内/机外双端探测、故障自动调查、审批重启、基于线上运行版本的紧急修复（见[持续运维手册](docs/development/operations.md)），以及离线[备份还原](docs/development/backup.md)、[中断恢复](docs/development/recovery.md)与本机应急交还。当前实测范围见[支持矩阵](docs/acceptance/support-matrix.md)。

## 开发与验证入口

| 用途 | 说明 |
| --- | --- |
| [Hub 开发与维护](docs/development/hub.md) | 在 WSL 按档位启停运行栈、配置 Nginx HTTPS 反代与自动管理本地 `ResourceHost`，以及数据库角色、用户与项目维护 |
| [Agent 运行时说明](docs/development/agent-runtime.md) | 配置模型与密钥，了解单轮执行、联网过滤、工具权限与预算计费规则 |
| [Windows Desktop 工作台](apps/desktop/README.md) | 构建和启动桌面客户端，连接 Hub 处理研发、审批、部署与运维操作 |
| [Git、工作区与隔离构建](docs/development/engineering.md) | 代码导入、部署要求分析、工作区读写与离线镜像构建入口 |
| [共享宿主资源与 Runner](docs/development/resources.md) | 资源池注册、配额预留与释放、[独立 Runner 通道](docs/development/independent-runner.md)及[账本恢复](docs/development/runner-ledger.md) |
| [归档交付与远端部署](docs/development/delivery.md) | 创建 Release、托管密钥与环境预授权、生成审批计划及 [Remote Agent](docs/development/remote-agent.md) 接入 |
| [持续运维与备份恢复](docs/development/operations.md) | 双端探测、故障诊断与修复、[离线备份还原](docs/development/backup.md)与[本机应急交还](docs/development/emergency-recovery.md) |
| [GitHub Actions 集成](docs/development/github-actions.md) | 为项目关联外部工作流运行记录并在授权范围内触发和反查 |
| [契约模型与 OpenAPI](docs/development/contracts-overview.md) | 查阅按 16 个业务域组织的 [契约包说明](packages/contracts/README.md) 与三份 OpenAPI 快照 |
| [日常检查脚本](docs/development/checks.md) | 运行静态契约校验、Git/OCI 检查及数据库、同步与集成验证脚本 |
| [示例项目](examples/standalone-project/README.md) | 全栈便签（附[需求规格](examples/standalone-project/requirements.md)）、[静态站点](examples/static-site/README.md)、[Node 双服务](examples/node-pair/README.md)与[改名便签](examples/renamed-notes/README.md) |

## 技术栈

- **控制面（Hub）**：FastAPI、Pydantic、SQLAlchemy、PostgreSQL（业务表与 DBOS 分 Schema）、Alembic。
- **持久工作流与 Agent 运行时**：DBOS Python + PydanticAI（模块化单体，10 队列单 Worker 运行时）。
- **桌面端**：Tauri 2、React、TypeScript（当前支持 Windows）。
- **执行与交付端**：Docker、Docker Compose、BuildKit、系统 Git、独立/同机 Runner 与 Remote Agent。

> 权限提示：代码写入、候选提交、审批部署和运维处置均需单独授权，不会因默认成员角色自动放开，详见[工程开发说明](docs/development/engineering.md)。

## 文档导航

- [总体设计书：云舵 CloudHelm 毕设设计书（v4.14）](./云舵%20CloudHelm%20毕设设计书.md)
- [详细设计索引](docs/design/README.md)
- [D06：实施计划与验收](docs/design/06-implementation-validation.md)
- [系统架构图与评审](docs/architecture/)
- [项目执行计划](PROJECT_PLAN.md)
- [项目进度记录](PROJECT_PROGRESS.md)
- [支持矩阵](docs/acceptance/support-matrix.md)
- [仓库开发规范](AGENTS.md)
- [GitHub 协作与合并流程](docs/GitHub协作与合并流程.md)

## 仓库协作

公开仓库：[ChaceQC/CloudHelm](https://github.com/ChaceQC/CloudHelm)。默认主分支为 `main`，日常开发在 `dev` 进行，合并前须通过 PR 与 CI 校验，规则见 [GitHub 协作与合并流程](docs/GitHub协作与合并流程.md)。
