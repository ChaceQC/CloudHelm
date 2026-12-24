# CloudHelm 桌面端全面审查与整改方案

这份报告针对当前桌面端（`apps/desktop/src/`）做了三个方向的逐文件核查：

1. **前后端 API 一致性与功能完整性**：拿前端 `api.ts` / `types.ts` 和后端 `services/hub-api/routes_*.py`（23 个路由文件、180 个接口）逐一比对，查出协议不匹配、类型漏字段、后端写了但前端没接的功能，以及前端做到一半缺闭环的地方。
2. **界面布局与信息架构**：拆解为什么现在打开桌面端“满屏平铺、找不到重点”，给出导航收口方案、7 个重灾区页面的具体改法，以及全局壳层的交互短板。
3. **提示文案与硬编码问题**：揪出写死 `WSL` / `Ubuntu` / 演示项目名（“便签”“观星手册”）/ 内部代号（`L3`、`p1-hub-api-r28`）的地方，以及一股 AI 味、满屏后端字段名和黑话的提示语，并给出直接可替换的大白话对照表。

---

## 一、前后端 API 一致性与功能缺口

整体来看，前端对后端接口的覆盖率不低（约 97% 的后端接口都接上了，`api.ts` 里也没有未使用的死函数），但仍有几处明确的**协议缺口、类型漂移和功能半成品**。

### 1.1 协议与类型不一致

| 问题 | 前端位置 | 后端位置 | 实际影响与修法 |
|---|---|---|---|
| **请求层不支持 `PATCH` 方法** | `apps/desktop/src/types.ts:346`、`api.ts:8-13` | `services/hub-api/routes_projects.py:77`（`PATCH /api/projects/{project_id}`） | `HubRequest.method` 写死了 `"GET" \| "POST"`，导致项目重命名接口根本调不通。把 `method` 扩成 `"GET" \| "POST" \| "PATCH"`（同时确认 Tauri Rust 侧 `hub_request` 支持 `PATCH`）。 |
| **`ResourceVector` 漏了并发槽位字段** | `apps/desktop/src/types.ts:742-747` | `packages/contracts/p0/resource_contracts.py:15` | 前端只写了 `memory_mib`、`cpu_millicores`、`disk_bytes`、`pids`，漏了 `heavy_slots`、`preview_slots`，展示资源配额时不完整。补齐这两个字段。 |
| **`CompositionView` 漏了 7 个元信息字段** | `apps/desktop/src/types.ts:68-78` | `packages/contracts/p2/composition.py:30` | 缺少 `command_id`、`control_revision`、`input_set_ref`、`project_id`、`task_id`、`version`、`work_item_id`。按后端模型补齐。 |
| **`WorkspaceHandoffRecord` 漏了规格字段** | `apps/desktop/src/types.ts:538-548` | `packages/contracts/p2/handoffs.py:48` | 缺少 `takeover_spec` 和 `return_spec`。按后端模型补齐。 |
| **`Project` 漏了创建者和版本字段** | `apps/desktop/src/types.ts:46-49` | `packages/contracts/p1/identity_contracts.py:41` | 缺少 `owner_user_id`、`schema_revision`。按后端模型补齐。 |
| **类型命名与后端反着来** | `apps/desktop/src/types.ts:238-241, 257` | 后端 `DeliveryObject` | 前端把快照里的摘要对象叫 `DeliveryObject`，却把真正的后端 `DeliveryObject` 叫成 `DomainObject`，后期维护极易看混。建议重命名对齐（如 `DeliverySummaryItem` 和 `DeliveryObject`）。 |
| **存在未使用的死类型** | `apps/desktop/src/types.ts:852` | — | `DeploymentPreflight` 在全前端没有被任何文件引用，直接删掉或接入预检展示。 |

### 1.2 后端已实现、但前端完全没接的功能

1. **项目重命名**
   - 后端接口：`PATCH /api/projects/{project_id}`（`services/hub-api/routes_projects.py:77`）
   - 现状：创建项目之后，在桌面端里**永远改不了项目名**。
   - 怎么修：补上 `PATCH` 支持后，在「项目设置」顶部增加“项目基本信息”卡片，允许有权限的用户修改项目名称。

2. **独立发起预览 & 手动停止预览环境**
   - 后端接口：
     - `POST /api/tasks/{task_id}/candidate-previews`（`services/hub-api/routes_previews.py:118`）
     - `POST /api/tasks/{task_id}/development-previews`（`services/hub-api/routes_previews.py:124`）
     - `POST /api/preview-environments/{environment_id}/stop`（`services/hub-api/routes_previews.py:136`）
   - 现状：桌面端只能在人工测试流程（`HumanTestRound.tsx`）里被动查看预览、撤销访问令牌，既不能在任务里直接起一个候选/开发预览，也不能手动停掉预览容器释放机器资源。
   - 怎么修：在任务详情的“验收与测试”页增加“启动预览”按钮，在预览环境状态卡里增加“停止预览环境”按钮。

3. **动态调整运行中的资源预留（扩缩容）**
   - 后端接口：`POST /api/resource-reservations/{reservation_id}/adjustments`（`services/hub-api/routes_resources.py:43`）
   - 现状：前端能创建和查看资源预留，但不能调整。
   - 怎么修：在资源预留明细卡片中补充“调整配额”操作弹窗（低频功能，收在展开/更多操作里即可）。

### 1.3 前端功能半成品（缺闭环）

1. **项目成员列表没有分页**
   - 位置：`apps/desktop/src/ProjectMembersPanel.tsx:37`
   - 问题：后端 `GET /api/projects/{project_id}/role-bindings` 支持 `after` / `limit` 游标分页并返回 `next_cursor`，但前端写死了单次请求，既没传 `after` 也没做“加载更多”。成员一旦超过 50 个，后面的成员在界面上完全看不到。
   - 怎么修：参照 `useHub.ts:425` 对项目列表的分页写法，补上 `next_cursor` 状态和“加载更多”按钮。

---

## 二、界面布局与信息架构重构

### 2.1 为什么现在看着“全是平铺、非常乱”？

核心原因有三个：

1. **15 个页面平级堆在侧边栏，没有分层**：`lib/navigation.ts` 定义了 15 个平级页面，侧边栏只粗暴分了“日常工作（4 项）”和“设置与排障（8 项）”。项目配置、全局配置、CI、合并队列、交付对象、部署计划、远端节点、操作核对、业务事件全混在一起；还硬在顶栏塞了一个 `ch-underlying-bar` 切换条把 4 个完全不同的页面粘在一起。
2. **页面内部全是“一竿子捅到底”的单列瀑布流**：`DeployHubPanel`、`PlanPanel`、`ProjectSettingsPanel`、`ConnectionPanel`、`OperationPanel` 都是从上到下垂直堆叠，概览、操作、表单、明细列表、原始 JSON 全部铺在同一屏里，滚轮要滚很久。
3. **“折叠框套 Tab 再套子 Tab”的套娃**：`TaskPanel` 和 `ProjectIncidents` 为了遮丑，把核心功能塞进一个 `<details>` 折叠框，展开里面是一排 Tab，点进 `AgentPanel` 里面又是一排子 Tab，常用功能藏得深，展开后又挤成一团。

### 2.2 导航树重构（15 个平级页 → 6 个一级入口）

把侧边栏收拢为 **4 个日常主导航 + 2 个独立中心**，彻底删掉顶栏突兀的 `ch-underlying-bar`：

| 改前页面（`AppPage`） | 改后位置（一级导航 → 二级菜单） | 调整说明 |
|---|---|---|
| `inbox` | **待办总览**（一级） | 保持为登录后默认首页 |
| `tasks` | **研发任务**（一级） | 保持左右分栏，右侧详情去掉折叠框改为顶层 4 Tab |
| `deploy` | **发布与环境**（一级） | 改为“左侧环境列表 + 右侧当前环境详情”分栏 |
| `incidents` | **运维与故障**（一级） | 保持左右分栏，右侧详情去掉折叠框改为 5 Tab |
| `settings` | **设置中心**（一级）→ `项目基本信息与自动化` / `默认代码来源` | 在设置中心内拆成两个独立子页，不再拼成超长表单 |
| `members` | **设置中心**（一级）→ `成员与权限` | 移入设置中心 |
| `models` | **设置中心**（一级）→ `模型配置` | 移入设置中心（全局配置，不依赖选中项目） |
| `github_actions` | **设置中心**（一级）→ `集成与 CI` | 移入设置中心 |
| `connection` | **设置中心**（一级）→ `连接与服务状态` | 未连接时独立全屏引导；连上后收进设置中心 |
| `merge_queue` | **排障工具箱**（一级）→ `合并队列` | 移入排障工具箱，删掉 `ch-underlying-bar` |
| `delivery` | **排障工具箱**（一级）→ `交付对象 (Release/配置/环境)` | 移入排障工具箱 |
| `plans` | **排障工具箱**（一级）→ `历史部署计划` | 移入排障工具箱（同时在“发布与环境”里可直达单环境计划） |
| `targets` | **排障工具箱**（一级）→ `远端节点与隧道` | 移入排障工具箱 |
| `operations` | **排障工具箱**（一级）→ `操作核对` + **全局右侧抽屉** | 点击任意操作 ID 时优先从右侧滑出抽屉，不打断当前页面 |
| `events` | **排障工具箱**（一级）→ `业务事件` + **底栏快捷抽屉** | 点击底栏事件游标直接滑出抽屉，需要全屏排查再去排障工具箱 |

### 2.3 7 个重灾区页面的逐页改法

#### 1. 研发任务页（`TaskPanel.tsx` + `TaskAutoSummary.tsx`）
- **现在的问题**：顶部塞 5 个按钮；下面平铺摘要、取消提示、人工测试，底部用一个 `<details>` 吞下 `AgentPanel`、`VerificationPanel`、`HumanTestPanel`、合入进度和资源。
- **改法**：
  - **顶部固定**：任务标题、状态标签、主按钮（启动 / 继续）；次要和危险操作（取消、删除、刷新）收进右侧 `···` 菜单。
  - **主区域（直接 4 个一级 Tab，去掉外层 `<details>`）**：
    1. `概览`：精简版进度条 + 当前卡点提示 + 最新验收/完成报告摘要。
    2. `开发与会话`：直接放重构后的 `AgentPanel`。
    3. `验收与测试`：合并自动验收（`VerificationPanel`）和人工测试（`HumanTestPanel`）。
    4. `合入与资源`：合并队列进度、资源占用、阻塞项、底部折叠的原始 JSON。
  - **收进右侧抽屉**：代码差异对比（`DiffViewer`）改为全高抽屉，看代码更宽敞。

#### 2. Agent 开发面板（`AgentPanel.tsx` 904 行 + 两个强耦合子组件共 1261 行）
- **现在的问题**：全前端最臃肿的页面。预算条、5 条提示横幅、3 个子 Tab、需求修订、工作计划、候选组合、Diff、消息、Session 列表、行内回复表单、Run 列表、原地展开的实时流和工具时间线全挤在一个窄栏里。
- **改法**：
  - **顶部固定**：单行紧凑预算条（点击看费用明细气泡）+ 2 个主按钮（继续推进 / 新建会话）。
  - **主区域（4 个平级子 Tab）**：
    1. `会话与运行`：改为 **左列表 + 右详情** 两栏。左侧只显示 Session 和 Run 列表（角色、状态、时间）；右侧专门展示选中 Run 的实时日志流、进度和工具调用时间线，不再在列表里原地撑开。
    2. `规划与组合`：放需求修订、工作计划、候选组合（单 Agent 模式下默认弱化或隐藏）。
    3. `审查与返工`：放 `AgentSpecialistAndRework`。
    4. `工作区接管`：放 `WorkspaceControlDrawer`。
  - **收进弹窗/抽屉**：行内“补充意见并继续”表单改成轻量弹窗；`DiffViewer` 收进右侧抽屉；非阻断性提示折叠起来，不要一进来就铺 5 条横幅。

#### 3. 发布与环境页（`DeployHubPanel.tsx` + `EnvironmentDeployCard.tsx`）
- **现在的问题**：顶部 4 按钮 + 4 指标卡，下面把所有环境的完整操作卡片（版本、配置缺失、审批、探针、部署按钮）全量垂直铺开，环境一多页面极长。
- **改法**：
  - **顶部固定**：紧凑指标条 + “绑定新环境 / 接入新节点”按钮。
  - **主区域改为左右分栏**：左侧（约 280px）列环境清单（环境名、节点在线绿点、待审批/缺配置红点，支持“只看待处理”筛选）；右侧展示选中环境的详情，分两个 Tab：`当前状态与部署` 和 `历史部署计划`。
  - **收进右侧抽屉**：点击顶部“已打包版本”指标卡时，从右侧滑出 Release 列表，不再堆在页面最底部。

#### 4. 部署计划详情页（`PlanPanel.tsx` + `PlanReviewSections.tsx`）
- **现在的问题**：没有任何 Tab，单列从上到下硬堆 13 个区块（已部署应用、观测、操作、收尾、批准信息、步骤条、摘要复制、6 项策略、版本对比、基线、规格、审批表单、JSON）。
- **改法**：
  - **顶部固定**：计划标题、状态、关键 ID、主操作按钮（批准 / 取消 / 核对）。
  - **主区域分 3 个 Tab**：
    1. `执行与观测`（默认）：已部署应用、运行观测、执行步骤条、收尾确认、待批准表单。
    2. `变更与规格`：版本对比、环境前后差异、部署规格。
    3. `策略与元数据`：批准记录、超时与失败策略、摘要复制、底部折叠的原始 JSON。

#### 5. 运维与故障页（`components/ProjectIncidents.tsx`）
- **现在的问题**：右侧详情堆完诊断结论、处置栏、恢复进度、修复进度后，又用一个 `<details>` 折叠框包了 6 个子 Tab。
- **改法**：
  - **顶部固定**：故障标题、级别、快捷处置栏（批准重启 / 发起修复 / 认领）+ 紧凑的恢复状态吸顶条。
  - **主区域去掉 `<details>`，直接 5 个 Tab**：`诊断与调查`、`日志与指标`、`通知与探测`、`重启与修复`、`关联与预算`。

#### 6. 连接与会话页（`ConnectionPanel.tsx` + `BackupViewer.tsx`）
- **现在的问题**：连上 Hub 后，页面里还同时平铺着连接表单、离线备份查看器（211 行）、当前会话、7 项服务健康状态、分组权限明细表。
- **改法**：
  - **未连接时**：保持居中引导卡片，把离线备份工具收进底部按钮弹窗。
  - **已连接后（在设置中心内）**：主区只留 2 张清爽卡片——`当前连接与会话` 和 `Hub 服务健康状态`。`修改连接地址`、`查看权限明细`、`离线备份工具` 全部做成按钮触发的弹窗或抽屉。

#### 7. 项目设置页（`ProjectSettingsPanel.tsx` + `SourceImportSelector.tsx`）
- **现在的问题**：把自动化策略表单和 247 行的源码导入组件硬拼成一个超长单列页。
- **改法**：在设置中心拆成两个二级菜单——`项目基本信息与自动化`（内部按“基本信息 / 研发默认策略 / 自动推进上限 / 默认发布环境”分卡片）和 `默认代码来源`。

### 2.4 全局壳层的 4 个交互短板

1. **顶部横幅无上限堆叠（`GlobalBanners.tsx`）**：离线、Worker 离线、报错、多条待确认操作、预览清理全往顶部叠，极端情况会吃掉 200px+ 的视口高度。**改法**：顶部最多同时显示 1 条最高优先级的阻断横幅，其余提醒合并进一个可展开的“系统提醒 (N)”胶囊或底栏消息中心。
2. **`App.tsx` 缺少统一的抽屉容器**：现在查一个操作 ID、看一个事件或 Diff 都要整页跳走，跳回来上下文全丢了。**改法**：在顶层加一个统一的 `DrawerHost`（右侧滑出），支持 `operation`、`events`、`diff`、`releases`、`permissions` 五种抽屉。
3. **顶栏状态胶囊重复（`ShellHeader.tsx`）**：右侧同时放了 `stackHealth` 和 `hub.connection` 两个胶囊，点哪个都是跳连接页。**改法**：合并成一个“连接与健康”状态胶囊，正常显示 `在线 · 远端 X/Y`，异常高亮原因。
4. **命令面板（`CommandPalette.tsx`）**：导航改完后同步改成层级路径（如 `设置中心 / 模型配置`），并补充“新建任务”“新建项目”“刷新”等快捷动作。

---

## 三、提示文案与硬编码环境字眼清理

这一块是用户体感最差的地方，全前端扫下来主要有三类毛病：

### 3.1 硬编码开发环境、内部代号和演示项目名（最高优先级，立刻改）

别人实际部署后根本不关心作者本地用不用 WSL，也不知道 `L3`、`p1-hub-api-r28`、“便签”“观星手册”是什么。

| 分类 | 文件与行号 | 当前原文 | 建议改成 |
|---|---|---|---|
| **写死 WSL / Ubuntu** | `ConnectionPanel.tsx:134, 150` | `当前地址为本机回环 HTTP（WSL 联调）...` / `仅用于本机 WSL 回环开发调试` | `当前是本机 HTTP 地址，允许本机 HTTP 后即可连接；正式环境请使用 HTTPS。` / `仅用于本机调试` |
| **写死 WSL** | `lib/status.ts:269` | `若连接本机 WSL 回环服务（127.0.0.1 / [::1]）...` | `如果连接本机 HTTP 服务（127.0.0.1 / [::1]），请先勾选「允许本机 HTTP 连接」。` |
| **写死 WSL 和启动脚本** | `GlobalBanners.tsx:108` | `请先在 WSL 启动 Worker（如 ./scripts/cloudhelm.sh up）。` | `后台 Worker 未在线，相关任务会暂时排队；请检查服务端 Worker 是否已启动。` |
| **写死 WSL 和内部脚本名** | `BackupViewer.tsx:189, 219` | `请导入 WSL 维护命令 list、verify、restore 或 p4_backup_drill 的 JSON 输出...` | `请导入服务端备份维护命令生成的 JSON 输出（支持列表、校验、还原和演练结果）。` |
| **写死 WSL** | `RemoteSshBootstrapModal.tsx:289` | `SSH 反向隧道（适合本机 WSL 无公网 IP）` | `SSH 反向隧道（适合 Hub 所在机器没有公网 IP）` |
| **写死 WSL / Ubuntu 默认值** | `VerificationEnvSection.tsx:20, 22` | `useState("wsl-verify-env-1")`、`WSL Ubuntu 24.04 隔离候选验收环境` | 改为通用占位值 `verify-env-1`、`隔离候选验收环境` |
| **裸露内部协议号** | `ConnectionPanel.tsx:255`、`GlobalBanners.tsx:97`、`lib/status.ts:292` | `p1-hub-api-r28`、`p1-sync-r1` | 普通界面不要展示内部协议号，直接写 `当前桌面端与 Hub 服务端版本不兼容，请升级到同一版本。` |
| **裸露内部阶段/层级代号** | `InboxDeliveryCards.tsx:117, 185`、`PlanApproval.tsx:126`、`lib/status.ts:403` | `L3 部署预检`、`L3 预检明细`、`重启 L3 服务` | `部署前预检`、`部署前预检明细`、`重启目标机部署服务` |
| **裸露内部脚手架编号** | `SourceImportSelector.tsx:221` | `内置参照全栈脚手架（p0-reference-input-set-r1）` | `内置示例项目（Notes 全栈脚手架）` |
| **演示项目名写死进通用平台** | `IncidentRestarts.tsx:36, 44`、`lib/status.ts:248-249, 254, 327-334, 371` | `按原镜像重启便签后端`、`期间便签读写会短暂中断`、`观星手册的离线 Dockerfile`、`改名便签暂不支持自动修复` | 全部改成通用表述：`按原镜像重启后端服务`、`期间服务读写会短暂中断`、`当前项目暂不支持自动修复` 等 |

### 3.2 GPT 味、论文黑话和“把用户叫人类”（共 22 处）

- **把用户叫“人类”**（重灾区：`HumanTestRound.tsx:167, 198, 228`、`HumanTestConclusionForm.tsx:76`）：
  - `最近人类活动` → `最近操作时间`
  - `记录实际人类活动` → `标记仍在测试`
  - `Agent 不代填人类结论` → `Agent 不会代填人工测试结论`
- **满屏“回执”**（重灾区：`PlanCloseout.tsx:50, 66, 85, 86, 91`、`AgentPanel.tsx:47, 691, 746`、`lib/status.ts:244, 262`、`ReceiptCenter.tsx:381`）：
  - `节点回执` / `构建回执` / `准备回执` / `已登记回执` → 按具体对象改成 `节点上报结果` / `构建结果` / `准备进度` / `已记录结果`
- **生硬黑话与免责废话**：
  - `空基线`（`lib/status.ts:806`）→ `空环境（没有已运行的旧服务）`
  - `目标基线 SHA`（`MergeQueueDetail.tsx:333, 348`）→ `目标分支当前提交`
  - `事实归档权限`（`InboxActionCard.tsx:80`）→ `验收归档权限`
  - `授权范围已清理`（`GlobalBanners.tsx:79`）→ `登录已失效`
  - `项目采用严格 FIFO 集成`（`lib/status.ts:703`）→ `项目按先后顺序逐个合入`
  - `当前结果为 unknown / 待核对`（`OperationPanel.tsx:324`）→ `执行结果尚未确认`

### 3.3 界面直接裸露后端 API 字段名和权限码（共 40 处）

普通用户看表单不需要看数据库字段名和反引号，目前重灾区集中在：
- `AgentSpecialistAndRework.tsx`（9 处，如 `候选版本 ID (\`candidate_id\`)`、`准备证据 ID (\`setup_evidence_ref.object_id\`)`）
- `DeliveryConfigFields.tsx`（4 处，如 `目标环境绑定 (\`binding_id\`)`、`预期当前配置修订 (\`expected_config_revision\`)`）
- `ModelConfigModal.tsx`（4 处）、`VerificationEnvSection.tsx`（4 处）、`RemoteSshBootstrapModal.tsx`（3 处）、`CreateDeliveryModal.tsx`（3 处）、`SourceImportSelector.tsx`（3 处）
- `ProjectMembersPanel.tsx:119`、`AgentPanel.tsx:438, 440`、`HumanTestPanel.tsx:156`、`VerificationPanel.tsx:142`（直接把 `operation.query`、`resource.read`、`workspace.write`、`project.manage` 贴在提示里）
- `lib/status.ts` 多处错误提示（如 `仅 \`submitted\` 状态...`、`\`start_before\` 必须晚于...`、`\`source_ref.revision\` 需为...`）

**统一改法**：所有表单标签去掉括号里的反引号字段名，直接写中文；所有权限报错改成“当前账号没有 XX 权限”；所有错误提示里的英文状态/字段名翻译成用户看得懂的中文。

---

## 四、建议的分阶段落地顺序

为了避免一次性大改把现有功能改挂，建议按投入产出比拆成 3 个阶段推进：

1. **第一阶段：文案大扫除 + API 小修（1～2 天，立刻见效）**
   - 清理全部 `WSL` / `Ubuntu` / `L3` / `p1-hub-api-r28` / “便签”“观星手册” 硬编码。
   - 替换全部“人类”“回执”“基线”“事实”和 40 处反引号字段名/权限码。
   - 补齐 `types.ts` 缺失字段、删掉死类型 `DeploymentPreflight`、给 `ProjectMembersPanel` 加上游标分页。
2. **第二阶段：导航收口 + 全局抽屉 + 功能闭环（2～3 天）**
   - `AppPage` 收口为 6 个一级入口（新建「设置中心」和「排障工具箱」），删掉 `ch-underlying-bar`。
   - 加上全局 `DrawerHost`（操作核对、业务事件、Diff、Release），合并顶栏重复胶囊，收拢 `GlobalBanners`。
   - 放开 `PATCH` 支持，补上项目重命名、独立启动/停止预览环境入口。
3. **第三阶段：重灾区页面逐页瘦身（3～5 天）**
   - 按优先级依次改造：`TaskPanel` + `AgentPanel`（去 `<details>` 套娃、Run 改左右分栏）→ `DeployHubPanel`（改环境左右分栏）→ `PlanPanel`（拆 3 Tab）→ `ProjectIncidents`（去折叠拆 5 Tab）→ `ConnectionPanel` 与 `ProjectSettingsPanel`。
