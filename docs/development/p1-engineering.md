# Git、工作区与构建开发

本文对应 [P1.2 实施说明](../implementation/p1-2-engineering.md)，支持组合与验证范围以 [P1.2 证据索引](../acceptance/p1/p1-2.md) 为准。Hub 身份、数据库与进程启动见 [Hub 开发说明](p1-hub.md)。

## 1. 开发环境与隔离范围

本机开发环境为 WSL `Ubuntu-24.04`，仓库路径 `/mnt/e/Project/CloudHelm`，使用 Python `3.12.13`、uv `0.11.29` 和根目录 `uv.lock`，安装与运行均在 WSL 中完成。

本机 WSL、`s2413` 同机组合和独立部署目标各自单独验证，当前结论见[支持矩阵](../acceptance/support-matrix.md)。

搭建新环境时，先按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 从空库启动当前开发版。

相关专题文档：
- 共享资源登记、启动与配额限制见[共享资源说明](p1-resources.md)和 [T-SIM-06](../implementation/t-sim-06-resources.md)；
- 归档打包与发布见[交付说明](p1-delivery.md)；
- 远端执行通道和账本见 [Remote Agent 说明](p1-remote-agent.md)。

工作文件、托管 Git 裸仓库、候选、下载缓存、制品与临时构建目录各自独立存放。运行数据必须放在 Linux 原生私有目录，不能放进 `/mnt/e` 仓库工作树；配置仅传受保护文件路径，不向命令行参数、日志或公开输出写入密钥。

## 2. 工程授权

工程操作权限需显式授予：工作区写入为 `workspace.write`，候选提交为 `candidate.submit`，构建请求为 `operation.request`。这些动作受 P0 角色上限约束，通过项目角色管理接口授予 `developer` 绑定。

已有 owner、角色或 Agent 委托不会在升级后自动获得这些权限；owner 如需执行工程操作，同样要显式绑定 `developer`。每次执行推进和回读操作结果都会重新校验当前权限，撤权后不能凭旧回执继续操作。

## 3. Runner 构建机制与历史脚本

早期的能力探针 `scripts.p1.probe_runner` 已移除，但构建实际依赖的 Runner、工具链和容器隔离代码仍在仓库中维护。

前后端构建共用 `buildkit_container.py` 中的容器隔离、进程观测、停止核对和 OCI 制品收集逻辑，分别约定各自的源码挂载、方法标识和超时限制。早期能力探针、离线图像、依赖安装探针及配套验证脚本已移出当前分支；如需查看，可从删除前提交 `19e896d` 独立检出。当前产品使用的依赖种子、OCI 加载/导出及存储维护锁继续维护。

后端构建使用预设构建上下文、完整制品收集和 `primary` 身份；前端构建直接复用首次校验通过的只读候选字节和回执，不重复对同一内存内容算摘要。磁盘依赖种子、实际挂载和导出制品仍分别校验，既有输入摘要与构建身份保持兼容。

内部摘要与 DBOS 入队直接消费已校验的数据模型，保留规范字节、大小上限和同库事务交接。Workspace 的查询、读者登记与停止确认统一由持久 Controller 负责，底层 Runtime 不再维护无人读取的观测缓存或全局运行时索引；旧环境的发现、停止与资源核对入口继续保留。

日常检查见[日常定向检查](checks.md)。如需复现早期的 rootless BuildKit 能力或构建实验，请按[取回历史脚本](p0-seams.md#取回历史脚本)在原提交独立检出。

## 4. 工程入口与本机注册

工程 HTTP 接口受身份认证与 Task 状态校验保护；API 只在业务事务中登记意图并向 DBOS 入队，由单 worker 执行。`engineering` 队列的 worker 并发和全局并发均为 `1`。Git、文件和容器调用都在事务提交后发生；查询原操作与发起新执行严格分开，结果不明时不盲目重建。

| 用途 | HTTP 入口 |
|---|---|
| 导入示例便签项目、查询来源 | `POST /api/projects/{project_id}/source-imports`；`GET /api/projects/{project_id}/source-imports/{operation_id}` |
| 绑定源码来源与独立资产创建 Task | `POST /api/projects/{project_id}/reference-tasks` |
| 创建、查看独立工作区 | `POST /api/tasks/{task_id}/workspaces`；`GET /api/workspaces/{workspace_id}` |
| 检出工作区、修改文件、提交候选 | `POST /api/workspaces/{workspace_id}/materialize`、`/files`、`/candidates` |
| 查询工作区操作与候选内容 | `GET /api/workspaces/{workspace_id}/operations/{operation_id}`、`/candidates/{candidate_id}` |
| 发起构建、查询构建结果 | `POST /api/tasks/{task_id}/builds`；`GET /api/tasks/{task_id}/builds/{operation_id}` |
| 申请可变开发环境、查看状态 | `POST /api/workspaces/{workspace_id}/development-environments`；`GET /api/development-environments/{environment_id}` |
| 环境操作与生命周期 | `GET /api/development-environments/{environment_id}/operations/{operation_id}`；`POST /api/development-environments/{environment_id}/suspend`、`/resume`、`/reset-data`、`/dispose` |

**构建、取消与核对**：本机 Worker 同步调用 Runner；Hub 返回 `202` 表示构建命令已登记。Runner 独立保存原 Operation、规范请求摘要、构建输入、资源预留、执行器身份和版本号（generation）。按原操作 ID 查询时会读取原尝试和原制品；只有同一输入达到物理终态且三个角色的制品均通过校验，构建才算成功。

取消运行中的 Task 调用 `POST /api/tasks/{task_id}/cancel`。控制队列按该 Task 拥有的构建操作查询执行器，并使用当前操作人的 `operation.stop` 权限请求停止。若回执不明，调用 `/reconcile`（用途为 `cancellation`）继续按原操作 ID 核对。停止请求、进程退出和磁盘回收分别留存记录；核对完成前，已预扣的资源配额会继续阻止冲突构建。可通过 `GET /api/tasks/{task_id}/builds/{operation_id}` 查看 Hub 登记的业务结果。如果取消早于资源预留，Hub 会依据 Task 取消修订和预留历史确认构建已无法启动，结果记为 `failed`，执行观测和制品均为空。旧安装的在途操作需在原安装内收尾（见[本机构建验证](../acceptance/d02.md)）。

**验收目录与文件修改**：示例便签项目的独立检查项在[版本化目录](../acceptance/reference/README.md)中登记：加载器校验目录摘要、50 个唯一 ID、脚本/方法及 bundle 绑定，直接生成 `AcceptanceMetadata`，不再在运行时用 AST 推导。当前公开资产修订为 `reference-public-assets-r2`，将 README 摘要变化与目录本身纳入新 bundle，会生成新的工程引用和 Task InputSet（旧冻结 InputSet 和 `r1/` 文件保持原字节不变）。该入口只登记方法，实际执行结果另行绑定。

请求字段详见 [Hub OpenAPI 接口定义](../../packages/contracts/p1/hub-openapi.json)。单文件修改上限为 48KiB UTF-8 内容，完整 JSON 请求上限 64KiB；请求体包含 `request`（版本、路径、原内容摘要与新内容摘要）和 `content_utf8`（删除文件时为 `null`）。内容通过权限与版本预检后暂存到私有目录，命令表和 DBOS 只存摘要和操作 ID，正式执行时会再次校验权限与版本。同一幂等键重放须保持原请求，不要换新键重放结果不明的文件写操作。

**本机注册、配方与开发存储**：当前本机注册组合支持示例便签项目和本机 UID 1000。环境变量 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 指向权限为 `0600` 的无秘密 UTF-8 JSON，包含维护脚本创建的 `DevelopmentStorageRef` 及依赖种子引用；API 的文件暂存与 worker 共用同一配置。外部请求不能指定宿主机路径、Git 子命令或 Docker 参数；缺少注册、只读种子、挂载失效或实例修订不符时，执行接口直接拒绝。

开发环境的镜像/命令、迁移、r1/r2 合成数据及业务 GET 探针集中在[便签配方](../../services/dev-runner/workspace_development_recipe.py)维护，调用与观测字段见[职责对照](../implementation/p1-2-engineering.md#81-固定便签配方与执行职责)。配方不提供外部配置或插件入口，秘密由 Runtime/Docker 私下注入。查询只读原状态，不会因缺少依赖、进程或数据而自动安装、启动或重置；停止状态未确认时继续阻止冲突操作和回收。旧 journal、环境/操作与依赖快照按原绑定核对。

开发存储使用独立、预先全部分配空间的 loop/ext4 文件系统，Git、工作文件、候选、缓存与归档共用该配额实例。普通工程命令互斥执行，候选与工作区共用一致性锁；本机构建持有存储生命周期锁，期间控制队列仍可同时打开同一尝试核对状态或请求停止。进程停止后残留的文件继续计入存储占用。维护脚本会校验 Docker daemon 身份并进入其挂载命名空间创建专用存储池，卸载和删除前先检查引用；所有使用者看到同一挂载视图，目录 FD 全程保持打开并在容器内校验 `dev`/`ino`。

验证和收尾期间需保持 WSL 发行版运行。WSL 退出或挂载命名空间变化后，先按原实例登记、backing 文件身份和容器引用核对存储——目录存在不代表专用文件系统仍挂载，切勿直接另建覆盖原记录。存储维护首次生成的记录为 `<storage_id>.<phase>.json`，重复执行会追加唯一后缀并保留原记录，每次以命令实际返回的回执为准。

前后端构建在断网沙箱内执行，使用预设配方、锁文件、`linux/amd64` 工具链、已校验离线下载物和私有可写缓存。`BuildRun` 保存 `frontend`、`backend`、`postgres` 三个角色的归档，并分别记录内容校验、执行终态和加载身份。在 Docker 29 containerd 环境下，实际 image ID 为 manifest digest，OCI config digest 单独记录。运行环境直接使用构建产物镜像，不把源码交给目标主机临时构建。

### 4.1 离线依赖种子准备

启动工程 worker 前，在 WSL 以本机 `cloudhelm` 用户（UID 1000）执行以下命令。该入口仅用于准备示例便签项目的离线依赖，不接受自定义下载源、工具命令或目标目录，也不经 HTTP 开放；不读取供应商或应用配置，输出只包含无秘密的内容标识、摘要、数量、字节数和复用状态。

```bash
cd /mnt/e/Project/CloudHelm
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance prepare
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance verify
```

`prepare` 可在全新环境直接运行：npm 只从锁文件指定的 `registry.npmjs.org` 匿名 HTTPS 下载，Python/uv 只从预设的 `files.pythonhosted.org` wheel 地址下载，拒绝重定向并校验大小、超时和摘要。下载完先在只读暂存区校验，通过后再原子发布到目标路径；重复运行会校验并复用，不重复下载。若已有目录内容损坏，命令直接拒绝而不会自动覆盖，需维护者先核对引用再处置。

| 注册引用 | 存储路径与内容标识 | 大小与数量上限 |
|---|---|---|
| `reference-notes-npm-r1` | `/home/cloudhelm/.local/state/cloudhelm/engineering-seeds/npm/<npm_seed_id(NpmDownloadSpec)>`（绑定项目 `reference-notes`、信任域 `controlled-development`、锁文件、平台及 npm 安装参数） | 119 个 tarball、122 个文件；tarball 总计 ≤ 256MiB，另含输入文件及 ≤ 1MiB 清单 |
| `reference-notes-python-r1` | `/home/cloudhelm/.local/state/cloudhelm/python-dependency-seeds/<PythonDependencyInput.cache_key>`（绑定项目/信任域、Python/uv、基础镜像及锁文件） | ≤ 32 个依赖 wheel，单文件 ≤ 64MiB，含 uv 的最终种子 ≤ 256MiB；仅允许 wheel |

上述为下载和内容大小的逻辑上限，不是物理磁盘配额；构建副本的实际磁盘占用仍由开发存储配额管理。种子准备不会清理旧缓存、运行记录或 backing 文件；下载中断遗留的临时目录需按原引用核对，不要直接清空整个目录。

构建按种子标识直接只读校验，不扫描 `npm-check-*`，不触发准备命令，缺失或损坏时也不会联网。种子复制到开发存储后会再次验证，构建会记录实际副本的清单摘要。npm 清单的生成时间可以不同，但锁文件、逐包来源/内容及其他清单字段必须一致，旧副本保持原样。Python 种子路径和内容键沿用同一规则。

`verify` 只做只读检查，不创建目录也不下载：npm 缺失返回 `engineering_npm_seed_unavailable`，校验失败返回 `engineering_npm_seed_invalid`；Python 缺失返回 `python_dependency_seed_unavailable`，损坏返回既有内容/超限错误或 `python_dependency_seed_invalid`。

### 4.2 Python wheel 离线清单

支持的构建组合为 `linux/amd64`、CPython `3.12.13`、uv `0.11.29` 和指定 Python 基础镜像。依赖闭包与 wheel 兼容性已由该版本 uv 离线解析、实装并核对安装后的 distribution 清单，运行时不再维护手写的依赖遍历、marker、ABI 或 manylinux 过滤规则。

`infra/p1/reference-build/python-wheels.linux-amd64.r1.json` 锁定了 20 个 wheel 的名称、版本、文件名、公开来源、SHA-256 和大小，并绑定项目、锁文件、Python pin 摘要、平台、解释器、uv、基础镜像及安装参数。`python_dependencies.wheel_plan()` 读取并校验源码内嵌的清单摘要和全部输入标识，返回原字段与顺序；缺失、损坏或标识不符直接拒绝。种子准备、构建、安装核验和 Workspace 快照共用这份清单，构建不临时生成清单或联网补包。

`uv export --format requirements-txt` 可用来复核依赖声明与 marker，但输出包含 Windows 条件项且不含具体 wheel 文件选择，不能直接当作 wheel 清单。变更锁文件、平台或工具链时，维护者需用目标工具链重新解析、安装并核对 wheel 来源/摘要/大小与实际安装集合，再更新清单版本及源码摘要。

原始 `uv.lock` 保持不变。Linux 派生项目和 wheelhouse 离线锁配方仍由 uv 解析并核对安装集合；清单逐项等价时，原有种子内容键、manifest 字节和 Workspace 快照键均保持兼容。

### 4.3 前端基础镜像离线种子

在 WSL 以 `cloudhelm`（UID 1000）执行。先在维护用 Docker（`/var/run/docker.sock`，镜像存储需支持按平台导出并保留原 OCI 清单和 blob 字节）中预置 [Node 和 Nginx 镜像引用](../../services/dev-runner/frontend_images.py) 对应的 `linux/amd64` 镜像，镜像占用计入宿主容量预算。

```bash
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance prepare-frontend-images
.venv/bin/python -B -m services.dev-runner.engineering_seed_maintenance verify-frontend-images
```

首次准备会从 Docker Hub 读取两个镜像的原始 OCI 索引，并从本地预置镜像导出对应清单、配置和镜像层。脚本按预设 SHA-256 核对索引，确认唯一的 `linux/amd64` 清单、配置平台和镜像层后，按索引摘要发布到 `/home/cloudhelm/.local/state/cloudhelm/engineering-seeds/frontend-images/` 下的只读布局（原始索引保存在 `blobs/sha256/<索引摘要>`，`index.json` 只指向实际构建用的 amd64 清单）。

发布后可离线校验和复用，损坏直接拒绝且不自动覆盖。Worker 启动构建前会复核该布局：缺失返回 `frontend_base_seed_unavailable`，索引摘要不符返回 `frontend_base_index_digest_mismatch`。前端 BuildKit 以只读方式挂载该布局并按清单摘要读取，构建路径不再访问外部 Registry。BuildKit 工具镜像、后端与 PostgreSQL 镜像仍按各自入口准备。

冷启动安装可从可信本机镜像库导入 BuildKit、Python 和 PostgreSQL 镜像，按各自预设摘要校验原清单/索引与 `linux/amd64` 内容后再让引擎核对加载身份。维护者也可把原始 Python OCI 索引完整写入 UID 1000 的只读目录 `/home/cloudhelm/.local/state/cloudhelm/engineering-seeds/python-base-index/`（文件名为去掉 `sha256:` 的 `offline_images.SOURCE_DIGEST` 加 `.json`）：构建时会优先校验本地索引并选取唯一的 `linux/amd64` 清单，仅在文件缺失时查 Registry，文件不安全或摘要不符直接拒绝。

## 5. 定向开发验证

### 5.1 验证入口

当前保留 Git 文件视图、OCI 内容校验、数据库基础及示例项目 HTTP 检查，具体命令与范围见[日常定向检查](checks.md)；存储维护底层调用的 `probe_development_storage` 也继续保留。

早期的 `engineering_storage_fixture`、全链路工程脚本、可变环境全量测试、Task 控制与后端缓存重验脚本已从当前分支移除，[P1.2 退出摘要](../acceptance/p1/p1-2.md)保留了当时的结果和限制。如需复现，请从 Git 查询原始记录并[独立检出](p0-seams.md#取回历史脚本)。

### 5.2 可变开发环境行为

目前只开放 `notes-backend-dev-r1` 一种可变开发环境，包含指定版本的 Python/uv、离线依赖、只读动态挂载的 Workspace 源码、私有安装快照、Uvicorn reload 及独立 PostgreSQL 测试数据。源码仍经文件接口修改。

- `suspend`：停止后端服务，保留合成测试数据与依赖快照。
- `resume`：重新绑定当前源码修订并探活（锁文件变更会使旧私有安装快照失效）。对仍在运行的环境执行 `resume` 时，先确认旧后端已停，再准备依赖、重启并探活，身份一致的 PostgreSQL 可继续运行以保留数据；休眠后的 `resume` 按原 `prepare` 身份找回资源并重新加锁。依赖准备或停止确认失败时不会标为 `ready`，需按原操作 ID 查询原因和物理状态。
- `reset-data`：请求须传入当前最新观测的 `expected_data_revision` 与 `expected_data_generation`，并用 `target_data_revision` 指定允许的目标修订。成功后重建目标数据，数据版本号（generation）只递增一次；同一操作 ID 重投会先查原结果，不会重复清空或重复递增。
- `dispose`：停止并核对运行资源，保留内容的磁盘占用单独记录。任何结果未明的操作一律按原操作 ID 查询。

Worker 正常关闭时会按已登记身份停掉其持有的开发服务并写入物理停止记录，但这不代替用户提交 `suspend`/`dispose`；库里的 `ready` 只是上次带时间戳的观测，worker 退出后需由用户显式 `resume` 重新核验。异常退出后必须先按原操作 ID 和容器身份核对现状，不能凭内存里没记录就重建。当前入口尚未接入完整预览票据、用户访问流程或前端开发服务器。

### 5.3 已知限制

底层 Git 目前仅支持系统托管的 bare 仓库（managed bare）和独立工作文件，拒绝外部认证、LFS、submodule、完整 Git 权限模式和来源迁移。Git OID 与内容 SHA-256 分别保存，初始文件回执不代表可变工作区的最新状态。

工作区命令、候选提交、离线依赖与构建、`BuildRun` 记录，以及后续工作包的共享宿主资源、Release、远端交付、Windows Desktop 与独立 Runner 通道源码均已落地；完整独立部署、容量压测、整机重启与原生/人工验收的当前状态请以[支持矩阵](../acceptance/support-matrix.md)和 [PROJECT_PLAN](../../PROJECT_PLAN.md) 为准。
