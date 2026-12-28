# CloudHelm 跨机真实环境实测记录（O-02、O-03、O-04、O-06）

本文记录 2026-12-28 在多主机真实网络环境下对独立 Runner 编译中断与断网恢复（`O-02`）、受信任 CA HTTPS 与隔离预览（`O-03`）、多真实账号分工/跨机告警/真实模型账单核对（`O-04`），以及本机应急交还与加密备份/隔离还原（`O-06`）的实测数据、现场修复的问题与验证边界。组件版本与接口基线见[支持矩阵](support-matrix.md#1-当前组件与协议基线)。

## 1. 实测拓扑

| 角色 | 主机与运行形态 | 通道与关键路径 |
| --- | --- | --- |
| **Hub 服务端** | `10.8.0.88`（Debian 13，非 root 运行账号 `chace`，`L3` 实例 `main`） | PostgreSQL 16（`127.0.0.1:55432`）、Hub API（`127.0.0.1:19080`）、托管 Nginx HTTPS（`0.0.0.0:19444`）、L3 通道 `/remote/v1` 与 `/runner/v1`（`0.0.0.0:19443`）、Hub Worker、`ResourceHost`、SearXNG（`127.0.0.1:18080`） |
| **远端部署节点** | `10.8.0.4`（Ubuntu 24.04，独立 systemd 服务与专属 `dockerd`） | 节点 `node-10-8-0-4-791c3941`，出站连接 `https://10.8.0.88:19443`（注：该机因共存系统服务启用了 `systemd.unified_cgroup_hierarchy=0`，为 cgroup v1/hybrid） |
| **独立构建 Runner 宿主机** | 纯 cgroup v2 + systemd 的独立 Linux 宿主（WSL `Ubuntu-24.04`，`physical_host_id=linux-host-02d600bd...`） | 运行独立 `resource_host serve-independent` 与 `runner_agent`，经实例 CA HTTPS 接入 `https://10.8.0.88:19443/runner/v1` |
| **Windows 客户端** | 本机 Windows（已将 `10.8.0.88` 实例 CA 导入 `Cert:\CurrentUser\Root`） | 直连 `https://10.8.0.88:19444`，运行 Desktop 原生单测与接口校验 |

## 2. 实测结论总览

| 编号 | 场景 | 结论 | 核心指标摘要 |
| --- | --- | --- | --- |
| `O-04` | 多真实账号分工、跨机 HMAC 通知与真实模型账单 | 通过 | 双账号密码登录与 403 越权拦截、跨机 `opened`/`ack_timeout`/`ack` 抑制/`resolved`/`close` 全链路、22 条真实调用与供应商 API `Decimal` 复算误差 `0E-12` |
| `O-03` | 受信任实例 CA HTTPS/TLS 与隔离预览撤销 | 通过（内网自建 CA） | 三端 CA 验签、防 URL 携带/防重放、活跃 `wss://` 21.3ms 强断、544.2ms 收敛 `revoked`、代理失联滞留 `revoking` |
| `O-02` | 独立 Runner 跨机编译强杀重启与断网恢复 | 通过 | `kill -9` 后 5.1s 自启不重复构建并上报 `unknown` 后回收；`iptables` 断网 15s 期间不提前释放配额，恢复后 2.0s 重连回收 `released` |
| `O-06` | 本机应急交还、在线加密备份还原与离线异库恢复 | 通过（修复并实机复测闭环） | `lock→plan→execute→report→approve→decision→handback`（`generation 2→3`）全通；在线 `CHBK1` 备份/错摘要 409/还原 34.78s 收敛 `succeeded`；远端独立 venv 原生跑通 `backup ledger` 与 `target_inventory`；异库 `recovery inspect` 直通 |

## 3. 分项实测明细

### 3.1 O-04：多账号分工、跨机告警与真实模型账单核对

1. **双真实账号独立分工审批**：
   - 在 `10.8.0.88` 创建 `dev_alice`（角色 `developer`）和 `approver_bob`（角色 `deployment_approver` + `tester`），分别设置密码并通过 `POST /api/auth/login` 获取独立会话。
   - `dev_alice` 创建并提交需求成功，调用服务重启审批、部署计划审批、人工测试提交和事故确认（`ack`）均返回 `403`。
   - `approver_bob` 独立完成服务重启（`restart-d5de57b24c1a4d1daa139a6cac883157`，`succeeded`）和部署计划 `plan-61e75399...` 审批，4 步远端部署耗时 `41.49s` 完成；`cloudhelm.audit_records` 准确记录两名操作人 `subject_id`。
2. **跨机通知送达、超时升级与人工确认**：
   - 在 `10.8.0.4:18990` 启动双通道（主通道 + 值班升级通道）HMAC-SHA256 验签接收器，在 `10.8.0.88` 配置短升级窗口（`ack_seconds=60`）。
   - 停掉 `10.8.0.4` 业务容器后 `+16.2s` 建单（`incident-457561b9ae0f426a8c7ec4edb59c1c95`，带 `previous_id` 复发关联），`+24.7s` 双通道收到 `opened`（HMAC 验签通过，`notification_attempts` 记录 HTTP 200）。
   - `+98.3s` 满 60s 窗口触发 `ack_timeout` 升级告警送达值班通道；`dev_alice` 确认返回 `403`，`approver_bob` 确认返回 `200`，随后 22s 观察期内升级计数停在 `2`（未重复升级）且事故保持开启；容器恢复后 `+31.6s` 观察窗满，收到 `resolved` 并关闭事故。
3. **真实模型费用与账单核对**：
   - 核查 `10.8.0.88` 全库 **22 条** `deepseek-flash` 真实调用（跨 4 个 Run，含故障只读调查 `agent-run-f021d65456bc40db89d30c078a5d2cb0`）：累计 `input_tokens=173,764`、`cached_input_tokens=130,304`、`output_tokens=11,555`，手工按十进制定价公式复算误差 `0E-12`，总计算费用 **`$0.059626780000 USD`**。
   - 读取本地未入库配置直连供应商返回原始 `usage`（`prompt_tokens=82, completion_tokens=2`），复算 `$0.00002434 USD` 零误差；该供应商未提供余额查询接口，系统按规则保留 `billed_amount=null`，并在缺失定价或 `usage` 时保留 `unknown`/`null`。

### 3.2 O-03：受信任 CA HTTPS/TLS 与隔离预览

1. **三端受信任 CA 校验**：
   - Windows 本机不跳过校验直连 `https://10.8.0.88:19444/health/live` 返回 `200`（`110ms`），证书链受 `Cert:\CurrentUser\Root` 中的实例 CA 信任；`10.8.0.4` 持 `hub-ca.pem` 验证 `19444`（`66.7ms`）与 `19443`（`63.0ms`）通过；原生已部署应用代理访问 `10.8.0.4` 业务 `/health` 返回 `200`（`1184.8ms`）；Desktop Rust `cargo test preview::tests` `4/4` 通过。
2. **真实 HTTPS `PreviewServer`（`10.8.0.88:19446`，TLSv1.3）**：
   - 实例 CA 签发通配符证书（`*.preview.cloudhelm.internal` 等 SAN）经 `openssl verify` 通过。
   - URL 携带票据与非法跨源 `Origin` 全部返回 `403`；顶层表单 `POST /__cloudhelm/redeem` 返回 `200` 并种下 `__Host-ch-preview; Path=/; Secure; HttpOnly; SameSite=Lax`，同一票据二次重放立即返回 `403`。
   - 上游收到业务 `Authorization` 与 `X-Forwarded-Proto: https`，已剥离预览 Cookie 与内部头；`javascript:` 跳转返回 `502`；预览域访问 `/api/auth/me` 与未授权子域均返回 `404`。
   - 保持活跃 `wss://` 双向帧与 SSE 连接时调用 `POST /api/preview-authorizations/{id}/revoke`：接口立即返回 `revoking`，`wss://` 在 **`21.3ms`** 内强断（close code `1006`），SSE 在 **`19.8ms`** 内强断，后续请求立即 `403`，代理回报关闭回执后 **`544.2ms`** 收敛为 `revoked`。
   - 模拟必需代理失联时撤销停在 `revoking`，清理检查返回 `preview_proxy_revocation_pending` 拒绝提前释放，待补报断开回执后才收敛为 `revoked`。

### 3.3 O-02：独立 Runner 跨机编译中断与断网核对

1. **纯 cgroup v2 约束核验**：`10.8.0.4` 因共存服务开启 `systemd.unified_cgroup_hierarchy=0`（cgroup v1/hybrid），不满足独立 Runner 构建隔离所需的纯 cgroup v2 条件。修复并补齐预检后，对 `10.8.0.4` 执行 `scripts.stack.node_tools` 在 `1.212s` 内准确输出中文 cgroup v2 预检错误并退出（退出码 `1`）。
2. **场景 A（编译中途强杀并重启 Runner）**：
   - 在独立纯 cgroup v2 宿主部署 `runner_agent` 跨机接入 `https://10.8.0.88:19443/runner/v1`，发起 30s 容器构建 `build-operation-f77b4d08a38344048bfb00add9ee2627` 进入本地账本 `state=running, seq=3`。
   - `kill -9` 强杀 `runner_agent`，systemd 在 `5.11s` 内拉起新进程；新进程识别已有 `intent.json` 不重复启动构建，落盘并上报 `closure="unknown"`，Hub 保持预留 `active` 不提前释放。
   - 调用任务取消后，Runner 在 `4s` 内完成进程停止与磁盘清理，双端账本一致收敛为 `alloc=released`、`receipt.state=stopped`、`seq=5`、`disk_reclaimed=true`、`disk_remaining_bytes=0`，Hub 检查记录 `closure="safely_stopped"` 且链接前序 `unknown` 观测，宿主机零孤儿容器和挂载残留。
3. **场景 B（编译中途 `iptables` 断网与恢复补报）**：
   - 发起第二轮构建 `build-operation-fd614ac59e3a48fe9bee5e82faa77e01` 进入 `running`（`seq=3`）后，在 Runner 宿主临时封禁 `10.8.0.88:19443`（配 90s 自动撤销兜底，不影响 SSH）并在 Hub 发起任务取消。
   - 断网期间连续 15s 轮询 Hub `resource_reservations`，始终保持 `alloc=releasing`、`receipt=running`、`disk_reclaimed=false`，未提前释放任何配额。
   - 解除防火墙封禁后 **`2.0s`** 内 Runner 自动重连停机并上报 `state=stopped, seq=4, disk_reclaimed=true, disk_remaining_bytes=0`，Hub 立即将预留转为 `released` 并记录 `safely_stopped`，零残留。

### 3.4 O-06：本机应急交还、在线加密备份与离线隔离恢复

1. **10.8.0.4 本机应急交还全流程**：
   - 默认配置执行 `services.remote-agent.emergency --serve-once` 返回 `emergency_disabled`（退出码 `1`）；在准入 cgroup slice 外启动被 `remote_executor_outside_admitted_group` 拒绝。
   - 签发 `cross_reboot` Ed25519 授权后，本机管理员经 Unix Socket（`SO_PEERCRED` + 挑战签名）依次完成：`lock`（`maintenance-7b050ee8b4994b89a0dc1407506e013d`，`1.92s`）→ `status`/`plan` → `execute controlled_restart`（`55.35s`，镜像零漂移）→ `report`（Hub 写入 `awaiting_hub`）→ Hub 审批交还（`awaiting_local`，`expected_generation=3`）→ 本机 `decision` + `handback`（`unknown_conflicts=0`，Hub 进入 `handed_back`、`environment_revision=3`）。
   - 演练结束后执行 `--revoke`、移除配置并关闭 Hub 应急开关，复测确认再次返回 `emergency_disabled`。
2. **在线 `CHBK1` 加密备份与还原（修复后实机复测全通）**：
   - 在 `10.8.0.88` 审批执行在线加密备份 `backup-ce51f91486c3405bb15f5e64`（`2.19s`），`10.8.0.4` 落盘 `0600` 权限 `594B` `CHBK1` 文件（`sha256:df2efad6...` 与 Hub 一致）。
   - 传入错误摘要申请还原立即返回 HTTP `409 restore_digest_mismatch`。
   - 传入正确摘要审批还原 `restore-4ae9616699cc4e36b60b6855`（`34.78s`），Remote Agent 解密重启容器后等待健康与端口就绪再采集 `post_state`，一次收敛为 **`succeeded`**（`post_state.unregistered_resources=[]`），业务容器 `Up (healthy)`，`/health` 返回 `200`。
3. **远端独立 venv 离线工具与 Hub 异库 `recovery inspect`（修复后实机复测全通）**：
   - 更新 `10.8.0.4` 独立归档包（170 文件、零 Hub 依赖）后，直接用远端原有 venv 运行 `scripts.ops.backup ledger`（`0.099s`）、`verify`（`0.010s`，错摘要返回退出码 `1`）、`restore`（`0.012s`，`review_only`，SQLite 完整性 `ok`）及 `scripts.ops.target_inventory`（退出码 `0`，返回 `TargetInventory` JSON）。
   - 在 `10.8.0.88` 实测 `ResourceHost` 未停时 `export-inventory` 准确拦截 `recovery_runtime_still_connected`；短暂停写后执行 `backup hub`（`2.16s`）与 `export-inventory`（9 个任务）并立即拉起现网服务；经 `backup verify`（`0.14s`）与 `backup restore --database recovered_hub_o06_recheck`（`16.97s`，返回 `recovery_required`，实测运行账号连还原库被阻断）后，运行 `scripts.ops.recovery inspect --task-inventory ... --target-inventory ...` 完整直通，准确核对 9 个任务零差异并识别历史临时目标覆盖范围。演练结束后临时异库与临时目录全部清空。

## 4. 实测暴露并已修复的缺陷清单

| 问题 | 根因与修复 | 验证结果 |
| --- | --- | --- |
| `scripts.ops.recovery inspect` 遇任务即崩溃 | [recovery_inventory.py](../../modules/recovery/recovery_inventory.py) 漏查 `tasks.c.cancel_requested_at`；已补齐列并在 [backup_restore.py](../../tests/integration/operations/backup_restore.py) 增补含真实任务回归 | WSL 集成测试与 `10.8.0.88` 实机异库复测均通过 |
| 在线还原未等就绪采集 `post_state` 致死循环 | [backups.py](../../services/remote-agent/backups.py) 启动容器后补齐健康与端口就绪等待及重报刷新；新增 [remote_restore_readiness.py](../../tests/integration/operations/remote_restore_readiness.py) | 4 组回归测试与 `10.8.0.4` 实机还原复测均通过 |
| 远端独立包缺少且无法直接运行 `backup`/`target_inventory` | 下沉 `TargetRequest`/`TargetInventory` 至 [recovery.py](../../packages/contracts/maintenance/recovery.py)，解除 `scripts/ops/` 顶层 Hub 依赖并纳入 [remote_packager.py](../../modules/delivery/remote_packager.py) | `tests.contracts.remote_bundle` 与 `10.8.0.4` 独立 venv 实测全通过 |
| 独立 Runner 宿主重启后工作盘未挂载触发自启死锁 | [development_storage.py](../../modules/execution/development_storage.py)、[development_storage_pin.py](../../modules/execution/development_storage_pin.py) 与 [node_services.py](../../scripts/stack/node_services.py) 区分冷重挂恢复与活跃期修改 | `tests.contracts.node_scripts` 新增冷重挂正/负向单测通过 |
| 同机先引导 Remote Agent 再 `connect-runner` 撞资源池唯一约束 | [node_builder.py](../../scripts/stack/node_builder.py) 与 [node_connect.py](../../scripts/stack/node_connect.py) 在维护锁内安全复用并升级同物理机默认部署池 | `tests.contracts.node_scripts` 新增复用与降配拦截单测通过 |
| `node_tools.py` 缺纯 cgroup v2 预检且 `node_connect.py` 漏打未暂存源码 | 补齐 cgroup v2 预检与安全未暂存源码过滤清单 | `tests.contracts.node_scripts` 与 `10.8.0.4` 实机 `1.212s` 预检通过 |
| 应急交还跳代次后 `reconcile-executor` 卡在旧标记文件 | [ssh_executor_switch.py](../../modules/delivery/ssh_executor_switch.py) 放行已被越过的历史代次标记（`next_generation <= previous`），保留跨目标与未来代次拦截 | 本地检查通过 |
| 预览 Cookie 名称与 `SameSite` 文档与代码不一致 | 对齐 [previews.md](../development/previews.md)、[preview-access.md](../decisions/preview-access.md) 与 [05-security-sync-operations.md](../design/05-security-sync-operations.md) 为 `__Host-ch-preview` / `ch_preview_session` 与 `SameSite=Lax` | `docs_consistency` 与实机 `O-03` 响应头一致 |

## 5. 剩余外部环境边界

- 本轮实测均在私有内网双机与自建受信任 CA 环境下完成，不包含公网商业域名/CA 证书、外部第三方 SaaS 值班告警平台账号以及带余额查询接口的模型供应商对账；生产本机应急默认保持关闭，正式长程真模型对照实验与 24 小时 4 核 8G 混合负载压测安排在下一阶段完成。
