# 归档 Release、环境配置与部署计划

在 WSL 按 [Hub 开发入口](p1-hub.md) 建立当前版开发库并配置数据库角色，再连接 Remote Agent。这里只说明当前 Hub 与执行端的交付操作。

正式验收报告的有效性按 [P2.2-02](p2-verification.md) 核查。历史报告和旧 Release 不会自动通过当前版本校验，仅完成 HTTP 接口测试也不能替代制品运行验证。

## 1. 当前支持范围

当前支持便签参照项目的 Linux amd64 归档交付流程，包括创建不可变 Release、环境绑定与配置版本管理、分步骤部署计划生成、人工核对摘要批准、事务入队、状态查询与启动前预检。系统会分别记录归档 SHA-256、OCI manifest digest 和 config digest / image ID；部署计划使用由安装标识派生的命名空间及服务专属本地标签启动，强制设置 `pull: never` 且禁止现场 build。

`reference-notes-archive-linux-amd64-r1` 是独立的内置交付配方。它直接使用现有构建产出的三个归档文件，沿用原 `BuildDefinition`、工具链、Compose/Descriptor、迁移脚本和配置 schema，并另行生成交付运行配置；原有本地制品验证模板及其 `deployment_entry_enabled: false` 配置保持不变，不作为远程部署开关使用。

Hub 工作流负责将已批准的计划可靠暂存；P1.4-02 新增的远端认证通道、目标节点持久账本、逐步骤许可及部署适配器见 [Remote Agent 说明](p1-remote-agent.md)（其中也包含 `0.8.2` 关于归档总时限和结果补报的修复）。常规步骤使用在线许可和单调计时，无需额外提交硬件时钟证明。当前暂不提供成品安装包，P1 阶段的验收明细、缺项及 P2 入口结论见 [出口核对](../acceptance/p1/exit-review.md)。

## 2. Release 的前提

调用 `POST /api/projects/{project_id}/releases` 需要 `project.manage` 权限和 `Idempotency-Key`，请求字段如下：

| 字段 | 来源与校验规则 |
|---|---|
| `build_operation_id` | 现有成功的 `BuildRun`，其内容核验和实际构建观察记录均仍在有效期内 |
| `variant_digest` | 由 `modules.delivery.release_recipe.variant_digest(record)` 计算，锁定构建定义与交付配方，禁止通过运行配置更换编译变体 |
| `verification_refs` | 已登记且当前有效的独立验证记录引用，需覆盖验收资产要求；禁止将 `protocol_validation` 来源用于正式 Release |
| `verification_configuration` | 制品运行验证时实际使用的配置，只允许声明参数与不可变 secret 版本引用；随验证记录保存，不作为其他环境的默认值 |

创建 Release 至少需要一条当前有效的制品运行通过记录，且 `check_ids` 包含 `artifact_runtime`。独立的 `integration` 内部验证服务会为 Task 的当前候选登记 `EvidenceMetadata`，其中的 `fact_digest` 必须等于 `runtime_verification_digest(record, artifacts, verification_configuration)`。该摘要绑定原 `BuildRun`/Operation、构建输入、三个归档与镜像身份、交付运行配置以及测试配置。

校验时会核对验证记录的输入集、候选来源 commit、验收资产和当前关联关系是否一致。若策略要求人工测试，系统按原策略核对，Agent 不得代填人类结论。运行验证与记录写入由平台内部服务完成，公开 API 不提供直接写入验证结果或手动置为 `passed` 的开关。

缺少上述有效验证记录时，接口会返回具体阻塞原因；测试用的合成输入不能用来创建正式 Release。Release 保存后不可修改，后续环境配置变更不会改变其归档或镜像身份。新构建会锁定每个 Alembic 迁移脚本的路径、文件摘要、`revision` 和 `down_revision`：生成计划和批准时会核对目标已应用链是 Release 迁移链的前缀，再确定唯一目标修订；远端执行时读取实际 `alembic_version`，仅从一致起点增量升级，拒绝多头、断链及不支持的分支或依赖声明。已锁定的历史参照链可继续使用，未锁定迁移链声明的其他旧 Release 需重新构建。

## 3. 环境、配置与计划

以下接口路径均以 `/api/projects/{project_id}` 为前缀，所有写接口均要求携带 `Idempotency-Key`。

| 方法与路径 | 用途 |
|---|---|
| `POST /environments` | 在已通过维护入口登记的目标与安装上建立逻辑环境，返回 `binding_id` |
| `GET /environments/{binding_id}` | 查询环境绑定、命名空间、期望与配置修订号、当前 active Operation、最近一次节点观察及起始状态摘要 |
| `POST /environments/{binding_id}/configurations` | 创建新配置版本，校验 `expected_config_revision`，不覆盖旧版本 |
| `GET /environment-configurations/{config_id}` | 查询单条配置版本 |
| `POST /environments/{binding_id}/deployment-plans` | 绑定 Release、配置与目标起始状态，创建不可变部署计划 |
| `GET /deployment-plans/{plan_id}` | 查询完整部署计划、批准记录、Operation 和当前等待状态 |
| `POST /deployment-plans/{plan_id}/approvals` | 由有权用户核对准确的 `plan_digest` 和有效期后批准计划 |
| `POST /deployment-plans/{plan_id}/preflight` | 重新读取当前状态做启动前检查，不缓存先前的检查结果 |
| `POST /deployment-plans/{plan_id}/closeout` | 由有权用户核对原计划和执行器收尾回执，写入唯一收尾记录（不标记为部署成功） |
| `GET /releases/{release_id}` | 查询完整的不可变 Release Manifest |

创建 Release、环境、配置和部署计划需要 `project.manage` 权限；查询类接口需要 `resource.read` 权限。批准部署计划必须由当前设备会话中的人类用户持有 `deployment.approve` 权限：按 D04 规则，项目所有者可自行批准；新增的 `deployment_approver` 角色只能在明确授予的 `resource.read` 和 `deployment.approve` 范围内操作。`developer` / `reviewer` 的原有权限以及 Agent 委托均不包含部署批准权。

首次安装在进入服务运行阶段前如果中断，维护人员可先按 [Remote Agent 收尾入口](p1-remote-agent.md#21-首次安装运行前按原操作-id-收尾) 在节点侧永久封闭原操作并上传停止/残留回执。当计划状态变为 `closeout_pending` 时，说明 Hub 已收到回执但原环境绑定仍处于占用状态；此时持有 `deployment.approve` 权限的已认证人类用户向 `/deployment-plans/{plan_id}/closeout` 提交 `Idempotency-Key` 和如下请求体：

```json
{
  "plan_digest": "sha256:<原计划的64位摘要>",
  "receipt_digest": "sha256:<维护命令输出的64位回执摘要>"
}
```

请求中的两个摘要必须取自原计划和实际回执，不能直接发送示例占位值。成功后返回 `closed / deployment_closed_retained`，表示原操作已按原 ID 收尾、磁盘配额继续保留，原有的 `unknown` 步骤记录不会改写为部署成功。使用相同 `Idempotency-Key` 重试返回原请求回执，使用新键则返回同一收尾记录并保存新回执，不会重复发送领域事件。其他安装、错误摘要或已进入后续运行阶段的操作均无法通过此入口释放占用；如需重新部署，必须按当前时间与版本号（generation）重新创建并批准新计划。

环境配置中的 `configuration` 字段使用现有的 `ComposeEnvironmentConfig` 结构：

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

当前运行参数仅允许设置 `NGINX_WORKER_PROCESSES` 为 `1` 或 `2`，且提交的参数键和 secret 引用键必须与 schema 完全匹配。资源需求通过 `ResourceVector` 单独声明，CPU、内存、磁盘和 PID 均须大于 0 且不超过目标登记上限。参数化配置不能修改镜像、命令、服务定义、端口、卷或网络；Hub 解析器不读取密钥明文，只保存 `secret://...@vN` 形式的引用。

创建部署计划的请求须指定配置 ID、`expected_environment_revision`、`expected_state_digest` 和 `start_before`（截止时间必须在未来 24 小时以内）。生成的不可变计划包含完整规范化部署规格、解析器修订号、目标/安装/执行器及版本号（generation）、各服务实际资源向量、数据库前置修订、配置/资源/secret 引用、停机范围、每一步的输入及前后置摘要、最大时长、30 秒健康观察窗口以及失败核对策略。

目标登记时须显式声明 `oci_config` 或 `oci_manifest` 镜像身份模式；计划中的服务条目会分别记录 manifest digest、config digest 和 loaded image ID，避免与 Docker 29 containerd 镜像标识混淆。计划包含五个顺序步骤：归档准备、运行输入检查、数据库迁移、服务更新、健康验证。其中数据库迁移仅允许运行制品内置的 `alembic upgrade 0002_add_updated_at_index`，不开放任意宿主命令。步骤结果未知时只能按原 Operation ID 核查，禁止自动回滚。

## 4. 状态采集、批准与启动检查

`modules.delivery.target_facts` 中的 `TargetFactProducer` 仅由内部启动装配入口（composition root）注入。维护角色通过 `collect_target_registration` / `register_target` 登记目标节点；内部采集器在事务外读取节点真实账本，通过 `collect_target_observation` / `register_observation` 写入不可变状态观察。API 角色无权写入目标观察，公开请求也不能自带“目标为空”“状态已核对”或节点能力声明。P1.4-02 只采信经过认证的节点账本上报状态。

编制计划、批准和启动前预检都要求节点存在与当前绑定一致、且距今不超过 60 秒的已核对状态观察。首次安装必须确认目标无残留服务、无数据库迁移修订且无未登记资源（缺少历史 Release 记录本身不能证明目标为空）。同时，节点上报的可用 secret 版本集合必须覆盖配置中的全部引用，执行器也必须支持计划中的全部具名步骤。观察时间戳不计入起始状态摘要；只要服务、数据库、配置或环境修订中发生任何安全相关变化，就必须重新生成并批准计划。

批准记录会锁定批准人、计划/目标/配置/secret 引用、策略与授权修订以及有效期。批准写入、请求结果、领域事件、Outbox、`WorkflowBinding` 和 DBOS 入队全部在同一个数据库事务中提交：重复请求返回原结果，同幂等键配不同摘要则拒绝，不新建 Operation。启动前预检（`preflight`）会重新核对原批准人权限与原设备凭据、当前策略、节点状态及截止时间，返回值中的 `grants_start_permission` 始终为 `false`。

创建配置、计划或批准本身不会递增环境的期望修订号。只有在 P1.4-02 拿到目标执行权后、首次执行普通副作用前，内部 `begin_deployment` 才会再次复核所有条件，并通过 CAS 原子写入唯一的新期望修订号和 active Operation（同一 Operation 重入不会重复递增）。只要执行结果仍处于未知状态，环境就会保留 active 绑定，且不提供公开的强制清除入口。当 `A → B` 的计划已占据执行权后，基于起始状态 `A` 编制的其他计划将被阻止执行。该登记本身不签发步骤许可，也不代表目标状态已经变更。

编制计划阶段只能依据已知归档大小做初步容量校验。目标节点在加载镜像前必须实测确认镜像与临时解包文件的并存磁盘空间，并严格限制在配置的总磁盘硬限以内；系统不按固定倍数估算解包大小。

## 5. 验证方式与当前限制

OpenAPI 接口定义校验命令见 [日常检查](checks.md)。P1.4-01 已在隔离 PostgreSQL 中通过合成构建与目标输入验证了持久化存储、同制品双配置切换、拒绝分支、权限校验、批准事务入队及按原操作 ID 去重等流程，具体方法与结果见 [P1.4-01 进度](../../PROJECT_PROGRESS.md#2026-10-25p14-01-release环境配置与部署计划)。该测试仅覆盖控制面编排逻辑，真实归档运行、Remote Agent 联调、独立主机部署与完整时间协议需单独验证。
