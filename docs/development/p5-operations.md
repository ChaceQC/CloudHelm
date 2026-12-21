# 持续检查便签、处理故障和接收通知

## 从部署找到当前环境

在 Windows Desktop 的「部署批准」里打开一条部署，点击「查看当前环境」。也可以在「交付对象」里选择环境。两处都需要当前项目的 `resource.read` 权限。

打开详情、更新项目快照或点击「刷新环境状态」时，Desktop 向 Hub 查询一次。页面保留这次查询的结果，不会每秒更新。判断故障时按以下顺序看。

1. 看最后上报时间。Hub 只读当前登记的执行器，按节点的 UTC 采样时间判断是否在最近 60 秒内。已过期时仍可查看当时的记录。
2. 看容器、数据库修订和各服务的 Release、配置与镜像。节点近期有上报，但状态还没核清时，容器显示「待核对」。
3. 分别看机内和机外 HTTP。没有可用样本时显示「暂无数据」。最近两次间隔内有结果时，还要看结果是否通过。机内 200、机外 503 时优先排查机外入口。节点失联时单看机外结果，不能仅凭失联判断用户打不开便签。
4. 看「最近一次版本核对」。部署进行中、已知部分部署和计划外变化分别显示。核对环境修订、数据库、逐服务镜像和配置时，复用的 PostgreSQL 容器可以保留原来的发布标签。界面只展示差异，不能在这里接受变更或恢复服务。

## 登记并试跑策略

使用同版组件和新装的 Hub。先在隔离环境准备一条长期保留的测试便签，记下它的 ID。机内检查由 Remote Agent 访问确认归属的 `127.0.0.1:58080`。机外检查由 Hub Worker 执行，机外试跑由 Hub API 执行。当前接入一条便签只读代理，两进程均需能访问各自回环地址的 `58092` 端口。

在 Hub API、Worker 和 Hub 侧的 Remote 通道进程中将 `CLOUDHELM_NOTES_PROBE_BINDING_ID` 设为该环境的 `binding_id`。用 `scripts/cloudhelm.sh` 启动时可在实例环境文件中登记，改动后重启对应进程。只为这一个环境提供机外入口。转发端保持在线，确认只开放本轮演练路径。其他环境可单独使用机内检查。

在环境详情分别展开机内和机外的「配置探测策略」。项目负责人可保存或试跑。每个来源保留一份当前策略，保存新版本后重新累计成功和失败样本。

| 选项 | 行为 |
| --- | --- |
| 检查内容 | 都要求 HTTP 200。选择 `/health` 检查 `{"status":"ok"}`，选择 `/ready` 检查 `{"status":"ready"}`，选择 `/api/notes/{id}` 核对返回的整数 ID |
| 请求限制 | 仅 GET，不跟随重定向，不使用环境代理。超时 1～5 秒，正文最多 64 KiB。只保存状态、耗时、断言结果和时间 |
| 试跑 | 机外执行一次。机内在下次轮询领取，120 秒内未返回就过期。刷新查看结果，试跑不参与故障判断 |
| 正式采样 | 间隔 1～60 整分钟。机内从上次收到结果起等待，机外按分钟调度。中断期间不补样本。旧执行器、旧策略和迟到的旧序号不能覆盖当前结果 |
| 故障与恢复 | 连续失败 1～10 次告警，恢复观察 1～60 整分钟且至少一个采样间隔。演练选每分钟一次、连续失败两次、观察两分钟 |

## 配置通知并处理故障

先按下文启动 HTTPS 演练接收端。为 API、Worker 设置 `CLOUDHELM_WEBHOOK_CA_FILE`，值为接收端公开 CA 证书的绝对路径。该演练渠道为 `https://127.0.0.1:58093/notifications`，没有接入生产联系人。项目负责人在环境页填写不同的主备接收人 ID、发送与确认时限、重试间隔、冷却时间，按需填写 UTC 静默截止时间。保存后对新通知生效。

1. 从「业务事件」打开「项目故障」，或点击故障事件进入详情。右侧分别显示影响、处理人、关联部署、未决操作、恢复条件、通知和最近 40 次相关探测。在线时每 30 秒刷新，也可手动刷新。
2. 负责人可在「成员权限」给部署批准人单独勾选 `resource.read` 和 `incident.respond`，后者允许认领、确认收到和关闭故障。批准部署仍需另授 `deployment.approve`。只读成员不能改策略或代为确认。
3. 每次故障变化都记录项目事件。启用探测后，连续失败按环境、来源、路径和原因分组，计划外漂移单独告警。静默期间仍记录故障，冷却时间内同组新故障不重复发首条通知。未登记通知策略时可直接查故障。
4. 后台每分钟处理到期通知，每轮最多处理 16 次。接收端已收到时显示「已送达」，需要值班人员另点「确认收到」。发送超时或送达后仍无人确认时通知备用接收人。发送结果未知时先按原编号查收，只有接收端明确回复未收到才重发。恢复隔离期间不外发。
5. 确认通知后继续排查。所有已启用的探测都要持续成功，通道上报新鲜，服务在运行，版本核对通过，才会显示「已恢复」。漏采或改策略会重算窗口，观察中复发退回排查。满足条件后点击「关闭故障」，关闭后复发会关联上一条。

接口都在 `/api/projects/{project_id}` 下。查询用 GET，写入用 POST 并带 `Idempotency-Key`。

| 路径 | 用途 |
| --- | --- |
| `/environments/{binding_id}/probes`、`/environments/{binding_id}/probes/trials` | 查当前策略、样本和版本差异，保存策略，或向 `trials` 提交一次试跑 |
| `/environments/{binding_id}/notification-policy` | 查当前通知渠道与策略、保存新版本 |
| `/incidents`、`/incidents/{incident_id}` | 查项目故障和详情 |
| `/incidents/{incident_id}/actions` | 提交 `claim`、`acknowledge` 或 `close`，确认时带 `notification_id` |

## 独立监测 Hub

在独立于 Hub API、Worker 和数据库的进程上运行以下命令。监测端通过自己的回环端口或 SSH 转发访问 Hub，并直接联系本机 HTTPS 接收端。重启沿用原目录，以便查询已发通知。

```bash
CLOUDHELM_WEBHOOK_CA_FILE="$HOME/p5-webhook-drill/hub-ca.pem" \
  .venv/bin/python -B -X utf8 -m scripts.p5_hub_monitor \
  --directory "$HOME/p5-hub-monitor" --api-port 19080 --interval 10
```

启动后确认接收端可达，再在 Hub API 设置 `CLOUDHELM_HUB_MONITOR_CONFIGURED=1`。未登记时「连接与会话」显示「控制面故障通知未覆盖」。登记后仍需在监测端核对是否在线。`/health/live` 只检查 API 存活，数据库和 Worker 状况见登录后的 `/api/health/stack`。同机运行无法覆盖宿主机停机。

## 复跑独立节点演练

只在可销毁的测试项目上执行。沿用 [P4 两端工具与权限](../acceptance/p4/node-release.md#演练环境与复核入口)，先设置 `P4_SFTP_TARGET`、`P4_SFTP_IDENTITY_FILE` 和 `P4_NODE_TOOLS`。核对 SSH 主机公钥，按目标机路由和 Docker 网络选择空闲的 `P4_NODE_SUBNET`。只向 SSH 提供私钥路径。

在 WSL Ubuntu 24.04 的仓库根目录，以 root 运行以下命令。目标机的工具预检要求可用空间超过 18 GiB。脚本通过 Git 文件列表打包源码，新增的脚本也要在索引中。

```bash
.venv/bin/python -X utf8 -B -m scripts.p4_node_tools
P5_OPERATIONS=1 P5_EXTERNAL=1 P5_INCIDENTS=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host
```

使用 Windows OpenSSH 时设置 `P4_SFTP_CLIENT=windows`，私钥路径用 Windows 格式，机外请求用 Windows 的 `curl.exe`。使用 Linux OpenSSH 时用同机的 `curl`。两端都只监听回环地址。

联合演练需要空闲的 `58093`，会自行启动临时 HTTPS 接收端。Windows OpenSSH 配合 WSL NAT 时，脚本会在 WSL 回环口把本轮三个 GET 路径转交 Windows 端。先试跑并保存两份策略，再关闭测试客户端、注入 503，等待通知和升级。重新登录后确认收到，恢复入口，在观察中再次中断一次，等完整窗口后关闭故障。只复跑 P5-01 时去掉 `P5_INCIDENTS=1`。

| 通道 | 端口和用途 |
| --- | --- |
| Runner、Remote Agent | 目标机的 `58088` 和 `58089` 分别转到临时 Hub 的两个 HTTPS 入口 |
| 机内 | 目标机 `127.0.0.1:58080` 对应便签前端，脚本打印监听进程，便于确认由 Docker 还是 Remote Agent 转发 |
| 机外 | SSH 客户端的 `127.0.0.1:58092` 转到目标机只读代理 `127.0.0.1:58091`，上游为原机内入口 |

脚本在独立节点构建、验收和发布三版便签，在新环境只部署第三版。它会代为审查和批准演练项目的操作。机内 `p5-seed` 写入两条合成数据和一条专用便签，`p5-check --note-id <编号>` 只读。保存输出中的项目、环境、操作、Release、逐服务镜像、配置、数据库修订与便签 ID，便于对照。

代理仅允许 GET 首页、`/health`、`/ready` 和本次指定的单条便签，不转发请求头，不跟随跳转。上游套接字超时为 3 秒，单次响应最多 64 KiB。测试目录里存在 `p5-fail-note` 时，代理只对这条便签返回 503。脚本在两次 503 之间从机内读同一条便签，并等待新上报。

撤掉故障后先核实机外读取，再只断开管理通道。等最后一次上报过期后复查原部署和机外结果，重连并等待新上报。结束时回收本轮节点、容器、专用盘和临时库。没有机外入口时省略 `P5_EXTERNAL=1`，脚本会注明「机外入口未配置」并继续机内检查。

## 独立试用 HTTPS 通知接收端

在 WSL 用普通用户启动[演练接收端](../../scripts/p5_webhook_receiver.py)。选择新建的私有目录，重启时沿用同一目录即可查回记录。不要使用生产证书或真实联系人。

```bash
.venv/bin/python -B -X utf8 -m scripts.p5_webhook_receiver --directory "$HOME/p5-webhook-drill"
```

默认地址为 `https://127.0.0.1:58093`。客户端只信任本轮目录下的 `hub-ca.pem`。用下面的合成消息验证去重，再用 GET 按通知 ID 查收。

```bash
curl --cacert "$HOME/p5-webhook-drill/hub-ca.pem" --json '{
  "schema_revision": "p5-drill-notification-r1",
  "notification_id": "notify-01", "project_id": "drill-project",
  "environment_id": "drill-env", "incident_id": "incident-01",
  "recipient_id": "primary", "severity": "critical", "change": "opened"
}' https://127.0.0.1:58093/notifications
curl --cacert "$HOME/p5-webhook-drill/hub-ca.pem" https://127.0.0.1:58093/notifications/notify-01
```

首次接收返回 201，重复提交相同消息返回 200，保留首次接收时间并累加 `request_count`。同 ID 改内容返回 409，查不到返回 404。SQLite 只保存通知 ID、摘要、首次接收时间和匹配的请求次数。备用接收人使用另一条通知 ID。这里的 `received` 只表示接收端收到消息。
