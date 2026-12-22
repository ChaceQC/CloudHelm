# 桌面端与后台全自动流程改造计划

日期：2026-12-21

## 为什么要改

现在在桌面端走完一个需求从开发到上线，太折腾人了。

创建一个任务要先建成草稿，再手动点启动；多 Agent 协作要先点协调，再手动确认保存分工，再一个个进工作项点启动会话、选模型参数；代码写完以后，又要人手动勾选组合候选、回工作区销毁占着资源的开发环境、加入合并队列、到合并队列点“构建并验收”、手填审查理由点批准、点执行合入、进验证报告选报告、回任务页一个个点接受工作项、再点完成任务；到了上线，还要自己选一个“零预算草稿资源任务”做发布验证，再建 Release、再建配置修订、再填一堆版本号和状态摘要建部署计划、再点预检，最后才到批准部署。线上出了故障，还得在 6 个子页签里来回切。

根子上有两个问题：

1. **后台只做完单步就停了，不往下接。** 现在每个环节做完都只是发个事件，然后干等用户回到桌面端去点下一个按钮。
2. **桌面端是按后端数据表拼出来的。** 侧边栏摆了 11 个平级菜单，把任务、合并队列、交付对象、部署批准、远端节点、操作查询、业务事件全摊开，还把 `expected_environment_revision`、`expected_state_digest`、`resource_task_id`、ISO UTC 时间这些内部字段直接丢到用户脸上填。

这次改造**不保留旧的逐步手动模式，不做双模式兼容**。直接把整套流程改成以自动运行为主，人只管真正需要拿主意的事，其余全部交给 Hub 在后台自己跑完。

---

## 改完之后是什么体验

日常交付一个功能，人只需要做 **2 件事**：

1. **提需求**：输入标题和目标，点「提交并开始」。
2. **批上线**：等后台全部跑完后，在首页待办里看到“《XXX》已通过全部验收，环境预检全部通过”，核对改动、服务影响和数据库迁移，点「批准部署」。

中间所有的步骤，关掉桌面端也会由 Hub 和 DBOS 在后台一直推下去：

1. 提交任务后直接启动，不用先停在草稿。
2. 单开发直接用项目默认模型开工；选了多 Agent 协作就先让协调 Agent 拆分，分工校验通过后直接生效，并同时启动所有能开工的开发会话。
3. 开发 Agent 没交出有效候选且没触到上限时，后台自动接着跑下一轮，不用人反复点「继续推进」。
4. 多 Agent 各自交完有效候选后，后台自动组合；如果开发环境空闲但占着槽位，后台自动销毁释放；然后自动进合并队列、队首三方集成。
5. 队首集成提交一出来，后台自动跑构建和四阶段正式验收。
   - 验收失败或合并冲突时，在返工次数上限内自动生成返工说明并唤醒对应的开发会话去修。
   - 验收全部通过，直接自动合入目标分支，不用再手填合并审查表。
6. 合入完成后，后台自动关联这份报告、自动接受对应工作项、自动完成任务并生成唯一的完成报告。
7. 任务完成后，后台静默跑发布运行验证并生成不可变 Release。
8. 对于项目里已经绑定且节点在线的目标环境，如果新版本的配置结构和上一版兼容，后台自动沿用已有参数和密钥引用、取最新节点状态、自动建好待批准的部署计划，并把 L3 预检提前跑完。
9. 线上出现故障时，后台自动出预设诊断，并按项目限额自动拉起运维 Agent 做只读调查，直接把原因和“重启后端 / 发起修复”的建议摆到首页等审批。

### 哪些事依然必须由人拍板

自动化不等于放飞，下面这些事系统不会替人做决定，一定会停下来通知你：

- **批准部署上线**：真正改远端线上环境前，必须由有权限的人核对变更和预检结果后点头。
- **高风险线上运维动作**：重启线上服务、发起紧急修复、本机应急交还，Agent 只能查和提建议，不能自己动手。
- **真正卡住或有歧义的情况**：协调 Agent 判断需求有歧义、花光预算、连续无进展、自动返工超过次数上限、合并冲突没法自动解、外部执行结果处于 `unknown` 需要查证，或者新版本加了必填配置项/缺密钥槽位。
- **明确开启了人工测试策略的任务**：默认不开启；如果策略明确要求人工测试，就会停下来等测试人员提交结果。
- **敏感操作**：首次连接目标机核对 SSH 指纹、录入模型 API Key 或服务器凭据。

---

## 总体改动思路

### 1. 在后端加一个统一的自动推进工作流

不能在前端写“点一下调五个接口”，那样关掉窗口或者断网就会卡在半路。推进逻辑必须放在 Hub 服务端，走现有的 DBOS 队列和数据库事务：

- 新增 `modules/workflow/autopilot.py`，注册一个轻量 DBOS 工作流 `workflow.autopilot.v1`，跑在独立编排队列里，不抢模型槽和重构建槽。
- 每次核心状态落库时（比如初始工作项就绪、一轮 Agent 结束、组合完成、队首准备完成、正式验收通过或失败、合入成功、任务完成、发布验证完成、故障打开），在**同一个数据库事务**里顺手把下一步推进任务塞进队列，并带上固定的幂等键（比如 `auto-enqueue-{candidate_id}`、`auto-verify-{attempt_id}`、`auto-merge-{attempt_id}`）。
- 推进步骤每次只干一件事，动手前都重新查一遍当前数据库里的真实状态：
  - 任务是不是被暂停或取消了？
  - 原发起人的账号和权限现在还有效吗？
  - 有没有人在接管编辑工作区？
  - 预算、续跑轮次、返工次数到上限了吗？
- 只要有一项不满足，就立刻停下，把停下来的具体原因和下一步建议写清楚，展示到桌面端首页的待办里。

### 2. 给项目补一套默认运行配置

把每次建任务、启会话、发版本、查故障都要重复填的东西，收拢到项目设置里（新建项目时自动给一套能直接用的默认值）：

- 默认代码来源（已有导入记录时自动选中最新有效的源码）；
- 默认任务预算和币种（比如 `10 USD`）；
- 默认协作方式（单开发直跑 / 多 Agent 自动协作）；
- 自动续跑轮次上限（比如单个工作项最多连续自动跑 8 轮）和自动返工上限（比如 3 次）；
- 自动准备部署的目标环境（默认覆盖项目下所有已绑定的正常环境）；
- 故障自动只读调查预算上限（比如 `2 USD`）。

### 3. 直接清掉旧流程包袱

按“开发阶段从空库装新版、不做旧版兼容”的做法，这次干脆利落地删掉拦路的历史设计：

- **不再强制草稿态**：常规提任务接口直接建完就启动。
- **去掉合入前的强制人工审查表**：正式验收全部通过且有效时，直接走合入。
- **去掉发布验证对用户任务列表的污染**：发布验证内部用的资源记录不再暴露成让用户手选的“新建零预算草稿”，从普通任务列表里彻底隐藏。
- **升级一套新的同版协议**：`API_SCHEMA` 升到 `p1-hub-api-r23`，空库建表直接更新 `database/migrations/hub_baseline.sql` 与 `0001_hub_baseline.py`，同步更新 OpenAPI、Rust 路由白名单和前端生成类型。

---

## 分阶段执行步骤

严格按 **阶段一 → 阶段二 → 阶段三 → 阶段四** 推进。每完成一个阶段都做定向验证，确认跑通再进下一阶段。

---

### 阶段一：把后端整条开发到完成的链路自动连起来

目标：发一个“提需求”的请求，不需要再点任何按钮，后台自动跑完开发、协作、组合、清理开发环境、入队、构建验收、返工修复、自动合入、接受工作项和完成任务；同时线上出故障后能自动完成初诊和只读调查。

#### 1.1 项目默认配置与自动推进底座

涉及文件：
- [database/tables.py](../../database/tables.py)、[database/models.py](../../database/models.py)、[database/permissions.py](../../database/permissions.py)
- [database/migrations/hub_baseline.sql](../../database/migrations/hub_baseline.sql)、[database/migrations/versions/0001_hub_baseline.py](../../database/migrations/versions/0001_hub_baseline.py)
- `packages/contracts/p1/projects.py`、`packages/contracts/p1/task_requests.py`、`packages/contracts/p1/sync.py`
- [modules/projects/tables.py](../../modules/projects/tables.py)、[modules/projects/commands.py](../../modules/projects/commands.py)、[modules/projects/queries.py](../../modules/projects/queries.py)
- 新增 `modules/workflow/autopilot.py`
- [modules/workflow/version.py](../../modules/workflow/version.py)、[modules/workflow/preflight.py](../../modules/workflow/preflight.py)、[services/hub-worker/runtime.py](../../services/hub-worker/runtime.py)

具体工作：
1. 在项目表加上默认自动化配置字段（默认预算、币种、默认协作方式、续跑上限、返工上限、故障自动调查预算、默认部署环境列表），并提供读写接口。
2. 给任务表增加 `is_internal`（用于区分内部资源占用任务，不展示给用户）和 `collaboration_mode`（`single` / `multi`），在任务读视图里补充面向用户的当前阶段字段（`stage`：`starting` / `planning` / `developing` / `composing` / `verifying` / `merging` / `completing` / `preparing_release` / `needs_attention` / `done`）和可读的等待/卡住原因（`attention`）。
3. 实现 `modules/workflow/autopilot.py` 并在 Hub Worker 注册 `workflow.autopilot.v1`：
   - 提供 `enqueue_autopilot(uow, client, action, subject_id, source_command_id, dedupe_key)`，在业务事务里直接入队。
   - 统一做好入口检查：重查任务状态、暂停/取消标志、人工接管状态、原触发者当前权限、权限版本和输入有效性，不符合就安安静静退出。

验证：
- WSL 跑空库初始化与 `scripts.p1.check_database`、`scripts.p1.check_public_contracts`；
- 写定向脚本验证同 `dedupe_key` 只执行一次，暂停、取消、撤权后排队中的自动步骤不会执行。

#### 1.2 建任务直接启动、自动分工开工、跨轮自动续跑

涉及文件：
- [modules/collaboration/lifecycle_commands.py](../../modules/collaboration/lifecycle_commands.py)
- [modules/collaboration/work_plan.py](../../modules/collaboration/work_plan.py)
- [modules/agent_runtime/application.py](../../modules/agent_runtime/application.py)
- [modules/agent_runtime/task_entry.py](../../modules/agent_runtime/task_entry.py)
- [services/hub-api/routes_tasks.py](../../services/hub-api/routes_tasks.py)

具体工作：
1. 改造 `POST /api/projects/{project_id}/reference-tasks`：
   - `source_operation_id` 和 `budget` 改为可选，不传就自动取项目最新有效源码和默认预算；
   - 接收 `collaboration_mode`（默认 `single`，可选 `multi`）；
   - 创建完任务、绑定初始输入后，在同一个事务里直接执行启动逻辑，任务建完就是 `active`。
2. `advance_initial` 把初始工作项改成 `ready` 时，入队 `autopilot`：
   - `single` 模式：自动用项目默认模型配置起一个开发 Session 并启动首轮 Run；
   - `multi` 模式：自动起一轮协调 Agent（`coordinator`）。
3. 协调 Agent 跑完后自动处理结果（在 `application.py` 的 `_finish()` 尾部触发 `autopilot`）：
   - 返回 `agent_plan_ready`：自动按协调建议调用 `work_plan` 校验并保存分工，紧接着对所有无前置依赖阻塞的开发工作项**一次性全部启动开发 Session 和 Run**；
   - 返回 `agent_human_decision_required`：停下来，把协调 Agent 列出的选项写进任务待办提示，等用户选。
4. 开发 Agent 跨轮自动续跑与依赖解锁：
   - `_finish()` 遇到 `agent_continue_required`、`turn_limit_reached` 或 `agent_run_deadline_exceeded`，且当前没有取消、没有预算不足、没有无进展循环、没超连续续跑上限时，自动排下一轮 Run；
   - 如果有工作项依赖另一项的候选，上游一交出有效候选，自动唤醒已经解除等待的下游开发工作项开工。

验证：
- 用 WSL 隔离数据库 + 预设模型输出，只发一次创建任务请求，验证单人直跑和双人协调分工两种路径都能一路自动跑到交出有效候选；
- 验证预算耗尽、连续无进展、需求有歧义、用户手动点暂停/取消时都能立刻停住。

#### 1.3 自动组合、自动清开发环境、自动入队、自动构建验收与自动返工

涉及文件：
- [modules/integration/composition.py](../../modules/integration/composition.py)、[modules/integration/composition_runtime.py](../../modules/integration/composition_runtime.py)
- [modules/integration/merge_queue.py](../../modules/integration/merge_queue.py)
- [modules/integration/merge_execution.py](../../modules/integration/merge_execution.py)
- [modules/integration/product_checks.py](../../modules/integration/product_checks.py)
- [modules/integration/check_execution.py](../../modules/integration/check_execution.py)
- [modules/workspaces/development_application.py](../../modules/workspaces/development_application.py)

具体工作：
1. **交完候选自动往后走**：
   - 单开发工作项交出有效候选（`agent_candidate_ready`）后，自动调用 `MergeQueueApplication.enqueue` 入合并队列。
   - 多工作项模式下，每当一项交出有效候选，就查一遍 `integration` 依赖的各项是不是全交齐了；全齐就自动发起 `compose` 组合；组合进入 `ready` 后自动把组合候选送入合并队列。
2. **自动清理占槽的开发环境**：
   - 队首三方集成完成（`_finish_prepare` 进入 `awaiting_evidence`）后，触发 `autopilot` 检查关联工作区有没有未销毁的开发环境；
   - 如果存在且没有正在进行的人工接管或未完成操作，自动发起 `dispose` 释放重任务槽，销毁完成后自动接着往下走；
   - 如果用户正在人工接管改代码，就先停住等用户交还。
3. **队首自动构建并正式验收**：
   - 槽位空闲且队首处于 `awaiting_evidence` 时，自动调用 `start_check(..., FinalCheckRequest)`，执行三镜像构建和四阶段正式验收。
4. **冲突和验收失败自动返工**：
   - 组合冲突、合并队列 `conflict`、或 `final_check` 跑完有失败用例时：自动撤回当前失效的队列条目，把冲突文件路径或失败检查项整理成结构化返工原因，只要没超过自动返工上限，就自动唤醒对应的开发 Session 继续修改并重新提交候选；
   - 超过返工上限，或者执行结果是 `unknown` 时，停止自动流程并通知用户处理。

验证：
- 隔离环境验证：开发交完候选后零人工操作，后台自动完成组合 → 清空闲开发环境 → 入队 → 三方集成 → 构建 → 四阶段正式验收；
- 模拟第 1 次验收失败，验证自动返工唤醒开发修复后第 2 次通过；模拟连续失败超上限后准确停住。

#### 1.4 验收全过自动合入与自动完成任务

涉及文件：
- [modules/integration/merge_queue.py](../../modules/integration/merge_queue.py)
- [modules/integration/merge_execution.py](../../modules/integration/merge_execution.py)
- [modules/integration/merge_validity.py](../../modules/integration/merge_validity.py)
- [modules/integration/check_execution.py](../../modules/integration/check_execution.py)
- [modules/collaboration/work_item_acceptance.py](../../modules/collaboration/work_item_acceptance.py)
- [modules/collaboration/completion_facts.py](../../modules/collaboration/completion_facts.py)、[modules/collaboration/control_commands.py](../../modules/collaboration/control_commands.py)

具体工作：
1. **移除合入强制人工审查限制**：
   - 改掉 `merge_queue.py` 和 `merge_execution.py` 里“没有 `IntegrationReview.approved` 就拒绝合入”的校验，只要队首集成提交对应的正式验收报告有效且失败数为 0（`view.usable` 且 `len(failed_check_ids) == 0`），就允许直接合入。
2. **正式验收通过自动合入**：
   - `execute_check` 的 `final_check` 落库成功且全项通过后，自动触发 `autopilot` 调用 `advance(action="merge", verification_report_id=...)` 把代码合入目标分支。
3. **合入后自动完成任务**：
   - `_finish_apply` 确认 `outcome == "merged"` 后，触发 `autopilot`：
     - 自动把这份验收报告设为任务选中报告；
     - 自动逐项接受这次合入覆盖的全部必需工作项；
     - 如果项目策略没有要求人工测试、也没有其他阻塞，自动调用 `complete_task` 生成唯一只读完成报告，把任务标成 `completed`。
     - 如果策略明确要求人工测试，就停在这里，把隔离预览和提交结论的入口推给测试人员；等测试人员提交 `passed` 或 `skipped` 后再自动完成任务。

验证：
- 跑一条完整后端集成测试：只调一次 `POST reference-tasks`，全程零手工干预，最终目标分支已更新、工作项全接受、唯一完成报告已生成、任务变成 `completed`。

#### 1.5 故障自动初诊与一键处置接口

涉及文件：
- [modules/operations/incidents.py](../../modules/operations/incidents.py)
- [modules/operations/investigation.py](../../modules/operations/investigation.py)
- [modules/operations/application.py](../../modules/operations/application.py)
- [services/hub-api/routes_restart.py](../../services/hub-api/routes_restart.py)、[services/hub-api/routes_repair.py](../../services/hub-api/routes_repair.py)

具体工作：
1. 故障一创建（`incidents.py` 写 `opened`），立刻入队 `autopilot`：只要项目配了默认模型和自动调查预算上限，且故障关联到了线上版本，就自动拉起运维 Agent 做一轮只读调查。
2. 把原来要分三四步点的操作合并成两个一步接口：
   - **一键批准重启后端**：在一个操作里自动补齐认领故障、确认未确认的通知、创建并批准重启请求（统一校验 `incident.respond` 和 `deployment.approve`）；
   - **一键发起线上修复**：在一个操作里自动认领故障、确认通知、基于线上实际运行版本创建修复任务并直接启动，之后交给阶段一的自动流水线把修复代码开发、验收、合入并备好新版本。

验证：
- 模拟机外 503 触发故障，确认自动跑完只读调查并产出建议；分别测试一键批准重启和一键发起线上修复。

---

### 阶段二：打通发布准备，把 8 步填表缩成 1 步批上线

目标：任务自动完成后，后台自动验证镜像、自动建 Release、自动复用兼容配置、自动建部署计划并提前跑完 L3 预检；同时后端提供一个「待我处理」汇总接口，桌面端打开就能一眼看到所有该拍板的事。

#### 2.1 隐藏内部发布验证任务 + 自动打包 Release

涉及文件：
- [modules/integration/product_checks.py](../../modules/integration/product_checks.py)
- [modules/integration/check_execution.py](../../modules/integration/check_execution.py)
- [modules/delivery/release_commands.py](../../modules/delivery/release_commands.py)
- [modules/sync/snapshot.py](../../modules/sync/snapshot.py)

具体工作：
1. `_resource_draft` 创建的发布验证资源草稿自动标上 `is_internal = true`，在 `snapshot.py` 的用户任务列表查询里默认过滤掉，以后用户任务列表里再也不会凭空冒出“发布验证 · abc123”这种草稿。
2. 任务进入 `completed` 且有已合入的正式验收报告时，`autopilot` 自动启动 `release_check`（发布运行验证）。
3. `release_check` 成功后，`autopilot` 自动拿核对好的构建、变体摘要、验收证据和运行配置调用 `create_release`，直接产出不可变 `Release`。

验证：
- 任务自动完成后，不点任何按钮，自动产出合法 `Release`；快照任务列表中看不到内部验证草稿。

#### 2.2 自动兼容配置推导、自动生成部署计划与自动 L3 预检

涉及文件：
- [modules/delivery/environment_commands.py](../../modules/delivery/environment_commands.py)
- [modules/delivery/deployment_planning.py](../../modules/delivery/deployment_planning.py)
- [modules/delivery/deployment_application.py](../../modules/delivery/deployment_application.py)
- [modules/delivery/deployment_readiness.py](../../modules/delivery/deployment_readiness.py)
- [services/hub-api/routes_delivery.py](../../services/hub-api/routes_delivery.py)

具体工作：
1. 在 `modules/delivery/` 实现一键准备部署计划的服务方法（并开放对应接口 `POST /api/projects/{project_id}/environments/{binding_id}/prepare-deployment`）：
   - 自动读该环境当前最新的节点观察（环境修订号、状态摘要、节点容量、可用密钥引用列表）；
   - 找到该环境上一版配置修订（首次部署时用 `Release` 验证配置里的参数默认值 + 节点上已匹配的密钥引用）；
   - 比对新 `Release` 的 `parameter_contract` 和 `secret_reference_contract`：
     - **完全兼容**：自动复用已有参数和密钥引用，创建/沿用配置修订，自动把执行截止时间设为当前时间 `+4 小时`，生成 `approval_pending` 状态的 `DeploymentPlan`；
     - **有新增必填参数或缺少密钥槽位**：不硬猜，直接返回缺哪几个字段（`missing_parameters` / `missing_secret_slots`），让用户在弹窗里只填那几个新增项后重新生成；
   - 部署计划一生成，立即执行一次只读 L3 预检并把最新预检结果存下来（前端打开计划直接看到绿灯结果，不需要再手动点一次“执行部署预检”）。
2. 新 `Release` 自动生成后，`autopilot` 遍历项目里已绑定且节点在线的默认目标环境，自动调用上面的方法把待批准计划和预检结果全部备好。
3. 简化部署批准接口 `POST .../approvals`：允许不传 `expires_at`（服务端自动计算为 `min(plan.start_before, now + 30 分钟, 当前审批人会话到期前 1 分钟)`），审批人只要确认摘要点一次按钮就能批准入队。

验证：
- 验证兼容版本自动跑通：Release 生成 → 自动建好部署计划并带完整 L3 预检结果 → 一次请求完成批准并由 Remote Agent 部署成功；
- 验证不兼容版本（新增必填参数）准确返回缺失字段，补填后顺利生成计划。

#### 2.3 新增「待我处理」聚合查询接口 + 同步 Rust 路由和 OpenAPI

涉及文件：
- 新增 `packages/contracts/p1/inbox.py`
- 新增 `modules/sync/inbox_queries.py`
- [services/hub-api/routes_sync.py](../../services/hub-api/routes_sync.py)
- [services/hub-api/contracts.py](../../services/hub-api/contracts.py)（协议升至 `p1-hub-api-r23`）
- [apps/desktop/src-tauri/src/security.rs](../../apps/desktop/src-tauri/src/security.rs)（放行新接口，同步 `API_SCHEMA`）
- 重新生成公开 OpenAPI 与 [apps/desktop/src/agent-contract.generated.ts](../../apps/desktop/src/agent-contract.generated.ts)

具体工作：
1. 新增只读接口 `GET /api/projects/{project_id}/inbox`，在单个只读事务里汇总当前项目所有需要人处理的事和正在自动跑的任务：
   - `running_pipelines`：正在后台自动推进的任务列表（带当前步骤和进度）；
   - `pending_approvals`：已预检完毕、等着点头上线的部署计划（带代码改动摘要、服务列表、有没有数据库迁移、预检结论）；
   - `config_needed`：新版本因为多了必填项或新密钥而没能自动生成计划的环境；
   - `incident_actions`：已经自动诊断完的线上故障，带“批准重启 / 发起修复”建议；
   - `task_attentions`：因为需求有歧义、花光预算、返工超限、冲突或结果 `unknown` 而停下来的任务；
   - `human_tests`：显式开启了人工测试、正在等测试人员填结论的任务。
2. 同步更新 Rust 原生桥白名单和桌面端自动生成的 TypeScript 类型。

验证：
- WSL 跑 `scripts.p1.check_public_contracts`、`scripts.p1.check_sync`；
- Windows 跑 `node apps/desktop/scripts/generate-agent-contract.mjs --check` 与 `cargo test --locked --offline`。

---

### 阶段三：重写桌面端交互，从“数据表后台”变成“待办中心 + 4 个主页面”

目标：平时用软件 95% 的时候只看首页待办和两三个主页面，不再满屏幕找按钮、不再手填内部字段、不再反复点“刷新查看结果”。顺手把界面上生硬难懂的提示语全改成大白话。

#### 3.1 重排侧边导航与状态同步

涉及文件：
- [apps/desktop/src/App.tsx](../../apps/desktop/src/App.tsx)
- [apps/desktop/src/components/Sidebar.tsx](../../apps/desktop/src/components/Sidebar.tsx)
- [apps/desktop/src/lib/navigation.ts](../../apps/desktop/src/lib/navigation.ts)
- [apps/desktop/src/useHub.ts](../../apps/desktop/src/useHub.ts)

具体工作：
1. 把侧边栏原来的 11 个平级菜单收拢成两层：
   - **常用主区（4 个）**：
     1. **待办总览**（连上后默认进这页，徽标显示真正要人处理的条数）；
     2. **研发任务**；
     3. **发布与环境**；
     4. **运维与故障**（从「业务事件」里独立出来）。
   - **底部折叠区「设置与排障」（默认收起）**：
     - 项目自动化设置、模型配置、成员权限、GitHub Actions、合并队列与底层对象、操作核对、业务事件、连接与会话。保留所有排障工具，但不挤占日常界面。
2. 在 `useHub.ts` 接入 `/api/projects/{project_id}/inbox`，收到 SSE 事件时自动刷新待办和正在跑的流水线进度，去掉页面里到处都是的“已排队，请点刷新”。

#### 3.2 新建首页「待办总览」

涉及文件：
- 新增 `apps/desktop/src/InboxPanel.tsx`
- 新增 `apps/desktop/src/components/InboxActionCard.tsx`
- 新增 `apps/desktop/src/components/PipelineStrip.tsx`

具体工作：
1. 顶部放醒目的「新建需求」按钮，紧跟着是一排正在后台自动跑的任务进度条（一眼看出哪个在开发、哪个在验收、哪个在打包）。
2. 下方按优先级排好所有**需要你拍板的卡片**：
   - 待上线部署卡：直接展示改了什么代码、要更新哪些服务、有没有数据库迁移、L3 预检各项是否全绿，右下角直接一个「批准部署」按钮；
   - 故障处置卡：直接展示故障影响、自动诊断原因和运维 Agent 建议，直接给「批准重启后端」「发起自动修复」按钮；
   - 缺配置卡：只展示新增的那几个参数输入框，填完点「保存并生成计划」；
   - 任务卡住/需求澄清卡：清楚写明为什么停了，给出对应操作（回复澄清、调高预算、查看冲突或接管代码）。
3. 没有任何待办时，清清爽爽显示“当前没有需要你处理的事项”。

#### 3.3 瘦身「新建需求」与重写「研发任务」主视图

涉及文件：
- [apps/desktop/src/CreateTaskModal.tsx](../../apps/desktop/src/CreateTaskModal.tsx)
- [apps/desktop/src/TaskPanel.tsx](../../apps/desktop/src/TaskPanel.tsx)
- [apps/desktop/src/AgentPanel.tsx](../../apps/desktop/src/AgentPanel.tsx)
- 精简或移入高级抽屉：[WorkPlanPanel.tsx](../../apps/desktop/src/components/WorkPlanPanel.tsx)、[CompositionPanel.tsx](../../apps/desktop/src/components/CompositionPanel.tsx)、[MergeTaskProgress.tsx](../../apps/desktop/src/components/MergeTaskProgress.tsx)、[AgentSessionModal.tsx](../../apps/desktop/src/AgentSessionModal.tsx)、[ReleasePreparation.tsx](../../apps/desktop/src/components/ReleasePreparation.tsx)

具体工作：
1. **极简「新建需求」弹窗**：
   - 主界面只有 3 项：需求标题、目标说明、协作方式（单开发自动 / 多 Agent 自动协作）；
   - 源码选择、预算修改、JSON 声明全部收进默认折叠的「高级选项」；
   - 提交按钮改成「提交并开始开发」。
2. **「研发任务」改成单条清晰的自动进度视图**：
   - 顶部用一条 5 步横向进度条代替原来的 4 个一级 Tab + 3 个二级 Tab：`启动 → 开发 → 验收 → 合入完成 → 准备发布`；
   - 主体区优先展示正常人关心的信息：当前正在自动做什么、实时输出摘要、代码改动 Diff、正式验收通过情况、当前费用和完成报告；
   - 遇到停下来的情况（比如需求澄清、预算耗尽、返工超限），顶部亮出清晰的提示条和对应操作按钮；
   - 平时不常用的底层内容（逐轮 Session/Run 列表、工具调用时间线、工作区人工接管编辑器、原始 JSON）收到底部可展开的「执行明细与人工干预」抽屉里；
   - 删掉主路径上所有被自动化替代的手动按钮（启动草稿、逐项勾选组合、入合并队列、点构建并验收、填合并审查表、选报告、逐个接受工作项、点完成任务）。

#### 3.4 重做「发布与环境」和「运维与故障」主视图

涉及文件：
- 新增 `apps/desktop/src/DeployHubPanel.tsx`（整合日常发布和环境管理）
- 重构 [apps/desktop/src/components/PlanApproval.tsx](../../apps/desktop/src/components/PlanApproval.tsx)、[apps/desktop/src/components/CreatePlanModal.tsx](../../apps/desktop/src/components/CreatePlanModal.tsx)、[apps/desktop/src/components/CreateDeliveryModal.tsx](../../apps/desktop/src/components/CreateDeliveryModal.tsx)
- 重构 [apps/desktop/src/components/ProjectIncidents.tsx](../../apps/desktop/src/components/ProjectIncidents.tsx)
- 新增 `apps/desktop/src/ProjectSettingsPanel.tsx`（管理项目默认自动化配置）
- [apps/desktop/src/lib/status.ts](../../apps/desktop/src/lib/status.ts)（把别扭的机器翻译式状态名和报错说明通顺改写）

具体工作：
1. **「发布与环境」以环境卡片为核心**：
   - 每个目标环境一张主卡片，清楚展示：节点在线状态、当前线上运行的版本、最新自动打好的待发布 Release、健康探测状态、一键「打开已部署应用」；
   - 有待批准部署计划时，直接在卡片里展开变更对比和已经自动跑完的预检结果，选个快捷有效期（默认 30 分钟，不让人看 ISO UTC 字符串）点「批准部署」即可；
   - 如果需要给环境手动升级到指定历史版本，点一下「部署其他版本」即可，后台自动处理配置复用和预检，完全隐藏 `expected_environment_revision`、`expected_state_digest`、`config_revision_id` 这些字段；
   - 「接入新节点 / 绑定新环境」放一个简洁引导入口。
2. **「运维与故障」直接面向决策**：
   - 选中一条故障后，第一屏直接看到：什么出了问题、影响哪个环境、预设诊断和运维 Agent 自动调查出来的结论，下面直接放「批准重启后端」和「发起自动修复」两个操作按钮；
   - 原来的 6 个子页签（通知时间线、日志与指标、历史重启记录、修复任务、排队与预算等）整理成下方折叠的排查详情区。
3. **顺手优化前端打包**：
   - 在 [apps/desktop/vite.config.ts](../../apps/desktop/vite.config.ts) 合理拆分代码包，顺带解决现在每次构建提示主包超过 500 kB 的问题。

验证：
- Windows 上运行 `npm.cmd run build`、`cargo test --locked --offline`、`cargo build --locked --offline --features custom-protocol`；
- 核对无控制台报错、所有新建和重构组件大小合理（不过度堆砌在单文件里）。

---

### 阶段四：端到端实测、同步旧脚本与清理过时文档

#### 4.1 后端全自动端到端验证（WSL Ubuntu）

新增 `scripts/p6_autopilot_check.py`，覆盖 4 个核心场景：
1. **单 Agent 全自动**：发 1 个创建需求请求，全程零手动干预，一直跑到任务 `completed`、自动产出 `Release`、自动备好待批准部署计划且 L3 预检全通过。
2. **多 Agent 协作与自动返工**：发 1 个多 Agent 需求，自动协调拆出前后端并齐发开工，候选齐备自动组合入队，模拟第 1 次验收失败触发自动返工，第 2 次通过后自动合入并完成任务。
3. **边界与刹车验证**：
   - 中途点暂停或取消，确认排队中的自动步骤立即刹停；
   - 模拟预算耗尽、需求歧义、连续返工超限，确认自动停下并出现在 `/inbox` 待办里；
   - 确认无论怎么自动推进，都不会未经人工批准就偷偷执行远端部署或重启线上服务。
4. **故障自动调查与一键修复**：触发故障后自动产出诊断与运维 Agent 调查结论，调一键接口直接完成重启或拉起自动修复流程。

同时复跑基础回归：`uv lock --check --offline`、`scripts.p0.check_decisions`、`scripts.p1.check_public_contracts`、`scripts.p1.check_workspace_git`、`scripts.p1.check_artifact_content`、`scripts.p1.check_database`、`scripts.p1.check_sync`。

#### 4.2 Windows 原生桌面端实测

启动真实空库 Hub + Worker + Windows Tauri 原生桌面端，真实走一遍新流程：
1. 打开软件进入首页待办总览 → 点「新建需求」只填标题和目标点提交；
2. 观察首页和任务页自动走完整个过程，中途关掉桌面端再重新打开，确认后台没中断；
3. 跑完后在首页待办卡片看版本差异和自动预检结果 → 点一下「批准部署」→ 观察远端部署完成并打开应用。

#### 4.3 清理旧脚本与重写使用说明

- 更新 `scripts/` 里依赖旧“先建草稿再启动 / 手填合并审查 / 手建 Release”的演练脚本，让它们适配新流程。
- 用自然好懂的话重写 [docs/development/p1-desktop.md](../development/p1-desktop.md) 和 [docs/development/demo-workflow.md](../development/demo-workflow.md)，删掉已经不存在的手动操作步骤，并同步更新 [PROJECT_PLAN.md](../../PROJECT_PLAN.md) 和 [PROJECT_PROGRESS.md](../../PROJECT_PROGRESS.md)。

---

## 实施时必须盯紧的 4 件事

1. **防止失控烧钱或死循环**：自动续跑轮次、自动返工次数、故障自动调查预算都要有硬上限，每次调模型和启动构建前仍然走原有的实时预算和权限校验，到上限就停下来通知人。
2. **保证随时刹得住车**：只要用户点了暂停、取消或撤回权限，版本号一变，队列里所有还没跑的自动步骤立刻失效，绝不能出现“刚点取消它又帮你把下一阶段启起来”的事故。
3. **遇到 `unknown` 立刻停住**：无论是构建、合并、发布验证还是远端部署，只要某一步结果不明，自动推进就地停住，把原操作核对入口推到待办中心，绝不盲目重跑。
4. **安全底线不能因为图省事而松动**：线上部署批准、线上服务重启、密钥隔离、SSH 指纹核验和本机应急授权，依然全部保持原样，Agent 永远无权越权操作。
