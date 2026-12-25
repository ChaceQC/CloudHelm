# 从源码到可部署版本

[返回总计划](README.md)

本提案以 `830f893` 为准，尚未实施。项目成员可从已登记的提交构建、验收、验证并创建 Release，无需 Task、工作区或模型调用。开发任务仍须满足合并与验收规则。

每步都在同一版中替换相关表、初装 SQL、请求和响应模型、OpenAPI、调用端及工作流注册，删除旧入口和旧模型。用空库安装，不升级旧库、不双写。切换前停止派发并核对在途操作，回退时整组恢复原版组件和原隔离数据。下列已有检查需按新接口调整，新增场景均待实施。

## REL-01 分开登记仓库、源码版本和开发候选

前置为 DEV-05 和 RUN-05。

1. [project_git_sources](../../../modules/projects/source_tables.py) 以项目 ID 为主键，仓库配置和最新提交存在同一行。将仓库、凭据引用、导入、拉取和推送迁入源码模块。用 `Repository` 保存仓库信息，项目保存仓库绑定及源码子目录。把 [导入和拉取](../../../modules/projects/source_commands.py) 改为项目下的 `/repositories` 和 `/repositories/{repository_id}/fetches`，按项目检查仓库访问权限。
2. 在 [register_published_import](../../../modules/projects/source_receipts.py) 登记结果前，用 [GitObjectStore.inspect_commit](../../../modules/workspaces/git_objects.py) 核对提交。将仓库、完整提交 ID、子目录、树 ID 和文件清单摘要写入只读的 `SourceRevision`，保留对应 Git 对象。版本查询返回 `source_revision_id`，分支只用于选取新版本。
3. 工作区从版本创建，冻结后由 `CandidateSnapshot` 记录来源版本、父提交和候选内容。[集成候选读取](../../../modules/integration/merge_builds.py) 同步改用版本引用。即便文件相同也保留各自来源。直接构建只接受仓库登记的版本，调用方不能把未合并候选改报为仓库提交。
4. 从[导入检查](../../../modules/delivery/deployment_requirements.py)和发布共用的编译器返回[逐服务配置清单](07-deployment-config.md#discover)。区分编译参数、隔离验证输入和部署时才需要的值。导入和开发期间只给出建议，REL-02 按实际构建提交复核，REL-05 随 Release 保存最终声明。声明变更时列出受影响的服务。

**验收与恢复**　已有 [Git 文件读取检查](../../../scripts/p1/check_workspace_git.py) 覆盖裸仓库和子目录。新增分支前移后仍读到原文件、跨项目引用被拒的检查。导入中断时按原操作 ID 核对仓库和登记记录，内容不符时保留上次可用版本。

## REL-02 从交付模块拆出独立构建

前置为 REL-01。

1. 将 [accept_build](../../../modules/delivery/commands.py)、[build_runs](../../../modules/delivery/tables.py)、查询、结果登记和 [build 工作流](../../../modules/delivery/workflows.py) 移入构建模块。改写 `RequestBuildRequest`、`BuildFixedInputs` 和 [BuildRunRecord](../../../packages/contracts/p1/build_records.py)，按来源选择版本或候选。把任务版本、控制版本和输入有效性放到任务来源中，移除构建表对任务及任务输入的必填外键。
2. 将 [任务构建接口](../../../services/hub-api/routes_engineering.py) 换为 `POST /api/projects/{project_id}/builds`，按 `GET /api/projects/{project_id}/builds/{operation_id}` 查询。服务端从指定内容解析构建定义，锁定配方、依赖、平台、编译参数和输出角色。检查权限与预算后，在一个事务内保存构建、事件并向 DBOS 入队。任务与合并流程也调用此入口，继续检查取消和输入变更。
3. 改写 [execute_build](../../../services/hub-worker/engineering_build.py) 的授权和取件逻辑，直接构建按版本读文件，候选构建按冻结记录读文件。用构建操作 ID 申请沙箱和资源，按平台及归档库选择 Runner。同步修改 Runner 请求、停止、查询和恢复流程。执行前重查授权与资源，分别登记内容校验和实际执行结果。

**验收与恢复**　沿用 [Worker 中断演练](../../../scripts/p4_build_resume.py) 的中断点。新增检查，在空项目登记提交并构建，收到 `202` 后查询至成功，确认没有 Task、AgentRun 和模型请求。若归档已写盘但 Hub 未登记，按原操作 ID 查询 Runner 并核实后补登记，结果不明时保留占用，不重复构建。

## REL-03 按内容登记制品，单独管理存放位置

前置为 REL-02。

1. 从 [verify_build_content 和 verify_node_content](../../../modules/delivery/receipts.py) 提取统一的制品登记操作。沿用 [ArtifactContent](../../../packages/contracts/p1/build_artifacts.py) 和 [ArtifactStore.publish](../../../modules/artifacts/content_store.py)，以 OCI 归档摘要标识内容，保存大小、平台、清单、配置及各层摘要。构建另存服务角色到内容的对应关系，多个角色可以共用一份归档，执行结果仍由构建模块登记。
2. 用 `ArtifactLocation` 记录内容、归档库、存储标识及最近核验结果。按项目授权查询目标安装可读的位置，结合 RUN-04 登记的宿主和归档库关系判断同机读取或传输路径。将 [check_target_archive](../../../modules/delivery/target_build.py) 的位置判断改为查询副本，取件时仍核对来源 Runner、库 ID、制品 ID 和摘要。同步更新三端取件协议。
3. `RegistryImageSource` 只描述镜像仓库来源。由 [download_registry_image](../../../modules/delivery/registry.py) 按摘要取回并核对平台、清单、配置、各层及目标归档摘要后登记。仅有标签、仓库地址或远端查询成功时不能标为已验证制品。

**验收与恢复**　已有 [OCI 内容检查](../../../scripts/p1/check_artifact_content.py) 和 [同机交接检查](../../../scripts/p4_node_artifact_check.py)。新增同内容两处存放、错误平台和归档损坏场景。停用损坏的副本，从可读副本恢复并复核，全部不可读时报告缺失的服务和摘要。

## REL-04 分开集成验收与发布验证

前置为 REL-03。

1. 拆开 [start_check](../../../modules/integration/product_checks.py) 和 [execute_check](../../../modules/integration/check_execution.py)。集成模块负责候选、合并结果和最终验收报告。任务来源须经 [require_merged_report 或 require_merged_build](../../../modules/integration/merge_validity.py) 核对。直接提交由项目指定独立维护的验收脚本，针对同一版本和构建记录必检项、环境和结果。仅当策略为 `none` 时可用成功构建作为验收依据，仍须验证制品运行情况。
2. 将 [validate_release](../../../modules/delivery/release_validation.py) 移入发布模块，用`POST /api/projects/{project_id}/release-validations` 接收构建 ID 和验收引用，按操作 ID 查询 `ReleaseValidation`。用来源类型取代报告 ID 前缀判断。沿用 RUN-02 的验证操作申请隔离资源，实际加载归档，按需执行迁移与后置检查，检查服务健康和资源回收，记录制品及验证配置摘要。
3. 调整 [人工结论检查](../../../modules/delivery/release_human.py) 和 [报告失效处理](../../../modules/integration/validity.py)。策略要求人工测试时，由有权限的用户对当前输入提交 `passed`，允许跳过时可提交 `skipped`。最新测试待定或失败时阻止发布。输入、环境或验收依据变更及结论撤销后，旧结果失效。
4. `verification_configuration` 只记录本次验证输入。需要证书、数据库连接或结构化文件时，使用符合应用要求的隔离样本。删除[部署准备](../../../modules/delivery/deployment_prepare.py)从验证参数取上线默认值的分支。用一个没有默认值的必填地址核对，验证可以完成，首次上线仍应提示配置。

**验收与恢复**　[旧发布演练](../../../scripts/p4_release.py)依赖已移除的参考资产，仅参考其归档运行核对方法。新增缺必检项、人工结论撤销和 `none` 模式运行失败的拒绝用例。中断后核对原实例是否停止，确认资源回收再重验。外部 CI 导入留作后续选项，绿色状态不能代替验收。

## REL-05 让 Release 可独立用于部署

前置为 REL-04。

1. 将 [create_release](../../../modules/delivery/release_commands.py) 和版本读写移入发布模块。项目下的 `POST /releases` 接收验证记录 ID，由服务端复核构建、验收、人工结论及运行验证，在同一短事务内写入版本与事件。[ReleaseManifest](../../../packages/contracts/p1/delivery_records.py) 锁定源码、构建变体、制品、参数化运行配置、Schema、迁移脚本和验证依据。任务只作可选来源，存放位置与目标环境参数另查。
2. 给部署提供两项查询。发布模块按项目和版本返回清单摘要、有效性及失效原因，制品模块按目标安装和平台返回各服务可用的取件路径。[建计划](../../../modules/delivery/deployment_planning.py)、[审批前检查](../../../modules/delivery/deployment_control.py) 和 [逐步签发许可](../../../modules/delivery/remote_permits.py) 都复核适用条件。撤销后停止签发新许可，核对已执行步骤。位置变化不改版本，若改变获批计划的取件输入则重新规划审批。
3. [自动策略](../../../modules/delivery/autopilot_handlers.py)和手动操作共用验证及创建命令，按相同发布输入去重。同步调整版本列表、收件箱、Desktop、[部署返工](../../../modules/delivery/deployment_rework.py)、[故障调查](../../../modules/operations/investigation.py)和[线上修复](../../../modules/operations/repair_live.py)。这些调用方直接使用 Release 的源码和验证依据，移除从 `release.task_id` 查原任务声明的依赖。
4. 部署返工由部署模块提供计划、审批对应的操作和失败步骤，开发模块接收修复请求。通过审批模型读取 `operation_id`，移除在审批表顶层取该列的代码。[故障分类](../../../modules/delivery/deployment_rework.py)区分环境缺值、运行声明错误和代码错误。缺值转[原环境的配置待办](07-deployment-config.md#resume)，节点和容量问题交给维护入口，只有确需修改仓库时才按策略发起开发。请求相同且已有返工任务时返回原任务。

**验收与恢复**　[旧自动发布检查](../../../scripts/p6_autopilot_release_check.py)依赖已移除的参考项目入口，按 [CUT-01](06-integration.md#cut-01) 另备输入，并参考[许可演练](../../../scripts/p4_permits.py)。新增无任务版本跨环境制定计划、自动与手动重复提交只产生一版、审批后撤销阻止下一步的检查。响应丢失时先查原命令和版本，缺失副本修复后再核对可达性。
