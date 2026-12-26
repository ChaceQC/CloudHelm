# 阶段 1 验证记录

2026-12-26 在 `dev / 22bbc1f` 上接着完成 [DEV-01～05](../../implementation/backend-refactor/01-development.md) 和 [AUTO-02](../../implementation/backend-refactor/00-automation.md#auto-02)。Hub 接口为 `p1-hub-api-r30`，工作流应用为 `0.17.0`。使用同版组件和新空库。

## 两次返工

在 WSL Ubuntu 24.04 中导入[观星手册](fixtures.md)，让 `main` 和 `delivery` 都从 `fe61ad007d6289f54e9c89bfdf3e073ef2ffd7e4` 开始。样本要求首页包含观测地点，声明了 `site` 服务需要的证书文件，未提供上线证书。两次检查均未启动 Desktop。

- **合入前验收失败**。首轮首页缺少观测地点，`site.home` 未通过。Worker 撤回旧条目，将失败原因交回原开发会话。第二轮验收通过，代码只合入 `delivery` 一次。重复申请完成返回原报告。交付进度显示本次提交使用的证书名、服务和挂载位置。
- **合入后人工退回**。测试账号要求修改首页标题。新工作区从第一次受测的集成提交 `43ba6d76d64c2506cb64e930d4db4a763f7e9693` 开始。改动同一行后，第二次合入得到 `b60b89e114f965466176ae74af06f4fb693dbca1`。测试账号提交通过结论后，返工项关联第二份验收报告，任务只生成一份完成报告。原工作区和 `main` 保留原样。

上述检查使用临时 PostgreSQL、DBOS Worker 和 Git 裸仓库。模型通过离线 HTTP 响应调用工作区工具，镜像构建由测试脚本登记结果。HTTP 检查读取实际集成提交中的文件，由本机服务响应。测试账号走人工测试接口。

## 定向检查

当时从仓库根目录执行 `.venv/bin/python -B -m scripts.backend_refactor.<脚本名>`（阶段 3 目录整理后已迁入 `tests/` 对应路径）。下表各项通过。

| 当时脚本（现行路径） | 核对结果 |
| --- | --- |
| `dependency_check`（现 [work_item_dependencies.py](../../../tests/integration/collaboration/work_item_dependencies.py)） | 下游写入失败后事务回滚。A 更新时旧组合失效，B 的迟到结果只归档。B 重交后可重新组合 |
| `start_check`（现 [task_start.py](../../../tests/integration/collaboration/task_start.py)） | 重复提交只有一个任务。Worker 强制中断后找回原 Run。撤权和接管期间不再派发 |
| `resume_check`（现 [task_resume.py](../../../tests/integration/collaboration/task_resume.py)） | 模型生成中暂停、操作返回时暂停、续跑出队前暂停均可恢复。非法 `final_result` 不影响后续模型请求。等待期间无法删除模型配置。上限 0 和 1 均生效，人工继续清零。接管后修改和交还、取消后迟到、并行工作项分别恢复均通过 |
| `task_source_check`（现 [task_source_branch.py](../../../tests/integration/collaboration/task_source_branch.py)） | 选定提交与跟随最新提交分别读取自己的验收项和可写范围。项目任务和手动草稿都保留所选分支和子目录 |
| `queue_check`（现 [merge_queue.py](../../../tests/integration/collaboration/merge_queue.py)） | 重复入队返回同一条目。分支前进后重建并重验，旧报告被拒。取消时先查原尝试，已合入的只登记提交。准备中断或冲突的条目撤回后，下一项开始执行 |
| `rework_check`（现 [rework_feedback.py](../../../tests/integration/collaboration/rework_feedback.py)） | 用两轮反馈和模拟的验收证据检查失效报告、无权结论、允许跳过及已完成任务的修复草稿。无独立验收报告时使用集成构建 |
| `cleanup_check`（现 [task_cleanup.py](../../../tests/integration/collaboration/task_cleanup.py)） | 模拟两台代理先后断开，停开发预览后在原工作区写入成功。模拟验收进程已停但磁盘未回收，任务仍无法关闭。按原预留确认回收后，自动排入取消核对 |
| `development_check` 及 `--human-test`（现 [autopilot_development.py](../../../tests/integration/collaboration/autopilot_development.py)） | 自动返工后合入。只开发时没有发布请求。要求人工测试时，任务显示待办并等待测试账号提交结论 |
| `human_retest_check`（现 [human_retest.py](../../../tests/integration/collaboration/human_retest.py)） | 两轮人工测试对应不同的集成提交。逐项核对了 Git 父提交、工作区、报告和测试结论 |
| `push_check`（现 [git_push.py](../../../tests/integration/collaboration/git_push.py)） | A 排队后分支前进到 B，远端只收到 A。慢推送期间另一项目仍能读源码。模拟超时后只查询远端，不重推 |
| `release_request_check` 分别传 `manual`、`after_acceptance`、`push_first`、`push_last`（现 [release_request_order.py](../../../tests/integration/delivery/release_request_order.py)） | 覆盖只开发、完成后自动发布、推送先完成和后完成。推错分支不会触发发布。分支前进后从任务页推送仍使用原提交。模拟发布验证失败后任务保持完成，报告不变 |

另外运行了以下检查。

- `.venv/bin/python -B -m scripts.p1.check_preview_stage_a`（现 [preview_modes_and_review.py](../../../tests/integration/previews/preview_modes_and_review.py)）覆盖代理规则、预览不可用、人工通过、允许跳过和退回。
- 用 `.venv/bin/python -B -` 调用 `scripts/p1/check_phase2_universal.py`（现 [universal_preview_proxy.py](../../../tests/e2e/universal_preview_proxy.py)）的双分支场景及 ChatBoard 预览输入检查。两个分支独立合入，子目录内外的冲突分类正确。API 和 Worker 拒绝预览使用部署环境绑定。候选专用参数和文件可用，停止时无需再读文件。
- `.venv/bin/python -B -m scripts.p1.check_database` 通过初装、重复初始化、权限和回滚检查，共 106 张业务表。在另一隔离库启动 Worker，`workflow_inventory` 核对 5 个定时任务及其队列通过。
- `.venv/bin/python -B -m scripts.p1.check_public_contracts` 通过。Hub 193 条路径、234 个操作，Remote 18 条路径，Runner 13 条路径。
- 解析了 785 份 Python 源码。业务模块中仅部署分析和故障调查仍在 `collaboration` 外创建工作项，按计划在 RUN-03 删除。旧的预览与开发环境模块导入、合并入队的 `target_branch` 参数和 `check_continue_limit` 已删除。

## Windows 桌面端

以下检查通过。Vite 提示 `feature-delivery` 与 `feature-operations`、`feature-models` 存在循环依赖。

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
npm.cmd --prefix apps/desktop run build
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml allows_p3_routes_and_rejects_traversal_or_unknown
```

## 复测和限制

首次复测时，任务页把等待人工复测显示成了普通返工阻塞。修正了待办顺序和旧结论的适用范围，两轮合入检查通过。站点样本首次声明证书时缺少 Compose 协议版本，达到返工上限后停止。补上 `cloudhelm.p1.compose-r3` 后通过。

`resume_check` 有一次返回 `authentication_failed`，保留会话校验，在新隔离库重跑通过。首次核对定时任务时测试仅注册了工程队列，DBOS 拒绝创建其他队列的定时任务。使用完整 Worker 队列后通过。

静态检查还发现 17 个历史脚本共 39 处导入仍引用已移除的接口，包括旧参考任务和 GHCR 模块。逐项对照 `22bbc1f`，这些引用在阶段 1 之前已存在。本次使用当前项目入口的独立脚本验证开发流程。

未调用付费模型，未执行真实应用镜像构建、跨机断网、外部 Git 服务推送、正式发布部署或 Tauri 窗口操作。
