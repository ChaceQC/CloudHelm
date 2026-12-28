# 工作区人工接管与交还

人工接管与交还复用 Workspace 队列与操作账本，确保同一时刻只有一个写入者（契约见 [handoffs.py](../../packages/contracts/workspaces/handoffs.py)）。环境初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)。

## 1. 在 Desktop 接管与编辑

在 Desktop「任务」页打开目标任务的工作区控制抽屉，选定工作项并点击「申请接手」。待执行器确认交出写入权后即可直接在线编辑本工作项可写范围内的文件，关闭窗口前先点击「保存到工作区」等待执行器落盘确认；重连后可从同一工作项点击「继续编辑」。

- `GET /api/tasks/{task_id}/agent-summary` 在每个工作项返回最近一次 `handoff_id` 与 `handoff_state`（无交接记录时均为 `null`）。
- `POST /api/workspaces/{workspace_id}/editor` 为只读查询（需设备会话、`resource.read` 与 `workspace.write`）：传 `{}` 获取任务输入引用、工作区版本与文件清单摘要；传 `{"path": "src/app.py"}` 时仅当前接管人可读本项可写的 UTF-8 文本（单文件上限 48 KiB，拒绝敏感路径或敏感内容；新建尚未保存的文件返回 `file: null`、`content_utf8: null`）。
- 调用 `GET /api/workspaces/{workspace_id}/handoffs/{handoff_id}/diff`（需 `resource.read` 与 `operation.query`）可对比接管前后两份冻结快照的文本差异（最多 8 个文件、总计 8192 字节，自动脱敏敏感内容）。

## 2. 接管与交还接口

`POST /api/workspaces/{workspace_id}/handoffs` 需要用户设备会话、`workspace.write` 权限与 `Idempotency-Key`，请求体携带任务三版本、`input_set_ref`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest` 与 `reason`：

1. **发起接管（`action="takeover"`）**：不传 `handoff_id`，返回 HTTP `202` 与 `handoff_id`，状态进入 `handoff_pending`。若存在未结束的工作区或开发环境操作，直接返回 `workspace_operation_pending`，须先核对原操作。
2. **确认接管完成**：通过 `GET /api/workspaces/{workspace_id}/handoffs/{handoff_id}` 查询；执行器在写锁内确认无其他写入者并冻结接管前的初始快照，Hub 校验后将状态置为 `human_owned` 并递增工作区版本与写入版本号（`write_generation`）。接管期间自动推进暂停，且不销毁该工作区开发环境。
3. **人工修改文件**：处于 `human_owned` 时，仅当前接管人可调用 `POST /api/workspaces/{workspace_id}/files` 写入文件（须带精确版本与摘要，冲突拒覆盖）。
4. **交还工作区（`action="return"`）**：使用新 `Idempotency-Key` 调同一 POST 接口，传 `action="return"`、原 `handoff_id` 与最新修订和文件清单摘要。状态先转 `return_pending` 停止人工写入，执行器冻结交还快照，Hub 校验后恢复 `agent_owned`。

关闭页面、断线、超时或 Worker 重启**均不会自动交还**；冻结操作结果不明时保持 `pending`，恢复时先按原操作 ID 核对。

## 3. 差异核对、输入确认与恢复开发

- **变更清单与失效传播**：交还结果完整列出接管前后全部增删改文件的元数据与摘要（不截断），快照存于 `CandidateStore` 不写入 DBOS 检查点。交还同事务递增工作区版本、写入版本号与任务 `input_validity_revision`，将该任务旧输入与正式验收报告标为 `needs_review`，清除本工作项及依赖项的旧候选（即使未改动文件，接管项也需重新提交候选）。
- **确认新输入**：核对交还差异后，由原交还人调用 `POST /api/workspaces/{workspace_id}/handoffs/{handoff_id}/confirm-input`（需设备会话、`workspace.write` 与 `task.command`），传幂等键、任务三版本及交还查询返回的 `returned.snapshot`（填入 `returned_snapshot`）。确认后，其他分工、输入引用与工作区均未变化的独立开发项候选可继续复用。
- **恢复 Agent 开发**：确认输入后沿原 Session 与最新修订启动新 Run，上下文和 `task_read` 会自动带入本次交还记录与差异引用。未交还前仅阻塞当前工作区，不影响其他工作项。

## 4. 边界与集成验证

- 人工编辑统一通过服务端工作区接口落盘，不支持本地编辑器直接改工作盘文件或在 Desktop 本地执行 Git。
- 宿主机重启后若开发环境暂停操作卡在运行中，维护者可按原暂停 `operation_id` 触发 Worker 核对；仅当日志、Hub 登记、ResourceHost 停机记录与磁盘回收状态全部一致时才标为 `suspended`。

在 WSL 仓库根目录运行工作区可写范围与人工接管集成测试：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.writable_paths_and_handoff
```
