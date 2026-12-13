# P0.3 核心数据模型、复用原则与扩展范围 r1

> 日期：2026-10-14（Asia/Shanghai）
> 工作包：P0.3-04
> 修订：文档 r1；数据模型版本 `p0-decisions-r1`
> 设计依据：D01 §5～6、§8～9；D02 §1.3、§8、§11～12；D04 §1～2、§8.5；D05 §2.2；D06 §2；D06a §2
> 说明：本文只记录跨域数据模型与设计决策，不代表功能已实现或已验收。

本文明确 P0.3-04 的跨域实现输入，对应源码见 [数据模型目录](../../../packages/contracts/p0/README.md)，验证范围由 [P0 出口评审](../../acceptance/p0/exit-review.md) 统一管理。

## 1. 版本修订与实现范围

本轮独立的数据模型修订号为 `p0-decisions-r1`，与软件版本、DBOS SDK、工作流应用版本和数据库迁移版本分别维护。历史 `runtime_contracts.py` 中的 `p0-draft-r1`、`remote-plan.schema.json` 以及旧 InputSet 保持原样，不原地改写。P1/P2 接入 `p0-decisions-r1` 时必须显式指定修订号，核对历史持久化数据、旧客户端及字段语义；遇到未知修订直接拒绝，不静默回退到旧协议。

Pydantic 源码定义了本轮可执行的结构校验与跨字段约束，导出的 JSON Schema 是对应的结构定义。Schema 校验只覆盖数据结构本身，跨对象的实时权限、来源可信度、原子事务、数据库唯一约束、时钟可信度和物理执行结果，需由后续业务代码落实和验证。`P0*Contracts` 仅用于聚合导出 Schema，不是新的业务对象、API 请求或工作流状态。

所有引用列表都设有明确长度上限：本轮 Runtime 信封最多包含 12 个模型请求引用，以及各 8 个工具、等待和交付引用；工程 `InputSet` 最多包含 128 个引用；`Release` 最多包含 16 个服务。这些数字是本修订版本的单次结构编码上限，用于控制校验开销，不代表产品并发度、预算或容量承诺；如需扩大上限，须发布新修订并重新验证。单轮 Run 的执行规则见 [D01 §6](../../design/01-domain-collaboration.md#6-启动上下文与实际请求)。

## 2. Runtime、提交与等待

运行时继续沿用 [admitted-runtime.md](admitted-runtime.md) 确定的方案：采用 PydanticAI 协议，并通过 DBOS 公开的 workflow/step 接口与 `DBOSClient.enqueue_in_transaction` 做轻量适配。不支持未经裁剪的默认 DBOS/PydanticAI 包装器，不引入第二套持久执行引擎，也不直接修改 DBOS 内部表。

`RuntimeInput` 包含 Task/Session/Run 标识、预期 Session 版本、Task 控制版本号、输入有效性版本号，以及 ContextPackage、InputSet 和已提交历史位置；待处理消息和延迟结果引用为可选项，且须符合对应引用类型。各类引用由所属业务模块解析；模型凭据与大对象只在获准执行的步骤内于临时内存中加载，不写入工作流参数或异常链。

`TurnResult` 保留 D01 定义的四种结果类型：`tool_requests`、`waiting_condition`、`submitted`、`continue_required`。前三种必须分别携带工具、等待或交付引用，且所有结果都保存完整的历史增量引用。每次真实模型请求都逐笔登记在 Run 账本中，`TurnResult` 只携带最近至多 12 笔引用，拒绝重复的模型请求 ID。Run 执行出错或中断时，由 Run 记录和可恢复历史位置承接，不为此新增 Task 终态。

`AcceptedReceipt` 仅表示请求已被可靠接收（`accepted`），其中的 `query_ref` 和 `wait_ref` 指向同一个 Operation 的查询和等待资源，不能将其当作最终执行成功。调用等待工具时需另建 `OperationWait`，绑定 Session、原 Run、预期版本、WaitCondition 引用以及实际依赖的 Operation 集合，避免单个无关长操作阻塞其他工作项。早到或重复的最终结果按原操作 ID 归档，不覆盖 `accepted` 回执。

| 对象 | 身份与映射规则 | 后续实现要求 |
| --- | --- | --- |
| Task | 长期业务目标，可经历多个过程，不与单个常驻 DBOS workflow 强绑定 | 完成与取消由 Task 所属领域模块唯一裁决 |
| AgentSession | 跨多轮 Run 保持业务会话与历史；PydanticAI 自身的 `run_id` 单独关联保存 | P1/P2 通过短事务与唯一约束保证同一 Session 最多只有一个活跃 AgentRun |
| AgentRun | 首次执行新建 Run 与 workflow；崩溃恢复复用原 Session/Run/workflow；等待结束后保持原 Session 并新建 Run/workflow | `RunContinuity` 校验身份关系，真实续接还需核对当前控制/输入/权限并同事务入队 |
| Operation | 代表一个不可变的外部执行意图；重投、查询和接管沿用原 ID，新的本机恢复动作另建关联 ID | 同 ID 对应不同摘要时拒绝；结果未知时先按原操作 ID 查询 |
| Deployment | Hub 的提交、授权、监督和核对流程引用同一份计划和 Operation；由目标端唯一推进物理步骤 | 监督窗口结束不代表 Deployment 结束，也不释放资源占用 |
| WorkflowBinding | 将业务类型、对象 ID、过程类型和推进修订映射到 `workflow_id` | 不存可独立修改的调度状态；不把 DBOS `SUCCESS` 当作业务成功 |

## 3. 工程引用、输入与证据

`EngineeringRef` 明确标识 `kind`、`object_id`、`revision`，并可附带外部 `authority`。需要校验字节一致性的引用必须提供 `sha256:` 摘要与 `digest_algorithm=sha256`；Git commit、镜像身份和归档摘要各自保存在对应对象或修订字段中，不混用。Task、Session、Run、Operation 和 WaitCondition 允许只带版本标识。`secret_version` 只能包含资源标识和不可变版本号，严禁附带密钥明文或密钥值的哈希摘要。

`InputSet` 采用 `rfc8785-reference-set-r1` 规范：每个引用移除未出现的缺省字段后，按锁定的 RFC 8785 JCS 编码并按完整 UTF-8 字节序排列，再组装成 JSON 数组计算 SHA-256。同一 `(authority, kind, object_id)` 在集合中只能出现一次；输入顺序不影响摘要，但任一引用的版本或内容变更都会改变集合摘要。一旦生成并关联执行，重放时不得重新扫描当前工作区覆盖旧 `InputSet`。

`EvidenceRecord` 记录被测对象（subject）、InputSet、测试方法及修订、环境、实际结果、UTC 观测时间与适用范围；`unknown` 与 `not_run` 作为独立值保留。`DependencyLink` 记录生产者、消费者、质量要求和规则版本。`EvidenceApplicability` 单独保存有效性版本与 `valid`/`needs_review`/`superseded` 判定，不回写历史事实。输入失效时必须先递增当前有效性版本，再异步传播影响；任务完成、结果采纳、生成 Release 和启动部署前，不得使用尚待复核的旧结论。

开发阶段使用的文件清单型 InputSet 记录 Git commit 与逐文件 SHA-256，用于固定源码、决策文档和验证脚本，不替代后续产品化的 InputSet 存储和 P2 独立验收服务。

## 4. Release、配置与完整计划

`ReleaseManifest` 绑定源码来源、构建输入、`BuildRun`、完整服务制品集合、参数化运行协议、配置 Schema、迁移脚本、正式验收资产与验证记录、Compose 与平台扩展、解析器版本以及构建变体引用；同一 Release 内 service key 必须唯一。第三方数据库镜像同样属于服务制品清单，但锁定镜像不代表授权数据库数据目录自动升级或降级。

`EnvironmentConfigRevision` 单独绑定目标环境、配置修订号、实际参数值、环境资源配置以及 `secret` 版本引用，不包含密钥明文。`DeploymentPlanBinding` 绑定 Release、环境配置、目标起始环境版本与当前状态摘要、解析后的部署规格、InputSet、解析器版本、目标安装与执行器身份（含 generation）以及审批引用；`PlanStep` 与步骤许可规则见 [时间与许可方案](time-preview-access.md)。需注意：环境配置修订号不等于目标环境执行状态版本号，普通控制版本号也不等于执行器 generation。

跨模型字段对应关系如下：环境配置记录的 `config_revision_id` 对应工程引用的 `object_id` 及许可中的 `environment_config_revision_id`，工程引用的 `revision` 取该配置数字修订号的十进制字符串。部署计划与首步许可共用相同的 `environment_execution_id`、`expected_environment_revision_id` 和实际状态摘要，由 `check_initial_plan_binding` 负责核对。后续步骤须在同一计划下基于前序真实结果推进中间状态版本号，不能反复套用首步起始状态。资源模型中的 `executor_instance_id`、`resource_generation` 分别对应执行器的 `executor_instance`、`generation`。

同一制品仅修改运行时参数时，生成新的环境配置和部署计划并复核审批适用性，不修改原 Release；需要编译进镜像的参数变更则生成新的构建变体并重新验证。配置或 secret 版本、Release 或审批摘要任一变化，都需要重新解析和审批；不允许通过可变参数增删服务、替换镜像或改动未声明为可变的拓扑和启动命令。

两阶段 Compose 解析规则归属 D04 §1.1～1.2。此前的 [Compose 专项验证](../../acceptance/p0/compose-remote.md) 仅验证了实验子集；示例项目的开发 Compose 包含 `build` 等字段，不能直接作为产品部署输入。P1.2/P1.3 需要从构建流程产出正式制品，并补齐首条链路所需的运行字段校验；目标机上禁止源码构建，首批交付采用归档分发而非自动 `pull`。

## 5. 本机应急身份与维护锁定

本机应急通道采用 Linux Unix socket `/run/cloudhelm/emergency/admin.sock`：目录属主为 `root:cloudhelm-emergency`、权限 `0710`，socket 同属主/组、权限 `0660`。配置和独立信任根放在 root 专用的 `/etc/cloudhelm/emergency/`（目录 `0700`，凭据文件 `0600`）。用户组只控制能否访问 socket；实际授权必须同时校验 `SO_PEERCRED` 返回的指定 UID 以及安装时登记的 Ed25519 挑战签名，禁止仅凭用户组、Hub RBAC、Desktop 会话或 Agent 身份触发应急操作。

`EmergencyAccessProfile` 绑定安装与执行器身份、部署所有者、管理员映射、凭据版本引用、允许的动作和资源范围、策略与有效期。P0 设定的配置上限为最长 24 小时离线授权窗口、单次操作最长 900 秒（实际安装可按所有者和目标管理员约定设得更短）。如果缺少可信的绝对时间依据，直接拒绝离线新动作，不能因普通许可时间失信而自动转为应急权限。目标端已知撤销时立即拒绝；失联时记录待送达的撤销状态及原最迟失效时间，禁止自签延长。

在 `p0-decisions-r1` 中，`enabled` 强制为 `false`，当前不生成应急配置、socket、凭据或可执行入口。只有待 P4 完成身份认证、时限、重启、撤销和交还等专项验收后，才通过新版本契约和应用更新启用。初始允许的应急动作仅限于安全重启，以及恢复到本机已有、身份可信且与当前数据库和配置兼容的制品（保持当前配置与 secret 版本不变）；不支持任意 shell、未知来源下载、权限修改、凭据轮换、数据库降级或任意迁移。

`MaintenanceGate` 在本地事务中先关闭对应环境及冲突共享资源的普通入口，再核对已有执行状态；已接收的旧 grant、更高的 generation、进程重启或更换 Hub incarnation 都不能绕过维护锁定。如果物理进程尚未停止或结果未知，禁止启动冲突的恢复操作，也不释放资源占用；恢复动作需新建关联的 Operation。应急授权到期只阻止发起新动作，不自动解除维护锁定。

`MaintenanceHandback` 绑定同一 `maintenance_id`、恢复结果摘要、范围、期望 generation、当前 Hub incarnation、双边独立确认及核对证据，且未知冲突数必须为 0。真实交还按 D04 §8.5 执行：Hub 先持久化待交还决定，执行器在本地事务内核对并解除锁定，回执丢失时按原记录查询核对；在 Hub 确认解除前不恢复普通准入。

## 6. 首批外部集成范围与后续计划

P0 首批链路仅采用归档制品交付、系统 Git/Docker/Compose、单个 DBOS worker、文本模型和用户函数工具，不接入外部扩展服务。后续各外部适配器的首批规划范围如下（选定目标方不代表当前已开通连接或完成容量测试）：

| 类别 | 首批规划与数量 | 权限、版本与配额要求 | 负责人 / 启用前复核点 |
| --- | --- | --- | --- |
| Registry | P5 首批仅支持 GHCR（OCI 镜像）；P0/P1 归档交付阶段启用数为 0 | 限定项目绑定的仓库与不可变 digest；Hub 推送与目标拉取身份分离；接入前确定 API/客户端版本、权限及配额，缺失则拒绝 | 交付/适配器负责人，P5.4-01 |
| 外部 CI | P5 首批仅支持 GitHub Actions（本仓库自带 CI 不等于产品 CI 适配器） | 限定具体的 repository/workflow/revision，读状态与触发分别授权；实现前明确 API 版本、并发、等待与去重上限 | CI/交付负责人，P5.4-01～02 |
| 通知 | P5 首批支持一种通用 HTTPS webhook 通道类型；当前未配置接收端 | 限定合规域名目标和版本化消息格式，不发密钥；发送、送达、人工确认与升级分别记账，接入时确定重试、超时与配额 | 运维/通知负责人，P5.2-01～02 |
| 观测 | 首批内置一个平台 HTTP 业务探测实现与一个独立外部 Hub 存活探测源；外部观测适配器启用数为 0 | 限定目标 endpoint 和响应大小，独立记录覆盖率与恢复窗口；不能凭容器 running 或通知送达关闭 Incident | 运维/观测负责人，P5.1、P5.4-01～02 |

任何新增外部服务方、更多客户端/操作系统、跨平台制品、多 worker、跨版本恢复或运行中资源调整，均须在对应工作包中单独适配与验收；缺少版本或配额依据时保持关闭，不能以通用分类宣称全面兼容。P3.4 启动前由研究负责人确定独立实验包与判定职责，P0 仅登记责任分工。
