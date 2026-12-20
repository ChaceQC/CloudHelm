# 目标机本机应急演练

生产入口仍关闭。常驻 Remote Agent 不创建应急套接字，Hub、Desktop 和 Agent 不能发起本机恢复。以下操作只用于 Linux 隔离演练，沿用 [P0 身份规则](../decisions/p0/core-boundaries.md#5-本机应急身份与维护锁定) 和 [D04 交还流程](../design/04-release-deployment.md#85-本机应急恢复与交还控制权)。

## 在 WSL 检查本机流程

在 Ubuntu 24.04 的仓库根目录运行以下命令。需要 Python 3.12、仓库依赖和系统 OpenSSL 3。

```bash
.venv/bin/python -m scripts.p4_emergency_local_check
```

脚本在临时目录创建一次性 Ed25519 密钥、Unix 套接字和两份 SQLite 账本。它实际检查对端 UID、签名、时限、撤销、共用资源、同一把部署锁、重开账本、执行中断和重复交还。脚本模拟 Docker 动作和 Hub 响应，不需要连接现有服务。运行账号是脚本当前用户，错误 UID 通过换一份所有者签名的配置验证。

## 准备独立演练安装

手动演练需要已有的同版 Remote Agent 账本和部署记录、专用 Docker 守护进程及通过资源核验的隔离环境。安装 ID 必须以 `p4-drill-` 开头。状态目录为 `/tmp/<本次演练>/state`，Docker 套接字也要在这次演练目录内。Hub 地址限定为 `127.0.0.1` 或 `::1`，重连时使用专门开启演练通道的本机 Hub。不要将生产配置复制进演练目录。

1. 在 Remote Agent 私有配置中保留原有登记、状态目录、资源、Docker 和 Hub 通道设置。`registration.executor_instance` 填本次已登记且执行原操作的实例 ID。`emergency_drill` 增加 `owner_user_id`、`owner_public_key_file`、`administrator_public_key_file` 和 `approval_file`。所有者公钥在可信配对时单独登记。
2. 所有者和管理员分别保管 Ed25519 私钥。私钥文件用 PEM 格式，公钥用 DER 格式的 SubjectPublicKeyInfo。私有文件仅所属账号可读写，权限为 `0600`。管理员私钥只交给管理员客户端。演练目录需允许管理员组穿过，`control/` 目录归运行账号和管理员组所有，权限为 `0710`，套接字为 `0660`。
3. 所有者按 [EmergencyAccessProfile](../../packages/contracts/p0/emergency_contracts.py) 准备配置，保留 `enabled=false`。填入安装、执行器、管理员身份与 UID、动作、策略和凭据版本引用。`resource_scope` 包含绑定 ID 和安装 ID。有效期最多 24 小时，单次动作最长 900 秒。只允许重启或切回已验证制品，服务限于 `backend` 和 `frontend`。
4. 配对时所有者在目标机核对 UTC 时间、授权范围和最大离线窗口，再签发一次演练授权。下面各变量都是本机文件路径或公开摘要。命令只输出授权摘要，交给管理员核对。管理员后续每条命令都要用自己的密钥签署包含该摘要的随机挑战。

```bash
.venv/bin/python -m services.remote-agent.emergency --isolated-drill \
  --issue "$PROFILE" --signing-key-file "$OWNER_PRIVATE" \
  --administrator-public-key-file "$ADMIN_PUBLIC" --approval-file "$APPROVAL"
```

演练把签发时的 UTC、Linux 启动 ID 和 `CLOCK_BOOTTIME` 一起签入。每个动作开始前重新检查 UID、授权修订、撤销、有效期和计划期限。启动 ID 变化、启动时间倒退或推算时间与系统时间相差超过 1 秒时拒绝新动作。这个阈值只用于同机演练，生产环境的时间来源仍待专项验证。

## 本机管理员操作

每条命令分两步。运行账号先启动一次本机监听，管理员再用自己的账号提交一条 JSON 请求。监听处理完后退出并删除套接字，重开不清理维护记录。

```bash
.venv/bin/python -m services.remote-agent.emergency --isolated-drill --serve-once "$CONFIG"
```

```bash
.venv/bin/python -m services.remote-agent.emergency --isolated-drill \
  --socket "$DRILL_ROOT/control/admin.sock" --signing-key-file "$ADMIN_PRIVATE" \
  --approval-digest "$APPROVAL_DIGEST" --request "$REQUEST"
```

按下表设置请求。`M` 表示第一步返回的 `maintenance_id`，示例里的 ID 和摘要要换成本次演练的实际值。

| 请求 | 核对内容 |
|---|---|
| `{"command":"lock","operation_id":"原操作 ID"}` | 锁定原部署及本机共用的 Docker 和磁盘资源，关闭未启动的旧许可。原操作还持锁时只等待核对。 |
| `{"command":"status","maintenance_id":"M"}` | 查看维护范围、是否已登记恢复意图、是否已有结果和是否解锁。 |
| `{"command":"plan","maintenance_id":"M","recovery":{"action":"controlled_restart","service":"frontend"}}` | 核对原步骤、进程、数据库、配置和资源，查看计划及 `plan_digest`。切回旧制品时改用 `restore_compatible_artifact`，并在 `recovery` 中指定 `source_operation_id`。 |
| `{"command":"execute","maintenance_id":"M","confirm_digest":"计划摘要"}` | 管理员确认计划后，先记下新操作和执行意图，再执行。重新制定计划后必须重新确认。 |
| `{"command":"report","maintenance_id":"M"}` | 重连后补报原步骤结果和恢复报告。动作中断时只查询现场并报 `unknown`，维护锁保留。 |
| `{"command":"decision","maintenance_id":"M"}` | Hub 管理员核对原部署、各服务、数据库和恢复报告后审批。本机管理员检查决定中的范围、结果摘要、Hub 身份和新版本号。 |
| `{"command":"handback","maintenance_id":"M","confirm_digest":"决定摘要"}` | 传入 `decision_digest`。目标机重新观测现场，确认无冲突后在同一事务中登记新环境修订、更新受信任控制身份并解锁，再向 Hub 上报。 |

## 撤销和中断

- 运行账号收到撤销要求后，运行 `.venv/bin/python -m services.remote-agent.emergency --isolated-drill --revoke "$CONFIG"`。账本记下撤销时间，同一份授权重装仍会被拒绝。离线时目标机只知道已经送达的撤销。当前演练采用本机交付，未提供自动撤销分发。
- 授权到期、撤销或机器重启不解锁。需要继续时由所有者重新核对同一管理员和范围，签发同一配置 ID 的更高修订，管理员核对新的摘要。尚未执行时重新制定计划，已有执行意图时不能再次执行。
- `remote_binding_busy` 表示原进程仍持有部署锁。`emergency_execution_unresolved` 表示已有步骤、共享资源或恢复结果尚未核对清楚。先查原操作和现场，保留账本和资源。丢失账本时禁止初始化空账本接替。
- 交还时如果本机已解锁、Hub 未收到确认，再发 `report` 会重传原解锁记录。Hub 收到前继续暂停普通部署。交还后旧计划必须重新编制，同一 `generation` 不能接受另一个 Hub 身份发来的许可。Hub 重启换身份后需要重新核对和配对，登记更高的 `generation`。
