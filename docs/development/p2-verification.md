# 正式验收与报告失效规则

正式 HTTP 验收由独立执行服务运行，报告绑定具体候选版本和当时的验收输入。人工交还工作区会推进输入版本，选用已有报告前须确认它仍有效（见[写入权说明](p2-handoffs.md)）。

## 执行与报告

观星手册的 `handbook-v1-checks` 和 `handbook-v2-checks` 只运行 `site` 阶段。平台按登记版本核对独立脚本和 Edge 执行程序，浏览器只能读取本轮站点的资源。首页、入口脚本和帮助页分别有检查编号。脚本在首个失败项退出，报告里的 `failure_detail` 给出失败资源和响应类型，未执行的项目单列为缺少结果。未登记的验收包会被拒绝。

Node 的 `node-pair-v1-checks` 和 `node-pair-v2-checks` 只运行 `node-pair` 阶段。[独立脚本](../../scripts/node_pair/check.py)从隔离入口核对首页版本，直接读取 API 的 `/status`，再通过前端读取 `/api/status`。原便签和改名便签仍运行原有的四个验收阶段。

在 Windows 配合 WSL 验收时，需让 Runner 能从 `PATH` 找到已安装 Playwright 的 `python.exe` 和 Windows Edge。独立 Linux 节点用本机 Edge 与 Python 的 Playwright，实测版本为 1.59.0。便签仍执行下文的四阶段检查。

验证 Run 提交报告时，会自动把失败、缺项和未知结果送进[返工流程](p2-rework.md)。修完问题必须用新候选重跑完整正式验收，不能拿模型自述或开发自测关闭问题。

### 独立验证 Agent

验证 Agent（`verifier`）用 `agent-r2` 指令和 `named-verify-r1` 工具，经 `POST /api/tasks/{task_id}/verification-runs` 启动或续接（需 `task.command`、`resource.read`、`operation.query`、`fact.archive`），传 `work_item_id`、`candidate_id`、`round_id` 和可选 `setup`（已准备阶段、本机地址和准备证据）。参数见 [verification_agent.py](../../packages/contracts/p2/verification_agent.py)。

|记名工具|作用|
|---|---|
|`task_read`|读当前 Task 状态和工作项目标|
|`candidate_list_directory` / `candidate_read_file`|从工作区冻结或最终集成提交只读看目录和文件|
|`verification_run_phase`|传 `phase`，按服务端绑定的地址和准备证据运行该阶段，保留检查 ID、失败项和未知结果|
|`verification_finalize`|汇总同候选/轮次的各阶段结果，生成正式报告和可读 Markdown 报告|
|`verification_result`|传 `report_id`，返回中文结论、报告路径、当前有效性和证据|

- **结果交接**：模型输出 `VerificationHandoff`，服务端重读原报告核对候选、轮次和有效性后再写入 Run。
- **分阶段推进**：每轮 Run 只跑一个已准备阶段（执行服务在 `seed` 后重启实例、在 `verify-persisted` 后注故障，再新开 Run 传新准备证据）。同一 Session 锁死候选、轮次和策略；子进程超时取 300 秒与 Run 剩余时间的较小值，超时记 `unknown`。
- **只读访问**：文件上限 64 KiB、单次返回 8 KiB UTF-8，二进制/超限/命中秘密规则时返回原因；分页和 diff 细则见[只读审查](p2-review.md)。

### 内部 Python 执行入口

1. 按[候选说明](p2-candidates.md)拿到候选版本；正式验收脚本从平台内部检出的已登记版本只读加载，不用候选仓库自带的测试。
2. 执行服务准备隔离本机实例并登记准备证据（`seed` 后重启和 `not-ready` 故障注入由执行服务证明）。
3. 内部生产者调 `VerificationApplication.run_phase(actor, task_id, request, base_url=..., idempotency_key=...)`（需匹配启用的 `integration`/`product` 生产者及权限）。
4. 按 `baseline → seed → 实际重启 → verify-persisted → 实际故障 → not-ready` 收齐四阶段后，调 `VerificationApplication.generate_report(...)` 归档只读报告并返回 `view`、中文 `summary` 和 `markdown`（缺项报告可归档，但不能选作通过）。

准备证据要求（`product` 生产者）：`EvidenceRecord.result=passed`，绑同候选、`InputSet` 和环境；`support_scope` 含当前阶段；`fact_digest` 匹配 `delivery_digest({"base_url": origin, "phase": phase, "candidate_id": id, "input_set_digest": digest})`；`base_url` 仅限带端口的 `127.0.0.1`/`localhost`/`::1`。

原便签项目分四个阶段执行 50 项检查（43 + 3 + 2 + 2）。执行前先写操作意图，同一幂等键重发返回原结果。已有意图但没有结果时会返回 `verification_phase_outcome_unknown`，需要先查清原操作。缺少必需结果或有完整性错误时不能通过。

### 三种搜索验收

确认 `title`、`body` 或 `keyword` 后，原有 50 项之外还要核对搜索接口和 Edge 页面，合计 52 项。Worker 从目标分支与候选合并后的提交重新构建，加载已校验的前端、后端和 PostgreSQL 归档。专用搜索验收库不预填预览便签，预览环境仍沿用原示例数据。

基础阶段先跑原有 43 项，再用[独立搜索样例](../acceptance/p3/README.md)检查接口和页面。脚本在私有临时目录运行。Linux 端需要能通过 WSL 调用 Windows 的 `python.exe` 和 `wslpath`，Windows Python 需安装 Playwright 和 Edge。缺少环境时保留缺项，不能把 API 成功当成页面通过。后续三个阶段仍要写入标记、重启后端、停止数据库，核对数据保留和故障响应。

若出现 `search_database_not_empty`，先核对本轮验收实例和初始化记录。检查脚本只清理自己创建的便签，不会删除预先存在的记录。

### 文案和迁移验收

从[便签项目的需求变更入口](p1-desktop.md#给同一任务分工)选择本轮要求。两题都保留原有 50 项。Worker 先校验队首构建的三份镜像，再加载本轮登记的检查脚本。每次验收使用新库。

| 题目 | 初版 | 追加版 | 总项数 |
| --- | --- | --- | --- |
| 文案 | `copy-initial`，标签页与首页一级标题均为“我的便签” | `copy-revised`，标签页仍是“我的便签”，首页一级标题改为“随手记” | 51 |
| 迁移 | `migration-initial`，索引列为 `title` | `migration-revised`，索引列依次为 `title, id` | 53 |

文案检查对应 `frontend/index.html` 和 `frontend/src/App.tsx`。基础检查清空本轮创建的便签后，用 Windows Edge 执行[页面检查](../acceptance/research/check_copy.py)，核对新增、改名、刷新和删除后的标题和列表。出现 `copy_database_not_empty` 时先核对初始化数据。

迁移检查对应 `backend/app/models.py` 和 `backend/migrations/versions/0003_notes_title.py`。在本轮首次写入便签前，Worker 执行三项检查。

1. 主库从空库升级，用[只读 SQL](../acceptance/research/check_migration.sql)检查实际版本、新旧索引、列序、唯一性和空表。
2. 在同一隔离 PostgreSQL 实例里新建第二个数据库，先升到 0002 并[写入两条同名便签](../acceptance/research/seed_migration.sql)。用候选后端检查 `/ready` 返回 503，再升到 0003，核对两条记录的全部字段和索引，运行[重启前后读写检查](../acceptance/research/verify_upgrade.py)。
3. 在候选后端容器中[读取 ORM](../acceptance/research/check_orm.py)，检查原索引和新索引的声明，并确认 Alembic 只有一个终点。

迁移检查须从队首执行。仅给验证 Agent 提供 HTTP 地址时无法检查数据库，报告会记录 `verification_migration_instance_required` 并列出缺项。

## 报告查询与采用

- `GET /api/tasks/{task_id}/verifications/{report_id}`：查原报告、证据引用、当前 `applicability` 和 `usable`。
- `GET /api/tasks/{task_id}/verifications/{report_id}/markdown` 返回可读报告，按本次登记的方法逐项列出场景、判定和标准。
- `POST /api/tasks/{task_id}/verification-selection`：传幂等键、Task 三版本和 `report_id`（需 `task.command`），只有当前有效的 `passed` 报告可选用。

### 逐项确认交付

合入后选用该次合入的正式报告，再调 `POST /api/tasks/{task_id}/work-items/accept`。每次只确认一个工作项。请求带上幂等键、任务的三个版本号、`work_item_id`、`expected_work_item_revision`、`expected_candidate_id`、`report_id` 和报告的 `evidence.input_set_ref`（填入 `input_set_ref`）。

桌面端把“本项候选”显示的编号填入 `expected_candidate_id`。单人任务使用入队的工作区候选，集成项使用组合候选，开发项使用这次组合为该项选定的原始候选。三个工作项可以共用同一份正式报告，各自的候选编号不同。

Hub 根据已合入的记录核对候选、权限、必需检查和阻塞返工。候选不符时返回 HTTP 409 和 `work_item_acceptance_candidate_mismatch`，请刷新任务，核对[该项的合入来源](p2-merge-queue.md#合入后确认各项交付)后再提交。通过后在同一事务更新工作项和任务版本，返回 `work_item_accepted`。完成任务仍需单独提交 `complete_task`。

## 依赖变更与报告失效

- **登记影响**：调 `POST /api/projects/{project_id}/verification-impacts`，传幂等键、**被替代的旧引用** `producer_ref`、新变更 `change_ref` 和 `reason`（需 `fact.archive` 和 `resource.read`）。
- **同步传播**：同事务把依赖该旧引用的报告标 `needs_review` 并推进未终态 Task 的输入版本（单次最多影响 128 条）。还没归档的新报告在归档时会同步对照已登记影响，命中旧引用立刻标 `needs_review`。
- **下游复核**：Task 完成、建 Release、部署预检和发步骤许可都会重查报告有效性。建 Release 另需 `artifact_runtime` 运行验证。当前正式验收支持便签示例项目 HTTP 方法，记录见 [P2.2-02](../acceptance/p2/p2-2-02.md)。
