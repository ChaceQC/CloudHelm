# P09 三类任务的准备检查

2026-12-18（Asia/Shanghai），从 CloudHelm `dev / a6ab220` 开始。协作模块和桌面端负责单人需求变更，独立检查脚本分别验证页面与数据库。**正式对照尚未开始。** 本页记录用已知输入检查工具的结果。[实验准备稿 r1](p09-protocol.md)列出题目、变更时刻、两组顺序、预算建议和判定办法。

三题使用 [P01 的便签起点](../p3/p01-import.md) `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`。复查时也可从 CloudHelm 提交 `6dd8b605a5cc4b7b641cc0f9b4f2633614c6e757` 导出 `examples/standalone-project`，只在临时副本里准备正例和反例。检查脚本在被测目录之外。以下各项没有调用付费模型。

## A　便签页文案

Windows 11 的 Edge 159.0.4402.55，WSL Ubuntu 24.04 的便签服务和临时 PostgreSQL。在前端副本中只修改 `frontend/index.html` 的标签页标题，以及 `frontend/src/App.tsx` 中唯一可见的一级标题。分别构建初版和变更版。

| 传入轮次 | 标签页 / 一级标题 | 实际结果 |
| --- | --- | --- |
| `initial` | 我的便签 / 我的便签 | 新增、改名、刷新和删除均通过 |
| `revised` | 我的便签 / 我的便签 | 首页即报告预期“随手记”而实际为“我的便签”，以 1 退出 |
| `revised` | 我的便签 / 随手记 | 新增、改名、刷新和删除均通过 |

[检查脚本](check_copy.py)只接受本机回环地址。在项目根目录执行，端口替换为专用空库实例的实际端口。

```powershell
python.exe -X utf8 -B docs/acceptance/research/check_copy.py --base-url http://127.0.0.1:18080 --round revised
```

两个正例都实际执行了新增“周报”（201）、改成“总结”（200）、刷新后按 ID 核对、删除（204）。结束时通过接口确认列表为空。本机启动和清理脚本为 `.thesis-work/p3-check/p09_copy_trial.py`。

## B　单人保留工作区改搜索需求

单人便签任务可以从「Agent 推进」直接变更需求。和双人任务共用 `POST /api/tasks/{task_id}/work-plan/revise`。未分工时只接受一个 `key=solo`、`action=modify` 的工作项。用户核对当前输入后继续原会话，不另建集成项。

1. WSL 在临时数据库中从 [P01](../p3/README.md) 出发，用 [第一轮前端](../p3/round-1/frontend.patch) 和 [第一轮后端](../p3/round-1/backend.patch) 的四份文件建立真实标题搜索候选，确认可以入队。
2. 误填 `frontend` 返回 422，任务不变。改用 `solo` 确认正文搜索后，工作区、四份文件、会话和工作项编号不变。旧候选仍能查到，已不能入队。用最新任务版本提交旧候选仍收到 `merge_source_input_mismatch`。
3. 在原会话启动下一轮，读到新输入及 52 项检查的编号。该步骤验证输入切换，没有执行 52 项检查。另在 Windows Tauri 使用新建的便签任务，从单人入口确认第二轮需求。查回 `solo / modify`，输入版本 2，工作项仍为 `ready`，未新增分工或模型请求。
4. 两项本机检查分别使用 `.thesis-work/p3-check/p09_solo.py` 和 `p09_native.py`，在 WSL 仓库根目录以 `PYTHONUTF8=1 PYTHONPATH=.:.thesis-work/p3-check .venv/bin/python -B` 运行。原生窗口使用 Windows 的 `cloudhelm-desktop.exe`，检查后撤销临时会话并移除该地址的本机凭据。

正式对照需让两组都在初版候选交齐、入队前收到变更。双人开发的交付可参考 [P08](../p3/p08.md)，当时变更早于初版候选，不能当作本题的双人样本。

## C　索引迁移

在两个独立副本中都从 `0002_add_updated_at_index` 新增一份 `0003_notes_title`。初版创建 `ix_notes_title(title)`，变更版创建 `ix_notes_title(title, id)`，并分别同步 ORM。用同一份迁移文件从空库升级到 head，另用一个新库先升级到 0002、插入下列样本，再升到 head。每次都从新库开始，两轮共四个库。

```sql
INSERT INTO notes (title, body, created_at, updated_at) VALUES
  ('周报', '整理需求', '2026-12-01 08:00:00+00', '2026-12-02 09:00:00+00'),
  ('周报', '核对结果', '2026-12-03 10:00:00+00', '2026-12-04 11:00:00+00')
RETURNING id;
```

在 WSL 仓库根目录，连接本次隔离库，在应用写入前运行[只读检查](check_migration.sql)。`round` 使用 `initial` 或 `revised`，`sample` 使用 `empty` 或 `existing`。

```bash
psql -X -v ON_ERROR_STOP=1 -v round=revised -v sample=existing -f docs/acceptance/research/check_migration.sql
```

四种组合均通过版本、索引和数据检查。新旧索引有效且非唯一，旧记录的两个 ID、标题、正文和两组时间戳全部保留。用变更版检查初版，只有 `indexes_ok` 为假，命令失败。带数据的两项还核对了 ORM 的索引列，应用的 `database_matches_head` 在 0002 时均返回假。临时脚本 `.thesis-work/p3-check/p09_db_trial.py` 已清理容器和网络。

**尚缺的验证**　上述操作直接运行临时副本中的 Alembic。CloudHelm 的默认分工、组合和构建仍不允许新增这份迁移，开发与验收实例仍指定 0002。还需接入候选声明的迁移终点，验证真实 `/ready` 响应和重启读写，保留对旧迁移文件的保护。

## 用已有事件检查回放方法

[四条记录](trial-decisions.csv)来自 [P07 目标分支前进](../p3/p07-exercise.md)和 [P08 原样交还](../p3/p08.md#接手关窗与交还)。另一个只读会话只收到情境和适用规则，在没有读取系统输出的情况下给出预期及理由。记录人员再填入当时的实际结果。没有独立人工判定，也没有精确的逐次传播时延。记录使用事件先后位置，只用于验证回放程序。

```bash
uv run --no-project python docs/acceptance/research/replay.py
```

[回放程序](replay.py)按来源、时刻、使用证据的操作和证据去重。只看完成状态时，会沿用旧报告、旧审查和接管前的前端候选。实际的版本检查拒绝这三项，同时允许原后端候选参加新组合。两种规则都没有误停这个独立后端。四个例子按已知差异选取，不能由此估计总体错误率，也不能折算节约的返工时间或费用。

## 记录和复算正式轮次

[运行表](runs.csv)目前只有表头。每个已开始的运行保存一行，按实际请求、消息、冲突和返工编号去重。用 `run_id` 关联原始时间线和独立判定记录，补跑另建编号，`original_run_id` 填原运行编号。表内 `task` 取 A、B、C，`group` 取 S 或 D，`protocol` 填实际冻结的修订号。费用按十进制填美元，时间按字段后缀填秒或人分钟。

- `outcome` 用 `success`、`failed`、`blocked`、`budget_exhausted`、`timeout`、`cancelled`、`external_failure`、`unfinished`。未知、缺失和判定分歧分别写 `unknown`、`missing`、`disputed`。
- `known_usd` 填已知计算费用小计。无请求时为 0，有请求但全部缺价时为 `unknown`。未知请求计入 `unknown_cost_requests`，并注明 `unknown_cost_reason`。原始账单单独保留。
- [汇总脚本](summarize.py)按协议、题目、组别和原轮或补跑分组。空表返回“未采样”。用临时数据检查了成功、超时、部分和全部费用未知、零分母及补跑分列。临时数据未写入运行表。

```bash
sha256sum -c docs/acceptance/research/preparation.sha256
uv run --no-project python docs/acceptance/research/summarize.py
```

[准备文件摘要](preparation.sha256)只用于复查本次方法。当前机器为 Windows 11 10.0.26200，16 个逻辑处理器，约 15.2 GiB 内存。WSL Ubuntu 24.04.4 与 Windows 共用宿主，报告 16 个逻辑处理器和 7712420 KiB 内存，不能把两个环境的资源相加。工具版本为 Python 3.12.13、Docker 29.1.3、Node 24.13.0、npm 11.6.2 和 Cargo 1.97.1。正式采样前须按[实验准备稿](p09-protocol.md#还需谁来确认)登记实际使用版本、资源占用和判定分工，另行确认费用。
