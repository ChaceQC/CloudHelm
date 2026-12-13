# P0.1 运行前校验、安全检查点与续接方案 r1

> 日期：2026-10-13（Asia/Shanghai）
> 工作包：P0.1-A01
> 修订：文档 r1；验证记录见 A01
> 设计依据：D01/D02/D05 v4.7.0、D03 v4.7.1
> 说明：本文只记录设计决策与适用范围，不代表功能已实现或已验收。

本方案依据 D01/D02/D05 v4.7.0 与 D03 v4.7.1 制定，对应的隔离验证记录见 [A01 报告](../../acceptance/p0/A01.md)。本轮采用基于框架公开接口的轻量适配层完成对接，不涵盖后续产品发布。

执行前的业务资格在 PostgreSQL 应用 schema 中实时核对，包括：Task 处于 `active` 且未取消、当前 Session/Run 有效、权限/控制/输入版本号一致、输入仍有效且当前授权成立。模型 HTTP transport 层在每次真实发出出站请求前，都会先持久化请求 ID 与保守费用预扣上限；SDK 自动重试、参数校验修复、上下文压缩或崩溃恢复只要产生了新的 HTTP 请求，都走同一套校验与预扣流程。校验行锁、Gateway 业务写入与副作用记录共用同一个 SQLAlchemy 外层事务和 `psycopg` 连接；历史调用成功不能用来直接放行新的副作用。

费用按版本化的官方 GPT-6 Luna Standard 全球定价计算，输入、缓存读取、缓存写入和输出全部使用 `Decimal`。兼容服务的 `default` 档位显式映射到 Standard，本轮不支持其他服务档位。由于本轮只启用用户自定义函数工具，没有收费的供应商托管工具，其他计费项为 0（引入收费工具后需另行核算）。未知 usage、不支持的档位和供应商实际账单分开存储，未知 usage 保留预扣上限。计价依据见 [官方模型资料](https://developers.openai.com/api/docs/models/gpt-6-luna) 和 [官方价格](https://developers.openai.com/api/docs/pricing)，兼容服务的实际账单金额另行核对。

如果供应商返回的 usage 超过预登记的输入/输出上限，系统仍会保存真实 usage 与计算金额，同时为请求和 Task 标记 `reservation_bound_exceeded` 并阻止新的普通推进，不静默放宽额度。迟到的 usage 只能通过 `reconcile_result`，在当前完整权限范围内凭供应商证据引用补录核对；原有的 unknown 记录与摘要留在审计历史中，相同证据幂等处理，证据冲突直接拒绝。这类结果归档可以在 Run 结束或 Task 取消后执行，但不会触发新副作用；缺少证据时继续保持 unknown。禁止跨 Run、Session 或修订版本复用模型请求 ID。

DBOS 只接收精简的对象引用与结构化结果。`ContextReferences` 仅包含需求、InputSet、历史、制品和密钥资源引用，拒绝额外字段与无上限原始文本；完整的 SDK 消息和密钥明文只在步骤执行期间的临时内存中读取和使用。step 捕获异常时，只向上返回预设的错误类别或错误码。各类引用在等待、恢复和去重阶段需要保留，确认终态后才可清理。

框架接入采用 DBOS 公开的 `@workflow` / `@step` 接口与 `DBOSClient.enqueue_in_transaction`。PydanticAI 默认自带的 DBOS 包装器无法保证按要求裁剪原始参数、异常详情和完整历史，因此显式禁用该入口，不以默认包装替代自研轻量适配层。真实模型请求继续使用 PydanticAI 的 Responses 协议与官方 SDK，不引入第二套持久执行引擎。

`accepted` 回执、Operation 最终结果、WaitCondition、原 Run 与续接产生的新 Run 各自独立存储。等待条件、事件、WorkflowBinding、新 Run 创建与 DBOS 入队在同一个数据库事务内提交；权限撤销、任务取消、输入失效或版本过旧都会阻止新的普通推进。原 Run 崩溃恢复继续复用原 workflow；等待条件满足后的续接则创建新的 Run。DBOS 工作流成功只代表调度执行完成，应用层仍需再次校验当前状态后才能结束 Run，且不等于 Task 完成。

本方案的适用范围限定为当前锁定的依赖版本、单 worker、独立 PostgreSQL、Standard 文本对话与用户函数工具场景。宿主机资源调整与释放、跨版本或多 worker 恢复、TLS 许可时间误差以及产品级 Task 完成命令，留待 P0.3/P1/P4 落实。P4 完成专项验证前，本机应急入口保持关闭。

2026-10-14 的 [A02 报告](../../acceptance/p0/A02.md) 补充了轻量适配层在恢复后发起新请求、消费临时输入后的安全异常处理以及严格断流方面的验证结果：在本地 HTTP 测试夹具和同一 PostgreSQL 校验逻辑下，实测了真实 SDK 的参数校验修复、500 自动重试和摘要压缩续接；在相同 worker identity 恢复后，实测了供应商新请求发起。本次补充不改变禁用默认 DBOS 包装、计价及权限规则，夹具测试结果与真实供应商恢复证据分开记录。

2026-11-28 新增 [价格修订 r2](../../../packages/contracts/p0/official-model-prices-r2.json)，数据取自当日的 [官方价格](https://developers.openai.com/api/docs/pricing)、[GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) 与 [GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol) 模型资料以及 [提示缓存指南](https://developers.openai.com/api/docs/guides/prompt-caching)。Luna 费率与 r1 一致，新增 Sol 费率；模型名改由安装配置指定，预扣下限按所选模型费率计算。缓存写入按默认 30 分钟有效期计价，指定自定义缓存时长或后台模式的请求在发送前直接拒绝。Standard 全球定价、仅用户函数工具、未知 usage 保留预扣上限、账单另存等原则不变；r1 保留给已按旧版计价的历史记录。

2026-12-03 新增 [价格修订 r3](../../../packages/contracts/p0/official-model-prices-r3.json)，仅覆盖已观察到的 `gpt-6.2-sol / ultrafast` 全球文本与用户函数响应，缓存写入仍按默认 30 分钟计价。生效窗口从 [官方发布](https://developers.openai.com/blog/how-i-stay-in-the-flow-with-ultrafast) 次日的太平洋时间午夜起，至 [官方促销截止](https://developers.openai.com/api/docs/pricing.md#ultrafast-promotion-pricing-data) 的 2027-03-01 太平洋时间午夜止。旧 r2 下的未知结果可以按原请求登记时间与供应商请求 ID，在当前授权和证据下补充计价；Standard 价格、档位限制、预扣与供应商账单处理原则不变。
