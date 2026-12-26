# 归档 Release、环境配置与部署计划

本手册说明 Hub 与远端节点的通用归档交付流程，涵盖发布前验证、Release 打包、环境配置、密钥托管、部署计划与预授权。请先按[Hub 开发与维护](hub.md)完成数据库初始化与启动，再接入 [Remote Agent](remote-agent.md)。正式验收有效性核对规则见[正式验收](verification.md)。

## 1. 通用多服务交付范围

导入项目后先按[工程手册](engineering.md#3-检查部署要求与-ai-部署分析)检查部署要求。归档交付采用以下现行契约与变体（定义见 [records.py](../../packages/contracts/deployments/records.py) 与 [compose.py](../../packages/contracts/releases/compose.py)）：

- **构建定义与变体**：`build-definition-r6`，支持 `linux/amd64`（`compose-archive-linux-amd64-r1`）与 `linux/arm64`（`compose-archive-linux-arm64-r1`）。
- **Compose 规范**：`cloudhelm.compose-r3`（解析器 `compose-parser-r3`），支持 29 个安全服务字段、1～16 个服务、0/1/多端口应用、初始化容器（`service_completed_successfully`）、带类型约束的运行参数（`enum`/`string`/`integer`/`boolean`/`url`）、环境变量与文件两类密钥槽以及环境配置文件挂载。
- **迁移与数据库**：支持无数据库应用、线性 Alembic 迁移链及 `cloudhelm.project.json` 声明的自定义迁移命令，兼容容器内数据库与外部托管数据库。
- **多环境与隔离**：每个服务记录归档 SHA-256、OCI manifest digest 与 config digest / image ID，部署强制仅用已验证本地归档（禁止在线 `pull` 或 `build`）。同一台目标机支持绑定多个逻辑环境，各自按 `namespace` 隔离网络、卷、回环端口与配额（共享同一[宿主机资源池](resources.md)）。

使用[独立开发 Runner](independent-runner.md)在目标机直接构建时，Release 记录 `node_runner_id` 与 `archive_store_id`，Remote Agent 通过只读交接目录直接取归档；若原节点归档丢失，需先按[备份与恢复](backup.md)取回同摘要副本，或重新构建、验收并生成新的 Release。

## 2. 发布前验证与创建 Release

1. **发起发布前验证**：调用 `POST /api/projects/{project_id}/release-validations`（需 `project.manage`、`resource.read`、`fact.archive`），传 `build_operation_id`、`report_id`（无独立验收模式传 `null`）与 `expected_project_revision`。收到 `202` 后，用 `GET /api/projects/{project_id}/operations/{operation_id}` 查询进度，用 `GET /api/projects/{project_id}/release-validations/{subject_id}` 读取 `run.release_request`（有报告用 `report_id`，无报告用 `build_operation_id`）。
2. **创建 Release**：带 `Idempotency-Key` 调用 `POST /api/projects/{project_id}/releases`（需 `project.manage`）：

| 字段 | 说明与校验规则 |
| --- | --- |
| `build_operation_id` | 已合入目标分支且构建成功的 `BuildRun`，内容校验仍在有效期内 |
| `variant_digest` | 由 `modules.delivery.release_recipe.variant_digest(record)` 计算，锁定构建定义与平台变体 |
| `verification_refs` | 已登记且有效的验收证据与制品运行验证记录（后者 `check_ids` 含 `artifact_runtime`，`fact_digest` 匹配 `runtime_verification_digest`） |
| `verification_configuration` | 制品运行验证使用的参数、密钥引用与配置文件引用 |

- 项目策略要求人工测试时，Hub 会核对对应人工结论已由测试人员提交。
- 声明了线性 Alembic 迁移链的项目在构建时锁定全部迁移脚本路径、摘要、`revision` 与 `down_revision`；生成计划和审批时校验目标库已应用链是 Release 迁移链的前缀，执行时按实际版本增量升级。声明了自定义迁移命令的项目按 `cloudhelm.project.json` 的 `migrations` 配置执行并采集版本号。

## 3. 环境、配置、密钥与部署计划

以下路径均挂载在 `/api/projects/{project_id}` 下，写命令需传 `Idempotency-Key`：

| 方法与路径 | 用途 |
| --- | --- |
| `GET /deliveries/{delivery_id}` | 查看一次需求的开发、发布验证、各环境部署进度与关联故障 |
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
| `POST /environments/{binding_id}/rollbacks` | 回滚至历史成功部署或指定 Release（自动检测迁移风险，详见[持续运维](operations.md)） |
| `GET /releases/{release_id}` | 查看只读 Release 清单 |

### 配置、密钥与配额要点

- **首次部署核对参数**：`prepare-deployment` 在没有历史配置、请求值与默认值时可能沿用发布验证的普通参数，批准前请核对计划中的 `plan.value.normalized_spec.services`；如需修改可在请求 `parameters` 中填写并用新幂等键重新生成计划。
- **密钥托管隔离**：环境密钥由 Hub 使用 `CLOUDHELM_DELIVERY_SECRET_KEY_FILE` 加密保存（`scripts/cloudhelm.sh up` 自动生成 `0600` 文件）。Remote Agent 在部署步骤凭有效许可拉取计划绑定的密钥与配置文件，环境变量进入目标服务进程环境，机密与配置文件只读 bind 挂载。
- **资源配额申报**：通过 `ResourceVector` 申报 `cpu_millicores`、`memory_mib`、`disk_bytes` 与 `pids`，不得超过宿主机与目标安装的剩余额度。首次部署省略 `resources` 时依次尝试环境历史配置与项目 `delivery_policy.default_resources`，均缺失时返回 `outcome=config_needed`、`missing_resources=true`。
- **典型部署步骤**：按项目需要依次编排 `artifact_prepare` → `runtime_input_check` →（如有迁移）`database_migrate` → `service_update`（按依赖拓扑只替换变更服务）→ `health_verify`（支持多端口 HTTP/TCP 与零端口进程存活校验）。

## 4. 状态采集、预检与环境预授权

- **上报时效**：编计划、审批与预检均要求目标机有距今不超过 60 秒且已核清的观测。更换目标、执行器、配置修订或起始状态后，旧批准自动失效；遇到 `replan_required` 时需核对现场后重新生成计划。
- **端口冲突**：若预检返回 `deployment_entry_port_conflict`，核对目标机端口占用并等冲突解除与新上报后再检查；若需更换服务监听端口，修改源 Compose 后重新构建、验收并生成 Release。
- **环境预授权**：同时具备 `project.manage` 与 `deployment.approve` 的用户，可在项目开启自动部署后为单个环境保存预授权范围（来源仓库、分支、动作、资源上限、迁移范围与有效期，可选绑定参考计划）。仅当预检全部通过且匹配预授权时，Worker 才自动批准计划并入队；涉及恢复计划、重启数据库或预授权外改动时仍须人工审批。修改或撤销预授权后，未启动计划不能再领取新许可。
- **执行权占用**：只有在准备开始首个变更前，`begin_deployment` 才通过 CAS 写入期望修订与 `active_operation_id`。结果不明时持续占用环境，中断恢复与清理见[部署恢复手册](recovery.md)。

## 5. 相关测试入口

交付控制面、密钥只读挂载、双环境共存、归档清理与通用 Compose 发布验证见[日常检查与测试命令](checks.md)：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.secrets_and_mounts
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.dual_env_static_site
uv run --locked --offline --no-sync python -B -m tests.integration.delivery.archive_closeout
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_compose_release
```
