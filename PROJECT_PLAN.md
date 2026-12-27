# CloudHelm 项目执行计划

> 修订日期：2026-12-27（Asia/Shanghai）
> 设计依据：[云舵 CloudHelm 毕设设计书](云舵%20CloudHelm%20毕设设计书.md)（`v4.13`）与[详细设计索引](docs/design/README.md#2-版本规则)（`v4.13.0`）
> 实际进展与验证记录见[项目进度](PROJECT_PROGRESS.md)，各能力实测覆盖范围见[支持矩阵](docs/acceptance/support-matrix.md)。

## 1. 当前基线

| 维度 | 当前基线 | 参考入口 |
| --- | --- | --- |
| 日常开发分支 | `dev`（合入 `main` 须经 PR 且 CI `仓库验证 / check` 通过） | [GitHub 协作与合并流程](docs/GitHub协作与合并流程.md) |
| 软件版本 | `0.35.0` | [pyproject.toml](pyproject.toml) |
| 工作流应用版本 | `0.21.0`（DBOS Python `3.2.0`，单 Worker 10 队列） | [Hub Worker 说明](services/hub-worker/README.md) |
| 对外接口协议 | Hub API `hub-api-r38`、Remote `0.16.0`、Runner `0.4.0`、`overview-r1`、`sync-r1`、`inbox-r1`、`agent-stream-r1` | [契约目录](packages/contracts/README.md) · [OpenAPI 快照](packages/contracts/openapi/) |
| 数据库与迁移方式 | 线性 Alembic 增量迁移（基线 `0001_hub_baseline` → 当前 `0002_schema_migration_history`，业务表 `cloudhelm` 124 张 / 105 索引，与 `dbos` 分 Schema） | [Hub 数据库初始化与增量迁移](docs/development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列) |

各组件保持同版配对；平台数据库支持空库初始化与标准 Alembic 线性增量升级（`database.manage upgrade`），保留原有项目、任务和运行数据。业务应用数据库仍按 Release 绑定的线性迁移链升级，与平台迁移互不影响。

## 2. 后端模块重构与全自动交付路线（阶段 0～8，共 42 项）

当前主线围绕[后端重构总计划](docs/implementation/backend-refactor/README.md)推进，将系统重心从“所有流程挂靠开发 Task”调整为“以软件项目和长期运行环境为中心”，实现[一次提交需求自动完成开发、上线和持续运维](docs/implementation/backend-refactor/00-automation.md)，同时保留从任意提交、Release 或环境独立切入的能力。

权限与环境预授权规则以[阶段 0 决定](docs/decisions/2026-12-25-backend-phase-0.md)为准，开发后按服务确定运行配置和缺项补齐规则见[部署配置专题](docs/implementation/backend-refactor/08-deployment-config.md)。改前入口清单、隔离测试项目与首页 SQL 实测基线保存在 [legacy.md](docs/acceptance/backend-refactor/legacy.md)、[fixtures.md](docs/acceptance/backend-refactor/fixtures.md) 与 [baseline.md](docs/acceptance/backend-refactor/baseline.md)。

| 阶段 | 工作项 | 当前状态 | 专题文档与验证记录 | 阶段交付目标 |
| --- | --- | --- | --- | --- |
| 0 | `PRE-01～03`、`AUTO-01` | 已完成 | [总计划](docs/implementation/backend-refactor/README.md#pre-01) · [阶段 0 记录](docs/acceptance/backend-refactor/phase-0.md) | 确定权限与预授权规则，统一任务启动与恢复入口，支持按交付目标推进部署 |
| 1 | `DEV-01～05`、`AUTO-02` | 已完成 | [开发与合入](docs/implementation/backend-refactor/01-development.md) · [阶段 1 记录](docs/acceptance/backend-refactor/phase-1.md) | 自动开发、暂停恢复、人工接管、多轮返工、合并队列与发布请求交接 |
| 2 | `RUN-01～05` | 已完成 | [工程操作与宿主](docs/implementation/backend-refactor/02-execution.md) · [阶段 2 记录](docs/acceptance/backend-refactor/phase-2.md) | 工程操作统一索引、资源按操作预留、非 Task 独立部署分析与故障调查、同机容量统一核算 |
| 3 | `LAY-01～04` | 已完成 | [目录与文档重整](docs/implementation/backend-refactor/03-layout.md) · [阶段 3 记录](docs/acceptance/backend-refactor/phase-3.md) | 拆分 `scripts/` 与 `tests/`、按 16 个业务域重组 `packages/contracts/`、清除源码/协议阶段标识、清理并修准全仓文档 |
| 4 | `REL-01～05`、`AUTO-03` | 已完成 | [源码、构建与发布](docs/implementation/backend-refactor/04-release.md) · [阶段 4 记录](docs/acceptance/backend-refactor/phase-4.md) | 从最终提交推导服务配置清单、隔离验证并生成独立 Release、按环境顺序准备部署 |
| 5 | `ENV-01～05`、`AUTO-04` | 已完成 | [环境、部署与维护](docs/implementation/backend-refactor/05-environment.md) · [阶段 5 记录](docs/acceptance/backend-refactor/phase-5.md) | 按服务绑定环境运行配置、在预授权范围内自动部署与健康观察、统一重启/备份/恢复入口 |
| 6 | `OPS-01～04`、`AUTO-05` | 已完成 | [监测、故障与修复](docs/implementation/backend-refactor/06-operations.md) · [阶段 6 记录](docs/acceptance/backend-refactor/phase-6.md) | 准确采样、故障复发不漏报、自动调查与授权处置、从线上版本建分支修复再上线并确认恢复 |
| 7 | `QRY-01～03`、`AUTO-06` | 已完成 | [查询、同步与联验](docs/implementation/backend-refactor/07-integration.md#qry-01) · [阶段 7 记录](docs/acceptance/backend-refactor/phase-7.md) | 首页与待办分页批量加载、压低日志订阅与摘要 SQL 开销、跑通无人值守端到端场景 |
| 8 | `CUT-01～02` | 已完成 | [同版安装与联验](docs/implementation/backend-refactor/07-integration.md#cut-01) · [阶段 8 记录](docs/acceptance/backend-refactor/phase-8.md) | 空库安装同版全组件，按无人值守场景与联验清单完成整体验收 |

### 当前执行入口与验收方式

- **重构收官状态**：后端模块重构阶段 0～8（共 42 项）已全部完成并验收通过，旧入口清单逐项清零。
- **下一阶段入口**：转入第 3 节产品集成交付与论文对照评估（Windows/Linux 正式安装包、24 小时两档容量测试、单/多 Agent 对照实验及生产级 TLS/跨机实测）。
- **日常回归命令**：后端静态检查与集成/端到端测试入口统一见[日常检查脚本](docs/development/checks.md)，阶段 8 综合套件入口为 `uv run --locked --offline --no-sync python -B -m tests.integration.cutover --with-auto06`。

## 3. 重构完成后的产品交付与整体验收目标

阶段 0～8 后端重构与无人值守联验全部通过后，按 [D06 实施计划与验收](docs/design/06-implementation-validation.md) 推进最终产品交付、容量实测与论文对照实验：

### 3.1 双端正式安装包与端到端体验

- 输出 Windows 与 Linux Desktop 正式安装包，在未预装开发工具链的桌面环境中完成安装、升级、断线增量同步、权限变化与全流程人工操作验收（依据 [D06 §8～9](docs/design/06-implementation-validation.md#8-产品集成与综合评估)）。
- 核对预览隔离、审批对象摘要、错误引导与本机命令回执在双端原生窗口中的一致表现。
- 验收标准覆盖未安装 Git/Docker/Python 的纯用户机器，从登录、建项、审批到故障处置全程可通过界面完成。

### 3.2 24 小时两档整机容量测试

- 按 [D06 §10](docs/design/06-implementation-validation.md#10-两档部署容量测量方法) 在真实 4 核 8GB Linux 宿主机实测“同机 light”与“独立 Runner”两档 24 小时混合负载。
- 记录内存、CPU、磁盘峰值、PostgreSQL 活跃连接、检查点增长、队列延迟、残留容器与磁盘回收，按实测数据划定支持边界。
- 压测前预先锁定资源阈值与混合场景脚本，区分被动等待耗时与实际执行耗时，结论按“通过”“条件支持”“不支持”三档如实披露。

### 3.3 单/多 Agent 与版本化证据对照实验

- 按 [D06 §11](docs/design/06-implementation-validation.md#11-多-agent-与版本化证据实验设计) 提前冻结任务样本、独立验收资产、指标字典、重复顺序与预算上限。
- 完成事件轨迹对照、真实单会话 vs 多会话交付对照及 Prompt 缓存辅助实验，输出可复算统计表、费用覆盖率与失败归因，如实披露多 Agent 在简单任务上未必占优的情况。
- 保留原始分子、分母、去重键与排除原因，确保被测系统自报状态不充当评分标准，未知费用与缺失观测不按零值折算。

### 3.4 生产级 TLS、通知渠道与跨机实测

- 补齐正式公网域名与 TLS 证书（含预览代理断开确认）、生产通知渠道与值班升级、跨机构建重启与断网恢复核对，以及多真实账号独立人工审批（依据 [D06 §14](docs/design/06-implementation-validation.md#14-答辩与最终交付)）。
- 汇总最终[支持矩阵](docs/acceptance/support-matrix.md)，严格区分“已实现”“自动验证”“人工验收”和“未完成”。
- 同步产出答辩演示脚本、安装升级与恢复手册、开放接口快照、容量与对照实验原始数据集。

## 4. 当前未决项与阻塞登记

- **当前阻塞**：无。后端重构阶段 0～8 已全部收官，可按第 3 节推进产品交付与评估实验。
- **已知未决项与待补验证清单**：

| 编号 | 未决项 | 现状与计划处理时机 |
| --- | --- | --- |
| O-02 | 独立 Runner 跨机编译中断与断网核对 | 尚未在独立 Linux 主机实测 BuildKit 编译中途重启 Runner 或切断 `runner/v1` 网络后的原操作核对与资源回收；安排在重构后跨机实测补齐 |
| O-03 | 正式域名、生产 TLS 与客户端预览入口 | 本地 WSL/Windows 缺少独立公网域名与正式证书，正式客户端预览入口保持默认关闭；待生产级 TLS 实测后按支持矩阵评估开放 |
| O-04 | 独立多账号人工验收、生产通知与真实账单 | 既有演练多由单人受托或离线模拟推进；多真实账号独立审批、生产告警渠道值班升级与付费模型实际账单核对纳入重构后整体验收 |
| O-05 | 持久队列与非 HTTP Worker 编排支持 | **已完成**：已在 D03/D04 与 `delivery.md` 定案规则，落地 `x-cloudhelm.workloads` 契约、Compose 校验、步骤规划与 Remote Agent 排空交接/心跳探针，并通过 `tests.integration.delivery.worker_orchestration` 真实 Docker 集成测试 |
| O-06 | 生产本机应急模式与生产备份保护 | 已在隔离环境演练停写盘点、维护锁与双向交还，但生产本机应急入口保持关闭，跨机整机重启恢复与生产备份保护待整体验收补齐 |

## 5. 常用配套文档

- **架构与规范**：[系统架构图](docs/architecture/CloudHelm-architecture.png) · [仓库开发规范](AGENTS.md) · [支持矩阵](docs/acceptance/support-matrix.md)
- **关键设计决定**：[身份与权限](docs/decisions/identity-and-permissions.md) · [任务控制](docs/decisions/task-control.md) · [共享宿主资源](docs/decisions/shared-host-resources.md) · [许可时间协议](docs/decisions/permit-time-protocol.md) · [迁移协议](docs/decisions/migration-contract.md) · [预览访问隔离](docs/decisions/preview-access.md) · [Agent 复用](docs/decisions/agent-reuse.md)
- **日常开发与验证**：[Hub 开发](docs/development/hub.md) · [Desktop 客户端](docs/development/desktop.md) · [Agent 运行时](docs/development/agent-runtime.md) · [持续运维](docs/development/operations.md) · [日常检查脚本](docs/development/checks.md)
