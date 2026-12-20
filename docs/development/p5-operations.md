# 查看环境状态和演练便签读取故障

## 从部署找到当前环境

在 Windows Desktop 的「部署批准」里打开一条部署，点击「查看当前环境」。也可以在「交付对象」里选择环境。两处都需要当前项目的 `resource.read` 权限。

打开详情、更新项目快照或点击「刷新环境状态」时，Desktop 向 Hub 查询一次。页面保留这次查询的结果，不会每秒更新。判断故障时按以下顺序看。

1. 看最后上报时间。Hub 只读当前登记的执行器，按节点的 UTC 采样时间判断是否在最近 60 秒内。已过期时仍可查看当时的记录。
2. 看容器、数据库修订和各服务的 Release、配置与镜像。节点近期有上报，但状态还没核清时，容器显示「待核对」。
3. 分别看机内和机外 HTTP。当前还没有持续采样，这两项显示「暂无数据」。下文的临时检查只记录在演练输出中。即使上次部署成功，仍可能读不到便签。

## 复跑 P5-01

只在可销毁的测试项目上执行。沿用 [P4 两端工具与权限](../acceptance/p4/node-release.md#演练环境与复核入口)，先设置 `P4_SFTP_TARGET`、`P4_SFTP_IDENTITY_FILE` 和 `P4_NODE_TOOLS`。核对 SSH 主机公钥，按目标机路由和 Docker 网络选择空闲的 `P4_NODE_SUBNET`。只向 SSH 提供私钥路径。

在 WSL Ubuntu 24.04 的仓库根目录，以 root 运行以下命令。目标机的工具预检要求可用空间超过 18 GiB。脚本通过 Git 文件列表打包源码，新增的脚本也要在索引中。

```bash
.venv/bin/python -X utf8 -B -m scripts.p4_node_tools
P5_OPERATIONS=1 P5_EXTERNAL=1 .venv/bin/python -X utf8 -B -u -m scripts.p4_release_host
```

使用 Windows OpenSSH 时设置 `P4_SFTP_CLIENT=windows`，私钥路径用 Windows 格式，机外请求用 Windows 的 `curl.exe`。使用 Linux OpenSSH 时用同机的 `curl`。两端都只监听回环地址。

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

首次接收返回 201，重复提交相同消息返回 200，保留首次接收时间并累加 `request_count`。同 ID 改内容返回 409，查不到返回 404。SQLite 只保存通知 ID、摘要、首次接收时间和匹配的请求次数。备用接收人使用另一条通知 ID。这里的 `received` 只表示接收端收到消息。Hub 自动发送、升级和人工确认还待 P5-04 接入。
