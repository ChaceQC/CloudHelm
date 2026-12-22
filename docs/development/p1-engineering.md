# Git、工作区与构建开发

本文对应 [P1.2 实施说明](../implementation/p1-2-engineering.md)，验证范围以 [P1.2 记录](../acceptance/p1/p1-2.md) 为准。Hub 身份、数据库和进程启动见 [Hub 说明](p1-hub.md)。

## 1. 开发环境与目录隔离

本机后端跑在 WSL `Ubuntu-24.04`（`/mnt/e/Project/CloudHelm`），用 Python `3.12.13`、uv `0.11.29` 和根目录 `uv.lock`。本机 WSL、`s2413` 同机组合和独立部署机分开验证，状态见[支持矩阵](../acceptance/support-matrix.md)。搭建新环境先按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 从空库起步。

相关文档：[共享资源说明](p1-resources.md)、[T-SIM-06](../implementation/t-sim-06-resources.md)、[独立 Runner 与目标机构建](p1-independent-runner.md)、[归档交付说明](p1-delivery.md)、[Remote Agent 说明](p1-remote-agent.md)。

工作文件、托管 Git 裸仓库、候选、下载缓存、制品和临时构建目录各自隔离，运行数据放 Linux 原生私有目录（不放 `/mnt/e` 仓库里），配置只传受保护文件路径。

## 2. 工程授权

便签项目的离线前端构建按 UTF-8 路径字节顺序输出文件清单。若看到 `frontend_dist_manifest_not_unique_or_bounded`，核对路径顺序、重复项、`index.html` 和总字节数。文件名含大小写混排的内容摘要，按本机语言习惯排序可能和执行器的比较结果不同。调整配方后需要重新构建。

工程操作权限需单独授予：写工作区 `workspace.write`、提交候选 `candidate.submit`、发起构建 `operation.request`，通过项目角色管理接口授予 `developer`。项目 owner 默认不自动带这些权限，要操作代码也需绑 `developer`。每次执行和回读结果都重验当前权限。

## 3. Runner 构建机制与历史脚本

前后端构建共用 `buildkit_container.py` 里的容器隔离、进程观测、停止核对和 OCI 制品收集。早期的能力探针和实验脚本已从当前分支移除，需要复查时可按[取回历史脚本](p0-seams.md#取回历史脚本)从提交 `19e896d` 检出。

后端构建用预设构建上下文和完整制品收集；前端构建直接复用首次校验过的只读候选字节。Workspace 的查询、读者登记和停止确认统一由持久 Controller 负责。

## 4. 工程入口与本机注册

工程 HTTP 接口按当前身份和资源检查权限。需要后台执行的命令在短事务内登记并入队 DBOS，单 worker 执行（`engineering` 队列并发为 `1`）。Git、文件和容器操作都在事务提交后执行。查询部署要求不需要 Task。

| 用途 | HTTP 入口 |
|---|---|
| 导入示例便签项目、查询来源 | `POST /api/projects/{project_id}/source-imports`；`GET /api/projects/{project_id}/source-imports/{operation_id}` |
| 导入免认证 HTTPS Git 仓库 | `POST /api/projects/{project_id}/git-source-imports` |
| 检查部署要求 | `POST /api/projects/{project_id}/source-imports/{operation_id}/deployment-requirements` |
| 发起分析、查询分析列表及可选源码 | `POST /api/projects/{project_id}/deployment-analyses`、`GET /api/projects/{project_id}/deployment-analyses` |
| 查看建议、采纳或取消 | `GET /api/projects/{project_id}/deployment-analyses/{analysis_id}`、在该路径下 `POST /adoptions`、`POST /api/tasks/{task_id}/cancel` |
| 为外部 Git 创建开发任务 | `POST /api/projects/{project_id}/project-tasks` |
| 为内置便签创建开发任务 | `POST /api/projects/{project_id}/reference-tasks` |
| 创建、查看独立工作区 | `POST /api/tasks/{task_id}/workspaces`；`GET /api/workspaces/{workspace_id}` |
| 检出工作区、改文件、提交候选 | `POST /api/workspaces/{workspace_id}/materialize`、`/files`、`/candidates` |
| 查工作区操作与候选内容 | `GET /api/workspaces/{workspace_id}/operations/{operation_id}`、`/candidates/{candidate_id}` |
| 发起构建、查构建结果 | `POST /api/tasks/{task_id}/builds`；`GET /api/tasks/{task_id}/builds/{operation_id}` |
| 申请开发环境、查状态 | `POST /api/workspaces/{workspace_id}/development-environments`；`GET /api/development-environments/{environment_id}` |
| 环境控制 | `GET /api/development-environments/{environment_id}/operations/{operation_id}`；`POST /api/development-environments/{environment_id}/suspend`、`/resume`、`/reset-data`、`/dispose` |

**构建、取消与核对**：本机 Worker 调 Runner，Hub 返回 `202` 表示构建已登记。只有同一输入跑完、各服务归档和实际加载的镜像全部核对通过，构建才算成功。取消运行中的 Task 调 `POST /api/tasks/{task_id}/cancel`，控制队列用 `operation.stop` 停构建；响应不明调 `/reconcile`（`cancellation`）继续按原 `operation_id` 查，确认停稳前资源配额不释放。如果取消在预留资源之前生效，结果直接记 `failed`。详见 [D02 验证记录](../acceptance/d02.md)。

**验收目录与文件修改**：示例便签项目的 50 项独立检查登记在[版本化目录](../acceptance/reference/README.md)（`reference-public-assets-r2`），加载器直接校验摘要和 ID 清单。单文件修改上限 48KiB UTF-8，整条 JSON 请求上限 64KiB；内容先暂存私有目录，命令表和 DBOS 只记摘要和操作 ID。重试保持原 `Idempotency-Key` 和请求体，不要换新键重发结果不明的文件写入。

**本机注册、配方与开发存储**：`CLOUDHELM_ENGINEERING_REGISTRY_FILE` 指向 `0600` 无秘密 JSON，含维护脚本建的 `DevelopmentStorageRef` 和离线种子引用，API 暂存和 worker 共用。开发环境配置集中在 [workspace_development_recipe.py](../../services/dev-runner/workspace_development_recipe.py)。

开发存储用预先全分配空间的独立 loop/ext4 文件系统，Git、工作区、候选、缓存和归档共用同一配额池。普通命令互斥跑；本机构建持生命周期锁，同时允许控制队列查状态或发停止；进程退出后留在盘上的文件继续算占用。验证期间保持 WSL 发行版运行，WSL 退出后需按原实例 ID 和 backing 核对挂载，别直接覆盖重来。

便签前后端构建在断网沙箱里跑，使用预设配方、锁文件、`linux/amd64` 工具链和离线种子。`BuildRun` 保存 `frontend`、`backend`、`postgres` 三份归档（Docker 29 containerd 环境下 image ID 为 manifest digest，OCI config digest 单记）。

### 项目构建输入

[Node 双服务](../../examples/node-pair/README.md)和[改名便签](../../examples/renamed-notes/README.md)使用 `p1-build-definition-r4`。服务键由项目描述和 Compose 共同确定。Runner 核对每个服务的构建目录、依赖锁、配方和源码。共享构建目录只导出一份镜像，每个服务仍有独立的启动记录。便签第三方镜像只允许指定的 PostgreSQL 索引及对应的 Linux amd64 镜像。

观星手册使用 `p1-build-definition-r3`。项目根目录的 `cloudhelm.project.json` 需要填写 `delivery.entry_service`、`delivery.database.mode` 和 `delivery.checks`。检查编号由[独立验收包](p2-verification.md#执行与报告)确定。无库项目填 `none`，不填数据库服务或迁移执行服务。便签沿用原有三服务配方。解析有库声明时，`postgres_alembic` 的 `service` 指向数据库，`migration_service` 指向执行迁移的服务。`postgres_no_change` 暂不执行。

Runner 按源 Compose 的构建目录收集文件，锁定相对路径和摘要，连同源 Compose、描述文件、npm 锁、工具链、基础镜像和验收包写入构建输入。开发工作区只改文档也会得到新的候选提交。构建前，Runner 用候选文件重新生成定义并核对，文件内容与登记时不符就停止。首个[样例](../../examples/static-site/README.md#构建验收和发布)只启用一个离线构建目标，容器端口为 8080。

### 检查已登记提交的部署要求

等导入状态变为 `registered` 后，使用对应项目和导入操作 ID 发送只读 POST。需要 `project.manage` 和 `resource.read`，无需幂等键。Hub 在事务内检查权限、登记事件与源码引用，再从工程存储打开指定提交。查询不访问远端 Git，不调用模型，也不执行仓库中的脚本。

| 请求内容 | 如何选择输入 |
| --- | --- |
| `{}` | 使用登记时的提交。读取根目录的 `cloudhelm.project.json`。描述有效时采用其中的 `compose_path`，该字段省略时沿用描述规范的 `compose.yaml`。描述缺失或无效时，仅在候选文件唯一时试查，仍保留描述问题。 |
| `commit` | 填写报告中 `registered_commits` 的完整提交 ID。只接受该项目同一源码登记来源下的提交。仓库中存在但未经登记的历史提交不可选。 |
| `compose_path` | 从仓库根目录起算的相对路径，仅用于本次检查。构建目录相对 Compose 文件所在目录，Dockerfile 相对构建目录。 |
| `compose_draft` | 用不含凭据的 YAML 文本试查。可用 `compose_path` 指定草稿位置，否则按项目描述或根目录的 `compose.yaml` 解析。不会写回文件，响应也不包含草稿正文。 |

HTTP 200 返回本次提交、文件清单摘要、候选应用、依赖与部署文件、服务和问题列表。按 `issues[].source` 区分项目资料、Compose 语法与字段、Runner 构建和 Remote Agent 执行限制，再按 `path`、`field` 定位。项目描述上限为 32 KiB，仓库内的 Compose 文件和整条 HTTP 请求各限 64 KiB。无权查看项目返回 403，未登记的提交返回 404，导入未完成或无法核对提交返回 409，源码存储不可用返回 503。

### 分析部署要求与采纳文件建议

使用 [当前请求类型](../../packages/contracts/p2/deployment_analysis.py)。项目负责人需要 `project.manage`、`resource.read` 和 `operation.query`。发起分析另查 `task.command` 和登记输入所需的 `fact.archive`。写命令带 `Idempotency-Key`，重试时保持请求内容和键不变。

1. 调用分析列表，选用 `sources` 中完整的 `source_ref`。列表按登记时间倒序返回最近 128 个源码引用和 50 条分析。这里的源码来自项目托管仓库，远端 Git 分支移动不会自动更新本机登记。
2. 发起分析时填写 `app_directory`（默认 `.`）、`reason` 和 `budget`。可指定 `model_config_id`、`model_name` 和 `max_output_tokens`（默认 4096）。核对目标时传 `binding_id`，诊断问题时用 `result_id` 指定本项目的构建操作、正式验收报告、部署计划或部署操作。分析结果中的 `handoff.observed_refs` 列出实际读取的观测和记录。Hub 同事务登记输入、任务和运行并入队。收到 202 后按 `analysis_id` 查询，`run.requests` 列出请求预留、计算费用和账单金额。取消按详情中的 `task_id`、`version`、`control_revision` 提交，随后查询任务状态。
3. 只有 `task_state=completed` 且已有 `handoff` 的分析可以采纳。填写原 `expected_source_ref`，选择 `record_source` 只记录来源。选择 `create_work_item` 则把建议中的文件路径放入 `selected_paths`，并在 `development` 中填写下述开发输入。两种决定都要核对当前托管分支的提交，每份分析只能采纳一次。提交变化返回 `deployment_source_changed`，请用当前提交重新分析。

### 为外部项目登记开发输入

直接新建与采纳变更都需要工作区写入权限。填写标题、目标、预算、协作方式、独立验收包 `acceptance`、资源策略 `resource_policy=project-development` 和人工测试要求 `human_test`（`required` 或 `disabled`）。直接新建还需填写 `expected_project_revision`、完整 `source_ref` 和 1～64 条 `writable_paths`。采纳时由已勾选的建议决定可写文件。路径相对仓库根目录，按文件逐个授权，包括准备新增的文件。

Hub 将需求、验收资产、源码、资源策略、人工测试策略和检查方法登记为六项输入。目前开放[观星手册](../../examples/static-site/README.md)的 `handbook-v1`、`handbook-v2`，[Node 双服务](../../examples/node-pair/README.md)的 `node-pair-v1`、`node-pair-v2`，以及 `reference-notes` 便签验收包。检查方法记录独立脚本的摘要。没有对应验收包的项目仍可做只读分析。观星手册支持从开发到[独立验收和创建 Release](p1-delivery.md#1-当前支持范围)。误用便签入口返回 `project_task_inputs_required`。

工作项只能进一步缩小开发范围。项目描述禁止修改的路径、敏感文件和独立验收目录不可写。组合结果的 `file_owners` 记录每个改动文件来自哪个工作项，合并尝试的 `changed_paths` 列出相对目标分支的实际改动，包含删除的文件。范围外的改动会使合并停止。

### 4.1 离线依赖种子准备

启动工程 worker 前，在 WSL 用 `cloudhelm` 用户（UID 1000）执行（只用于示例便签项目的离线依赖，不接自定义源或目标目录）：

```bash
cd /mnt/e/Project/CloudHelm
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance prepare
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance verify
```

`prepare` 从 `registry.npmjs.org` 和 `files.pythonhosted.org` 匿名 HTTPS 下载锁文件里的包，禁重定向并校大小和摘要，先在暂存区验过再原子发布；重复跑直接复用，目录损坏拒绝自动覆盖。

| 注册引用 | 路径与绑定范围 | 上限 |
|---|---|---|
| `reference-notes-npm-r1` | `/home/cloudhelm/.local/state/cloudhelm/engineering-seeds/npm/<npm_seed_id>`（项目 `reference-notes`、锁文件、平台和安装参数） | 119 个 tarball、122 文件，tarball 总计 ≤ 256MiB |
| `reference-notes-python-r1` | `/home/cloudhelm/.local/state/cloudhelm/python-dependency-seeds/<cache_key>`（Python/uv、基础镜像和锁文件） | ≤ 32 个 wheel，单文件 ≤ 64MiB，含 uv 总计 ≤ 256MiB |

构建只读校验种子，缺失或损坏不联网补包。`verify` 只做只读检查，缺或坏返回 `engineering_npm_seed_unavailable/invalid` 或 `python_dependency_seed_unavailable/invalid`。

### 4.2 Python wheel 离线清单

支持的构建环境为 `linux/amd64`、CPython `3.12.13`、uv `0.11.29` 和指定 Python 基础镜像。`infra/p1/reference-build/python-wheels.linux-amd64.r1.json` 锁定了 20 个 wheel 的名称、版本、文件名、来源、SHA-256 和大小；`python_dependencies.wheel_plan()` 校验源码内嵌摘要，种子准备、构建、安装核验和快照共用这份清单。锁文件、平台或工具链变更时，用目标工具链重新解析实装并更新清单版本和摘要（原 `uv.lock` 不动）。

### 4.3 前端基础镜像离线种子

在 WSL 以 `cloudhelm`（UID 1000）先在本地维护 Docker 预置 [frontend_images.py](../../services/dev-runner/frontend_images.py) 指定的 `linux/amd64` Node/Nginx 镜像，再跑：

```bash
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance prepare-frontend-images
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance verify-frontend-images
```

脚本校验两个镜像的原始 OCI 索引并导出 amd64 清单、配置和层到 `/home/cloudhelm/.local/state/cloudhelm/engineering-seeds/frontend-images/`（只读布局）；之后前端 BuildKit 完全离线挂载该目录，缺失返回 `frontend_base_seed_unavailable`，摘要不符返回 `frontend_base_index_digest_mismatch`。

冷启动也可从本机镜像库导入 BuildKit、Python 和 PostgreSQL 镜像；把原始 Python OCI 索引写进 `/home/cloudhelm/.local/state/cloudhelm/engineering-seeds/python-base-index/<去掉 sha256: 的 SOURCE_DIGEST>.json` 时，构建优先用本地索引，缺失才查 Registry。

## 5. 定向开发验证

### 5.1 验证入口

日常保留 Git 文件视图、OCI 归档校验、数据库和示例 HTTP 检查，命令见[日常检查](checks.md)。早期全量工程验证脚本如需复现，按 [P1.2 记录](../acceptance/p1/p1-2.md) 和[取回历史脚本](p0-seams.md#取回历史脚本)检出。

### 5.2 可变开发环境行为

目前只开放 `notes-backend-dev-r1`（固定 Python/uv、离线依赖、只读挂载源码、Uvicorn reload 和独立 PostgreSQL 测试数据）：

- `suspend`：停后端服务，保留测试数据和依赖快照。
- `resume`：重新绑定当前源码版本并探活（锁文件变了会重建依赖）；运行中调用先停旧后端再重启，同身份 PostgreSQL 保留数据；休眠后调用按原 `prepare` 找回资源。
- `reset-data`：传当前 `expected_data_revision`、`expected_data_generation` 和 `target_data_revision`，重建数据并递增版本号（同 ID 重发查原结果，不重复清空）。
- `dispose`：停服务并核对资源，残留磁盘单记。

Worker 正常关闭时会停掉自己管着的开发服务，但这不等于用户调了 `suspend`/`dispose`；重启后要手动 `resume` 重验就绪。异常退出后先按原操作 ID 和容器核对现状。

### 5.3 已知限制

底层 Git 目前只支持托管 bare 仓库和独立工作文件，不支持外部认证仓库的推送、LFS、submodule、完整 Git 权限模式和来源迁移。其余功能的当前验证进度以[支持矩阵](../acceptance/support-matrix.md)和 [PROJECT_PLAN.md](../../PROJECT_PLAN.md) 为准。
