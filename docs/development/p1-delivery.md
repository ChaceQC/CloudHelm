# 归档 Release、环境配置与部署计划

先按 [Hub 开发说明](p1-hub.md) 在 WSL 建好当前版开发库和角色，再接 Remote Agent。本文说明 Hub 与执行端的归档交付操作。

正式验收报告的有效性按 [P2.2-02](p2-verification.md) 检查。历史报告和旧 Release 不会自动通过当前版本校验，只跑 HTTP 接口测试也不能替代制品运行验证。

## 1. 当前支持范围

导入其他项目后可先[检查部署要求](p1-engineering.md#检查已登记提交的部署要求)。报告分别指出构建端和目标机的限制。第三批增加[观星手册](../../examples/static-site/README.md#构建验收和发布)的单服务发布，已在 WSL 和独立节点核对。详见[实测记录](../acceptance/static-site-release.md)。

`static-site-archive-linux-amd64-r1` 使用构建记录中锁定的源 Compose，把唯一的 `build` 替换成本次归档的镜像摘要。正式验收、发布前试跑和 Release 使用相同的编译规则。试跑从归档重新启动服务，持续检查首页至少 30 秒，再停止实例并确认资源回收。环境准备或计划生成返回 `static_site_deployment_unsupported` 时，表示这个版本尚不支持站点上线。

目前支持便签示例项目的 Linux amd64 归档交付，包括创建只读 `Release`、环境绑定与配置版本管理、分步骤部署计划、人工核对摘要审批、事务入队、状态查询和启动前预检。系统分别记录归档 SHA-256、OCI manifest digest 和 config digest / image ID；部署使用由 `installation_id` 生成的命名空间和专属本地标签，强制 `pull: never` 且禁现场 `build`。

`reference-notes-archive-linux-amd64-r1` 是内置交付配方，直接用现有构建产出的三个归档文件，沿用原 `BuildDefinition`、工具链、Compose/Descriptor、迁移脚本和配置 schema。远端认证通道、目标账本、逐步骤许可和适配器见 [Remote Agent 说明](p1-remote-agent.md)。常规步骤用在线许可和 Linux 单调时钟，不要求硬件时钟证明。

远端交付按[独立 Runner 说明](p1-independent-runner.md)配置目标机构建。Release 带有 `node_runner_id` 时，审批前检查显示原构建节点和已登记的归档大小。Hub 不读取节点文件。获批后 Remote Agent 核对同机归档和实际加载的镜像。若原镜像丢失，先按[备份说明](p4-backup.md)找回同一摘要的副本。新构建需要重新验收并创建新的 Release。

## 2. Release 的前提

调用 `POST /api/projects/{project_id}/releases` 需 `project.manage` 权限和 `Idempotency-Key`，请求字段如下：

| 字段 | 说明与校验规则 |
|---|---|
| `build_operation_id` | 成功的 `BuildRun`，其内容核验和构建记录仍在有效期内 |
| `variant_digest` | 由 `modules.delivery.release_recipe.variant_digest(record)` 计算，锁定构建定义与交付配方，不能通过运行配置换编译变体 |
| `verification_refs` | 已登记且有效的独立验证记录引用（拒绝 `protocol_validation` 模拟来源） |
| `verification_configuration` | 制品运行验证时用的配置，只允许声明参数和只读 secret 版本引用（不会变成其他环境的默认值） |

建 Release 要有已合入提交的独立验收报告，以及同一构建的运行验证记录，后者的 `check_ids` 含 `artifact_runtime`。内部验证服务登记的 `EvidenceMetadata.fact_digest` 必须等于 `runtime_verification_digest(record, artifacts, verification_configuration)`，把 `BuildRun`、输入、各服务归档、镜像身份、运行规格和测试配置绑定在一起。

校验时会核对输入集、候选 commit、验收资产和关联关系；策略要求人工测试时按策略核对，Agent 不能代填人工结论。公开 API 不开放直接把验证结果改成 `passed` 的开关。

新构建会锁定每个 Alembic 迁移脚本的路径、摘要、`revision` 和 `down_revision`：生成计划和审批时校验目标已应用链是 Release 迁移链的前缀，再推导唯一目标版本；远端执行时读目标库实际 `alembic_version` 增量升级，拒绝多头、断链和分支。没锁迁移链声明的旧 Release 需要重构建。

## 3. 环境、配置与计划

以下路径均带前缀 `/api/projects/{project_id}`，写接口都要传 `Idempotency-Key`：

| 方法与路径 | 用途 |
|---|---|
| `POST /environments` | 在已登记的目标和安装上建逻辑环境，返回 `binding_id` |
| `GET /environments/{binding_id}` | 查环境绑定、命名空间、期望与配置修订号、当前 active Operation、最近节点观测和起始状态摘要 |
| `POST /environments/{binding_id}/configurations` | 建新配置版本，验 `expected_config_revision`，不覆写旧版本 |
| `GET /environment-configurations/{config_id}` | 查单条配置版本 |
| `POST /environments/{binding_id}/deployment-plans` | 绑定 Release、配置与目标起始状态，建只读部署计划 |
| `GET /deployment-plans/{plan_id}` | 查完整计划、批准记录、Operation 和等待状态 |
| `GET /deployment-operations/{operation_id}` | 按原操作 ID 查每个步骤的结果、停止进度、最近现场和可选恢复版本 |
| `GET /deployment-plans/{plan_id}/readiness` | 批准前检查归档、目标机与资源，需 `deployment.approve` 权限 |
| `POST /deployment-plans/{plan_id}/approvals` | 由审批人核对 `plan_digest` 和有效期后批准计划 |
| `POST /deployment-plans/{plan_id}/preflight` | 批准后按 `plan_digest` 重新检查启动条件，需 `deployment.approve` 权限 |
| `POST /deployment-operations/{operation_id}/cancel` | 需要 `deployment.approve` 权限，提交原 `plan_digest` 和 `expected_control_revision`。收到 202 后按原操作 ID 查询停止进度 |
| `POST /deployment-plans/{plan_id}/closeout` | 核对原计划和执行器清理记录，确认保留原状态并解除占用 |
| `GET /releases/{release_id}` | 查完整的只读 Release Manifest |

建 Release、环境、配置和计划需 `project.manage`，查看交付记录需 `resource.read`。批准部署必须由当前会话中有 `deployment.approve` 权限的用户提交（项目所有者可自批，也可单授 `deployment_approver` 角色，`developer`/`reviewer` 和 Agent 都没有此权限）。

首装或升级在迁移前中断时，维护人员可先按 [Remote Agent 清理入口](p1-remote-agent.md#21-核对迁移前中断的首装和升级)在节点端永久作废原操作并上传清理记录。计划变为 `closeout_pending` 后，有 `deployment.approve` 权限的用户向 `/deployment-plans/{plan_id}/closeout` 提交 `Idempotency-Key`、计划摘要和清理记录摘要。

```json
{
  "plan_digest": "sha256:<原计划的64位摘要>",
  "receipt_digest": "sha256:<维护命令输出的64位回执摘要>"
}
```

成功后返回 `closed / deployment_closed_retained`，解除环境绑定锁、保留磁盘配额，原 `unknown` 步骤保持不变。升级中断时保留原 Release 与配置。同一 `Idempotency-Key` 重发返回上次结果，新键提交返回同一记录。已执行迁移或更新服务时，按[部署故障处理](p4-recovery.md)核对原操作。申请恢复时在创建计划的请求中传入 `recovery_of`，使用当前观测和可选的恢复版本，重新预检和审批。

环境配置的 `configuration` 使用 `ComposeEnvironmentConfig`：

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

当前运行参数只允许 `NGINX_WORKER_PROCESSES` 取 `1` 或 `2`，参数键和 secret 键必须和 schema 完全对上。资源通过 `ResourceVector` 单独申报，不能超目标上限。参数不能改镜像、命令、端口、卷或网络；Hub 只存 `secret://...@vN` 引用，不读明文。

建部署计划要传配置 ID、`expected_environment_revision`、`expected_state_digest` 和 `start_before`（未来 24 小时内）。目标登记时要标清 `oci_config` 或 `oci_manifest` 镜像模式，避免和 Docker 29 containerd ID 混掉。计划含五个顺序步骤：归档准备、运行输入检查、数据库迁移、服务更新、健康验证（30 秒观察窗口）。迁移只跑制品内置脚本，结果不明先按原 `operation_id` 查，不自动回滚。

## 4. 状态采集、批准与启动检查

维护角色通过 `collect_target_registration` / `register_target` 登记目标节点；节点状态由内部采集器或经过认证的 Remote Agent 账本上报，API 角色和公开请求都不能自带“目标为空”或能力声明。

编计划、审批和预检都要求节点有距今不超过 60 秒的核对观测。首次安装要确认目标没有残留服务、迁移记录和未登记资源。节点可用 secret 集合必须盖住配置里的全部引用，执行器也要支持计划里的全部步骤。服务、数据库、配置或环境修订只要有安全相关变化，就得重编重批计划。

批准记录锁定审批人、计划、目标、配置、secret 引用、策略和有效期，连同事件、Outbox、`WorkflowBinding` 和 DBOS 入队在同一事务里提交（同幂等键重发返回上次结果，摘要不同拒绝）。预检 `preflight` 重新查原审批人权限、原设备会话、策略、节点状态和截止时间，返回值 `grants_start_permission` 永远为 `false`。

只有拿到目标执行权、准备动首个普通变更前，`begin_deployment` 才通过 CAS 写入新的期望修订和 `active_deployment`。结果不明时一直占着绑定，没有强制清锁的公开接口。`A → B` 占了执行权后，基于 `A` 编的其他计划会被挡掉。目标加载镜像前还要实测确认镜像和临时解包文件同时放得进磁盘硬限，不按拍脑袋倍数估。

## 5. 验证方式与当前限制

OpenAPI 检查见[日常检查](checks.md)。P1.4-01 已在隔离 PostgreSQL 上验证了持久化、同制品双配置、拒绝分支、权限、事务入队和幂等去重，见 [P1.4-01 进度](../../PROJECT_PROGRESS.md#2026-10-25p14-01-release环境配置与部署计划)。该测试只覆盖控制面编排，真实归档运行、Remote Agent 联调和独立主机部署另行验证。
