# CloudHelm 支持矩阵

> 修订日期：2026-12-26（Asia/Shanghai）
> 现行代码基线：软件与 Desktop `0.35.0`；工作流应用 `0.18.0`（DBOS SDK `3.2.0`）；Hub API `hub-api-r32`；核心契约 `decisions-r1`、`sync-r1`、`agent-stream-r1`、`project-descriptor-r2`、`cloudhelm.compose-r3`（`compose-parser-r3`）、`build-definition-r6`、`operations-tools-r2`

本文以仓库现行源码与最新验收记录为依据，列出各功能域已经验证的能力、当前边界与限制，以及明确拒绝的产品入口。每条验收结论仅对应记录中所测的版本、输入与环境，不代表尚未测过的组合或生产环境已达到上线条件。

- 现行版本与协议定义：[pyproject.toml](../../pyproject.toml)、[Desktop package.json](../../apps/desktop/package.json)、[Hub 边界契约](../../services/hub-api/contracts.py)、[Compose 解析器](../../modules/delivery/compose.py)、[通用 OCI 镜像仓库客户端](../../modules/delivery/registry.py)
- 现行验收记录：[通用开发与运维验收](universal-dev.md)、[阶段 0 验证](backend-refactor/phase-0.md)、[阶段 1 验证](backend-refactor/phase-1.md)、[阶段 2 验证](backend-refactor/phase-2.md)、[项目进度](../../PROJECT_PROGRESS.md)
- 常用开发与排障手册：[Hub 开发与维护](../development/hub.md)、[Desktop 说明](../development/desktop.md)、[Agent 运行时](../development/agent-runtime.md)、[部署交付](../development/delivery.md)、[Remote Agent](../development/remote-agent.md)、[预览与人测](../development/previews.md)、[持续运维](../development/operations.md)、[资源管理](../development/resources.md)、[日常检查](../development/checks.md)

## 1. 现行组件与协议基线

| 组件或接口 | 现行版本 / 协议标识 | 说明 |
| --- | --- | --- |
| CloudHelm Hub（API 与 Worker） | `0.35.0` / 工作流 `0.18.0` | 模块化单体，PostgreSQL 16.x（业务表 109 张 + 同库 `dbos` schema），Python 3.12 |
| Hub 公开 OpenAPI | `hub-api-r32`（`0.18.0`） | 195 条路径、236 个操作、467 个模型，快照位于 [hub.json](../../packages/contracts/openapi/hub.json) |
| Remote Agent 公开 OpenAPI | `0.14.0` | 18 条路径、18 个操作、95 个模型，快照位于 [remote.json](../../packages/contracts/openapi/remote.json) |
| Dev Runner 公开 OpenAPI | `0.4.0` | 13 条路径、13 个操作、72 个模型，快照位于 [runner.json](../../packages/contracts/openapi/runner.json) |
| Windows Desktop | `0.35.0` | Tauri 2.12 + React 19 + TypeScript，与 Hub `hub-api-r32` 同版配对 |
| Compose 发布规范 | `cloudhelm.compose-r3` / `compose-parser-r3` | 顶层 6 字段、服务级 29 字段、网络 `egress` 控制与 `x-cloudhelm` 参数/密钥/配置文件槽 |
| 项目描述符 | `project-descriptor-r2` | 声明服务、开发环境、预览模式、验收、迁移、备份与可写路径范围 |

## 2. 各功能域支持能力与限制

以下各项均严格区分“已验证能力”与“边界和限制”：

| 功能域 | 已验证能力 | 边界与限制 |
| --- | --- | --- |
| 核心契约、数据库与增量同步 | [契约规则校验](../../tests/contracts/rules/__main__.py)、三份 OpenAPI 一致性、[数据库初装与分权](../../tests/integration/database/init_and_roles.py)（109 张业务表、`cloudhelm_api` 禁读密文表、事务回滚）与[增量同步](../../tests/integration/sync/snapshot_and_stream.py)（`sync-r1`、快照与 SSE 补读、撤权清空）均通过 | 不支持多机高可用 Hub、不提供旧版数据库升级或跨 DBOS 版本迁移；开发阶段始终从空库安装同版组件 |
| 开发协作、返工与合并队列 | [阶段 0](backend-refactor/phase-0.md) 与 [阶段 1](backend-refactor/phase-1.md) 验证任务启动回滚、Worker 崩溃找回原 Run、暂停恢复、多人依赖刷新、人工接管与交还、非默认分支合入、两轮合入前后返工、取消撤回队首、推送锁定提交及唯一完成报告 | 集成测试使用临时 PostgreSQL、DBOS、本地 Git 裸仓库与离线模型流；未在大规模并发团队下长期实测公网 Git 推送与真实付费模型 |
| Agent 运行时与联网查阅 | `agent-stream-r1` 实时流、单 Session 最多一个活跃 Run、精确十进制计费与未知用量保留；[联网查阅工具](../../tests/integration/tool_gateway/web_tools.py)验证 SSRF 拦截、302 跳内网拒绝、域名白/黑名单、SearXNG 搜索、HTML 提取、配额与撤权；详见 [Agent 运行时](../development/agent-runtime.md) | 缺少 usage 或定价时保留 `unknown`/`null` 不自行估算；WSL 使用 TUN Fake-IP 代理时需开启 `CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS=1`；长程真实付费模型联调待单独记录 |
| 通用多技术栈项目与预览人测 | [通用开发与运维验收](universal-dev.md)覆盖 4 类真实技术栈（React/Vite SPA、Go 1.26+Redis+PostgreSQL 18.7、Node.js 22 全栈 WebSocket、5 服务+0 端口 Worker）；支持 `web_http`/`api_http`/`none` 三种预览模式、多入口 `entries`、Bearer 透传、RFC 6455 WebSocket、大图上传、iptables 与本机回环 TLS 代理，以及无 HTTP 入口的 `artifact_review` 产物核验人工测试；详见 [预览方案](../decisions/preview-access.md) | 预览容器目前使用本机回环 TLS 与隔离网络；正式公网域名、正式 TLS 证书链及 Windows WebView2 / Linux WebKitGTK 原生六组隔离验收尚未全部完成，对应正式客户端预览入口保持关闭 |
| 工程操作、只读分析与同机宿主资源 | [阶段 2](backend-refactor/phase-2.md) 验证操作索引与跨项目 404 隔离、按 `operation_id` 预留资源、部署分析与故障调查脱离 Task 独立运行计费、按“项目 + 目标安装 + 平台”明确绑定 Runner 与归档库、同物理宿主机（`physical_host_id`）下构建与部署共享配额竞争及首次部署不吃满节点余量；详见 [资源方案](../decisions/shared-host-resources.md) | 容器 CPU、内存和 PID 硬限已在 WSL Docker 实测，磁盘边界与部分节点断连场景含模拟夹具；运行中原位调额保持关闭；跨机断网与整机重启尚未全量实测 |
| Compose 编译与部署配置/密钥 | 支持 `cloudhelm.compose-r3`（顶层 6 字段、服务级 29 字段、网络 `egress: restricted/allowed`、`x-cloudhelm` 五类参数与 `env`/`file` 密钥和可选配置文件）；[密钥与挂载验证](../../tests/integration/delivery/secrets_and_mounts.py)及独立 Debian 节点实测通过加密存储、步级许可按需拉取、`0400`/`0444` 只读挂载、非 root 运行及断网重启恢复 | 在无 `CAP_CHOWN` 的非 root WSL 宿主机上会触发开发态只读降级，托管 Linux 节点保持 `chown` + `0400`/`0440`；按步骤按服务最小化下发将在重构阶段 5（ENV-03）进一步收紧 |
| 通用 OCI Distribution v2 镜像仓库 | [registry.py](../../modules/delivery/registry.py) 支持任意符合 OCI Distribution v2 标准的容器镜像仓库（Docker Hub、GHCR、Harbor、ACR、私有仓库等），覆盖 `WWW-Authenticate` Bearer/Basic 认证挑战、匿名公开镜像拉取、项目级加密托管凭据、HTTPS 校验、跨域安全重定向剥离 `Authorization`、`manifest_digest`/`config_digest` 全量校验与 USTAR OCI 归档拼装 | 仅接受按 `sha256` 摘要锁定的镜像，默认平台 `linux/amd64`；拒绝明文 HTTP、仅凭可变标签拉取与跨仓库凭据复用；多平台镜像需按声明逐平台校验 |
| 远端部署、许可计时与数据库迁移 | [阶段 0](backend-refactor/phase-0.md)、[阶段 2](backend-refactor/phase-2.md) 与 [通用验收](universal-dev.md) 验证环境级预授权、`hub-monotonic-us-v2` + Linux `CLOCK_BOOTTIME` 步级许可（30s 有效期、5s 启动窗口、60s 样本龄、2,000 ppm 余量）、无数据库部署、线性 Alembic 迁移、通用自定义迁移命令（含 PostgreSQL 18.7）、带迁移风险确认的应用回滚、指定服务重启与在线加密备份 | 许可跨机实网完整部署与目标机整机重启尚未完成；自动 `downgrade` 与非事务 DDL 保持关闭；应用回滚不动业务数据库，覆盖业务数据的还原须单独审批 |
| 持续运维、监测与外部集成 | [通用验收](universal-dev.md)验证单机多环境容量扣减、5 服务零漂移心跳、0 端口 `process` 探针、多服务实时 SSE 日志脱敏（`[REDACTED]`）、故障调查与重启；[GitHub Actions 集成](../../tests/integration/collaboration/github_actions.py)验证外部工作流只读关联、触发反查与权限审计；详见 [运维说明](../development/operations.md) 与 [GitHub Actions 说明](../development/github-actions.md) | 外部成功不能替代平台验收与审批；生产通知渠道与跨机持续值班尚未做全量人工验收；故障复发建新单、90 秒非整分钟探针精度等改造排在重构阶段 6（OPS-01～04） |
| 本机应急恢复 | 隔离演练覆盖断连后本机恢复、维护锁拦截普通许可、双方核对与交还控制权；详见 [应急恢复手册](../development/emergency-recovery.md) | 生产应急入口默认关闭（返回 `emergency_mode_disabled`），只允许预先授权的目标机管理员在目标机手动触发，Agent 与 Remote Agent 均无权自主开启 |
| Windows / Linux Desktop | Windows `0.35.0` 已打通任务协作、实时流、候选与验收、部署配置与密钥上传、计划审批、环境状态、运维故障处理与 GitHub Actions 面板；`generate-agent-contract.mjs --check`、`npm run build` 与 Rust `security` 路由单测通过；详见 [Desktop 说明](../development/desktop.md) | 正式客户端预览入口关闭；生产级 TLS、正式安装包升级与完整独立人工验收待补齐；Linux WebKitGTK 尚未实测 |

## 3. Compose `cloudhelm.compose-r3` 支持字段清单

以下字段范围直接对应 [modules/delivery/compose.py](../../modules/delivery/compose.py) 与 [packages/contracts/releases/compose.py](../../packages/contracts/releases/compose.py)：

| 层级 | 支持字段 | 关键约束 |
| --- | --- | --- |
| 顶层（6 个） | `name`、`services`、`networks`、`volumes`、`configs`、`x-cloudhelm` | 服务最多 16 个，网络/卷/配置对象各最多 32 个；拒绝 YAML anchor/alias/tag/merge |
| 服务级（29 个） | `image`、`environment`、`networks`、`volumes`、`ports`、`expose`、`command`、`restart`、`healthcheck`、`depends_on`、`read_only`、`tmpfs`、`mem_limit`、`cpus`、`pids_limit`、`deploy`、`shm_size`、`user`、`working_dir`、`entrypoint`、`dns_opt`、`extra_hosts`、`labels`、`init`、`ulimits`、`stop_grace_period`、`stop_signal`、`configs`、`logging` | `image` 须锁定 `@sha256:...` 摘要；`ports` 仅限 `127.0.0.1` 回环 TCP；`volumes` 仅限已声明本地托管卷；`user` 禁止 `0`/`root`；`labels` 禁止 `cloudhelm.*` 前缀；`logging` 仅限 `json-file` |
| 网络级 | `driver`、`egress`、`internal` | 仅支持 `bridge`；`egress` 支持 `restricted`（默认，`internal: true`）与 `allowed`（`internal: false`），同时填写 `egress` 与 `internal` 冲突时拒绝 |
| 扩展 `x-cloudhelm`（4 个） | `contract`、`parameters`、`secret_refs`、`config_files` | `contract` 必须为 `cloudhelm.compose-r3`；参数支持 `enum`/`string`/`integer`/`boolean`/`url`；密钥支持 `env` 与 `file`（`0400`/`0440`）；外部配置文件支持 `0400`/`0440`/`0444` 且可选 |

## 4. 明确拒绝的产品入口

下列输入或能力在契约层、解析层或权限层直接拒绝，绝不剥离字段后继续通过或静默降级：

| 类别 | 明确拒绝项 | 说明与依据 |
| --- | --- | --- |
| Compose 危险或不支持字段（16 个） | `include`、`extends`、`profiles`、`build`、`privileged`、`devices`、`network_mode`、`env_file`、`volumes_from`、`secrets`、`external_links`、`pid`、`ipc`、`cap_add`、`cap_drop`、`security_opt` | 见 [compose.py](../../modules/delivery/compose.py) 的 `DENIED_FIELDS`；另拒绝宿主机 `bind` 挂载、`/var/run/docker.sock`、公网监听端口、root 容器用户及未声明插值 |
| 容器镜像来源 | 明文 HTTP Registry、无 `@sha256:` 摘要的标签镜像、跨域重定向携带凭据、未通过摘要校验的镜像 | 见 [registry.py](../../modules/delivery/registry.py) |
| 数据库迁移 | 宿主机任意 shell 脚本、多 root/head 或分叉的 Alembic 链、含 `autocommit_block` 的脚本、跨库迁移、自动 `downgrade` | 见 [迁移方案](../decisions/migration-contract.md) 与 [migrations.py](../../packages/contracts/releases/migrations.py) |
| 许可与计时 | 旧协议时间域 `hub-monotonic-us-v1`、已废弃的 `support_evidence_digest` 字段、使用系统墙钟替代单调计时、超 30s 有效期或超 5s 启动窗口、到期边界 `U == expires_at` | 见 [许可时间协议](../decisions/permit-time-protocol.md) 与 [permits.py](../../packages/contracts/deployments/permits.py) |
| 权限与隔离 | 预览 URL 携带票据或凭据、预览读取正式部署环境绑定与线上密钥、Agent 代批部署或代填人工测试结论、生产环境调用本机应急接口（`emergency_mode_disabled`） | 见 [权限方案](../decisions/identity-and-permissions.md) 与 [预览方案](../decisions/preview-access.md) |
| 资源管理 | 运行中原位修改已分配资源配额、未核实物理宿主机归属的资源池注册、未确认停止或未回收磁盘即提前释放占用 | 见 [共享宿主资源方案](../decisions/shared-host-resources.md) 与 [resources.py](../../packages/contracts/execution/resources.py) |

新增字段、镜像仓库特性、迁移模式、客户端路线或目标机环境时，均须同步补充对应的自动化检查与实测记录后再更新本矩阵。
