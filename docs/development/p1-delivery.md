# 归档 Release、环境配置与部署计划

先按 [Hub 开发说明](p1-hub.md) 在 WSL 建好当前版开发库和角色，再接 Remote Agent。本文说明 Hub 与执行端的归档交付操作。

正式验收报告的有效性按 [P2.2-02](p2-verification.md) 检查。历史报告和旧 Release 不会自动通过当前版本校验，只跑 HTTP 接口测试也不能替代制品运行验证。

## 1. 当前支持范围

导入项目后先[检查部署要求](p1-engineering.md#检查已登记提交的部署要求)。Linux amd64 归档交付统一使用单一变体 `compose-archive-linux-amd64-r1`、Compose 契约 `cloudhelm.p1.compose-r2` 和构建定义 `p1-build-definition-r5`，覆盖单服务静态站点、多服务无库项目（含 Node 双服务、纯 API）和带线性 Alembic 迁移的 PostgreSQL 项目。

每个服务记录归档 SHA-256、OCI manifest digest 和 config digest / image ID。部署使用由 `installation_id` 生成的命名空间和专属本地标签，强制 `pull: never` 且禁止现场 `build`。一台执行器同一时间只支持一个应用入口。认证通道、目标账本和逐步许可见 [Remote Agent 说明](p1-remote-agent.md)。

远端交付按[独立 Runner 说明](p1-independent-runner.md)配置目标机构建。Release 带有 `node_runner_id` 时，审批前检查显示原构建节点和已登记的归档大小。Hub 不读取节点文件。获批后 Remote Agent 核对同机归档和实际加载的镜像。若原镜像丢失，先按[备份说明](p4-backup.md)找回同一摘要的副本。新构建需要重新验收并创建新的 Release。

## 2. Release 的前提

先向 `POST /api/projects/{project_id}/release-validations` 提交 `build_operation_id`、`report_id` 和 `expected_project_revision`。项目采用无独立验收模式时，`report_id` 填 `null`。发布验证由项目管理，需 `project.manage`、`resource.read` 和 `fact.archive`。它直接申请资源，来源任务只用于核对构建和合入记录。

收到 `202` 后，用 `GET /api/projects/{project_id}/operations/{operation_id}` 查询状态。要取创建 Release 的输入，用 `GET /api/projects/{project_id}/release-validations/{subject_id}` 查 `run.release_request`。有报告时 `subject_id` 使用报告 ID，无报告时使用构建操作 ID。

调用 `POST /api/projects/{project_id}/releases` 需 `project.manage` 权限和 `Idempotency-Key`，请求字段如下：

| 字段 | 说明与校验规则 |
|---|---|
| `build_operation_id` | 成功的 `BuildRun`，其内容核验和构建记录仍在有效期内 |
| `variant_digest` | 由 `modules.delivery.release_recipe.variant_digest(record)` 计算，锁定构建定义与交付配方，不能通过运行配置换编译变体 |
| `verification_refs` | 已登记且有效的独立验证记录引用（拒绝 `protocol_validation` 模拟来源） |
| `verification_configuration` | 制品运行验证时用的参数、密钥引用和配置文件引用。首次部署前请按第 3 节核对参数来源 |

建 Release 要有已合入提交的独立验收报告，以及同一构建的运行验证记录，后者的 `check_ids` 含 `artifact_runtime`。内部验证服务登记的 `EvidenceMetadata.fact_digest` 必须等于 `runtime_verification_digest(record, artifacts, verification_configuration)`，把 `BuildRun`、输入、各服务归档、镜像身份、运行规格和测试配置绑定在一起。

校验时会核对输入集、候选 commit、验收资产和关联关系；策略要求人工测试时按策略核对，Agent 不能代填人工结论。公开 API 不开放直接把验证结果改成 `passed` 的开关。

便签项目的构建会锁定每个 Alembic 迁移脚本的路径、摘要、`revision` 和 `down_revision`。生成计划和审批时校验目标已应用链是 Release 迁移链的前缀，再推导唯一目标版本。远端执行时读目标库实际 `alembic_version` 增量升级，拒绝多头、断链和分支。缺少迁移链声明的旧便签 Release 需要重新构建。

## 3. 环境、配置与计划

**首次部署请核对实际运行参数。** 当前 `prepare-deployment` 在没有历史配置、请求值和声明默认值时，可能采用发布验证用的普通参数，例如测试服务地址。即使未提示缺项，也请在批准前检查选中的 Release 和计划详情中的 `plan.value.normalized_spec.services`。需要更正时，在准备请求的 `parameters` 中填写目标环境的普通参数，使用新的命令键重新生成计划。密钥只通过专用接口提交，计划使用版本引用。

以下路径均带前缀 `/api/projects/{project_id}`。创建环境、配置修订、计划和审批等命令要传 `Idempotency-Key`。密钥和文件上传会各自创建版本，响应丢失时先查版本列表。

| 方法与路径 | 用途 |
|---|---|
| `GET /deliveries/{delivery_id}` | 查询一次需求的开发结果、发布验证、各环境部署进度和相关故障，需 `resource.read` 和 `operation.query` |
| `GET /environments/{binding_id}/preauthorization` | 读取当前预授权。未设置过时 `revision` 为 0 |
| `POST /environments/{binding_id}/preauthorization` | 带 `expected_revision` 设置或修改授权，传 `scope: null` 撤销 |
| `POST /environments` | 在已登记的目标和安装上建逻辑环境，返回 `binding_id` |
| `GET /environments/{binding_id}` | 查环境绑定、命名空间、期望与配置修订号、当前 active Operation、最近节点观测和起始状态摘要 |
| `POST /environments/{binding_id}/configurations` | 建新配置版本，验 `expected_config_revision`，不覆写旧版本 |
| `GET /environment-configurations/{config_id}` | 查单条配置版本 |
| `POST /environments/{binding_id}/secrets` | 新增或轮换环境密钥版本（`kind: "env"` 传 `value`，`kind: "file"` 传 `content_base64`，≤ 256 KiB，不回显明文） |
| `GET /environments/{binding_id}/secrets` | 列出该环境在 Hub 托管的密钥元数据与版本号 |
| `POST /environments/{binding_id}/secrets/{secret_version_id}/revoke` | 撤销指定版本的环境密钥 |
| `POST /environments/{binding_id}/config-files` | 上传或更新非机密环境配置文件版本（UTF-8 ≤ 64 KiB） |
| `GET /environments/{binding_id}/config-files` | 列出该环境的配置文件版本及内容 |
| `POST /environments/{binding_id}/prepare-deployment` | 根据 Release 和节点上报准备配置、生成或复用计划，返回审批前检查结果 |
| `POST /environments/{binding_id}/deployment-plans` | 绑定 Release、配置与目标起始状态，建只读部署计划 |
| `GET /deployment-plans/{plan_id}` | 查完整计划、批准记录、Operation 和等待状态 |
| `GET /deployment-operations/{operation_id}` | 按原操作 ID 查每个步骤的结果、停止进度、最近现场和可选恢复版本 |
| `GET /deployment-plans/{plan_id}/readiness` | 批准前检查归档、目标机与资源，需 `deployment.approve` 权限 |
| `POST /deployment-plans/{plan_id}/approvals` | 由审批人核对 `plan_digest` 和有效期后批准计划 |
| `POST /deployment-plans/{plan_id}/preflight` | 批准后按 `plan_digest` 重新检查启动条件，需 `deployment.approve` 权限 |
| `POST /deployment-operations/{operation_id}/cancel` | 需要 `deployment.approve` 权限，提交原 `plan_digest` 和 `expected_control_revision`。收到 202 后按原操作 ID 查询停止进度 |
| `POST /deployment-plans/{plan_id}/closeout` | 核对原计划和执行器清理记录，确认保留原状态并解除占用 |
| `GET /releases/{release_id}` | 查完整的只读 Release Manifest |

Hub 使用独立的 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE` 加密环境密钥（`cloudhelm.sh up` 自动在实例 `secrets/delivery_secret_key` 生成 `0600` 文件并传给 `hub-api`、`hub-worker` 和 `remote-http`）。部署期间，Remote Agent 凭有效步骤许可拉取计划绑定的内容。环境变量密钥进入对应服务的进程环境，机密文件和普通配置文件只读挂载。具体权限限制见[节点说明](p1-remote-agent.md#2-维护ssh-自动引导与重启后重新登记)。

建 Release、环境、配置和计划需 `project.manage`。逐次人工审批需 `deployment.approve`，审批人要保持原登录会话有效。

首装或升级在迁移前中断时，维护人员可先按 [Remote Agent 清理入口](p1-remote-agent.md#21-核对迁移前中断的首装和升级)在节点端永久作废原操作并上传清理记录。计划变为 `closeout_pending` 后，有 `deployment.approve` 权限的用户向 `/deployment-plans/{plan_id}/closeout` 提交 `Idempotency-Key`、计划摘要和清理记录摘要。

```json
{
  "plan_digest": "sha256:<原计划的64位摘要>",
  "receipt_digest": "sha256:<维护命令输出的64位回执摘要>"
}
```

成功后返回 `closed / deployment_closed_retained`，解除环境绑定锁、保留磁盘配额，原 `unknown` 步骤保持不变。升级中断时保留原 Release 与配置。同一 `Idempotency-Key` 重发返回上次结果，新键提交返回同一记录。已执行迁移或更新服务时，按[部署故障处理](p4-recovery.md)核对原操作。申请恢复时在创建计划的请求中传入 `recovery_of`，使用当前观测和可选的恢复版本，重新预检和审批。

为**观星手册**绑定环境并收到节点上报后，可以向 `prepare-deployment` 提交以下请求。示例给站点分配半核 CPU、256 MiB 内存、1 GiB 磁盘和 64 个进程名额。

```json
{
  "release_id": "<站点 Release ID>",
  "resources": {"cpu_millicores": 500, "memory_mib": 256, "disk_bytes": 1073741824, "pids": 64}
}
```

省略 `resources` 时，Hub 沿用环境的最新配置。首次部署可用项目设置中的 `delivery_policy.default_resources`。两处都没填时，接口返回 `outcome=config_needed` 和 `missing_resources=true`。按 `available_capacity` 选择额度，换一个命令键再提交。生成计划后检查 `readiness`。

SSH 安装的执行器还会核对专用 cgroup 和挂载盘的实际硬上限。安装时按应用所需的规模划分资源，计划配额要能覆盖这组硬上限。同一物理机可以登记多个安装，所有安装与 Runner 共用一个[宿主资源池](p1-resources.md)。

站点首装和升级依次执行 `artifact_prepare`、`runtime_input_check`、`service_update`、`health_verify`。只更新 `site`，数据库版本为 `null`。通过目标机回环入口连续检查首页、入口脚本 `/app.js`、版本脚本 `/edition.js` 和帮助页至少 30 秒。

升级要在原绑定上选择新 Release，核对起始版本后重新审批。更新单个容器时站点可能短暂中断。操作中断时先查原操作，确认已停止且运行输入检查成功后，再核对可选恢复版本。站点恢复计划只处理服务更新和健康验证。

为**Node 双服务**准备部署时同样不需要参数和数据库凭据。首装先等 API 的容器健康检查和 `/status` 通过，再启动入口。升级时核对 `service_update.order` 和 `downtime_services`。前者列出依赖顺序，后者只列需替换的服务。只改入口且 API 镜像和配置未变时，API 继续使用原容器。持续检查还会读取入口转发的 `/api/status`。

为**便签项目**手动建立配置时，`configuration` 使用以下 `ComposeEnvironmentConfig`。

```json
{
  "config_revision_id": "notes-test-config-1",
  "parameters": {"NGINX_WORKER_PROCESSES": "1"},
  "secret_refs": {
    "DATABASE_URL": "secret://test/database-url@v1",
    "POSTGRES_PASSWORD": "secret://test/postgres-password@v1"
  }
}
```

便签的运行参数只允许 `NGINX_WORKER_PROCESSES` 取 `1` 或 `2`。Hub 只存 `secret://...@vN` 引用。便签计划在运行输入检查与服务更新之间增加 `database_migrate`，共五步。迁移只跑制品内置脚本，结果不明先按原 `operation_id` 查，不自动回滚。

两种项目的配置都要符合 Release 声明。通过 `ResourceVector` 单独申报资源，不能超目标上限。运行参数不能改镜像、命令、端口、卷或网络。直接建计划时要传 Release ID、最新配置 ID、`expected_environment_revision`、`expected_state_digest` 和 `start_before`（未来 24 小时内）。登记目标时要标清 `oci_config` 或 `oci_manifest` 镜像模式。

## 4. 状态采集、批准与启动检查

维护角色通过 `collect_target_registration` / `register_target` 登记目标节点；节点状态由内部采集器或经过认证的 Remote Agent 账本上报，API 角色和公开请求都不能自带“目标为空”或能力声明。

编计划、审批和预检都要求节点有距今不超过 60 秒的核对观测。首次安装要确认目标没有残留服务、迁移记录和未登记资源。执行器须支持计划全部步骤，节点须有所需的密钥引用。更换目标、执行器、配置修订或起始版本后，原批准不能继续使用。遇到 `replan_required` 时核对原操作和现场，重新生成并审批计划。

预检不启停业务服务。若看到 `deployment_entry_port_conflict`，先按提示的端口核对占用者，等冲突解除且节点重新上报后再检查。需要更换站点端口时，修改源 Compose，重新构建、验收和发布，同时核对 [SSH 隧道允许的端口](p1-remote-agent.md#2-维护ssh-自动引导与重启后重新登记)。

### 环境预授权

有 `project.manage` 和 `deployment.approve` 两项权限的用户可以提前批准一个环境内的部署。先在项目设置里选环境并开启自动部署，再到「环境预授权」选环境，设置来源仓库、分支、动作、资源上限、迁移范围和到期时间。每次修改、撤销都会留下版本、操作者和时间。

- 需要自动部署时勾选「部署」。项目和环境都允许的操作才会执行。重启、回滚和故障修复的自动串联留到运维阶段。
- 不选参考计划时，仅允许无需运行参数、密钥和外部配置文件的版本。选了参考计划，可以更换镜像，但服务配置、读取密钥的服务、挂载位置或健康检查命令变化时，要重新审批。
- 迁移选 `alembic` 时只接受有迁移链的 `alembic upgrade head`。恢复计划、重启数据库和从镜像仓库拉取制品仍需人工审批。

Worker 只审批通过预检的具体计划，批准记录包含计划摘要和 `preauthorization_revision`。批准记录、事件和 DBOS 入队在同一个事务提交。执行前及每次发许可时，Hub 都检查授权人权限、授权版本和有效期。关闭 Desktop 不会中断预授权部署。

授权变更后，尚未启动的计划需重新准备。已经启动的步骤先上报结果，节点按原操作 ID 核对停止情况。预检接口只返回检查结果，启动每一步仍须领取许可。

只有拿到目标执行权、准备动首个普通变更前，`begin_deployment` 才通过 CAS 写入新的期望修订和 `active_deployment`。结果不明时一直占着绑定，没有强制清锁的公开接口。`A → B` 占了执行权后，基于 `A` 编的其他计划会被挡掉。目标加载镜像前还要实测确认镜像和临时解包文件同时放得进磁盘硬限，不按拍脑袋倍数估。

## 5. 验证方式与当前限制

OpenAPI 检查见[日常检查](checks.md)。P1.4-01 已在隔离 PostgreSQL 上验证了持久化、同制品双配置、拒绝分支、权限、事务入队和幂等去重，见 [P1.4-01 进度](../../PROJECT_PROGRESS.md#2026-10-25p14-01-release环境配置与部署计划)。该测试只覆盖控制面编排，真实归档运行、Remote Agent 联调和独立主机部署另行验证。
