# CloudHelm 桌面端 UI/UX 全面改造执行方案

本文是 `apps/desktop` 的全量 UI/UX 改造施工清单，直接按阶段和步骤照着改即可。改造目标只有四条：

1. **先止血**：干掉弹窗提交自毁、拖选误关、整页重挂载丢草稿、状态文案串台、高危操作无确认。
2. **理顺底座**：拆掉全局 `busy` 写锁和全站查询风暴，修好 AI 流式阅读、日志查看和反馈降噪。
3. **补齐数据与导航**：后端补 8 处人类可读字段，砍掉「排障工具箱」，所有跨对象详情改右侧抽屉。
4. **重做核心页面与视觉**：给表单做减法，修 Windows 字体排版、深浅色对比度、原生控件和桌面分栏手感。

---

## 总进度路线图

| 阶段 | 范围 | 主要产出 | 依赖 |
|---|---|---|---|
| **Phase 1：止血修复** | 纯前端 | 弹窗不自毁、遮罩不误关、状态不串台、日志不洗屏、高危补确认、清未定义 CSS 变量 | 无，可立即开工 |
| **Phase 2：数据与流式底座** | 前端 + 轻量 Rust | 局部写锁、细粒度刷新、全站 AI 渲染 Markdown、修流式抢滚卡顿、降噪底栏与 Toast | Phase 1 |
| **Phase 3：后端可读字段补齐** | 后端 + OpenAPI + 前端类型 | 补齐环境名、Release 标题/时间、工具入参输出、Token 耗时、密文测模型、操作列表 | 可与 Phase 2 并行 |
| **Phase 4：导航重组与页面重做** | 纯前端 | 5 入口导航、抽屉化详情、瘦身新建需求/模型/节点表单、重构任务/发布/故障/密钥/探针 | Phase 2 + Phase 3 |
| **Phase 5：视觉系统与桌面手感** | 纯前端 + 轻量 Rust | Windows 中文排版、深浅色对比度、原生控件、去套娃边框、可拖拽分栏、键盘导航 | Phase 4 |

---

## Phase 1：止血修复（纯前端）

先把会直接导致**丢数据、误操作、报错看不到、显示张冠李戴**的硬伤全部修掉。

### Step 1.1 解耦 `hub.writable` 与 `busy`，根治弹窗提交瞬间自毁

- **涉及文件**：
  - `apps/desktop/src/useHub.ts`
  - `apps/desktop/src/App.tsx`
  - `apps/desktop/src/AgentPanel.tsx`
  - `apps/desktop/src/components/GlobalBanners.tsx`
- **具体改法**：
  1. `useHub.ts` 中拆分出 `connectedLive: connection === "live"` 与 `busy`，不再把 `!busy` 混进决定弹窗生死的 `writable`（保留 `can()` 对写按钮的限制，但绝不用于关闭弹窗）。
  2. 删除 `App.tsx` 第 182–186 行监听 `!hub.writable` 和 `connection` 自动执行 `setCreating(false)` / `setDeliveryModal(null)` / `setPlanModal(null)` 的 `useEffect`。弹窗只允许由以下情况关闭：用户点取消/关闭、提交成功回调、切换项目或登出。
  3. 删除 `AgentPanel.tsx` 第 209–211 行的 `if (!canLaunch) setLaunchOpen(false)`，改为在 `AgentSessionModal` 内部把 `!canAdvance` 显示在禁用提交按钮和顶部提示条上。
  4. `GlobalBanners.tsx` 第 235 行的 `<ConfirmDialog open={hub.writable}>` 改为 `open={Boolean(dispatch)}`，仅对确认按钮传 `disabled={!hub.writable}`。
- **验收**：
  - 在「绑定环境」「部署其他版本」「新建 Agent 会话」弹窗点提交，提交期间弹窗不消失、正常显示 loading；接口返回 `config_needed` 或报错时弹窗内正确展示缺失配置表单或错误提示；断网 1 秒后已打开的「新建需求」弹窗内容保留。

### Step 1.2 统一 `<ModalShell>`，消灭拖选误关与 Esc 连环关

- **涉及文件**：
  - 新增 `apps/desktop/src/components/ModalShell.tsx`
  - `apps/desktop/src/styles/components.css`
  - `apps/desktop/src/components/ConfirmDialog.tsx`
  - `apps/desktop/src/components/DrawerHost.tsx`
  - `apps/desktop/src/components/ReceiptCenter.tsx`
  - 全部业务弹窗：`CreateTaskModal.tsx`、`CreateProjectModal.tsx`、`CreatePlanModal.tsx`、`CreateDeliveryModal.tsx`、`AgentSessionModal.tsx`、`AgentReplyModal.tsx`、`ModelConfigModal.tsx`、`RemoteSshBootstrapModal.tsx`、`RemoteReconcileModal.tsx`、`MergeEnqueueModal.tsx`、`WorkItemAcceptModal.tsx`、`RequirementRevision.tsx`、`ConnectionPanel.tsx`、`InboxActionCard.tsx`、`IncidentDetailPane.tsx`、`BackupViewer.tsx`
- **具体改法**：
  1. 在 `components.css` 建立 4 档弹窗宽度类：`.ch-modal-sm (440px)`、`.ch-modal-md (580px)`、`.ch-modal-lg (760px)`、`.ch-modal-xl (920px)`，去掉仅靠 `min(560px, 100%)` 锁死宽度导致的 `maxWidth` 覆盖失效问题。
  2. 新建 `ModalShell` 组件，统一实现：
     - **防拖选误关**：在遮罩上同时记录 `onMouseDown` 的 `target === currentTarget`，只有按下和松开都在遮罩上才触发关闭；表单型弹窗默认 `closeOnBackdrop={false}`。
     - **脏表单挽留**：支持传入 `dirty?: boolean`，用户改了内容后点关闭或按 Esc，先弹二次确认“有未保存内容，确定放弃？”。
     - **Escape 栈隔离 + Focus Trap**：维护一个全局弹层栈（Module 级数组），按 `Escape` 只关闭栈顶弹层；打开时自动聚焦首个可交互元素，Tab 循环限制在弹层内，关闭后焦点回到触发按钮。
  3. 同步修正几个被压扁的弹窗宽度：
     - `ModelConfigModal` 改为 `size="lg"`（760px），删掉失效的 `style={{ maxWidth: 760 }}`；
     - `AgentReplyModal` 改为 `size="md"`（580px~640px），`textarea` 增至 `rows={7}`，补上 `Ctrl+Enter` 快捷提交、实时字数 `/ 4096` 与 `disabledReason`；
     - `RequirementRevision` 确认框改为 `size="lg"`，去掉全角空格拼接排版；
     - `MergeEnqueueModal`、`WorkItemAcceptModal` 改为 `size="md"`（640px）；`ConfirmDialog` 开放 `size` 参数。
- **验收**：在任意弹窗的输入框里按住鼠标拖选文字滑出弹窗外松手，弹窗不会关闭；抽屉里打开确认框按一次 `Esc` 只关确认框不关抽屉。

### Step 1.3 拆分状态字典，修掉全站显示错乱与假交互

- **涉及文件**：
  - `apps/desktop/src/lib/status.ts`
  - `apps/desktop/src/components/Primitives.tsx`
  - `apps/desktop/src/components/AgentSessionsSplit.tsx`
  - `apps/desktop/src/OperationPanel.tsx`、`apps/desktop/src/components/OperationDrawerBody.tsx`
  - `apps/desktop/src/TaskPanel.tsx`、`apps/desktop/src/components/ListPanes.tsx`
  - `apps/desktop/src/components/CommandPalette.tsx`
  - `apps/desktop/src/components/NotificationPolicy.tsx`
  - `apps/desktop/src/components/WorkspaceControlDrawer.tsx`、`apps/desktop/src/components/HumanWorkspaceEditor.tsx`
  - `apps/desktop/src/components/DeployedApp.tsx`
  - `apps/desktop/src/RemoteTargetsPanel.tsx`
  - `apps/desktop/src/components/DrawerContents.tsx`、`apps/desktop/src/EventsPanel.tsx`
  - `apps/desktop/src/components/RemoteTunnel.tsx`、`apps/desktop/src/components/WorkItemAcceptModal.tsx`、`apps/desktop/src/components/ArtifactReviewCard.tsx`、`apps/desktop/src/components/IncidentDetailPane.tsx`
- **具体改法**：
  1. **拆状态字典**：`status.ts` 中 `statusInfo(value, domain?)` 按 `domain: "common" | "task" | "run" | "operation" | "deployment" | "review" | "incident"` 分表查询：
     - 通用 / `run` / `operation` 下：`succeeded -> "已完成"`、`approved -> "已批准"`、`resolved -> "已解决"`；
     - 仅 `deployment` 域下 `succeeded -> "部署成功"`；仅 `review` 域下 `approved -> "审查通过"`；仅 `incident` 域下 `resolved -> "已恢复"`、`closed -> "已关闭"`；
     - `agent_owned` 默认改为 `"Agent 处理中"`（仅接管交还记录里写“已交还”）；
     - `TaskPanel` 和 `ListPanes` 在任务已取消/失败时不覆盖展示 `TASK_STAGE_LABELS["done"]`（「已完成」）。
  2. **修 `CommandPalette` 6 字劫持**：只有当输入匹配 ID 特征（不含中文和空格，且符合 `^[a-z0-9][a-z0-9_.:-]{5,}$` 或前缀 `op-`/`plan-`/`build-`/`workspace-`/`deployment-`/`actions-`）时，才把“核对操作”放到建议里，且排在匹配的页面/任务之后，不抢占回车第 1 位。
  3. **修 `NotificationPolicy` 静默 UTC 错位**：输入框改为本地时间（标签写「静默截止时间」），提交时用 `new Date(localStr).toISOString()` 正确转成带 `Z` 的 ISO 串，展示统一走 `<TimeText>`；为已有告警渠道补「编辑」入口（复用渠道表单预填原值提交更新，或若后端仅支持删建则先明确补 PUT/PATCH 或过渡封装）。
  4. **修人工接管编辑器误喂 Glob**：`WorkspaceControlDrawer` 不再把 `writable_globs` 传给文件 `<select>`。改为调用工作区文件列表接口（或从工作区 diff/变更清单读取真实文件路径列表），下拉展示真实文件并保留手动输入新建路径框；给 `HumanWorkspaceEditor` 补上 `Ctrl+S` 保存、Tab 缩进、行号显示与未保存标记。
  5. **修零散误判与死链**：
     - `DeployedApp.tsx`：打开已部署应用取消对 `deployment.approve` 的强校验，改为 `resource.read`（后端路由如同步限制则一并在 Phase 3 放宽）。
     - `RemoteTargetsPanel.tsx`：顶部统计区分「在线 / 待绑环境 / 需排查」，未绑环境的新节点归入「待绑环境（正常）」，不标红黄告警。
     - `DrawerContents.tsx` & `EventsPanel.tsx`：合并两份 `AGGREGATE_LABELS` 为单份常量；增加 `canJumpEvent(ev)`，不可跳转的聚合类型不再给 `IdChip` 传 `onClick`。
     - `RemoteTunnel.tsx`：检查出错时不 `setView(null)` 抹掉重连按钮；查询期间保留旧状态不塌缩卡片高度；`useEffect` 依赖收敛到原始 ID。
     - `WorkItemAcceptModal.tsx`：把选用报告的 `selecting` 和提交接受的 `submitting` 拆开；`reason_code` 走 `explainCode` 翻译。
     - `ArtifactReviewCard.tsx`：把报错和改动清单移出 `.ch-checklist` 消除贴边破版；空产物显式显示空态；刷新时不先 `setView(undefined)` 闪白；通过的检查项用绿色标签，改动文件支持直接打开 Diff 抽屉。
     - `IncidentDetailPane.tsx`：「关联与预算」Tab 补齐 `progress.error` 报错与重试按钮。
     - `ProjectSettingsPanel.tsx`：删掉已废弃的 `max_auto_continue_rounds` 必填输入框（提交时静默透传原值）。
     - `BackupViewer.tsx`：删除还原弹窗手填的 `expected_environment_revision` 输入框（只读展示当前环境修订号并自动提交）；离线粘贴框改为正常受控状态 + 明确「导入 JSON」按钮，不再 `value=""` 敲字清空；长 SHA-256 改截断 `IdChip` 不撑破 430px 弹窗。
     - `GitHubActionsPanel.tsx`：校验数字 run ID 报错改为“请输入有效的正整数运行编号”，不暴露 `9007199254740991`。
- **验收**：开发 Run 结束显示「已完成」而非「部署成功」；`Ctrl+K` 搜中文任务按回车直达任务；告警静默按本地时间选定后倒计时无 8 小时偏差；工作区编辑器可正常浏览并打开真实文件。

### Step 1.4 补齐全部高危操作二次确认

- **涉及文件**：
  - `apps/desktop/src/components/EnvironmentSecretsPanel.tsx`
  - `apps/desktop/src/components/WorkspaceControlDrawer.tsx`
  - `apps/desktop/src/components/TaskAutoSummary.tsx`
  - `apps/desktop/src/components/EnvironmentPlansTab.tsx`
  - `apps/desktop/src/HumanTestRound.tsx`
  - `apps/desktop/src/components/StandalonePreviewCard.tsx`
- **具体改法**：
  1. **撤销环境密钥**（`EnvironmentSecretsPanel`）：接入 `ConfirmDialog`（红色危险态），写明密钥名称和版本号，说明依赖它的服务下次重启/部署将失效。
  2. **销毁托管开发环境**（`WorkspaceControlDrawer`）：去掉重复的第二个销毁按钮；剩余「销毁」按钮接入 `ConfirmDialog`；「暂停 / 恢复 / 重置数据 / 销毁」按 `devEnv.state` 精准控制可用态，修正 `devEnv.state !== "disposed"` 误报“运行中”的标题。
  3. **推送主分支到远端**（`TaskAutoSummary`）：接入 `ConfirmDialog`，展示目标分支与远端地址后再推送；错误走 `explainCode` 不裸拼英文。
  4. **触发回滚**（`EnvironmentPlansTab`）：无论有无数据库迁移，一律弹确认框展示目标版本与当前线上版本对比。
  5. **人测「让出资源」**（`HumanTestRound`）和 **撤销独立预览访问**（`StandalonePreviewCard`）：接入 `ConfirmDialog`。
- **验收**：以上 6 处操作点击后均弹出清晰确认框，取消不发请求，确认中按钮置 loading 且成功后再关闭弹窗。

### Step 1.5 修复 `ServiceLiveLogs` 致命缺陷与全仓 10 处未定义 CSS 变量

- **涉及文件**：
  - `apps/desktop/src/styles/tokens.css`
  - `apps/desktop/src/components/ServiceLiveLogs.tsx`
  - `apps/desktop/src/components/IncidentEvidenceWindow.tsx`
  - `apps/desktop/src/components/EnvironmentSecretsPanel.tsx`
  - `apps/desktop/src/components/PlanReviewSections.tsx`
  - `apps/desktop/src/components/ObjectDetailViews.tsx`
  - `apps/desktop/src/VerificationPanel.tsx`
- **具体改法**：
  1. 在 `tokens.css` 增补一套**独立暗底终端/日志色阶**（浅暗主题下终端始终深底，确保文字/标签对比度全部 ≥ 4.5:1）：
     `--term-bg: #12161f`、`--term-fg: #e2e8f0`、`--term-muted: #94a3b8`、`--term-badge-bg: #263042`、`--term-info-bg/fg`、`--term-warn-bg/fg`、`--term-danger-bg/fg`。
  2. 全仓搜索替换未定义的 `--surface-0`、`--surface-2`、`--surface-subtle` 为标准 token（`--bg-subtle` / `--bg-code` / `--term-badge-bg`），并修好 `ObjectDetailViews.tsx` 原生 `<details>` 改为 `.ch-disclosure`。
  3. 重写 `ServiceLiveLogs.tsx` 核心状态逻辑：
     - **修暂停洗日志**：把 `following` 移出一次性 HTTP 拉取 `useEffect` 的依赖，点「暂停实时跟踪」只停止 SSE 订阅并保留当前 `lines`，不重拉覆盖；
     - **修 2000 行后滚底失效 + 防抢滚**：监听容器 `onScroll` 维护 `pinnedToBottom`（距底 `< 24px`）；滚底 `useEffect` 依赖最后一条日志的引用（`filteredLines.at(-1)`）而非 `length`；用户上滚即暂停自动滚底，底部悬浮「回到底部」按钮；
     - **修切服务残留旧日志**：切换 `service` 时立即清空旧 `lines` 和 `error` 并展示 loading；
     - **修工具栏肥大**：把 4 个筛选控件收进单行紧凑工具栏，增加「自动换行」开关、「复制当前日志」按钮和搜索关键词高亮；改 `tail` 在实时跟踪态下只提示“下次重连生效”，不直接清屏。
- **验收**：浅色与深色模式下日志所有级别（`DEBUG/INFO/WARN/ERROR/OTHER` 与 `stdout/stderr`）清晰可读无白膏药；实时跟踪抓到报错后点暂停，报错完整保留在屏上；满 2000 行继续推送仍流畅滚底，上滚看历史不被抢拉回去。

---

## Phase 2：数据流、流式体验与反馈底座重塑（前端 + 轻量 Rust）

解决“一有风吹草动就整页重挂载、全站并发狂查、一人慢全软件灰、AI 吐源码看不了、底栏像抓包器”的底层机制问题。

### Step 2.1 根除整页重挂载、N+1 查询风暴与轮询清屏

- **涉及文件**：
  - `apps/desktop/src/useHub.ts`
  - `apps/desktop/src/App.tsx`
  - `apps/desktop/src/lib/hubTime.ts`
  - `apps/desktop/src/lib/incidents.ts`
  - 新增 `apps/desktop/src/lib/useScopedQuery.ts`
  - 全部监听 `snapshot?.captured_at` 的组件：`DeployHubPanel.tsx`、`EnvironmentDeployCard.tsx`、`HumanTestPanel.tsx`、`PlanPanel.tsx`、`ObjectPanel.tsx`、`MergeQueuePanel.tsx`、`MergeQueueDetail.tsx`、`TaskAutoSummary.tsx`、`ProjectIncidents.tsx`、`IncidentDetailPane.tsx`、`IncidentInvestigation.tsx`、`VerificationPanel.tsx`、`CreateTaskModal.tsx`、`SourceImportSelector.tsx`、`ProjectSettingsPanel.tsx`
- **具体改法**：
  1. **收窄 `scopeKey`**：`App.tsx` 中 `scopeKey` 改为 `JSON.stringify([hub.generation, snapshot.project.project_id])`，移除 `stream_id` 和 `permission_revision`。
  2. **SSE 重连静默覆盖**：`useHub.ts` 在遇到 SSE `reset`、游标断层或 `permission_revision` 变化时，不调用 `setSnapshot(null)` 闪白屏，直接在后台拉回新快照后原地覆盖；仅切账号/切项目/登出才清屏。
  3. **按聚合类型细粒度失效**：`useHub.ts` 维护 `domainRevs: { delivery: number; incidents: number; mergeQueue: number; tasks: number; environments: Record<string, number> }`，收到 SSE 事件只递增受影响域的计数。各页面改为监听自己所属域的计数，不再监听全局 `snapshot.captured_at`。
  4. **封装 `useScopedQuery`（防竞态 + 保旧数据）**：内置递增 `reqSeq`，后发先至直接丢弃旧响应；静默刷新时保留上次成功 `data`，出错只存 `refreshError` 出弱提示，绝不 `setData(undefined)` 清屏。
     - 迁移 `lib/incidents.ts`（同时删除 `IncidentInvestigation` 对 `/investigation` 的重复拉取，由父组件透传）；
     - 迁移 `MergeQueuePanel`、`VerificationPanel`、`HumanTestPanel`（去除每次快照变就锁灰全屏按钮的 `freshSessions` 强判定）。
  5. **修表单防后台覆盖**：
     - `CreateTaskModal` 的提交列表 `useEffect` 依赖 `source?.operation_id` 和 `source?.registration?.source_ref.object_id` 原始字符串，不依赖 `source` 对象引用；用户已选提交不因后台轮询重置。
     - `ProjectSettingsPanel` 维护 `nameDirty`，仅在未编辑时同步服务端 `project.name`；`MergeQueueDetail` 刷新不清空用户已写的审查理由。
  6. **全局单时钟**：`hubTime.ts` 改为单个全局 15 秒定时器驱动所有 `<TimeText>` 订阅，不再每渲染一个时间就开一个 `setInterval`；`useHub.ts` 用 `useCallback` 稳定 `now` 引用。
- **验收**：管理员修改项目权限时，当前页面、草稿、抽屉纹丝不动；打开故障页或人工测试页，网络偶发失败或别的任务更新时页面不闪烁、不灰屏、不丢输入。

### Step 2.2 拆掉全局 `busy` 写锁，统一按钮反馈并降噪底栏与 Toast

- **涉及文件**：
  - `apps/desktop/src/useHub.ts`
  - 新增 `apps/desktop/src/lib/useCommandAction.ts`
  - `apps/desktop/src/lib/routeLabels.ts`（新建：路由到中文动作名映射）
  - `apps/desktop/src/App.tsx`
  - `apps/desktop/src/components/ShellHeader.tsx`
  - `apps/desktop/src/components/GlobalBanners.tsx`
  - `apps/desktop/src/components/ReceiptCenter.tsx`
  - `apps/desktop/src/components/DrawerHost.tsx`
  - `apps/desktop/src/styles/components.css`
- **具体改法**：
  1. **局部写锁**：`useHub.ts` 把单一 `busy: boolean` 改为 `inFlightKeys: Set<string>`，由调用方按操作键（如 `task:${taskId}`、`env:${bindingId}`、`plan:${planId}`）加锁，默认按 `method:route` 互斥，跨对象操作彻底并行互不卡死。
  2. **统一 `useCommandAction`**：包装 `hub.command`，自动维护该按钮的 `loading` 态和就近 `error`。补齐 `TaskPanel`、`AgentPanel`、`HumanTestRound`、`MergeQueueDetail`、`IncidentDetailPane`、`IncidentInvestigation` 的局部 loading；确认弹窗全部改为等 `await run()` 返回 `ok: true` 后再关闭。
  3. **修 `ReceiptToast` 并去协议味**：
     - 统一消费 `displayedReceipt` 和 `displayedRejection`（修掉前置拒绝不弹 Toast 的 Bug）；
     - 新增 `routeLabels.ts`，把 API 路径翻译成人类动作（如 `/approvals` -> “已批准部署”、`/project-tasks` -> “已创建研发任务”）；
     - 成功/受理（200/202）轻提示 3.5 秒自动消失；失败提示（≥400）改为可关闭且移至**右上角或顶栏下方非遮挡区**（如果当前页面/弹窗内已渲染 `<ErrorNotice>`，则不再重复弹全局 Toast）；
     - `ReceiptCenter` 抽屉把 `HTTP 状态码 / 请求 ID / 幂等键 / 路由 / 原始 JSON` 全部收进底部折叠区「技术详情」。
  4. **底栏与横幅降噪**：
     - 底栏（`App.tsx`）删掉 `游标 #N`、`权限 rN`、`响应 HTTP 200`。左侧只展示 `实时同步 · 刚刚`（点击打开同步诊断抽屉），右侧只放「操作历史」图标（有失败或待核对时才亮红/黄点）+ 版本号。
     - `GlobalBanners.tsx`：预览窗口清理成功不再出横幅（仅清理失败报警）；待确认操作隐藏原始 `idempotency_key` 和路由，改为“上次「xxx」未收到明确响应” + 「核对结果」按钮；多条横幅时，高风险的“未确认操作”与“登录失效”置顶不被折叠藏起；被 `pending` 拦住提交时就近给出核对按钮。
  5. **修浮层冲突**：在 `App.tsx` 中让 `DrawerHost` 与 `ReceiptCenter` 互斥（打开一个自动关闭另一个），并保持统一的层级规范。
- **验收**：在一个慢请求提交期间，去隔壁任务点暂停或认领故障照常可点；前置拒绝正常弹报错；保存按钮不再被 Toast 挡住；底栏干净无协议黑话。

### Step 2.3 改造全站 AI 输出与实时流（前端 + Rust）

- **涉及文件**：
  - `apps/desktop/src/components/MarkdownView.tsx`
  - `apps/desktop/src/styles/panels.css`
  - `apps/desktop/src/components/AgentRunLiveStream.tsx`
  - `apps/desktop/src/components/AgentSessionsSplit.tsx`
  - `apps/desktop/src/components/TaskAutoSummary.tsx`
  - `apps/desktop/src/AgentFacts.tsx`
  - `apps/desktop/src/components/AgentMessages.tsx`
  - `apps/desktop/src/components/InboxActionCard.tsx`
  - `apps/desktop/src/components/IncidentInvestigation.tsx`
  - `apps/desktop/src/components/WorkPlanPanel.tsx`
  - `apps/desktop/src/components/AgentSpecialistAndRework.tsx`
  - `apps/desktop/src-tauri/src/stream.rs`
  - `apps/desktop/src-tauri/src/bridge.rs`
- **具体改法**：
  1. **补强 `MarkdownView.tsx`**：
     - 补齐行内链接 `[text](url)`（仅允许安全 `http/https` 并用 Tauri opener 外跳）、`*斜体*`、`~~删除线~~`、H5/H6 标题、嵌套列表；
     - 多行中文段落和引用块去掉无脑 `.join(" ")` 产生的中文间多余空格；
     - 代码块显示语言标签并提供一键复制按钮；支持流式模式下自动补全未闭合的 ` ``` ` 代码围栏；
     - `panels.css` 拉开标题层级：`h1: 18px`、`h2: 16px`、`h3: 14.5px`、`h4: 13.5px`（不再比正文小）。
  2. **全站 AI 输出切 `<MarkdownView>`**：替换 `AgentRunLiveStream`（思考与正文）、`TaskAutoSummary`（最新进展）、`AgentFacts`（交接结论、下一步、审查理由）、`AgentMessages`、`InboxActionCard`（运维建议）、`IncidentInvestigation`、`WorkPlanPanel`、`AgentSpecialistAndRework` 共 10 处 `<pre>`/`pre-wrap` 裸显区域。
  3. **根治 `AgentRunLiveStream` 四大毛病**：
     - **防抢滚**：监听 `onScroll` 维护 `pinnedToBottom`，用户上滚立即停滚底，底部浮动「回到底部」按钮；
     - **防抢折叠**：思考区改为独立 `thinkingOpen` state（默认运行中展开一次，之后完全尊重用户手动开关，绝不用 `open={isActive}` 强控）；
     - **消除 $O(N^2)$ 卡顿**：用 ref 存增量聚合状态，按顺序到达的 chunk 直接 `push` 追加，只在乱序时才排序；用 `requestAnimationFrame` 节流 UI 刷新（60fps 封顶）；
     - **修退订竞态（Rust 侧）**：修改 `stream.rs` 与 `bridge.rs`，让 `hub_unsubscribe_agent_run(subscription_id)` 和 `hub_unsubscribe_service_logs(subscription_id)` 按 `subscription_id` 精准取消，只停掉匹配的那条订阅，绝不误杀刚建立的新流。
  4. **修继续会话不自动跟随新 Run**：`AgentPanel` 在继续/新建会话拿到 `receipt.result.run_id` 后直接 `setSelectedRunId(newRunId)`，并加 `followNextActiveRun` 标志，消除旧 Run 抢坑。
- **验收**：AI 输出的标题、列表、代码块、加粗全部正常渲染；流式输出时向上滚动读前文稳如泰山、收起思考框不会自己弹开、4000 条流不掉帧、切 Tab 不丢流、点继续后立刻看到新 Run 实时跑起来。

### Step 2.4 草稿保活与活跃态自动轮询

- **涉及文件**：
  - `apps/desktop/src/TaskPanel.tsx`、`apps/desktop/src/AgentPanel.tsx`、`apps/desktop/src/components/EnvironmentDeployCard.tsx`
  - `apps/desktop/src/components/HumanWorkspaceEditor.tsx`、`apps/desktop/src/components/HumanTestConclusionForm.tsx`、`apps/desktop/src/components/MissingConfigForm.tsx`
  - `apps/desktop/src/HumanTestRound.tsx`
- **具体改法**：
  1. 为 `HumanWorkspaceEditor`、`HumanTestConclusionForm`、`MissingConfigForm` 接入轻量 `sessionStorage` 草稿持久化（按 `taskId/sessionId/bindingId` 为键，提交成功后清除），切 Tab 再切回来内容原样保留。
  2. 为 `EnvironmentDeployCard`（部署中）、`HumanTestRound`（预览等待验证/撤销中）、`RemoteTargetsPanel`（节点等待首次心跳）加上 3~5 秒自动轮询并在 `window.focus` 时立即刷新一次，终态自动停止，干掉“切回主窗自己点刷新”的折返跑。
- **验收**：改一半工作区代码切去概览看需求再切回，改动仍在；从人测预览窗切回桌面端，自动解锁测试状态无需手点刷新；发布页部署步骤实时推进不再卡死。

---

## Phase 3：后端补齐人类可读字段与接口（前后端协同）

单靠前端拼凑永远解决不了“Release 没标题没时间、工具时间线看不到参数输出、模型编辑不能直测密钥、操作查询只能盲填两个 ID”。这一阶段把后端 8 处缺口一次补齐，并同步更新 OpenAPI 与前端契约类型。

### Step 3.1 后端契约与路由补齐（8 处）

- **涉及文件**：
  - 契约：`packages/contracts/p1/sync.py`、`delivery_records.py`、`projects.py`、`source_records.py`、`packages/contracts/p2/task_agent.py`、`human_tests.py`、`model_configs.py`
  - 路由：`services/hub-api/routes_sync.py`、`routes_delivery.py`、`routes_agent.py`、`routes_operations.py`、`routes_projects.py`、`routes_tasks.py`、`routes_models.py`、`routes_deployed_app.py`、`routes_resources.py`
  - 契约产物：`packages/contracts/p1/hub-openapi.json`、`apps/desktop/src/agent-contract.generated.ts`、`apps/desktop/src/types.ts`
- **逐项改动清单**：
  1. **`SyncObject` 补可读元数据**（`sync.py` / `routes_sync.py`）：补充可选字段 `environment_id?: string`、`created_at?: string`、`task_title?: string`，让环境、计划、Release 在快照列表里直接有名字和时间。
  2. **`ReleaseManifest` 与 `GET /releases` 补摘要**（`delivery_records.py` / `routes_delivery.py`）：返回 `created_at`、`task_title`、`change_summary`、`sequence_number`（按项目递增序号如 `#12`）。
  3. **Agent 工具与请求补核心观测字段**（`task_agent.py` / `routes_agent.py` + Worker 写入处）：
     - `TaskAgentToolEvent` 和 `AgentRunStreamChunk` 补脱敏后的 `arguments_summary`（如文件路径、命令摘要）、`output_summary`（退出码、关键报错前几行）、`duration_ms`、`ok: boolean`（严禁含密钥明文）；
     - `TaskAgentRequestSummary` 补 `model_name`、`input_tokens`、`cached_input_tokens`、`output_tokens`、`latency_ms`、`created_at`。
  4. **新增项目级操作列表与单 ID 直查接口**（`routes_operations.py`）：
     - `GET /api/projects/{project_id}/operations?limit=50&kind=...`：返回最近与未决操作列表（含操作类型、对象名、状态、时间、归属 ID）；
     - `GET /api/projects/{project_id}/operations/{operation_id}`：后端按 ID 自动定位类型与归属，不再让前端传 `kind` + `ownerId`。
  5. **用户显示名与可选测试者**（`routes_projects.py`、`routes_tasks.py`、`human_tests.py`）：
     - `RoleBindingView`、`IncidentView`、`HumanTestSession`、`Deployment.approval` 补 `display_name`；
     - `GET /tasks/{id}/human-test-options` 补 `available_testers: [{ user_id, display_name }]`。
  6. **模型连通性支持复用已存密文测试**（`model_configs.py` / `routes_models.py`）：`POST /model-configs/test` 和项目级同路由支持传入可选 `config_id` / `secret_version_id`，鉴权通过后在服务端解密测试，不再要求前端重新上传明文 Key。
  7. **默认人测策略 & 源码直出提交**（`projects.py` / `source_records.py`）：
     - `ProjectAutomationSettings` 补 `default_human_test: "disabled" | "required"` 和 `default_human_test_skip_allowed: boolean`；
     - `SourceImportView` 直接带出 `latest_commit`（含短提交信息与时间），省去新建需求时曲线请求 `/deployment-analyses`。
  8. **节点剩余容量 & 已部署应用读权限**（`routes_delivery.py` / `routes_deployed_app.py`）：
     - `TargetListItemView` 补 `allocated_capacity`（或 `available_capacity`）和可读 `display_host`；
     - 打开只读/预览态已部署应用窗口按 `resource.read` 或单独的访问权限控制，不再硬绑 `deployment.approve`。
- **同步命令**：
  - 按项目 OpenAPI 生成流程更新 `packages/contracts/p1/hub-openapi.json`；
  - 运行 `node apps/desktop/scripts/generate-agent-contract.mjs` 更新 `agent-contract.generated.ts`，同步更新 `apps/desktop/src/types.ts`。
- **验收**：WSL 下后端单测与 OpenAPI 一致性检查全绿；前端 `npm run build` 零类型错误。

---

## Phase 4：信息架构重组与核心页面重塑（纯前端）

这一阶段彻底重排导航和页面结构，把“协议调试台”改造成顺手的工作台。

### Step 4.1 导航收口：砍掉「排障工具箱」，6 入口收成 5 入口 + 全站抽屉化

- **涉及文件**：
  - `apps/desktop/src/lib/navigation.ts`
  - `apps/desktop/src/components/Sidebar.tsx`
  - `apps/desktop/src/App.tsx`
  - `apps/desktop/src/components/DrawerHost.tsx`、`apps/desktop/src/components/DrawerContents.tsx`
  - `apps/desktop/src/components/SettingsCenter.tsx`
  - `apps/desktop/src/components/CommandPalette.tsx`
  - `apps/desktop/src/ConnectionPanel.tsx`
  - 删除 `apps/desktop/src/components/ToolboxCenter.tsx`（及对应冗余样式）
- **具体改法**：
  1. **侧边栏收口为 5 项**：
     - 日常工作：`工作台`（`inbox`）| `任务`（`tasks`）| `发布与环境`（`deploy`）| `故障`（`incidents`）；
     - 底部固定：`设置`（`settings`）。
  2. **消化原排障工具箱 6 个子页**：
     - `合并队列` → 移入 **任务** 页顶部切换（`需求任务 | 合并队列`）；
     - `远端节点与隧道` → 移入 **发布与环境** 顶部切换（`发布环境 | 版本库 | 服务器节点`）；
     - `交付对象` → 取消独立页面（Release 进 `版本库`，环境与配置修订融入 `发布环境`）；
     - `历史部署计划` → 融入对应环境的 `部署记录与回滚` Tab；
     - `GitHub Actions` → 从「设置中心」一级菜单移出，并入 **设置 → 代码仓库** 的折叠/二级卡片，消灭“3 栏侧边栏挤压”；
     - `操作核对`、`业务事件`、`离线备份工具` → 收进 **设置 → 连接与诊断** 的「开发者与诊断工具」区（同时保留全局快捷抽屉）。
  3. **跨对象详情全部抽屉化**：`DrawerHost` 新增 `plan` 抽屉（渲染 `PlanPanel`）和 `release` 抽屉。在工作台、发布页、故障页、合并队列点「查看计划」「查看代码差异」「核对操作」「查看版本」，一律从右侧滑出抽屉，关闭后原位续作，彻底不再跳离当前页面。
  4. **顶栏精简**（`ShellHeader.tsx`）：项目选择器顶部直接放 1 个合并搜索框（搜名字或贴 ID 回车直达），去掉下面单独的“按项目 ID 打开”表单；去掉连接状态的“胶囊套胶囊”。
  5. **同步 `CommandPalette`**：更新页面索引、对象展示改为可读名称（不显示英文 `release · xxx`），结果超 36 条时底部提示“还有 N 条未显示，请继续输入关键词”。
- **验收**：全站不存在任何“一点详情就把你甩到陌生页面回不来”的跳转；设置页最多两栏不再挤压。

### Step 4.2 工作台与冷启动引导重做

- **涉及文件**：
  - `apps/desktop/src/InboxPanel.tsx`
  - `apps/desktop/src/components/InboxActionCard.tsx`
  - `apps/desktop/src/components/InboxDeliveryCards.tsx`
  - `apps/desktop/src/components/PipelineStrip.tsx`
- **具体改法**：
  1. **新项目 3 步冷启动清单**：打开工作台时检查 `可用模型`、`已登记源码`、`已绑定环境`；任一缺失时不显示绿色「全部畅通」，在顶部渲染紧凑的 3 步准备清单（勾选状态 + 直达按钮：「配置 AI 模型」「接入代码仓库」「接入节点并绑定环境」）。
  2. **待办卡片瘦身**：每张卡片固定结构——类型标签 + 人类标题 + 1 句核心摘要 + 关键元数据（环境名 / 服务 / 数据库迁移警示）+ 最多 2 个按钮（1 主操作 + 1 查看详情抽屉）。改动路径和预检明细默认折叠。
  3. **审批卡就地看 Diff**：`ApprovalDiffButton` 改为直接调用 `nav.openDrawer({ kind: "diff", ... })`，不再把用户踢去任务页。
  4. **Worker 离线就近提醒**：当 `stackHealth.worker.online === false` 时，新建需求、启动会话、准备部署的按钮旁明确标出「Worker 离线，提交将排队」。
- **验收**：刚建完的空项目能一眼知道先配什么；工作台处理待办全程不跳页，点开 Diff 和计划抽屉看完即批。

### Step 4.3 新建需求弹窗彻底瘦身

- **涉及文件**：
  - `apps/desktop/src/CreateTaskModal.tsx`
  - `apps/desktop/src/components/DeploymentFields.tsx`
- **具体改法**：
  1. **未接仓库先门控**：项目还没有已登记源码时，弹窗直接显示空态引导「请先为项目接入代码仓库」+ 按钮「前往代码仓库设置」，**彻底把 934 行的 `SourceImportSelector` 移出新建需求弹窗**。
  2. **前置模型与币种检查**：打开弹窗时读取项目生效默认模型；无可用模型直接给「前往配置模型」引导；有模型时预算币种默认自动对齐模型计价币种，消除隐形币种冲突。
  3. **默认只露 3 项核心输入**：
     - `需求标题`、`需求描述`、`开发方式（单开发 / 多 Agent）`；
     - 下方一行紧凑摘要条展示默认参数：`源码 main (a1b2c3d) · 预算 10 USD · 无需人工测试 · 全仓可写 [自定义]`；
     - `advancedOpen` 默认 `false`；人工测试策略默认读项目配置（兜底 `"disabled"`），不再默认空值卡死提交按钮；
     - 展开 `[自定义]` 才显示切换提交（展示短 SHA + 时间/说明）、目标分支、人工测试策略、可写路径 Glob、预算上限；`JSON 声明创建` 降级为高级区底部文字入口；删掉暴露内部的 `project-development` 提示语。
  4. **提交成功直达任务**：`onCreated` 直接 `nav.openTask(createdId, "overview")`。
- **验收**：日常新建需求 10 秒内填标题和目标直接提交，弹窗不滚动、提交完立刻进任务看进度。

### Step 4.4 研发任务、Agent 对话流、合并队列与测试验收重做

- **涉及文件**：
  - `apps/desktop/src/TaskPanel.tsx`、`apps/desktop/src/components/TaskAutoSummary.tsx`、`apps/desktop/src/components/CompletionReportView.tsx`
  - `apps/desktop/src/AgentPanel.tsx`、`apps/desktop/src/components/AgentSessionsSplit.tsx`、`apps/desktop/src/components/AgentBudgetBar.tsx`、`apps/desktop/src/AgentFacts.tsx`、`apps/desktop/src/AgentSessionModal.tsx`
  - `apps/desktop/src/components/AgentSpecialistAndRework.tsx`、`apps/desktop/src/components/WorkPlanPanel.tsx`、`apps/desktop/src/components/CompositionPanel.tsx`
  - `apps/desktop/src/MergeQueuePanel.tsx`、`apps/desktop/src/components/MergeQueueDetail.tsx`、`apps/desktop/src/components/MergeReviewSection.tsx`
  - `apps/desktop/src/HumanTestPanel.tsx`、`apps/desktop/src/HumanTestRound.tsx`、`apps/desktop/src/components/HumanTestConclusionForm.tsx`
  - `apps/desktop/src/VerificationPanel.tsx`、`apps/desktop/src/components/VerificationEnvSection.tsx`
- **具体改法**：
  1. **任务概览与顶栏提权**：
     - 把「查看代码改动 (Diff)」和「人工接管」提到任务页右上角操作区（点击开宽抽屉）；
     - `.ch-goal-box` 超 4 行自动折叠配「展开全文」；5 步条和 4 张统计卡改成真实可点击跳转；
     - 完成后合并 `CompletionReportView` 与下方绿框为单张交付摘要卡（展示改动文件数、验收结论、费用、一键「去发布」与「推送远端」），把业务版本/控制修订/输入集等审计字段折进「审计详情」；
     - 左侧任务列表行加更新时间，去掉 `v5` 乐观锁版本噪音；异常提示卡的跳转按钮按 `attention.kind` 精准直达对应子区（并删掉 `TaskPanel` 里的死代码 `agentTarget`）。
  2. **拍平开发与会话（消灭 4 层套娃）**：
     - 单开发任务直接显示左右会话分栏，隐藏「规划与组合」；多开发任务顶部放轻量工作项筛选条，把「调整分工 / 需求变更 / 代码组合」做成条上的动作按钮/抽屉；
     - 左侧会话栏设 `position: sticky; top: 0; max-height: calc(100vh - 220px); overflow-y: auto;`，右侧滚 5 屏也不丢会话列表；
     - 左侧 Run 列表以「第 N 轮 · 角色 · 耗时 · 状态」为主标题，去掉同屏每张卡片都挂蓝底 Primary 按钮的视觉轰炸（仅当前选中的主会话给主色）；把删除会话收进 `...` 菜单；预算条的「继续推进」明确标出将要继续哪一个工作项，预算弹窗补蓝黄图例；
     - **合并流式输出与工具时间线为单条对话流**：按时间顺序交织渲染「用户指令 → 可折叠思考 → 可展开工具卡片（标题直接展示 `arguments_summary`，展开看 `output_summary` 和耗时）→ Markdown 正文回复 → 交接结论」；已结束的 Run 不重复套两遍时间线，**干掉同屏第二个重复的「刷新详情」按钮**；
     - 模型请求表以「模型名 / 输入输出 Token / 耗时 / 费用 / 状态」为主列，把 `request_record_id`、能力矩阵、`tool_protocol_revision` 收进底部折叠区「费用与技术明细」；
     - `AgentSessionModal` 主屏只留工作项、模型选择、指令文本，把推理强度/服务档位/Token 上限/Endpoint 折进高级区（并修数字框清空跳 `0` 的 bug）。
  3. **审查、返工、联调去手填 ID**：
     - `AgentSpecialistAndRework` 的候选版本、验证报告、准备证据、关闭返工的 4 项关联全部改为服务端下拉选择器（保留「手动输入 ID」次级开关）；
     - `CompositionPanel` 唯一有效候选默认预选并给「全选」；
     - `WorkPlanPanel` 依赖项改为多选勾选框，可写范围提供仓库一级目录提示，报错高亮到具体卡片，已有分工不再默认折叠隐藏「转交范围」。
  4. **合并队列补齐 Code Review 闭环**：
     - 列表筛选芯片增加「已合入 / 已撤回」；
     - 详情首屏展示**需求标题 + 改动摘要 + 就地「查看代码差异」按钮**；改动文件列表每行可点击直接定位到 Diff 抽屉对应文件，去掉单开发时每行重复渲染的工作项 ID 芯片；11 个内部哈希收进折叠区「技术追踪」；
     - `MergeReviewSection` 单条证据用 `IdChip` 不放禁用下拉，二选一审查卡片加单选圆点并联动底部按钮颜色文案（批准蓝色「批准并允许合入」，打回警示色「提交修改要求」），历史审查不用彩色 `Callout` 包 KV 网格。
  5. **测试与验收减负**：
     - `VerificationPanel` 把项目级的 `VerificationEnvSection` 挪进折叠区或项目设置（删掉「复制 environment_ref JSON」这种反人类主动作），第一屏直接给本次任务的验收状态和失败检查项展开；无报告时只显示 1 个干净空状态；英文 `applicability/reason_code` 全走中文翻译；
     - `HumanTestPanel` & `HumanTestRound`：指定测试者用 `available_testers` 下拉（默认当前人）；3 步向导（选候选启动 → 打开预览自动轮询解锁 → 提交结论）；选「通过」默认折叠 Bug 复现步骤 4 个大框；把 4 个停止按钮理顺为「停止预览」与「取消本轮人测」；`StandalonePreviewCard` 收进底部的「临时预览（非人测）」折叠区，开发预览用工作区下拉代替手贴 `prepare_operation_id`，安全与代理撤销明细折叠。
- **验收**：任务详情看 AI 干活像看清晰对话与工具执行记录；合并队列就地能做完 Code Review；全程不再需要手抄任何 UUID。

### Step 4.5 发布与环境、密钥、探针、故障、模型与节点页重做

- **涉及文件**：
  - `apps/desktop/src/DeployHubPanel.tsx`、`apps/desktop/src/components/EnvironmentDeployCard.tsx`、`apps/desktop/src/components/EnvironmentPlansTab.tsx`
  - 新增 `apps/desktop/src/components/ApproveDeploymentModal.tsx`
  - `apps/desktop/src/PlanPanel.tsx`、`apps/desktop/src/components/PlanApproval.tsx`、`apps/desktop/src/components/PlanReviewSections.tsx`、`apps/desktop/src/components/CreatePlanModal.tsx`、`apps/desktop/src/components/CreateDeliveryModal.tsx`、`apps/desktop/src/components/DeliveryConfigFields.tsx`
  - `apps/desktop/src/components/EnvironmentSecretsPanel.tsx`、`apps/desktop/src/components/EnvironmentProbes.tsx`、`apps/desktop/src/components/NotificationPolicy.tsx`
  - `apps/desktop/src/components/ProjectIncidents.tsx`、`apps/desktop/src/components/IncidentDetailPane.tsx`、`apps/desktop/src/components/IncidentInvestigation.tsx`、`apps/desktop/src/components/IncidentRestarts.tsx`、`apps/desktop/src/components/IncidentRepair.tsx`、`apps/desktop/src/components/IncidentEvidenceWindow.tsx`
  - `apps/desktop/src/components/RemoteSshBootstrapModal.tsx`、`apps/desktop/src/components/RemoteReconcileModal.tsx`
  - `apps/desktop/src/ModelConfigPanel.tsx`、`apps/desktop/src/components/ModelConfigModal.tsx`、`apps/desktop/src/components/ModelItemEditor.tsx`
  - `apps/desktop/src/ConnectionPanel.tsx`、`apps/desktop/src/ProjectSettingsPanel.tsx`、`apps/desktop/src/ProjectMembersPanel.tsx`
  - 删除无引用的死文件 `apps/desktop/src/components/IncidentDetailsSubsections.tsx`
- **具体改法**：
  1. **全发布域可读主标题**：环境列表/卡片/弹窗一律以 `环境名（如 prod）· 节点名` 为主标题；Release 列表/下拉、历史部署表一律展示 `#序号 任务标题 · 短提交 · 相对时间`；环境列表有多个待办状态时用「主标签 + `+N`」展示不静默吞掉。
  2. **统一三处审批 & 修复计划详情**：
     - 抽公共 `ApproveDeploymentModal`（待办卡片、环境卡片、计划抽屉共用），必显影响服务、数据库迁移红黄警示、有效期快捷选项（移除手敲 ISO 8601 文本），统一确认流程；
     - `PlanPanel` 把「预检与批准」提到顶部首屏，删掉 `PlanReviewSections` 里重复渲染的第二张 `RegistrySourcesTable`，把步骤底部的 4 个内部 digest 折叠；预检失败无论批准与否都展示「交由 Agent 返工修复」；
     - `CreatePlanModal` 生成计划成功后直接打开该计划抽屉或选中并滚动高亮，不再静默关窗；
     - `CreateDeliveryModal` 从「绑定新环境」进入时不挂无关的“手动打包 Release / 配置修订”切换；隐藏后端乐观锁字段 `expected_config_revision` 和手填 UUID；节点未上报提前警示；统一所有资源配额单位为 **GiB + 核数**。
  3. **环境详情收敛为 5 Tab**：`状态与部署 | 密钥与配置 | 部署记录与回滚 | 日志与监控（分段切实时日志 / 探针与通知）| 数据备份`；删右上角「环境对象详情」踢人按钮；标题徽章上限 2 个。
  4. **密钥与探针重构**：
     - `EnvironmentSecretsPanel` 按密钥名分组，只展示当前生效版，历史旧版折叠；每条生效密钥直接提供「轮换」按钮自动填好密钥名；配置文件与密钥名提供当前 Release 声明槽位下拉/建议；0 字节文件报专属错误而非 `too_large`；
     - `EnvironmentProbes` 拆分「基础配置（名称/路径/间隔/超时/预期状态码）」与折叠区「高级断言（可视化键值对加请求头与 JSON 字段）」；按回车默认「保存策略」，点「试跑一次」单独触发；
     - `NotificationPolicy` 主/备接收人改为项目成员下拉（可手输兜底），时长支持选分钟/小时单位，不再让人心算 `86400 秒`。
  5. **故障页首屏提效**：
     - `ProjectIncidents` 补搜索与状态筛选（活跃 / 观察中 / 已关闭），严重/告警用红黄明显区分，显示处理人昵称；“未配置通知渠道”加直达跳转链接；
     - `IncidentDetailPane` 固定头部压至 2 行（探针条合并为单行摘要胶囊，点击展开明细）；把重启与修复直接提到首屏 `诊断与处置` Tab（5 Tab 收为 4 Tab），统一顶部弹窗与 Tab 内的权限判断和验收要求规则；通知表显示渠道名称而非随机 ID；探测时间线合并为 1 个时间列；7 天监控表高亮异常突刺行并删重复切换按钮；预设诊断加列表排版，预算输入加快捷金额按钮。
  6. **接入节点改 3 步向导**：
     - `RemoteSshBootstrapModal` 拆成：① 连接主机并核对指纹 → ② 登录凭据（支持本地选文件导入私钥）与资源配额（磁盘 GiB 与 PIDs 分开单独带标签，反向隧道端口/CA 证书折进高级）→ ③ 环境检查与分步安装状态；修改节点名等无关字段不清空已通过的环境检查；
     - `RemoteReconcileModal` 自动预填节点已有主机、端口与用户名。
  7. **模型配置、成员、项目与连接页瘦身**：
     - `ModelConfigModal` 主屏只留 5 项：厂商快捷预设（点 Claude/DeepSeek/OpenAI/Ollama 自动联动协议 + Base URL）→ 显示名称（自动生成 `config_id`）→ Base URL → API Key（编辑态直接可用已存密文点「测试连通性」）→ 模型 ID 与单价。其余 15+ 计费和高级参数全部收进「高级计费与兼容参数」折叠区；按钮「发布新修订」改「保存配置」；列表页模型表默认折叠或紧凑摘要；
     - `ProjectMembersPanel` 选成员改下拉或空输入，不再默认填自己防误操作；隐藏英文权限代码至次级 tooltip；
     - `ProjectSettingsPanel` 合并基本名称与自动化保存体验（或改名未保存时阻断并提示），默认环境列表显示可读环境名，预算快捷按钮联动币种符号；
     - `ConnectionPanel` 填本机地址时内联一键允许，去掉开屏即灰的阻断感；已连接卡片补上**当前连接的 Hub URL**，把游标/流 ID/`lock_not_held` 收到技术详情折叠区。
- **验收**：完成一次「建项目 → 配模型 → 导仓库 → 提需求 → 看开发 → 合并审查 → 接节点绑环境 → 批准上线 → 看日志/配告警/修故障」全流程无跳页迷路、无手抄 ID、无表单阻断。

---

## Phase 5：视觉设计系统与桌面端原生手感打磨（纯前端 + 轻量 Rust）

把基础可读性、Windows 原生观感和桌面软件该有的效率细节一次性拉齐。

### Step 5.1 字体排版、对比度与深浅色主题修复

- **涉及文件**：
  - `apps/desktop/index.html`
  - `apps/desktop/src/styles/tokens.css`
  - `apps/desktop/src/styles/base.css`
  - `apps/desktop/src/styles/components.css`
  - `apps/desktop/src/styles/panels.css`
  - `apps/desktop/src/components/Icons.tsx`
  - `apps/desktop/src-tauri/src/main.rs`
- **具体改法**：
  1. **修 Windows 中文粗细塌陷**：删除 `base.css` 的 `font-synthesis: none`，关键标题字重明确用 `600/700`。
  2. **放大过小字号**：正文基线 `--text-base` 提到 `13.5px`（或 `14px`），最小可读中文字号收底 `12px`，消除全站 `10px` 微型中文；`Icons.tsx` 图标收敛到 `14 / 16 / 20` 三档并匹配合适线宽。
  3. **修全站对比度**：
     - 浅色模式拉开表面层次（如 canvas `#eef1f6` / sidebar `#f3f5f9` / list `#f8f9fc` / surface `#ffffff`）；
     - 提亮 `--text-faint` 使浅暗主题下 ≥ 4.5:1（或辅助占位符 ≥ 3:1）；
     - 暗色主按钮改 `--accent: #2563eb` / `--accent-hover: #1d4ed8` 配纯白字 `--accent-fg: #ffffff`（同步修好左上角品牌标志「云」）；
     - 步骤球亮黄/亮绿底改深色数字（`#0b111e`），告别白字糊底。
  4. **修暗色冷启动闪白与原生控件**：
     - `index.html` `<head>` 内加一段极短同步 `<script>`，在首帧渲染前读 `localStorage["cloudhelm-theme"]` 写入 `document.documentElement.dataset.theme` 并设置初始背景色；
     - `src-tauri/src/main.rs` 开放命令或随前端切换同步调用 Tauri `window.set_theme(...)` 匹配 Windows 原生标题栏深浅色；
     - `base.css` 补齐 `.ch-select option, .ch-select optgroup` 深浅色背景文字色、`.ch-input:disabled / :read-only` 明显灰底与不可编辑光标、`::-webkit-scrollbar-corner { background: transparent; }`、复选框居中对齐。
- **验收**：浅色与深色模式启动零闪白屏；Windows 100% 缩放下中文标题与正文层次分明；所有按钮、徽章、步骤球、下拉菜单、只读框、双滚动条边角无对比度翻车或白块。

### Step 5.2 控件去重、去套娃边框与可读细节打磨

- **涉及文件**：
  - `apps/desktop/src/styles/components.css`、`apps/desktop/src/styles/panels.css`
  - `apps/desktop/src/components/Primitives.tsx`
  - `apps/desktop/src/components/DiffViewer.tsx`
  - `apps/desktop/src/lib/format.ts`
- **具体改法**：
  1. **消灭 3~4 层套娃边框**：规范卡片内嵌套规则——外层 `.ch-card` 带 1px 边框，内部子区块只用 `--bg-subtle` 无外框底色或横向 1px 分割线，禁止圆角框套圆角框。
  2. **明确区分“可点 / 不可点”**：`.ch-step-pill`、`.ch-stat-tile-btn`、`.ch-metric-pill-btn` 等可点击元素统一带小箭头或链接色，hover 有明显高亮；收束 `.ch-code-tag` 只用于等宽代码/路径标识，状态与提醒一律用带语义色的徽章。
  3. **简化时间与时长**：
     - `<TimeText>` 默认只展示简洁时间（24 小时内显 `3 分钟前`，跨天显 `12-24 16:28`），完整年月日秒与 UTC 收进 hover tooltip；
     - `format.ts` 新增 `formatDuration(seconds)`（如 `86400 -> 24 小时`、`90 -> 1 分 30 秒`），替换全站裸秒数和 `period_seconds / 60` 丑小数；`shortenId` 默认缩到 `8…4` 防窄列撑爆。
  4. **打磨基础组件**：
     - `IdChip` 加 `min-width: 0; overflow: hidden; text-overflow: ellipsis;`，复制按钮热区扩到 `22×22px`，复制失败给出提示；给 `JsonDrawer` 和 `DiffViewer` 补复制按钮；
     - `ActionButton` 去掉原生 `title` 防止双气泡重叠，禁用提示改用 Portal 定位（自动避让窗边与 `overflow` 容器）或按钮旁行内文字；
     - `.ch-disclosure[open] > summary svg` 加 `transform: rotate(180deg)`；
     - `KeyValueGrid` 改 `auto-fit` 消除两项挤左；表格加粘性 `th` 和 `overflow-wrap: anywhere`；
     - `DiffViewer` 监听 `diff` 变更重置 `openMap`、取消每文件 440px 内部滚轮劫持（改为整区平滑滚动 + 文件目录跳转）、行号用 `min-width: 48px`、复制代码剥离 `+/-` 前缀、补自动换行开关。
- **验收**：扫一眼页面就能分清哪块能点、哪块是状态、哪块是代码；页面时间不再撑换行；禁用按钮贴窗边悬停提示完整可见。

### Step 5.3 桌面端分栏拖拽与键盘效率补齐

- **涉及文件**：
  - 新增 `apps/desktop/src/components/ResizablePane.tsx`
  - `apps/desktop/src/styles/shell.css`、`apps/desktop/src/styles/base.css`
  - `apps/desktop/src/components/CommandPalette.tsx`、`apps/desktop/src/components/ListPanes.tsx`、`apps/desktop/src/components/Primitives.tsx`
- **具体改法**：
  1. 新增 `ResizablePane` 分割条，给任务列表、环境列表、故障列表、右侧抽屉开放鼠标拖拽调宽（设合理最小/最大宽并存入 `localStorage`）。
  2. 修复 `shell.css` `<= 1120px` 媒体查询强行用 CSS 锁死侧边栏的问题：改为 JS 监听窗口变窄时建议收起一次，用户手动点展开按钮随时生效。
  3. 补齐键盘体验：全站所有可交互元素加统一 `:focus-visible` 焦点环；`CommandPalette` 方向键切换调用 `scrollIntoView({ block: "nearest" })`；任务/环境/故障列表支持上下键切换条目；`SegmentedControl` 支持左右方向键切换。
- **验收**：桌面端列表和抽屉宽度可自由拖动且重启记住；纯键盘可顺畅操作导航、列表、命令面板与弹窗。

---

## 每阶段验证与交付检查

每做完一个阶段，按顺序跑完对应验证再进下一阶段：

1. **Windows 前端构建与契约校验**：
   ```powershell
   node apps/desktop/scripts/generate-agent-contract.mjs --check
   npm.cmd --prefix apps/desktop run build
   ```
2. **Windows Tauri 原生检查**（涉及 Phase 2.3 / Phase 5.1 Rust 改动时必跑）：
   ```powershell
   cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
   ```
3. **WSL 后端与同步检查**（涉及 Phase 3 后端契约与路由改动时必跑）：
   ```bash
   uv run --locked --offline --no-sync python -B -m scripts.p1.check_sync
   uv run --locked --offline --no-sync python -B -m scripts.p6_autopilot_check
   ```
4. **人工端到端走查（每批必测）**：
   - 浅色 + 深色双主题，1280×800 与 1440×960 两种窗口尺寸；
   - 拖选弹窗文本到遮罩、提交慢请求并行点其他按钮、切 Tab 切回查草稿、断网重连看是否清屏；
   - 完整跑一遍：连接 Hub → 新建项目 → 配模型测连通 → 导源码 → 提需求 → 看 AI 流式与工具卡片 → 合并审查看 Diff → 接节点绑环境 → 批准部署 → 看实时日志 → 触发/处理故障。
