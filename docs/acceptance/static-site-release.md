# 观星手册的构建、验收和发布

2026-12-22，按[跨项目交付第三批](../implementation/ai-deployment-plan.md#第三批让一个无库项目真正通过构建和验收)验证 T12～T18。**两个正常版本各用一份站点归档创建了 Release。错误版首页可打开，但入口脚本返回 HTML，Hub 拒绝了发布验证。** 目标机仅运行临时开发 Runner，未部署网站。三个版本使用独立项目，未做原地升级。

## 1. 输入和环境

用[样例生成器](../../scripts/static_site/prepare.py)建立临时 Git 仓库，只把 Git fetch 的传输地址换成本地仓库。每个项目从对应标签导入，在已授权的开发工作区补齐[四个交付文件](../../examples/static-site/delivery/)，提交候选并加入合并队列。正式验收针对队首生成的集成提交。失败时停止，成功后合入，再用同一归档进行运行验证。

| 项目 | 输入提交 | 独立验收包 |
| --- | --- | --- |
| `handbook-v1` | `e2eb3f6ea0d3e6dec8025ac852897fb09de80123` | `handbook-v1-checks` |
| `handbook-broken` | `e59bae32e6cfa10dce651aeaac7ad67f9a3db5f2` | `handbook-v1-checks` |
| `handbook-v2` | `f8a076f22593f7676637de491aa0f5770b27470f` | `handbook-v2-checks` |

- Hub 和 Worker 运行在 WSL Ubuntu 24.04，Python 3.12.13。每轮使用独立 PostgreSQL 16.13 空库、DBOS 和临时 Git 存储。软件版本 `0.34.0`，工作流应用 `cloudhelm-hub/0.13.0`，Hub `p1-hub-api-r26`，Runner 消息 `p1-runner-channel-r2`。
- 独立节点使用 Linux amd64、Python 3.12.10、专用 Docker 29.1.3、containerd 2.2.1、Edge 155.0.4283.62、Playwright 1.59.0。执行器为 `p4-node-builder`，归档存放在该节点。Hub 核对原派发和加载记录，演练结束时还检查 Hub 没有站点 OCI 归档。
- 站点用 BuildKit 0.34.0、Node 22.23.2 和 Nginx 的离线镜像。构建定义为 `p1-build-definition-r3`。每次仅构建 `site`，容器监听 8080。Edge 通过临时回环地址访问，检查 [check.py](../../scripts/static_site/check.py) 中的首页、入口资源类型与渲染、帮助页。发布验证重新加载归档，连续检查镜像、进程和首页至少 30 秒。
- 脚本代为提交工作区变更、合入、运行验证和创建 Release。任务策略为 `human_test=disabled`，没有代填人工通过记录。未请求模型，没有模型费用。没有采集峰值 CPU 和内存，未验证真实模型或原生桌面交互。

## 2. 独立节点的最终一轮

UTC 2026-12-22 11:16:40 至 11:20:15。每个归档均为 26,018,816 字节，三份摘要不同。每个正常版本首次执行就通过，未返工。故障样例按预期失败一次。

| 项目 | 正式验收 | 发布前试跑 | 创建结果 |
| --- | --- | --- | --- |
| v1 | 3 项通过 | 32.123847 秒，15 次采样 | 创建 1 个 Release |
| broken | 首页通过，`site.entry_asset /missing.js HTTP 200 text/html`，帮助页未执行 | 请求被拒绝，`verification_not_applicable` | 0 个 Release |
| v2 | 3 项通过 | 30.291743 秒，14 次采样 | 创建 1 个 Release |

发布验证只执行 `artifact_prepare`、`runtime_input_check`、`service_update`、`health_verify`。未创建数据库、数据卷、凭据或迁移版本。加载的镜像 ID 与对应 OCI manifest 摘要相同。以下摘要均为 SHA-256。

| 依据 | v1 | broken | v2 |
| --- | --- | --- | --- |
| 集成提交 | `1120533e63f43b8842622fe07a7965a246124103` | `b4b9bd79bc23d6c680fd298d898748d7da61d453` | `fd577296ba4c61aedeffd50cd494e4a564d56e2e` |
| 构建操作 | `build-operation-525c7df7aa9a4ba08ce68867b6cf094c` | `build-operation-d4c7eb4f045d48f6bf040a5c29b34a27` | `build-operation-b3279d73c9dd4ba5805da98fdd02f7b5` |
| 验收报告 | `verification-05276a41f07748ffaf9d4113d879468e` | `verification-c11361bcd6c4466eb4c11008052c4347` | `verification-043c048453414d20b8daf8b02d5c4702` |
| 验收包 | `8550107fdfae1a2c72ab03af6e84707c07c5f71c4ee143b9fdcb0515925ec82d` | 与 v1 相同 | `4cbaa70f3f645eb848dc0f77b73be9a6813651b660ff9d648b0f5e5127ef6df7` |
| OCI 归档 | `81b583731506764f636b46ef8ee40d1528203a776e470f2ef5d9382b1495360c` | `b5b4ebccb58a0183e59860d0027dd1e156dfb96a7451f877586bea918a29f6d9` | `bb894a2aec9ee7e9902ed5c3d4c2f47bba1480ab5201beb965b08b22170287a1` |
| OCI manifest | `147ab404e9d0cc101503d03b759f17e8775904921ba669a5804df0a11dc73e6b` | `63df8755bc077f0d8aa008c35b64a08f25f530723d4331bb59215746e9db56ea` | `73df16c8b01bf78bc1cdb40317a0be3fb1afb7ee6e3310f290710ba6706e2229` |
| OCI config | `d4fc78fd0da217433f24ef2f3805084ce75262cb832dff6f6407887074bdc777` | `4de3508ebc4da6676946958c9696634b1673557d3e39ae2bf5e70710657477a9` | `d95a3fc00c685a48aaede4ccd78a56667a44f77154caa42f967dbb3df7f452e0` |
| 运行验证操作 | `c34ec6ed24d54a50a37d483688444a9c` | 未执行 | `867f95a98e4449669f3f504e39846d90` |
| Release | `release-772f643b2f0829605c7ec08233ab2df9dc674bc337fe1cbaffadcd4a0c1b9f47` | 无 | `release-dc5c3db42e21db5a6fd3b9401dadc6840dbda01bc1c65f23fcd7b6ab4121f1f3` |

只提交运行证据或只提交正式报告均得到 `release_verification_incomplete`。用 v2 的有效报告核对 v1 的构建操作得到 `verification_not_applicable`。向 v2 项目提交 v1 项目的报告引用得到 `reference_not_registered`。两次按原幂等键创建同一 Release，均返回原结果。

远端预热、三次构建、三次正式验收、两次试跑和工作盘共 10 项预留全部为 `released`。临时服务、文件和隧道均已清除，已有便签服务未切换。最终一轮业务子进程退出码为 0，WSL 清理进程首次退出码为 1。原因是 `wsl-pro` 的挂载命名空间保留了本轮工作盘，工具报 `storage_loop_detach_not_confirmed`。核对该命名空间的挂载点和后备文件后，只卸载本次挂载，按原存储 ID 运行 `development_storage_maintenance remove`。UTC 11:22:41 确认回收 9,663,676,416 字节，剩余占用为零，未停止系统服务。

## 3. 重放

在 WSL Ubuntu 的仓库根目录使用已安装依赖的 Python。轻量检查执行 `.venv/bin/python -B -m scripts.static_site.check_inputs`。它读取 Git 跟踪的公开样例，检查输入变更、服务、平台、归档和镜像身份。合成的 OCI 仅用于这项检查。

完整演练需要可用的 systemd、Docker 和专用工作盘。用 WSL 的 root 运行 `.venv/bin/python -X utf8 -B -u -m scripts.static_site.validate`。控制器负责准备工作盘和资源组，业务进程使用 `cloudhelm` 账号，未设置节点参数时在 WSL 构建，浏览器使用 Windows 的 Edge。需预先准备本地 BuildKit 和 `engineering-seeds/frontend-images`。本机演练中，v1 和 v2 分别连续观察 33.560555 秒、31.849466 秒，故障版定位到同一脚本，退出码为 0。

跨机演练在同一命令前传入[独立节点工具](../development/p1-independent-runner.md)目录 `P4_NODE_TOOLS`、`P4_SFTP_TARGET` 和 `P4_SFTP_IDENTITY_FILE`。使用 Windows OpenSSH 时另传 `P4_SFTP_CLIENT=windows`。需事先核对目标机身份并准备 `bases.tar`、Node 和 Nginx 的 OCI 缓存、Edge 和 Playwright。脚本只从基础镜像缓存导入 BuildKit，使用临时通道 58088。首次跨机演练从构建到清理退出码为 0，最终一轮另加了失败报告与构建不匹配的拒绝检查。

临时库和制品会在演练后回收，表中编号供核对本轮记录。重新演练会生成新的集成提交、操作编号和制品摘要。
