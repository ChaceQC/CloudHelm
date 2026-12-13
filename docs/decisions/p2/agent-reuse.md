# P2.1-A02 Agent 框架复用决策

> 修订：r1；日期：2026-10-28（Asia/Shanghai）
> 核对基线：`dev / 1410787`，软件版本 `0.16.0`
> 说明：本文记录对 OpenHands SDK 的静态源码评估与技术选型结论，不代表引入新依赖。

## 1. 决定

**继续沿用现有的 PydanticAI 协议 Runtime、Gateway 与 DBOS 持久执行链；OpenHands SDK 本轮仅作工程结构参考，不引入作为产品依赖，也不建第二套循环或历史引擎。**

OpenHands SDK 支持自定义工具、请求重试与会话恢复，但在恢复时可能会重新执行尚未落盘结果的动作。接入 CloudHelm 要求将所有动作映射到原操作 ID、对未知结果先查询核对，并接入逐次实时鉴权和事务等待。现有执行链已完整具备这些机制，整体引入 OpenHands SDK 反而会增加适配和维护成本，因此本轮保持现有架构，仅借鉴其工程分层思路。

该决策符合 [D01](../../design/01-domain-collaboration.md) 的 Runtime/历史/等待所有权与 [D02](../../design/02-execution-recovery.md) 的 DBOS 单一持久执行原则，不改变现有设计、模型配置、软件版本、数据库或工作流应用版本。

## 2. 评估来源与许可证核对

| 对象 | 版本与来源 | 使用方式 |
| --- | --- | --- |
| OpenHands SDK | [`v1.58.2`](https://github.com/OpenHands/software-agent-sdk/tree/d2ee0cdea60825608c2f8906eb54e1d4d264fb42)，commit `d2ee0cdea60825608c2f8906eb54e1d4d264fb42`；[PyPI 1.58.2](https://pypi.org/project/openhands-sdk/1.58.2/) | 仅参考工程循环、Action/Observation 模型、上下文与工作区分层；不复制源码，不加入项目依赖 |
| 许可证 | 该提交的 [LICENSE](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/LICENSE) 为 MIT（`Copyright (c) 2026 OpenHands contributors`） | 若未来实质性复用代码须保留版权与许可文本；本轮不涉及代码再分发（PyPI 元数据未填许可字段，以仓库 `LICENSE` 为准） |
| 现有协议与工作流依赖 | 根目录 [pyproject.toml](../../../pyproject.toml) / [uv.lock](../../../uv.lock)：`pydantic-ai-slim[openai,dbos]==2.55.0`、`dbos==3.2.0`（[组件基线](../p0/component-baseline.md) 均为 MIT） | 直接沿用已锁定依赖，不做额外安装 |
| 现有领域与执行工具 | Gateway、Workspace、Runner、候选构建及正式验证的现有应用入口 | A03～A09 按 [实施映射](../../implementation/p2-agent.md) 补充轻量适配层，直接复用领域命令 |

版本核对综合了 `git ls-remote`、tag 只读检出和 PyPI 元数据。PyPI 源码包 `openhands_sdk-1.58.2.tar.gz` 的摘要为 `sha256:43227ed68c4d5684aac6e56b3b83ea56018ce9441b9b4b0433a2f06077bc986b`（本轮只读 Git 源码，未下载运行源码包）。

该提交的 [pyproject.toml](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/pyproject.toml#L2-L32) 要求 Python `>=3.12`，与本仓库 `3.12.*` 无版本冲突，但会一并引入 LiteLLM、FastMCP、lmnr 等当前项目未采用的运行依赖（未做全量依赖解析与集成运行）。

计划中提到的 Claude Agent SDK、OpenCode、Codex App Server、Aider、Deep Agents 与 HolmesGPT 仍维持原有的设计参考或 P5 候选定位，本轮未做接入评估或引入代码；Pydantic AI Coder 继续排除。

## 3. 三项关键接入点评估

以下结论均基于对上述 commit 源码的静态调用链分析，未运行 SDK 集成测试；静态差异已足以决定本轮不整体引入。

| 评估维度 | 源码核对结果与现有实现对比 | 结论 |
| --- | --- | --- |
| 每次真实模型请求、请求 ID 与计费 | [llm.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/llm/llm.py#L1816-L1837) 将校验和发送放在重试循环内；Chat 走 `_transport_call`/`_atransport_call`（2521/2547 行），Responses 直接调 LiteLLM（2086/2259 行）。[retry_mixin.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/llm/utils/retry_mixin.py#L29-L46) 的 listener 仅在重试等待前触发，不覆盖首次请求；[摘要器](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/context/condenser/llm_summarizing_condenser.py#L54-L64) 持有独立 LLM 并在 262 行单独发请求。现有 [sdk.py](../../../modules/agent_runtime/sdk.py) 则在 HTTP transport 层统一预登记每次真实出站并交 `RuntimeBilling` 结算 | 虽存在适配点，但仅封装外层循环、重试回调或单条 Chat 路径无法覆盖全部出站（含摘要器），需要逐路径重建准入与计费；因此保留现有 transport 封装 |
| Gateway/Runner 工具与长耗时操作 | [ToolExecutor](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/tool/tool.py#L283-L289) 支持自定义执行器；[agent.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/agent/agent.py#L1466-L1557) 区分 ActionEvent 与 ObservationEvent，但调用 executor 时未直接传入 ActionEvent 的 `tool_call_id`。现有 [Gateway](../../../modules/tool_gateway/gateway.py) 鉴权后透传原 `tool_call_id`，长操作经 [operations.py](../../../modules/agent_runtime/operations.py) 接入领域事务 | 可定义自定义工具委托给现有能力，但仍需自写身份透传、实时鉴权与可靠等待适配，且不能开放其内置宿主机工具 |
| 中断、未知结果与按原身份恢复 | [agent.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/agent/agent.py#L710-L718) 恢复时会对未匹配到 ObservationEvent 的动作重新调用 `_execute_actions`；同文件 1495～1557 行先调 executor 再写观察记录，若执行成功但写观察前崩溃，无法区分“未执行”与“已执行”。CloudHelm 的 [workflows.py](../../../modules/agent_runtime/workflows.py) 只持久化 `run_id`，所有请求、Operation、历史与等待均按原身份核对 | 恢复语义与 CloudHelm 的“未知先核对、不盲目重放”要求冲突，不能直接启用 SDK 恢复循环；继续保留现有 Runtime 恢复路径 |

此外，SDK 的 [telemetry.py（190～235 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/llm/utils/telemetry.py#L190-L235) 在外层尝试记录请求上下文、响应和指标，本次未验证它与 CloudHelm 准入及结算的配合情况。

工具与状态方面还有三点关键差异：

- [ClientTool（152～172 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/tool/client_tool.py#L152-L172) 立即返回 ACK 继续循环，不支持 CloudHelm 的数据库事务等待与新 Run 续接。
- SDK 核心默认只带 `Finish`/`Think`；[默认工程预设（37～63 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-tools/openhands/tools/preset/default.py#L37-L63) 附加的是本地 Terminal、FileEditor 与可选 Browser，未接入本项目 Gateway 权限与隔离。
- [会话状态（430～451 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/conversation/state.py#L430-L451) 依赖本地 `FileStore` 保存 `EventLog` 与 base 状态，与现有 DBOS 检查点和业务历史存储不同构，本轮不引入第二套持久化方案。

## 4. 后续实施落点

后续按 [A01 实施映射](../../implementation/p2-agent.md) 推进：A03 装配角色指令与受限长度的工程上下文；A04/A05 接入工作区读写和差异查看；A06～A08 接入开发环境、构建与检查；A09 沿现有 Session/Run/Operation/WaitCondition 组织开发循环。Action/Observation 仅用于表达工具输入和真实结果，不另建权威状态机，也不提前开发通用插件体系、代码符号索引或第二套调度器。

本决策完成后的下一项任务为 **P2.1-A03**。
