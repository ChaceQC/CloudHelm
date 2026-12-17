# 工作区人工接管与交还

人工接管和交还走 Workspace 工作流和队列。开发环境按 [Hub 说明](p1-hub.md#2-数据库初始化) 建立。

## 接管与交还接口

`POST /api/workspaces/{workspace_id}/handoffs` 要求当前用户设备会话、`workspace.write` 权限和 `Idempotency-Key`，请求体带 Task 三版本、`input_set_ref`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest` 和 `reason`。

- **发起接管（`action=takeover`）**：不传 `handoff_id`，返回 HTTP `202` 和 `handoff_id`，状态转为 `handoff_pending`。如果还有没结束的 Workspace 或开发环境操作，直接拒绝返回 `workspace_operation_pending`，先按原操作 ID 核对。
- **查询接管状态**：调 `GET /api/workspaces/{workspace_id}/handoffs/{handoff_id}`。执行器在写锁内确认没有其他写入者并冻结接管基线快照，Hub 校验后将状态改为 `human_owned` 并递增工作区版本和写入版本号（generation）。
- **人工编辑**：处于 `human_owned` 后，只有该接管人能调 `POST /api/workspaces/{workspace_id}/files` 改文件（仍须传精确版本和摘要，冲突拒绝覆盖）。
- **手动交还（`action=return`）**：调同一 POST 接口，传 `action=return`、原 `handoff_id` 和最新修订/manifest。状态先转 `return_pending`（停新人工写入），执行器冻结新快照，Hub 校验后恢复 `agent_owned`。接管和交还用不同的幂等键。

关页面、断线、超时或 worker 重启都**不会自动交还**。采集已开始但结果不明时保持 `pending`，恢复先查原操作。

## 变更差异与恢复开发

- **变更记录**：查询结果带接管前后两份快照的 commit、manifest、操作 ID 和版本号，`changes` 完整列出新增、删除、修改文件的前后元数据和摘要（不截断）。快照留在 `CandidateStore`，文件内容不塞进工作流检查点或模型上下文。
- **失效传播**：交还同事务递增工作区版本、写入版本号和 Task 输入有效性版本，把本 Task 输入和正式验收报告标 `needs_review`，并将对应工作项退回 `ready`（旧 Run 用不了新写入版本号）。
- **确认输入**：核对差异后，原交还人用设备会话和 `workspace.write`/`task.command` 权限调 `POST /api/workspaces/{workspace_id}/handoffs/{handoff_id}/confirm-input`，传幂等键、Task 三版本和交还查询里的 `returned.snapshot`（作为 `returned_snapshot`）。确认只恢复开发输入，原报告、候选选择和人测结论仍需重验。
- **继续开发**：确认后用原 Session 和最新修订启新 Run，上下文和 `task.read` 会自动带入这次交还记录和差异引用。未交还前只挡当前工作区，不影响别的工作区。

## 支持范围

- **写入隔离**：只支持平台服务作为写入者和经核对的只读 Runner；用户通过服务端接口改文件，不支持本地编辑器直接改或 Desktop 跑 Git。
- **宿主重启后的暂停核对**：宿主机重启后如果原资源组已释放、环境暂停还卡在运行中，维护者可按原暂停 `operation_id` 重跑 Worker 核对入口；仅当日志、Hub 登记、ResourceHost 停机记录、瞬态盘回收和持久卷占用全部匹配时才标 `suspended`。

验证记录见 [P2.3-01](../acceptance/p2/p2-3-01.md)。
