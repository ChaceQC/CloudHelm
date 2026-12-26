# 阶段 4 验证记录

2026-12-26 在 `dev` 分支按 [REL-01～05](../../implementation/backend-refactor/04-release.md) 与 [AUTO-03](../../implementation/backend-refactor/00-automation.md#auto-03) 完成源码版本、独立构建、多位置制品、发布验证、独立 Release 及按序部署准备改造。软件版本保持 `0.35.0`，工作流应用升级为 `0.19.0`，Hub 对外接口升级为 `hub-api-r33`。后端校验在 WSL Ubuntu 24.04 使用 `.venv/bin/python` 和隔离临时 PostgreSQL 执行，桌面端与 Rust 检查在 Windows 执行。

## 改动概况

- **REL-01（独立仓库、只读源码版本与配置清单）**：新建 [modules/repositories/](../../../modules/repositories/) 并删除 `modules/projects/source_*.py` 及 `modules/projects/workflows.py`；拆出 `repositories`、`source_revisions`、`repository_operations`、`git_credentials*` 表，登记前经 `GitObjectStore.inspect_commit` 核对内容并写入 `refs/cloudhelm/revisions/<source_revision_id>` 保活引用；工作区与 `CandidateSnapshot` 显式绑定 `source_revision_id` 并与只读源码版本隔离；路由切换为 `/api/projects/{project_id}/repositories*` 与 `/api/projects/{project_id}/source-revisions*`；将 `ComposeRuntimeInput` 重命名消除与 Agent 契约重名，Compose 编译器保留 `${VAR:-default}` 插值来源、解耦变量与密钥声明名、识别 `env_file` 与原生 `secrets`/`configs.file`，删除 `ProjectServiceSpec` 中被忽略的配置字段，`deployment_requirements` 收口到编译器并输出逐服务配置清单与 `diff_config_manifests`。
- **REL-02（独立构建模块）**：新建 [modules/builds/](../../../modules/builds/) 并删除 `modules/delivery/{tables,runner_tables,runner_dispatch,commands,queries,receipts,errors}.py`；移除 `build_runs` 对 `tasks`/`task_inputs` 的必填外键，区分 `source_revision` 直接构建与 `candidate` 候选构建并记录 `variant_digest`；接口切换为 `/api/projects/{project_id}/builds*`，工作流切换为 `builds.build.v1`；支持无任务直接按 `SourceRevision` 构建与同输入构建复用（`find_reusable_build`），同时修复 `operation_access` 与 `BuildApplication.query` 的项目/任务作用域鉴权。
- **REL-03（按内容登记制品与多副本位置）**：在 [modules/artifacts/](../../../modules/artifacts/) 新增 `artifact_contents`（不可变）与 `artifact_locations` 表，统一收口本地与节点制品内容和位置登记；删除单路径 `check_target_archive`，改为按项目、目标安装和平台解析 `ArtifactDeliveryRoute`（同机 `node_local` 优先，坏副本标 `corrupted` 自动切向其余 `verified` 副本，全坏精确报出缺失服务角色与摘要）；`RegistryImageSource` 拒绝无摘要标签来源，并新增 `fetch_and_register_registry_artifact` 拉回校验发布后才登记为有效制品。
- **REL-04（集成验收与发布验证分离）**：新建 [modules/releases/](../../../modules/releases/) 并删除 `modules/delivery/release_*.py`、`modules/delivery/workflows.py` 及无调用方的 `services/dev-runner/site_validation.py`；集成模块仅留任务级 `final_check`，新增 `source_acceptances` 与 `release_validations` 表及 `releases.validate.v1` 工作流，接口按 `operation_id` 查询 `ReleaseValidationRecord` 并补齐中断清理；彻底删除 `deployment_prepare.py` 与桌面端 `CreateDeliveryModal.tsx` 从 `verification_configuration` 借值的逻辑。
- **REL-05（独立 Release 与三路失败分流）**：`POST /api/projects/{project_id}/releases` 改为仅接收 `validation_operation_id`（与可选 `delivery_id`），由服务端重核构建、验收、人工结论和运行验证并按 `release_input_digest` 幂等去重；`ReleaseManifest`（`release-manifest-r2`）去掉单位置字段、将 `task_id` 改可选并锁定 `source_revision_id` 与 `config_manifest`；部署规划、审批前检查、`check_approval_current` 与步骤许可签发前统一回查 `check_release_validity`（证据撤销后立刻阻止新许可）；清理全仓对 `release.task_id` 的必填依赖；`deployment_rework.py` 改为 `environment_config`、`node_or_capacity`、`repository_code` 三路分流，代码返工交由 `collaboration` 受理并按计划去重。
- **AUTO-03（按序部署与缺配置待办续跑）**：新增 `POST /api/projects/{project_id}/deliveries`、`GET /api/projects/{project_id}/environments/{binding_id}/config-preview` 与持久化表 `delivery_config_todos`；放开 `project_deliveries.task_id` 可空；`handle_release_prepare_deployments` 改为按 `binding_ids` 严格逐环境推进，前序环境 `health_verify` 通过上线观察后才唤醒下一个环境；缺配置落持久化待办且收件箱直接查表，发新版 Release 不影响老待办，用户在待办中保存并采用配置后同事务带新去重键唤醒原交付与原 Release；同步升级 Desktop React 界面、Tauri Rust 安全白名单/请求校验与三份 OpenAPI 快照。

## 后端与契约检查（WSL Ubuntu 24.04）

从仓库根目录运行以下命令，结果全部通过。

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| 全仓 AST 语法、内部导入与示例 OpenAPI | 扫描 `database/`、`modules/`、`services/`、`packages/`、`scripts/`、`tests/` 及示例共 707 个 `.py` 文件 | 0 语法错、0 损坏导入、示例 OpenAPI 一致 |
| 契约规则 | `.venv/bin/python -B -m tests.contracts.rules` | 5 组核心规则全部通过 |
| 三份 OpenAPI 快照 | `.venv/bin/python -B -m tests.contracts.public_openapi` | `hub-api-r33`，Hub 205 路径（249 操作）/ Remote 18 路径 / Runner 13 路径全部匹配 |
| Git 文件视图与保活引用 | `.venv/bin/python -B -m tests.contracts.workspace_git` | 48 用例通过（含保活引用与强推后旧版本读取） |
| OCI 归档内容校验 | `.venv/bin/python -B -m tests.contracts.artifact_content` | 通过（`artifact-content-r2`） |
| 示例后端依赖锁 | `uv lock --check --directory examples/standalone-project/backend` | 通过（22 个包） |
| 空库初始化与角色权限 | `.venv/bin/python -B -m tests.integration.database.init_and_roles` | 通过（115 张业务表，工作流应用 `0.19.0`） |
| 阶段 4 专项全量集成测试 | `.venv/bin/python -B -m tests.integration.releases.phase4_pipeline` | 全部 6 组场景原样直跑通过（`REL-01`～`REL-05`、`AUTO-03`，覆盖强推读旧版本、零任务独立构建、坏副本切换与全坏明细、验证隔离值不漏入生产、证据撤销拦截许可、三路失败分流、顺序部署与发 V2 后补配置续跑 V1） |
| 既有领域集成回归（16 项） | `delivery.{deployment_requirements,deployment_materials,deployment_authorization,release_request_order(4 模式含 release_preview),node_artifact_handoff,archive_closeout,secrets_and_mounts}`、`execution.{operation_isolation,runner_binding,runner_ledger}`、`collaboration.{task_start,git_push}`、`sync.snapshot_and_stream`、`operations.{incident_investigation,oci_backup,oci_selection_backup}` | 全部通过 |

## 客户端与文档检查

Windows 下以下命令全部通过：

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
npm.cmd --prefix apps/desktop run build
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
git diff --check
```

- `apps/desktop/src/agent-contract.generated.ts` 与 `packages/contracts/openapi/hub.json` 校验一致。
- Desktop 前端构建 178 个模块、0 TypeScript 错误通过（Vite 仍提示 `feature-operations`/`feature-delivery`/`feature-models` 两处既有分块循环依赖）。
- Tauri Rust 单元测试 25/25 全部通过（含 `hub-api-r33` 新路由白名单与新 `POST /releases` 请求体校验）。
- 全仓受追踪 Markdown 文档相对路径链接 0 断链。

## 限制与未执行项

- 未执行 `examples/standalone-project/frontend` 的 `npm ci && npm run build`（本阶段未改动其源码）。
- 未执行依赖外部真实容器 Matrices 的完整 `tests.e2e.*` 长耗时套件（已全部完成代码迁移、AST 语法与全符号动态导入验证）。
- 未做真实付费模型调用、公网外部镜像仓库推拉、真实远端 SSH 节点部署与 Windows 原生 Tauri 窗口人工走查。
