# CloudHelm 项目执行计划

> 修订日期：2026-12-28（Asia/Shanghai）
> 设计依据：[云舵 CloudHelm 毕设设计书](云舵%20CloudHelm%20毕设设计书.md)（`v4.13`）与[详细设计索引](docs/design/README.md#2-版本规则)（`v4.13.0`）
> 实际进展与验证记录见[项目进度](PROJECT_PROGRESS.md)，组件基线与实测覆盖范围见[支持矩阵](docs/acceptance/support-matrix.md)。

## 1. 当前基线

| 维度 | 当前基线 | 参考入口 |
| --- | --- | --- |
| 日常开发分支 | `dev`（合入 `main` 须经 PR 且 CI `仓库验证 / check` 通过） | [GitHub 协作与合并流程](docs/GitHub协作与合并流程.md) |
| 软件版本 | `0.35.0` | [pyproject.toml](pyproject.toml) |
| 工作流应用版本 | `0.21.0`（DBOS Python `3.2.0`，单 Worker 10 队列） | [Hub Worker 说明](services/hub-worker/README.md) |
| 对外接口协议 | Hub API `hub-api-r39`、Remote `0.16.0`、Runner `0.4.0`、`overview-r1`、`sync-r1`、`inbox-r1`、`agent-stream-r1` | [契约目录](packages/contracts/README.md) · [OpenAPI 快照](packages/contracts/openapi/) |
| 数据库与迁移方式 | 线性 Alembic 增量迁移（基线 `0001_hub_baseline` → 当前 `0003_user_login_and_pairing`，业务表 `cloudhelm` 126 张 / 106 索引，与 `dbos` 分 Schema） | [Hub 数据库初始化与增量迁移](docs/development/hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列) |

各组件保持同版配对；平台数据库支持空库初始化与标准 Alembic 线性增量升级（`database.manage upgrade`），保留原有项目、任务和运行数据。业务应用数据库按 Release 绑定的线性迁移链升级，与平台迁移互不影响。

## 2. 已完成的架构演进与工程治理

系统已全面完成以“软件项目和长期运行环境”为中心的后端架构治理、桌面端体验重塑与三端真实跨机实测，相关长期架构边界定案见[项目交付与权限边界决定](docs/decisions/project-delivery-boundaries.md)：

| 主题 | 状态 | 核心交付与验收入口 |
| --- | --- | --- |
| 查询状态统一、数据库索引与数据保留清理 | 已完成 | 消除查询与领域判定漂移，补齐核心表索引、连接池预算与 15 分钟窗口清理任务 |
| Agent 内循环优化与多 Agent 接口提案协同 | 已完成 | 只读工具并发、同步原子单文件编辑、报错现场线索、语义压缩与真模型开发闭环 |
| 后端严格 DAG 架构治理、增量迁移与非 HTTP Worker 编排 | 已完成 | 25 域 17 层严格无环 DAG、拆分超千行模块、Alembic 线性增量迁移与 `x-cloudhelm.workloads` 零重叠排空交接 |
| 桌面端全量契约生成、双层体验与 Windows 安装包 | 已完成 | 528 Schema TS 契约与 222 Rust 路由白名单生成、Rust 6 项修复、账号密码/配对码登录、46 项 Vitest、38 项 Rust 单测与 NSIS 正式安装包 |
| 文档单一来源瘦身、CI 防漂移与全量跨机实测 | 已完成 | 删除过时重构过程草稿、接入 `tests.contracts.docs_consistency` 防漂移与阶段标记拦截、全量 5 套 E2E 全绿（[通用验收](docs/acceptance/universal-dev.md)）与 `O-02`～`O-06` 实机闭环（[跨机实测记录](docs/acceptance/cross-host-verification.md)） |

### 当前执行入口与回归命令

- **下一阶段入口**：转入第 3 节的正式真实 LLM 对照实验（单 Agent vs 多 Agent 与版本化证据对照）、24 小时 4 核 8G 双机混合负载容量压测与最终交付收口。
- **日常回归命令**：全部静态契约、架构/文档防漂移校验、领域集成测试与通用端到端测试入口见[日常检查与测试命令](docs/development/checks.md)，多进程全链路综合套件入口为 `uv run --locked --offline --no-sync python -B -m tests.integration.end_to_end_stack --with-unattended`。

## 3. 下一阶段目标：正式对照实验、24 小时压测与最终交付

按 [D06 实施计划与验收](docs/design/06-implementation-validation.md) 完成以下两项正式评估实验与最终交付收口：

### 3.1 真实 LLM 单 Agent vs 多 Agent 与版本化证据对照实验

- 按 [D06 §11](docs/design/06-implementation-validation.md#11-多-agent-与版本化证据实验设计) 冻结 3 类真实任务样本（简单单页、带登录和数据库的全栈 Web 应用、已有代码库跨模块改造）、独立验收脚本、指标字典与预算上限。
- 分别运行单 Agent 与多 Agent 协作，同时记录版本化输入与证据规则拦截过期验收、错误解锁与无效返工的完整事件轨迹。
- 输出可复算原始数据集与统计表（完成率、首轮验收通过率、耗时、Token 与真实费用、返工次数、合并冲突与人工介入次数），按实测如实披露结果。

### 3.2 24 小时 4 核 8G 双机混合负载容量压测

- 按 [D06 §10](docs/design/06-implementation-validation.md#10-两档部署容量测量方法) 在 `10.8.0.88`（Hub + Runner）与 `10.8.0.4`（Remote Agent）连续运行 24 小时混合负载（含周期探针、观测上报、真实开发/构建/部署、故障注入与自动修复）。
- 持续采集并保存 CPU/内存/磁盘峰值曲线、PostgreSQL 活跃连接与慢查询、DBOS 系统表与高频观测表在定期清理下的行数稳态曲线、队列延迟、唤醒耗时及容器/磁盘回收情况，按实测划定支持边界。

### 3.3 最终收口与答辩交付

- 复跑全仓 Linux CI 项与 Windows Desktop 契约/测试/构建/安装包核验，确认密钥、`.env`、私钥与备份未进入 Git。
- 汇总最终[支持矩阵](docs/acceptance/support-matrix.md)、实验报告、安装升级恢复手册与答辩演示脚本（依据 [D06 §14](docs/design/06-implementation-validation.md#14-答辩与最终交付)）。

## 4. 未决项与实测核销台账

- **当前阻塞**：无。`O-02`～`O-06` 均已完成跨机真实环境闭环实测并修复暴露缺陷，可直接推进正式对照实验与 24 小时压测。

| 编号 | 项目 | 当前状态与边界说明 |
| --- | --- | --- |
| O-02 | 独立 Runner 跨机编译中断与断网核对 | **已完成**：已在独立纯 cgroup v2 宿主跨机连接 `10.8.0.88:19443` 实测编译中途 `kill -9` 重启与 `iptables` 断网取消/恢复回收，并补齐冷重挂恢复、同机部署池复用、未暂存安全打包与纯 cgroup v2 预检（[跨机实测记录 §3.3](docs/acceptance/cross-host-verification.md#33-o-02独立-runner-跨机编译中断与断网核对)） |
| O-03 | 受信任 TLS 与隔离预览全链路 | **内网 CA 实测完成**：已用实例受信任 CA 完成三端 TLS 验签、通配符 HTTPS 预览、`__Host-ch-preview` Cookie 隔离、活跃 `wss://`/SSE 撤销 21.3ms 强断与代理失联滞留保护（[跨机实测记录 §3.2](docs/acceptance/cross-host-verification.md#32-o-03受信任-ca-httpstls-与隔离预览)）；外部公网商业域名/CA 证书留作部署环境可选配置 |
| O-04 | 多真实账号分工、跨机告警与真实模型账单 | **已完成**：已用双真实账号密码登录完成独立分工审批与 403 越权拦截、跨机双通道 HMAC Webhook 送达/超时升级/`ack` 抑制/恢复关闭，以及 22 条真实调用与供应商 API 零误差费用复算（[跨机实测记录 §3.1](docs/acceptance/cross-host-verification.md#31-o-04多账号分工跨机告警与真实模型账单核对)）；外部第三方 SaaS 值班平台与无余额接口供应商保留现有边界 |
| O-05 | 持久队列与非 HTTP Worker 编排支持 | **已完成**：已落地 `x-cloudhelm.workloads` 契约、Compose 校验、步骤规划与 Remote Agent 排空交接/心跳探针，并通过 `tests.integration.delivery.worker_orchestration` 真实 Docker 集成测试 |
| O-06 | 本机应急交还与加密备份/隔离还原 | **已完成**：已在 `10.8.0.4` 实测默认关闭拒止、`cross_reboot` 授权与 `lock→plan→execute→report→approve→decision→handback` 全流程并恢复默认关闭；在 `10.8.0.88` + `10.8.0.4` 打通在线 `CHBK1` 备份/错摘要拒收/等就绪还原、远端独立 venv 原生 `backup ledger`/`target_inventory` 及 Hub 离线备份异库 `recovery inspect`（[跨机实测记录 §3.4](docs/acceptance/cross-host-verification.md#34-o-06本机应急交还在线加密备份与离线隔离恢复)） |

## 5. 常用配套文档

- **架构与规范**：[系统架构图](docs/architecture/CloudHelm-architecture.png) · [仓库开发规范](AGENTS.md) · [支持矩阵](docs/acceptance/support-matrix.md)
- **关键设计决定**：[项目交付与权限边界](docs/decisions/project-delivery-boundaries.md) · [身份与权限](docs/decisions/identity-and-permissions.md) · [任务控制](docs/decisions/task-control.md) · [共享宿主资源](docs/decisions/shared-host-resources.md) · [许可时间协议](docs/decisions/permit-time-protocol.md) · [迁移协议](docs/decisions/migration-contract.md) · [预览访问隔离](docs/decisions/preview-access.md) · [Agent 复用](docs/decisions/agent-reuse.md)
- **日常开发与验证**：[Hub 开发](docs/development/hub.md) · [Desktop 客户端](docs/development/desktop.md) · [Agent 运行时](docs/development/agent-runtime.md) · [持续运维](docs/development/operations.md) · [日常检查脚本](docs/development/checks.md)
