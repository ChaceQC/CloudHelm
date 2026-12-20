# Hub 核对应急恢复和交还控制权

生产通道默认关闭。本机管理员在目标机执行[隔离演练](p4-emergency-local.md)，Hub 负责接收恢复报告、核对现场、记录审批和确认交还。Hub 和 Desktop 都不能发起本机恢复。

## 运行隔离检查

在 WSL Ubuntu 24.04 的仓库根目录运行以下命令。需要已安装的仓库依赖、可用的本地 Docker 和空闲的回环端口 `55647`。

```bash
uv run --no-sync python -m scripts.p4_emergency_hub_check
```

脚本用 [database_fixture](../../scripts/p1/database_fixture.py) 新建一次性 PostgreSQL，结束时移除本次实例。它在内存里生成临时凭据，使用真实的 API 和 Worker 数据库角色，通过 FastAPI 测试客户端调用管理接口和远端接口。原部署、各步结果、目标机混合版本和本机管理员确认由[演练数据](../../scripts/p4_emergency_fixture.py)及检查脚本构造。业务容器、目标机签名和网络传输需另行验证。

检查会尝试在维护期间申请普通许可、用错误范围审批、改动已用请求的内容、用错误环境修订交还，以及在交还后改变服务版本。成功时输出执行器版本从 1 变为 2、环境修订从 2 变为 3，并按顺序列出三个事件。相同报告、审批和解锁消息重复提交不会多记一次。

要实际重启后端、切回兼容前端并验证两次交还，按[本机容器演练](../acceptance/p4/emergency.md)单独运行。演练期间不要并行启动其他专用 Docker 或构建盘检查。

## 连接独立演练环境

演练应用须使用独立数据库和专用的 Worker 连接池，安装 ID 以 `p4-drill-` 开头。构造远端通道时传入 `create_app(RemoteApplication(worker_engine, emergency_drill=True))`，这两个函数分别来自 `modules.delivery.remote_http` 和 `modules.delivery.remote_application`。需要与目标机联调时，仅在回环地址上提供该 ASGI 应用，保持同一进程，管理 API 连接同一演练数据库。常规启动命令不启用此选项。

1. 本机管理员执行 `report`。目标机先补报原部署的步骤结果，再向 `POST /remote/v1/emergency/reports` 提交恢复报告。Hub 按通道凭据核对项目、目标机和安装，再检查原部署、执行器和版本。记录 `maintenance.reported` 后，同一安装暂停签发普通许可，也不能通过更换执行器解除维护。
2. 有 `resource.read` 权限的用户通过 `GET /api/projects/{project_id}/emergency-maintenance` 查看最近 128 条维护记录。再用 `GET /api/projects/{project_id}/emergency-maintenance/{maintenance_id}` 查看指定报告、交还决定和解锁记录。
3. 项目管理员核对 `report.gate` 中的本机管理员、原操作、恢复操作和资源范围，对照 `report.plan.before` 与 `report.state` 确认各服务的版本、配置和数据库修订。确认后以有 `project.manage` 权限的用户会话调用 `POST /api/projects/{project_id}/emergency-maintenance/{maintenance_id}/approvals`。请求头带新的 `Idempotency-Key`，JSON 的 `recovery_result_digest` 使用查询结果中的同名字段，`resource_scope` 按原顺序传入 `report.gate.resource_scope`，即绑定 ID 和安装 ID。
4. Hub 检查已启动步骤的终态、未启动许可的作废记录、其他绑定的占用，以及恢复后的服务来源。切回旧制品还要核对来源部署已成功、配置未变且数据库迁移链一致。通过后写入 `maintenance.approved` 并登记新执行器版本，旧计划失效。此时普通部署仍暂停。
5. 本机管理员执行 `decision` 和 `handback`。目标机经 `POST /remote/v1/emergency/decision` 查询批准内容，重新检查现场并在本机解锁后，通过 `POST /remote/v1/emergency/receipts` 提交解锁记录。Hub 比对双方确认的范围、结果摘要、控制身份和修订，登记新的环境修订并写入 `maintenance.unlocked`。收到新版本执行器的现场观测后再重编计划。

三种远端消息都沿用目标机通道认证。原部署的步骤结果保持原样，环境修订用新的恢复操作 ID 关联原部署计划。混合版本保留每个服务的来源，继续按原配置计算资源预留。重编时若观测与已交还的状态不一致，Hub 返回 `replan_required`。

## 查看进度和处理异常

| 状态 | 后续操作 |
|---|---|
| `needs_reconciliation` | 恢复失败、结果不明或有未登记资源。保留维护锁，核对原操作和目标机现场。 |
| `awaiting_hub` | 已收到成功报告，等待管理员核对。若原步骤、来源、许可或其他资源还有冲突，审批会拒绝。 |
| `awaiting_local` | Hub 已登记决定，等待本机确认。若目标机已解锁但响应丢失，再执行一次本机 `report` 补交原记录。 |
| `handed_back` | 双方已确认。查看新的环境修订和执行器版本，再检查现场。 |

审批响应丢失时用原请求和原 `Idempotency-Key` 重试。修正已被拒绝的请求要换新键。通道进程在交还前重启会改变 Hub 身份，查询旧决定将返回 `emergency_handback_mismatch`。隔离演练暂不提供跨身份自动续办，请保留双方记录并人工核对，不能靠重启或改写记录解除维护。
