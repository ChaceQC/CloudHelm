# P4-04、P4-05 部署恢复与停止许可演练

2026-12-19 在 WSL Ubuntu-24.04 上完成。Hub 和 Remote Agent 在同一个进程内通过 HTTP 交换消息，分别使用临时 PostgreSQL 和 SQLite 账本。服务部分更新后，原操作停止，环境仍由它占用。重新审批后，Hub 在发放第一个恢复许可时把环境交给恢复操作，等健康检查通过才解除占用。

## 复现方法

在仓库根目录运行[演练脚本](../../../scripts/p4_permits.py)。本次使用 `dev` 的 `1f413e0` 工作区和同批尚未提交的 P4 改动，Python 3.12.13、Docker Engine 29.1.3、PostgreSQL 16.13。需有可用的本机 Docker 和空闲的 `127.0.0.1:55448`。

```bash
PYTHONUTF8=1 uv run --locked --offline --no-sync python -B -u -m scripts.p4_permits
```

[数据库夹具](../../../scripts/p1/database_fixture.py)为本次运行创建独立的 Compose 项目、数据卷和私有目录。脚本在 `2026-12-19T05:24:06.398737Z` 完成，退出码为 `0`，临时 PostgreSQL、卷和 SQLite 账本已清理。

## 实际结果

| 环境修订 | 本次运行的操作 ID | 结果 |
|---|---|---|
| 1 | `deployment-cac2f56326c387adb75f3415cc98848cd73fabca1f9dfd43ad490b7310a1ae4d` | 服务更新部分失败，停止后保留环境占用 |
| 2 | `deployment-0be589e809cfa81d7df2e1d8cd67a44540f1dcd7182306132cdb6b475eaaf6fe` | 重新审批，只补建前端，健康检查通过后解除占用 |
| 3 | `deployment-f6d30540240b778433476b045d7eaf6d24eef787fa88bfc978a7af0276a82226` | 新一轮部署在参数检查期间撤销审批会话，迁移未启动，确认清理后解除占用 |

### 部分更新和恢复

1. 从空环境发起部署。模拟数据库迁移到 `0002_add_updated_at_index`、后端更新成功、前端创建失败。Hub 发放了四个许可，部署显示 `partially_applied`，服务更新为 `failed_known`，健康检查未开始。
2. 用旧控制版本申请取消，Hub 返回 `deployment_control_revision_conflict`。用正确版本提交两次相同请求，得到同一条 `cancel_requested` 记录。此时原操作不能再取许可，提前创建恢复计划返回 `deployment_recovery_unconfirmed`。
3. Remote 按原操作核对四个步骤结果。Hub 拒绝缺少结果摘要的停止记录，接受完整记录及其重复上报，拒绝修改后重发。停止后 Remote 拒绝按归档中断清理，Hub 继续保留原操作的环境占用。
4. 通过 `CreateDeploymentPlanRequest.recovery_of` 指定原操作。新计划只含 `approved_compensation` 和 `health_verify`，需更换的服务只有 `frontend`。审批前 Remote 取不到该计划，使用旧计划摘要审批被拒。
5. 审批后，Remote 分别为 `service_update` 和 `health_verify` 申请许可。错误的计划摘要、错误的现场摘要和提前申请健康检查均被拒。重复请求第一个许可返回同一份许可，环境只增加一个修订。两次部署合计六条许可与 SQLite 的六个步骤逐一对应。
6. 只报一次健康采样时，Hub 返回 `remote_health_window_incomplete`，环境仍由恢复操作占用。补全模拟的两次采样和 30 秒观察窗口后，恢复操作完成。原操作的失败记录仍可查询，重复上报原停止记录没有改变环境状态，Hub 和 SQLite 均拒绝原操作重新启动。

### 撤销审批会话和清理

再次部署同一 Release。Remote 上报 `runtime_input_check` 已开始后，脚本撤销本次审批使用的设备会话。Remote 仍可上报参数检查成功，申请迁移许可时收到 `deployment_approval_credential_not_current`。下一轮轮询触发停止核对，SQLite 中没有迁移步骤。

Remote 通过原账本生成 `upgrade_before_runtime` 清理记录，`stopped_before_migration=true`，已开始的步骤为归档准备和参数检查。Hub 两次收到相同记录，状态为 `closeout_pending`，此时环境仍由该操作占用。脚本用项目所有者的新会话调用确认清理接口后，状态变为 `closed_retained`，`active_operation_id` 为空，原 Release 和配置保留。原操作再次索取许可时收到 `deployment_operation_closed`。

## 验证范围

本次使用 Hub 的 API 和 Worker 数据库角色，实际执行计划生成、权限与会话检查、审批、取消、逐步许可、结果上报、停止和清理确认。Remote 使用 `Agent.run_once`、真实时钟、SQLite 账本及 `Channel` 客户端，通过 FastAPI `TestClient` 调用 Hub 的 `/remote/v1` 接口。

[演练夹具](../../../scripts/p4_permits_fixture.py)提供发布和验收资料、模拟容器结果及资源检查。审批人和清理确认人由脚本使用临时会话模拟，DBOS 入队改为记录操作 ID，物理清理证据由夹具提供。本次未执行真实业务容器迁移、连续健康采样、跨机 HTTPS、DBOS 调度或 Desktop 人工验收。实际容器运行结果见[便签项目本机升级与恢复演练](local-delivery.md)。

## 12 月 20 日补测断线和许可时限

在 `dev / ac46e59` 的工作区加入本批许可改动后，WSL Ubuntu-24.04 首次运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_permits`，前两次部署通过。第三次创建计划时返回 `target_observation_stale`，退出码为 1。临时库已清理。本次没有记录到两端的时钟差，无法确定原因。

使用本机离线环境在新临时库运行以下命令，原来的部分更新、恢复审批、撤权和清理检查均通过。脚本在 `2026-12-20T05:05:26.513706Z` 结束，退出码为 0。没有延长观测或许可的有效期。计时故障通过替换节点进程内的读数触发，没有调整系统时间。

```bash
/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -B -X utf8 -u -m scripts.p4_permits
```

| 中断位置 | 核对结果 |
|---|---|
| Hub 已签发归档许可，响应丢失 | 本地尚无接受记录。去掉进程内的请求记录后，Hub 拒绝签发新许可。恢复请求记录后，节点拒绝迟到的旧许可，核实旧编号后取得新许可，归档步骤只启动一次。停止记录包含旧许可编号。 |
| 发许可请求前断线 | Hub 没有签发记录，本地没有启动记录。 |
| 接受许可后，启动前的时间读数分别前进 5 秒、30 秒或倒退 1 微秒 | 分别拒绝为 `FIRST_ACCEPTANCE_WINDOW`、`GRANT_TIME_WINDOW`、`clock_continuity_lost`。三份许可均未启动，之后不能再次接受。 |
| 写入启动记录后，上报启动和核对结果均断线 | 本地保留 `unknown`。重连后连续两次只核对原步骤，没有再次申请许可，未执行归档或后续参数检查。 |

本轮第三次部署为 `deployment-9d500c746a22bc34a3b666a00e38cd8484eb952316928bb9709b2db704eca56d`，第四次为 `deployment-c00c58b2a90aff1d438641222d28b8d8e7ff85f17e343a46069ac23829c56226`。第三次验证同一进程内丢失许可响应，第四次验证未知结果继续阻止执行。进程退出后的停止与重新登记另见[正式发布联调](release.md)。

合并本批重登记相关修改后，在 `dev / 52ea15d` 工作区用相同的离线环境命令再次执行。四次部署全部通过检查，脚本于 `2026-12-20T05:21:26.255226Z` 结束，退出码为 0。临时库和账本已清理，端口 `55448` 可重新绑定。
