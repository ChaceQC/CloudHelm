# 工作区人工接管与交还

人工接管和交还使用 Workspace 工作流及队列。开发环境按 [Hub 初始化说明](p1-hub.md#2-数据库初始化) 建立。

## 接管与交还接口

`POST /api/workspaces/{workspace_id}/handoffs` 要求当前人类设备会话、`workspace.write` 权限与 `Idempotency-Key`，请求体携带当前 `expected_version`、`expected_control_revision`、`expected_input_validity_revision`、`input_set_ref`、`expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest` 及 `reason`。

- **发起接管（`action=takeover`）**：不传 `handoff_id`。返回 HTTP `202` 和交接 ID，状态进入 `handoff_pending`。若存在未收尾的 Workspace 或开发环境操作，请求拒绝为 `workspace_operation_pending`，须先按原操作 ID 核对，不会取消或重放未知写入。
- **查询接管状态**：调用 `GET /api/workspaces/{workspace_id}/handoffs/{handoff_id}`。执行器在根目录写锁内盘点实际写入者并冻结基线快照；Hub 校验回执后登记 `human_owned`，并推进 Workspace 修订与写入版本号（generation）。
- **人工编辑**：处于 `human_owned` 后，仅该接管人可经 `POST /api/workspaces/{workspace_id}/files` 修改文件，仍须提交精确的文件/manifest、修订和写入版本号（generation），冲突时拒绝覆盖以保留用户文件。Runtime 借用旧人类命令 ID 不会获得人工编辑权限。
- **显式交还（`action=return`）**：调用同一 POST 接口，传入 `action=return`、原 `handoff_id` 和编辑后的最新修订/manifest。状态先转为 `return_pending`（禁止新人工写入），执行器冻结另一份不可变快照，Hub 校验回执后恢复为 `agent_owned`。接管与交还使用不同的幂等键，重试分别沿用原键和原请求。

关闭页面、断线、超时或 worker 重启均**不会自动交还**。查询接口可在原操作 ID 下完成已有 stage 的封存，但不重新采集工作区；若物理采集已开始但结果未知，状态保持 `pending`，恢复时须核对原操作，不能新建交接绕过。

## 变更差异与恢复开发

- **变更记录**：查询结果保存基线与交还快照的 commit、manifest、原操作及修订/写入版本号（generation）；`changes` 完整列出所有新增、删除、修改文件的前后元数据与内容摘要，不静默截断。两份快照留在 `CandidateStore`，后续开发不改变这轮差异；文件内容不写入工作流检查点或模型上下文，仅传递交接 ID、摘要或变更数。
- **失效传播**：交还同事务推进 Workspace 修订与写入版本号（generation）、推进 Task 输入有效性修订，将本 Task 输入及正式验收标为 `needs_review`，并将对应工作项置回 `ready`（历史报告与快照字节不变，旧 Run 无法使用新写入版本号）。
- **确认输入**：核对差异后，原交还人以设备会话及 `workspace.write`、`task.command` 权限调用 `POST /api/workspaces/{workspace_id}/handoffs/{handoff_id}/confirm-input`，传入 `Idempotency-Key`、Task 三项预期修订（`expected_version`、`expected_control_revision`、`expected_input_validity_revision`）以及交还查询中的原始 `returned.snapshot`（作为 `returned_snapshot`）。仅当当前失效由此次归还产生、无后续失效且工作区仍匹配该快照时才允许确认。确认只恢复开发输入与来源，原报告、候选选择和人测结论不随之恢复（无来源记录的历史交还不自动补认）。
- **继续推进**：确认后用原 Session 和最新修订启动新 Run。新 Run 的上下文及 `task.read` 会附带交接记录、前后快照和差异引用。未交还前仅冻结当前工作区的冲突写入，不影响其他工作区；开发进程的 `suspend`/`dispose` 仍可按原入口清理。

## 支持范围

- **写入隔离**：支持平台服务作为唯一写入者以及经盘点确认的只读 Runner；人类通过服务端文件接口编辑，不支持宿主编辑器、任意可写容器或 Desktop 本地 Git。开发环境版本变化后，仍挂载旧 binding 的容器须先按原操作 ID 停止并核对，不能忽略未知写入者继续交权。
- **宿主重启后的暂停核对**：若宿主重启后原开发资源组已释放、环境暂停仍在途，维护者可按原暂停 Operation 重新调用 Worker 开发环境核对入口。仅当 Runner 日志、Hub 登记、原 ResourceHost 停机回执、瞬态盘回收和持久卷占用全部匹配时才登记 `suspended`（缺 Docker socket、HTTP 已受理或 DBOS 已返回均不能单独证明停机；已释放的原资源身份不能再次启动）。

本模块新增一张交接表，开发验证记录见 [P2.3-01 记录](../acceptance/p2/p2-3-01.md)。
