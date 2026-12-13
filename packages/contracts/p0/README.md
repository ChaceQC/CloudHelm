# P0 框架适配草案与核心决定契约

本目录维护 P0.1 早期适配草案和 P0.3 核心决定契约，均用于阶段性规则建模与校验，本身不是已发布的产品协议。P0/P1 阶段评审结论见 [统一出口评审](../../../docs/acceptance/p0/exit-review.md)。

## P0.3 决定契约

`p0-decisions-r1` 由以下 Pydantic 模型组成，早期 P0.1 探针不会自动切换到这一版本：

| 源码文件 | 职责与对应设计文档 |
| --- | --- |
| `decision_common.py`、`engineering_contracts.py` | 公共标量、工程引用、InputSet 与证据适用性 |
| `core_contracts.py` | Runtime 输入输出、`accepted` 回执、等待以及恢复/续接时的身份映射 |
| `identity_contracts.py` | 规范化摘要、逐动作权限校验与幂等顺序；见 [身份决定](../../../docs/decisions/p0/identity-permissions-migrations.md) |
| `migration_contracts.py` | 线性迁移、五类状态查询与未知结果处理；见 [迁移决定](../../../docs/decisions/p0/migration-contract.md) |
| `resource_contracts.py` | 资源硬上限、配额预扣、未知扩容处理与磁盘分项释放；见 [资源决定](../../../docs/decisions/p0/resources-task-control.md) |
| `task_control_contracts.py` | Task 完成/取消、唯一完成报告及完成后禁止常规推进；见 [Task 决定](../../../docs/decisions/p0/task-control.md) |
| `permit_contracts.py` | PlanStep、时间映射、原许可核对及启动窗口；见 [许可决定](../../../docs/decisions/p0/time-preview-access.md) |
| `preview_contracts.py` | 预览访问路径、公开兑换元数据与逐代理撤销；见 [预览决定](../../../docs/decisions/p0/preview-access.md) |
| `delivery_contracts.py`、`emergency_contracts.py` | Release/环境配置分层、应急模式禁用与维护交还；见 [核心边界](../../../docs/decisions/p0/core-boundaries.md) |

`decision_schema.py` 汇总上述模型并导出 [decisions-r1.schema.json](decisions-r1.schema.json)。聚合类仅用于导出结构定义，不作为对外 API。模型中的纯函数不会授予权限、写数据库、停止进程或原子兑换票据，真实状态须由服务端适配层查询；JSON Schema 校验也不能替代跨字段业务规则检查。

在 WSL 仓库根目录执行 `uv run --locked --offline python -m scripts.p0.check_decisions` 可运行当前的 7 组校验脚本，覆盖范围与历史复现方式见 [P0.3 使用说明](../../../docs/development/p0-decisions.md)。该脚本只验证模型结构与纯函数规则，不涉及真实主机资源占用、模型计费或外部状态。

## P0.1 早期适配草案

以下文件作为历史基准保留，不会随 P0.3 新决定修改字节内容。

`runtime_contracts.py` 使用 Pydantic 校验 D01 §8 的 `RuntimeInput`、`TurnResult` 和 D01 §5.2 的 `accepted` 回执。消息和结果只携带带版本号与摘要的引用，不得把密钥、完整代码仓库或无限制的历史记录塞入工作流参数。其中的批次上限仅用于早期隔离实验，生产上限由后续阶段决定。

`remote-plan.schema.json` 是早期 Compose 与远端部署计划实验用的 JSON Schema。其中的时间域、身份及资源字段均为历史实验定义，与 P0.3 新决定独立维护，不会通过改版本号追认语义兼容；实验中的单机通信也不代表生产部署拓扑。

在 WSL 仓库根目录执行 `uv run --frozen python packages/contracts/p0/runtime_contracts.py` 可查看校验模型导出的 JSON Schema。契约源码受输入清单的 SHA-256 约束，修改时需新建输入与验证记录；业务接口、事件和数据库迁移在后续模块中单独维护。
