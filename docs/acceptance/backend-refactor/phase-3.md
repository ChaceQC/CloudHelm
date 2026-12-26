# 阶段 3 验证记录

2026-12-26 在 `dev` 分支按 [LAY-01～04](../../implementation/backend-refactor/03-layout.md) 完成目录、契约、协议与文档重整（依次提交 `a44868b`、`ecea463`、`d05e76d`、`256d72b` 及文档收尾提交）。软件版本为 `0.35.0`，工作流应用为 `0.18.0`，Hub 对外接口升级为 `hub-api-r32`。后端校验在 WSL Ubuntu 24.04 使用 `.venv/bin/python` 和临时 PostgreSQL 执行，桌面端与 Rust 检查在 Windows 执行。

## 改动概况

- **LAY-01（`a44868b`）**：清理 `scripts/` 下 96 个失效脚本与旧演练，拆分为 `scripts/stack/`、`scripts/ops/`（仅留正式运行栈与运维 CLI）和 `tests/{fixtures,contracts,integration,e2e}/`；`probe_development_storage.py` 迁入 `services/dev-runner/development_storage_probe.py`；`.github/workflows/check.yml` 补全 `scripts/`、`tests/` 语法与全仓 AST 内部导入检查。
- **LAY-02（`ecea463`）**：删除 `packages/contracts/{p0,p1,p2}` 及 6 个零引用历史文件，重组为 16 个业务域子包（86 个模块，0 循环依赖、0 反向导入 `modules.*`）、`openapi/{hub,remote,runner}.json` 和 `data/model_prices/`，将 `delivery_digest` 下沉到 `common/primitives.py` 并重写全仓导入；三份 OpenAPI 重组时保持字节级一致。
- **LAY-03（`d05e76d`、`256d72b`）**：拆分 `infra/p1/` 为 `infra/test-postgres/`、`infra/runtime/buildkit.apparmor` 与 `infra/reference-build/`；删除 `examples/p1-5-html/`、`examples/desktop-examples.md` 及本地未追踪空目录；重命名 5 份桌面端 `phase4-*.css` 与 61 个 `.ch-p4*` 类名（`.ch-p4-filter-*` 改为 `.ch-incident-filter-*` 避开 `shell.css` 冲突）；全仓协议、事件、命令、Docker 标签与错误码统一去阶段前缀（Hub API 升至 `hub-api-r32`，同步修复 `useHub.ts` 的 `verification-r2` 版本失配），重新导出三份 OpenAPI 和 `agent-contract.generated.ts`。
- **LAY-04**：删除 195 份过时验收、计划、决策、手册与架构稿；总设计书改名为 `云舵 CloudHelm 毕设设计书.md`，删 `06a-workpackages.md`，按现行代码修准设计文档、8 篇决策、23 篇无前缀开发手册（合并 `emergency-recovery.md`）、`support-matrix.md`、`universal-dev.md` 及各组件 README；重绘 `CloudHelm-architecture.{drawio,svg,png}`；瘦身 `PROJECT_PLAN.md`（90 行）与 `PROJECT_PROGRESS.md`，回刷重构计划文档路径。

## 后端与契约检查（WSL Ubuntu 24.04）

从仓库根目录运行以下命令，结果全部通过。

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| 仓库结构、编码与示例 OpenAPI | 对应 `.github/workflows/check.yml` 仓库结构、UTF-8、`RuntimeInput`/`TurnResult`/`AcceptedReceipt`、JSON 语法及 `examples/standalone-project/backend/openapi.json` 一致性检查 | 通过 |
| 全仓 AST 语法与内部导入 | 扫描 `database/`、`modules/`、`services/`、`packages/`、`scripts/`、`tests/` 共 680 个 `.py` 文件 | 0 语法错、0 损坏导入、0 残留旧脚本/旧契约路径 |
| 契约规则 | `.venv/bin/python -B -m tests.contracts.rules` | 5 组活规则全部通过 |
| 三份 OpenAPI 快照 | `.venv/bin/python -B -m tests.contracts.public_openapi` | `hub-api-r32`，Hub 195 路径 / Remote 18 路径 / Runner 13 路径全部匹配 |
| Git 文件视图与安全路径 | `.venv/bin/python -B -m tests.contracts.workspace_git` | 40 用例通过 |
| OCI 归档内容校验 | `.venv/bin/python -B -m tests.contracts.artifact_content` | 通过（`artifact-content-r2`） |
| 示例后端依赖锁 | `uv lock --check --directory examples/standalone-project/backend` | 通过（22 个包） |
| 空库初始化与角色权限 | `.venv/bin/python -B -m tests.integration.database.init_and_roles` | 通过（109 张业务表，使用 `infra/test-postgres/compose.yaml`） |
| 核心域集成测试 | `tests.integration.collaboration.task_start`、`execution.operation_isolation`、`delivery.deployment_requirements`、`delivery.deployment_authorization`、`sync.snapshot_and_stream` | 全部通过 |
| 离线单元检查 | `tests.integration.execution.runner_ledger`、`delivery.archive_closeout`、`delivery.deployment_materials`、`delivery.node_artifact_handoff`、`collaboration.github_actions`、`operations.oci_backup`、`operations.oci_selection_backup` | 全部通过 |

## 客户端与文档检查

Windows 下以下命令全部通过：

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
npm.cmd --prefix apps/desktop run build
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml
git diff --check
```

- Desktop 前端构建 178 个模块通过（Vite 仍提示 `feature-operations`/`feature-delivery`/`feature-models` 两处分块循环依赖）。
- Rust 单元测试 25/25 全部通过。
- 全仓 77 份受追踪 Markdown 文档 UTF-8、LF、相对路径链接与标题锚点校验通过（0 断链、0 坏锚点）。
- 全仓源码、配置与示例正则扫描确认无残留 `p0`～`p6` / `phase4` / `ch-p4` 工程标识（`scripts/stack/` 保留对已部署测试机 `/var/lib/chp4-*` 和 `P4_NODE_TOOLS` 的路径兼容）。

## 限制与未执行项

- 未执行 `examples/standalone-project/frontend` 的 `npm ci && npm run build`（本阶段未改动其源码，本地未安装其 `node_modules`）。
- 未做真实付费模型调用、真实远端 SSH 节点部署与 Windows 原生 Tauri 窗口人工走查。
