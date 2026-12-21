# P5-13 GHCR 与 P5-14 GitHub Actions 验收记录

2026-12-21（Asia/Shanghai），文内运行时刻均为当日 UTC。本轮软件版本 `0.34.0`，Hub 接口 `p1-hub-api-r22`，Remote 接口与 DBOS 应用均为 `0.10.0`。本记录汇整 GHCR 实网推送与节点核对、GitHub Actions 实网关联与触发、空库校验及 Windows 原生窗口联调结果，并分别标明未覆盖范围。

## P5-13a GHCR 实网推送与只读核对

实网测试在独立私有仓库 `ChaceQC/cloudhelm-p5-lab-20261221` 中进行，只使用合成输入，便签等本地归档项目不会上传到外部 Registry。测试工作流 ID 为 `462081289`（`验证合成 OCI 归档`），对应提交 `5b5f4e9e618faba388587674d983fe918789d88b` 及轻量标签 `cloudhelm-5b5f4e9e618faba388587674d983fe918789d88b`。操作方式见 [GHCR 使用说明](../../development/p5-ghcr.md)。

实网运行 `50736019272` 于 `2026-12-21T05:32:35Z` 启动，用时 36 秒，两个作业各自使用独立权限完成校验：

1. `publish` 作业使用 `packages: write` 推送 20,480 字节的合成 `linux/amd64` OCI 归档，确认 GHCR 返回同仓库单数上传路径 `/v2/chaceqc/cloudhelm-p5-lab-20261221/blobs/upload/*` 并完成推送（`verified push`）。
2. `verify` 作业使用独立的 `packages: read` 权限，按单平台清单摘要只读拉回镜像配置与分层并逐字节还原原始归档，校验通过（`verified pull`）。

| 核对项 | 实测标识或摘要 |
| --- | --- |
| 上传批准编号 | `ghcr-upload-4ff8f92a5c6cadb3b43742bb0f08e4f9d4cd2beec2d0c692c89e8ac166848996` |
| 平台清单引用 | `ghcr.io/chaceqc/cloudhelm-p5-lab-20261221@sha256:439ec6ae5dcb92e3d29d62408c7cc0dcf10eac8a719e53b21bc6a44050cc2892` |
| 镜像配置摘要 | `sha256:5cadc66216411f29a431fc92a90e2248e06e181b9e0fa93811b0b29974bfe33b` |
| 原始归档摘要 | `sha256:19348bfd5ce0f459281ece13aa8824b75ea7a884d4ee994845846e323f08612b`（20,480 字节） |

随后在 P5-14b 触发的实网运行 `50747251827`（`2026-12-21T06:58:16Z`～`06:58:58Z`）中，同一推送与只读核对流程再次通过，验证了重复推送同一清单时的幂等行为。

## P5-13b 节点拉取、Docker 存储核对与归档模式复查

### 离线协议与节点逻辑检查

以下三项检查在 WSL Ubuntu 24.04 的 `.venv`（Python 3.12.13）中运行，全部通过：

| 检查命令 | 脚本入口 | 覆盖范围 |
| --- | --- | --- |
| `.venv/bin/python -B -X utf8 -m scripts.p5_ghcr_check` | [p5_ghcr_check.py](../../../scripts/p5_ghcr_check.py) | 内存模拟 Registry，验证批准范围、推送响应丢失后的按原记录查证、只读核对、原归档还原、内容损坏、越权访问和下载跳转。 |
| `.venv/bin/python -B -X utf8 -m scripts.p5_ghcr_node_check` | [p5_ghcr_node_check.py](../../../scripts/p5_ghcr_node_check.py) | 验证批准范围变更（项目、仓库、拉取身份、配额）、节点凭据权限、清单或配置摘要不符时停止、断线后按原操作核对、平台不符拒绝、启动前容器镜像 ID 核对、异常及强杀后残留 `.part` 临时文件清理与重试恢复，以及纯归档模式零 Registry 访问且强制 `pull=never`、`build=false`。 |
| `.venv/bin/python -B -X utf8 -m scripts.p4_archive_check` | [p4_archive_check.py](../../../scripts/p4_archive_check.py) | 复查归档首装与升级中断、结果上报重复投递及后续步骤阻断，全部通过。 |

### 双机真实 Docker 导入与容器启动核对

在两台运行不同 Docker 存储后端的主机上执行 [p5_ghcr_docker_check.py](../../../scripts/p5_ghcr_docker_check.py)（`.venv/bin/python -B -X utf8 -m scripts.p5_ghcr_docker_check`）。脚本使用合成静态程序，在内存中模拟 Registry 与 Hub，令后端走 GHCR 通道、前端与数据库走归档通道，运行后自动清理本次临时容器、内部网络和镜像标签。

| 宿主机 | Docker 版本与存储后端 | 镜像核对方式 | 启动容器的运行镜像 ID |
| --- | --- | --- | --- |
| WSL Ubuntu 24.04 | Docker `29.1.3`（containerd 存储） | `oci_manifest` | `sha256:83b57d411da61c9c6827e29e31307ef37c48883c27068a72585d76a8eec6a25f` |
| 独立 Debian 13 节点（`root@10.8.0.88`） | Docker `26.1.5+dfsg1`（overlay2 经典存储） | `oci_config` | `sha256:41be07dabb982adf3741d377b674901916ea45d228115bad1713509a3fd12bab` |

便签部署实际使用的 Compose 字段清单已同步至 [GHCR 使用说明](../../development/p5-ghcr.md#便签部署实际使用的-compose-字段)。

**未覆盖范围**　本机 GitHub CLI 会话不含 `read:packages` 或 `write:packages` 权限，因此推送和只读拉取实网验证通过 GitHub Actions 的两个独立权限作业完成；尚未在独立节点直接从真实 GHCR 拉取并部署完整便签应用。

## P5-14 GitHub Actions 关联、触发与桌面端联调

操作与配置说明见 [GitHub Actions 使用说明](../../development/p5-actions.md)。本轮分别完成离线与空库校验、实网接口联调及 Windows 原生窗口联调。

### 离线与临时空库校验

以下两项检查在 WSL Ubuntu 24.04 中运行，GitHub 端使用本地模拟响应，全部通过：

1. `.venv/bin/python -B -X utf8 -m scripts.p5_actions_check`（[p5_actions_check.py](../../../scripts/p5_actions_check.py)）：覆盖只读关联、响应丢失后的列表反查、重复运行名称和缺失结果处理。
2. `.venv/bin/python -B -X utf8 -m scripts.p5_actions_hub_check`（[p5_actions_hub_check.py](../../../scripts/p5_actions_hub_check.py)）：使用临时空库 PostgreSQL 16.13、真实便签源码导入（提交 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`）和 FastAPI TestClient。核对未配置或源码不符时拒绝、权限分级与撤权、单次触发仅写入 1 条 `allowed` 审计、4 条拒绝审计（3 次 `actions.dispatch` 与 1 次 `resource.read`）、丢响应后重启 API 仅查原操作、并发上限为 `1`、触发等待上限 `32` 秒与恢复查询上限 `22` 秒，以及还原隔离时盘点出 1 条 `pending_actions` 且隔离期间零对外请求。

### 实网只读关联与授权触发

实网测试在直连 `https://api.github.com` 的独立 Debian 13 节点执行，使用临时 `0600` 权限令牌文件并在进程退出时立即销毁。测试目标为私有仓库 `ChaceQC/cloudhelm-p5-lab-20261221`、工作流 `462081289`、提交 `5b5f4e9e618faba388587674d983fe918789d88b`，使用 GitHub REST API `2022-11-28`。

**P5-14a 只读关联（`2026-12-21T06:58:14Z`）**

| 测试对象 | run ID | 实际返回 |
| --- | --- | --- |
| 目标仓库与目标提交的匹配运行 | `50736019272` | `matched` / `completed` / `success` |
| 同仓库旧提交运行（提交前缀 `c5936987...`） | `50735694252` | `unverified` / `run_mismatch` |
| CloudHelm 自身仓库的 CI 运行 | `50731201607` | `unverified` / `run_unavailable` |

**P5-14b 授权触发与反查（`2026-12-21T06:58:16Z`～`06:58:58Z`）**

1. 使用关联编号 `actions-62c0d8c410ca47a38373d406790c52dc` 核对轻量标签 `cloudhelm-5b5f4e9e618faba388587674d983fe918789d88b` 并发起触发，5.43 秒内查回唯一新运行 `50747251827`（状态 `queued`）。
2. 独立调用 `lookup_dispatch` 按原关联编号找回同一运行（状态 `in_progress`）；传入错误关联编号时返回 `manual_review` / `run_mismatch`。
3. 持续轮询至 `2026-12-21T06:58:58.879668Z`，确认该次运行结束且结果为 `completed` / `success`。

### Windows 原生窗口联调

联调使用 Windows 原生应用 `cloudhelm-desktop.exe` `0.34.0`（Edge WebView2 `159.0.4402.72`），连接 WSL 临时空库上的 Hub API `p1-hub-api-r22`，GitHub 端由本地模拟服务响应，界面步骤由代理受托执行。

1. 通过系统文件选择器导入 `owner` 凭据登录，打开「GitHub Actions」页核对目标仓库、工作流 ID 与提交 SHA。
2. 提交只读关联后界面显示「已关联」；经二次确认弹窗触发工作流并模拟响应丢失，操作 `actions-ac6c4d609d4a458492a43fd8f90b2679` 显示「需人工核对」，同时禁用重复触发按钮。
3. 点击「刷新原操作」找回 run ID，界面更新为「已结束」「成功」；退出前点击「断开并删除本机凭据」。全程控制台错误、警告和页面错误均为 0，本地命令暂存表均为空。

联调期间发现并修复了一处接口限制：`SyncSnapshot.available_actions` 原上限为 20，导致同时拥有项目负责人与 `developer` 角色（共 21 项权限）的用户拉取项目快照时报 HTTP 500。已将上限调至 32 并同步更新 Hub OpenAPI，复测通过。

**未覆盖范围**　实网测试中本地仅有一个具备 `repo` 与 `workflow` 范围的测试令牌，只读查询和触发复用了同一令牌，且在能直连 `api.github.com` 的独立节点执行；WSL 本机在无代理直连 `api.github.com` 时出现连接超时。未在公开仓库或生产仓库测试，独立人工验收尚未执行。
