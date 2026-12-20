# 部署中断后如何恢复

在 Desktop「部署批准」打开原计划，点击「刷新计划与节点状态」。先看**数据库迁移是否已经开始**。归档下载中断或参数检查后已停止的部署，可以按第 2 节核对清理条件。迁移一旦开始，就要先查清原操作，不能用归档清理解除环境占用。

## 1. 核对原操作

有 `resource.read` 权限的用户可以点击计划顶部的操作 ID 查询这次部署。记录目标环境、操作 ID、计划摘要、最后执行的步骤和错误码。再看「节点上报的环境状态」，对照节点与 Hub 的环境修订、数据库目标与实际修订，以及各服务的运行状态、Release、镜像和配置。

旧计划的步骤记录属于原操作，服务表显示的是节点最近一次上报。若计划对应 r2、服务表来自 r3，先查清 r3 来自哪次部署或维护。距上次上报已满 60 秒或节点状态尚未核对时，去「远端节点」检查心跳和回连，等新上报后再刷新。

| 看到的情况 | 下一步 |
|---|---|
| 归档下载中断，步骤为 `unknown` | 先恢复连接，核对原下载结果。决定放弃本次部署时按第 2 节处理。 |
| 迁移提交后断线，显示待核对 `needs_reconciliation` | 等原迁移安全结束。节点按原操作 ID 和步骤输入摘要查数据库操作记录、实际修订及三项后置检查。结果不明时保留现场，不重发迁移、不降级。 |
| 迁移为已知失败 `failed_known` | 保留原账本，请维护人员核对事务结果、数据库版本和失败原因。当前服务恢复计划要求原迁移成功，不能用它修复失败的迁移。 |
| 后端已更新，前端缺失或仍为旧版 | 按服务核对实际版本。显示「服务更新未完成」`partially_applied` 时按第 3 节申请停止。若仍为 `unknown`，先核实原更新进程是否结束。 |
| 迁移已成功，后续步骤因撤权、审批过期或健康检查失败而中断 | 原节点仍能补报已执行的结果。查看取消进度，尚未停止时按第 3 节处理。 |

节点正常轮询会查询结果不明的步骤。进程重启后需要补查时，由维护人员在原安装使用原配置和账本，把 `ORIGINAL_OPERATION_ID` 换成原操作 ID。命令会写入本地核对记录并向 Hub 补报，不会启动下一步。

```bash
uv run --locked --offline --no-sync python -B -m services.remote-agent \
  --config /etc/cloudhelm/remote.json --reconcile-operation ORIGINAL_OPERATION_ID
```

`original_facts_reported_no_new_step` 表示遇到了尚未开始的步骤，命令已结束。回到原计划看各步结果。迁移成功需要实际修订与目标相同，且 `schema_integrity`、`data_integrity` 和 `application_probe` 均通过。若仍显示待核对，按[远端响应说明](p1-remote-agent.md#11-根据远端响应处置)排查，保留原操作占用的资源。

**节点重启后卡在等待停止确认**时，使用原安装、原凭据和原账本再次运行上面的命令。命令会查询这一次部署的停止请求。还没有申请取消时，请审批人先按第 3 节申请。出现 `stopped` 后，核对 Hub 中的停止记录。已提交归档清理的先按第 2 节确认，其余按[重新登记步骤](p1-remote-agent.md#2-维护ssh-自动引导与重启后重新登记)核对目标机并登记新进程。登记结束后等待新上报，再刷新原计划。

若补建服务时又中断，使用**最近这次恢复操作的 ID** 核对。已经成功补建的服务可以保留。服务都符合目标时，新计划会显示「无需重建服务」，仍须审批并完成健康检查。

## 2. 迁移前中断，确认归档清理

仅在确认放弃这次部署后，请节点维护人员按[首装或升级清理步骤](p1-remote-agent.md#21-核对迁移前中断的首装和升级)操作。清理命令会永久作废原操作。如果已进入参数检查，须先确认原操作已停止，且迁移尚未开始。

- **首装**时核实专用 Docker 已停止，原环境中没有业务容器、卷或执行进程。
- **升级**时保持专用 Docker 和原服务运行，核对服务镜像、配置、数据库卷和修订与升级前一致。

若节点返回 `closeout_delivery_pending`，恢复连接后用同一命令补交记录。计划变为 `closeout_pending` 后，有 `deployment.approve` 权限的用户核对原操作、节点记录摘要、保留内容和磁盘额度，勾选确认并点「确认清理并解除占用」。

刷新后应看到 `closed_retained`。原操作已解除环境占用，保留的磁盘仍计入配额，原步骤可能仍是 `unknown`。本次部署未成功，继续安装或升级需要新建普通部署计划并重新审批。可对照[首装和升级中断演练](../acceptance/p4/archive.md)。

## 3. 停止原操作，恢复应用服务

1. 有 `deployment.approve` 权限的用户点击**「申请取消部署」**，核对环境和操作 ID 后点「提交取消申请」。HTTP 202 只表示申请已受理。已有 `cancel_requested` 记录时，直接等待节点确认。
2. 刷新原计划，直到 **`cancellation_status=stopped`**。若一直显示「等待停止确认」，检查节点连接、原步骤进程和未用许可。节点需要补报已开始步骤的结果并关闭未用许可。停止不会撤销已经完成的变更，部分更新的环境仍由原操作占用。
3. 有 `project.manage` 权限的用户选择恢复目标和执行期限，核对原配置、数据库修订和服务状态，勾选后点**「生成恢复计划」**。默认继续部署目标版本。切回部署前的 Release 要求 PostgreSQL 镜像和完整迁移链一致、实际修订匹配，并能沿用原计划配置。
4. 有 `deployment.approve` 权限的用户核对新计划摘要、需重建的服务和中断影响，点击「执行部署预检」。若预检失败，按提示处理后点「重新预检」。通过后检查批准有效期和当前会话到期时间，勾选确认并点**「批准恢复并入队」**。
5. 按**新操作 ID** 查看结果。Hub 发放首个恢复许可时将环境交给恢复操作，节点修复列出的应用并保留数据库修订。健康检查单独申请许可，要求至少采样两次，持续不少于 30 秒。待两步均成功、节点与 Hub 的环境修订一致后，确认服务版本、配置和数据库修订符合计划，环境不再有执行中的操作。

尚未取得首个许可的部署可以直接停止。若显示「节点未启动本次部署」，原环境没有因此改变。普通部署可从当前环境重新编制计划，恢复操作则要回到被中断的原部署选择恢复目标。若已启动的普通部署在迁移前停止，回到第 2 节核对归档清理条件。

例如，数据库已升到 `0003_notes_title`，新版后端正常、前端缺失。选择继续部署目标版本后，新计划应只列出重建前端。若重建范围超出预期，先核对服务的镜像、配置和来源。恢复不会重新下载或构建镜像，维护人员需确认所选镜像仍在目标机上。

在已配置 SSH 隧道的 Windows Desktop 中，审批人可以从当前成功计划点击「打开已部署应用」，检查原便签能否读回。新增、编辑和删除会直接修改目标机数据，只在获准的测试环境试写。要追查原失败步骤，可点击恢复计划里的原操作 ID。

**当前没有可用的恢复版本**时，确认原操作已停止、仍占用该环境，节点上报与停止记录一致，没有未登记资源，原迁移已成功且有兼容的版本。现场或权限发生变化时，刷新并核对后重新生成计划。不要直接清空 `active_operation_id`。

## 4. 其他中断如何处理

| 情况 | 操作 |
|---|---|
| Runner 仍占用资源 | 在任务「概览与控制」展开「Runner 资源占用」，点击「刷新占用」。这里显示 Hub 的上次记录，无法判断 Runner 是否在线。按预留 ID、执行器和资源池[核对原账本与进程](p4-runner.md#重启和恢复)。进程停止后仍可能占用工作盘，失联期间不要新建空账本接管。 |
| Hub 失联或目标机处于维护锁定 | 生产本机应急入口仍关闭。仅在[隔离演练](p4-emergency-local.md)中，由预先授权的管理员在目标机操作。重连后在「远端节点」核对报告，有 `project.manage` 权限的用户点击「在 Hub 确认交还」。等待本机管理员确认并上报解锁记录，刷新到 `handed_back` 后按[交还流程](p4-emergency-hub.md)核对新修订和上报。 |
| 丢失业务数据或执行器账本 | 在连接页[离线查看备份与恢复演练](p4-backup.md#5-在-desktop-离线查看恢复点和演练结果)。维护人员按[备份范围](p4-backup.md)选择恢复点，核对可信摘要后隔离还原。单项目还原不会回退 Hub。账本还原件仅供核对，不能直接覆盖运行目录。 |
| 从旧备份还原 Hub | 保持 API、Worker 和执行器通道停机，先[比对最新任务和目标机](p4-backup.md#6-启动前比对任务和目标机)，核查备份后已完成的工作。阻塞项全部处理后再[逐项授权工作流](../../services/hub-worker/README.md#还原旧备份)。切换开发版本另按[停写检查](../../services/hub-worker/README.md#切换开发版本)执行。 |
| 同版重启后任务仍在等待 | 在原任务核对[会话等待、回复与预算](p2-runtime.md)，按原操作查构建结果。保留[用户接管的工作区](p2-handoffs.md)和已组合的候选。Git 已合入而 Hub 仍显示 `applying` 时，在[合并队列](p2-merge-queue.md)按原尝试核对。 |

## 5. 通过 API 核对或重试

下列路径都以 `/api/projects/{project_id}` 开头，其他字段见[交付接口](p1-delivery.md)。取消、生成恢复计划、审批和确认清理是不同的写请求，各用新的 `Idempotency-Key`。只有同一请求的结果不明时，才使用原身份、原请求内容和原键重试。Desktop 用户可先查[未确认命令](p1-desktop.md#未确认命令)。

| 请求 | 需核对的内容 |
|---|---|
| `GET /deployment-operations/{operation_id}` | 分开查看部署结果 `status`、停止进度 `cancellation_status`、各步结果 `step_progress` 和可选版本 `recovery_release_ids`。 |
| `POST /deployment-operations/{operation_id}/cancel` | 使用原计划的 `plan.digest` 和当前 `control_revision`，分别填入 `plan_digest` 和 `expected_control_revision`。若版本冲突，重新查询原操作。 |
| `POST /deployment-plans/{plan_id}/closeout` | 只用于第 2 节的清理确认。用原计划的 `plan.digest` 和 `closeout_receipt_digest` 分别填入 `plan_digest` 和 `receipt_digest`。 |
| `POST /environments/{binding_id}/deployment-plans` | `recovery_of` 填停止的操作 ID。选取可用的 `release_id`，沿用原 `config_revision_id`。把当前 `environment_revision` 和 `observed_state_digest` 分别填入 `expected_environment_revision` 和 `expected_state_digest`，另填 `start_before`。 |
| `GET /deployment-plans/{plan_id}/readiness` 和 `POST /deployment-plans/{plan_id}/approvals` | 用新计划 ID 做批准前预检。通过后提交新计划的 `plan_digest` 和 `expires_at`，再按新操作 ID 查询。 |
| `GET /environments/{binding_id}` | 查看 `active_operation_id` 和最近一次上报，确认当前由哪个操作占用环境。 |

## 6. 对照演练记录

- [便签发布与本机联调](../acceptance/p4/release.md)使用受托审查和审批，实际构建并发布了 `0003`，在本机运行容器和数据库。首装 `0002` 使用演练发布记录，迁移响应由脚本丢弃。独立目标机交付和独立人工验收仍待验证。
- [Windows 原生窗口检查](../acceptance/p4/desktop.md)实际操作了 Tauri 窗口，Hub 响应和节点结果由样例提供。[停止许可演练](../acceptance/p4/permits.md)使用实际 Hub 接口和账本，模拟了容器结果。[本机应急演练](../acceptance/p4/emergency.md)实际重启服务、切回兼容前端并交还控制权，两方管理员由脚本模拟。
- 其他中断的操作记录见[共享宿主接管](../acceptance/p4/runner.md)、[旧备份比对](../acceptance/p4/restore-compare.md)、[同版工作流恢复和版本检查](../acceptance/p4/switch.md)、[会话续接](../acceptance/p4/sessions.md)、[并行构建等待](../acceptance/p4/parallel-resume.md)及[合入后核对](../acceptance/p4/git-recovery.md)。
