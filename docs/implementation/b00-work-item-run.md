# B00 工作项与 Run 交接

B00 负责在既有启动命令和已确认 Operation 的等待续接点上绑定工作项上下文，设计依据见 [D01 §3–4](../design/01-domain-collaboration.md#3-工作项与分类依赖)，实际验证覆盖范围见 [B00 验证记录](../acceptance/b00.md)。

| 读取目标 | 数据来源与绑定关系 |
| --- | --- |
| 当前工作项 | `work_items` 表中的 Task、工作项 ID、修订号、分配信息与目标；`run_requirements_json` 声明前置依赖引用以及是否要求具备正式预览支持（未声明时不加此启动门槛） |
| 本轮输入 | [ContextPackage](../../packages/contracts/p2/runtime.py) 保存需求、验收修订与当前 Task InputSet；[WorkItemRunSpec](../../packages/contracts/p2/work_item_run.py) 补充目标、验收方法与检查项、精确依赖，以及工作区、基线、写入版本号（`write_generation`）和最近已确认的交还记录。开发范围限定在该工作区根目录，路径和写入权限仍由执行器校验 |
| 依赖满足证据 | 契约、候选或制品、集成输入、环境分别绑定对应主体和证据。协作域要求同项目、同 Task InputSet、主体相符且已通过的 `work_item_dependency` 证明（须来自已启用的集成产品来源）；环境类依赖还须对应本 Task 当前就绪的预览环境及未过期的活跃资源租约 |
| 单轮执行与等待 | `RuntimeInput` 记录控制版本号、输入有效性版本号和 Session 版本；`RunPolicy` 记录单轮资源和步数限额。Run、`WorkflowBinding` 与工作流入队在同事务提交；等待续接通过 `agent_operation_waits` 关联原 Run、工具调用、Operation 与新 Run |
| 启动前能力检查 | `TaskAgentApplication.capabilities` 提供内部 [WorkItemCapabilities](../../packages/contracts/p2/work_item_capabilities.py)，汇总工作项/授权修订、依赖声明，以及托管源码、示例构建、正式预览和人工测试的可用状态、原因、证据或策略引用与门槛阶段（能力登记不等于某次具体环境已就绪，也不直接授予权限） |

工作项依赖与 Task 初始工程 InputSet 分开维护。Context 内容摘要同时绑定原 InputSet 与前置依赖引用；候选、构建和验证报告仍按各自输入记录核对，延续 [A02 候选读取链路](../acceptance/a02e.md)。B00 消费已固定的上游证明，而创建依赖图、按接口变更传播失效与跨开发会话解锁由 E01 实现。

后续衔接：C01 从新开发 Run 的 `work_item_spec` 和已有绑定获取读取依据，再装配 Git 与上下文正文；C02 可直接从领域记录读取上述规格、`policy.instruction_revision`、`context.tool_names`、等待引用与能力汇总，无需展开 SDK 对话历史。B00 保持原有 Hub HTTP 与 DBOS 接口不变，记名工具、新工具上的写入版本号校验、公开摘要及 Desktop 界面接入由后续工作包开放。
