# CloudHelm 支持矩阵

> 修订日期：2026-12-27（Asia/Shanghai）
> 当前代码基线：软件与 Desktop `0.35.0`；工作流应用 `cloudhelm-hub/0.21.0`（DBOS SDK `3.2.0`，单 Worker 10 队列）；Hub API `hub-api-r38`；Remote `0.16.0`；Runner `0.4.0`；数据库线性迁移头 `0002_schema_migration_history`（124 张业务表 / 105 个索引）；核心契约 `decisions-r1`、`overview-r1`、`sync-r1`、`inbox-r1`、`agent-stream-r1`、`named-r6`、`named-coordinator-r3`、`project-descriptor-r2`、`cloudhelm.compose-r3`（`compose-parser-r3`）、`build-definition-r6`、`release-manifest-r2`、`operations-tools-r2`

本文基于现行代码与验收记录，汇总各功能域已经验证的能力、当前边界和明确拒绝的输入。

- 版本与接口定义：[pyproject.toml](../../pyproject.toml)、[Desktop package.json](../../apps/desktop/package.json)、[Hub 边界契约](../../services/hub-api/contracts.py)、[Compose 解析器](../../modules/compose/compose.py)、[通用 OCI 镜像仓库客户端](../../modules/delivery/registry.py)
- 验收记录：[通用开发与运维验收](universal-dev.md)、[阶段 0](backend-refactor/phase-0.md)、[阶段 1](backend-refactor/phase-1.md)、[阶段 2](backend-refactor/phase-2.md)、[阶段 3](backend-refactor/phase-3.md)、[阶段 4](backend-refactor/phase-4.md)、[阶段 5](backend-refactor/phase-5.md)、[阶段 6](backend-refactor/phase-6.md)、[阶段 7](backend-refactor/phase-7.md)、[阶段 8](backend-refactor/phase-8.md)、[项目进度](../../PROJECT_PROGRESS.md)
- 配套开发手册：[Hub 开发与维护](../development/hub.md)、[Desktop 说明](../development/desktop.md)、[Agent 运行时](../development/agent-runtime.md)、[归档交付](../development/delivery.md)、[Remote Agent](../development/remote-agent.md)、[预览与人测](../development/previews.md)、[持续运维](../development/operations.md)、[资源管理](../development/resources.md)、[日常检查](../development/checks.md)

## 1. 当前组件与协议基线

| 组件或接口 | 版本 / 协议标识 | 说明 |
| --- | --- | --- |
| CloudHelm Hub（API 与 Worker） | `0.35.0` / 工作流 `0.21.0` | 模块化单体（25 业务域 17 层无环 DAG），PostgreSQL 16.x（`cloudhelm` 124 张业务表 / 105 索引 + 同库 `dbos` schema，支持 Alembic 线性增量迁移），单 Worker 10 队列 + 6 定时任务，Python 3.12 |
| Hub 公开 OpenAPI | `hub-api-r38`（`0.21.0`） | 209 条路径、255 个操作、520 个模型，快照位于 [hub.json](../../packages/contracts/openapi/hub.json) |
| Remote Agent 公开 OpenAPI | `0.16.0` | 23 条路径、23 个操作、115 个模型，快照位于 [remote.json](../../packages/contracts/openapi/remote.json) |
| Dev Runner 公开 OpenAPI | `0.4.0` | 13 条路径、13 个操作、76 个模型，快照位于 [runner.json](../../packages/contracts/openapi/runner.json) |
| Windows Desktop | `0.35.0` | Tauri 2.12 + React 19 + TypeScript，与 Hub `hub-api-r38` 同版配对 |
| Compose 发布规范 | `cloudhelm.compose-r3` / `compose-parser-r3` | 顶层 6 字段、服务级 29 个核心字段、支持原生 `secrets`/`env_file` 转换、网络 `egress` 控制与 `x-cloudhelm` 参数/密钥/配置文件槽及 `workloads` 持久队列与非 HTTP Worker 编排 |
| 项目描述符 | `project-descriptor-r2` | 声明服务、开发环境、预览模式、验收、迁移、备份与可写路径范围 |

## 2. 各功能域已验证能力与当前限制

| 功能域 | 已验证能力 | 当前边界与未测范围 |
| --- | --- | --- |
| 核心契约、数据库、查询与同步 | 5 组契约规则、25 业务域架构边界与严格 DAG 守卫、三份 OpenAPI 一致性、124 表空库初始化与 `0001_hub_baseline -> 0002_schema_migration_history` Alembic 线性增量迁移（保留原业务数据与 `api`/`worker` 分权隔离）、[阶段 7](backend-refactor/phase-7.md) 与 [阶段 8](backend-refactor/phase-8.md) 实测的 `overview-r1`（1/8/110 任务固定 22 SQL）、6 类游标分页、PostgreSQL `LISTEN/NOTIFY` 唤醒（25 秒空闲日志 SSE 降为 3 事务 / 27 `normal` SQL / 0 `control` SQL）、1 vs 8 工作区摘要 0 SQL 增长，以及独立 API/Worker/Runner/Remote 多进程协作与单实例锁 | 不支持多机高可用 Hub，暂不支持数据库自动降级 |
| 开发协作、返工与合并队列 | [阶段 0](backend-refactor/phase-0.md)、[阶段 1](backend-refactor/phase-1.md) 与 [阶段 8](backend-refactor/phase-8.md) 验证任务启动回滚、Worker 重启找回原 Run、非默认分支流式输出中途暂停再继续、上下游工作项依赖重核、人工接管交还、合入后人工测试退回沿用受测提交返工、旧验收失效拦截、推送锁定提交、跟进分支最新提交自动登记 `SourceRevision` 与唯一只读完成报告 | 集成验收使用本地 Git 裸仓库与离线可控模型流；真实付费模型长程对照实验与公网 Git 推送排在重构后的产品评估阶段 |
| Agent 运行时与联网查阅 | `agent-stream-r1` 实时流、单 Session 最多一个活跃 Run、精确十进制计费与未知用量保留；[联网查阅工具](../../tests/integration/tool_gateway/web_tools.py)验证 SSRF 拦截、302 跳内网拒绝、域名白/黑名单、SearXNG 搜索、HTML 提取、配额与撤权；详见 [Agent 运行时](../development/agent-runtime.md) | 缺少 usage 或定价时保留 `unknown`/`null` 不估算；WSL 使用 TUN Fake-IP 代理时需开启 `CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS=1`；真实付费账单核对尚未完成 |
| 源码版本、独立构建、多副本制品与发布 | [阶段 4](backend-refactor/phase-4.md) 与 [阶段 8](backend-refactor/phase-8.md) 验证零模型配置直接从 `SourceRevision` 构建与验证（全库零 Task / Run）、同输入构建复用、多副本制品位置解析与坏副本自动切换、隔离测试输入不流入正式环境、独立无任务 Release（`release-manifest-r2`）双环境部署、撤销 `source_acceptance` 或 `release_validation` 立刻阻断新许可，以及三路失败分流 | 跨机公网镜像仓库推拉与多平台同时构建尚未实测 |
| 工程操作、只读分析与同机宿主资源 | [阶段 2](backend-refactor/phase-2.md) 与 [阶段 8](backend-refactor/phase-8.md) 验证操作索引与跨项目隔离、按操作预留资源、只读部署分析与故障调查脱离 Task 独立计费、按“项目 + 目标安装 + 平台”绑定 Runner 与归档库、同宿主机下构建与部署双向容量竞争，以及 `orphaned` → `releasing` → `disk_reclaimed=True` / `closeout` 回收磁盘后才释放并同事务唤醒 | 独立 Linux 主机上 BuildKit 编译中途重启 Runner 或切断 `runner/v1` 网络的跨机核对尚未实测；运行中原位调额保持关闭 |
| 环境配置、托管密钥与真实容器挂载 | [阶段 5](backend-refactor/phase-5.md) 与 [阶段 8](backend-refactor/phase-8.md) 验证不填配置提交需求、缺证书期间另发 V2 且重启 Worker 后补齐仍只部署原 V1、`bundle-inputs` 按步骤按服务最小下发、同名环境变量按声明槽位隔离、真实多服务 Docker 容器实测 `0400` 只读证书挂载与属主失败直接中止部署，以及单独换证书复用原镜像且无关服务容器不重启 | 机密文件严格按 `0400`/`0440` 权限落盘并核对容器运行属主；非 root WSL 宿主机对与当前用户不同 UID 的容器无法执行 `chown` 时直接中止部署，托管 Linux 节点使用 root 或授权账号完成属主设置 |
| 通用 OCI Distribution v2 镜像仓库 | [registry.py](../../modules/delivery/registry.py) 支持任意符合 OCI Distribution v2 的镜像仓库，覆盖 Bearer/Basic 认证挑战、匿名拉取、加密托管凭据、HTTPS 校验、跨域重定向剥离 `Authorization`、`manifest_digest`/`config_digest` 校验与 OCI 归档拼装 | 仅接受 `@sha256:` 摘要锁定镜像，默认 `linux/amd64`；拒绝明文 HTTP、可变标签与跨仓库凭据复用 |
| 远端部署、许可计时、迁移中断与独立维护 | [阶段 5](backend-refactor/phase-5.md) 与 [阶段 8](backend-refactor/phase-8.md) 验证环境级预授权与撤权即停、`hub-monotonic-us-v2` + `CLOCK_BOOTTIME` 步级在线许可、首步许可前断线取消与 `discard_unissued` 清理、替换前与部分替换后混合版本同源一致、数据库 `database_prepare` 与迁移三态中断核对（运行中/版本不符保持 `unknown` 不重放不回滚，回报丢失经实测库版本与 3 项后置检查收敛成功）、无故障单直接重启常驻服务与在线加密备份/还原许可 | 跨机实网部署、目标机整机重启与生产备份保护尚未实测；自动 `downgrade` 与非事务 DDL 保持关闭；应用回滚不动业务库，数据还原强制人工审批 |
| 监测、告警、故障自动处置与全流程无人值守 | [阶段 6](backend-refactor/phase-6.md)、[阶段 7](backend-refactor/phase-7.md) 与 [阶段 8](backend-refactor/phase-8.md) 验证 15～3600 秒（含 90 秒）精确采样与缺口记录、`external_probes`/`notifications` 队列隔离、本地真实 HTTP Webhook 告警与 HMAC 验签、人工确认与恢复窗口解耦、恢复后复发新建事故关联 `previous_id`、基于线上提交隔离主线改动自动修复上线、观察窗未满不关单、独立 `backmerge` 留痕、触及限额停手告警、`AUTO-06` 3 组无人值守主流程与 7 类等待唤醒；`tests.integration.delivery.worker_orchestration` 已在真实 Docker 中验证持久队列持久化卷/健康检查校验、非 HTTP Worker 心跳与 exec 探针、在途消息排空先停后启零重叠交接及排空超时拦停 | 生产公网第三方告警渠道值班升级与 24 小时持续压测尚未执行 |
| 通用多技术栈项目与预览人测 | [通用验收](universal-dev.md) 覆盖 4 类技术栈（SPA、Go+Redis+PG18、Node 全栈 WebSocket、5 服务 + 0 端口 Worker）；支持 `web_http`/`api_http`/`none` 预览、多入口、WebSocket、本机回环 TLS 与 `artifact_review` 人工测试；详见 [预览方案](../decisions/preview-access.md) | 缺少正式公网域名与 TLS 证书链，客户端正式预览入口保持关闭 |
| 本机应急恢复 | 隔离演练覆盖断连后本机恢复、维护锁拦截普通许可、双方核对与交还控制权；详见 [应急恢复手册](../development/emergency-recovery.md) | 生产应急入口默认关闭（返回 `emergency_mode_disabled`），仅允许预先授权的管理员在目标机手动触发 |
| Windows / Linux Desktop | Windows `0.35.0` 已打通游标分页首页、统一交付进度抽屉、任务协作、实时流、配置预览与三态密钥、计划审批、环境维护、故障处置时间线与 GitHub Actions 面板；契约核对、183 模块前端构建与 33/33 Rust 单测通过；详见 [Desktop 说明](../development/desktop.md) | 正式双端安装包、纯用户机器升级走查、原生 Tauri 窗口全流程人工验收与 Linux WebKitGTK 尚未完成 |

## 3. Compose `cloudhelm.compose-r3` 支持字段清单

以下字段对应 [modules/compose/compose.py](../../modules/compose/compose.py) 与 [packages/contracts/releases/compose.py](../../packages/contracts/releases/compose.py)：

| 层级 | 支持字段 | 关键约束 |
| --- | --- | --- |
| 顶层（6 个） | `name`、`services`、`networks`、`volumes`、`configs`、`x-cloudhelm`（另在解析前受理顶层 `secrets` 转换） | 服务最多 16 个，网络/卷/配置对象各最多 32 个；拒绝 YAML anchor/alias/tag/merge |
| 服务级（29 个核心字段 + 原生槽转换） | `image`、`environment`、`networks`、`volumes`、`ports`、`expose`、`command`、`restart`、`healthcheck`、`depends_on`、`read_only`、`tmpfs`、`mem_limit`、`cpus`、`pids_limit`、`deploy`、`shm_size`、`user`、`working_dir`、`entrypoint`、`dns_opt`、`extra_hosts`、`labels`、`init`、`ulimits`、`stop_grace_period`、`stop_signal`、`configs`、`logging`；解析前将服务级 `secrets` 转为托管只读文件槽、将 `env_file` 转为配置提示 | `image` 须锁定 `@sha256:...` 摘要；`ports` 仅限 `127.0.0.1` 回环 TCP；`volumes` 仅限已声明本地托管卷；`user` 禁止 `0`/`root`；`labels` 禁止 `cloudhelm.*` 前缀；`logging` 仅限 `json-file`；`env_file` 与 `secrets` 均不读取宿主机本地路径 |
| 网络级 | `driver`、`egress`、`internal` | 仅支持 `bridge`；`egress` 支持 `restricted`（默认，`internal: true`）与 `allowed`（`internal: false`），与 `internal` 冲突时拒绝 |
| 扩展 `x-cloudhelm`（6 个） | `contract`、`parameters`、`secret_refs`、`secrets`（别名）、`config_files`、`workloads` | `contract` 必须为 `cloudhelm.compose-r3`；参数支持 `enum`/`string`/`integer`/`boolean`/`url`；密钥支持 `env` 与 `file`（`0400`/`0440`）；外部配置文件支持 `0400`/`0440`/`0444` 且可选；`workloads` 支持声明 `queue`（强制持久化卷与 `healthcheck`）和 `worker`（强制非 HTTP 探针及先停后启排空交接） |

## 4. 明确拒绝的产品入口

下列输入在契约层、解析层或权限层直接拒绝，不做静默剥离或降级：

| 类别 | 明确拒绝项 | 依据 |
| --- | --- | --- |
| Compose 危险或不支持字段（14 个） | `include`、`extends`、`profiles`、`build`、`privileged`、`devices`、`network_mode`、`volumes_from`、`external_links`、`pid`、`ipc`、`cap_add`、`cap_drop`、`security_opt` | 见 [compose_parse.py](../../modules/compose/compose_parse.py) 的 `DENIED_FIELDS`；另拒绝宿主机 `bind` 挂载、`/var/run/docker.sock`、公网监听端口、root 容器用户及未声明插值 |
| 容器镜像来源 | 明文 HTTP Registry、无 `@sha256:` 摘要的标签镜像、跨域重定向携带凭据、未通过摘要校验的镜像 | 见 [registry.py](../../modules/delivery/registry.py) |
| 数据库迁移 | 宿主机任意 shell 脚本、多 root/head 或分叉的 Alembic 链、含 `autocommit_block` 的脚本、跨库迁移、自动 `downgrade` | 见 [迁移方案](../decisions/migration-contract.md) 与 [migrations.py](../../packages/contracts/releases/migrations.py) |
| 许可与计时 | 旧协议时间域 `hub-monotonic-us-v1`、已废弃的 `support_evidence_digest` 字段、使用系统墙钟替代单调计时、超 30s 有效期或超 5s 启动窗口、到期边界 `U == expires_at` | 见 [许可时间协议](../decisions/permit-time-protocol.md) 与 [permits.py](../../packages/contracts/deployments/permits.py) |
| 权限与隔离 | 预览 URL 携带票据或凭据、预览读取正式部署环境绑定与线上密钥、机密文件采用超出 `0400`/`0440` 的宽松权限或属主设置失败后继续部署、Agent 代批部署或代填人工测试结论、生产环境调用本机应急接口（`emergency_mode_disabled`） | 见 [权限方案](../decisions/identity-and-permissions.md) 与 [预览方案](../decisions/preview-access.md) |
| 资源管理 | 运行中原位修改已分配资源配额、未核实物理宿主机归属的资源池注册、未确认停止或未回收磁盘即提前释放占用 | 见 [共享宿主资源方案](../decisions/shared-host-resources.md) 与 [resources.py](../../packages/contracts/execution/resources.py) |
