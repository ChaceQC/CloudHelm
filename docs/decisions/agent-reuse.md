# Agent 框架复用决策

> 日期：2026-10-28（Asia/Shanghai）；按现行基线核对并修准于 2026-12-26
> 评估基线：原始评估基于提交 `1410787`；现行基线（软件版本 `0.35.0`、工作流应用 `0.21.0`）持续沿用本结论

本文记录对 OpenHands SDK 的静态源码评估与 Agent 运行时框架选型结论。

## 1. 决定

**继续沿用现有的 PydanticAI 协议 Runtime、Tool Gateway 与 DBOS 持久执行链；OpenHands SDK 仅作工程结构参考，不引入作为产品依赖，也不建第二套循环或历史引擎。**

OpenHands SDK 支持自定义工具、请求重试与会话恢复，但在恢复时可能会重新执行尚未落盘结果的动作。接入 CloudHelm 要求将所有动作映射到原操作 ID、对未知结果先查询核对，并接入逐次实时鉴权和事务等待。现有执行链已完整具备这些机制，整体引入 OpenHands SDK 反而会增加适配和维护成本，因此保持现有架构，仅借鉴其工程分层思路。

该决策符合 [D01](../design/01-domain-collaboration.md) 的 Runtime、历史与等待归属规则，以及 [D02](../design/02-execution-recovery.md) 的 DBOS 单一持久执行原则。

## 2. 评估来源与许可证核对

| 对象 | 版本与来源 | 使用方式 |
| --- | --- | --- |
| OpenHands SDK | [`v1.58.2`](https://github.com/OpenHands/software-agent-sdk/tree/d2ee0cdea60825608c2f8906eb54e1d4d264fb42)，commit `d2ee0cdea60825608c2f8906eb54e1d4d264fb42`；[PyPI 1.58.2](https://pypi.org/project/openhands-sdk/1.58.2/) | 仅参考工程循环、Action/Observation 模型、上下文与工作区分层；不复制源码，不加入项目依赖 |
| 许可证 | 该提交的 [LICENSE](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/LICENSE) 为 MIT（`Copyright (c) 2026 OpenHands contributors`） | 若未来实质性复用代码须保留版权与许可文本；当前不涉及代码再分发 |
| 现有协议与工作流依赖 | 根目录 [pyproject.toml](../../pyproject.toml) / [uv.lock](../../uv.lock)：`pydantic-ai-slim[openai,dbos]==2.55.0`、`dbos==3.2.0`（均为 MIT 许可） | 直接沿用已锁定依赖，不做额外安装 |
| 现有领域与执行工具 | Tool Gateway、Workspace、Runner、候选构建、正式验收以及部署分析、故障调查等应用入口 | 通过轻量适配层复用各领域命令，运行时专注会话、Run、模型调用、历史、工具和计费 |

版本核对综合了 `git ls-remote`、tag 只读检出和 PyPI 元数据。PyPI 源码包 `openhands_sdk-1.58.2.tar.gz` 的摘要为 `sha256:43227ed68c4d5684aac6e56b3b83ea56018ce9441b9b4b0433a2f06077bc986b`。该提交的 [pyproject.toml](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/pyproject.toml#L2-L32) 要求 Python `>=3.12`，虽与本仓库 `3.12.*` 无冲突，但会一并引入 LiteLLM、FastMCP、lmnr 等当前项目未采用的运行依赖。

其他参考框架（Claude Agent SDK、OpenCode、Codex App Server、Aider、Deep Agents、HolmesGPT）继续维持只读设计参考定位，未引入为项目依赖；Pydantic AI Coder 继续排除。

## 3. 三项关键接入点评估

以下结论基于对上述 commit 源码的静态调用链分析，未运行 SDK 集成测试；静态差异已足以确定不整体引入。

| 评估维度 | 源码核对结果与现有实现对比 | 结论 |
| --- | --- | --- |
| 每次真实模型请求、请求 ID 与计费 | [llm.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/llm/llm.py#L1816-L1837) 将校验和发送放在重试循环内；Chat 走 `_transport_call`/`_atransport_call`（2521/2547 行），Responses 直接调 LiteLLM（2086/2259 行）。[retry_mixin.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/llm/utils/retry_mixin.py#L29-L46) 的 listener 仅在重试等待前触发，不覆盖首次请求；[摘要器](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/context/condenser/llm_summarizing_condenser.py#L54-L64) 持有独立 LLM 并在 262 行单独发请求。现有 [sdk.py](../../modules/agent_runtime/sdk.py) 则在 HTTP transport 层统一预登记每次真实出站并交 `RuntimeBilling` 结算 | 仅封装外层循环、重试回调或单条 Chat 路径无法覆盖全部出站（含摘要器），需要逐路径重建权限、预算与计费拦截；因此保留现有 transport 封装 |
| Gateway/Runner 工具与长耗时操作 | [ToolExecutor](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/tool/tool.py#L283-L289) 支持自定义执行器；[agent.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/agent/agent.py#L1466-L1557) 区分 ActionEvent 与 ObservationEvent，但调用 executor 时未直接传入 ActionEvent 的 `tool_call_id`。现有 [Gateway](../../modules/tool_gateway/gateway.py) 鉴权后透传原 `tool_call_id`，长操作经 [operations.py](../../modules/agent_runtime/operations.py) 接入领域事务 | 仍需自写身份透传、实时鉴权与可靠等待适配，且不能开放其内置宿主机工具 |
| 中断、未知结果与按原身份恢复 | [agent.py](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/agent/agent.py#L710-L718) 恢复时会对未匹配到 ObservationEvent 的动作重新调用 `_execute_actions`；同文件 1495～1557 行先调 executor 再写观察记录，若执行成功但写观察前崩溃，无法区分“未执行”与“已执行”。CloudHelm 的 [workflows.py](../../modules/agent_runtime/workflows.py) 只持久化 `run_id`，所有请求、Operation、历史与等待均按原身份核对 | 恢复语义与 CloudHelm 的“未知先核对、不盲目重放”要求冲突，不能直接启用 SDK 恢复循环；继续保留现有 Runtime 恢复路径 |

工具与状态方面还有三点关键差异：

- [ClientTool（152～172 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/tool/client_tool.py#L152-L172) 立即返回 ACK 继续循环，不支持 CloudHelm 的数据库事务等待与新 Run 续接。
- SDK 核心默认只带 `Finish`/`Think`；[默认工程预设（37～63 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-tools/openhands/tools/preset/default.py#L37-L63) 附加的是本地 Terminal、FileEditor 与可选 Browser，未接入本项目 Gateway 权限与隔离。
- [会话状态（430～451 行）](https://github.com/OpenHands/software-agent-sdk/blob/d2ee0cdea60825608c2f8906eb54e1d4d264fb42/openhands-sdk/openhands/sdk/conversation/state.py#L430-L451) 依赖本地 `FileStore` 保存 `EventLog` 与 base 状态，与现有 DBOS 检查点和业务历史存储不同构，不引入第二套持久化方案。

## 4. 现行落地情况

现行 Agent 运行时已沿用本决策完整实现：由 `collaboration` 负责开发流程调度，`agent_runtime` 专注会话、Run、上下文装配、模型出站拦截与费用核算，支持开发工作项、只读部署分析和只读故障调查三类归属（不建第二套状态机）。日常开发与排障说明见 [Agent 运行时说明](../development/agent-runtime.md)。
