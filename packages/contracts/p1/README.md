# Hub 基础契约

本目录定义 Hub 的请求参数、对外展示视图与模块间交接数据类型。设计依据见 [P1.1 实施说明](../../../docs/implementation/p1-1-foundation.md)、[P1.2 工程实施说明](../../../docs/implementation/p1-2-engineering.md) 与 [P1.3 资源实施说明](../../../docs/implementation/p1-3-resources.md)，运行与维护方式见 [开发说明](../../../docs/development/p1-hub.md)。模型类型校验只负责数据结构合法性，本身不授予权限，也不代表外部操作已经完成。

| 文件 | 职责 |
| --- | --- |
| `sync.py` | `p1-sync-r1` 协议的项目快照、当前可执行动作视图与 SSE 元数据批次；持久游标与业务序号解耦，客户端断线后通过业务快照恢复，见 [Desktop 与同步](../../../docs/development/p1-desktop.md) |
| `resource_protocol.py` | `p1-resources-r1` 协议的资源池/Runner 注册、绑定 Task 的整组资源申请、创建结果与执行器状态回报；沿用 P0 整数资源向量和操作 ID，HTTP 接口只受理申请与查询，不接收客户端自报的成功结果或任意执行参数 |
| `commands.py` | 持久化操作结果、事件信封及两类 Task 工作流的交接 ID；持久化结果上限为 65536 字节（UTF-8） |
| `identity_contracts.py`、`identity_requests.py` | 当前身份、项目/角色视图、项目管理与维护请求；对外视图一律排除凭据和摘要 |
| `task_requests.py` | Task 创建以及启动、完成、取消、核对、接受工作项的请求结构；显式指定目标、来源、预算与资源范围 |
| `task_results.py` | Task 状态、阻塞对象及请求响应；创建失败时不返回虚构的 Task ID |
| `task_facts.py` | 内部使用的来源登记与 Task 消费记录元数据，不可通过公开 HTTP 接口提交作为授权或完成依据 |
| `task_internal.py` | 模块内部状态推进、首次工程 `InputSet` 绑定请求及工作项接受事件；首次绑定只消费已登记的来源引用 |
| `workspace_git.py`、`workspace_records.py` | Git 提交标识、独立文件清单、来源/工作区记录与候选版本；Git OID、文件清单摘要和元数据摘要分开管理 |
| `runner_contracts.py` | 维护探针操作及单项能力检查结果；拒绝传入业务目标、任意命令、自定义挂载或客户端自报授权 |
| `build_artifacts.py` | 单个 `linux/amd64` OCI 归档的内容校验结果、存储约束与工程引用；不代表 BuildRun 或运行测试成功 |
| `source_requests.py`、`source_records.py`、`reference_requests.py` | 示例便签项目的导入请求、可信来源结果及首个工程 Task 输入；公开接口不接收调用方自报导入成功 |
| `workspace_requests.py`、`workspace_uploads.py`、`workspace_candidates.py` | 工作区版本与写入序号、48KiB UTF-8 单文件（JSON 请求上限 64KiB）上传入口及候选版本锁定；源码字节只写入隔离暂存区，命令记录只存内容摘要 |
| `build_requests.py`、`build_records.py` | BuildRun 与候选版本、输入、构建配方、锁文件、工具链及运行契约的绑定关系，分别记录三类角色制品内容与执行器回报的观察结果 |
| `engineering_commands.py` | project/workspace/build/deployment 的同事务 DBOS 入队交接；工作流参数仅传稳定的 `operation_id` |
| `development_storage.py`、`development_environment.py` | 开发实例修订、存储空间检查与开发环境生命周期；注册记录不能替代实际磁盘与进程核验 |
| `compose_contracts.py` | `p1-compose-parser-r2` 支持的 Compose 子集（含内联 `configs`、`env`/`file` 两类密钥槽、按环境变化的配置文件槽）、环境配置和 DeploymentPlan 结构 |
| `environment_secrets.py` | Hub 托管环境密钥（环境变量文本与 ≤ 256 KiB 机密文件）和环境配置文件（UTF-8 ≤ 64 KiB）的创建、列表与撤销请求/视图结构 |
| `delivery_records.py`、`delivery_requests.py` | `p1-release-manifest-r1`、`p1-environment-config-r1`、`p1-deployment-plan-r1`、逐次审批与预授权记录及目标主机状态回报；统一使用 `compose-archive-linux-amd64-r1` 变体，入口与限制见 [交付说明](../../../docs/development/p1-delivery.md) |
| `projects.py`、`delivery_progress.py`、`preauthorization.py` | 项目默认交付目标、按 `delivery_id` 查询的进度、分环境设置和撤销预授权 |
| `workspace_development_requests.py` | 可变 Workspace 开发环境的创建、休眠、恢复、数据重置、销毁与操作查询请求；公开接口不接收客户端自报 Runner 就绪 |
| `hub-openapi.json` | 由 FastAPI 工厂函数直接导出的 `p1-hub-api-r29` 接口定义文件（OpenAPI） |
| `stack_health.py`、`remote_bootstrap.py` | 无密钥只读底座健康视图（数据库、Worker 进程锁探活、ResourceHost、远端主机心跳），以及 SSH 探测、自动引导安装与重启后换代协议（密钥字段使用 `SecretStr`，仅限专用的不落盘路由） |
| `runner_channel.py`、`runner-openapi.json` | 独立开发 Runner 通信通道 `runner/v1` 的接口定义：宿主池绑定、构建交接、当前资格校验、资源回报、操作反查及源码与归档传输；见 [独立 Runner 说明](../../../docs/development/p1-independent-runner.md) |
| `remote_delivery.py`、`remote-openapi.json` | Remote Agent 认证通道的完整计划、状态样本、具名许可及步骤结果接口定义；默认关闭，限制见 [Remote Agent 说明](../../../docs/development/p1-remote-agent.md) |
| `closeout_contracts.py` | `p1-archive-closeout-r1` 协议的首装运行前封闭、停机、磁盘保留记录及唯一人工收尾记录；仅按原操作 ID 查询核对，不将未知步骤改为成功 |

所有模型均禁止额外字段。API 层还会校验原始 JSON 重复键、非法数值和请求大小；真实调用方、scope、action、当前权限与请求摘要均由服务端解析构造，不会信任客户端自报的 `caller`、角色、`allowed` 或完成标志。

P2 候选版本锁定契约位于 [`../p2/candidates.py`](../p2/candidates.py)，复用本目录的候选、构建及制品记录。`hub-openapi.json` 已包含锁定与查询接口，用法见 [候选版本说明](../../../docs/development/p2-candidates.md)。建立候选关联不会自动产生验收或 Task 完成结论。

P2 正式验收契约位于 [`../p2/verification.py`](../p2/verification.py)，区分预期与实际检查项、失败/未知/未执行报告及其当前有效性。Hub 仅开放查询、带版本约束的通过报告选择及按旧引用标记失效，不接受公开上传“通过”报告或执行参数，详见 [正式验收说明](../../../docs/development/p2-verification.md)。只读审查的内部绑定、diff 参数与结构化反馈位于 [`../p2/review_agent.py`](../p2/review_agent.py)，不改变对外接口定义或人工批准契约，见 [审查说明](../../../docs/development/p2-review.md)。

P2.3 的项目合并队列契约位于 [`../p2/merge_queue.py`](../p2/merge_queue.py)。最终候选沿用现有的 BuildRun 和正式验证类型，由锁定后的集成尝试产出最终源码；合入前需同时满足独立人工审查、处于队首和最终验收通过三项条件。只有已合入且仍然有效的最终报告，才能用于 Task 完成和后续 Release/部署，见 [集成说明](../../../docs/development/p2-merge-queue.md)。

项目的 developer 绑定可显式授予 `workspace.write`、`candidate.submit`、`operation.request`。扩展动作枚举不会自动给历史 owner、角色或委托新增权限；回读历史操作结果同样需要校验当前权限。首次绑定 InputSet 使用 Task 元数据权限，不能替代后续工程操作授权。

身份、工程引用及 Task 控制规则显式复用 [P0 决定契约](../p0/README.md)，沿用 `p0-decisions-r1` 与 `cloudhelm-jcs-sha256-r1` 规范；新增路由绑定独立的请求 schema 修订。软件版本、业务迁移、DBOS SDK、工作流应用和 API/schema 修订各自独立管理，不改写历史 P0 文件。

命令处理先校验当前权限，再按主体、委托关系、项目、资源和幂等键查重：同键同摘要直接返回原命令 ID、HTTP 状态码和响应体（回读同样要求当前访问权限）；同键异摘要返回冲突。只有新状态转换才会校验预期版本号。Task 已处于 `completed` 时，新幂等键发起的完成或取消请求会返回唯一的原完成报告；启动请求则仍需满足 `draft` 状态和来源前提。

HTTP `202 Accepted` 只表示请求已可靠接收，不代表 DBOS 工作流、Task 或底层操作已经执行完。查询接口返回当前最新业务状态；原请求回执保留下单时的快照，不会事后覆盖。`event_id` 代表业务事实，写入 Outbox 不代表已对外投递；Desktop 同步使用同步模块独立分配的持久游标，不复用业务序号或 Outbox 序号。

Task 完成报告完全由已持久化的事实构造，包含锁定输入、集成来源、必需检查与证据。只要缺少来源、候选、验收证据，或存在未核对的关联写操作，就会继续阻塞完成。取消流程只校验取消所需权限、封闭/历史记录和物理停机事实，不会因缺少验收材料阻止正常取消。人工测试结论只记录真实值，Agent 不得代填通过或跳过。

`p2-work-item-accept-r2` 要求提交工作项、当前版本号、本项候选编号 `expected_candidate_id`、已选验收报告及最终 InputSet 引用。服务端从合入记录中找出本项实际使用的候选，核对后根据正式报告生成确认记录。成功后发出 `task.work_item_accepted` 事件，记录工作项新版本和原报告依据。事件和证据格式沿用原版，详见[逐项确认交付](../../../docs/development/p2-verification.md#逐项确认交付)。

完成命令的请求回执携带稳定的 `completion_report_id`，完整报告通过该 Task 的 `/completion-report` 接口按当前权限读取。同幂等键重放或已完成后用新键重复请求，都指向同一份报告，不会重新生成。

工作区当前绑定可以递增，但初始 `WorkspaceFiles` 的原始字节及其绑定保持不可变。系统要求归属、来源和 base commit 一致，且初始 revision/generation 不超过当前值（旧的严格读取端需同步该校验）。对应约束通过迁移 `0003_p1_2_builds` 调整，旧迁移和旧证据不改写。

`content_verified` 仅表示 OCI 归档内容已通过核验。BuildRun 进入 `succeeded` 状态还必须具备可信执行器回报的结束记录，以及 frontend、backend、postgres 三个角色的 manifest、config 和实际加载镜像 ID（`loaded_image_id`）一致。未结束或状态未知的工作区/构建操作会阻塞 Task 完成和取消；候选锁定和构建成功均不自动等同于最终集成验收或人工结论。

OCI 内容校验结果中的 `image_id` 保持 config digest 语义；执行观察单独记录 `loaded_image_id` 和 `docker_identity_kind`。在当前 Docker 29 的 containerd 存储下，镜像实际以 manifest digest 标识，需同时核对 Descriptor、平台、RootFS 和运行配置；默认值 `oci_config` 用于兼容旧协议记录，两种标识不能直接互换。

`development_environment.py` 中的 `WorkspaceDevelopment*` 描述可变的工作区开发环境，与 `ArtifactEnvironment*` 相互独立。配置 `notes-backend-dev-r1` 绑定工作区修订与写入序号、工具链、源码与锁文件摘要、私有缓存键及数据修订。`prepare`、`suspend`、`resume`、`reset_data`、`dispose` 仅表示操作意图；`ready` 必须来自可信 Runner 上报的进程存活、`/health`、`/ready` 与迁移 head 事实，休眠或销毁前须确认进程已停止。同一数据修订下允许递增 generation 重建环境。相关表通过迁移 `0004_p1_2_development` 线性新增，旧安装不会自动升级。
