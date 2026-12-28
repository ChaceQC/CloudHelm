# 归档 Release、环境配置与部署计划

本手册说明 Hub 与远端节点的通用归档交付流程，涵盖发布前验证、Release 打包、环境配置、密钥托管、部署计划与预授权。请先按[Hub 开发与维护](hub.md)完成数据库初始化与启动，再接入 [Remote Agent](remote-agent.md)。正式验收有效性核对规则见[正式验收](verification.md)。

## 1. 通用多服务交付范围

导入项目后先按[工程手册](engineering.md#3-检查部署要求与-ai-部署分析)检查部署要求。归档交付采用以下现行契约与变体（定义见 [records.py](../../packages/contracts/deployments/records.py) 与 [compose.py](../../packages/contracts/releases/compose.py)）：

- **构建定义与变体**：`build-definition-r6`，支持 `linux/amd64`（`compose-archive-linux-amd64-r1`）与 `linux/arm64`（`compose-archive-linux-arm64-r1`）。
- **Compose 规范**：`cloudhelm.compose-r3`（解析器 `compose-parser-r3`），支持 29 个核心安全服务字段、1～16 个服务、0/1/多端口应用、初始化容器（`service_completed_successfully`）、带类型约束的运行参数（`enum`/`string`/`integer`/`boolean`/`url`）、环境变量与文件两类密钥槽、环境配置文件挂载，以及 `x-cloudhelm.workloads` 持久队列（`queue`）与非 HTTP 后台消费者（`worker`）编排声明。解析前还支持将原生 `secrets` 转为托管文件密钥槽、将 `env_file` 转为配置提示（不读取宿主机本地文件）。
- **迁移与数据库**：支持无数据库应用、线性 Alembic 迁移链及 `cloudhelm.project.json` 声明的自定义迁移命令，兼容容器内数据库与外部托管数据库。
- **多环境与隔离**：每个服务记录归档 SHA-256、OCI manifest digest 与 config digest / image ID，部署强制仅用已验证本地归档（禁止在线 `pull` 或 `build`）。同一台目标机支持绑定多个逻辑环境，各自按 `namespace` 隔离网络、卷、回环端口与配额（共享同一[宿主机资源池](resources.md)）。

使用[独立开发 Runner](independent-runner.md)在目标机直接构建时，制品内容登记在 `artifact_contents`，具体存放位置单独记录在 `artifact_locations`。部署规划、审批与许可签发前按目标安装与平台实时解析可用副本（优先同机只读归档库，其次 Hub 副本）；若某个副本损坏，自动切换至其余有效副本，全部副本缺失时明确报出缺失的服务角色与摘要。

## 2. 发布前验证与创建 Release

1. **发起发布前验证**：调用 `POST /api/projects/{project_id}/release-validations`（需 `project.manage`、`resource.read`、`fact.archive`），传 `build_operation_id`、`source_kind`（`task_merge` 或 `source_revision`）、验收引用（任务合入传 `report_id`，直接源码提交传 `source_acceptance_id`，`none` 模式传 `null`）、`expected_project_revision` 与可选 `delivery_id`。收到 `202` 后，通过 `GET /api/projects/{project_id}/release-validations/{operation_id}` 查询验证记录与状态，可通过 `POST /api/projects/{project_id}/release-validations/{operation_id}/revoke` 撤销验证证据。
2. **创建 Release**：带 `Idempotency-Key` 调用 `POST /api/projects/{project_id}/releases`（需 `project.manage`）：

| 字段 | 说明与校验规则 |
| --- | --- |
| `validation_operation_id` | 已成功且未撤销的发布验证操作 ID；服务端重新核对底层构建、验收结论、人工测试结论与运行验证记录 |
| `delivery_id` | 可选，关联所属交付记录；服务端按发布输入摘要去重，同一输入不会重复生成多版 Release |

- Release 独立于开发任务（`task_id` 可为空），`ReleaseManifest`（`release-manifest-r2`）锁定 `source_revision_id`、构建变体、`config_manifest`、制品内容摘要与运行规格，不把制品存放位置锁死在清单内。
- 可通过 `GET /api/projects/{project_id}/releases/{release_id}/validity` 查询有效性，或通过 `POST /api/projects/{project_id}/releases/{release_id}/revoke` 撤销版本；建计划、审批、现行审批核对与签发步骤许可前都会回查有效性。
- 项目策略要求人工测试时，Hub 会核对对应人工结论已由测试人员提交。
- 声明了线性 Alembic 迁移链的项目在构建时锁定全部迁移脚本路径、摘要、`revision` 与 `down_revision`；生成计划和审批时校验目标库已应用链是 Release 迁移链的前缀，执行时按实际版本增量升级。声明了自定义迁移命令的项目按 `cloudhelm.project.json` 的 `migrations` 配置执行并采集版本号。

## 3. 环境、配置、密钥与部署计划

以下路径均挂载在 `/api/projects/{project_id}` 下，写命令需传 `Idempotency-Key`：

| 方法与路径 | 用途 |
| --- | --- |
| `POST /deliveries`、`GET /deliveries/{delivery_id}` | 从已有 `source_revision_id` 或 `release_id` 发起交付，或查看交付的开发、发布验证、各环境部署进度与关联故障 |
| `GET /environments/{binding_id}/config-preview` | 按 `release_id`（及可选 `delivery_id`）只读预览逐服务配置取值来源、缺项与可用凭据，离线可用且不写库 |
| `GET/POST /environments/{binding_id}/preauthorization` | 查询、设置或撤销（传 `scope: null`）环境预授权 |
| `POST /environments`、`GET /environments/{binding_id}` | 在已登记目标机新建逻辑环境，或查看绑定、命名空间、修订与最近上报 |
| `POST /environments/{binding_id}/configurations`、`GET /environment-configurations/{config_id}` | 新建或查看环境配置修订（校验 `expected_config_revision`，不覆写旧修订） |
| `POST/GET /environments/{binding_id}/secrets`、`POST .../secrets/{secret_version_id}/revoke` | 新增、轮换、列出或撤销 Hub 托管环境密钥（`kind: "env"` 传 `value`，`kind: "file"` 传 `content_base64` ≤ 256 KiB，绝不回显明文） |
| `POST/GET /environments/{binding_id}/config-files` | 上传、更新或列出非机密环境配置文件（UTF-8 ≤ 64 KiB） |
| `POST /environments/{binding_id}/prepare-deployment` | 根据 Release 与最近上报自动兼容或补填配置、生成/复用计划并返回就绪检查结果 |
| `POST /environments/{binding_id}/deployment-plans`、`GET /deployment-plans/{plan_id}` | 绑定 Release、配置修订与起始状态生成只读计划，或查看计划与等待状态 |
| `GET /deployment-operations/{operation_id}` | 按原操作 ID 查询逐步骤进度、停止状态、现场与可选恢复版本 |
| `GET /deployment-plans/{plan_id}/readiness`、`POST .../preflight` | 审批前预检或批准后启动复查（需 `deployment.approve`） |
| `POST /deployment-plans/{plan_id}/approvals` | 审批人核对 `plan_digest` 与有效期后批准上线（需 `deployment.approve`） |
| `POST /deployment-operations/{operation_id}/cancel` | 申请取消部署（传 `plan_digest` 与 `expected_control_revision`，202 后按原操作查询停止进度） |
| `POST /deployment-plans/{plan_id}/closeout` | 核对迁移前中断的节点清理记录（传 `plan_digest` 与 `receipt_digest`），确认后解除环境占用并保留磁盘配额 |
| `POST /environments/{binding_id}/rollbacks` | 回滚至历史成功部署或指定 Release（归属交付路由，与正常部署共用统一配置解析、计划生成与校验，应用回滚不动业务库） |
| `GET /releases/{release_id}` | 查看只读 Release 清单 |

### 配置、密钥与配额要点

- **首次部署不借验证参数**：发布验证使用的隔离样本留在验证记录中，不进入正式环境。首次部署缺少无默认值必填参数、密钥或配置文件时返回 `outcome=config_needed` 并落库持久化待办；用户通过配置预览补齐并保存采用后，自动按原交付与原 Release 继续准备部署。
- **密钥托管隔离与按步骤最小下发**：环境密钥由 Hub 使用 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE` 加密保存（`scripts/cloudhelm.sh up` 自动生成 `0600` 文件）。Remote Agent 在部署步骤凭有效许可调用 `bundle-inputs` 按步骤和服务最小化拉取材料：`runtime_input_check` 与 `health_verify` 不下发密钥，`artifact_prepare` 仅发仓库凭据，`service_update` 仅下发受影响服务声明槽位绑定的密钥与配置文件（多服务同名环境变量按声明槽位区分）。机密文件在停容器前严格按 `0400`/`0440` 权限落盘并核对容器运行属主，属主设置失败直接中止部署。
- **逐服务配置差异与配额申报**：通过 `ResourceVector` 申报 `cpu_millicores`、`memory_mib`、`disk_bytes` 与 `pids`，不得超过宿主机与目标安装的剩余额度。首次部署省略 `resources` 时依次尝试环境历史配置与项目 `delivery_policy.default_resources`，均缺失时返回 `outcome=config_needed`、`missing_resources=true`。计划按各服务完整启动输入计算 `service_config_digest`（写入容器标签 `cloudhelm.service_config_digest`），精确得出需要重启的 `downtime_services`。
- **典型部署步骤**：按项目需要依次编排 `artifact_prepare` → `runtime_input_check` →（如需初始化或轮换库密码）`database_prepare` →（如有迁移）`database_migrate` → `service_update`（按依赖拓扑只替换变更服务；对 `worker` 执行先排空停机再启动新版本的 `stop_before_start` 交接）→ `health_verify`（支持多端口 HTTP/TCP、非 HTTP `exec` 与 `heartbeat` 文件新鲜度探针，以及普通零端口服务的进程存活校验）。应用回滚与正常部署、中断恢复共用 `create_plan` / `plan_steps`，不动业务库，缺少线上库版本或迁移链不兼容时直接返回 409。
- **持久队列与非 HTTP Worker 编排**：在 `x-cloudhelm.workloads.<service>` 中可声明服务角色 `kind`（`http`/`worker`/`queue`/`database`/`init`）。
  - `queue` 服务必须挂载至少一个可写命名卷（否则报 `compose_queue_persistence_required`）并配置有效 `healthcheck`（否则报 `compose_queue_healthcheck_required`），未写 `stop_grace_period` 时默认补齐 `30s`。更新队列时先停机排空关联 `worker`，重启后先等队列达到 `service_healthy` 再启动 `worker`。
  - `worker` 服务支持 0 端口运行，但必须声明 `readiness_command`、Compose 原生有效 `healthcheck` 或 `heartbeat_file`（配合 `heartbeat_max_age_seconds`，默认 `30`，范围 `5..600`）之一（否则报 `compose_worker_readiness_required`）。停机交接支持 `drain_command`、`drain_timeout_seconds`（默认 `30`，范围 `5..300`，且 `stop_grace_period` 不得短于该值，否则报 `compose_worker_stop_grace_too_short`）和 `fail_on_drain_timeout`（默认 `false` 记录 `worker_drain_results`；设为 `true` 时排空超时或命令失败会在清理旧容器后返回 `failed_known` 原因码 `remote_worker_drain_timeout`，不启动新版本）。

## 4. 状态采集、预检与环境预授权

- **上报时效**：编计划、审批与预检均要求目标机有距今不超过 60 秒且已核清的观测。更换目标、执行器、配置修订或起始状态后，旧批准自动失效；遇到 `replan_required` 时需核对现场后重新生成计划。
- **端口冲突**：若预检返回 `deployment_entry_port_conflict`，核对目标机端口占用并等冲突解除与新上报后再检查；若需更换服务监听端口，修改源 Compose 后重新构建、验收并生成 Release。
- **环境预授权与上线监测**：同时具备 `project.manage` 与 `deployment.approve` 的用户，可在项目开启自动部署后为单个环境保存预授权范围（来源仓库、分支、动作支持 `deploy`/`restart`/`rollback`/`repair`/`backup` 且严禁包含 `restore`、资源上限、迁移范围与有效期，可选绑定参考计划）。仅当预检全部通过且匹配预授权时，Worker 才自动批准计划并入队；无外部密钥且全部普通参数带安全默认值的计划也可按语义匹配通过，涉及数据恢复或预授权外改动时仍须人工审批。撤销或缩小预授权同事务触发活跃操作停止并阻止旧计划启动。部署确认生效后自动启用监测策略并核对服务入口，等首轮有效样本全部通过后才同事务唤醒下一个目标环境。
- **线上版本记录与执行权占用**：环境绑定分开记录已采用配置修订、上次确认的线上版本（`confirmed_*`）、当前目标版本（`target_*`）与 `active_operation_id`。准备开始首个变更前，`begin_deployment` 仅通过 CAS 登记目标版本与 `active_operation_id`，不提前改写已确认的线上版本；只有全部步骤和健康检查通过后才更新线上版本。结果不明时持续占用环境，中断恢复与清理见[部署恢复手册](recovery.md)。

## 5. 相关测试入口

交付控制面、密钥只读挂载、双环境共存、归档清理与通用 Compose 发布验证见[日常检查与测试命令](checks.md)：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.environment_deployment_lifecycle
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.secrets_and_mounts
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.dual_env_static_site
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.archive_closeout
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.worker_orchestration
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_compose_release
```
