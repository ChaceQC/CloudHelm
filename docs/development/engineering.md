# Git、工作区与通用构建

本手册介绍源码导入与推送、部署要求检查、工作区管理、通用容器构建以及开发存储维护。Hub 身份、数据库与进程启动见[Hub 开发与维护](hub.md)，宿主机资源与跨机 Runner 说明见[共享资源说明](resources.md)和[独立 Runner 与目标机构建](independent-runner.md)。

## 1. 环境隔离与工程权限

Linux 后端与容器构建在 WSL `Ubuntu-24.04` 环境中执行，使用根目录 `pyproject.toml` 与 `uv.lock` 锁定的 Python 3.12 依赖。平台运行目录（托管 Git 裸仓库、工作区检出文件、候选快照、依赖缓存、OCI 制品与临时构建目录）存放在 Linux 原生私有目录，不放入代码仓库。当前各环境实测范围见[支持矩阵](../acceptance/support-matrix.md)。

工程操作权限单独授予，项目 owner 默认不自动拥有代码写权限，需要通过成员角色管理授予 `developer`：

- 写入工作区：`workspace.write`
- 提交候选版本：`candidate.submit`
- 发起构建：`operation.request`
- 管理源码导入、推送与部署要求检查：`project.manage` 与 `resource.read`

每次提交命令和读取结果都会重新核验当前权限。

## 2. 源码导入、同步、凭据与推送

项目支持导入和持续同步任意 HTTPS Git 仓库（支持多次导入、拉取最新分支提交、维护私有仓库凭据以及将合入提交推回远端），核心接口如下：

| 用途 | HTTP 入口 |
| --- | --- |
| 查询已登记仓库列表、导入 HTTPS Git 仓库与查看仓库详情 | `GET/POST /api/projects/{project_id}/repositories`、`GET .../repositories/{repository_id}` |
| 拉取仓库最新提交与查询导入/拉取操作状态 | `POST /api/projects/{project_id}/repositories/{repository_id}/fetches`、`GET .../repositories/{repository_id}/operations/{operation_id}` |
| 登记、查询与吊销私有仓库凭据 | `POST /api/projects/{project_id}/git-credentials`、`GET .../git-credentials`、`POST .../git-credentials/{credential_id}/revoke` |
| 查询与配置合并后自动推送 | `GET/POST /api/projects/{project_id}/repositories/{repository_id}/push-config` |
| 手动推送提交回远端及查推送记录 | `POST/GET /api/projects/{project_id}/repositories/{repository_id}/pushes` |
| 查询只读源码版本与静态检查部署要求 | `GET /api/projects/{project_id}/source-revisions`（支持 `?repository_id=`）、`GET .../source-revisions/{source_revision_id}`、`POST .../source-revisions/{source_revision_id}/deployment-requirements` |
| 发起、查询、取消或采纳 AI 部署分析 | `POST/GET /api/projects/{project_id}/deployment-analyses`、`GET .../{analysis_id}`、`POST .../{analysis_id}/{cancel,adoptions}` |
| 直接基于已登记源码创建开发任务 | `POST /api/projects/{project_id}/project-tasks` |

- 仓库凭据加密入库，API 列表接口仅返回元信息与脱敏标识，不回显明文令牌或密码。
- 推送支持手动触发和合入目标分支后自动触发（协议 `source-git-push-r2`），支持 `force_with_lease`；响应丢失时按原操作 ID 核对远端分支头，不盲目重推。
- 底层 Git 托管裸仓库支持源码子目录（`source_prefix`）；暂不支持 Git LFS 与 submodule。

## 3. 检查部署要求与 AI 部署分析

### 静态部署要求检查

仓库同步登记只读源码版本后，项目管理者可调用 `POST /api/projects/{project_id}/source-revisions/{source_revision_id}/deployment-requirements`（只读查询，无需幂等键、不访问远端 Git、不调用模型、不执行仓库脚本）：

| 请求参数 | 行为说明 |
| --- | --- |
| `{}` | 检查登记时的提交，读取根目录 `cloudhelm.project.json`（协议 `project-descriptor-r2`）；缺失或无效时在候选 Compose 唯一的前提下继续试查并报告描述问题 |
| `commit` | 从同一来源的 `registered_commits` 中选择完整提交 SHA |
| `compose_path` | 仅本次检查使用的相对路径；构建上下文相对 Compose 所在目录解析 |
| `compose_draft` | 粘贴不含凭据的 Compose YAML 文本试查，不写回仓库，响应也不回显原文 |

项目描述文件上限 32 KiB，Compose 文件与整条请求体各限 64 KiB。返回结果按 `issues[].source` 分别列出项目文件、Compose 语法（`cloudhelm.compose-r3`）、Runner 构建或 Remote Agent 执行限制，以及对应的路径和字段名。

### 只读 AI 部署分析与采纳

调用 `POST /api/projects/{project_id}/deployment-analyses`（契约见 [deployment_analysis.py](../../packages/contracts/projects/deployment_analysis.py)）启动只读分析（`deployment-tools-r2`）：

1. 从分析列表选取已登记的 `source_ref`，填写 `app_directory`（默认 `.`）、`reason` 与独立 `budget`，按需指定 `binding_id`（核对目标节点）或 `result_id`（核对构建、验收或部署记录）。
2. 分析在独立会话中运行，可随时通过 `POST .../cancel` 中止；完成后返回带文件行号依据的发现、缺项以及针对 `Dockerfile`/`Containerfile`/`.dockerignore`/Compose/`cloudhelm.project.json` 的修改建议与 Diff。
3. 采纳（`POST .../adoptions`）时携带原 `expected_source_ref`：选 `record_source` 仅保留来源，选 `create_work_item` 并勾选 `selected_paths` 即可创建开发任务，原仓库保持不变。

### 为项目创建开发任务

向 `POST /api/projects/{project_id}/project-tasks` 提交 `expected_project_revision` 和 `source_ref`（需 `task.command` 与 `workspace.write`）：

- 默认从 `source_ref.revision` 开始；设置 `follow_latest=true` 时读取托管仓库目标分支的最新提交作为开发起点。
- Hub 解析开发起点的 `cloudhelm.project.json`，根据 `acceptance` 决定验收模式（`none`/`commands`/`http_checks`），根据 `mutable_path_globs` 与 `protected_path_globs` 确定可写范围（未声明 `mutable_path_globs` 时默认除受保护路径外均可写，可通过 `writable_globs` 进一步缩小范围）。

## 4. 工作区与通用容器构建

### 工作区与候选采集

| 用途 | HTTP 入口 |
| --- | --- |
| 创建、查询工作区 | `POST /api/tasks/{task_id}/workspaces`、`GET /api/workspaces/{workspace_id}` |
| 检出代码、修改文件、冻结候选 | `POST /api/workspaces/{workspace_id}/{materialize,files,candidates}` |
| 查询工作区操作与物理候选 | `GET /api/workspaces/{workspace_id}/operations/{operation_id}`、`GET .../candidates/{candidate_id}` |
| 发起项目级构建与查询构建列表/结果 | `POST /api/projects/{project_id}/builds`、`GET /api/projects/{project_id}/builds`（支持 `?source_revision_id=`、`?task_id=`、`?limit=`）、`GET /api/projects/{project_id}/builds/{operation_id}` |
| 准备与控制可变开发环境 | `POST /api/workspaces/{workspace_id}/development-environments`、`GET /api/development-environments/{environment_id}`、`POST .../{suspend,resume,reset-data,dispose}` |

单次 HTTP 文件修改正文上限 48 KiB UTF-8，整条 JSON 请求上限 64 KiB；文件内容先暂存私有目录，命令表与 DBOS 只保存摘要和操作 ID。写命令重试时须保持原 `Idempotency-Key` 与原请求体。

### 通用容器构建（`build-definition-r6`）

构建契约定义在 [build_requests.py](../../packages/contracts/releases/build_requests.py)，定义解析与执行位于 [engineering_definition.py](../../services/dev-runner/engineering_definition.py) 与 [engineering_build_runner.py](../../services/dev-runner/engineering_build_runner.py)：

- **多服务与多平台**：单次构建支持 1～16 个 Compose 服务、目标平台 `linux/amd64` 或 `linux/arm64`，同时支持 `build`（通过 BuildKit 隔离容器按仓库内 `Dockerfile`/`Containerfile` 构建）与第三方预构建 `image` 引用。相同构建参数或镜像引用自动去重，每个服务保留独立归档绑定记录。
- **网络模式**：支持 `online_cached`（默认，利用构建缓存联网拉取基础镜像与依赖）和 `strict_offline`（禁止 `docker pull`，完全离线构建）。
- **锁定输入与制品校验**：构建前锁定 `cloudhelm.project.json`、源 Compose、最多 32 份依赖锁文件、最多 128 份迁移脚本与最多 256 份上下文文件摘要。产物以 OCI tar 归档发布到 `ArtifactStore`，只有全部服务归档与本地加载镜像校验通过后，构建才标记 `succeeded`。
- **取消与核对**：取消任务经控制队列发送 `operation.stop` 停止构建进程；状态不明时按原 `operation_id` 查询确认进程停稳，未确认前不释放宿主机配额。

### 可变开发环境行为

开发环境支持通用单容器（`container-dev-r1`）与多服务 Compose（`compose-dev-r1`）两种配置（见 [workspace_development_recipe.py](../../services/dev-runner/workspace_development_recipe.py)），按 `cloudhelm.project.json` 的 `dev_environment` 或自动探测的语言镜像启动并挂载对应生态缓存卷：

- `suspend`：停止运行中服务，保留工作数据与依赖缓存。
- `resume`：重新绑定最新工作区文件并探活，依赖清单变化时刷新依赖。
- `reset-data`：按当前 `expected_data_revision` 与 `expected_data_generation` 重建测试数据并递增版本号（仅用户可调，Agent 不可调）。
- `dispose`：停止容器并核对资源释放，共享主机上发起 `build_request` 前应先释放开发环境。

## 5. 开发存储维护与自检

`CLOUDHELM_ENGINEERING_REGISTRY_FILE` 指向 `0600` 权限的无密钥 JSON，记录开发存储实例引用（`DevelopmentStorageRef`），供 Hub API 暂存与 Worker 共用。开发存储采用预分配空间的独立 loop/ext4 文件系统，Git 裸仓库、工作区、候选、依赖缓存和归档共用同一配额池；进程退出后残留在盘上的文件继续计入已占空间。

存储维护入口与自检脚本均已迁入生产源码目录：

- 维护工具：[development_storage_maintenance.py](../../services/dev-runner/development_storage_maintenance.py)
- 空间与保留探针：[development_storage_probe.py](../../services/dev-runner/development_storage_probe.py)

在 WSL 仓库根目录可执行以下存储检查：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.development_storage_maintenance verify-pool
```

WSL 发行版重启后，需先按原实例 ID 和底层映像文件核对挂载状态，不要直接覆盖重建。其他工程与通用构建测试命令见[日常检查与测试命令](checks.md)。
