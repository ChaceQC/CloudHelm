# CloudHelm 通用开发与运维能力端到端验收记录（Phase 5）

本文档记录按[通用开发改造执行计划](../implementation/universal-development-refactor-plan.md)完成 Phase 0～4 全部改造后，使用 4 类完全独立于历史便签演示项目的真实应用完成的端到端验证结果。

## 1. 测试环境与执行命令

- **后端与容器运行环境**：WSL 2 `Ubuntu-24.04`，Python 3.12.13（`uv 0.11.29` 锁定依赖），Docker Engine `29.1.3`，PostgreSQL 16.16（每次运行使用 `isolated_hub()` 独立隔离数据库）。
- **基础镜像**：`node:22.23.2-bookworm-slim`、`nginx:1.29-alpine`、`golang:1.26-alpine`、`postgres:18-alpine`（PostgreSQL 18.7）、`redis@sha256:02f2cc4882f8bf87c79a220ac958f58c700bdec0dfb9b9ea61b62fb0e8f1bfcf`、`python:3.12.13-slim-bookworm`。
- **客户端验证环境**：Windows 本机，Node `v24.13.0`，npm `11.6.2`，Cargo `1.97.1`。
- **执行日期**：2026-12-24（Asia/Shanghai）。
- **Phase 5 全量复现命令**：

```bash
uv run --frozen python -B -m scripts.p1.check_phase5_matrix --only A,B,C,D
```

## 2. Phase 5 四类项目验收结果汇总

全量运行编号 `run_id = 749f3b08`，退出码 `0`，总耗时 **418.12 秒**，临时容器、网络、卷、镜像标签与工作目录均已清理。

| 项目 | 技术栈与形态 | 核心验证范围 | 耗时 | 结果 |
|---|---|---|---|---|
| 项目 A（`matrix-spa`） | React 18 + Vite + TypeScript + 自定义 `nginx.conf` | npm 联网缓存构建、前端 `tsc`/Lint/单测、SPA 路由与字体图片预览、无库部署与外部探针 | 49.26s | 通过 |
| 项目 B（`matrix-go-stack`） | Go 1.26 API + 非 root `relay` + Redis + PostgreSQL 18.7 | 非 Python 开发容器与沙箱、第三方镜像、自定义迁移、非 root 机密文件、跨服务共享密钥、外网出站 | 116.94s | 通过 |
| 项目 C（`matrix-node-collab`） | Node.js 22 `gateway` + Nginx `portal` | Bearer 透传、WebSocket 双向收发、大图上传 SHA-256、动态首页、Node E2E 正式验收、合并队列合入主干 | 57.86s | 通过 |
| 项目 D（`matrix-quad-ops`） | 5 服务（`portal`、`core-api`、`job-worker`、`cron-scheduler`、`primary-db`） | 同机双环境与容量扣减、0 端口进程探针、多服务实时 SSE 日志脱敏、指定重启 `job-worker`、在线加密备份、升级与一键回滚 | 164.92s | 通过 |

## 3. 各项目实测明细

### 3.1 项目 A：`matrix-spa`（现代静态/SPA 站点）

1. **联网缓存构建**：在 `node:22.23.2-bookworm-slim` 容器中挂载 `/tmp/cloudhelm-p5-npm-cache` 并从 `https://registry.npmmirror.com` 安装 React 18、Vite、TypeScript 等依赖；首次联网安装耗时 `7.12s`（缓存写入 392 个文件），离线缓存二次安装耗时 `2.19s`；`npm run build` 产出真实 `dist/` 打包产物并构建 `nginx:1.29-alpine` 镜像。
2. **开发容器与沙箱检查**：在真实 `WorkspaceDevelopmentApplication` 开发容器中依次运行 `npx tsc --noEmit`、`node scripts/lint.mjs`、`node --test tests/spa.test.mjs`，全部返回退出码 `0`。
3. **预览反向代理**：经 `PreviewServer` + `PreviewProxy` 验证深层前端路由返回 `200 text/html`、静态字体 `.woff2` 返回 `font/woff2` 且 SHA-256 一致、静态 `.png` 返回 `image/png` 且 SHA-256 一致，Nginx 自定义 `Content-Security-Policy` 响应头完整保留。
4. **无库部署与外部探针**：部署至 Remote Agent 后 `database_revision` 保持 `null`；创建并运行带 `body_contains` 的外部 HTTP 探针 `spa-ext-overview`，返回 `200` 且判定通过。

### 3.2 项目 B：`matrix-go-stack`（非 Python 后端 + 中间件）

1. **非 Python 开发容器**：在 `golang:1.26-alpine` + `postgres:18-alpine` + `redis` 开发栈中运行 `go test -v ./...` 与 `go vet ./...`，均返回退出码 `0`。
2. **Compose r3 编译**：编译校验通过 4 个服务（`api`、`pg`、`redis`、`relay`）、两条网络（`internal_net` 设为 `egress: restricted`，`egress_net` 设为 `egress: allowed`）、跨服务共享密钥 `SHARED_SIGNING_KEY`（`services: [api, relay]`）及 `kind: file` 机密文件 `API_CERT_FILE`。
3. **运行态与安全校验**：
   - 目标数据库实测版本为 PostgreSQL `18.7`，通过自定义命令 `/app/migrate up` 与 `/app/migrate version` 完成非 Alembic 迁移，记录版本 `20261224-pg18-001`；
   - Go API 真实连通 Redis 完成 `PING`（`PONG`）、`SET`（`OK`）、`GET`（`phase5-redis-ok`）；
   - `api` 容器以非 root `10001:10001` 运行，成功读取只读机密文件且写入被拒绝；`api` 与 `relay` 读取到的 `SHARED_SIGNING_KEY` 完全一致；
   - 数据库 `cloudhelm_api` 角色读取密文表被 PostgreSQL 内核权限拦截；
   - 容器经 `egress_net`（网关 `192.168.0.1`）发起外部 HTTP 请求返回 `200`，外部接收端记录命中 `1` 次。

### 3.3 项目 C：`matrix-node-collab`（交互型全栈应用）

1. **导入、候选与构建**：导入真实 Git 仓库并建任务，修改文件后冻结候选并打包登记 `gateway` 与 `portal` 两份 OCI 归档。
2. **现代预览反代**：启动 `CandidatePreview`、`PreviewServer` 与 `PreviewProxy`，验证 `Authorization: Bearer ...` 透传登录与鉴权、`collab.v1` 子协议 RFC 6455 WebSocket 双向消息收发、`619,373` 字节图片二进制上传（服务端与客户端 SHA-256 精确一致）以及连续两次请求动态首页返回不同时间戳且均成功。
3. **通用正式验收**：经 `final_verification` 执行项目内 Node E2E 测试脚本与 HTTP 检查，产出验收报告 `verification-31e6823062a047859529de7acfdd2a74`，通过项为 `["e2e.node_collab", "gateway.health", "portal.home"]`。
4. **合并队列合入主干**：经 `MergeQueueApplication` 审核并调用 `execute_merge` 真实合入 `refs/heads/main`，主干提交从 `9fb32da54bd3` 推进至 `1b624fb52905`，合入后 `gateway/release_tag.txt` 更新为 `v1.1-candidate`，并核实保留双父合并记录与真实操作人信息。

### 3.4 项目 D：`matrix-quad-ops`（5 服务 + 0 端口 Worker 全运维闭环）

1. **单机多环境与容量扣减**：在同一目标机 `target-quad`（2000 MiB / 4000m / 10 GiB / 500 PIDs）上部署 `env-quad-a`（40%）与 `env-quad-b`（40%），两环境回环端口分别为 `[39409, 56909]` 与 `[49139, 55807]` 互不冲突，剩余容量精确为 `400 MiB / 800m / 2 GiB / 100 PIDs`。
2. **多服务心跳与 0 端口探针**：5 服务（`portal`、`core-api`、`job-worker`、`cron-scheduler`、`primary-db`）心跳正常上报且零漂移；0 端口服务 `job-worker` 与 `cron-scheduler` 走 `process` 探针通过健康检查。
3. **实时 SSE 日志脱敏**：通过 Hub API 拉取 `job-worker` 与 `core-api` 实时日志 SSE 流（各收到 3 条事件），确认 Bearer Token、数据库连接串密码与 API Key 均已替换为 `[REDACTED]`。
4. **指定服务重启**：停止 `job-worker` 触发无探针容器故障单后，提交 `RestartRequest(services=("job-worker",))` 并经 `incident.approve` 审批；Remote Agent 在独立 `restart_operations` 表记录操作 `restart-8c9b1510345e4cdf8027a2b66eaff921` 并完成重启，其余 4 个服务（`portal`、`core-api`、`cron-scheduler`、`primary-db`）容器 ID 与启动时间均未变动。
5. **在线加密备份、升级与一键回滚**：
   - 在线备份 `env-quad-a` 生成加密文件 `backup.enc`（编号 `backup-4950c5b1541945a290e75f74`，摘要 `sha256:4992c9655e86057d2f2c4e4db2a951068a08e8eb7b35b7290f5b53a6391`）；
   - 升级到包含新迁移版本的 `v2` 并确认接口返回 `v2`；
   - 调用 `POST .../rollbacks` 回滚至 `v1`：首次未确认迁移风险返回 `migration_risk_confirmation_required`，带上 `acknowledge_migration_risk: true` 后生成 `rollback_skip_migrations: true` 的回滚计划 `plan-73d26f70cacae8cd22c124a383e319c386884a492edeb9dfc826e783a66b1b4e`，通过标准审批并由 Remote Agent 真实部署完成，容器接口恢复返回 `v1`。

## 4. 配套分阶段验收与回归检查

除上述 Phase 5 矩阵外，同期完成的配套端到端与静态验证包括：

- **Phase 3 端到端通用发布与部署**：`uv run --frozen python -B -m scripts.p1.check_phase3_universal`（70.86s，退出码 `0`）及 `scripts.p1.check_secrets_stage_c`（通过）。
- **Phase 4 端到端通用运维与生产应急**：`uv run --frozen python -B -m scripts.p1.check_phase4_universal`（179.54s，退出码 `0`）。
- **数据库、契约与前端/Rust 校验**：`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`（Hub 186 路径 / 224 操作 / 440 模型，Remote 18，Runner 13）、`scripts.p1.check_database`（104 张业务表 + API/Worker 权限边界）、`scripts.p1.check_workspace_git`（40 用例）、`scripts.p1.check_artifact_content`、`scripts.p1.check_sync`、`scripts.p1.check_preview_stage_a`、`scripts.p1.check_web_tools_stage_b`、`node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm run build`（161 模块）、`cargo test --locked --offline`（20/20）与 `cargo check --locked --offline --features custom-protocol` 全部通过。

## 5. 已知限制与未测范围

- 在非 root WSL 开发宿主机运行 `containers.py` 机密文件落盘时，因无 `CAP_CHOWN` 无法对 `10001:10001` 执行 `chown`，代码自动触发只读权限降级保障容器可读；在 root 托管 Linux 节点上会按预期执行 `chown` 并保持 `0400`/`0440`。
- 本次矩阵测试在单机 WSL 环境中执行，跨机物理部署与远端实机联调将在后续部署步骤中于独立 Hub（`10.8.0.88`）与 Remote 节点（`10.8.0.4`）单独核验并记录。
