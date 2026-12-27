# 三端首轮实机联调与桌面端交互反馈记录

日期：2026-12-27（Asia/Shanghai）
部署组合：Hub 服务端 `10.8.0.88`（Debian 13） + 远端节点 `10.8.0.4`（Ubuntu 24.04） + 本机 Windows 原生 Tauri 桌面端

本文记录三端打通后的首轮完整实测过程、现场排查并修掉的缺陷，以及原生桌面端操作中收集到的界面与交互问题（直接作为后续桌面端体验改造的输入）。

---

## 1. 实机部署拓扑

| 角色 | 节点与运行形态 | 关键端口与路径 | 实测状态 |
| --- | --- | --- | --- |
| **Hub 控制面与本地构建** | `10.8.0.88`（非 root 账号 `chace`，`L3` 档位 `main` 实例） | PostgreSQL 16（`127.0.0.1:55432`）、Hub API（`127.0.0.1:19080`）、Hub Worker、托管 Nginx HTTPS 反代（`0.0.0.0:19444`）、L3 远端/Runner 通道（`0.0.0.0:19443`）、SearXNG（`127.0.0.1:18080`）、`ResourceHost`（`/run/cloudhelm-main-resource.sock`，16 GiB ext4 开发盘） | 全部在线，实机 7 项契约检查与 AST 检查全绿 |
| **远端部署节点** | `10.8.0.4`（`node-10-8-0-4`，独立 systemd 服务与专属 `dockerd`） | 专用 Docker Socket `/run/cloudhelm-remote/node-10-8-0-4-791c3941/docker.sock`，主动出站连 `https://10.8.0.88:19443` | 每约 5 秒稳定上报心跳与探针；未影响同机共存的其他业务 |
| **原生桌面端** | 本机 Windows（`cloudhelm-desktop.exe`，`custom-protocol`） | 信任实例 CA（导入 `Cert:\CurrentUser\Root`）后直连 `https://10.8.0.88:19444` | 主窗口与独立已部署应用预览窗口均经 HTTPS 正常加载 |
| **真实 LLM 通道** | `deepseek-flash`（从本地 `school-docs/key.json` 加密录入，界面脱敏） | `/test` 连通性探测返回 `HTTP 200`（`139ms`） | 已走通代码开发与故障调查两类真实调用 |

---

## 2. 首轮全链路实测记录

测试项目：`node-pair-demo`（`Node双服务联调项目`，仓库 `/srv/status-demo.git`，Python HTTP 服务 `status-demo`，验收规则为 `http_checks` 检查 `/`、`/health`、`/api/info`）。

| 环节 | 关键对象与动作 | 实测结果与耗时 |
| --- | --- | --- |
| 1. 桌面端连接与模型探测 | 复用本机凭据连接 `https://10.8.0.88:19444`，测试全局默认模型 `deepseek-flash` | 0.29s 连入工作台；`/test` 返回 `139ms · HTTP 200`，API Key 不回显明文 |
| 2. 真模型开发与容器验收 | 任务 `d27ddf4b4557454a8bc01a465af67694`（「新增 `/api/info` 状态接口并升级首页信息」）；合并队列 `merge-entry-31363a5f79d4409c9d4d439391adc517` 触发构建与验收 | 2 轮 Agent Run 完成编码与构建；容器验收约 12s 通过，报告 `verification-d8c79bb82e9145b1a0fe40b1e39ed5ce` 3/3 全绿（`/`、`/health`、`/api/info` 均 HTTP 200） |
| 3. 自动合入与人工产物核验 | 自动合入 `refs/heads/main`（提交 `1c31f87badd42bd94177fe628a41e1f9ce24012e`）；桌面端发起人测会话 `human-test-c8d9cf378f4e415780d1bff075e51042`（`artifact_review` 模式） | 抽屉核验 `app/server.py`（`+17/-2`）差异、验收报告与 OCI 产物后提交 `passed`；任务进入 `completed`，生成完成报告 `c315076d4a804a8fa559b005826b8e1a` |
| 4. 发布验证与打包版本 | 版本库发起 `release-validation-0d734da0fc6b424789d5d143c55fc189` 并创建 Release | 33s 完成发布验证，生成 Release `#1`（`release-16e69a1b44f26d555d7a07b4c40561f823f3587a1cfad8f9396261ee17d2556d`） |
| 5. 远端部署与原生应用预览 | 为 `prod`（`node-10-8-0-4`）批准计划 `plan-449c998cfb665a0d0cdfdc94ad04efc4f91b705760d22b7095cbf6a9ad2b8f60`（配置 `r2`） | 4 步一次通过（总计约 156s：`artifact_prepare` 108.3s、`runtime_input_check` 0.2s、`service_update` 6.1s、`health_verify` 30.4s）；`10.8.0.4` 实测 `GET /`、`/health`、`/api/info` 均返回 HTTP 200；桌面端弹出独立已部署应用窗口成功加载首页（252B） |
| 6. 监控探针与告警渠道 | 配置机内 HTTP 探针 `web-health`（`GET web:8080/health`，周期 15s，失败阈值 2，观察窗 30s）；在 `10.8.0.88` 启临时本地 Webhook 接收器 | 探针巡检持续返回 `HTTP 200 · 5~6ms`；Webhook 默认拦截 `127.0.0.1`（`url_private_network_forbidden`），勾选允许内网地址后测试送达 HTTP 200 |
| 7. 造故障、告警、真模型调查与恢复 | 在 `10.8.0.4` 专用 Docker Socket 下 `docker stop` 停掉 `status-demo` 容器 | 自动建单 2 条（容器停机 `incident-99ef5b47...`、探针不可达 `incident-bcb8f236...`）；Webhook 完整收到 9 条 HTTP 200 通知（测试、建单、停止自动处置、超时升级、恢复）；真模型调查耗时 34.4s（5 次请求 / 30,312 tokens / `$0.01087344 USD`），准确建议重启 `web`；桌面端执行重启 `restart-07831f40...` 耗时 7.65s 拉起容器，30s 恢复观察窗倒计时通过后两条故障转 `resolved`，并在界面确认关闭；核对「创建修复任务」弹窗可正确回溯源码与镜像链 |

---

## 3. 实测定位并修复的缺陷

### 已当场修复并复测通过（7 项）

1. **候选容器栈构建引用校验滞后**（[candidate_stack.py](../../services/dev-runner/candidate_stack.py#L94-L100)）：构建模块已改为 `authority="builds"`，原代码仍校验 `"delivery"`，导致真实容器验收全部报 `candidate_stack_fixed_inputs_unsupported`。已改为 `"builds"` 并补单元测试。
2. **本地发布验证触发应急账本空属性崩溃**（[emergency_ledger.py](../../services/remote-agent/emergency_ledger.py#L87-L96)、[validation.py](../../modules/releases/validation.py#L1255-L1265)）：`check_normal` 在判断 `_paired(ledger)` 前访问 `plan.generation` 抛出 `AttributeError`，并被静默归类为 `validation_execution_error`。已在入口恢复未配对短路，并补齐异常类型日志。
3. **桌面端版本库缺少手动发布验证入口**（[DeployHubPanel.tsx](../../apps/desktop/src/DeployHubPanel.tsx)、[App.tsx](../../apps/desktop/src/App.tsx)）：`CreateDeliveryModal` 已有 `kind="release"` 实现但未挂按钮，导致发布验证失败后无法在界面重试。已在版本库页头与空态接入「验证并打包版本」入口。
4. **SSH 引导纯部署节点漏登物理机资源池**（[ssh_bootstrap.py](../../modules/delivery/ssh_bootstrap.py)、[registry.py](../../modules/execution/registry.py)、[permissions.py](../../database/permissions.py)）：纯部署节点引导后未写入 `resource_pools`，导致生成部署计划必报 `409 resource_pool_not_registered`。已授予 `cloudhelm_api` 仅新增 `INSERT ON resource_pools` 权限（保留更新/删除限制），并在 SSH 引导同事务自动登记物理机资源池（已有同机池则直接复用）。
5. **首次采用环境配置后密钥/配置接口 500**（[environment_state.py](../../modules/delivery/environment_state.py#L1187-L1200)）：`_manifest_for_adopted_config` 中局部变量 `plan_release_id` 遮蔽同名导入函数，导致 `/secrets` 与 `/config-files` 必现 `UnboundLocalError`。已重命名局部变量。
6. **Remote Agent 吞掉非通道异常**（[__main__.py](../../services/remote-agent/__main__.py#L81-L88)）：捕获 `RemoteError` 与通用异常时只打印固定状态字符串，缺少错误码线索。已改为输出安全的错误码或异常类型名。
7. **已停止的取消计划长期残留「部署中」状态**（[EnvironmentDeployCard.tsx](../../apps/desktop/src/components/EnvironmentDeployCard.tsx#L190-L197)）：`runningPlan` 判断未排除 `cancellation_status === "stopped"` 的历史计划，导致取消后环境卡片一直挂着蓝标与执行中卡片。已补齐过滤条件。

### 留待后续步骤架构治理的问题（1 项）

- **单安装节点配额默认值与节点硬上限校验错位**：桌面端部署弹窗默认填 `500m CPU / 256 MiB 内存 / 512 MiB 磁盘 / 64 进程`，Hub 预检通过后下发到 `10.8.0.4`，被 Remote Agent（[resources.py](../../services/remote-agent/resources.py#L199-L209)）因节点 loop 盘和 slice 硬上限（`2000m / 2048 MiB / 8192 MiB / 512`）大于申请值而拒收（`remote_disk_hard_limit_exceeds_reservation`）。将申请配额填为节点配额后 4 步一次性成功。后续需在后端预检与前端默认配额表单中对齐该约束，避免用户配置通过预检却在节点侧卡住。

---

## 4. 原生桌面端真实交互痛点清单（步骤五 UX 改造输入）

以下全部来自本次真实窗口逐屏操作记录：

### 通知与全局反馈
1. **Toast 遮挡右上角主操作栏**：右上角 `ch-toast-wrap` 停留时间长，多次直接盖住「查看代码改动」「暂停」「部署其他版本」等按钮（实测阻塞点击超 30 秒）。
2. **Toast 文案重字、错位与残留**：出现「已提交提交操作」「已提交发起人工测试」；「已完成批准部署计划 / 批准重启服务」副标题仍写「后台正在执行」；人测期间点「标记仍在核验」和「提交通过结论」时，Toast 标题仍残留上一步的「已完成发起人工测试」。
3. **底部「操作历史」状态不更新**：发布验证已成功并生成 Release 后，「本会话操作历史」抽屉里该项仍长期停在「处理中 · 已记录」。
4. **部署完成时前端重复拉取**：部署完成 1 秒内，桌面端对同一 `deployment-plans/{plan_id}` 连续发了 6 次 GET，对 `/secrets` 与 `/config-files` 各发了 2 次 GET。

### 工作台、任务、合并与人测
5. **工作台待办文案错位且有裸 ID**：卡片提示「查看下方报错代码或『验收与测试 / 合入与资源』明细」，但工作台并没有这些区域；底部并排显示未加标签的裸截断任务 ID。
6. **模型连通性测试入口藏太深**：「设置 → 模型配置」卡片上没有直接测试按钮，必须点开「编辑配置」抽屉并滚到最底部才能点「测试连通性」。
7. **验收或发布验证失败后排查与重试入口断裂**：
   - 验收失败时切到「验收与测试 → 自动验收」只显示「暂无正式验收报告」，既不展示失败原因也不给重跑入口，必须绕去「合并队列」页面滚动寻找「构建并验收」；
   - 任务已 `completed` 后若发布验证失败，顶部告警框仍显示「流程已暂停」并引导点「去开发与会话处理」；「去发布」按钮跳到了无版本可部署的环境页；
   - 「任务 → 合入与资源」直接暴露 `final_candidate_missing`、`project_integration_required`、`input_not_current` 等原始英文码，且引用了旧标签名（「验证报告」「人工测试」）。
8. **合并队列条目验收通过后突然消失**：点完「构建并验收」约 12 秒后条目从「待处理」列表瞬间消失、右侧变空白，没有任何跳转提示说明已自动合入且需去人测；左侧「已合入」「已撤回」分组也缺少计数。
9. **人测界面细节冗余**：产物卡片中长 ID 换行把末位单字符孤立到第三行；「测试轮次 ID」与「测试会话 ID」展示完全相同的值；策略禁止跳过时，「跳过」大卡片仍占满三分之一宽度。
10. **成员与权限页面平铺冗余**：「设置 → 成员与权限」把同一用户的 4 个角色拆成 4 张大卡片各自铺开全部权限标签，宜按成员聚合成单卡。

### 发布、环境配置与部署
11. **「验证并打包版本」弹窗文案串台与命名不统一**：入口叫「验证并打包版本」，弹窗标题叫「手动创建 Release」，Tab 叫「手动打包 Release」，副标题却错显示成配置修订弹窗的「为所选环境和版本设置运行参数、资源配额与密钥引用」；弹窗验证通过后背后版本库已出现 `#1`，弹窗内仍停在等待点「创建 Release」且无提示；历史失败记录只展示裸码 `validation_execution_error`。
12. **版本库列表行高失控**：摘要列直接拼入整段 Agent 交付总结文本，把单行表格撑得很长。
13. **未部署环境按钮与修订号容易误解**：环境尚未部署任何版本时，主按钮却叫「部署其他版本」；列表与标题栏的 `修订 r0/r1`（环境运行修订）与卡片内的 `已保存采用配置 r1/r2`（配置修订）同名不同值，保存配置后容易误以为未生效。

### 监控探针、通知与故障处置
14. **探针「试跑一次」误导为已保存**：在「新增健康探针」点「试跑一次」后表单自动折叠关闭，Toast 提示「已提交保存健康探针配置」，但卡片实际处于「未保存策略」未开启巡检，必须重新展开底部折叠区保存。
15. **告警渠道安全拦截暴露裸错误码**：未勾选内网开关填回环地址时，直接弹出 `url_private_network_forbidden`，缺少中文操作提示。
16. **故障详情页信息与操作一致性待补**：
    - AI 调查卡片只显示剩余预算与请求次数，未直接列出本轮消耗的 `input/output tokens` 与实际花费，且预扣款造成的余额跳变缺少说明；
    - 服务重启卡片顶部已变绿「服务重启成功」，下一行重启计划子标签仍停在「已批准，等待节点执行」；
    - 单一容器停机同时建了 `container` 和 `internal_http` 两条独立严重故障（各触发一次自动 AI 调查与升级通知），缺乏关联聚合；
    - 「关闭故障」点击即关，缺少确认弹窗或关闭说明输入框。
