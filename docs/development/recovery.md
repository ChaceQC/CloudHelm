# 部署中断后如何恢复

当部署因网络中断、节点重启、撤权、迁移异常或部分服务更新失败而停滞时，在 Desktop「发布与环境 → 环境列表」选中目标环境，打开「部署计划」页签（或从全局抽屉打开原部署计划）并刷新状态。处理前先判断**数据库迁移是否已经开始**：迁移前在归档阶段中断或已确认停止在参数检查阶段的部署，可按第 2 节执行归档清理；迁移一旦开始，必须先核对原操作，不能使用归档清理解除占用。

## 1. 核对原操作与节点现场

具备 `resource.read` 权限的用户可点击计划顶部的操作 ID 查询本次部署，记录环境绑定、操作 ID、`plan_digest`、最后执行步骤与错误码，再对照「节点上报的环境状态」核对环境修订号、数据库版本（无库项目为空）以及各服务的运行状态、Release、镜像与配置。

| 现场情况 | 处理步骤 |
| --- | --- |
| 归档准备中断，步骤状态为 `unknown` | 恢复连接并等待节点补报原下载结果；决定放弃本次部署时按第 2 节清理 |
| 迁移提交后断线，状态为 `needs_reconciliation` | 等待原迁移结束，由节点按原操作 ID 查实际数据库版本与后置检查；结果不明时保持现场，不重放也不自动降级 |
| 迁移明确失败（`failed_known`） | 保留原账本，由维护人员核对事务、数据库版本与失败原因；服务恢复计划要求原迁移成功，不能直接覆盖失败迁移 |
| 部分服务已更新，其余服务缺失或仍为旧版（`partially_applied`） | 按服务核对镜像与配置，按第 3 节申请停止原操作并生成服务恢复计划 |
| 迁移已成功，后续步骤因撤权、许可过期或健康检查失败中断 | 等待原节点补报结果；尚未停止时按第 3 节申请取消并走恢复计划 |

节点常驻进程会在后续轮询中自动核对 `unknown` 步骤。若节点进程重启后需要手工补查，维护人员在原安装上沿用原配置与原账本运行：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

命令仅写入本地核对记录并向 Hub 补报，不启动新步骤。返回 `original_facts_reported_no_new_step` 表示已核对到尚未开始的步骤并正常退出；若仍显示待核对，按[Remote Agent 错误处置](remote-agent.md#常见远端错误处置)排查。

若节点重启后卡在等待停止确认，先确保审批人已提交取消申请，再用上述 `--reconcile-operation` 命令查询停止请求并上报 `stopped`。随后按[重新登记步骤](remote-agent.md#启动补报与重启后重新登记)完成执行器重新登记，等待新实例上报后再刷新原计划。

## 2. 迁移前中断：确认归档清理

仅在决定放弃本次部署且迁移尚未开始时，由节点维护人员先按[迁移前中断清理](remote-agent.md#21-迁移前中断的首装与升级清理)运行 `--closeout-operation` 永久作废原操作并上报清理记录（首装确认无残留容器与卷、专用 Docker 已停；升级确认原服务与数据库状态未变）。

当计划状态变为 `closeout_pending` 后，由具备 `deployment.approve` 权限的用户核对原操作、节点清理记录摘要与保留的磁盘额度，在界面点击「确认清理并解除占用」（或调 `/deployment-plans/{plan_id}/closeout`）。

刷新后状态变为 `closed_retained`，环境占用锁解除，保留的磁盘继续计入宿主机配额。后续安装或升级请新建普通部署计划并重新审批。

## 3. 停止原操作并执行服务恢复计划

适用于已进入迁移或部分更新服务后中断的部署：

1. **申请取消原操作**：由具备 `deployment.approve` 权限的用户点击「申请取消部署」（提交 `plan_digest` 与 `expected_control_revision`），等待刷新至 `cancellation_status=stopped`。停止不会回滚已完成的变更，环境仍由原操作占用。
2. **生成恢复计划**：由具备 `project.manage` 权限的用户选择恢复目标 Release（默认继续完成目标版本；切回原版本要求数据库镜像、迁移链与配置完全兼容）和执行截止时间，核对需要重建的服务清单后生成恢复计划（携带 `recovery_of` 指向已停止的原操作 ID）。
3. **预检并审批恢复**：由具备 `deployment.approve` 权限的用户运行部署预检（`/readiness`），确认需重建服务与中断影响后批准恢复计划。
4. **核对恢复结果**：按**新操作 ID** 跟踪进度。Hub 签发首个恢复许可时将环境占用移交恢复操作；节点仅重建差异服务（已符合目标的服务保持不动）并执行健康验证（至少持续 30 秒采样），两步均成功且节点与 Hub 修订一致后恢复完成。

恢复计划不会重新下载或构建镜像，请确认所选 Release 的镜像仍在目标机上。若服务恢复计划自身再次中断，使用**最近这次恢复操作的 ID** 重复核对流程。若当前没有可用的恢复版本，请核查原操作是否已停止、节点上报是否与停止记录一致、是否存在未登记资源以及原迁移是否成功，严禁直接手工清空数据库中的 `active_operation_id`。

## 4. 其他中断场景处置

| 场景 | 处置入口 |
| --- | --- |
| Runner 资源占用未释放 | 在任务详情或全局抽屉查看「Runner 资源占用」，按预留 ID、执行器和资源池核对[Runner 资源账本](runner-ledger.md#2-重启与异常恢复)；失联期间不要重建空账本 |
| 目标机与 Hub 失联需紧急恢复 | 预先授权的本机管理员按[本机应急维护与交还](emergency-recovery.md)在目标机锁定并恢复服务，重连后在 Desktop「发布与环境 → 服务器节点」核对并审批交还 |
| 业务数据损坏或账本丢失 | 在线环境按[在线加密备份](backup.md#1-环境在线加密备份与还原)校验摘要还原；离线备份在 Desktop「设置 → 连接与诊断」查看恢复点，并按[离线备份与隔离还原](backup.md#3-核对清单与隔离还原)操作 |
| 从旧备份还原 Hub 控制库 | 保持 API、Worker 与通道停机，先按[启动前比对任务和目标机](backup.md#4-启动还原-hub-前的比对补记与授权)核清阻塞项，再按[Worker 恢复说明](../../services/hub-worker/README.md)授权启动 |
| 同版重启后研发任务停在等待 | 核对[Agent 运行时](agent-runtime.md)中的会话等待与预算、保留[工作区接管](handoffs.md)现场；若 Git 已合入但状态停在 `applying`，在[合并队列](merge-queue.md)按原尝试核对 |

## 5. 常用恢复接口（前缀 `/api/projects/{project_id}`）

取消、生成恢复计划、审批和确认清理属于不同的写操作，须各自使用新的 `Idempotency-Key`；仅同一请求响应不明时沿用原身份、原请求体和原幂等键重试（Desktop 端见[未确认写命令](desktop.md#未确认写命令与本地命令日志)）：

| 请求 | 核对要点 |
| --- | --- |
| `GET /deployment-operations/{operation_id}` | 分别核对 `status`、`cancellation_status`、`step_progress` 与可选 `recovery_release_ids` |
| `POST /deployment-operations/{operation_id}/cancel` | 传原计划 `plan_digest` 与当前 `expected_control_revision` |
| `POST /deployment-plans/{plan_id}/closeout` | 传原计划 `plan_digest` 与节点清理 `receipt_digest`（仅用于迁移前中断清理） |
| `POST /environments/{binding_id}/deployment-plans` | 传 `recovery_of`（已停止操作 ID）、目标 `release_id`、原 `config_revision_id`、当前 `expected_environment_revision`、`expected_state_digest` 与 `start_before` |
| `GET /deployment-plans/{plan_id}/readiness` 与 `POST .../approvals` | 对新恢复计划执行预检并提交 `plan_digest` 与 `expires_at` |
| `GET /environments/{binding_id}` | 核对 `active_operation_id` 与最新节点观测 |
