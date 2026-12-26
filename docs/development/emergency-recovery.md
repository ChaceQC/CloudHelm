# 本机应急维护与控制权交还

当目标机与 Hub 失联且急需恢复业务时，经预先授权的本机管理员可在目标机通过本地 Unix Socket 发起应急维护，恢复服务并在重新连通 Hub 后由双方核对确认交还控制权。Hub、Desktop 与 Agent 均无权发起本机应急操作；相关数据契约定义见 [emergency.py](../../packages/contracts/maintenance/emergency.py)，身份与交还规范见[身份与权限](../decisions/identity-and-permissions.md)和[D04 §8.5](../design/04-release-deployment.md#85-本机应急恢复与交还控制权)。

## 1. 启用条件与授权签发

本机应急默认关闭：目标机未开启 `emergency.enabled=true` 或 Hub 侧节点未启用 `target.emergency_enabled` 时返回 `emergency_disabled`；身份契约层面的禁用状态返回 `emergency_mode_disabled`。

### 目标机配置与密钥准备

1. **节点配置**：在 Remote Agent 的 `remote.json` 中增加 `emergency` 段并设置 `"enabled": true`，可选自定义 `socket_path`（默认位于状态目录上级 `control/admin.sock`），并填写 `owner_user_id`、`owner_public_key_file`、`administrator_public_key_file` 与 `approval_file`（以及可选时钟漂移容忍秒数，默认 60 秒）。
2. **密钥与目录权限**：部署所有者与本机管理员分别保管 Ed25519 私钥（PEM 格式，权限 `0600`），公钥采用 DER 格式 SubjectPublicKeyInfo。`control/` 目录归运行账号与管理员组所有，权限为 `0710`，套接字为 `0660`，拒绝符号链接。
3. **准备授权档案**：所有者按 [EmergencyAccessProfile](../../packages/contracts/maintenance/emergency.py) 编写 JSON，填写 `installation_id`、`executor_instance`、`local_admin_identity`、`local_admin_uid`、`resource_scope`（绑定 ID 与安装 ID）、允许动作（`controlled_restart` 与/或 `restore_compatible_artifact`，支持项目内任意已部署服务 `ServiceKey`）、有效期（最长 24 小时）与单次执行上限（最长 900 秒）。
4. **签发本机授权**：所有者在目标机核对时间与授权范围后签发授权文件，输出 `approval_digest` 交管理员核对。支持两种作用域：`single_boot`（绑定本次 Linux `boot_id` 与 `CLOCK_BOOTTIME`）和 `cross_reboot`（允许跨整机重启在有效期内使用，配合默认 60 秒时钟漂移容忍度）。

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent.emergency \
  --issue "$PROFILE" \
  --approval-scope cross_reboot \
  --signing-key-file "$OWNER_PRIVATE" \
  --administrator-public-key-file "$ADMIN_PUBLIC" \
  --approval-file "$APPROVAL"
```

## 2. 目标机本机操作流程

目标机运行账号可选择常驻监听（`--serve`）或单次监听（`--serve-once`）打开本地 Unix Socket（`SO_PEERCRED` + Ed25519 挑战认证）：

```bash
# 运行账号启动本地应急监听（--serve 常驻，--serve-once 处理一条命令后退出并删除套接字）
uv run --locked --offline --no-sync python -B -m services.remote-agent.emergency --serve "$CONFIG"
```

管理员使用自己的系统账号通过 `--socket` 发送 JSON 命令，每条命令均携带管理员私钥签名与核对过的 `approval_digest`：

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent.emergency \
  --socket "$SOCKET_PATH" \
  --signing-key-file "$ADMIN_PRIVATE" \
  --approval-digest "$APPROVAL_DIGEST" \
  --request "$REQUEST"
```

| 请求示例 | 作用与核对要点 |
| --- | --- |
| `{"command":"lock","operation_id":"原操作 ID"}` | 锁定原部署与本机共用资源，关闭未启动的旧许可；若原部署仍在持锁运行则拒绝抢占，返回 `remote_binding_busy` |
| `{"command":"status","maintenance_id":"M"}` | 查询维护范围、恢复意图、恢复结果与解锁状态 |
| `{"command":"plan","maintenance_id":"M","recovery":{"action":"controlled_restart","service":"worker"}}` | 核对原步骤、容器、数据库、配置与资源后生成恢复计划及 `plan_digest`；切回兼容旧版本时使用 `restore_compatible_artifact` 并指定 `source_operation_id` |
| `{"command":"execute","maintenance_id":"M","confirm_digest":"计划摘要"}` | 核对 `plan_digest` 后先持久化恢复操作意图，再执行恢复动作；修改计划后须重新确认 |
| `{"command":"report","maintenance_id":"M"}` | 重连 Hub 后先补报原部署步骤结果，再经 `POST /remote/v1/emergency/reports` 上报恢复报告；动作中断时仅查询现场并报 `unknown`，维护锁保持不解 |
| `{"command":"decision","maintenance_id":"M"}` | 经 `POST /remote/v1/emergency/decision` 拉取 Hub 审批结果，核对范围、结果摘要、`current_hub_incarnation` 与新版本号 |
| `{"command":"handback","maintenance_id":"M","confirm_digest":"决定摘要"}` | 传入 `decision_digest`，重新观测本机现场无冲突后，在同一事务内更新环境修订、受信任控制身份并解锁，随后经 `POST /remote/v1/emergency/receipts` 上报解锁记录 |

## 3. Hub 核对与审批交还

目标机上报 `EmergencyReport` 后，Hub 写入 `maintenance.reported` 并暂停向该安装签发普通部署许可，且阻止通过更换执行器绕过维护锁定：

1. **查看维护记录**：有 `resource.read` 权限的用户通过 `GET /api/projects/{project_id}/emergency-maintenance`（最多 128 条）与 `GET .../{maintenance_id}` 查看恢复报告、交还决定与解锁状态。
2. **核对并审批**：具备 `project.manage` 权限的用户核对本机管理员身份、原操作与恢复操作、资源范围以及恢复前后各服务的镜像、配置和数据库修订。确认无误后携带 `Idempotency-Key` 调用 `POST /api/projects/{project_id}/emergency-maintenance/{maintenance_id}/approvals`（协议 `maintenance-approve-r1`，传入 `recovery_result_digest`、`resource_scope` 及详情中的 `recheck_id` 若存在）。
3. **登记新版本与完成交还**：Hub 核查已启动步骤终态、未启动许可作废记录与恢复后服务来源（切回旧制品时核对原部署成功、配置与数据库迁移链一致），通过后写入 `maintenance.approved` 并登记新执行器版本，旧部署计划自动失效。待目标机完成 `handback` 上报解锁记录后，Hub 写入 `maintenance.unlocked` 并推进环境修订，收到新执行器现场观测后即可重新编排部署计划。

| 维护状态 | 含义与后续处理 |
| --- | --- |
| `needs_reconciliation` | 恢复失败、结果不明或存在未登记资源；保持维护锁，核查原操作与目标机现场 |
| `awaiting_hub` | 已收到成功报告，等待项目管理员审批交还 |
| `awaiting_local` | Hub 已批准，等待本机管理员执行 `decision` 与 `handback` |
| `handed_back` | 双方已确认交还，查看新环境修订与执行器版本后重编部署计划 |

## 4. 撤销、中断与异常处置

- **撤销本机授权**：运行账号执行 `python -B -m services.remote-agent.emergency --revoke "$CONFIG"`，账本记录撤销时间，同一份授权重装仍被拒绝。授权到期、撤销或机器重启均不自动解除维护锁；需继续处理时由所有者签发同一 `profile_id` 更高修订的新授权。
- **尚未解锁但 Hub 通道身份变更（`unlocked=false`）**：若查询 `decision` 报 `emergency_handback_mismatch`，本机管理员用原 `maintenance_id` 重新执行 `report`。目标机校验现场未漂移后补报原报告，Hub 记录 `maintenance.rechecked` 并生成新 `recheck_id`。项目管理员携带新 `Idempotency-Key` 与最新 `recheck_id` 重新审批，本机管理员拉取新决定并以新 `decision_digest` 执行 `handback`。
- **本机已解锁但 Hub 未收到（`unlocked=true`）**：再次执行 `report` 会重传账本中的原解锁记录。若 Hub 通道身份已变更导致首次解锁消息被拒绝，Hub 保持暂停普通部署，保留原解锁记录与双方审批材料人工核对。
- **数据库从旧备份还原**：若 Hub 还原到交还审批之前，先按[备份与恢复](backup.md)核对停写记录与目标机报告，严禁在目标机重复执行恢复动作或重建空账本。

## 5. 自动验证入口

生产模式本机应急（非 `/tmp` 目录、任意安装 ID、`cross_reboot` 授权、60 秒时钟漂移、无库任意服务恢复以及启用/禁用负向校验）已纳入通用运维端到端测试，在 WSL 仓库根目录运行：

```bash
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_monitoring
```
