# CloudHelm 通用开发与运维能力端到端验收记录

本文记录在现行代码基线上对 4 类独立技术栈应用（React SPA、Go + Redis + PostgreSQL 18、Node.js 全栈交互应用、5 服务与 0 端口 Worker 运维应用）以及 4 套通用端到端专项测试的实测结果。当前组件版本、协议与数据库基线统一见[支持矩阵](support-matrix.md#1-当前组件与协议基线)。

## 1. 测试环境与复现命令

- **后端与容器环境**：WSL 2 `Ubuntu-24.04`（非 root 用户 `uid=1000`），Python `3.12.13`（`uv 0.11.29` 锁定依赖），Docker Engine `29.1.3`，PostgreSQL 16（`postgres:16.13` 隔离容器与客户端 `16.16`）。
- **测试基础镜像**：`node:22.23.2-bookworm-slim`、`nginx:1.29-alpine`、`golang:1.26-alpine`、`postgres:18-alpine`（PostgreSQL `18.7`）、`redis@sha256:02f2cc4882f8bf87c79a220ac958f58c700bdec0dfb9b9ea61b62fb0e8f1bfcf`、`python:3.12.13-slim-bookworm`。
- **实测日期**：2026-12-28（Asia/Shanghai）。
- **复现命令**（在 WSL 仓库根目录串行运行，每套测试使用独立隔离数据库并在结束后自动清理临时容器、网络、卷与目录）：

```bash
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_intake_build
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_compose_release
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_preview_proxy
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_monitoring
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_project_matrix --only A,B,C,D
```

## 2. 全部 5 套端到端测试总览

全部 5 套端到端测试均以退出码 `0` 通过，运行前后 Docker 容器、网络与卷残留差集均为 `0`。

| 测试模块 | 验证重点 | 耗时 | 结果 |
| --- | --- | ---: | --- |
| [universal_intake_build.py](../../tests/e2e/universal_intake_build.py) | 无配置多服务仓库导入、自动探测与 AI 分析、4 服务开发容器沙箱、Anthropic 免密流式工具调用、多服务 OCI 构建与并行 Buildx | 197.48s | 通过 |
| [universal_compose_release.py](../../tests/e2e/universal_compose_release.py) | Compose 5 服务编译、通用命令迁移、大体积 `bundle-inputs` 加密下发、非 root `0400`/`0440` 机密文件及拒降级 `0444` 保护、单机双环境容量上限与透明代理 | 97.91s | 通过 |
| [universal_preview_proxy.py](../../tests/e2e/universal_preview_proxy.py) | 双入口预览反代、24 并发无锁鉴权缓存、SSE/WebSocket 强断撤销、大文件上传与 413 限额、`acceptance.mode=none` 零伪造报告、多分支合并队列与大规模游标分页 | 98.17s | 通过 |
| [universal_monitoring.py](../../tests/e2e/universal_monitoring.py) | 多探针与无探针故障、HMAC 签名 Webhook 与多渠道通知、脱敏实时日志流、指定服务重启、加密备份还原、跳过前向迁移回滚与 `cross_reboot` 本机应急交还 | 264.21s | 通过 |
| [universal_project_matrix.py](../../tests/e2e/universal_project_matrix.py) | A/B/C/D 四类技术栈综合矩阵（`run_id=374d2ea5`） | 472.74s | 通过 |

## 3. 四类技术栈矩阵明细（`run_id=374d2ea5`）

| 项目 | 技术栈与形态 | 核心验证范围 | 耗时 | 结果 |
| --- | --- | --- | ---: | --- |
| 项目 A（`matrix-spa`） | React 18 + Vite + TypeScript + 自定义 `nginx.conf` | npm 联网缓存构建、前端 `tsc`/Lint/单测、深层路由与字体图片预览、无库部署与外部探针 | 60.42s | 通过 |
| 项目 B（`matrix-go-stack`） | Go 1.26 API + 非 root `relay` + Redis + PostgreSQL 18.7 | 非 Python 开发容器与沙箱、第三方镜像、自定义迁移、非 root `0400` 机密文件、跨服务共享密钥、外网出站 | 167.50s | 通过 |
| 项目 C（`matrix-node-collab`） | Node.js 22 `gateway` + Nginx `portal` | Bearer 透传、WebSocket 双向收发、大图上传 SHA-256、动态首页、Node E2E 正式验收、合并队列合入主干 | 55.31s | 通过 |
| 项目 D（`matrix-quad-ops`） | 5 服务（`portal`、`core-api`、`job-worker`、`cron-scheduler`、`primary-db`） | 同机双环境与容量扣减、0 端口进程探针、多服务实时 SSE 日志脱敏、指定重启 `job-worker`、在线加密备份、升级与一键回滚 | 160.98s | 通过 |

### 3.1 项目 A：`matrix-spa`（现代静态与 SPA 站点）

1. **联网缓存构建**：在 `node:22.23.2-bookworm-slim` 容器内经 `registry.npmmirror.com` 安装依赖并缓存 `382` 个文件；首次安装 `12.28s`，离线缓存二次安装 `2.19s`，产出 Vite 打包产物并构建 `nginx:1.29-alpine` 镜像。
2. **开发容器沙箱**：运行 `npx tsc --noEmit`、`node scripts/lint.mjs`、`node --test`，退出码均为 `0`。
3. **预览反向代理**：深层路径 `/workspace/overview` 返回 `200 text/html`，`.woff2`（`font/woff2`）与 `.png`（`image/png`）SHA-256 精确匹配，自定义 `Content-Security-Policy` 完整保留。
4. **无库部署与外部探针**：部署后 `database_revision` 保持 `null`；外部 HTTP 探针 `spa-ext-overview` 返回 `200` 且 `passed=true`。

### 3.2 项目 B：`matrix-go-stack`（非 Python 后端与中间件）

1. **非 Python 开发容器**：在 Go + PostgreSQL 18 + Redis 开发栈中执行 `go test` 与 `go vet`，退出码均为 `0`。
2. **Compose 编译与安全校验**：通过 4 服务（`api`、`pg`、`redis`、`relay`）、双网络（`internal_net` 禁出站、`egress_net` 许出站）、跨服务共享密钥 `SHARED_SIGNING_KEY` 与 `kind: file` 机密文件 `API_CERT_FILE` 校验。
3. **运行态验证**：
   - 数据库实测版本为 PostgreSQL `18.7`，通过自定义迁移命令写入版本 `20261224-pg18-001`；
   - Go API 实测连通 Redis 完成 `PING`、`SET` 与 `GET`；
   - `api` 与 `relay` 以非 root 账号运行，只读 `0400` 机密文件可读且写入被拒，跨服务共享密钥一致；
   - `cloudhelm_api` 数据库角色读取密文表被 PostgreSQL 权限拦截；
   - 容器经 `egress_net`（网关 `192.168.0.1`）发起外部 HTTP 请求返回 `200`（接收端命中 `1` 次）。

### 3.3 项目 C：`matrix-node-collab`（交互型全栈应用）

1. **构建与预览反代**：构建 `gateway` 与 `portal` 双服务 OCI 归档；预览代理验证 Bearer 透传、RFC 6455 WebSocket（`collab.v1` 子协议）双向文本与二进制帧、`619,373` 字节 PNG 上传 SHA-256 一致以及连续两次动态首页返回不同时间戳。
2. **通用正式验收**：通过项目内 Node E2E 测试与 HTTP 检查，生成报告 `verification-98e8169a12254fd79815719befebe70a`，通过 `e2e.node_collab`、`gateway.health`、`portal.home`。
3. **合并队列合入主干**：经 `MergeQueueApplication` 合入 `refs/heads/main`（`0de219ae351a` → `5c931d8a428e`，更新 `release_tag=v1.1-candidate`），保留双父合并记录与真实操作人信息。

### 3.4 项目 D：`matrix-quad-ops`（5 服务与 0 端口后台服务运维闭环）

1. **单机双环境共存**：在同一目标机同时部署 `env-quad-a`（40%，回环端口 `52279`、`58831`）与 `env-quad-b`（40%，回环端口 `46357`、`50083`），剩余容量精确为 `400 MiB / 800m / 2 GiB / 100 PIDs`。
2. **多服务探针与实时脱敏日志**：5 服务零漂移，0 端口服务 `job-worker` 与 `cron-scheduler` 走 `process` 探针通过健康检查；`job-worker` 与 `core-api` 实时日志 SSE 各收到 `3` 条事件，Bearer、数据库连接串密码与 API Key 均已替换为 `[REDACTED]`。
3. **指定服务重启**：提交定向重启 `operation_id=restart-fff439ca85a8492286b61a4f03751e09`，仅重启 `job-worker` 并记入 `restart_operations`，其余 4 服务容器 ID 与启动时间均未变化。
4. **在线加密备份、升级与一键回滚**：在线生成加密备份 `backup-64eb20692f8f407fa39dc0b5`（`sha256:9e5f6e873136275c22d68283f6eaaf80d97ac11e41e9af62427b6723bf02dadb`），升级至 `v2` 后申请回滚：未确认迁移风险时返回 `migration_risk_confirmation_required`，确认后生成 `rollback_skip_migrations=true` 回滚计划并完成部署，容器接口恢复返回 `v1`。

## 4. 其余 4 套专项端到端测试要点

- **`universal_intake_build`（197.48s）**：4 服务开发容器（`cache`/`db`/`server`/`web`）沙箱单测/Lint/黑白名单通过；Anthropic 流式 9 轮提取符号并冻结候选 `d71bfd44e2ed`；产出 4 份 OCI 归档（`server` 4.81 MB、`web` 26.02 MB、`cache` 17.26 MB、`db` 123.04 MB）并验证双项目并行 Buildx 重叠执行 `2.73s`。
- **`universal_compose_release`（97.91s）**：5 服务 Compose 编译与通用命令迁移 `20261224-go-001` 通过；`bundle-inputs` 加密包 `724,983` 字节；非 root 容器读取 `0400`/`0440` 机密文件通过，同时验证模拟 `os.fchown` 失败直接返回 `remote_secret_file_permissions_invalid` 且不降级 `0444`；单机 A（40%）+ B（40%）共存且 C（30%）报 `deployment_target_capacity_exceeded`；已部署应用透明代理与多入口切换通过。
- **`universal_preview_proxy`（98.17s）**：多轮验收归因与需求变更后 4 项验收通过；24 并发预览鉴权缓存 DB 命中 `0` 且上游总耗时 `303.2ms`，验证 SSE、`1,750,008` 字节上传、超限 `413`、OAuth 302、WebSocket `chat.v1` 及撤销后 `21.1ms` 强断落盘回执；`acceptance.mode=none` 零伪造报告完结；137 条合并队列游标分页与 135 条依赖分批失效均通过。
- **`universal_monitoring`（264.21s）**：机内/机外探针与无探针 `container`/`drift` 故障建单通过；HMAC Webhook 与双渠道 Outbox 送达、脱敏实时日志与 TTY 零丢行通过；指定重启 `worker`、故障修复任务创建、在线加密备份 `backup-349516d4e4694a058683dcfb`（`1,129` 字节）错误摘要拒收与还原通过；一键回滚与 `cross_reboot` 60s 时钟偏移本机应急交还（`maintenance-fdbd459c6e464673925ea35340012888`）通过；`nft`/`iptables`、`systemd`/`cgroupfs` 与非 loop 块设备兼容性通过。

## 5. 测试范围说明

- 本记录中的 5 套自动化端到端测试运行在单机 WSL 隔离环境中；在非 root WSL 宿主机下，测试镜像按当前运行者非 root `uid:gid` 构建以配合 `0400`/`0440` 机密文件只读挂载，并额外通过负向用例验证 `fchown` 失败时直接中止部署而不放宽权限。
- 跨机真实物理节点部署、断网中断恢复、HTTPS 证书链与本机应急实测另见跨机实测验收记录与[支持矩阵](support-matrix.md)。
