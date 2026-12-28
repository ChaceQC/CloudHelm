# 契约目录总览与校验

`packages/contracts/` 维护 CloudHelm 跨端和跨模块共享的数据模型、对外 OpenAPI 快照以及内置官方模型价格表。所有契约仅定义数据结构与纯校验规则，不依赖 `modules/`、`services/` 或数据库实现，保持单向依赖且无循环导入。目录说明另见 [packages/contracts/README.md](../../packages/contracts/README.md)。

## 1. 16 个业务域子包

| 子包目录 | 涵盖内容 | 核心设计决议 |
| --- | --- | --- |
| `common/` | 公共基类 `Contract`、`Identifier`、`Digest`、`Revision`、`delivery_digest` 与 `EngineeringRef`/`InputSet`/`EvidenceRecord` | — |
| `workflow/` | 命令持久化信封、业务事件信封与 DBOS 工作流派发参数 | — |
| `identity/` | 主体与权限模型、规范化请求摘要、幂等校验、当前登录会话与项目成员角色绑定 | [身份与权限](../decisions/identity-and-permissions.md) |
| `projects/` | 项目基本设置、自动化策略、`cloudhelm.project.json`（`project-descriptor-r2`）、Git 来源与部署分析 | — |
| `tasks/` | 任务生命周期控制、创建与修改请求、工作项记录与返工记录 | [任务控制](../decisions/task-control.md) |
| `workspaces/` | Git 提交与安全路径视图、工作区记录、文件操作请求、物理候选与人工接管交还 | — |
| `integration/` | 候选锁定、多工作项组合、按分支合并队列、正式验收（`verification-r2`）、产品检查、人工测试与 GitHub Actions | — |
| `releases/` | 通用构建定义（`build-definition-r6`）、构建记录、OCI 归档校验、镜像仓库来源、Compose（`cloudhelm.compose-r3`）与迁移链 | [迁移契约](../decisions/migration-contract.md) |
| `deployments/` | Release 清单、环境绑定、部署计划与预授权、就绪预检、托管密钥、步骤许可、取消与首装清理 | [许可时间协议](../decisions/permit-time-protocol.md) |
| `maintenance/` | 通用多服务重启、在线备份还原与回滚、本机应急维护与控制权交还 | — |
| `operations/` | 多源 HTTP/TCP 探针、配置漂移、脱敏日志与指标采样、故障单与多渠道告警、独立故障调查、修复与应急资源控制 | — |
| `agent/` | 连续会话树、运行中引导/排队输入、会话级实时流（`agent-session-stream-r1`）、工具脱敏完整 IO、动态子 Agent 编排、模型配置（`model-config-r2`）、计费与主会话/子 Agent/专员工具协议（`named-r7`、`named-subagent-write-r1`、`named-subagent-readonly-r1` 等） | [Agent 复用](../decisions/agent-reuse.md) |
| `execution/` | 宿主机资源池配额、执行器预留与释放协议（`resources-r2`）、开发存储引用 | [共享宿主资源](../decisions/shared-host-resources.md) |
| `nodes/` | Remote Agent 与独立开发 Runner 通道协议（`runner-channel-r3`）、SSH 引导与节点能力检查 | — |
| `sandboxes/` | 可变开发环境生命周期、应用预览访问策略与预览环境实例 | [预览访问](../decisions/preview-access.md) |
| `queries/` | 面向桌面端的项目概览（`overview-r1`）、游标分页列表、增量同步事件流（`sync-r1`）、待办聚合（`inbox-r1`）、交付进度、运维操作汇总与运行栈健康视图 | — |

## 2. OpenAPI 快照与内置定价数据

各接口协议版本与路径/操作/模型规模统一维护在[支持矩阵 §1](../acceptance/support-matrix.md#1-当前组件与协议基线)：

| 路径 | 说明 |
| --- | --- |
| `packages/contracts/openapi/hub.json` | Hub 对外 HTTP 接口 OpenAPI 快照 |
| `packages/contracts/openapi/remote.json` | Hub 面向 Remote Agent 的 `/remote/v1` 通道 OpenAPI 快照 |
| `packages/contracts/openapi/runner.json` | Hub 面向独立开发 Runner 的 `/runner/v1` 通道 OpenAPI 快照 |
| `packages/contracts/data/model_prices/official-model-prices-r2.json` | 内置官方模型标准档（`standard`）价格快照 |
| `packages/contracts/data/model_prices/official-model-prices-r3.json` | 内置官方模型高速档（`ultrafast`）价格快照 |

## 3. 契约校验入口

在 WSL `Ubuntu-24.04` 仓库根目录运行以下四项校验（均为纯离线静态/纯函数校验，不依赖外部数据库、模型或容器）：

```bash
# 1. 核心契约语法与五组业务规则（identity、resources、task、permits、preview），修订 contracts-rules-check-r1
uv run --locked --offline --no-sync python -B -m tests.contracts.rules

# 2. Hub、Remote 与 Runner 三份 OpenAPI 快照一致性（加 --export 可打印当前 Hub OpenAPI）
uv run --locked --offline --no-sync python -B -m tests.contracts.public_openapi

# 3. Git 文件视图、安全路径与大小限制校验
uv run --locked --offline --no-sync python -B -m tests.contracts.workspace_git

# 4. OCI 归档内容、摘要与成员上限校验
uv run --locked --offline --no-sync python -B -m tests.contracts.artifact_content
```

修改 `packages/contracts/openapi/hub.json` 后，还需在 Windows 仓库根目录同步桌面端生成类型：

```powershell
node apps/desktop/scripts/generate-hub-contract.mjs --check
```

更多集成测试与端到端检查入口见[日常检查与测试命令](checks.md)。
