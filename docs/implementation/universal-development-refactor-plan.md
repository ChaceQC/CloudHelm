# CloudHelm 通用开发改造执行计划

目标：把 CloudHelm 从“只跑得通三个内置演示项目”改造成真正能开发、构建、验收、预览、发布、部署和运维**任意通用项目**（Go/Rust/Java/Python/Node、单前端、前后端分离、多微服务、Redis/MySQL/PostgreSQL、后台 Worker）的平台，并彻底删掉所有兼容旧方案的包袱代码。

## 改造铁律：零旧版兼容

开发阶段各组件同版配对、从空库安装，**全程不保留任何向后兼容代码**：

- 不保留旧版 API 路由、旧字段别名、旧枚举值、旧 `cloudhelm.project.json` v1 转换层、旧数据库列或旧 SQLite 账本升级逻辑。
- 不给旧的 `reference-notes` / `static-site` / `node-pair` 演示脚本留特判分支或兼容断言；旧演示脚本该改写就按新通用协议改写，用不上的直接删。
- 每改一处数据结构，直接替换成单一终态模型，禁止同时支持新旧两种写法（如同时支持 `service` 和 `services`、同时支持 `${VAR}` 和 `__CH_*__`）。

---

## 总体推进顺序与跨端同步规则

六个阶段严格按依赖顺序推进，前一步没验通不进下一步：

| 阶段 | 主题 | 核心产出 |
|---|---|---|
| Phase 0 | 止血 + 清债 | 修掉 7 个现成必炸 Bug，删掉所有旧方案兼容代码与演示硬编码兜底 |
| Phase 1 | 底座一：通用接入、开发环境与构建 | 通用 Git 接入、任意语言开发容器与沙箱、通用 Dockerfile/Compose 构建与依赖管理 |
| Phase 2 | 底座二：通用验收、预览与合并队列 | 项目自定义验收命令、合并队列解耦、预览环境参数/密钥注入与现代 Web 反代 |
| Phase 3 | 底座三：通用发布校验与远端部署 | 按声明槽位做发布校验、放开第三方镜像/多数据库/外网、修通密钥挂载与通用应用代理 |
| Phase 4 | 底座四：通用运维、告警与应急 | 自定义探针、可配置告警渠道、通用重启/修复/实时日志、在线备份恢复、常规回滚、生产应急 |
| Phase 5 | 端到端通用性验收 | 4 类非演示真实项目从接入到运维全链路跑通 |

**每一步改完必须做的固定同步动作**（后文简称“常规同步”）：

1. 改了数据库结构：同步修改 `database/migrations/hub_baseline.sql` 和对应 `modules/*/tables.py`、`database/models.py`，在 WSL 跑 `uv run --frozen python -B -m scripts.p1.check_database`。
2. 改了接口或契约：重新生成 `packages/contracts/p1/{hub,remote,runner}-openapi.json`，在 WSL 跑 `uv run --frozen python -B -m scripts.p1.check_public_contracts`。
3. 改了 Hub 的 Agent 或 GitHub Actions 接口：在 Windows 跑 `node apps/desktop/scripts/generate-agent-contract.mjs` 更新 `apps/desktop/src/agent-contract.generated.ts`，再跑 `--check`。
4. 改了前端：在 Windows 进 `apps/desktop` 跑 `npm.cmd run build`。
5. 每完成一个小步就做一次小提交并更新 `PROJECT_PROGRESS.md`，不攒大改动。

---

## Phase 0：修必炸 Bug + 清理旧方案垃圾代码

先把地基里的雷排干净，再动大骨架。

### Step 0.1 修复 7 个现成必炸 Bug

1. **本地发布前验收缺参数 `TypeError`**
   - 文件：`services/remote-agent/release_validation.py:109`
   - 改法：`_LocalBackend._artifacts(self, deployment, step, *, grant_id=None)` 补上 `grant_id=None`，和父类 `services/remote-agent/backend.py:397` 签名对齐。
2. **Git 导入重试导致项目查询崩溃**
   - 文件：`modules/workspaces/operations.py:216-218`、`modules/agent_runtime/work_item_capabilities.py:60-62`
   - 改法：查 `project_source_imports` 时加上 `project_source_imports.c.failure_code.is_(None)`，只取成功的导入记录（与 `modules/projects/source_commands.py:151-154` 对齐）。
3. **全平台写满 256 次文件永久锁死**
   - 文件：`modules/workspaces/file_journal.py:19,93-98`、`modules/workspaces/file_operations.py:31-33,68-71`
   - 改法：把 `file-operations` 日志目录从全局 `storage_root` 迁到各自工作区目录下（按 `workspace_storage_id/file-operations` 隔离）；对已经落盘生成 `receipt.json` 且早于当前 `workspace_revision` 的旧记录增加归档/清理（或按工作区单次清理旧已确认记录，保留最近 64 条用于幂等复查，不再硬炸 `workspace_journal_limit_exceeded`）。
4. **超过 3 个服务心跳上报崩溃**
   - 文件：`packages/contracts/p1/remote_delivery.py:115`
   - 改法：`RemoteObservationRequest.evidence` 的 `max_length` 从 `3` 改为 `16`（与 `ComposeReleaseSpec.services` 和 `EnvironmentState.services` 上限一致）。
5. **配置/密钥文件挂载与重启/应急恢复冲突**
   - 文件：`services/remote-agent/recovery.py:73-78`
   - 改法：去掉 `or actual["Mounts"]` 的一刀切拦截；改为把容器实际的 `Mounts`、`Cmd`、`Entrypoint`、`User`、内存/CPU/PID 限额与当前部署计划 `plan.normalized_spec.services[service]` 的预期值逐项比对（而不是和镜像默认值或空挂载比）。
6. **Agent 在联网/部署分析/故障工具中断后卡死**
   - 文件：`modules/agent_runtime/operations.py:330-338`
   - 改法：把 `web.search`、`web.fetch`、`deployment.*`、`incident.*` 加入 `_INTERRUPTED_READ_OR_CHECK_ACTIONS`，保证 Run 在这些只读工具中途超时或被取消后，续跑时能正常合成中断结果，不会触发 `deferred_results_required`。
7. **`Resources.__init__` 漏接配置参数导致启动崩溃**
   - 文件：`services/remote-agent/resources.py:15-16`、`services/remote-agent/__main__.py:58`、`services/remote-agent/closeout.py:117-120`
   - 改法：不要在 `Resources.__init__` 里吞掉未使用的 `closeout_*` 参数；在 `__main__.py:58` 构造 `Resources` 时只显式传入它真正需要的 4 个字段（`mount_root`、`cgroup_path`、`cgroup_parent`、`daemon_pid_file`），彻底移除 `closeout_docker_root=None, closeout_daemon_unit=None`。

- **验证**：跑 `check_public_contracts`、`check_workspace_git`、`check_secrets_stage_c`、`check_web_tools_stage_b`，再补一组单测覆盖上述 7 个场景（重试导入、写 300 次文件、4 服务心跳构造、带挂载容器重启检查、联网工具中断续跑、带 `closeout_unrelated_docker_socket` 启动 `Resources`）。

### Step 0.2 清理数据库、契约与 Remote Agent 里的旧版死代码

1. **删除废弃 `key_file` 模式**
   - 文件：`database/migrations/hub_baseline.sql:550,561-562`、`modules/agent_runtime/model_config_tables.py:51,68-73`、`modules/agent_runtime/model_config_application.py:311,471`
   - 改法：删掉 `model_config_revisions.key_file_path` 列和 CHECK 约束里的 `auth_mode = 'key_file'` 分支，只保留 `secret_store` 与 `none`。
2. **清理 Remote Agent SQLite 账本 v0→v1 现建现升代码**
   - 文件：`services/remote-agent/ledger.py:53-85`、`services/remote-agent/closeout_ledger.py:6-15,63-103`、`services/remote-agent/closeout.py:91-92`、`services/remote-agent/backend.py:315-318`
   - 改法：`Ledger.__init__(initialize=True)` 直接建终态表结构和索引；彻底删除 `closeout_ledger.upgrade()` 和所有 `user_version` 历史版本兼容分支。
3. **清理零调用与不可能触发的死代码**
   - 删除 `packages/contracts/p0/task_control_contracts.py:272-279` 的 `legacy_completion_report_missing` 分支。
   - 删除 `services/remote-agent/backend.py:247` 的旧 `"maintenance"` 文件锁检查（已全面使用 SQLite `emergency_sessions`）。
   - 删除 `services/remote-agent/__main__.py:26,31-32` 无任何实现的 `--check-executor-generation`。
   - 统一 `services/remote-agent/release_validation.py:72-73` 的 `_WorkArea.step()` 返回结构和真实 `Ledger.step()` 一致，删掉 `services/remote-agent/backend.py:427-428` 里的 `isinstance(intent, str)` 补丁。
   - 删除 `services/dev-runner/workspace_development_lifecycle.py:1054-1105`、`workspace_development_runtime.py:1139-1180` 里零调用的 `probe_devmarker` / `probe_notes`，以及 `workspace_development_recipe.py:119,138,148-153` 的 `/devmarker` 探测。
   - 删除 `services/dev-runner/workspace_development_inputs.py:27,159-160` 的测试后门 `LOCK_COMMENT_VARIANT`。
   - 删除 `services/dev-runner/engineering_build_attempt.py:58-59` 与 `services/hub-worker/build_recovery.py:57-64` 为旧版缺少 `"record"` 字段的 `intent.json` 保留的恢复兼容分支。
   - 删除 `modules/delivery/compose.py:948-949` 零引用的 `parse_compose_source` / `compile_deployment_plan` 别名。
   - 删除 `services/hub-api/routes_engineering.py:258` 多余的 `POSTGRES_PASSWORD` 单独替换。
   - 删除 `packages/contracts/p2/previews.py:111` 的 `hmr` 上游残留判断，清理 `modules/workspaces/preview_environments.py:336-342,406` 的旧字段 `target.get("ipv4", target.get("host"))` 兼容与写死 `"p2-preview-r1"`。
   - 删除 `services/remote-agent/loopback.py:21` 内部零引用的演练私有常量 `_LOOPBACK = ("127.0.0.1", 58080)`（演练脚本自行定义端口常量，不再跨包读私有符号）。
4. **清理 Compose 双占位符语法与顶层密钥兜底**
   - 文件：`modules/delivery/compose.py:61-63,462-484`
   - 改法：只保留标准的 `${VAR}` 引用解析，去掉转换成 `__CH_PARAMETER:VAR__` / `__CH_SECRET_REF:VAR__` 再二次校验的绕路代码；同步清理 `modules/agent_runtime/deployment.py:42` 等处对旧占位符的特判。
   - 文件：`packages/contracts/p1/deployment_prepare.py:73`、`packages/contracts/p1/inbox.py:70`、`apps/desktop/src/components/MissingConfigForm.tsx:208-209,241-249`
   - 改法：删除顶层不分 `env/file` 的 `available_secret_refs`，统一只使用 `MissingSecretSlot.available_secret_refs` 或按 `slot.kind` 过滤后的 `/secrets` 列表，消除 `file` 密钥混入 `env` 槽位的隐患。
5. **清理前端旧字段 fallback 与双份数据源**
   - 文件：`apps/desktop/src/components/ObjectDetailViews.tsx:65-70`、`CreatePlanModal.tsx:26-34,145-166`、`DeployHubPanel.tsx:69,120-122`
   - 改法：删掉 `art.name`、`art.size_bytes` 兜底，直接读现行契约字段 `art.role` / `art.archive_bytes`；Release 列表统一走单一数据源接口，删掉按数组长度切 `snapshotReleases` 的逻辑。

- **验证**：跑常规同步（`check_database`、`check_decisions`、`check_public_contracts`、`npm.cmd run build`）。

### Step 0.3 把早期便签/演示硬编码兜底从主干剥离

这一步先砍掉“静默兜底”和“双轨”，把通用工具和演示夹具解耦：

1. **禁止缺失 `cloudhelm.project.json` 时静默套用便签描述符**
   - 文件：`packages/contracts/p1/project_descriptor.py:196-252`、`packages/contracts/p1/reference_build_scope.py`、`packages/contracts/p2/workspace_builds.py:8,21-23`、`modules/agent_runtime/compose_tools.py:48-51`、`services/dev-runner/workspace_sandbox.py:107-116`、`modules/agent_runtime/work_item_capabilities.py:235`、`services/dev-runner/engineering_definition.py:31-110`
   - 改法：删除 `REFERENCE_NOTES_DESCRIPTOR`、`_BUILTIN_NOTES_COMPOSE`、`reference_build_scope.py` 以及 `workspace_builds.py` 里塞进 `json_schema_extra` 的 `REFERENCE_BUILD_MUTABLE_PATHS`。项目未提供 `cloudhelm.project.json` 时，按约定自动探测基础结构（见 Phase 1）或明确提示缺少项目配置，绝不静默伪装成便签项目。
2. **彻底删除早期 `reference-r1` 专用导入/建任务双轨，并抽离通用 Git 底层**
   - 文件：`modules/workspaces/git_objects.py`、`modules/workspaces/reference_seed.py`、`modules/workspaces/source_import.py`、`modules/workspaces/git_url_import.py`、`modules/workspaces/candidate_git.py`、`modules/projects/reference_assets.py`、`modules/collaboration/reference_inputs.py`、`modules/collaboration/project_inputs.py`、`modules/projects/source_commands.py`、`services/hub-api/routes_engineering.py`、`packages/contracts/p1/source_requests.py:14-16`、`packages/contracts/p1/reference_requests.py`、`database/migrations/hub_baseline.sql:673-686`、`apps/desktop/src/components/SourceImportSelector.tsx`
   - 改法：
     - 把 `_write_object`、`_write_tree`、`initialize_bare` 等通用 Git 底层操作抽到 `modules/workspaces/git_store.py`，然后**直接删除** `reference_seed.py`、`source_import.py`、`reference_assets.py`、`reference_inputs.py`、`reference_requests.py`；
     - `project_source_imports` 表删除 `CASE WHEN spec_json ->> 'kind' ... ELSE ...` 旧格式兼容分支，只认统一的新结构；
     - 删除 `/source-imports`、`/reference-tasks` 旧路由以及 `ImportReferenceSourceRequest`、`CreateReferenceTaskRequest`、`ReferenceTaskResult` 和 `project_inputs.py:76` 的 `reference-acceptance-r1` 特判，只保留单一的源码导入入口和任务创建入口；前端 `SourceImportSelector.tsx` 删除 `"reference"` 选项，只保留通用 Git 导入；
     - `packages/contracts/p1/task_facts.py:77-83` 去掉 `writable_paths` 用 `None`/`()`/`非空` 猜任务类型的三态设计，改成显式的 `task_mode: Literal["read_only", "develop"]` + `writable_globs`。
3. **移除旧 `workspace.check` 工具和旧“绕过合并队列的直出候选”双轨**
   - 直接删掉 `packages/contracts/p2/workspace_checks.py`、`modules/agent_runtime/workspace_checks.py`、`services/dev-runner/workspace_checks.py`，开发者工具协议只保留通用沙箱工具（Phase 1 升级）。
   - 清理 `candidates.py`、`candidate_read.py`、`validity.py`、`rework_sources.py`、`rework_resolution.py`、`engineering_build.py`、`engineering_remote_build.py` 里 `startswith("integration-candidate-")` 的旧直出候选兼容路径，统一走单一候选模型。
4. **彻底删除演示文案/特判、旧别名与演练前缀**
   - 直接删除 `modules/integration/notes_acceptance.py`、`modules/integration/reference_report_words.py`、`apps/desktop/src/lib/noteRequirements.ts`；清除 `modules/projects/deployment_inventory.py:119` 豁免、`modules/collaboration/writable_paths.py:25` 硬编码演示脚本黑名单、`packages/contracts/p1/migration_chain.py:12-47,81-85` 的 `REFERENCE_CHAIN`/`REFERENCE_MIGRATION_FILES`/`read_notes_title_revision` 和 `packages/contracts/p1/development_environment.py:29-41` 写死 0001/0002/0003 SHA-256 的 `candidate_migration_revision`。
   - 清理 `services/dev-runner/engineering_registry.py:32-50` 的 `r1` 旧注册和三个便签字面量字段、`services/dev-runner/resource_development.py:36-80` 扫宿主机旧 docker daemon 与无标签三元组兼容、`services/dev-runner/candidate_preview_docker.py:246-247` 给改名后端强塞 `"backend"` 网络别名的兼容补丁。
   - 统一 `services/remote-agent/containers.py:253-262,330-335`：所有服务统一按不可变镜像摘要引用（不再有库传 `local_tags`、无库传 `expected_loaded_image_ids`），并统一只打 `cloudhelm.service` 标签，移除旧 `cloudhelm.site` 分支。
   - 清理 `modules/delivery/target_facts.py:121-122`、`modules/delivery/remote_application.py:273-274` 里的 `installation_id.startswith("p4-drill-")` 演练前缀判断（统一替换为显式节点策略字段）。
   - 清理 `apps/desktop/src/lib/incidents.ts:8`（写死 `backend/frontend/postgres` 服务名映射）与 `apps/desktop/src/lib/status.ts:271,694-701`（旧示例错误码 `repair_renamed_notes_unsupported` 等）。
   - 同步清理 `.github/workflows/check.yml` 和 `scripts/` 中绑定旧 `reference-r1` 写死逻辑的过时脚本；示例项目如需保留在 `examples/`，直接按新通用协议改写其配置文件，不为旧演示留任何特判逻辑。

- **验证**：跑常规同步，确保更新后的 CI `check.yml` 全部绿灯。

---

## Phase 1：底座一 — 通用项目接入、开发环境与通用构建

让任何语言、任何目录结构的项目都能接入、让 Agent 读/改/测、并且真正构建出镜像。

### Step 1.1 重写 `cloudhelm.project.json` 为通用项目描述符（直接替换旧格式，不留 v1 兼容）

- **目标**：去掉语言、测试框架、数据库角色和服务名白名单限制，解析器只认新格式。
- **改动文件**：
  - `packages/contracts/p1/project_descriptor.py`
  - `modules/projects/deployment_inventory.py`
  - `apps/desktop/src/types.ts`
- **具体改法**：
  1. `services` 定义改为任意合法服务名（不再限定 `backend`/`frontend`/`postgres`，数据库与中间件就是普通服务，不再设特殊的 `database_role`），每个服务可声明：
     - `build`（`context`、`dockerfile`、`target`、`args`）或 `image`（允许任意第三方镜像，如 `redis:7-alpine`、`mysql:8.4`、`postgres:17-alpine`）；
     - `ports`（支持 0 个、1 个或多个端口，不再写死 1 个）；
     - `healthcheck`（HTTP 路径 + 期望状态码范围，或 TCP 端口，或自定义 exec 命令，或 `none` 适用于 Worker）；
     - `depends_on`、`volumes`、`environment`、`secrets`、`config_files`。
  2. `dev_environment` 改为通用声明（可选）：
     - `image` 或 `dockerfile`（开发容器基础镜像，不限 Python/Node，可用 `golang:1.23`、`rust:1.83`、`eclipse-temurin:21`、`node:22`、`python:3.12` 或项目自定义 devcontainer Dockerfile）；
     - `setup_commands`（依赖安装命令列表，如 `["uv", "sync"]`、`["pnpm", "install"]`、`["go", "mod", "download"]`）；
     - `start_services`（可选 compose profile 或服务启动命令列表）；
     - `test_commands`、`lint_commands`、`build_commands`（由项目自由定义命令数组和工作目录，取消 `ALLOWED_TEST_RUNNERS` / `ALLOWED_LINT_RUNNERS` / `ecosystem` 枚举锁死）；
     - `http_probe_services` 的 `host` 改为任意合法主机名/服务名，不再限制 `Literal["127.0.0.1", "localhost", "backend", "frontend"]`。
  3. `acceptance` 改为通用声明（供 Phase 2 使用）：支持 `none`（跳过独立验收，仅走单测/审查/人测）或 `commands`（项目内脚本/命令列表）或 `http_checks`（通用 HTTP 断言列表）。
  4. **彻底移除旧的 `database.mode`（`none` / `postgres_alembic` / `postgres_no_change`）**：
     - 数据库容器直接按普通 `services`（`image` + `volumes`）管理，不再区分 PG/MySQL/Redis 特例；
     - 独立出通用的可选 `migrations` 字段（`None` 表示无需迁移；配置时只需声明 `{service, command, version_command?}`，不管是 Alembic、Prisma、Goose、Flyway 还是自定义脚本，全部走同一套执行逻辑）。
  5. 当仓库没有 `cloudhelm.project.json` 时，提供只读自动探测函数（根据 `compose.yaml`、`Dockerfile`、`pyproject.toml`、`package.json`、`go.mod`、`Cargo.toml`、`pom.xml` 生成草稿建议，让用户或 AI 部署分析确认后写入仓库，不静默猜便签）。

### Step 1.2 通用源码接入、工作区与可写范围重构

- **目标**：支持私有仓库、SSH、本地压缩包/空仓库初始化、正常 Git 对象和灵活的文件编辑权限。
- **改动文件**：
  - `packages/contracts/p1/source_requests.py`、`packages/contracts/p1/workspace_git.py`
  - `modules/workspaces/git_url_import.py`、`modules/workspaces/git_objects.py`、`modules/workspaces/operations.py`
  - `modules/collaboration/writable_paths.py`、`modules/agent_runtime/workspace_edits.py`
  - `modules/projects/source_commands.py`、`apps/desktop/src/components/SourceImportSelector.tsx`
- **具体改法**：
  1. **支持多种源码接入与多次更新**：
     - Git 导入支持 HTTPS（可绑定存储在 `secret_box` 中的 PAT/Basic 凭据，绝不入库明文）和 SSH（绑定部署私钥引用）；允许选择任意目标分支（不再写死映射 `refs/heads/main`）；允许项目拉取更新（fetch 新提交）或从空白仓库模板起步。
     - 允许项目带 `source_prefix`（monorepo 子目录）贯穿开发、构建、验收和合并队列。
  2. **放宽 `git_objects.py` 过度拦截**：
     - 放行常见的 `.gitattributes` 属性（`binary`、`eol=*`、`text=auto`、`linguist-*`、`export-ignore`、`diff=*`）；
     - 对仓库内指向仓库内部相对路径的安全符号链接放行（仅拦截逃逸仓库根路径的绝对/越界软链）；对 submodule 记录 commit 指针而非直接整仓拒收。
     - 将 `MAX_FILES` 与 `MAX_SOURCE_BYTES` 提升至项目可配（默认如 20000 文件 / 256 MiB）。
  3. **可写范围改为 Glob 模式（默认全仓可写，按需收窄）**：
     - 把 `writable_paths`（64 条精确路径）升级为 `writable_globs`（支持 `**/*`、`src/**`、`backend/**` 等 `fnmatch`/`pathspec` 规则）+ `protected_globs`（默认保护 `.git/**`、密钥文件等）；
     - 去掉 `writable_paths.py:24` 对路径段等于 `"acceptance"` 的硬编码封禁，改为仅在配置了平台只读验收目录时保护具体声明的验收路径。

### Step 1.3 通用 Agent 运行时、协调员、代码索引与多模型协议

- **目标**：让 Agent 能真正看懂、拆解并开发任何语言的项目。
- **改动文件**：
  - `modules/agent_runtime/coordinator.py`、`packages/contracts/p2/tool_protocol.py`
  - `modules/agent_runtime/repo_map.py`、`modules/agent_runtime/source_context.py`、`modules/agent_runtime/code_editing.py`、`modules/agent_runtime/context.py`、`modules/agent_runtime/deployment.py`
  - `modules/workspaces/handoff_editor.py`
  - `packages/contracts/p2/model_configs.py`、`modules/agent_runtime/model_config_probe.py`、`database/migrations/hub_baseline.sql`
  - `apps/desktop/src/components/WorkPlanPanel.tsx`、`apps/desktop/src/components/DeploymentAnalysisPanel.tsx`
- **具体改法**：
  1. **给协调员配齐只读代码工具**：在 `NAMED_COORDINATOR_TOOLS` 中加入 `code.list_files`、`code.read_file`、`code.search`、`code.repo_map`，删掉 `coordinator.py:79-89` 只读便签 4 个文件的硬编码。
  2. **清理系统提示词里的便签/双服务硬编码**：重写 `modules/agent_runtime/context.py:75-77,286`，改为根据当前项目的 `cloudhelm.project.json` 动态拼装架构与可用工具说明。
  3. **扩展代码索引与部署分析文件识别**：`repo_map.py` 增加 Go（`func`/`type`）、Rust（`fn`/`struct`/`enum`/`trait`/`impl`）、Java/Kotlin（`class`/`interface`/`record`）、C/C# 基础符号提取；`deployment.py` 不再只把 `.mjs`/`.js` 当脚本文件。
  4. **修正敏感路径与敏感词误杀**：
     - `secret_context_path` 改为基于真实密钥文件模式（`.env`、`.env.*` 但排除 `.env.example`、`*.pem`、`*.key`、`*secret*.json`、`credentials.json`），不要因为文件名含 `token` 就封杀 `design-tokens.json`、`token-schema.yaml`。
     - `code_editing.py` 和 `handoff_editor.py` 改为仅拦截真实高熵密钥格式（如 `sk-...`、`ghp_...`、`AKIA...`、PEM 私钥头），不再把测试文件里的 `password = "test123"` 当真密钥禁止编辑。
  5. **补齐多 Agent 手动分工与分析模型选择 UI**：
     - `WorkPlanPanel.tsx` 去掉写死的 `["frontend", "backend"]` 和便签示例按钮，支持自由增删重命名工作项（2~8 个）并填 glob 可写范围。
     - `DeploymentAnalysisPanel.tsx` 接入模型选择器（传实际 `model_config_id` / `model_name`，不再写死 `null`）和环境选择下拉框（不再让用户手填 `binding_id`）。
  6. **模型协议扩展**：在 `model_configs.py`、数据库 CHECK 约束和运行时适配层补充原生 `anthropic_messages` 协议支持（除 `openai_responses` / `openai_chat_completions` 外）。

### Step 1.4 通用开发环境与通用沙箱执行器

- **目标**：任何语言项目都能起自己的开发容器，在对应服务的容器里跑测试、Lint、构建和命令。
- **改动文件**：
  - `database/migrations/hub_baseline.sql`、`modules/workspaces/development_tables.py`
  - `packages/contracts/p1/development_environment.py`、`packages/contracts/p2/workspace_environment.py`、`packages/contracts/p2/workspace_sandbox.py`
  - `modules/workspaces/development_commands.py`、`development_queries.py`、`development_receipts.py`
  - `services/dev-runner/workspace_development_*.py`、`services/dev-runner/workspace_sandbox.py`
  - `services/hub-api/routes_development.py`、`apps/desktop/src/components/WorkspaceControlDrawer.tsx`
- **具体改法**：
  1. **解除数据库与契约对 `notes-backend-dev-r1` 的锁死**：
     - 删除 `ck_workspace_development_environments_profile_revision` 对 `'notes-backend-dev-r1'` 的硬编码限制，改为通用 `profile_kind`（如 `compose-dev-r1` / `container-dev-r1`）；
     - 去掉 `ck_workspace_development_environments_state_facts` 里强制 `/health`、`/ready`、`observed_migration_revision` 必须存在的约束（无库项目或无 HTTP 接口项目允许为空）；
     - `WorkspaceEnvironmentLogs.service` 改为任意已声明的服务名，不再限 `backend|postgres`。
  2. **按项目配置启动开发容器**：
     - 根据 `cloudhelm.project.json` 的 `dev_environment`（或 `compose.yaml`）起容器：支持指定任意开发镜像或构建项目 dev Dockerfile，挂载工作区代码和按依赖锁哈希命名的可写依赖缓存卷（如 `/cache/uv`、`/cache/npm`、`/cache/gomod`、`/cache/cargo`），按需启动依赖中间件（PG/MySQL/Redis 等），不写死 `uvicorn`、`reference_notes` 或 `notes` 表。
  3. **沙箱命令按目标容器执行，解除 Python 窄白名单**：
     - `workspace_sandbox.py` 允许每个 test/lint/command 指定 `service`（在哪个容器里跑，比如前端在 `frontend`/`node` 容器里跑，后端在 `backend`/`go` 容器里跑，不再全塞进没装 Node 的 Python 容器）；
     - 放开命令白名单为项目配置允许的可执行程序集（默认包含 `python`/`pytest`/`ruff`/`mypy`/`uv`/`node`/`npm`/`npx`/`pnpm`/`yarn`/`bun`/`go`/`cargo`/`rustc`/`mvn`/`gradle`/`make`/`dotnet`/`sh`（仅限跑项目内脚本）），依赖容器隔离（非 root、资源限额、网络策略、超时、只读/工作区挂载）保障安全，而不是靠写死 5 个命令名。
     - 删掉 `resolve_lint_argv` 中对 `python_syntax` 硬编码扫描 `/workspace/backend/{app,migrations}` 的逻辑，严格使用配置中的 `working_dir` 和 `paths`。
  4. **补齐开发环境列表接口和前端恢复状态**：
     - 在 `routes_development.py` 新增 `GET /api/projects/{project_id}/tasks/{task_id}/development-environments`；
     - 改造 `WorkspaceControlDrawer.tsx`，打开抽屉自动拉取当前工作区已有开发环境列表并自动回填 `envId` 和操作记录，不再让用户手敲 `dev-env-...`。

### Step 1.5 通用容器构建引擎（替代 3 个写死模板）

- **目标**：支持任意项目用自己的 Dockerfile + Compose 构建任意数量服务镜像，支持正常依赖下载与缓存，支持 `linux/amd64` 和 `linux/arm64`。
- **改动文件**：
  - `services/dev-runner/engineering_definition.py`、`runner_build.py`、`buildkit_container.py`、`engineering_build_observation.py`
  - 退役并移除：`backend_build_inputs.py`、`backend_build_runtime.py`、`backend_build_service.py`、`frontend_build_inputs.py`、`frontend_build_runtime.py`、`frontend_images.py`、`site_build_inputs.py`、`node_build_inputs.py`、`python_dependencies.py`、`npm_downloads.py`、`engineering_seeds.py`、`engineering_seed_maintenance.py`、`offline_images.py`、`artifact_environment_images.py`（彻底清除其中直接引用 `examples/standalone-project` 的常量和写死 Postgres manifest 大小 `3628` 的硬编码）
  - `packages/contracts/p1/build_requests.py`、`build_records.py`、`packages/contracts/p2/workspace_builds.py`、`apps/desktop/src/types.ts:869`
  - `modules/artifacts/oci_archive.py`、`modules/delivery/target_build.py`
  - `services/hub-worker/engineering_build.py`、`engineering_remote_build.py`、`runtime.py`
- **具体改法**：
  1. **单一通用构建流程**：
     - `engineering_definition.py` 不再按 3 个模板分流，统一读取 `compose.yaml` + `cloudhelm.project.json`，为每个带 `build:` 的服务生成一个构建任务项（支持 1～16 个服务，`engineering_build_observation.py` 删掉 `SITE_BUILD_METHOD` 死代码、`if definition.delivery:` 双轨和 `web, api = output_roles` 双元组解包，按服务列表动态生成 `build_steps`）。
     - 直接使用用户仓库里声明的 `build.context`、`build.dockerfile`、`build.target`、`build.args`，**不再替换 Dockerfile，不再校验 `pyproject.toml`/`package.json`/`nginx.conf` 固定哈希，不再禁止 `dependencies` 和 `.dockerignore`**。
  2. **支持联网拉取基础镜像与依赖缓存（可选离线模式）**：
     - `buildkit_container.py` 支持策略控制的构建网络模式：`online_cached`（默认，启用 BuildKit cache mount 与平台本地镜像代理/Registry Mirror，允许拉取任意基础镜像与项目依赖）和 `strict_offline`（仅当项目显式开启离线策略时 `--network=none`）。
     - 不再锁死 `WorkingDir == "/app"`、`Cmd == ["uvicorn", ...]` 或 Nginx 入口，也不再写死 4 个基础镜像 digest。
  3. **多架构与通用日志**：
     - 放开 `platform` 为 `Literal["linux/amd64", "linux/arm64"]`（默认匹配目标节点架构），`oci_archive.py` 校验平台与请求匹配即可，不再拒收 `arm64`。
     - `packages/contracts/p2/workspace_builds.py` 的 `log_role` 改为任意服务名，不再限 `Literal["backend", "frontend"]`；`engineering_build.py` 按真实服务名读写日志，不再按下标折算。
  4. **移除单项目环境变量锁与单并发阻塞**：
     - `modules/delivery/target_build.py` 改为从数据库项目/目标绑定读取构建目标节点，去掉全局单一环境变量 `CLOUDHELM_BUILD_TARGET_PROJECT_ID` / `CLOUDHELM_BUILD_TARGET_INSTALLATION_ID`；统一本地与远端 Runner 执行接口，消除两套并存的拼环境变量开关。
     - `services/hub-worker/runtime.py` 将工程/构建/预览并发度改为可配置（默认 ≥ 2，受物理资源预留配额控制而非硬编码 1）；`buildkit_container.py:290-292` 和 `engineering_resources.py:223-226` 改为按资源组/命名空间隔离，允许多个不冲突项目并行构建，不再要求先销毁开发环境才能构建（`product_checks.py:64-67` 改为只要资源够即可并行，或仅在同工作区资源超限时提示）。

- **Phase 1 验收**：拿一个全新的第三方开源风格项目（例如 Go API + React/Vite 前端 + Redis + PostgreSQL，自定义目录名 `server/` 和 `web/`，带第三方依赖和自定义 Dockerfile），走通：导入仓库 → AI 分析生成配置 → 建任务 → 启动开发容器 → 跑单测与 Lint → Agent 改代码 → 构建全部服务 OCI 镜像成功。

---

## Phase 2：底座二 — 通用验收、预览环境与合并队列

让通用项目能过验收、能真实预览交互（含登录/WebSocket/上传）、能正常合入目标分支。

### Step 2.1 通用正式验收、通用报告模型与返工归因

- **目标**：去掉 5 个固定演示验收包和硬编码中文检查词，允许项目自带验收脚本或自定义验收命令。
- **改动文件**：
  - `packages/contracts/p2/verification.py`、`packages/contracts/p2/deployment_analysis.py`、`packages/contracts/p2/work_plan.py`
  - `modules/integration/verification.py`、`final_verification.py`、`verification_readable.py`、`rework_sources.py`、`autopilot_rework.py`
  - `modules/collaboration/project_inputs.py`、`revision_inputs.py`、`requirement_change.py`
  - `services/dev-runner/candidate_verification.py`
  - `apps/desktop/src/components/DeploymentFields.tsx`、`CreateTaskModal.tsx`、`DeploymentReview.tsx`、`RequirementRevision.tsx`、`AgentSpecialistAndRework.tsx:22-30`、`apps/desktop/src/types.ts:181`
- **具体改法**：
  1. **通用验收配置与契约**：
     - 去掉 `ProjectDevelopment.acceptance` 的 5 值枚举；任务创建和部署采纳改为读取 `cloudhelm.project.json` 中的 `acceptance` 配置（`mode: "none" | "commands" | "http_checks"`）。
     - `packages/contracts/p2/verification.py` 的 `Phase` 改为自由阶段标识（字符串，如 `build`/`migrate`/`http`/`e2e`/`custom`），去掉 `FailureDetail` 只允许 `site.*|web.home|api.status` 的正则和 4 阶段上限。
  2. **通用验收执行器**：
     - 启动候选容器栈后，按项目 `acceptance.commands`（在沙箱/测试容器中执行，如 `pytest tests/e2e`、`npx playwright test`、`go test ./...`）和 `acceptance.http_checks`（自定义 URL、Method、Header、期望状态码、响应体包含/JSON 路径断言）执行，收集标准化的 `check_id`、`status`、`summary`、`stdout_tail`/`stderr_tail` 生成通用验收报告。
     - 浏览器验收支持 Chromium/Playwright（Linux 容器原生可用），不再写死 Windows `msedge`。
     - 去掉 `candidate_verification.py` 里只转发 `/status` 到 `api` 的玩具代理和硬编码 `reference_existing` / `P09.C` 迁移检查。
  3. **通用返工与通用需求变更**：
     - `rework_sources.py` 去掉 `_search_failure` 硬编码 `P3-search.` 和写死 `backend/app/routes.py` 的逻辑，改为直接把失败的 `check_id`、失败摘要、日志片段和变更文件列表交给 Agent/协调员定位责任工作项。
     - `RequirementRevision` 去掉 7 个便签 profile 枚举，改为自由文本需求变更说明 + 可选受影响文件/工作项列表，前端 `RequirementRevision.tsx` 对所有任务开放。

### Step 2.2 合并队列解耦与多分支/Monorepo 支持

- **目标**：不卡死在固定验收，支持常规 Git 工作流。
- **改动文件**：
  - `modules/integration/merge_queue.py`、`merge_validity.py`、`merge_options.py`、`merge_records.py`、`merge_builds.py`、`merge_execution.py`、`git_merge.py`、`validity.py`
- **具体改法**：
  1. **解耦固定验收强绑定**：当项目验收模式为 `none` 时，合并队列仅要求构建成功（以及策略要求的审查/人测通过）即可合入，不强制伪造演示验收报告。
  2. **按 `(project_id, source_id, target_branch)` 分队列**：
     - 支持一个项目多分支各自排队（不再全局单分支串行）；
     - 支持 `source_prefix` 非空的 monorepo 项目；
     - 允许常规多提交历史与合法的合并提交（放宽 `len(candidate_parents) == 1` 限制），使用真实操作人/平台规范时间戳写入 commit metadata（不再写 `0 +0000` 1970 年）。
  3. **放宽可写范围冲突误判与列表分页**：
     - `merge_execution.py` 改为按 Step 1.2 的 `writable_globs` 校验，不把合法新增文件判为 `conflict`；
     - `merge_queue.py:228-232` 和 `validity.py:152-156` 改为分页查询/分批失效处理，去掉超过 128 条直接抛错瘫痪的硬上限。
  4. **放宽 GitHub Actions 集成约定**：`modules/integration/github_actions.py` 支持可配置 API Base URL（适配 GitHub Enterprise / 自建代理）和可选自定义 workflow inputs 映射，不再强制 `refs/tags/cloudhelm-{commit}` 和固定 `display_title`。

### Step 2.3 预览环境容器运行时与反向代理重构

- **目标**：预览能真正把任意 Web/API 项目跑起来并正常交互（含登录鉴权、WebSocket、大文件上传、SPA 路由、环境变量与密钥注入）。
- **改动文件**：
  - `services/dev-runner/candidate_preview.py`、`candidate_preview_docker.py`、`preview_development.py`、`preview_network.py`
  - `modules/workspaces/preview_environments.py`、`preview_profiles.py`、`preview_access.py`
  - `services/hub-api/preview_proxy.py`、`preview_headers.py`、`preview_server.py`、`routes_previews.py`
  - `services/hub-worker/engineering_previews.py`
  - `packages/contracts/p0/preview_contracts.py`、`packages/contracts/p2/previews.py`、`packages/contracts/p2/preview_environments.py`
- **具体改法**：
  1. **容器启动通用化**：
     - 拆解 `candidate_preview.py:31-34,95-118` 中 `CandidateVerification` 继承 `CandidatePreview` 并靠 `operation_prefix` 字符串硬切两套模式与 4 套 profile 名字的纠缠设计，删掉旧默认属性 `include_sample = True` 和 `preview_profiles.py:13-19` 中写死 `seed_note_count: 1` / `workspace_development_recipe.data_statements` 的 `DATABASE_DATASET`。
     - 删掉 `candidate_preview_docker.py` 里写死的 `reference_notes`/`reference_owner` 初始化、无 `delivery` 时回退 `("postgres", "backend")` 和 `INSERT INTO notes`；数据库容器按项目 Compose 配置的 `environment` 和可选预览种子命令初始化，支持 PG/MySQL/Redis 等任意中间件镜像。
     - 完整注入服务声明的 `environment`、解析后的 `${PARAM}` 和预览专用 `secret_refs` / `config_files`（支持命名卷与可配置 tmpfs，不再强行清空业务 `Env` 和写死 `LogConfig: "none"`——改为 json-file 限大小日志，便于排障）。
     - 去掉固定端口猜测（`3000`/`8000`）、`packages/contracts/p0/preview_contracts.py:95-118` (`PreviewRawPortAccess`) 写死的 `frontend:80`/`backend:8000`/`hmr:5173`/`database:5432` 白名单以及硬编码探测 `migration_service:8000/ready`，严格按 Compose / `project_descriptor` 声明的端口与健康检查路径探测。
     - 去掉开发预览写死 `backend:8000`，按 `project_descriptor` 声明的入口服务和端口暴露，并支持暴露多个预览入口（如前端 + 后端 Swagger）。
     - 容器配额改为从项目/预览配置读取（默认合理上限，如 1~2 GiB 内存、1~2 核，不再写死前端 128 MiB / 后端 512 MiB）。
  2. **重写预览反向代理**：
     - 支持 **WebSocket / SSE 透传**（放行 `Upgrade: websocket` 及流式响应）。
     - **保留业务认证头**：Preview 平台鉴权使用专用独立 Cookie（如 `__Host-ch-preview`），业务请求的 `Authorization` 头原样透传给上游应用，并正确写入 `X-Forwarded-For`/`X-Forwarded-Proto`/`X-Forwarded-Host`。
     - **去掉破坏应用的强改 CSP**：只保留防平台域泄露所需的隔离头（如独立的子域名原点隔离），不再覆写上游应用自己的 `Content-Security-Policy`、不再封杀内联脚本/字体/Worker/iframe/Vite dev 资源，不再拦正常 OAuth 重定向；请求体上限改为流式转发 + 可配上限（如默认 32 MiB，支持文件上传）。
     - **消除高并发 `FOR UPDATE` 行锁风暴**：`preview_access.py` 拆分为只读验证（无锁查询 + 短 TTL 内存缓存 + 撤销事件主动失效）和低频活跃时间更新，彻底去掉 `preview_proxy.py` 每请求每秒加行锁查库的 `_watch` 轮询。
     - **支持本地/内网非 443 端口预览**：`preview_server.py` 和 `previews.py` 允许开发/局域网环境配置自定义端口和本机域名（如 `*.preview.localhost:8443` 或 HTTP 本机回环模式），不强绑生产 443 + 泛域名公网 TLS。

- **Phase 2 验收**：拿带登录鉴权（Bearer Token）、WebSocket 聊天/实时推送、图片上传和自定义 E2E 脚本的通用项目，走通：预览启动 → 浏览器登录、发 WebSocket、上传图片 → 跑自定义验收 → 进合并队列并合入目标分支。

---

## Phase 3：底座三 — 通用发布校验、Compose 编译与远端部署

让任何合规的 Compose 多服务项目能生成 Release、注入密钥/配置、并部署到远端节点正常运行。

### Step 3.1 放宽 Compose 编译与补齐远端 Docker 字段映射

- **目标**：支持真实业务常用的 Compose 特性，解析层放行的字段远端全部真正生效。
- **改动文件**：
  - `modules/delivery/compose.py`、`compose_fields.py`、`compose_compiler.py`、`compose_delivery.py`、`deployment_requirements.py`
  - `packages/contracts/p1/compose_contracts.py`
  - `services/remote-agent/containers.py`、`observations.py`、`backend.py`
- **具体改法**：
  1. **允许第三方镜像与任意数据库/中间件**：
     - 去掉 `compose_delivery.py:55-66` 禁止非数据库服务使用 `image:` 的限制，改为允许镜像白名单策略或任意带明确 tag/digest 的镜像（支持从 Docker Hub / GHCR / Harbor / 私有 Registry 拉取或导出归档）。
     - 彻底移除 `delivery.database.mode`（`none`/`postgres_alembic`/`postgres_no_change`）和 `database_role` 特殊分支：数据库与中间件（PostgreSQL/MySQL/Redis/MongoDB 等）一律作为普通服务处理，数据持久化走标准 `volumes`，迁移统一走 Step 1.1 的通用 `migrations` 配置（支持本地容器库和外部托管库）。
     - 移除 `release_recipe.py:23-31` 对 `POSTGRES_REFERENCE` / `POSTGRES_MANIFEST` 的写死校验，移除 `deployment_requirements.py:103-130` 对 `build.mjs`/`server.mjs`/`frontend`+`backend` 文件名的写死校验。
  2. **放宽网络、端口和常用 Compose 字段**：
     - 网络增加可选配置 `egress: "restricted" | "allowed"`（默认允许按服务声明访问外网或通过独立 egress 网络出网，不再强制所有业务网络 `internal: true` 断绝外网）。
     - 支持多网络、多暴露端口（0 个端口用于后台 Worker，≥1 个端口用于 Web/API/Metrics）；支持 `deploy.resources.limits`、`build.target`、`shm_size`、`extra_hosts`、`labels`、`expose`、`init`、`ulimits`、`depends_on.condition: service_completed_successfully`（Init 容器）、`environment` 列表写法、标量值自动转字符串、空字符串值、`${VAR:-default}` 默认值与复合字符串插值（如 `http://${API_HOST}:8000`）、字符串 `command`、具名 `user`（如 `node`/`nginx`）。
  3. **多服务共享参数/密钥 + 修正敏感名误杀**：
     - 直接把 `x-cloudhelm.parameters` 和 `secret_refs` 中的单数 `service` 字段替换为 `services: list[Identifier]`（或直接按服务 `environment` 中的 `${VAR}` 自动收集引用服务列表），不同时兼容新旧两种字段写法。
     - 修正 `compose.py:67` 的 `SECRET_NAME` 校验：对明确声明为非敏感参数名（如 `*_EXPIRY*`、`*_TTL*`、`*_HEADER*`、`*_LENGTH*`、`*_TIMEOUT*`、`*_PATH*`、`*_ENABLED*`）放行，不误报明文密码。
  4. **远端完整落实已解析字段与漂移检查**：
     - `containers.py` 把 `dns_opt` 写入 `HostConfig.DnsOptions`、`stop_grace_period` 写入容器 `StopTimeout`（`backend.py:660` 停止容器按容器自身 `StopTimeout` 执行，不再写死 `?t=20`）、`tmpfs` 保留自定义 `mode=`。
     - `observations.py` 补全 `entrypoint`、`user`、`working_dir`、`read_only`、`tmpfs`、`mem_limit_bytes`、`cpus_millicores`、`pids_limit`、`stop_signal`、`logging` 的漂移比对，和 `containers.py` 保持 1:1 一致。

### Step 3.2 修通密钥与配置文件交付全链路

- **目标**：非 root 容器可读机密文件、恢复计划拿得到密钥包、大证书不超限、数据库密码能轮换。
- **改动文件**：
  - `services/remote-agent/containers.py`、`backend.py`、`channel.py`
  - `modules/delivery/deployment_planning.py`、`remote_application.py`、`remote_http.py`
  - `packages/contracts/p1/environment_secrets.py`
- **具体改法**：
  1. **解决非 root 容器读不到机密文件（`EACCES`）**：
     - 在 `containers.py` 落盘机密文件与配置文件时，读取该服务声明的 `user`（UID:GID，若为具名用户则从镜像配置或默认约定解析），通过 `os.chown` 将挂载目录和文件归属设为对应 UID/GID（或使用 `0440` + 共享 GID），目录权限设为 `0710`/`0750` 使非 root 容器进程可遍历并只读打开。
  2. **打通恢复计划拉取加密包**：
     - `deployment_planning.py:301` 生成的 `recovery_of` 计划前置加入 `runtime_input_check`（或允许 `service_update` 步级许可在 `remote_application.py:216` 拉取 `bundle-inputs`），确保换节点/清缓存后恢复计划不卡在 `remote_secret_reference_unavailable`。
  3. **修复密钥处理细节**：
     - 去掉 `backend.py:379` 对环境变量密钥值的 `.strip()`；
     - `environment_secrets.py:40` 允许 env 密钥包含多行文本（如 PEM 证书/私钥，JSON 传输原生安全，仅禁止 `\x00`）；
     - 将 `remote_http.py` 和 `channel.py` 的 `bundle-inputs` 响应上限从 512 KiB 提高到 4 MiB（或按单槽位流式拉取）。
  4. **支持数据库密码/凭证轮换**：
     - `deployment_planning.py` 新增显式的 `allow_database_restart` / 凭证轮换步骤，在维护窗口内先同步修改库内角色密码再重建依赖服务，解开 `remote_database_secret_rotation_requires_plan` 死锁。

### Step 3.3 重写发布前验收（`release_validation`）与数据库迁移执行器

- **目标**：任何声明了自定义参数、密钥、配置文件或任意数据库版本的项目，都能顺利创建 Release 并执行迁移。
- **改动文件**：
  - `modules/delivery/release_validation.py`
  - `services/remote-agent/release_validation.py`、`services/remote-agent/migration.py`、`services/remote-agent/backend.py`
  - `packages/contracts/p1/migration_chain.py`
- **具体改法**：
  1. **`release_validation` 动态按槽位生成校验配置**：
     - 不再硬编码 `NGINX_WORKER_PROCESSES` 和 `VALIDATION_DATABASE_REFS`；
     - 遍历 `runtime.parameters`（优先用默认值，无默认值则按类型生成合法占位值或由用户提供校验配置模板）、`runtime.secret_refs`（按 `kind == "env" | "file"` 自动生成随机安全测试值，数据库连接串按实际 `POSTGRES_DB` / `POSTGRES_USER` / 服务名动态拼接，不再写死 `reference_notes`）、`runtime.config_files`（取默认值或校验模板）；
     - 清理阶段按本次验收实际创建的所有卷名和网络名清理（不再只删 `namespace + "-database"`）。
  2. **数据库迁移通用化**：
     - 去掉 `migration.py` 对 `alembic == 1.20.0` 和 `160013 <= pg < 170000` 的版本写死；
     - 去掉 `backend/migrations/versions/` 路径写死和 `--entrypoint python` 写死，改为从 `cloudhelm.project.json` 读取 `migration.service`、`migration.command`（如 `["alembic", "upgrade", "head"]`、`["npx", "prisma", "migrate", "deploy"]`、`["./migrate", "up"]`）和可选 `migration.version_command`（查询当前版本）；
     - 去掉 `_application_url` 限制必须 `postgresql+psycopg`、端口 5432、禁止 query 参数（放行 `sslmode=require`、`psycopg2`/`asyncpg`/其他驱动与自定义端口）；
     - 首装支持非空/已预建的外部数据库，不强制执行 `CREATE ROLE`。

### Step 3.4 通用部署计划、单机多环境、多 Registry 与已部署应用访问

- **目标**：支持单目标机部署多环境、支持通用健康检查、支持任意 Registry、重写已部署应用访问代理、补齐前端表单。
- **改动文件**：
  - `modules/delivery/deployment_planning.py`、`deployment_control.py`、`node_runtime.py`
  - `packages/contracts/p1/ghcr.py`、`packages/contracts/p1/delivery_records.py`
  - `services/remote-agent/loopback.py`、`backend.py`、`containers.py`
  - `services/hub-api/routes_deployed_app.py`
  - `apps/desktop/src/components/PlanReleaseComparison.tsx`、`ObjectDetailViews.tsx`、`PlanReviewSections.tsx`、`ProductCheck.tsx`、`CreatePlanModal.tsx`、`PlanActions.tsx`
- **具体改法**：
  1. **通用部署计划步骤与健康检查**：
     - 清理 `modules/delivery/node_runtime.py:29-38`（`if len(artifacts) == 1:` 手拼旧结构）和 `modules/delivery/deployment_planning.py:185-194`（针对两服务写死取 `output_roles[1]` 判断跳过重启），统一改为通用 `plan_steps` 按逐服务镜像与配置差异决定定向升级范围。
     - `deployment_planning.py` 的 `_health_checks` 改为直接从项目 `compose`/`descriptor` 的 `healthcheck` 定义生成，不再根据 `REF-06.ready_200`/`api.status`/`site.home` 猜端口路径。
     - `remote-agent/backend.py:728-739` 不再 `docker exec` 进业务容器调 `python` 或 `wget`：HTTP/TCP 探针直接由 Remote Agent 经容器网络 IP（或回环端口）发起，仅当服务显式声明 `exec` 探针时才调容器内命令；0 端口后台 Worker 校验进程持续 `running` + 无频繁重启即可。
     - 彻底重写 `remote-agent/loopback.py`：支持多 binding 各自独立本地回环端口（一台目标机可同时部署多个环境）；删掉 `_MEDIA`/`_Home` 示例校验、`len(ports) == 1`、`plain_home=True`、`/app.js` 和两次响应字节全等断言。
  2. **支持单机多环境与通用 Registry**：
     - `deployment_control.py:96-100` 改为校验“本目标机所有活跃环境申请资源之和 ≤ 目标机总容量”，不再强制单个环境必须等于整机 100%。
     - 把单一 `ghcr_approval`（单服务覆盖 + 环境变量 `CLOUDHELM_GHCR_APPROVAL_ID`）升级为通用的 `registry_sources`（支持 Docker Hub / GHCR / Harbor / ACR / 私有 Registry，支持多服务各自指定镜像引用，凭据走 `secret_box` 托管）。
     - 放开 `linux/arm64` 目标节点支持。
  3. **重写 `routes_deployed_app.py` 为通用反向代理通道**：
     - 删掉按服务数猜 3 个示例项目的 `site=count == 1, node_pair=count == 2`、`/api/notes` 路径白名单和 `{title, body}` 请求体写死校验；
     - 改为带鉴权的通用隧道 HTTP 代理（校验用户对目标环境的访问权限、流式转发任意业务路径与静态资源类型如图片/字体/SVG/JSON、保留正常业务状态码，仅做 SSRF/目标绑定校验与响应大小保护）。
  4. **补齐 Desktop 发布/部署界面缺口**：
     - `PlanReleaseComparison.tsx`、`ObjectDetailViews.tsx`、`PlanReviewSections.tsx`、`ProductCheck.tsx` 补齐 `config_files`、`secret_file_mounts`、`config_file_mounts` 的展示与差异对比；
     - `CreatePlanModal.tsx` / `PlanActions.tsx` 补齐镜像源/Registry 覆盖表单和可选外网访问展示。

- **Phase 3 验收**：把含 PostgreSQL 17 + Redis + Go API + React 前端 + 后台 Worker（共 5 个服务、含非 root 机密文件挂载、自定义配置文件、访问外部公网 API）的项目打包生成 Release，部署到同一台目标机（同时机上再装第二个独立环境），验证两套环境互不干扰、心跳正常、通过 Desktop 正常打开应用页面和 API。

---

## Phase 4：底座四 — 通用持续运维、告警与应急

让上线后的任意项目都能监控、能告警、能查真实日志、能重启任意服务、能备份回滚、能真正在生产应急。

### Step 4.1 通用线上探针与多环境探测

- **目标**：支持按环境、按服务自定义 HTTP/TCP 探针，解除全平台单环境限制。
- **改动文件**：
  - `packages/contracts/p1/probes.py`
  - `modules/operations/http_probe.py`、`targets.py`、`sampling.py`、`application.py`、`incidents.py`
  - `services/remote-agent/runtime.py`
  - `apps/desktop/src/components/EnvironmentProbes.tsx`
- **具体改法**：
  1. `ProbeSettings` 改为通用探针定义：
     - `kind: Literal["http", "tcp"]`；
     - `service`（目标服务名）、`port`、`path`（任意路径如 `/healthz`、`/api/v1/ping`、`/`）、`method`（`GET`/`HEAD`）、`headers`、`expected_statuses`（如 `[200, 204]`）、`body_contains` 或可选 `json_assertions`（JSON 字段键值比对，不再强制整个响应体等于 `{"status":"ok"}`）。
  2. 删掉全局环境变量 `CLOUDHELM_NOTES_PROBE_BINDING_ID` 和写死端口 `58092`，改为每个环境在数据库配置自己的外部可达 URL / 隧道端口和探针列表；无库项目同样允许配置外部探针。同步移除 `services/remote-agent/runtime.py:80-86` 中 `job.settings.check != "site"` 且 `state.database_revision is None` 就直接返回 `unavailable` 的旧版二分假设。
  3. 修正 `modules/operations/incidents.py:161`：即使环境没配业务探针，只要检测到容器崩溃或计划外漂移（`drift.kind == "unexpected"`），也照常创建故障单；去掉硬编码便签告警文案。
  4. 升级前端 `EnvironmentProbes.tsx`，支持添加/编辑/删除多条自定义探针。

### Step 4.2 可配置告警通知渠道

- **目标**：能真正发到钉钉/飞书/企微/Slack/通用 Webhook/邮件，不再写死 `127.0.0.1:58093`。
- **改动文件**：
  - `packages/contracts/p1/incidents.py`
  - `modules/operations/webhook.py`、`notifications.py`
  - `database/migrations/hub_baseline.sql`、`modules/operations/tables.py`
  - `apps/desktop/src/components/NotificationPolicy.tsx`
- **具体改法**：
  1. `NotificationChannel` 支持配置：`channel_type`（`webhook`、`slack`、`feishu`、`dingtalk`、`wecom`、`email_smtp`）、目标 URL（走 `url_safety.py` 校验，允许内网白名单配置）、签名/认证头引用（走 `secret_box`，不明文入库）、自定义超时与重试策略。
  2. 通用 Webhook 只要返回 2xx 即视为送达成功，通过标准幂等键（`Idempotency-Key` / `X-CloudHelm-Delivery-Id`）防重，去掉对 `p5-drill-notification-r1` 私有响应体和 `"未收到这条通知"` 404 文案的硬编码校验。
  3. 前端 `NotificationPolicy.tsx` 增加渠道配置与“发送测试通知”按钮。

### Step 4.3 通用日志取证与实时日志流

- **目标**：能看到脱敏后的真实报错堆栈和实时日志，不再全是单个词 `ERROR`。
- **改动文件**：
  - `packages/contracts/p1/evidence.py`
  - `services/remote-agent/evidence.py`
  - `modules/operations/evidence.py`、`evidence_store.py`
  - `services/hub-api/routes_evidence.py`
  - `apps/desktop/src/components/IncidentEvidenceWindow.tsx`
- **具体改法**：
  1. `remote-agent/evidence.py`：
     - 去掉把日志正文压成 `INFO/ERROR/OTHER` 单词和只认 `/api/notes` 的逻辑，保留截断（如单行 ≤ 2 KiB）并经密钥脱敏后的真实日志文本、时间戳、流类型（`stdout`/`stderr`）和自动识别的日志级别；
     - 兼容 TTY 容器（解析不到 8 字节 Docker 帧头时按纯文本行读取，不丢弃日志）。
  2. 新增按服务拉取最近 N 行日志与实时日志流接口（`GET /api/projects/{project_id}/environments/{binding_id}/services/{service}/logs?tail=200&follow=true`，SSE 推送，带权限校验和脱敏），在 Desktop 环境页和故障详情页提供实时日志查看器。

### Step 4.4 通用重启、故障修复任务、常规回滚与在线备份恢复

- **目标**：任意服务都能重启和建修复任务；补齐生产刚需的一键回滚和在线备份/还原。
- **改动文件**：
  - `packages/contracts/p1/restart.py`、`packages/contracts/p1/repair.py`
  - `modules/operations/restart.py`、`restart_remote.py`、`repair_live.py`、`investigation_report.py`
  - `services/remote-agent/restart.py`、`recovery.py`、`backend.py`、`runtime.py`
  - 新增：`modules/operations/rollback.py`、`modules/operations/backups.py`、`services/remote-agent/backups.py`、`services/hub-api/routes_backups.py`
  - `apps/desktop/src/components/IncidentDetailPane.tsx`、`IncidentRestarts.tsx`、`InboxActionCard.tsx`、`BackupViewer.tsx`
- **具体改法**：
  1. **通用服务重启**：
     - `RestartPlan.service` 从 `Literal["backend"]` 改为环境内任意已部署服务名（支持单选或多选服务）；`database_revision` 改为可选（支持无库项目）。
     - 独立建 `restart_operations` 账本记录，不再把重启混塞进部署表再靠 `NOT LIKE 'restart-%'` 过滤；统一审批 action，删掉 `restart_remote.py:57-62` 的双轨分叉。
  2. **通用初诊与故障修复任务**：
     - `repair_live.py` 去掉 `repair_static_site_unsupported` 和 `repair_renamed_notes_unsupported` 拦截，`RepairSource.database_revision` 改为可选，支持基于任意线上版本（有库/无库、任意服务名）创建修复任务。
     - `investigation_report.py` 遍历所有服务状态，任何非 `running`、高频重启或探针失败的服务都能给出针对该服务的重启或修复建议。
     - 同步更新 `IncidentDetailPane.tsx` 和 `InboxActionCard.tsx`，按实际故障服务动态展示重启/修复按钮，不再写死 `backend`+`postgres`。
  3. **常规版本回滚（Hub 控制面）**：
     - 在部署计划创建接口增加 `rollback_to_release_id`（或 `rollback_to_deployment_id`）快捷入口：自动基于历史成功部署的 Release + 配置修订生成标准部署计划（若涉及不可逆数据库迁移，明确提示风险并要求确认或结合备份还原），走正常审批与部署步骤执行。
  4. **在线备份与还原**：
     - Remote Agent 新增经审批执行的备份/还原步骤：按项目 `backup` 配置执行数据库逻辑备份（如 `pg_dump`、`mysqldump` 或自定义备份命令）与命名卷打包归档，加密压缩后上传/存入受保护备份目录并记录元数据（大小、摘要、绑定 Release 与迁移版本）；还原前校验备份摘要与目标环境状态，支持审批后执行。
     - 接通 `BackupViewer.tsx` 到真实备份列表、手动触发备份与还原审批接口。

### Step 4.5 生产可用本机应急与宿主资源解耦

- **目标**：本机应急不再只能跑在 `/tmp` + `p4-drill-*`，且适配常规 Linux 服务器。
- **改动文件**：
  - `services/remote-agent/emergency.py`、`emergency_auth.py`、`emergency_ledger.py`、`recovery.py`、`resources.py`、`closeout_daemons.py`
  - `packages/contracts/p1/emergency_contracts.py`
  - `modules/execution/adjustments.py`
  - `apps/desktop/src/components/EmergencyMaintenance.tsx`、`apps/desktop/src/types.ts:897`
- **具体改法**：
  1. **开放生产应急模式**：
     - 去掉 `emergency.py` 和 `emergency_auth.py` 对 `p4-drill-*`、`/tmp`、本机 `127.0.0.1` 的演练锁死，改为通过节点配置项 `emergency.enabled = true` + 预置管理员公钥/离线签名审批启用。
     - 修正 `emergency_auth.py:140-145`：允许配置合理的时钟漂移容忍度（如 60 秒）和明确区分“单次会话审批”与“节点重启后仍有效的带过期时间签名审批”，避免机器重启或 NTP 校时让应急失效。
     - `RecoveryAction.service` 改为任意已部署服务名（不再限 `backend|frontend`），`emergency_ledger.stopped` 在无库项目时不要求 `database_migrate == "succeeded"`。
  2. **宿主隔离与清理适配真实服务器**：
     - `resources.py` 兼容 cgroupv2（systemd 或 cgroupfs）及 `iptables`/`nftables`；
     - `closeout_daemons.py:170-178` 校验隔离存储挂载点时支持真实独立分区、LVM、云盘挂载点，不再假设块设备一定是 loop 文件。
  3. **落实或清理空壳配额调整接口**：
     - `modules/execution/adjustments.py` 要么通过 Remote Agent / Dev Runner 的 Docker `POST /containers/{id}/update` 真正下发 CPU/内存/PID 限额调整并落账，要么明确下线未实现的路由，不留假接口。

- **Phase 4 验收**：在已部署的 5 服务通用项目上，模拟其中一个自定义名称服务崩溃、接口返回 500、计划外配置漂移，跑通：自定义探针告警 → 真实 Webhook 收到通知 → 查看脱敏实时日志定位报错 → 一键重启对应服务 → 创建修复任务 → 在线备份 → 升级新版本后再一键回滚 → 断网触发本机应急恢复并交还控制权。

---

## Phase 5：端到端通用性验收矩阵

全部四个底座完成后，用以下 4 类**完全独立于历史演示项目**的真实测试项目跑通完整闭环（每类项目记录实际命令、环境与结果，归档到 `docs/acceptance/universal-dev.md`）：

| 测试项目 | 技术形态 | 重点验证的通用能力 |
|---|---|---|
| 项目 A：现代静态/SPA 站点 | React + Vite + TypeScript（带多个 npm 依赖 + 自定义 `nginx.conf`） | npm 依赖联网缓存构建、自定义前端 Lint/单测、SPA 路由与字体/图片预览、无库部署与外部探针 |
| 项目 B：非 Python 后端 + 中间件 | Go API + Redis + PostgreSQL 17（自定义目录 `cmd/`、`migrations/`） | 非 Python 开发容器与沙箱、`image: redis:7-alpine` 与 PG 17 第三方镜像、自定义迁移命令、非 root 机密文件挂载、跨服务共享密钥、外网 API 调用 |
| 项目 C：交互型全栈应用 | Node/Express（或 FastAPI）+ 前端（含 Bearer 登录、WebSocket、图片上传、动态首页） | 预览反代透传 `Authorization` / WebSocket / 大文件上传、多服务自定义命名、项目自带 Playwright E2E 验收、合并队列自动合入 |
| 项目 D：4+ 服务 + 无端口 Worker | Frontend + API + Worker（0 端口）+ Scheduler + PostgreSQL | ≥4 服务心跳上报不崩溃、0 端口后台服务健康检查、单机部署第二个环境、多服务实时日志、指定重启 `worker`、在线备份与一键回滚 |

---

## 建议施工节奏

- **第 1 批（马上做，风险最低）**：Phase 0（Step 0.1 → 0.2 → 0.3），先把 7 个必炸 Bug 修掉、垃圾兼容代码清干净。
- **第 2 批**：Phase 1（Step 1.1 → 1.5），把“接入 → 开发 → 沙箱 → 构建”彻底通用化。
- **第 3 批**：Phase 2（Step 2.1 → 2.3），打通“验收 → 预览 → 合并队列”。
- **第 4 批**：Phase 3（Step 3.1 → 3.4），打通“发布校验 → Compose 编译 → 密钥/配置 → 远端部署 → 打开应用”。
- **第 5 批**：Phase 4 + Phase 5，补齐“通用运维/告警/实时日志/备份回滚/生产应急”，然后用 4 类真实项目跑完验收矩阵。
