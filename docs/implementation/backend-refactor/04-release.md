# 从源码到可部署版本

[返回总计划](README.md) · 前置 [LAY-04](03-layout.md) · 下一项 [AUTO-03](00-automation.md#auto-03)

目前构建、验证和创建 Release 全部绑在开发任务 `Task` 下面。哪怕项目里已经有现成可运行的代码、根本不需要 AI 开发，也绕不开创建任务这一步。本章把源码登记、独立构建、制品管理、发布验证和 Release 生成从 `Task` 中拆出来，让它们直接归属项目：无论代码来自 Agent 开发、人工提交还是已有仓库，都沿着同一条发布链路产出可跨环境复用的 Release；开发任务则继续按自己的合并和验收规则推进。

```text
Agent 提交  ─┐
人工提交    ─┼─→ SourceRevision（确定的源码版本）
已有仓库提交 ─┘          │
                         ↓
               独立构建（builds）
                         │
                         ↓
        制品管理（按内容摘要 + 存放位置 / 镜像仓库）
                         │
                         ↓
            发布验证（隔离运行与健康核对）
                         │
                         ↓
             Release（可跨环境部署的版本清单）
```

开发过程中尚未合入的改动由 `CandidateSnapshot` 单独记录，用于候选构建和集成验收；确认提交或合入后，再以 `SourceRevision` 进入上面的发布主链路。

## REL-01 分开登记仓库、源码版本和开发候选

前置：DEV-05、RUN-05、LAY-04。

**现在的问题**

原 `modules/projects/source_tables.py` 的 `project_git_sources`（阶段 4 已迁至[仓库表](../../../modules/repositories/tables.py)）以 `project_id` 为主键，一个项目只有一行，把仓库地址、凭据引用和最新提交全挤在一起。每次拉取都会直接覆盖 `latest_commit`：远端分支一旦往前走，后面很难说清某次构建到底用了哪个提交和子目录，也无法把已经登记的仓库提交和未合入的开发候选清楚分开。

**怎么改**

1. 把仓库配置、凭据引用、导入、拉取和推送逻辑迁入源码模块（[modules/repositories/](../../../modules/repositories/)）。用 `Repository` 保存仓库与凭据，项目侧只保存仓库绑定和源码子目录；把[导入和拉取](../../../modules/repositories/commands.py)路由从现行的 `/api/projects/{project_id}/git-source-imports`、`/git-source-fetches` 改为项目下的 `/repositories` 和 `/repositories/{repository_id}/fetches`，按项目检查仓库访问权限。
2. 在 [register_published_import](../../../modules/repositories/receipts.py) 登记导入结果前，用 [GitObjectStore.inspect_commit](../../../modules/workspaces/git_objects.py) 核对提交内容。把仓库、完整提交 ID、子目录、树 ID 和文件清单摘要写入只读的 `SourceRevision`，并保留对应的 Git 对象。对外查询统一返回 `source_revision_id`，分支只用来挑选新的提交版本。
3. 工作区从确定的 `SourceRevision` 创建，冻结后由 `CandidateSnapshot` 单独记录来源版本、父提交和未合入的候选内容；同步把[集成候选读取](../../../modules/integration/merge_builds.py)改成使用版本引用。哪怕文件内容碰巧一样，两边也保留各自的来源记录：直接构建只接受仓库登记过的 `SourceRevision`，不能把未合入的开发候选当成仓库提交拿去发布。
4. 让[导入检查](../../../modules/delivery/deployment_requirements.py)和发布共用同一个 Compose 编译器，直接返回[逐服务配置清单](08-deployment-config.md#discover)，把编译参数、隔离验证输入和上线运行配置区分开。导入和开发阶段先展示清单与提示，到 REL-02 按实际构建提交重新核对，REL-05 随 Release 保存最终声明；配置声明有变化时列出受影响的服务。

**怎么验证**

- 已有 [Git 文件读取检查](../../../tests/contracts/workspace_git.py) 覆盖裸仓库与子目录读取，可以直接复用。
- 重点验证：登记提交后让远端分支继续前进，按旧 `source_revision_id` 仍能读到原文件；跨项目引用其他项目的仓库或版本会被拒绝；未合入的 `CandidateSnapshot` 不能冒充仓库提交走直接发布。
- 中断恢复：导入中途断线时，按原操作 ID 核对仓库状态和登记记录；内容对不上就保留上一次可用版本，不留下半截数据。

## REL-02 从交付模块拆出独立构建

前置：REL-01。

**现在的问题**

原 `modules/delivery/tables.py` 的 `build_runs`（阶段 4 已迁入[构建表](../../../modules/builds/tables.py)）把 `task_id`、任务版本、控制版本和输入集合全设成了非空字段，并挂着指向 `tasks` 和 `task_inputs` 的外键；原 `modules/delivery/commands.py` 的 [accept_build](../../../modules/builds/commands.py) 受理构建时第一步也是先锁 `Task`。这导致已有代码想跳过开发任务直接构建时根本无路可走。

**怎么改**

1. 把 [accept_build](../../../modules/builds/commands.py)、[build_runs](../../../modules/builds/tables.py)、构建查询、结果登记和 [build 工作流](../../../modules/builds/workflows.py) 从交付模块拆出，归入独立的构建模块。
2. 改写 [RequestBuildRequest](../../../packages/contracts/releases/build_requests.py) 以及 [BuildFixedInputs、BuildRunRecord](../../../packages/contracts/releases/build_records.py)，按来源明确区分 `SourceRevision`（直接提交）和 `CandidateSnapshot`（开发候选）。把任务版本、控制版本和输入状态收进任务来源字段，移除构建表对任务及任务输入的必填外键。
3. 把[构建接口](../../../services/hub-api/routes_engineering.py)从 `/api/tasks/{task_id}/builds` 换为项目下的 `POST /api/projects/{project_id}/builds` 和 `GET /api/projects/{project_id}/builds/{operation_id}`。服务端按指定源码解析构建定义，锁定配方、依赖、平台、编译参数和输出服务角色；校验权限与预算后，在同一个事务里写入构建记录、事件并向 DBOS 入队。开发任务和合并流程也改调这个入口，继续检查任务是否取消或输入有没有变化。
4. 改写 [execute_build](../../../services/hub-worker/engineering_build.py) 的授权与读取逻辑：直接构建按 `SourceRevision` 读文件，候选构建按 `CandidateSnapshot` 读文件。用构建操作 ID 申请沙箱和资源，按目标平台和归档库选择 Runner，并同步更新 Runner 的请求、停止、查询与恢复流程。执行前再次检查权限和资源，构建完成后分别登记内容校验结果和实际执行结果。

**怎么验证**

- 正常场景：在没有任何开发任务的空项目里登记提交并发起构建，收到 `202` 后按 `operation_id` 查询直到成功，确认全程没有创建 `Task`、`AgentRun` 或发起模型请求；同时确认开发任务和合并流程共用该入口时，仍能拦住已取消或输入已变更的任务。
- 中断恢复：模拟构建途中 Worker 崩溃，或归档已经写盘但 Hub 尚未登记结果。恢复后按原操作 ID 向 Runner 查询并核实归档再补登记；只要 Runner 侧结果尚未确认，就继续保留资源占用，不重复启动第二次构建。

## REL-03 按内容登记制品，单独管理存放位置

前置：REL-02。

**现在的问题**

当前代码把“制品本身是什么”和“制品存在哪台机器的哪个归档库”混在一起。[check_target_archive](../../../modules/delivery/target_build.py) 只沿单条归档路径判断，既不好表达同一份镜像存放在多个归档库，也没有把镜像仓库拉取回来的镜像统一纳入内容校验与位置管理。

**怎么改**

1. 从原 `modules/delivery/receipts.py` 的 `verify_build_content` 和 `verify_node_content` 提取统一的[制品登记操作](../../../modules/artifacts/registry_store.py)。沿用 [ArtifactContent](../../../packages/contracts/releases/artifacts.py) 和 [ArtifactStore.publish](../../../modules/artifacts/content_store.py)，以 OCI 归档摘要唯一标识制品内容，保存大小、平台、清单、配置和各层摘要。构建记录另外保存服务角色到制品内容的映射，多个服务可以共用同一份归档，执行结果继续由构建模块登记。
2. 新增 `ArtifactLocation` 记录某份内容存放在哪个归档库、存储标识以及最近一次核验状态。按项目权限查询目标安装可读的位置，结合 RUN-04 登记的宿主与归档库关系决定同机读取还是跨机传输。把 [check_target_archive](../../../modules/delivery/target_build.py) 改成按副本位置判断，三端拉取制品时依然核对来源 Runner、归档库 ID、制品 ID 和内容摘要。
3. [RegistryImageSource](../../../packages/contracts/releases/registry.py) 只描述镜像仓库中的原始镜像来源。必须由 [download_registry_image](../../../modules/delivery/registry.py) 按摘要拉回并核对平台、清单、配置、各层及目标归档摘要后，才能登记为有效制品。仅有镜像标签、仓库地址或者远端查询成功，都不能标成已验证制品。

**怎么验证**

- 已有 [OCI 内容检查](../../../tests/contracts/artifact_content.py) 和 [同机交接检查](../../../tests/integration/delivery/node_artifact_handoff.py) 可直接复用。
- 重点验证：同一份制品存放在两个归档库时的读取选择、目标平台不匹配被拒绝、从镜像仓库按摘要拉回并核验登记，以及仅凭标签或未校验来源被拒绝。
- 损坏与恢复：人为损坏其中一个副本后，停用坏副本并自动切到另一个可读副本重新核验；全部副本都损坏时，清楚报出缺失的服务角色和制品摘要。

## REL-04 分开集成验收与发布验证

前置：REL-03。

**现在的问题**

集成验收和发布验证现在仍然耦合在一起：公开接口挂在 `/api/tasks/{task_id}/release-validations` 下，[product_checks.py](../../../modules/integration/product_checks.py) 的提交模型仍带任务上下文，还没有拆出独立的发布验证模型和项目级入口。

同时，测试输入和上线配置没有彻底隔开。[deployment_prepare.py](../../../modules/delivery/deployment_prepare.py) 在首次部署遇到缺参数时，会直接从 `verification_configuration` 取值——结果发布验证里自动生成的测试值（比如 `http://validation.internal`）会悄悄流进正式环境。

**怎么改**

1. 拆清 [start_check](../../../modules/integration/product_checks.py) 和 [execute_check](../../../modules/integration/check_execution.py) 的职责：集成模块只负责开发候选、合并结果和最终验收报告。任务来源必须经过 [require_merged_report 或 require_merged_build](../../../modules/integration/merge_validity.py) 核对；直接提交则运行项目指定的独立验收脚本，针对同一版本和构建记录必检项、测试环境和结论。只有验收策略为 `none` 时才用成功构建作为验收依据，但仍要实际运行制品做发布验证。
2. 把 [validate_release](../../../modules/releases/validation.py)（原 `modules/delivery/release_validation.py`）移入发布模块，接口从 `/api/tasks/{task_id}/release-validations` 换为 `POST /api/projects/{project_id}/release-validations`，接收构建 ID、明确来源类型和验收引用，按操作 ID 查询 `ReleaseValidation`。验证时沿用 RUN-02 的验证操作申请隔离资源，实际加载归档、按需执行迁移和后置检查、验证服务健康和资源回收，并记录制品与验证配置摘要。
3. 调整 [check_release_human](../../../modules/releases/human.py)（原 `modules/delivery/release_human.py`）和 [报告失效处理](../../../modules/integration/validity.py)：策略要求人工测试时，必须由有权限的用户针对当前输入提交 `passed`（策略允许跳过时才接受 `skipped`），最新结论待定或失败就阻止发布。只要源码输入、环境或验收依据变化，或人工结论被撤销，原有结果自动失效。
4. 把测试输入与上线配置彻底分开：`verification_configuration` 只记录这次发布验证使用的隔离样本（包括测试证书、临时数据库连接或结构化文件）。删除 [deployment_prepare.py](../../../modules/delivery/deployment_prepare.py) 首次部署缺参数时从 `verification_configuration` 借值的逻辑。

**怎么验证**

- 正常场景：分别对直接提交构建和任务合入构建调用 `POST /api/projects/{project_id}/release-validations`，确认按来源类型正确验证；准备一个没有默认值的必填地址配置项，验证阶段用隔离样本顺利通过，首次部署到目标环境时依然提示缺少该配置项，测试地址不会流进部署计划。
- 拒绝与恢复：分别验证缺少必检项、人工测试结论被撤销、`none` 模式下实际运行失败三种情况都会被拒绝。验证中途中断后，先确认原隔离实例已经停止、资源完成回收，再重新验证。

## REL-05 让 Release 独立于开发任务

前置：REL-04。

**现在的问题**

现行 `POST /api/projects/{project_id}/releases` 需要调用方传入 `build_operation_id` 和一组 `verification_refs`，而且大量下游代码把 `release.task_id` 当成必填字段去反查原任务，非任务来源的 Release 在多个入口根本跑不通。

此外，部署失败触发返工时还没有把“缺环境配置”“节点/容量异常”和“仓库代码问题”清晰分流，容易一股脑把所有失败都转成开发返工任务。

**怎么改**

1. 把 [create_release](../../../modules/releases/commands.py)（原 `modules/delivery/release_commands.py`）和版本读写移入发布模块。项目下的 `POST /api/projects/{project_id}/releases` 改为接收验证记录 ID，由服务端重新核对构建、验收、人工结论和运行验证，在同一短事务内写入 Release 和事件。在 [ReleaseManifest](../../../packages/contracts/deployments/records.py) 中锁定源码版本、构建变体、制品摘要、参数化运行配置、Schema、迁移脚本和验证依据，将任务改为可选来源；制品存放位置和目标环境参数分别另查。
2. 给部署流程提供两项查询：发布模块按项目和版本返回清单摘要、是否有效及失效原因；制品模块按目标安装和平台返回各服务可用的制品读取路径。[创建计划](../../../modules/delivery/deployment_planning.py)、[审批前检查](../../../modules/delivery/deployment_control.py)和[逐步签发许可](../../../modules/delivery/remote_permits.py)每次都重新核对 Release 是否有效。Release 或其验证依据一旦被撤销，立刻停止签发新许可，并核对已经跑起来的步骤。制品存放位置变化不修改 Release，但如果改变了已审批计划的制品来源，就重新规划并审批。
3. 让[自动发布策略](../../../modules/delivery/autopilot_handlers.py)和手动发布共用同一套验证与创建命令，按相同发布输入去重。同步去掉所有把 `release.task_id` 当必填字段查原任务的依赖，涉及 [ReleaseManifest](../../../packages/contracts/deployments/records.py)、[deployment_queries.py](../../../modules/delivery/deployment_queries.py)、[inbox.py](../../../modules/queries/inbox.py)（原 `modules/sync/inbox_queries.py`）、[backmerge_queries.py](../../../modules/operations/backmerge_queries.py)、[delete_commands.py](../../../modules/collaboration/delete_commands.py)、[deployment_rework.py](../../../modules/delivery/deployment_rework.py)、[investigation.py](../../../modules/operations/investigation.py)、[repair_live.py](../../../modules/operations/repair_live.py) 以及 Desktop 版本列表，统一直接读取 Release 的源码和验证依据。
4. 理顺 [deployment_rework.py](../../../modules/delivery/deployment_rework.py) 的失败诊断和分流（审批 `operation_id` 解析已在阶段 0 修复）：由部署模块提供计划、审批操作 ID 和失败步骤，开发模块接收修复请求。按问题原因清晰分流：缺少环境配置转到[原环境的配置待办](08-deployment-config.md#resume)，节点异常或容量不足交给维护入口，只有确认需要修改仓库代码或运行声明时才按策略发起开发返工；同一计划如果已有未取消的返工任务，直接返回原任务。

**怎么验证**

- 正常场景：用没有关联任何开发任务的提交生成 Release，跨两个环境制定部署计划，并确认版本列表、收件箱、删除检查、故障调查和线上修复都能正常工作；自动策略和手动操作重复提交相同发布输入时，只产生一版 Release。
- 异常与分流验证：审批通过后撤销 Release 对应的验证证据，确认下一步许可立刻被阻止；对已审批且执行失败的计划触发返工诊断，确认能按配置缺项、节点/容量问题、代码问题准确分流，且同一计划重复触发时返回原返工任务；创建 Release 时响应丢失先查原命令和版本，不重复创建；缺失制品副本修复后，重新核对目标环境可达性再继续部署。
