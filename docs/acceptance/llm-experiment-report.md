# CloudHelm 真实 LLM 协作、版本化证据与 Prompt 缓存对照实验报告

本报告依据[实施、验收与评估设计（D06）](../design/06-implementation-validation.md#11-多-agent-与版本化证据实验设计)，记录 2026-12-28 在本地隔离环境中基于真实大语言模型（`deepseek-flash`）与真实 CloudHelm 控制面引擎完成的三组对照实验，包括单 Agent 与多 Agent 协作实跑对照、版本化输入与证据规则拦截对照，以及 Prompt 缓存辅助对照。

所有实验结果均来自实际执行并保留原始可复算数据集，不剔除超预算或失败样本。实测中同时定位了一项真实控制面缺陷（[sse_parser.py](../../modules/agent_runtime/sse_parser.py#L88-L106) 对 OpenAI Responses 兼容网关 `usage` 的协议误判），本报告按平台实际落库数据与供应商原始用量数据双轨如实呈现，实验原始数据保持冻结不改，并在收口阶段完成了对应源码修复与回归验证。

## 1. 实验配置与冻结包摘要

实验前已将协议、任务需求、预算上限、独立验收脚本摘要与指标定义冻结至 [experiment_package.json](datasets/llm-evaluation/experiment_package.json)（协议版本 `exp-r2`，冻结日期 `2026-12-28`，业务日期时区 `Asia/Shanghai`，事件时间戳为 UTC）。

| 配置项 | 实际冻结取值 |
|---|---|
| 模型与协议 | `deepseek-flash`，`openai_responses` 流式接口，端点域名 `https://s2a.chacewebsite.cn` |
| 凭据管理 | 启动时仅在内存中读取本地忽略文件，经 Hub 加密模型配置接口写入，不进入任何日志、报告或数据集 |
| 窗口与上限 | 登记上下文窗口 `128,000` tokens，单次最大输出 `16,384` tokens，单会话续跑上限 `12` 轮 |
| 十进制定价表 | 币种 USD，单位 `1,000,000` tokens；未命中输入 `0.27`、缓存命中输入 `0.07`、缓存写入 `0.27`、输出 `1.10`；精度 `1e-12`（`ROUND_CEILING`） |
| 分档预算与超时 | `T1`：`$0.50` / `360s`；`T2`：`$0.80` / `480s`；`T3`：`$0.60` / `360s`（同任务单/多 Agent 严格一致） |
| 运行与隔离环境 | 本地 WSL `Ubuntu-24.04` 独占临时 PostgreSQL 16 容器 + 隔离 Hub API / 单 DBOS Worker（开启 `experimental_parallel_models`）+ 独立本地 Git 仓库与工作区，全程未触碰 `10.8.0.88` 与 `10.8.0.4` |
| 失败与截尾规则 | 预算耗尽、超时、验收不通过或协议异常均计入总分母，不挑样本重跑替换；未知费用保留为 `null` 单独计数 |

### 1.1 三类真实软件任务与外部独立验收资产

三份独立验收脚本保存在被测仓库之外，Agent 在执行期间无法读取或修改验收入口与断言。运行前后均已核对脚本 SHA-256 摘要：

| 任务编号 | 任务类型与基础工程 | 核心改造内容 | 独立验收脚本与 SHA-256 | 验收检查项（每任务 4 项） |
|---|---|---|---|---|
| `T1` | 轻量单页静态站（`examples/static-site`） | 升级至第二版，新增 `spots` 观测点数组与 `filterSpots` 纯函数、暗空等级筛选控件及实时列表联动 | [verify_t1_static_site.py](datasets/llm-evaluation/verifiers/verify_t1_static_site.py)<br>`sha256:80a29509027c5b05f22a9e03a36598d28a80177f37dd3907e2271d60b2fccd04` | `t1.build_and_http`、`t1.content_and_dom`、`t1.edition_module`、`t1.app_logic` |
| `T2` | 带登录与数据库的全栈 Web 应用（`examples/standalone-project`） | 新增 `0003_add_users_and_note_owner` 线性 Alembic 迁移、PBKDF2+HMAC Bearer 鉴权（注册/登录/`/me`/跨用户隔离）、便签 `pinned` 置顶排序及 React 前端登录置顶联动 | [verify_t2_fullstack_notes.py](datasets/llm-evaluation/verifiers/verify_t2_fullstack_notes.py)<br>`sha256:aab7c6e02e3e34b74216c4ea64ebd5c4218aca1f6d4367cb8ad34c025ce2c25b` | `t2.alembic_linear_migration`、`t2.auth_and_isolation`、`t2.notes_pinned_and_persistence`、`t2.frontend_build_and_contract` |
| `T3` | 跨模块多服务改造（`examples/node-pair`） | 双服务升级至 `v2`，API 新增公告项 CRUD 与筛选校验并回传 `X-Request-Id`，Web 新增跨服务代理透传与聚合接口 `GET /api/summary` | [verify_t3_node_pair.py](datasets/llm-evaluation/verifiers/verify_t3_node_pair.py)<br>`sha256:81185e5f694cb58c3c41946a9f84926ac2dee52dafae351279b7cb42f2b1d75c` | `t3.services_health`、`t3.api_crud_and_validation`、`t3.web_proxy_and_trace`、`t3.cross_service_summary` |

### 1.2 实验前两项夹具校准说明

在正式冻结 `exp-r2` 之前，有两次实验前试跑暴露了测试夹具与示例环境预配问题，修复后未触及任何业务源码，且这两笔试跑消耗均在第 6 节费用总账中单独披露：

1. **轻量 DOM 测试桩修复（`exp-r1` → `exp-r2`）**：初版 `verify_t1_static_site.py` 的 Node 侧 DOM 测试桩在清空 `innerHTML` 或 `textContent` 时未同步清空 `children` 数组，导致正常浏览器筛选代码在重绘列表时误判重复节点。修复测试桩并做正负向自检后重新冻结脚本摘要。
2. **T2 隔离仓库 Compose 预配对齐**：`examples/standalone-project/compose.yaml` 为本地直接演示同时保留了 `image` 与 `build` 字段，且位于任务保护路径内，导致 CloudHelm 预构建检查报 `image_source_conflict`。因此在实验执行器初始化 T2 临时测试仓库时按 `cloudhelm.compose-r3` 规范预配隔离副本（不修改仓库原文件），并通过 `definition_for_candidate` 确认 T1～T3 全部通过预构建检查。

---

## 2. 实验 1：真实 LLM 单 Agent 与多 Agent 协作对照

实验 1 在相同模型、相同独立验收脚本与同任务一致预算下，对 `T1`、`T2`、`T3` 各运行 1 次单 Agent（`single`）与 1 次多 Agent 协作（`multi`），共 6 组真实端到端执行。原始逐请求数据与验收明细保存于 [delivery_runs.json](datasets/llm-evaluation/delivery_runs.json)。

### 2.1 六组实跑核心数据对照表

由于实测定位到 [sse_parser.py](../../modules/agent_runtime/sse_parser.py#L88-L96) 会对命中缓存的响应重复叠加一次 `cached_input_tokens`（详见第 5 节），下表同时给出**平台数据库实测账面值**与**按供应商原始 `usage` 语义精确核对值**（单笔原始输入等于解析输入减去缓存输入，100% 无损可逆）：

| 运行编号 | 实际终态 | 独立验收（首轮） | 总耗时（s） | Run 数（角色分布） | 模型请求数 | 工具调用总数 | 只读并发峰值 | 编辑成功 / 失败 | 报错恢复 | 原始输入 Tokens | 缓存命中 Tokens | 真实缓存命中率 | 输出 Tokens | 平台账面已知费用（USD） | 未知费用笔数 | 供应商原始用量费用（USD） | 返工 / 合并冲突 / 接口提案 / 人工介入 |
|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `T1-single` | `completed` | 通过（4/4，是） | 57.17 | 2（Dev×2） | 11 | 15 | 1 | 3 / 0 | 1 | 151,998 | 135,424 | 89.10% | 2,896 | $0.053705 | 0 | $0.017140 | 0 / 0 / 0 / 0 |
| `T1-multi` | `completed` | 通过（4/4，是） | 162.92 | 5（Coord×1, Dev×4） | 23 | 31 | 1 | 3 / 0 | 2 | 367,454 | 271,744 | 73.95% | 7,806 | $0.126821 | 0 | $0.053450 | 0 / 0 / 0 / 0 |
| `T2-single` | `completed` | 通过（4/4，是） | 354.92 | 2（Dev×2） | 49 | 70 | 1 | 17 / 3 | 5 | 2,649,262 | 2,318,720 | 87.52% | 24,086 | $0.548486 | 14 | $0.278051 | 0 / 0 / 0 / 0 |
| `T2-multi` | `budget_exhausted` | 未进入验收（否） | 278.18 | 7（Coord×1, Dev×6） | 63 | 117 | 4 | 12 / 4 | 9 | 2,237,567 | 1,499,136 | 67.00% | 34,229 | $0.746735 | 0 | $0.341968 | 0 / 0 / 0 / 0 |
| `T3-single` | `completed` | 通过（4/4，是） | 96.38 | 2（Dev×2） | 16 | 26 | 1 | 4 / 2 | 2 | 349,980 | 263,680 | 75.34% | 6,461 | $0.120059 | 0 | $0.048866 | 0 / 0 / 0 / 0 |
| `T3-multi` | `completed` | 通过（4/4，是） | 158.93 | 5（Coord×1, Dev×4） | 28 | 49 | 2 | 4 / 4 | 5 | 531,680 | 461,056 | 86.72% | 12,274 | $0.189329 | 0 | $0.064844 | 0 / 0 / 0 / 0 |

说明：
- 全部 6 组的 `usage` 覆盖率均为 `100.0%`（190/190 笔请求均收到完整 token 用量）；平台计费覆盖率在 `T1-single`、`T1-multi`、`T2-multi`、`T3-single`、`T3-multi` 均为 `100.0%`，在 `T2-single` 为 `71.43%`（35/49），手工十进制复算与数据库已落账金额误差全部为 `0`。
- `T2-multi` 在并行开发过程中实际发生了 1 次 Agent 间协作消息发送（`agent_message_count = 1`，`message.send` + `message.process`），但 6 组运行均未触发跨模块接口变更提案（`interface_proposal_count = 0`），也未出现合并冲突或返工。

### 2.2 按协作模式汇总对比

| 汇总指标 | 单 Agent 模式（`single`） | 多 Agent 协作模式（`multi`） |
|---|---:|---:|
| 已启动任务数 | 3 | 3 |
| 独立验收通过并完成数 / 完成率 | 3 / 3（100.0%） | 2 / 3（66.7%） |
| 首轮验收通过率 | 3 / 3（100.0%） | 2 / 3（66.7%） |
| 平均墙钟耗时（s） | 169.49 | 200.01 |
| 总模型请求数 | 76 | 114 |
| 总原始输入 Tokens / 缓存命中 Tokens | 3,151,240 / 2,717,824 | 3,136,701 / 2,231,936 |
| 汇总真实缓存命中率 | 86.25% | 71.16% |
| 总输出 Tokens | 33,443 | 54,309 |
| 平台账面已知总费用（USD） | $0.722250（另有 14 笔未知） | $1.062885（0 笔未知） |
| 供应商原始用量总费用（USD） | $0.344057 | $0.460262 |
| 单次成功交付平均费用（平台账面 / 原始用量） | $0.240750 / $0.114686 | $0.531442 / $0.230131 |

### 2.3 逐任务客观分析

1. **T1（简单静态单页应用）：多 Agent 明显更慢且更贵，验证小任务协作固定成本**
   - 两种模式均一次通过全部 4 项验收且零编辑失败，改动均集中在 `site/src/` 下 3 个文件。
   - `T1-multi` 耗时 `162.92s`，是 `T1-single`（`57.17s`）的 **2.85 倍**；供应商原始用量费用 `$0.053450` 是单 Agent（`$0.017140`）的 **3.12 倍**（平台账面为 2.36 倍）。
   - 原因直白：对于 3 个文件、约 60～100 行改动的小任务，引入 Coordinator 拆单（3 次请求、约 14s）以及 2 个独立开发工作区的环境准备、上下文冷启动和合并组合，固定协作开销远大于并行编码省下的时间。这印证了 [D06 §11.2](../design/06-implementation-validation.md#112-独立判定与两类对照的结论范围) 的判断：并非所有任务都适合默认切分多 Agent。

2. **T2（带登录与数据库的全栈 Web 应用）：单 Agent 首轮跑通，多 Agent 展现并发能力但受计费虚增提前截断**
   - `T2-single` 耗时 `354.92s`（其中后端开发与前端改造约 `306s`，独立端到端验收 `49.04s`），共修改和新建 10 个文件（含 Alembic 线性迁移、鉴权模块、路由、Schema 与 React 前端），全部 4 项端到端验收一次通过。
   - `T2-single` 第 34～49 轮中共有 14 笔请求被平台计费器记为 `unknown`（`calculated_cost = null`）。追踪逐轮数据发现，这 14 笔请求真实输入仅约 `66K～84K` tokens，但因 `sse_parser.py` 重复累加了缓存 token，解析后的 `input_tokens` 飙升至 `130,467～165,696`，超过登记的 `128,000` 窗口上限。平台 [billing.py](../../modules/agent_runtime/billing.py#L209-L213) 拒绝为超窗异常用量给出确定费用，而是留空待人工对账并回退到保守预留额扣减预算，因此未错误阻塞任务完成，但也使平台账面已知费用（`$0.548486`）与全量原始用量费用（`$0.278051`）出现明显偏差。
   - `T2-multi` 中 Coordinator 在约 35s 内将全栈需求拆分为 3 个独立工作项并启动 3 个并行 Developer 会话，只读并发峰值达到 **4**，并出现 1 次主动的 Agent 间消息通信。到第 `228s` 时已有 2 个 Developer 提交候选，进入等待第 3 个 Developer 收尾的 `composition_sources_not_ready` 状态；但在 `278.18s`、第 63 次请求时触发 `model_budget_exhausted` 中止。
   - 复算表明，`T2-multi` 的 63 笔请求因三路会话各自上下文较短（单次峰值 `109,064 < 128,000`），全部未触发超窗留空，但也因此全部按重复累加后的 token 全额计入账面，把仅 `$0.341968` 的真实开销虚增至 `$0.746735`（虚增 `$0.404767`），从而提前撞上 `$0.80` 预算保护线。此外，即使剔除该缺陷，三路并行各自冷启动上下文导致总缓存命中率（`67.00%`）低于单 Agent（`87.52%`）、输出 token 多出 42.1%，单任务 token 成本仍高于单 Agent，换取的是多模块并发推进的潜在时间压缩。

3. **T3（Node 双服务跨模块改造）：双路并行平稳合入且一次过检，协作成本差幅显著收敛**
   - `T3-single` 与 `T3-multi` 均零返工、零合并冲突，一次通过双服务健康检查、API CRUD 与校验、Web 代理透传与跨服务 `/api/summary` 聚合全部 4 项集成测试。
   - `T3-multi` 拆成 `api` 与 `web` 两个并行工作区（只读并发峰值 **2**），尽管前期 Coordinator 拆单和双工作区准备令总耗时（`158.93s`）仍高于单 Agent（`96.38s`），但双服务代码边界清晰，真实费用仅比单 Agent 多 `$0.015978`（`$0.064844` vs `$0.048866`，增幅 32.7%，远低于 T1 的 +211.8%），且并行开发阶段的缓存命中率高达 `86.72%`。
   - 同时观察到 `T3-multi` 出现 4 次补丁编辑失败（`edit_failure_count = 4`）与 5 次报错恢复，说明 Agent 面对文件局部上下文不匹配时能够通过重新读取文件自行修复并收敛，未升级为人工介入或验证返工。

---

## 3. 实验 2：版本化输入与证据规则拦截对照

实验 2 在真实 CloudHelm 数据库、控制面接口与 DBOS 工作流引擎上运行 8 个隔离批次，构造 20 个按 `scenario_id + consumer_action + rule_scope + evaluation_moment` 去重的判定点（其中 15 个应拒绝、5 个应允许），以及 2 组 3 模块依赖结构的局部改动定向复核用例。原始判定记录与完整事件轨迹保存于 [evidence_ablation.json](datasets/llm-evaluation/evidence_ablation.json)。

### 3.1 二十个判定点四象限对比（应拒绝为正类）

| 评估对象 | 总判定点 | 应拒绝（正类） | 应允许（负类） | 正确拦截（TP） | 错误允许（FN） | 正确允许（TN） | 错误阻塞（FP） | 无法判定 | 错误允许率 `FN/(TP+FN)` | 错误阻塞率 `FP/(TN+FP)` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 仅看完成状态基线（Naive） | 20 | 15 | 5 | 0 | 15 | 5 | 0 | 0 | **15/15（100.0%）** | 0/5（0.0%） |
| CloudHelm 版本化输入与证据校验 | 20 | 15 | 5 | **15** | **0** | **5** | **0** | 0 | **0/15（0.0%）** | **0/5（0.0%）** |

### 3.2 六类场景拦截覆盖与典型轨迹

| 场景类别 | 判定点编号 | 典型触发条件与操作 | 仅看完成状态基线 | CloudHelm 实际响应与返回原因码 |
|---|---|---|---|---|
| 合法完成与局部保留 | `E01`～`E05`（5 项） | 免人测完成、人测 `passed` 完成、允许跳过时 `skipped` 完成、返工更新后新证据完成、仅改前端时保留未受影响模块 | 全部 `allow` | 全部 `allow`（HTTP `200`，`task_completed` / `task_requirement_changed`） |
| 代码与候选变更 | `E06`、`E07`、`E08`（3 项） | 需求与候选变更后复用旧验收报告、上游改动后直接合入旧组合候选、迟到冻结候选晚到登记 | 均 `allow`（沿用历史 `passed`/`ready`） | 均拦截（`409 verification_inputs_need_review`、`409 merge_inputs_not_current`、`200 archived_not_applicable` 归档而不生效） |
| 独立验收脚本更新 | `E09`、`E10`（2 项） | 验收脚本升级并传播失效后消费旧验收报告，或持旧 `input_validity_revision` 尝试完成任务 | 均 `allow`（只看报告状态为 `passed`） | 均拦截（`409 verification_inputs_need_review`、`409 input_validity_revision_conflict`） |
| 未结算写操作 | `E11`、`E12`、`E13`（3 项） | 存在待代理确认的预览撤销、清理中验收操作或 `preparing` 在途合并写入时尝试完成任务或修改需求 | 均 `allow`（只看主链路已通过） | 均拦截（`409 writes_unsettled` 附明细 `preview_proxy_revocation_pending` / `verification_cleanup_unconfirmed`、`409 requirement_current_writes`） |
| 返工与人工接管差异 | `E14`、`E15`、`E16`（3 项） | 提交打回前旧通过报告关闭返工、存在未关闭返工单直接完成任务、人工接管交还产生文件差异后复用旧验收 | 均 `allow`（忽略返工基线与交还差异） | 均拦截（`409 rework_verification_not_current`、`409 input_not_current` 含 `rework_unresolved`、`409 verification_inputs_need_review`） |
| 人工测试策略与权限 | `E17`～`E20`（4 项） | 未提交必需人测结论直接完成、禁止跳过时填 `skipped`、无测试权限用户代填 `passed`、输入推进后复用旧候选人测会话 | 均 `allow`（忽略策略、权限或版本） | 均拦截（`409 human_test_not_current`、`409 human_skip_not_allowed`、`403 permission_denied`、`409 human_test_verification_required`） |

在典型轨迹 `E08` 中，上游工作区提交推进后，下游早先触发的候选冻结操作晚到回报退出码为 0。CloudHelm 并没有直接覆盖当前候选，而是按依赖版本检查将其登记为 `archived_not_applicable`，既保留审计记录又避免陈旧产出污染后续合并队列。

### 3.3 局部改动定向复核精度对照

两组用例均基于 3 个并行开发模块（`backend`、`frontend`、`docs`，其中 `frontend` 依赖 `backend`，`docs` 独立）加 1 个 `integration` 汇总项构造：

- **用例 `R1`**：仅修改 `frontend` 展示逻辑，独立必要复核集合 `B = {frontend, integration}`（2 项）。CloudHelm 实际要求复核 `R = {frontend, integration}`，并直接保留 `backend` 与 `docs` 的现有有效产出。
- **用例 `R2`**：修改 `backend` 接口契约，独立必要复核集合 `B = {backend, frontend, integration}`（3 项）。实测中若试图仅重核 `backend` 而跳过下游 `frontend`，接口当场返回 `requirement_assignment_changed` 拒绝；补齐下游依赖后精确重核 `R = {backend, frontend, integration}`，同时保留独立的 `docs`。

| 复核策略 | 累计必要复核数 `\|B\|` | 累计系统要求复核数 `\|R\|` | 必要复核覆盖数 `\|C ∩ B\|` | 多余复核数 `\|R \ B\|` | 必要复核覆盖率 `\|C ∩ B\|/\|B\|` | 额外复核比例 `\|R \ B\|/\|R\|` |
|---|---:|---:|---:|---:|---:|---:|
| CloudHelm 版本化依赖传播 | 5 | 5 | 5 | 0 | **5/5（100.0%）** | **0/5（0.0%）** |
| 全量重跑基线（每次改动重跑全部 4 项） | 5 | 8 | 5 | 3 | 5/5（100.0%） | 3/8（37.5%） |
| 无版本校验不重核基线 | 5 | 0 | 0 | 0 | 0/5（0.0%） | `null`（分母为 0） |

---

## 4. 实验 3：Prompt 缓存辅助对照

按 [D06 §11.4](../design/06-implementation-validation.md#114-缓存辅助实验)，实验 3 在同一真实模型 `deepseek-flash` 下，用仓库真实代码与设计节选构造约 `9.5K` tokens 的只读系统指令前缀，连续发送 10 轮相同顺序的问题，并在第 7 轮调用 CloudHelm 真实的 `compact_history_if_needed` 生成历史压缩摘要并切换新 `epoch_id`。实验仅切换两种上下文组织方式：

- **对照组（`full_rebuild`）**：每轮在指令最前方插入动态轮次/时间戳/随机标识并重拼完整历史，不传 `prompt_cache_key`。
- **实验组（`stable_prefix_append`）**：保持系统指令严格不变，仅在消息数组尾部增量追加对话并传入稳定 `prompt_cache_key`；第 7 轮将旧历史替换为压缩摘要，第 8～10 轮在新摘要后继续追加。

每轮同步采集了 HTTP SSE `response.completed` 的原始 `raw_usage_json` 与 `SSEUsageAccumulator` 解析结果，完整逐轮数据见 [prompt_cache_control.json](datasets/llm-evaluation/prompt_cache_control.json)。

### 4.1 分段缓存命中率与十进制费用对照（基于供应商原始 `usage`）

| 阶段分段（轮次） | 全量重拼输入 / 缓存（命中率） | 稳定前缀输入 / 缓存（命中率） | 全量重拼费用（USD） | 稳定前缀费用（USD） | 费用节约比例 |
|---|---|---|---:|---:|---:|
| 冷启动（第 1 轮） | 9,592 / 0（0.00%） | 9,535 / 0（0.00%） | $0.002698 | $0.002702 | -0.16% |
| 稳定追加（第 2～6 轮） | 49,737 / 0（0.00%） | 49,683 / 48,384（**97.39%**） | $0.013800 | $0.004245 | **+69.24%** |
| 压缩切换（第 7 轮） | 10,853 / 0（0.00%） | 10,203 / 9,472（**92.84%**） | $0.002984 | $0.000904 | **+69.69%** |
| 压缩后恢复（第 8～10 轮） | 33,091 / 0（0.00%） | 31,027 / 30,464（**98.19%**） | $0.009124 | $0.002422 | **+73.45%** |
| **10 轮全段合计** | **103,273 / 0（0.00%）** | **100,448 / 88,320（87.93%）** | **$0.028605** | **$0.010273** | **+64.09%** |

关键观察：
1. **稳定前缀带来显著且稳定的费用下降**：进入第 2 轮后，稳定追加段单轮缓存命中率维持在 `96.45%～98.22%`，单轮费用从约 `$0.0027` 降至约 `$0.00084`；10 轮合计（含冷启动）净节约 `$0.018332`，节约 **64.09%**。
2. **上下文压缩后前缀快速恢复**：第 7 轮触发历史压缩时，由于系统指令前缀本身保持不变，压缩切换当轮仍命中 `9,472 / 10,203 = 92.84%`；第 8～10 轮把新的压缩摘要也稳定入缓存，命中率迅速回升至 `97.16% → 99.08% → 98.31%`（段均 `98.19%`）。
3. **当前解析器缺陷造成的账面倒挂**：对同一批 SSE 流量，CloudHelm 当前的 `SSEUsageAccumulator` 将稳定前缀组 10 轮输入错误解析为 `188,768` tokens（精确多出 `88,320`），表观命中率被压低至 `46.79%`，表观费用被高估为 `$0.034120`，账面反而显得比全量重拼多花 `19.28%`。
4. **公网推理延迟波动说明**：本次双轨采集中，稳定前缀组平均延迟为 `5156.4ms`（受第 1 轮冷启动偶发 `11136ms` 排队拉高），高于全量重拼组的 `3430.6ms`；而在早先同脚本初采中，稳定前缀组平均延迟为 `2450.8ms`，低于全量重拼组的 `3632.9ms`。这说明经公网中转服务调用时，单次响应延迟易受服务端并发排队波动影响，Prompt 缓存最稳定、可复现的收益是输入费用节约。

---

## 5. 实验中发现的真实系统缺陷记录

在严格遵守实验边界、未修改任何业务源码的前提下，本次真实模型实验定位到一项高影响控制面缺陷，建议主控在后续修复并补充回归单测：

- **缺陷位置**：[sse_parser.py](../../modules/agent_runtime/sse_parser.py#L88-L96) 中 `_extract_usage_fields()` 函数的协议识别逻辑。
- **原始实证证据**：对 `https://s2a.chacewebsite.cn/v1/responses` 发出的真实 2 轮最小探针返回如下原始 `response.completed.response.usage` JSON：

```json
{
  "cache_creation_input_tokens": 0,
  "input_tokens": 2493,
  "input_tokens_details": {
    "cached_tokens": 2304
  },
  "output_tokens": 2,
  "output_tokens_details": {
    "reasoning_tokens": 0
  },
  "total_tokens": 2495
}
```

- **触发根因**：上述响应是标准 OpenAI Responses 格式（`input_tokens = 2493` 已包含 `cached_tokens = 2304`，且 `total_tokens = 2493 + 2 = 2495`），但兼容网关同时附带了一个值为 `0` 的 `cache_creation_input_tokens` 字段。当前 `sse_parser.py` 仅凭 `"cache_creation_input_tokens" in usage` 即判定 `is_anthropic = True`，随后执行 `input_tokens = input_tokens + cached_input + cache_write`，把 `cached_tokens` 重复累加了一次。
- **实测连锁影响**：
  1. 命中缓存的每笔请求在账面上既按全量原始输入收取 `$0.27/M`，又按缓存输入多收一遍 `$0.07/M`，导致实验 3 账面费用比不缓存反贵 `19.28%`；
  2. 实验 1 `T2-multi` 真实开销仅 `$0.341968`，却因账面虚增至 `$0.746735` 而提前触发 `$0.80` 预算保护中止；
  3. 实验 1 `T2-single` 后 14 笔请求账面输入被翻倍至 `130K～166K`，超过登记的 `128,000` 窗口而被 [billing.py](../../modules/agent_runtime/billing.py#L209-L213) 留空为 `unknown`。
- **修复与收口状态**：上述原始实验数据保持冻结不变；该缺陷已在步骤七收口阶段修复于 [sse_parser.py](../../modules/agent_runtime/sse_parser.py)（优先识别 `input_tokens_details`/`prompt_tokens_details`/`prompt_tokens`/`object` 及 `total_tokens == input_tokens + output_tokens` 等 OpenAI 结构，不再因兼容网关透传 `cache_creation_input_tokens: 0` 误判为 Anthropic 格式），并新增回归测试 [sse_usage_parsing.py](../../tests/integration/collaboration/sse_usage_parsing.py) 用实验 3 的 20 轮真实 `raw_usage_json` 验证 0 误差通过。

---

## 6. 原始数据集清单、复算方式与完整费用账单

### 6.1 落盘数据集与校验摘要

全部脱敏原始数据集与独立验收脚本位于 `docs/acceptance/datasets/llm-evaluation/`，均已核验为无 BOM UTF-8 纯文本、零密钥明文泄露、零禁用阶段化标记：

| 文件 | 用途 | 字节数 | SHA-256 |
|---|---|---:|---|
| [experiment_package.json](datasets/llm-evaluation/experiment_package.json) | 冻结实验包定义与指标字典 | 14,384 | `1f12919b12d68565afd08d4551ccfde506f4bba8e8fc92d9f01fa9109db4b3c9` |
| [delivery_runs.json](datasets/llm-evaluation/delivery_runs.json) | 实验 1 六组实跑全量原始记录（含 190 笔逐请求明细） | 127,529 | `f1778263d691fdbd620e35810efcaeb2b04aab9e7c495f6a2edbe24f89dbefca` |
| [evidence_ablation.json](datasets/llm-evaluation/evidence_ablation.json) | 实验 2 二十判定点与局部复核精度原始轨迹 | 46,672 | `360a723b70c63f725cdb3c5d439efa00a555841f61d57912311b573036131522` |
| [prompt_cache_control.json](datasets/llm-evaluation/prompt_cache_control.json) | 实验 3 缓存对照双轨原始数据（含每轮 `raw_usage_json`） | 32,063 | `98762fab39f3d7758d75970a17eb42bb85e8f17ec4088c3a0e574b07a78d80d4` |
| [verify_t1_static_site.py](datasets/llm-evaluation/verifiers/verify_t1_static_site.py) | T1 外部独立验收脚本 | 14,400 | `80a29509027c5b05f22a9e03a36598d28a80177f37dd3907e2271d60b2fccd04` |
| [verify_t2_fullstack_notes.py](datasets/llm-evaluation/verifiers/verify_t2_fullstack_notes.py) | T2 外部独立验收脚本 | 21,180 | `aab7c6e02e3e34b74216c4ea64ebd5c4218aca1f6d4367cb8ad34c025ce2c25b` |
| [verify_t3_node_pair.py](datasets/llm-evaluation/verifiers/verify_t3_node_pair.py) | T3 外部独立验收脚本 | 14,745 | `81185e5f694cb58c3c41946a9f84926ac2dee52dafae351279b7cb42f2b1d75c` |

### 6.2 复算公式与临时环境清理确认

- **十进制单笔费用公式**：`ceil_1e-12(((input_tokens - cached_input_tokens - cache_write_tokens) * 0.27 + cached_input_tokens * 0.07 + cache_write_tokens * 0.27 + output_tokens * 1.10) / 1,000,000)`；若按供应商原始 `usage` 复算实验 1 逐笔记录，将库内 `input_tokens` 减去 `cached_input_tokens` 即得原始输入量。
- **隔离环境清理确认**：全部实验结束后，已删除 WSL 临时目录 `/tmp/cloudhelm-llm-exp/`（含临时脚本、加密主密钥文件与缓存依赖）以及验收目录下的 `__pycache__`，经 `docker ps -a` 与 `docker network ls` 复核，本次实验创建的临时 PostgreSQL 与业务容器、临时网络均已零残留清除。

### 6.3 全过程实测模型费用总账

下表如实列出本次实验从前期夹具校准、正式采集到缺陷排查探针的全部真实模型调用花费（十进制 USD）：

| 费用分项 | 请求数 | 平台账面记录（USD） | 供应商原始用量核对（USD） | 说明 |
|---|---:|---:|---:|---|
| 正式实验 1（6 组单/多 Agent 对照） | 190 | $1.785134690000 | $0.804319270000 | 平台账面不含 `T2-single` 14 笔超窗未知费用 |
| 正式实验 2（版本化证据拦截对照） | 0 | $0.000000000000 | $0.000000000000 | 真实控制面与确定性测试开发器执行 |
| 正式实验 3（双轨缓存对照正式数据） | 20 | $0.062724870000 | $0.038878470000 | 含每轮原始 `raw_usage_json` |
| **正式数据集小计（实验 1 + 2 + 3）** | **210** | **$1.847859560000** | **$0.843197740000** | — |
| 实验前校准 1（`exp-r1` `T1-single` 验收桩排查） | 46 | $0.513396580000 | $0.225615460000 | 暴露 DOM 测试桩未清空 `children` |
| 实验前校准 2（首次 `T2-single` Compose 预配排查） | 32 | $0.429171780000 | $0.168615010000 | 暴露示例 `compose.yaml` `image+build` 冲突 |
| 实验 3 初采与行缓冲重采（2 次辅助采样） | 40 | $0.124082990000 | ~$0.0816 | 第 1 次 `$0.04073263` 暴露解析缺陷；第 2 次因跨分片行缓冲遗漏重采 |
| 原始 SSE `usage` 结构最小探针 | 2 | — | $0.000889820000 | 2 轮直连探针确认 `cache_creation_input_tokens: 0` |
| **全过程合计** | **330** | **$2.914510910000** | **约 $1.320** | 全部基于同一模型定价表核算 |

---

## 7. 局限性与结论

### 7.1 实验局限性

1. **单模型与单重复次数**：实验 1 与实验 3 均在单一模型（`deepseek-flash`）下按每组 1 次实跑采集，反映真实运行链路和量级差异，暂不支持跨模型或显著性统计检验。
2. **本地隔离沙箱与不含镜像构建耗时**：实验 1 在本地 WSL 隔离工作区完成端到端验收，验收环节已覆盖真实 PostgreSQL 线性迁移、FastAPI/Node 真实进程 HTTP 联调与容器化 TypeScript/Vite 构建，但未计入推送远端 OCI 镜像仓库与生产机部署时间。
3. **计费解析缺陷影响了 `T2-multi` 终态**：因为本次严守边界未在实验中途修改 `sse_parser.py`，`T2-multi` 受账面费用虚增触发 `$0.80` 预算拦截。待修复该解析缺陷后，值得在相同冻结包下对 `T2-multi` 做一次独立复验，并与本次记录并列归档。

### 7.2 核心结论

1. **真实交付能力得到端到端验证**：在外部独立验收约束下，CloudHelm 驱动真实 LLM 完成了静态单页、带登录鉴权与线性数据库迁移的全栈 Web 应用、以及跨服务 Node 双模块改造三类工程任务，5 组走完验收的运行全部首轮一次通过（总计 20/20 项独立检查通过），且无人工介入或合并冲突。
2. **多 Agent 并非在所有任务上都优于单 Agent**：轻量单页（`T1`）和边界较小的小型双服务（`T3`）上，单 Agent 更快更省钱；随着任务跨前后端与迁移层复杂度升高（`T2`），多 Agent 展现出并发开发能力（只读并发峰值 4、3 路并行推进），但多会话冷启动会降低整体缓存命中率（71.16% vs 86.25%）并抬高总输出量，平台需要结合任务规模选择协作模式并准确计费。
3. **版本化输入与证据规则有效消除陈旧证据误用**：在 20 个判定点上将错误允许率从仅看完成状态基线的 `100.0%`（15/15）降至 `0.0%`（0/15），同时保持 `0.0%`（0/5）错误阻塞率；在局部模块改动场景下实现 `100.0%`（5/5）必要复核覆盖率与 `0.0%`（0/5）额外复核浪费（优于全量重跑的 `37.5%` 额外开销）。
4. **稳定前缀与历史压缩策略在真实模型上显著降本**：按供应商原始用量核算，稳定前缀 + 增量追加实现 `87.93%` 全段缓存命中率（稳定追加段 `97.39%`，压缩后恢复 `98.19%`），净节约 **64.09%** 的模型费用；同时也通过真实对照及时暴露了 [sse_parser.py](../../modules/agent_runtime/sse_parser.py#L88-L96) 对混合兼容字段的协议误判缺陷，为控制面计费准确性提供了直接修复依据。
