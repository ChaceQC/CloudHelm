# P5-15b Windows 原生窗口两场场景联验

2026-12-21（Asia/Shanghai），使用同版软件 `0.34.0`、Hub 接口 `p1-hub-api-r22`、Remote 接口 `0.10.0` 与 DBOS 应用 `0.10.0`，在 Windows 原生 Tauri 调试程序（`cloudhelm-desktop.exe`，Edge WebView2 `159.0.4402.72`）中连续走通两场运维场景。本轮窗口交互由代理受托通过 Playwright CDP 执行，不是独立人工验收。

## 运行环境与联验方式

Windows 本机先后运行下列检查与构建命令，全部通过后生成 `cloudhelm-desktop.exe` `0.34.0`：

- `node apps/desktop/scripts/generate-agent-contract.mjs --check`
- `npm.cmd --prefix apps/desktop run build`（前端主包 `847.54 kB`，Vite 提示超过 500 kB）
- `cargo test --locked --offline`（9 项通过）
- `cargo build --locked --offline --features custom-protocol`

WSL Ubuntu 24.04 使用真实空库 PostgreSQL 16.13（初始化脚本 `0001_hub_baseline`，91 张业务表）、真实 Hub API（回环 `http://127.0.0.1:48163`）和真实 [HTTPS 演练接收端](../../../scripts/p5_webhook_receiver.py)（`scripts.p5_webhook_receiver`）。演练复用 [应急演练 Hub 夹具](../../../scripts/p4_live_emergency_hub.py)，为项目 `p4-permits` 的 `notes` 环境（绑定 `binding-9c101e2656b6537a335cc18ac2c60a6fc450af322eac5430f21866dd29cc475f`）准备了一版模拟部署。

本轮原生窗口在约 1 分钟内连续走完第一场与第二场的全部界面交互。独立 Debian 13 目标机上的三版全栈构建、正式验收和真实部署，分别记录在[首场跨机演练](incidents.md)与[第二场跨机演练](repair.md)。

**`0.34.0` 独立节点复跑中断记录**　此前以 `P5_OPERATIONS=1 P5_EXTERNAL=1 P5_INCIDENTS=1 P5_DESKTOP=1` 在 Debian 13 节点复跑第一场，三版构建与 50、53、51 项正式验收、部署、故障建单（`incident-1ee45bb99cc54c1caed5b2c7c3e9582f`）、首报（`notify-17a2c329897949f282b9227bcaa8bfd9`，距建单 `3.9` 秒送达）和升级通知（`notify-466b600328484631a4c402f110bd6889`）均已通过。撤除 503 标记时，因 Windows `ssh.exe` 继承未关闭的标准输入导致超时中止。目前已修复 [scripts/p4_node_ssh.py](../../../scripts/p4_node_ssh.py)，并核对目标机与 WSL `9,663,676,416` 字节开发盘均已清零回收。

## 窗口实操核对

所有界面操作均经 Playwright CDP 驱动 `cloudhelm-desktop.exe`，通过系统文件选择器导入 `owner` 凭据登录。

### 连接与环境检查

登录通过后，在「连接与会话」确认界面显示「控制面故障通知未覆盖」。从「部署批准」点击「查看当前环境」，再点击「刷新环境状态」，查回数据库修订 `0002_add_updated_at_index` 及各项服务状态。

### 第一场：通知确认与持续恢复

针对故障 `incident-16ab632959df4383ba38812142e6c46d`，从「业务事件 → 项目故障」进入详情并依次核对以下操作：

1. 点击「认领故障」，再点击首报的「确认收到」，界面显示 `owner 已确认`。
2. 机内与机外探测持续通过后，点击「刷新故障」与「关闭故障」，状态转为「已关闭」。
3. 核对真实 HTTPS 演练接收端收到以下 4 条通知，发送尝试次数均为 `1`，窗口表格同步显示「新故障」「升级通知」「已恢复」「已关闭」。

| 通知类型 | 窗口显示 | 通知 ID | 发送尝试次数 |
| --- | --- | --- | ---: |
| 首报 | 新故障 | `notify-9532386d71b34fd6b647bdb8d7a41c83` | 1 |
| 升级 | 升级通知 | `notify-b578b671bf714c7fbf4b87878cec7d42` | 1 |
| 恢复 | 已恢复 | `notify-b8efd9874c364bd18b0268507bb29040` | 1 |
| 关闭 | 已关闭 | `notify-57c9e06dca2d45dba8fa47d0e7eac67b` | 1 |

### 第二场：诊断、重启与修复入口

| 故障对象 | 窗口核对项与结果 |
| --- | --- |
| 后端停机与重启（`incident-3b70a743c77a4784b968e5628d9dd38f`） | 在「故障诊断」核对「预设诊断」；在「日志与指标」点「查询时段」并展开「便签后端容器日志」，查见 `SHUTDOWN`；在「重启后端」点「申请重启」，核对重启计划后点「批准按原镜像重启」，界面显示 `owner 已批准`。 |
| 搜索故障与修复入口（`incident-5d74732e093243728f2bdf3043e7cef4`） | 在「故障诊断」核对「预设诊断」；切换到「代码修复」验证「从线上版本创建修复任务」面板正常展示，再切换到「排队与预算」确认页签加载无误。 |

### GitHub Actions 面板

同一版原生窗口（`0.34.0`）的 GitHub Actions 联调详情见[外部集成验收](integrations.md#windows-原生窗口联调)。窗口内已完成只读关联、确认弹窗触发、模拟响应丢失后显示「需人工核对」并禁用重复触发，以及点击「刷新原操作」找回 run ID 并更新为「已结束」「成功」。

### 退出清理与本地状态

全部核对完成后，在窗口中点击「断开并删除本机凭据」退出。WebView2 控制台错误、警告和页面错误均为 `0`。检查本地 `commands.sqlite3`，本轮会话（`http://127.0.0.1:48163|owner`）待确认命令为 `0`、待清除响应为 `0`；仓库外历史本地演练账号原有的一条记录未改动。

## Hub 数据库增长计量

在 WSL PostgreSQL 16.13 上分别测量空库初始化后与两场场景交互完成后的数据库占用大小：

| 测量节点 | 数据库占用（字节） | 说明 |
| --- | ---: | --- |
| 空库初始化（`0001_hub_baseline`，91 张业务表） | `12,909,591` | 两次独立空库测量结果一致 |
| 完成上述两场场景联验后 | `13,982,743` | 含一版模拟部署、双端探测策略与样本、3 条故障、4 条通知、日志指标与重启审批 |
| 净增长 | `1,073,152` | 约 `1,048 KiB` |

## 验证范围与限制

本轮联验中，Tauri 调试程序、WebView2 界面、Rust 桥接、Hub API、PostgreSQL 16.13 数据库与 HTTPS 演练接收端均为真实进程。环境的一版部署与故障样本推进由夹具模拟，未在本次 1 分钟联验中重复触发独立节点构建、验收和容器重启；全部界面点击与审批由代理受托执行，尚未由独立测试人员操作验收。
