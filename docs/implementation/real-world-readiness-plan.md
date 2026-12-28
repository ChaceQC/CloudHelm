# CloudHelm 工程治理、真实联调与实验验证执行计划

本文档在不裁剪现有产品功能的前提下，按依赖与反馈顺序梳理完整的改造、部署与实测步骤，系统解决当前代码库在状态准确性、长期运行稳定性、后端耦合、Agent 实战效率、桌面端架构与体验、文档同步以及真实实验验证上的全部短板。

---

## 一、执行硬规矩（动工前必看）

每一步改造必须同时满足下面三条要求，违反任意一条视为未完成：

1. **禁止向代码、配置和文件名写入阶段化标记**
   - 严禁在模块名、函数名、表名、索引名、环境变量、路由、契约版本、测试文件名和日志里加入 `p0`、`p1`、`p2`、`p4`、`phase*`、`stage*`、`cut*`、`qry*`、`auto*`、`v2_compat` 等项目计划代号。
   - 所有新增或重命名的代码与测试一律按真实业务职责命名（如 `retention.py`、`query_consistency.py`、`node_bootstrap.py`），并通过 CI 自动拦截回流。
2. **代码与文档同一次提交同步改完，并建立单一来源**
   - 凡改动接口、表结构、队列、工具协议、环境变量、启动命令或验证状态，必须在同一次提交里更新对应的文档、OpenAPI 快照、生成类型和 `PROJECT_PROGRESS.md`。
   - 队列数、表数量、协议版本、接口清单只保留单一事实来源，不再在多份设计书和手册里反复手抄，并用自动化检查脚本在 CI 拦截漂移。
3. **直接替换并删除旧代码，不留兼容分支**
   - 改方案时直接改干净，调用方和测试用例一并更新，不保留旧入口 wrapper、旧参数兼容判断、运行时反射兜底或新旧双轨代码。
   - 每一步下面列出的「直接删除清单」必须全部清零。

---

## 二、真实部署环境与 LLM 凭据位置

后续联调、端到端实测和容量实验统一使用以下三端部署环境：

| 角色 | 部署位置 | 连接与运行说明 |
| --- | --- | --- |
| **Hub 服务端** | `root@10.8.0.88` | SSH 私钥路径：`E:\文件\id_ed25519`；运行 PostgreSQL 16、Hub API、Hub Worker、Dev Runner / ResourceHost、HTTPS 反向代理与 `/runner/v1`、`/remote/v1` 通道 |
| **远端部署节点** | `root@10.8.0.4` | SSH 私钥路径：`E:\文件\id_ed25519_10_8_0_4`；运行 Remote Agent 及目标业务应用容器环境 |
| **Desktop 客户端** | 本机 Windows | 本地编译运行原生 Tauri 桌面窗口，通过 HTTPS 连接 `10.8.0.88` 的 Hub API |
| **真实 LLM 配置** | `school-docs/key.json` | 存放真实调用所需的 `url`、`key`、`model` 三个字段；目录 `school-docs/` 已被 `.gitignore` 忽略，**严禁将明文密钥写入任何代码、文档、测试或 Git 提交**。联调时从该文件读取后通过 Hub 模型配置加密接口或 Desktop「模型配置」录入 |

---

## 三、总体推进节奏（快反馈 → 深度治本 → 稳态实测）

为避免把所有大型重构全压在第一次真模型和双机联调之前、拖慢反馈，整体按七步推进：

1. **先排雷与纠偏（步骤 1～2）**：修掉现成查询漂移、数据库必爆地雷和 Agent 工具摩擦，立刻接入 `school-docs/key.json` 跑通真 LLM 首轮开发闭环；
2. **尽早打通三端真实运行（步骤 3）**：清掉实验机硬编码，配好 `10.8.0.88` + `10.8.0.4` + 本机原生窗口，跑通第一轮真联调并收集真实交互痛点；
3. **集中根治前后端架构与体验债（步骤 4～5）**：带着实操反馈，一次性解决后端循环依赖/千行巨兽/多层乐观锁/增量迁移/非 HTTP Worker 支持，以及前端全量契约生成/Rust 缺陷/同步域重构/10 个超千行组件拆分/双层 UX 重塑/前端自动化测试；
4. **文档收口与权威实测（步骤 6～7）**：完成文档单一来源瘦身与 CI 防漂移、跑齐 `O-02～O-06` 全部跨机与应急实测、最后在完全稳定的代码上跑正式真 LLM 对照实验与 24 小时 4 核 8G 容量压测。

---

## 四、详细执行步骤

---

### 步骤一：修复现成逻辑漂移、数据库索引/连接池/锁与数据清理地雷

**目标**：先让页面看到的数据是真实的、数据库在 4 核 8G（512MB PG 容器）下不会因为缺索引、单连接窒息和无限膨胀而炸库。

#### 1. 代码改动清单
1. **统一查询与领域状态判定（消除 10+ 处现成漂移 Bug）**：
   - 将 `modules/collaboration/task_stage.py` 拆分为「单任务读数」和「纯内存状态判定函数」，`modules/queries/_task_stage_batch.py` 只负责批量读数并调用同一套判定函数，修掉当前 6 处漂移：
     - 补齐 `integration` 事件时间，解决合入后列表页旧告警清不掉；
     - 统一 `latest_check_at` 与 `release_validations.updated_at` 取值口径；
     - 补齐 `writes_unsettled` 阻塞检测；
     - 人工测试门禁改走与 `modules/collaboration/human_facts.py` 一致的当前性、`changes_requested` 与跳过策略校验；
     - 返工关闭补齐 `resolution_is_current` 校验；
     - 统一 `latest_runs` 取数逻辑，去掉单任务查询的 `.limit(16)` 误截断。
   - `modules/queries/deliveries.py`：移除已审批计划硬编码返回 `("deployment", "execution_registered", None)` 的逻辑，关联真实部署步骤终态；
   - `modules/queries/overview.py`：复用 `modules/delivery/environment_state.py` 的服务来源与数据库迁移核对，不再跳过校验直接亮绿灯；
   - `modules/queries/releases.py`：复用 `modules/releases/validity.py` 的验收依据与制品摘要核验，保证列表页与部署预检结果一致；
   - `modules/queries/delivery_progress.py`：与 `task_stage.py` 共用错误码和等待态分类表，消除 `agent_rework_suggested` 矛盾；
   - `modules/queries/inbox.py`：消除 `_collect_delivery_sections` 与 `_collect_incident_actions` 的循环单查（N+1），补齐显式截断提示或分页，先限定活跃任务 ID 再聚合事件；
   - `modules/queries/deployments.py`：按 `status` 过滤时下推数据库查询并分页，不再全量拉入内存切片。
2. **修复运维逻辑缺陷并消除字符串传语义**：
   - 修复 `modules/operations/remediation.py:1194-1208`：当数据库或初始化服务禁止自动重启时，按 `_choose_action` 的 `("restart", "rollback", "repair")` 降级链继续检查是否可回滚或发起修复，不再直接停手告警；
   - 修复 `modules/operations/notifications.py` 复用 `last_detail` 导致首次发送失败重试后丢失原始停止摘要的问题，拆分为独立列；
   - 在 `autopilot_jobs`、唤醒触发和通知表中改为显式结构化字段（动作类型列、关联对象 ID 列、抑制原因枚举列），停止靠切分 `dedupe_key`、`trigger_id` 前缀（`obs-`/`cap-`/`cfg-`/`emg-`/`restore-`）、`event_id` 后缀（`-unlocked`/`-intent`/`-result`）或匹配中文文案传业务语义。
3. **补齐核心数据库索引与热点列**：
   - `event_log` 新增 `(project_id, aggregate_kind, aggregate_id, created_at)` 与 `(project_id, event_type, created_at)` 索引；
   - `evidence_logs` 与 `evidence_metrics` 新增以 `at` 开头的索引，消除每 5 秒全表扫 `DELETE`；
   - `project_deliveries` 新增 `binding_ids` GIN 索引和 `(project_id, created_at)` 索引；
   - `commands` 新增 `(project_id, resource_kind, resource_id, created_at)` 索引；
   - 将 SQL 中高频按 JSONB 路径查询的字段（如 `deployment_plans` 的 `config_revision_id`、`commands` 的 `release_id`）提升为显式带索引列，建立统一仓储解码辅助层，摆脱硬编码 JSON 路径字符串。
4. **修顺连接池、行锁热点与数据清理**：
   - `modules/delivery/remote_http.py` 拆出独立于 `DBOSClient` 的业务连接池，不再把全远端通道服务挤在 `control=1` 单连接上；
   - 依据 4 核 8G 整机预算配平 `database/connection.py` 各池容量和 `infra/runtime/compose.yaml` 的 PostgreSQL `max_connections`、`shared_buffers` 与内存限额；
   - `modules/delivery/waking.py` 增加等待状态过滤，只扫活跃等待中的交付，并把只读校验（`check_release_validity`、策略解析、计划读取）移出 `environment_bindings` 与 `resource_pools` 行锁事务；
   - `modules/sync/application.py` 将 `outbox` 搬运写操作与客户端只读 SSE `poll` 拆开，禁止多窗口唤醒时串行争抢 `sync_streams` 排他行锁；
   - 为 `services/hub-worker/runtime.py` 的 DBOS 配置历史工作流定期清理；
   - 新增可配置保留窗口清理任务，定期清理 `delivery_target_observations`、`probe_samples`、`delivery_remote_samples`、`agent_run_stream_chunks`、已分发 `outbox`、超期 `sync_dispatch_events` 与 `notification_attempts`。

#### 2. 直接删除的旧代码与兼容判断
- 删除 `_task_stage_batch.py`、`overview.py`、`deliveries.py`、`releases.py`、`inbox.py` 中重复抄写的简配判定函数与重复文案映射 `_INBOX_REMEDIATION_REASONS`；
- 删除 `modules/operations/sampling.py` 中的 `_ensure_missing_schedules` 历史补齐扫描、`inspect.signature(evaluate)` 运行时反射判断，以及 `internal_jobs`/`external_jobs`/`external_job`/`record_internal` 兼容包装器；
- 删除 `modules/operations/workflows.py` 中的 `inspect.signature` 反射兼容判断；
- 删除 `modules/operations/notifications.py` 中的 `_can_update_suppression_reason` 查系统表判断和靠中文文案反推枚举的 `_infer_suppression_reason`；
- 删除 `modules/operations/repair_live.py` 中与 `environment_state.py` 重复的来源校验和死容错分支；
- 删除全仓通过解析 `dedupe_key` / `trigger_id` 字符串前缀驱动分支的逻辑。

#### 3. 同步更新的文档与契约
- 若接口响应结构变更，立即刷新 `packages/contracts/openapi/hub.json`；
- 同步修准 `docs/design/02-execution-recovery.md`（统一 10 队列描述）、`docs/development/hub.md`（索引、连接池、保留窗口清理）、`docs/development/operations.md` 和 `PROJECT_PROGRESS.md`。

#### 4. 验证方式
- 新增 `tests/integration/queries/consistency.py` 强验证列表/概览/待办与详情状态 100% 一致；
- 新增 `tests/integration/operations/retention.py` 验证 DBOS 系统表与高频业务表按窗口清理；
- 对 `event_log`、`evidence_logs`、`project_deliveries`、`commands` 关键查询跑 `EXPLAIN ANALYZE` 确认全部走索引；
- 跑通 `tests.contracts.public_openapi` 及数据库、同步、查询、交付、运维集成测试。

---

### 步骤二：打顺 Agent 内循环与多 Agent 协作，用真实 LLM 首轮跑通开发闭环

**目标**：拆掉给模型套上的过度工具摩擦，顺畅支持单/多 Agent 实战，并第一时间用 `school-docs/key.json` 跑真实 LLM 验证。

#### 1. 代码改动清单
1. **恢复只读并发并简化文件编辑**：
   - `modules/tool_gateway/gateway.py`：仅对有副作用的写/提交/沙箱工具保持串行，取消只读工具的 `sequential=True`，让单轮最多 8 个只读调用真正并发；
   - 简化 `packages/contracts/agent/workspace_edits.py` 和 `modules/agent_runtime/workspace_edits.py`：去掉模型侧必填的 `expected_workspace_revision`、`expected_write_generation`、`expected_manifest_digest`（以及改/删必填的 `expected_file_digest`），由服务端在提交锁内自动核对工作区状态、权限和路径范围；
   - 单文件增删改改为同步落盘并直接返回编辑结果、变更行数和最新摘要，不再每改一个文件就走 DBOS 异步入队 -> `await_operation` -> `CallDeferred` 断轮重启 `AgentRun`；构建、开发环境准备、正式容器验收等真正耗时动作继续保持异步；
   - 抽公共函数统一工具幂等回查，替代四处复制的 `commands.c.idempotency_key.startswith(prefix)`。
2. **报错带回现场线索**：
   - 改造 `workspace_edits.py`、`workspace_tools.py`、`workspace_sandbox.py`、`workspace_builds.py` 与 `code_editing.py`：
     - `workspace_patch_no_match` 返回具体失配的 hunk 序号与目标文件邻近行片段；
     - 路径、版本或命令校验拒绝时返回具体原因和当前状态摘要，避免模型盲猜触发 `max_no_progress_calls` 熔断。
3. **改进上下文压缩、提示词与开发沙箱**：
   - 改造 `modules/agent_runtime/compaction.py`：保留关键任务目标、已改文件、最近报错与核心发现摘要，不再一超 256 KiB 就机械删空工具返回正文；
   - 精简 `modules/agent_runtime/context.py`：统一语言风格，压缩内部审计元数据与免责声明，把上下文留给任务目标、仓库结构和清晰的工具用法；
   - 调整 `packages/contracts/agent/workspace_sandbox.py` 与开发环境文件同步：在断网、非 root、无密钥、资源限额隔离前提下允许常规测试与调试命令；代码改动后支持增量同步进现有开发容器，减少不必要的整环境销毁重建。
4. **补齐多 Agent 开发中途的公共接口轻量协同**：
   - 在 `modules/collaboration/` 与 `modules/agent_runtime/` 中新增结构化接口变更提案能力：当某个开发者发现跨模块公共类型/接口/路由需要修改时，可向 Coordinator 提交变更提案，由 Coordinator 轻量复核并增量更新共享契约与受影响工作项的可写范围，避免整轮挂起死等或拖到合并冲突再整批返工。
5. **真实 LLM 首轮跑通调优**：
   - 从本地 `school-docs/key.json` 读取 `url`、`key`、`model`，通过 Hub 模型配置加密接口录入并跑通 `/test` 连通性探测；
   - 在真实代码样例上用 `deepseek-flash` 跑完至少 1 次单 Agent 与 1 次双 Agent 协作闭环（读代码 → 改代码 → 自测 → 纠错 → 候选 → 验收），针对真实暴露的 Prompt、工具失败或超时问题当场修正。

#### 2. 直接删除的旧代码与兼容判断
- 直接升级并替换旧的 `WorkspaceEditRequest` 契约与旧工具协议，不留新旧双协议共存；
- 删除旧的异步单文件编辑等待分支，以及 `workspace_edits.py`/`operations.py`/`workspace_environment.py`/`workspace_builds.py` 四处重复粘贴的幂等回查代码；
- 同步改写 `tests/fixtures/agent_mock.py` 与所有 Agent 测试调用新契约，不留旧参数适配层。

#### 3. 同步更新的文档与契约
- 同步更新 `docs/development/agent-runtime.md`、`docs/design/01-domain-collaboration.md`、`packages/contracts/README.md`、`packages/contracts/openapi/hub.json` 和 `PROJECT_PROGRESS.md`。

#### 4. 验证方式
- 跑通 `tests.contracts.rules`、`tests.contracts.public_openapi` 及全部 `tests.integration.collaboration.*`、`tests.integration.tool_gateway.web_tools`；
- 产出真实 LLM（读取 `school-docs/key.json`）首轮实战统计（总轮数、编辑成功率、报错恢复率、耗时、真实费用）。

---

### 步骤三：清掉实验机硬编码，打通三端真实部署并跑通首轮真联调

**目标**：尽早把 `10.8.0.88`（Hub + Runner）、`10.8.0.4`（Remote Agent）和本机 Windows Desktop 真正连起来跑通一轮，用真实操作体感指导后面两步的前后端深度治理。

#### 1. 代码改动清单
1. **清理实验机硬编码并补齐标准 HTTPS 接入模板**：
   - 改造 `scripts/stack/node_connect.py`、`node_tools.py`、`runtime_io.py`、`cli.py`：目录、端口、运行 UID/GID、节点地址全部参数化，去掉无头目标机安装 `microsoft-edge` 的强制要求；
   - 在 `infra/runtime/` 新增标准 HTTPS 反向代理配置模板（Nginx 或 Caddy），对接 `hub-api` 本地端口/UDS，使本机 Windows Desktop 可经 HTTPS 接入 `10.8.0.88`；
   - 补齐 `L2`/`L3` 档位下 `ResourceHost` 的自动配置生成与启停管理，不再让使用者手搓 JSON。
2. **首次三端部署与端到端真联调**：
   - **Hub 服务器（`root@10.8.0.88`，私钥 `E:\文件\id_ed25519`）**：部署最新代码、初始化 PostgreSQL 16、配置 `0600` 加密主密钥文件、拉起 Hub API + HTTPS 反代 + Hub Worker + Dev Runner（含 ResourceHost）+ `/runner/v1` 与 `/remote/v1` 通道；
   - **远端目标节点（`root@10.8.0.4`，私钥 `E:\文件\id_ed25519_10_8_0_4`）**：使用清理后的节点引导流程安装并注册 Remote Agent，核对向 `10.8.0.88` 的心跳、容器构建部署与探针上报；
   - **本机 Windows Desktop**：启动原生 Tauri 窗口接入 `10.8.0.88`，读取 `school-docs/key.json` 录入真实 LLM 模型配置，全程用界面走一遍真实项目开发 → 预览人测 → 合入发布 → 部署到 `10.8.0.4` → 造故障触发告警与线上修复；
   - 记录这次真窗口操作中遇到的每处卡顿、理解障碍和报错，作为步骤五前端 UX 重塑的直接输入。

#### 2. 直接删除的旧代码与兼容判断
- 删除 `node_connect.py`、`node_tools.py` 中 `^/var/lib/chp4-[0-9a-f]{12}$` 正则、`P4_SFTP_*` 与 `P4_NODE_TOOLS` 环境变量读取、写死 UID/GID `58537` 以及强制检查 `microsoft-edge` 的代码；
- 删除 `runtime_io.py` 中 `demo-full` 与 `19082` 私有演示硬编码；
- 删除过时的 `0444` 权限降级兼容描述。

#### 3. 同步更新的文档与契约
- 同步更新 `README.md`、`docs/development/hub.md`、`docs/development/remote-agent.md`、`docs/development/independent-runner.md`、`PROJECT_PROGRESS.md`。

#### 4. 验证方式
- `10.8.0.88` + `10.8.0.4` + 本机原生 Desktop 首轮全链路跑通并留存操作反馈清单；
- 在实机环境验证 CI 静态检查与 `tests.e2e.*` 可运行性。

---

### 步骤四：根治后端架构债、补齐增量迁移与非 HTTP Worker 支持

**目标**：彻底解决后端双向循环依赖、反向导入、跨域乱写、千行大文件、内部多层乐观锁以及平台无法增量升级的问题，同时补齐未决能力 `O-05`。

#### 1. 代码改动清单
1. **彻底理清模块边界与依赖方向**：
   - 拔掉 `modules/` 下全部 30 处 `import_module("services.dev-runner.* / remote-agent.* / hub-worker.*")`：将裸库读取、工程配置解析、校验规则等共享逻辑下沉到 `modules/` 或 `packages/`，让 `services/*` 只单向依赖 `modules/` 和 `packages/`；
   - 收口 25 处跨域直接写他域表的语句（如 `collaboration` 直改 `agent_sessions`、`delivery/operations/releases` 直写 `project_deliveries`、`workspaces` 直改 `verification_dependencies`），统一调用负责模块的写方法；
   - 清除全部 42 处跨域导入 `_` 私有函数（重点清理 `preview_environments.py`、`repair_live.py`、`agent_runtime/verification.py`、`development_workflow.py`）；
   - 解开 `modules/` 内部 56 对双向循环依赖（优先拆解重度互锁对：`agent_runtime <-> collaboration`、`collaboration <-> integration`、`delivery <-> operations`、`delivery <-> releases`、`delivery <-> maintenance`），抽公共读接口/事件接口使领域依赖有向清晰。
2. **拆分全部后端超千行巨型文件与超长函数（按业务职责，不搞机械切行）**：
   - 运维模块拆分：`sampling.py`（1,912 行 → 调度/入库/视图）、`notifications.py`（1,597 行 → 入队/投递回查/视图）、`remediation.py`（1,489 行 → 现场读取/决策/执行收尾）、`webhook.py`（1,237 行 → 渠道适配/传输校验）；
   - 交付、发布与运行时模块拆分：`modules/delivery/compose.py`（1,579 行）、`deployment_prepare.py`（1,517 行，含 376 行 `analyze_config_compatibility`）、`deployment_planning.py`（1,266 行）、`autopilot_handlers.py`（1,030 行）、`modules/releases/validation.py`（1,296 行）、`modules/agent_runtime/sdk.py`（1,216 行 → 传输计费/协议适配/重试循环）；
   - 拆清巨型函数：`environment_state.py:resolve_environment_runtime`（410 行）和 `rollback.py:create_rollback_plan`（395 行）。
3. **收敛内部命令层的多重乐观锁参数**：
   - 梳理 `modules/integration/autopilot_handlers.py`（如销毁沙箱传 9 个版本/摘要字段）及协作/交付命令层，把层层搬运的 6～9 个 `expected_*` 版本参数收敛为精简前置条件或由服务端事务锁内统一校验。
4. **建立平台数据库增量迁移机制**：
   - 保留整理完毕的当前初装基线，后续任何数据库结构变动统一编写标准 Alembic 顺序迁移脚本（支持 `upgrade` 平滑升级与版本核对），不再改表就清库重装。
5. **补齐持久队列与非 HTTP Worker 编排支持（对应原 `O-05`）**：
   - 先敲定非 HTTP Worker 的健康/就绪探针、在途消息排空与停机交接规则并更新对应设计文档；
   - 按新规则接入 `modules/delivery/compose.py`、`deployment_prepare.py` 与 `services/remote-agent/`，补齐独立集成测试。

#### 2. 直接删除的旧代码与兼容判断
- 删除 `modules/` 下全部 30 处 `import_module("services.*")` 动态绕路调用；
- 删除全部 42 处跨域导入 `_` 私有符号的语句和 25 处跨域直写他域表的语句；
- 删除拆分前被替代的旧巨型聚合函数和多余的多重乐观锁参数搬运代码；
- 删除“开发阶段仅支持空库重装、不提供迁移升级”的旧限制逻辑与提示。

#### 3. 同步更新的文档与契约
- 在 `.github/workflows/check.yml` 接入架构约束自动检查：禁止 `modules/` 静态或动态导入 `services/`、禁止跨域导入 `_` 私有符号、禁止跨域直接写他域表、禁止新增业务域双向循环依赖；
- 同步更新 `docs/design/03-delivery-runtime.md`、`docs/design/04-deployment-operations.md`、`docs/development/hub.md`、`docs/development/delivery.md`、`docs/development/operations.md`、`PROJECT_PLAN.md`、`PROJECT_PROGRESS.md` 及 OpenAPI 快照。

#### 4. 验证方式
- 新增架构依赖静态校验脚本并全绿通过；
- 在隔离数据库和 `10.8.0.88` 上验证“旧版数据 → Alembic 增量迁移升级 → 原有项目与任务完好无损”；
- 跑通全套后端契约校验与领域集成测试（含非 HTTP Worker 编排专项测试）。

---

### 步骤五：重塑桌面端架构、双层 UX、自动化测试与修复全部 Rust 缺陷

**目标**：根治 Desktop 手抄契约漂移、Rust 原生层缺陷、硬编码猜刷新域、组件过度臃肿、零前端自动化测试以及“表层克制、深层爆表”的交互断层，补齐顺手登录与正式安装包。

#### 1. 代码改动清单
1. **全量 OpenAPI 驱动 TS 类型与 Rust 路由白名单**：
   - 编写全量生成脚本 `apps/desktop/scripts/generate-hub-contract.mjs`，从 `packages/contracts/openapi/hub.json` 生成**全部** Hub 接口 TS 类型和 Rust 路由/查询参数白名单模块，接入 CI 强校验；
   - 后端同步事件（`sync-r1`）直接下发受影响的查询域标签（`affected_domains`），前端 `apps/desktop/src/lib/syncDomains.ts` 按后端声明直接精准失效刷新，告别硬编码 12 组集合与 `path.includes(...)` 盲猜。
2. **修复 Rust 原生层全部 6 个已定位缺陷**：
   - 统一生成的路由白名单与 `bridge.rs` 的 `validate()` 方法放行规则，彻底修复 `DELETE /api/projects/{p}/registry-credentials/{id}` 前后矛盾；
   - `apps/desktop/src-tauri/src/main.rs` 主窗口销毁时同步调用 `preview::close_all(app)` 清理隔离预览窗口与临时目录；
   - `apps/desktop/src-tauri/src/journal.rs` 改为复用的持久连接并移入阻塞线程池，不再每次请求重开同步 SQLite 阻塞 Tokio；
   - `apps/desktop/src-tauri/src/bridge.rs` 改为读取后端统一返回的显式命令确认字段/头，替代猜测响应体字段名的 `registered_command_id`；
   - `apps/desktop/src-tauri/src/stream.rs` 所有 SSE 流统一复用同一套带单测的解析器；
   - 收紧 `apps/desktop/src-tauri/src/preview.rs` 的跨站 OAuth 放行条件，封堵预览页借 `/auth/` 路径向任意外域外泄数据的通道。
3. **引入轻量前端基础并全面拆清大文件**：
   - 为 `apps/desktop` 梳理清晰的路由、请求缓存与样式设计 token，拆分 6,756 行大 CSS 和满屏内联样式；
   - 后端错误响应统一携带清晰中文说明与结构化排障提示，大幅削减 `apps/desktop/src/lib/status.ts` 硬编码的 534 个错误码字典；
   - 拆清全部 **10 个超千行组件/模块**及高频超 400 行文件：`IncidentDetailPane.tsx`、`AgentRunLiveStream.tsx`、`AgentSpecialistAndRework.tsx`、`MissingConfigForm.tsx`、`useHub.ts`、`EnvironmentSecretsPanel.tsx`、`NotificationPolicy.tsx`、`EnvironmentProbes.tsx`、`SourceImportSelector.tsx`、`BackupViewer.tsx`，按“数据请求 hook / 纯展示视图 / 弹窗表单”职责分离。
4. **重塑“极简主干 + 专家运维”双层 UX，补齐登录与安装包**：
   - **默认主干路径（面向任务意图）**：补齐顺手的账号密码登录或安全配对流程（不再要求用户去 Linux 敲 CLI 并手拷 `0600` 令牌文件）；用户日常仅围绕「建项目 → 提需求 → 单一交付进度卡（看进度、预览人测、补配置、批准上线、一键修复故障）」操作，首次接入远端节点提供自动探测和合理默认配置，不把 `Release` 校验、配置修订 `rX`、`loopback_ext4`、19443 隧道参数和 6 个并排运维 Tab 强行抛在默认主路上；
   - **专家运维入口（完整保留全部专业能力）**：环境 6 Tab 运维控制台、逐服务混合版本对比、审查/返工底层证据、通知送达核对、回滚、加密备份还原与本机应急管理统一收入清晰隔离的「环境运维 / 专家详情」视图；
   - 开启 `apps/desktop/src-tauri/tauri.conf.json` 的打包开关并完成 Windows 正式安装包构建与干净环境安装测试。
5. **建立前端自动化测试并接入 CI**：
   - 为 `apps/desktop` 接入轻量前端测试框架（Vitest + Testing Library），覆盖同步域失效、游标分页、核心表单校验、主干交付进度视图与关键组件交互，把前端单测和组件测试写入 `.github/workflows/check.yml`。

#### 2. 直接删除的旧代码与兼容判断
- 删除 `apps/desktop/src/types.ts` 中全部与 OpenAPI 重复的 200+ 手写接口类型及失效字段（如 `ProjectServiceSpec` 残留字段）；
- 删除旧脚本 `generate-agent-contract.mjs` 及局部产物 `agent-contract.generated.ts`；
- 删除 `security.rs` 中手抄的静态路由表和 17 个手写参数解析器、`bridge.rs` 的响应体猜测代码、`stream.rs` 重复的 `consume_service_logs`；
- 删除 `syncDomains.ts` 中硬编码的 12 组 `aggregate_kind` 猜域集合和 `path.includes(...)` 路由匹配；
- 删除 `status.ts` 中改由后端下发的静态错误码映射。

#### 3. 同步更新的文档与契约
- 同步更新 `.github/workflows/check.yml`（全量 TS/Rust 生成校验 + 前端自动化测试）、`docs/development/desktop.md`、`docs/development/checks.md`、`docs/development/hub.md`（登录与 `sync-r1` 影响域字段）、`packages/contracts/openapi/hub.json` 和 `PROJECT_PROGRESS.md`。

#### 4. 验证方式
- Windows 本机跑通全量契约生成 `--check`、前端自动化测试、`npm.cmd --prefix apps/desktop run build`、`cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline` 和正式安装包构建；
- 用新构建的正式安装包在本机 Windows 连接 `10.8.0.88`，复测所有主干页面与专家运维视图。

---

### 步骤六：文档单一来源瘦身、CI 防漂移与全量跨机实测（补齐 `O-02～O-06`）

**目标**：把 59 万字多处重复的文档压紧防漂移，同时在 `10.8.0.88` + `10.8.0.4` + 本机 Windows 上跑齐全部真实场景和原 `PROJECT_PLAN.md` 的所有未决实测。

#### 1. 文档瘦身与 CI 防漂移
- 按“单一来源”精简重复文档：软件版本、协议版本、队列清单、表与索引数、支持矩阵状态只保留权威出处，其他文档改为链接引用，删除多处重复抄写；
- 在 `tests/contracts/` 新增文档事实一致性自动检查并接入 `.github/workflows/check.yml`：
  - 校验文档中出现的协议版本、队列数量、软件版本与代码一致；
  - 扫描全仓代码、脚本与现行手册，拦截任何残留或新增的阶段化标记（如 `p0`/`p1`/`chp4`/`P4_SFTP_*` 等）。

#### 2. 全量真实跨机与产品级实测（覆盖 `O-02`、`O-03`、`O-04`、`O-06` 与 `tests.e2e`）
- **`O-02`（跨机构建中断与断网核对）**：在 `10.8.0.88` + `10.8.0.4` 上实测容器构建中途强杀/重启 Runner 或切断网络，核验原操作查询、资源账本对账与残留容器/磁盘清理；
- **`O-03`（HTTPS/TLS 与预览隔离实测）**：在 `10.8.0.88` 启用 HTTPS 与正式/内网受信任证书体系，实测 Desktop 隔离预览窗口票据兑换、外域拦截、撤销权限与代理确认断开；
- **`O-04`（多真实账号分工、生产通知渠道与真实账单）**：创建两个真实账号分别承担开发与审批角色完成独立审批，接入真实通知渠道测试告警送达/确认/升级，并核对 `school-docs/key.json` 对应真实模型的计算费用与实际调用账单；
- **`O-06`（本机应急模式与备份保护）**：在 `10.8.0.4` 实测管理员本机手动触发应急模式、停写盘点、断网重连核对、双向交还控制权，以及加密离线备份与异库/原地还原；
- **重跑通用多栈矩阵**：在现行代码基线上完整重跑全部 `tests.e2e.*`（静态应用、Go 多服务、Node 全栈、含 Worker 与定时任务的多服务应用），用最新实测记录替换过时的旧记录。

#### 3. 直接删除的旧代码与旧文档
- 清理已过时的旧重构过程草稿、重复的阶段记录副本以及不再有效的旧验收结论。

#### 4. 同步更新的文档与契约
- 同步更新 `PROJECT_PLAN.md`（清零已实测完成的未决项）、`docs/acceptance/support-matrix.md`、`docs/acceptance/universal-dev.md` 及新增的跨机实测验收记录、`PROJECT_PROGRESS.md`。

---

### 步骤七：正式真实 LLM 对照实验、24 小时容量压测与最终收口

**目标**：在全部代码、数据库与部署完全定型稳定后，产出可复算、可答辩的权威实验数据并完成最终交付核对。

#### 1. 真实 LLM 单 Agent vs 多 Agent 与版本化证据对照实验
- 统一读取本地 `school-docs/key.json`（`url`、`key`、`model`）所配真实模型，在相同预算和独立验收脚本下，冻结 3 类真实软件任务：
  1. 简单单页/轻量应用；
  2. 带登录与数据库的完整全栈 Web 应用；
  3. 已有代码库的跨模块多服务功能改造。
- 每类任务分别跑单 Agent 与多 Agent 协作，同时记录版本化输入与证据规则拦截错误解锁、过期验收和无效返工的完整事件轨迹；
- 留存原始可复算数据集：完成率、首轮验收通过率、总耗时、Token 用量与真实费用、返工次数、合并冲突次数、人工介入次数；结果按实测如实披露。

#### 2. 24 小时 4 核 8G 双机混合负载容量压测
- 在 `10.8.0.88`（Hub + Runner）与 `10.8.0.4`（Remote Agent）上连续运行 24 小时混合负载（含周期探针、观测上报、真实开发/构建/部署、故障注入与自动修复）；
- 采集并保存：CPU/内存/磁盘峰值曲线、PostgreSQL 活跃连接与慢查询统计、DBOS 系统表与高频观测表在定期清理下的行数稳态曲线、队列延迟、唤醒耗时以及残留容器和磁盘回收结果。

#### 3. 最终全仓收口核对
- Linux 侧跑完 `.github/workflows/check.yml` 全部项（含架构边界、文档防漂移、阶段标记拦截、OpenAPI 与前端测试）及核心集成/端到端测试；
- Windows 本机跑完 Desktop 契约校验、前端测试与构建、Rust 单测与正式安装包核验；
- 核对 `git status`：确认 `school-docs/key.json`、`.env`、私钥与运行备份均未进入 Git 跟踪；
- 同步落盘最终版 `PROJECT_PLAN.md`、`PROJECT_PROGRESS.md`、`docs/acceptance/support-matrix.md`、两份正式实验报告及答辩演示脚本。
