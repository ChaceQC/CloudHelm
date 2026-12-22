# 观星手册的目标机部署与诊断

2026-12-22，按[第四批 T19～T24](../implementation/ai-deployment-plan.md#第四批让静态站点在真实目标机首装和升级)开展受托演练。时间按 UTC 记录。独立验收仍由[站点检查程序](../../scripts/static_site/check.py)执行。Windows 桌面操作由代理按用户委托完成，没有代填人工测试结果。项目的人工测试策略是 `disabled`。

## 1. 测试范围

- 同版软件 0.34.0，Hub API r27、工作流应用 0.14.0、Remote 通道 0.12.0、Runner 消息 r2、部署工具 r2。WSL Ubuntu 24.04 使用新的 PostgreSQL 空库、DBOS、Worker 和 Hub API。项目 `handbook` 的三个候选使用同一个托管 Git 仓库和合并队列。
- [样例生成器](../../scripts/static_site/prepare.py)的 v1、v2 和 broken 分别为 `e2eb3f6ea0d3`、`f8a076f22593`、`e59bae32e6cf`。以 v1 创建开发输入，按版本在工作区补交付文件、替换版本脚本或引入错误入口。按队首集成提交构建，因此实际提交与样例标签不同。
- 独立 Debian 13 amd64 节点使用开发 Runner `p4-node-builder` 和 Docker 29.1.3 隔离构建，在本机保留归档。临时 Remote Agent 从只读挂载读取制品，在目标机 Docker 26.1.5 上按 OCI config 核对运行镜像。仅转发到回环入口 `127.0.0.1:58120`，容器监听 8080。原有便签的执行器和 58080 端口保持不变。
- Windows 原生 Tauri 使用系统文件选择器导入临时会话。代理用 Playwright 驱动 Edge WebView2 审批、打开已部署应用和点击帮助。另用 Windows Edge 经 SSH 本机转发执行独立页面检查。未验证公网访问、整机重启、SSH 一键安装、生产环境配额硬上限或独立人工验收。
- 目标安装 `c2ba7e410d5043278d6e830191f72bc0`，环境 `binding-76721286db80046889439c4fc06dd5ba9cf4370744106ff3c8959f5d2162da12`。首版使用执行器修订 2，重新登记后使用修订 3。站点只部署一个服务，配置 `cfg-bbbb905ffbcefc82b67b2233`，没有参数、数据库凭据、迁移或数据卷。

## 2. 首装与升级

每版一个归档，均为 26,018,816 字节。下列摘要采用 SHA-256。两次都先通过首页、脚本与渲染、帮助页三项独立检查，合入后用同一归档试跑，再由桌面确认计划。目标机执行 `artifact_prepare`、`runtime_input_check`、`service_update`、`health_verify`。持续检查 `/`、`/app.js`、`/edition.js` 和 `/help`。

| 项目 | 首装 | 升级 |
| --- | --- | --- |
| 集成提交 | `2872a7c04a813e2670b926644c71aa42b02389ab` | `e10d73e20379dffdc3c839ce7cd0465d784fa2c6` |
| 构建 | `build-operation-59e3bf74f06549478b4393a9f91366c4` | `build-operation-3d4ec29bea514c7992ac765aaf42ba4b` |
| 独立报告 | `verification-7d2cffb41bf24417a9f476d2c9c74a3b` | `verification-5e1c5080fee14949803f6671a9f4bf3e` |
| 归档 | `dd1261eb260c3fdf55ae63aaeb55584567906c39428cf38b0307838318c69471` | `7120e82922374ace3120c6cbe6a860f9a9fd4188a31a01e72ab7dbd034215364` |
| OCI manifest | `9a69e0af666abec67753238ba403e539c4caf63db456f07d92d37b9d3eaf94eb` | `903a17e4d8d519a453919e33262c42dbaa9464a7e22721b0c3b136c5977bf5ee` |
| 运行镜像 | `f9adea7a5c8fbcd273bceadf4cf251257f7c45f91df936f4152565d47b892436` | `86d460d37752f5b12d763b5f61d38df5e5e683ce6159d087aeabc39f6cad5494` |
| 发布前试跑 | `4d8e0638b2af4408ae28a09bd794c29e`，32.252389 秒，15 次 | `b6244013e673454eb643a1693a42b2b8`，31.048549 秒，14 次 |
| Release | `release-c0a40ecd4b233dffdab7dfe3e5abff18ca2bc2d4ffe479def3433499b3a4542a` | `release-f6dae4b0882d8dd6d52801c0d24a707e027299eb0052f9e7f7c23e459bdb3a4e` |
| 计划 | `plan-8aa812be98a8adb55ef3c63d26e8ee8ea25cd0d377c0d73cf751fbc9f2ce6a5c` | `plan-4e139068869db7ac2a1721c84c01d447934ffeb9d17613863be1c3ee633951a8` |
| 部署操作 | `deployment-b1c7bcdaf2a5d12d9cf4fd3ef019c2def086679937d72cdb4548f79327278ecd` | `deployment-c424c74d23d761521f9002ea7b6ec030a6b7decd1e48ae9b6d70fa6a8bb3d59d` |
| 受理至成功 | 12:37:35 至 12:38:32 | 12:42:18 至 12:43:15 |
| 持续健康检查 | 30.118602 秒，16 次 | 30.118696 秒，16 次 |

首装从空环境开始。12:39:40 的机内检查通过，随后核实账本空闲，重启本次执行器。重启期间在已打开的桌面窗口点帮助遇到一次 503。重新登记后 12:39:58 的检查返回 200，运行状态与原操作相符，重新打开页面和帮助页均显示第一版。该窗口依赖 Agent 本机转发，不能承诺重启期间连续可用。

升级计划的起始 Release 是第一版，两次配置修订相同。桌面显示 6 项预检通过，确认后只替换 `site`。第二版独立窗口显示「观测前先记录月相和当地时间。」和「在首页查看如何记录观测条件。」。12:43:16 的第 6 个机内样本为 HTTP 200，耗时 6 毫秒，服务检查为 `matched`。

## 3. 失败候选与线上保护

12:43:48，集成提交 `4430dddd378868052546b9c8e2e1d61ebc20bc88` 的构建 `build-operation-fa2ebe76ed264fa8b9fc53808e674f97` 生成 26,018,816 字节的单归档，SHA-256 为 `cbf2445e10b13c869b0d509bc3590e1e08856d3c5c8cde83c48e04139eb70f88`。报告 `verification-3c10409ae0fc4c3394303228e04b8772` 中首页通过，`site.entry_asset /missing.js HTTP 200 text/html` 失败，帮助页未执行。

Hub 拒绝对此报告开启发布验证，返回 `verification_not_applicable`。项目仍只有两个 Release。12:44:28 再查 Docker，唯一的站点容器仍为第二版镜像。Windows Edge 通过临时转发再次运行独立检查，首页、脚本和帮助页均为 200，脚本类型为 `application/javascript`，页面显示第二版。原有便签入口也返回 200。

## 4. 真实模型

项目配置使用 DeepSeek `deepseek-flash`，走 Chat Completions，分析预算每次 0.25 USD。按[演练时公布的非高峰费率](https://api-docs.deepseek.com/quick_start/pricing)配置每百万 token 未缓存输入 0.15、命中缓存输入 0.003、输出 0.6 USD。费用由平台按实际请求计算，未取得供应商账单。

| 任务 | 结果 | 请求与计算费用（USD） |
| --- | --- | --- |
| 导入后分析 `a6f09d9ea96f466ca5db6caea0c395d5` | 完成报告 `9171c68159b643378143cb440bada1ae`。识别 Node 构建、缺失的项目描述和 Compose，区分可列出与可读取的脚本 | 2 次，0.003379980 |
| 失败诊断 `86e8b4fd975d4d02839288ca75f007c2` | 完成报告 `763426e29ea64e6d84f8a136639ad5ac`。读到了现场 `remote-observation-b51cd57011ba499b9d39a85445857fb5` 和本次失败报告，定位到缺失脚本与 HTML 回退 | 5 次，0.005621604 |

诊断还把源码清单与 OCI 镜像清单的摘要拿来比较，误以为这能判断线上版本。现场版本以部署记录和 Docker 核对结果为准。此次错误的直接修复是将入口从 `/missing.js` 恢复为 `/app.js`，再重跑全部站点检查。帮助页当时未执行，不能据此推断帮助页损坏。

已补充模型说明，并让目标查询返回 Release 对应的 `release_source_commit`。在本轮真实数据库上复查，目标返回 `e10d73e2…`，失败报告返回 `4430dddd…`，按服务和检查编号筛选后仅返回失败的 `site.entry_asset`。按原编号读取构建、计划和部署均成功。最后这项改动只复查工具输出，没有再付费运行诊断。自动返工沿用已有次数、工作区和预算检查，本次刻意保留错误候选，没有启动自动修复。

两次早期源码分析分别消耗 0.004546830、0.001660686 USD。首次因整轮 4096 token 不足而停止，第二次把未展示的脚本误判为缺失。为此开放单轮上限输入，演练选用 16384，并补充脚本路径清单。四次共 12 个请求，计算费用合计 0.015209100 USD。

## 5. 环境、故障处理和重放

前几轮分别发现并修正了机内探测缺少机外字段时的详情报错、Runner 把在用站点当成未知容器，以及演练尝试用未合入提交读取主分支的问题。升级构建现在同时核对站点标签、容器名、网络、镜像、挂载和资源组。诊断选择已合入的第二版提交，另传失败报告。临时 SSH 服务曾因公钥所在目录可由其他用户写入而拒绝连接，改用 systemd 管理的私有目录，保留原权限检查。

最后一轮首装、升级各一次成功，故障候选一次按预期失败。12:46:48 确认清理本次站点，10 项节点资源均已释放，WSL 进程退出码为 0，回收工作盘 9,663,676,416 字节。已删除临时桌面凭据、测试库、隧道和临时服务。此前一轮 WSL 的 `wsl-pro-service` 仍持有本轮工作盘的挂载，核对挂载命名空间和后备文件后只卸载该挂载，再用原存储编号运行维护工具，已确认回收 9 GiB。未采集整轮资源峰值。

复测需使用独立验收机。沿用[第三批准备方式](static-site-release.md#3-重放)，执行 [validate.py](../../scripts/static_site/validate.py) 时设置 `SITE_DESKTOP=1`。目标使用已核对身份的 IPv4 地址，预留 58088、58089、58120、58121 端口，临时 SSH 服务只允许本轮公钥转发到站点，不接受登录会话。要运行真实模型，先确认费率与预算，再安全注入 `DS_API_KEY`。单独复测导入分析使用 `.venv/bin/python -X utf8 -B -u -m scripts.static_site.model`。

当脚本输出本次 Hub 地址和临时会话文件位置时，用同版 Windows Tauri 连接，核对首装、升级的环境、提交和检查明细，分别批准。Windows 另用 [check.py](../../scripts/static_site/check.py) 通过临时 SSH 本机转发核对版本。退出前在桌面断开并删除本次凭据。重放会生成新的编号。
