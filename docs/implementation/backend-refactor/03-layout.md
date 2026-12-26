# 按功能域重整代码、测试与文档

[返回总计划](README.md) · 前置 [RUN-05](02-execution.md) · 下一项 [REL-01](04-release.md)

仓库目前混进了 10 套不同开发计划的阶段编号（`p0`～`p6`、`P01`～`P09`、`T-SIM`、`A00`～`D04`、`Stage A～D`、两套 `Phase 1～5`、跨项目五批等）。代码、测试和文档普遍按历史开发阶段分区，而不是按功能和业务域分区：连阶段 0～2 新加的契约和测试还在往 `packages/contracts/p1/`、`p2/` 和 `scripts/backend_refactor/` 里塞，`scripts/` 超过一半是已失效的僵尸脚本，总设计书和开发手册里积压了大量与现行代码冲突的旧内容。

本章作为独立阶段插入在发布与环境改造之前，分四步一次性理顺测试与脚本、契约包、协议标识/基础设施/前端样式以及全仓文档，让后续阶段 4～8 直接落在新结构下。

## LAY-01 拆分运维脚本与测试目录，清理僵尸脚本

前置 [RUN-05](02-execution.md)。先砍掉坏脚本，下一步重写契约 import 时就不用替死代码白改几百行。

**现在的问题**

- `scripts/` 共有 171 个文件（近 5 万行），经静态导入与运行时核查，其中 **90 个（52.6%）已经失效**：39 个直接 `ImportError`（引用已删的 `reference_inputs`、`ghcr`、`enqueue_autopilot` 等），31 个传递导入报错（`scripts/multi_service/` 与全部 8 个 `p6_autopilot_*.py` 全坏），20 个运行时必炸或为孤立的历史演练。
- 13 个正式运维与运行栈 CLI 披着 `p4_` 外衣（[p4_backup.py](../../../scripts/p4_backup.py)、[p4_recovery.py](../../../scripts/p4_recovery.py)、[p4_restore_compare.py](../../../scripts/p4_restore_compare.py)、[p4_build_node.py](../../../scripts/p4_build_node.py)、[p4_node_tools.py](../../../scripts/p4_node_tools.py)），而且 [stack_node.py](../../../scripts/stack_node.py) 和 `p4_node_tools.py` 还在从半残僵尸脚本（`p4_release_host.py`、`p4_node_ssh.py`）里借用函数；活跃测试也在从已废止的 `p4_git_recovery.py`、`p6_autopilot_{dev,completion}_check.py` 里借 helper。
- 生产代码反向耦合测试脚本：[development_storage_maintenance.py](../../../services/dev-runner/development_storage_maintenance.py) 第 287 行起子进程调用 `scripts.p1.probe_development_storage`；[oci_image_io.py](../../../services/dev-runner/oci_image_io.py) 为已坏脚本 `p4_delivery_images.py` 留着兼容别名。
- [check.yml](../../../.github/workflows/check.yml) 第 84 行语法扫描只写死了 `scripts/p0` 和 `scripts/p1`，漏扫了 `scripts/backend_refactor` 和顶层脚本。

**怎么改**

1. **剥离跨区依赖**：把 `p4_release_host.py` 的 `runner`/`registration`/`failure` 收回运行栈模块，把 `p4_node_ssh.py` 的最小 `ssh()` 收回 `node_tools.py`；把活跃测试借用的 Agent Mock 与合并队列 helper 抽入 `tests/fixtures/`；把 `scripts/p1/probe_development_storage.py` 迁入 `services/dev-runner/development_storage_probe.py` 并更新子进程模块名；删掉 `oci_image_io.py` 的旧别名。
2. **清理死脚本**：直接 `git rm` 全部 90 个僵尸脚本、3 个抽空后的外壳（`p4_git_recovery.py`、`p6_autopilot_{dev,completion}_check.py`）和整个 `scripts/multi_service/` 目录。
3. **按职责分家**：正式运维与运行栈 CLI 留 `scripts/`，自动化测试与夹具迁入 `tests/`，彻底消灭 `p0/`、`p1/`、`p4_*`～`p6_*`、`check_phase*`、`stage_*`、`backend_refactor/` 命名：

```text
scripts/                           # 只放正式运维与运行栈 CLI（零测试代码）
├── cloudhelm.sh                   # 入口不变，内部调 scripts.stack.cli
├── stack/                         # cli.py、runtime_io.py、restore.py、node_connect.py、node_services.py、node_builder.py、node_tools.py
└── ops/                           # backup.py、backup_postgres.py、oci_backup.py、recovery.py、target_inventory.py

tests/                             # 全部自动化验证与夹具，按层次 + 业务域分区
├── fixtures/                      # database.py、hub.py、workspace.py、target.py、runner.py、agent_mock.py、merge_queue.py、task_project.py + samples/
├── contracts/                     # CI 必跑静态校验：rules/（原 p0 活规则）、public_openapi.py、workspace_git.py、artifact_content.py
├── integration/                   # 按后端域分区：database/、sync/、collaboration/、execution/、delivery/、previews/、tool_gateway/、operations/
└── e2e/                           # 原 check_phase1~5 重命名：universal_{intake_build,preview_proxy,compose_release,monitoring,project_matrix}.py
```

4. **同步 CI 与节点打包**：更新 [check.yml](../../../.github/workflows/check.yml) 把语法扫描从 `scripts/p0`、`scripts/p1` 改为全扫 `scripts` 与 `tests`，把 4 条检查命令切到 `tests.contracts.*`，并补一条 AST 导入完整性检查；同步更新 `scripts/cloudhelm.sh` 和 `scripts/stack/node_connect.py` 的打包清单（同时移除其中对旧 `docs/acceptance/{p3,research}` 的打包条目）。

**怎么验证**

- 跑通全部 CI 检查（契约规则、三份 OpenAPI、Git 读取、OCI 归档）和 AST 全量导入检查（0 损坏导入）。
- 跑核心集成测试（`database`、`collaboration`、`execution`、`delivery`）确认绿灯，并用 `git grep` 确认代码和 CI 中不再引用 `scripts.p0`/`p1`/`p4_`/`p5_`/`p6_`/`backend_refactor`。

## LAY-02 按业务域重组 `packages/contracts/`，删除 `p0/`、`p1/`、`p2/`

前置 LAY-01。

**现在的问题**

- `packages/contracts/` 下 115 个文件全按历史阶段塞在 `p0/`（18）、`p1/`（67）、`p2/`（30）三个目录里，连重构阶段 0～2 新增的契约文件都还在往 `p1/`、`p2/` 里写。
- 按阶段切分造成了 **9 个重名类冲突**（`RuntimeInput` 出现 3 次；`ReleaseManifest`/`EnvironmentConfigRevision`/`MigrationRevision` 的 `p0` 版早已脱节且零业务引用）、**10 组同一功能跨目录切碎**（如应急维护跨 `p0`/`p1` 拆成 3 个文件，故障调查跨 `p1`/`p2` 拆成 2 个文件，预览跨 `p0`/`p2` 拆成 3 个文件还夹带人测模型）、**10 处 `p1 -> p2` 反向依赖**，以及 5 处从契约层反向 import `modules.delivery.release_recipe.delivery_digest`。
- `p0/` 下有 6 个文件零业务引用：`runtime_contracts.py`、`remote-plan.schema.json`、`delivery_contracts.py`、`migration_contracts.py`、`decision_schema.py`、`decisions-r1.schema.json`。

**怎么改**

1. **按业务域重组为 16 个子包 + 2 个数据目录**，对齐[重构总计划](README.md)的模块边界，直接删除 `p0/`、`p1/`、`p2/`：

```text
packages/contracts/
├── common/        # 零外依赖基元（primitives.py 吸收 delivery_digest，references.py）
├── workflow/      # 持久命令、事件信封与 DBOS 入队
├── identity/      # 主体、权限、角色与会话（把混放的 Project* 拆回 projects/）
├── projects/      # 项目设置、描述符、仓库源码、部署要求与部署分析
├── tasks/         # 任务控制、请求/结果、工作计划、工作项、返工与消息
├── workspaces/    # 工作区 Git、写操作、物理候选与接管
├── integration/   # 固定候选、组合、合并队列、验收、人测与 Actions
├── releases/      # 构建、制品、镜像仓库、Compose、迁移链（REL-05 再拆出 manifests.py）
├── deployments/   # 环境绑定、配置修订、计划、准备、密钥、预授权、许可与取消清理
├── maintenance/   # 重启、备份与应急（合并 3 个 emergency 文件）
├── operations/    # 探针、漂移、证据、故障、调查（p1+p2 合并）、修复/回合并与应急控流
├── agent/         # 运行时、单轮输入输出、会话、模型配置/用量、工具协议与专职 Agent
├── execution/     # 宿主资源池、预留协议与开发存储
├── nodes/         # Remote Agent / Dev Runner 通道与引导协议
├── sandboxes/     # 开发环境与预览沙箱（对齐 modules/sandboxes/）
├── queries/       # 同步、收件箱、交付进度、项目操作列表与栈健康
├── openapi/       # hub.json、remote.json、runner.json
└── data/model_prices/  # official-model-prices-r2.json、r3.json
```

2. **归并、纠偏与删旧**：合并 14 组被阶段拆散的小文件；把 3 处夹带私货的模型拆回所属域（`identity_*` 里的项目模型回 `projects/settings.py`，`preview_environments.py` 里的人测选项回 `integration/human_tests.py`，`deployment_analysis.py` 里的建任务请求回 `tasks/requests.py`）；把 4 行纯函数 `delivery_digest` 下沉到 `common/primitives.py` 断开反向依赖；删除 `p0/` 下 6 个零引用历史文件，将仍在使用的 5 组纯规则校验并入 `tests/contracts/rules/`。
3. **批量重写导入与 8 处硬编码路径**：用 AST 脚本一次性替换全仓约 1,300 条 `from packages.contracts.p[012]` 导入；同步更新 8 处路径硬编码——重点含 [remote_packager.py](../../../modules/delivery/remote_packager.py)（`_BUNDLE_PATTERNS` 改 `packages/contracts/**/*.py`）、[model_config_presets.py](../../../modules/agent_runtime/model_config_presets.py)、[generate-agent-contract.mjs](../../../apps/desktop/scripts/generate-agent-contract.mjs)（及重新生成 `agent-contract.generated.ts` 首行注释）、`tests/contracts/public_openapi.py`、[check.yml](../../../.github/workflows/check.yml) 和节点打包脚本。
4. 本步只做结构重组，不改对外可见的 Pydantic 类名和字段，确保三份 OpenAPI 快照内容保持字节级一致（如 `compose.py` 里的 `RuntimeInput` 重命名留到 `REL-01`，`ReleaseManifest` 拆进 `releases/manifests.py` 留到 `REL-05`）。

**怎么验证**

- 三份 OpenAPI 校验（`tests.contracts.public_openapi`）100% 通过且内容无差异；契约规则、Git、OCI 检查通过。
- Desktop 类型校验（`generate-agent-contract.mjs --check`）与前端构建通过；`git grep "packages[./]contracts[./]p[012]"` 在源码、测试和配置中清零。

## LAY-03 清除源码、协议常量、基础设施与桌面端的阶段标识

前置 LAY-02。

**现在的问题**

- 源码里残留 170+ 个带 `p0-`～`p5-` 前缀的协议版本、事件版本、命令版本、Docker 标签和内部引用（如 `p1-hub-api-r31`、`p1-sync-r1`、`p2-agent-stream-r1`、`p2-project-descriptor-r2`、`cloudhelm.p1.compose-r3`、`p1-task-event-r1`、`f"p5-{operation}-r1"`、`emergency_not_enabled_before_p4`），而近期新增的业务已经自然改用无前缀的 `<domain>-r<N>`；多处事件和命令版本号在生产者与消费者各手写一份。
- 数据库留有一处带前缀约束：[modules/workflow/tables.py](../../../modules/workflow/tables.py) 第 32 行的 `p1_business_kind`（基线 SQL 展开为 `ck_workflow_bindings_p1_business_kind`）；[modules/operations/priority.py](../../../modules/operations/priority.py) 咨询锁前缀为 `"p5-priority-"`。
- [infra/p1/](../../../infra/p1) 混放了临时测试 PG（`compose.yaml`）、生产 BuildKit AppArmor 策略（`p4-buildkit.apparmor`）和 `reference-build/`；[examples/p1-5-html/](../../../examples/p1-5-html) 是零引用的早期静态原型；本地还残留未追踪的空目录（`modules/agent-runtime/`、`modules/tool-gateway/`、`infra/p0/`、`integrations/`）。
- 桌面端有 5 个 `phase4-*.css` 文件和 61 个 `.ch-p4-*`/`.ch-p4d-*` 类名（影响 30 个 TSX 文件）；[security.rs](../../../apps/desktop/src-tauri/src/security.rs)、[useHub.ts](../../../apps/desktop/src/useHub.ts)、[AgentRunLiveStream.tsx](../../../apps/desktop/src/components/AgentRunLiveStream.tsx)、[DeploymentRequirementsPanel.tsx](../../../apps/desktop/src/components/DeploymentRequirementsPanel.tsx) 和 [types.ts](../../../apps/desktop/src/types.ts) 里强校验了多个 `p1-`/`p2-` 协议字符串。

**怎么改**

分两小步推进，把无协议变动的物理/样式清理和需要四端同切的协议切换隔开：

1. **无协议变动清理**：
   - 把 `infra/p1/` 按用途拆为 `infra/test-postgres/`（`compose.yaml` 环境变量改 `CLOUDHELM_TEST_PG_*`）、`infra/runtime/buildkit.apparmor`（profile 改 `cloudhelm-buildkit`）和 `infra/reference-build/`（内部标识去掉 `p0`/`p1` 前缀），同步更新 `tests/fixtures/database.py` 和 `scripts/stack/`。
   - 删除零引用的 `examples/p1-5-html/`、`examples/desktop-examples.md` 及本地空目录。
   - 桌面端 5 个样式文件去 `phase4-` 前缀改名为 `deploy.css`、`ops-settings.css`、`inbox-create.css`、`merge-test.css`、`task-agent.css`，61 个 `.ch-p4-*`/`.ch-p4d-*` 类名去阶段前缀改名（改前核对无重名），同步更新 30 个 TSX 文件及 Rust `security.rs` / `bridge.rs` 里的 `p3`/`phase4` 单测名。
   - 修改 `modules/workflow/tables.py` 与 [hub_baseline.sql](../../../database/migrations/hub_baseline.sql) 中的 `p1_business_kind` 约束名为 `business_kind`，把咨询锁前缀改为 `"priority-queue-"`。
2. **四端原子切换协议常量**：
   - 将全仓 170+ 个 `p0-`～`p5-` 协议、事件、命令、存储和 Docker 标签常量统一去掉阶段前缀，沿用 `<domain>-r<N>` 风格（例如 `hub-api-r32`、`sync-r1`、`agent-stream-r1`、`runner-channel-r3`、`resources-r2`、`cloudhelm.compose-r3`、`project-descriptor-r2`、`operations-tools-r2`、`task-event-r1`、`deployment-cancel-r1`，错误码 `emergency_not_enabled_before_p4` 改 `emergency_mode_disabled`、`cloudhelm.scope` 改 `"candidate-" + kind`）。
   - 把事件 `schema_version` 和命令 `request_schema_revision` 收口为领域内单一常量，消除生产者与消费者双写字符串。
   - 同步更新 3 份示例项目的 `cloudhelm.project.json`、`examples/renamed-notes/compose.yaml` 和 `examples/standalone-project/compose.yaml` 的标签。
   - 重新生成三份 OpenAPI 快照（`packages/contracts/openapi/{hub,remote,runner}.json`）和 `apps/desktop/src/agent-contract.generated.ts`，同步更新 `security.rs`、`useHub.ts`、`AgentRunLiveStream.tsx`、`DeploymentRequirementsPanel.tsx` 和 `types.ts`。

**怎么验证**

- 在新空库执行数据库初始化与 `tests.integration.database.init_and_roles`；三份 OpenAPI 与全部 `tests.contracts.*` 通过。
- Windows 下执行 `node apps/desktop/scripts/generate-agent-contract.mjs --check`、`npm.cmd --prefix apps/desktop run build` 和 `cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml` 全部通过。
- 对 `modules/`、`services/`、`packages/`、`database/`、`apps/desktop/`、`infra/` 跑正则扫描，确认无残留 `p0`～`p6` / `phase4` / `ch-p4` 工程标识。

## LAY-04 全仓文档大清理、去阶段编号与按代码纠错

前置 LAY-03。放在阶段 3 最后一步，等代码、契约、测试路径和协议名全部定型后，一次修准全仓文档链接。

**现在的问题**

- 全仓 278 份文档中约 **196 份已过时或失效**，且不同开发计划的 `P0～P6`、`P01～P09`、`A00～D04`、`T-SIM`、`Stage A～D`、两套 `Phase 1～5` 混杂在一起。
- **总文档与设计文档多处过时或打架**：[云舵 CloudHelm 毕设设计书 v4.12.md](../../../云舵%20CloudHelm%20毕设设计书%20v4.12.md) 文件名与正文版本（`v4.13`）打架、引用已删的 `D02 §12.4/12.5`、把自动生产修复划入后续扩展（与 `AUTO-05` 冲突）、仍写只读部署分析建专项任务（与 `RUN-03` 冲突）；`docs/design/01～06` 存在队列名与代码不符、`live_preview` 未归 `sandboxes`、`D04` 与 `ENV-01`/配置专题冲突、`D05` 故障复发与 `OPS-02` 冲突、`D06` 代码目录树错误等问题；`06a-workpackages.md` 是纯立项人日估算且有死锚点。
- **顶层入口与支持矩阵失真**：[PROJECT_PLAN.md](../../../PROJECT_PLAN.md) 1,894 行里 99% 是已结束或作废旧计划；[PROJECT_PROGRESS.md](../../../PROJECT_PROGRESS.md) 3,387 行里 85% 是旧流水账并有 28 处断链；[support-matrix.md](../../acceptance/support-matrix.md) 把已删除的 GHCR 列为已验证支持、Desktop 版本前后矛盾、仍写 Compose 仅支持 6 个字段；[README.md](../../../README.md) 和 [AGENTS.md](../../../AGENTS.md) 链向多份废弃入口。
- **目录积压与手册错误**：`docs/acceptance/` 167 文件中 154 个为过时碎片与失效补丁/脚本；`docs/implementation/` 除 `backend-refactor/` 外 23 篇为已完结旧计划；`docs/decisions/` 11 篇已失效；`docs/development/` 25 篇带 `pX-`/`a00-` 前缀，其中 `p5-operations.md`、`p2-runtime.md`、`p1-desktop.md`、`p1-engineering.md`、`p1-remote-agent.md`、`p2-verification.md`、`checks.md` 与现行代码偏差严重。

**怎么改**

1. **清理并修准总文档与核心设计文档**：
   - 将总设计书改名为 `云舵 CloudHelm 毕设设计书.md`（同步修改 [check.yml](../../../.github/workflows/check.yml)、`README.md`、`AGENTS.md`、`PROJECT_PLAN.md`、`docs/design/README.md` 5 处路径），修正与现行代码及自动交付冲突的条款，删掉 `P0～P6` 人日估算与 `06a` 链接。
   - 删除 [06a-workpackages.md](../../design/06a-workpackages.md)；逐篇修正 `docs/design/README.md` 和 `01`～`06`（补正模块表、DBOS 队列名、`sandboxes`、`RUN-02/03/05`、`ENV-01`、`OPS-02`、配置专题对齐、真实目录树，去掉 `P0～P6` 旧口吻和旧实施文档外链）。
   - 瘦身 [PROJECT_PLAN.md](../../../PROJECT_PLAN.md) 至 ~120 行（当前基线 + 重构阶段 0～8 总表 + 重构后交付目标 + 真实未决项）；瘦身 [PROJECT_PROGRESS.md](../../../PROJECT_PROGRESS.md)（保留重构主线记录，下方压缩为历史里程碑与提交索引表）；更新 [README.md](../../../README.md)、[AGENTS.md](../../../AGENTS.md) 和 [GitHub协作与合并流程.md](../../GitHub协作与合并流程.md)。
2. **清理其余文档目录并按主题重命名**：
   - `docs/acceptance/`：删除 154 个历史碎片，仅保留 13 个有效文件（重写 `support-matrix.md`、给 `universal-dev.md` 去掉“Phase 5”编号、留 `backend-refactor/` 和 CI 依赖的 `reference/r1/` 资产）。
   - `docs/implementation/`：删除除 `backend-refactor/` 外的 23 篇历史计划，将 `reference-requirements-r1.md` 迁入 `examples/standalone-project/requirements.md`。
   - `docs/decisions/`：删除 11 篇过时决策（5 篇 `2026-12-22` 临时放行 + 6 篇 `p0/` 过时决策），余 8 篇去掉 `p0/`、`p2/` 子目录并按代码修准。
   - `docs/development/`：删除 `a00-isolated-install.md`、`p0-seams.md`、`p5-ghcr.md`、`demo-workflow.md` 4 篇失效手册；其余 24 篇全部去掉 `pX-` 前缀（`emergency-hub`/`local` 可合并为 `emergency-recovery.md`）并按现行代码逐篇修错（重点重写 `operations.md`、`verification.md`、`desktop.md`、`agent-runtime.md`、`engineering.md`、`remote-agent.md`、`checks.md`）。
   - `docs/architecture/`：删除 2 篇 2026-11-19 旧评审与旧设计稿，修复 `2026-11-28-hash-necessity-review.md` 的 7 处源码断链，按现行架构重绘 `CloudHelm-architecture.{drawio,svg,png}`；同步修复 `apps/desktop/`、`services/*/`、`packages/contracts/`、`infra/` 和 `examples/*/` 的 README。
3. **回刷本套重构计划文档**：在 `LAY-01～03` 完成后，将 `docs/implementation/backend-refactor/` 后续章节里的所有旧 `packages/contracts/p1/*` 和 `scripts/p*` 路径更新为新目录路径。

**怎么验证**

- 运行全仓 Markdown UTF-8、相对路径与标题锚点扫描，确认 0 断链、0 坏锚点。
- 运行 `.github/workflows/check.yml` 全部检查项通过，下一项进入阶段 4 [REL-01](04-release.md)。
