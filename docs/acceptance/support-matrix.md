# 支持矩阵 r20

> 修订日期：2026-12-17（Asia/Shanghai）
> 本次更新增加[多 Agent 分工与文件权限](p3/p02.md)，桌面端与 Hub 配对 `p1-hub-api-r13`。独立 Runner、正式预览和远程部署仍按原范围验证。
> 历史原始 JSON 已于 2026-10-24 移除，需要追溯可看提交 `b20a5e3`。

相关记录：[P1.2 记录](p1/p1-2.md)、[P1.1 记录](p1/p1-1.md)、[示例项目规格](../implementation/reference-chain.md)、[A01](p0/A01.md)、[A02](p0/A02.md)、[P0 拓扑快照](p0/topology-s2413-r2.md)、[s2413 决定](../decisions/p0/s2413-development-envelope.md)、[示例适用决定](../decisions/p0/reference-applicability.md)和[P0 出口评审](p0/exit-review.md)。每条验证结论只对应当时测过的版本、输入和环境。

## 1. 已验证支持的能力

以下能力已在对应版本和环境中测过（接口检查和实机运行分开记）：

| 能力 | 已验证范围与依据 | 还没覆盖的部分与限制 |
|---|---|---|
| P3 便签任务的手动分工 | [P01](p3/README.md) 和 [P02](p3/p02.md) 在隔离环境验证分工、工作区隔离、越权写入拒绝及文件转交 | 桌面端已构建，尚未完成原生操作和两名开发者的联合交付 |
| 首次安装归档中断的手动清理 | 源码 `0.9.0`、迁移 `0010_p1_archive_closeout`；旧 SQLite 作废/重启和隔离 PostgreSQL/HTTPS 42 项检查通过，并只读核对原目标库和现场，见 [C06/C07](p1/archive-closeout.md) | 仅适用于起始修订 0、空环境、没进运行阶段的首次归档；部分输入用测试夹具，原目标尚未实际解锁，磁盘占用保持。未覆盖完整交付、P4 恢复和人工验收 |
| 归档总时限与回执补报 | 源码 `0.8.2`；进程组总时限、慢流阻塞、转换/CLI 中断、完成凭据校验、原结果补报和本地账本收齐通过定向测试，见[进度](../../PROJECT_PROGRESS.md#2026-10-27p1-剩余收尾与-p2-入口核对) | HTTP、CLI 和 daemon 输入含测试夹具；未验证真实 Docker daemon 退出或完整远端部署；缺完成凭据的旧部分归档保持 `unknown` |
| 目标连接重试（P1.4-02） | 源码 `0.7.1`、工作流 `0.7.0`；WSL 与独立目标间证书校验、执行器认证、时钟观测、计划审批和首个许可通过，完成部分归档传输，见[进度](../../PROJECT_PROGRESS.md#2026-10-25p14-02-目标连接重试) | 1 Mbps 带宽下未传完归档和部署；未测总时限自动中断、整机重启、整机容量和人工验收 |
| 远端通道与账本（P1.4-02） | 源码 `0.7.0`、迁移 `0008_p1_4_remote`；真实 `BuildRun`、三角色 OCI 归档、Release、五步部署配方和 50 项独立 HTTP 验收通过 | 目标机 HTTPS 回连、归档传完和实际部署结果待补；未测整机重启、4 核 8GB 容量和人工验收 |
| 共享宿主资源（P1.3-01） | 源码 `0.4.0`、迁移 `0005_p1_3_resources`；280 项测试覆盖真实 PostgreSQL 并发申请、双进程 SQLite 确认恢复、双 Runner 共享预算、CPU/内存/PID/tmpfs 硬限及停止不明保守占用 | 仅限 WSL Linux/amd64、systemd/cgroup v2 和测试参数（128MiB/0.5CPU/32PID/8MiB，非整机容量结论）；未覆盖运行中扩缩容、Compose、独立主机和人工验收 |
| 增量开发环境（P1.2） | 源码 `f04e5a7`、`0.3.0`、迁移 `0004_p1_2_development`；319 项测试通过，覆盖源码刷新、候选保持、依赖复用与锁失效、休眠恢复、数据重建和销毁 | 仅限本机 WSL 便签项目后端（单文件 48KiB、整包 64KiB）；未覆盖完整预览、整机容量、远端部署和人工验收 |
| 示例项目工程链（P1.2） | 源码 `1182160`、`0.2.0`、迁移 `0003_p1_2_builds`；290 项测试覆盖源码导入、改文件、冻结候选、离线构建、三份 OCI 归档、启动和数据重建，确认 8GiB 存储池回收 | 仅限本机 Ubuntu 24.04 便签项目；未覆盖通用仓库、预览、整机容量、远端部署和人工验收 |
| Hub 身份、命令与 Task 基础 | `0.1.0`、PostgreSQL 16.13、DBOS 3.2.0、迁移 `0001_p1_1`；125 项测试覆盖角色鉴权、同库事务、Task 竞争和单 worker | 部分正向用例用 `protocol_validation` 模拟来源；DBOS 系统 schema 精确版本为 `null`；不支持多机 HA |
| 模型 / Gateway / DBOS | `gpt-6-luna / max`、单 worker、精简引用适配；覆盖 A01 和 [A02](p0/A02.md) 恢复后新请求、消费后失败检查点和断流 | 未知费用留待核对；不支持的档位拒绝；不支持多 worker 或跨版本恢复 |
| 数据库迁移 | 覆盖 PostgreSQL 16.13、单目标线性 Alembic 两修订升级和 head 核对；[迁移决定](../decisions/p0/migration-contract.md) 定单事务模式与五类查询 | 不支持非线性迁移、并行迁移、任意 shell、自动 downgrade 和非事务迁移 |
| 示例项目浏览器 UI | 内嵌浏览器完成 CRUD、报错提示和表单保留；外部 HTTP 脚本覆盖同源静态资源和 API | 仅覆盖便签 Web UI，未测其他浏览器和 Tauri 原生隔离 |
| P0.3 核心模型与规则 | 独立 `p0-decisions-r1` 模型、JSON Schema 和纯函数测试通过 | 仅测模型和纯函数，不含数据库约束、真实鉴权和物理执行 |

## 2. 开发配置与临时拓扑

P1.4-02 曾按授权连接独立 Debian 13.7（Linux 6.12.107，6 核、约 15.5 GiB 内存、Docker 26.1.5、Compose 2.39.4），在专属 PostgreSQL 16.13 上跑通 11 项迁移适配器实测（含账本、修订号、三项后置检查、异摘要拒绝及容器重启持久化，测试后已清理）。该测试不含在线许可签发、完整部署、目标整机重启和 4 核 8GB 容量。

| 组合 | 已测内容 | 限制 |
|---|---|---|
| WSL 开发环境 | Ubuntu 24.04.4、x86_64、Python 3.12.13、Docker 29.1.3 / Compose 2.40.3 | 仅用于开发和本机测试（可用内存约 7.36 GiB，非 8 GiB light 整机容量） |
| 示例项目开发 Compose | Docker BuildKit 双目录独立构建、锁定镜像摘要、健康检查、迁移、故障和持久化通过 | 仅作开发测试夹具；正式运行配置由两阶段解析编译生成 |
| s2413 同机开发组合 | Debian 13、x86_64、6 CPU、约 15.51 GiB RAM、Docker 26.1.5 / Compose 2.39.4（仅留只读快照，4 个候选目录未创建） | 尚未安装登记，未知占用上界未确认前暂停新资源分配 |

## 3. 明确拒绝的产品入口

开发 Compose 的完整 52 字段映射见[示例适用决定](../decisions/p0/reference-applicability.md)。

| 能力 | 已测结果 | 拒绝说明 |
|---|---|---|
| 早期产品 Compose 实验子集 | 支持 `image`、`environment`、`networks`、`volumes`、`restart`、`healthcheck`；实测拒绝原示例开发 Compose | 拒绝 `build`、`privileged`、`devices`、`network_mode`、`env_file`、`include`、`extends`、`profiles` 和未列字段，绝不剥离安全/资源字段后放行 |

## 4. 未核验或未实施

以下能力尚未跑完端到端实测，按阶段逐步补齐：

| 能力 | 当前进展 | 未覆盖项与限制 |
|---|---|---|
| 正式独立交付拓扑 | [G01f](g01.md#原部署操作归档传输中断) 已在独立 Debian 拿到真实批准、首个 v2 许可并开始传归档，中断后按原操作 ID 完成补报 | 原操作待清理；远端迁移、服务更新、健康观察窗口、Hub 离线容忍、目标机重启和整机容量均未测 |
| 独立开发 Runner（D04） | 迁移 `0023_d04_runner_channel`；已在同机 WSL 用独立进程、独立账本验证 `runner/v1` 通道、在线资格、三份归档交回、停止、重启和一次真实 BuildKit 构建，见 [D04 记录](d04.md) | 仅覆盖便签项目构建；未测真实独立主机、TLS 校验、`serve-independent`、Worker 等待期重启和 BuildKit 运行中停止；D04c 未跑，暂不对外开放 |
| Windows / Linux Desktop | Windows 工程到 `0.30.0`，已接通 Task、快照/SSE 去重、本地命令日志、单 Agent 实时流、候选构建验收、发布验证和远端交付/人测面板（配对 `p1-hub-api-r13`），见[客户端说明](../development/p1-desktop.md) | 正式客户端预览入口关闭；生产级 TLS、断网/换号、安装包升级和人工验收未全覆盖；Linux WebKitGTK 未测 |
| P1.5-02 恢复与控制 | 源码 `0.8.1`、工作流 `0.7.0`、迁移 `0009_p1_5_sync`；已测单 worker SIGKILL、提交后缺检查点、原响应重发、队列/连接池饱和时的控制响应，见 [P1.5-02](p1/p1-5-02.md) | 初始路径不含 AgentRun 和外部 Operation；Runner 故障用模拟输入构造 |
| 预览 DNS / TLS 与撤销 | [10 月 30 日](p2/p2-4-02-followup.md)测了端口隔离、TLS 断连、Windows 独立窗口和管理 POST/Strict Cookie；[11 月 1 日](p2/p2-4-02-closeout.md)登记本机 1 个预览槽；[E06c](p2/p2-4-02-e06c.md)完成计时接线（2026-12-14 改用 `CLOCK_BOOTTIME` 移除外部时钟证明）；[E07d](p2/p2-4-02-e07d.md#有权审查与合入)完成独立 HTTP 验收与合入 | 本机 WSL/Windows 缺少独立域名和正式 TLS，正式客户端预览保持关闭；[R05b](p2/p2-r05b.md#阶段出口核对)确认 E07e 六组正式预览验收与 E04b 资源收尾未跑 |
| 普通部署与预览单调计时 | 普通部署许可（[D04 §8.2.1](../design/04-release-deployment.md#821-许可时间协议)）与预览撤销（[D05 §4.4](../design/05-security-sync-operations.md#44-撤销生效连接关闭与代理确认)）均改用 Linux `CLOCK_BOOTTIME` 和默认误差余量，不再要求外部硬件时钟证明 | 普通部署后续步骤和故障恢复待测；跨进程重启与时钟回拨仍保持拒绝或 `pending_time_unknown` |
| 本机应急模式 | [核心决定](../decisions/p0/core-boundaries.md) 定了 Unix socket、独立管理员认证和双向交还；当前强制 `enabled=false` | P4 专项验证前保持关闭 |

Compose 的完整产品规范见 D04，新增字段、构建器、迁移模式、客户端或目标机都要补对应验证记录。
