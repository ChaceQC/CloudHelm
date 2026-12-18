# P09 文案和迁移题的队首构建与正式验收

2026-12-18（Asia/Shanghai），CloudHelm 从 `dev / b8c1df9` 开始修改。两个独立项目均从 [P01 便签提交](../p3/p01-import.md) `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11` 出发。用已知改动检验平台，开发模型请求为 0 次。[对照实验](p09-protocol.md)的正式样本仍为 0。

| 队首记录 | A 文案 | C 迁移 |
| --- | --- | --- |
| 任务 | `6103c85cc908495d83f2f252a94308b7` | `302f6275a87c4f62a376ae004149585e` |
| 入队记录 | `merge-entry-b58dc3518cc743188aa4800aa4dce5d8` | `merge-entry-4784e651ffbb474d8685d645c3f6df42` |
| 队首提交 | `4b675ea52fac0f204afd48fe2786e618379a8cb2` | `6d26f24d68825076b050607a7599b1968290e72f` |
| 构建 | `build-operation-3b896b09d3914156b3acb2e0511462cb` | `build-operation-c024787e2adc4043b781559ba59a5040` |
| 报告 | [51/51 通过](p09-copy-report.md) | [53/53 通过](p09-migration-report.md) |
| 四阶段通过数 | 44、3、2、2 | 46、3、2、2 |

## 实际执行过程

在临时 Hub 中注册已登记的测试资源池，创建两个开发项及一个集成项。用任务接口分配会话和工作区，在发起模型请求前取消排队的 Run。通过工作区接口写入已知文件，交齐两份初版候选后，按新要求修改原工作区。双人组合、入队、队首合并、构建、加载三份 OCI 归档及四阶段验收均实际执行。

两份报告都绑定各自的队首提交，均无缺项或完整性错误。每条队列记录只查到本轮一份可选报告。验证至待审查为止，未审批、合入或完成任务。临时库已清理，报告中的查询路径仅标识当时的隔离实例。初版只提交候选，本轮没有对初版再做队首构建或正式验收。

### A　保留不受影响的标签页候选

13:25:16 UTC 确认初始要求，13:25:28 UTC 追加要求。标签页提交 `8206036fcd6953f679c3969b111c3f3a4fc1cd3b` 未变。首页由 `a14f45e9125a8ee2b81522b3b6fa84232cf6d139` 更新为 `4fbed87a8d4d0250f64bbecbb2fd478fa2a2bbbc`。组合共 32 份文件，只有 `frontend/index.html` 和 `frontend/src/App.tsx` 改动。

过去只要任务输入引用变化，组合就会拒绝已确认不受影响的旧候选。现在先核对原提交的输入、代码来源、工作项延续记录及当前工作区，再按新输入组合。原验收结论不能沿用。[Windows Edge 检查](check_copy.py)确认标签页为“我的便签”、唯一可见一级标题为“随手记”，新增“周报”、改名为“总结”、刷新和删除后均符合要求。

### C　同一候选分别从空库和 0002 升级

13:20:25 UTC 确认初始要求，13:20:36 UTC 追加要求。ORM 由 `1595ff9703e2631985a5455973a3c94ee2ed92a4` 更新为 `9b10ed4a60ce0d089b65531ed9731b04fefefa7b`，迁移由 `98ff1a0c6a3fa2d2d5c9c27bfa0d39abe42aa697` 更新为 `22f9efa3e839e37bfb03a2c9c926fb793a26fc36`。最终共 33 份文件，只改 `backend/app/models.py` 并新增 `backend/migrations/versions/0003_notes_title.py`。

- 构建按实际脚本生成 `p1-build-definition-r2` 迁移链。原来的 0001、0002 和 `env.py` 继续按摘要核对。无新增脚本时保留原 r1 构建。
- [空库检查](check_migration.sql)确认实际版本为 `0003_notes_title`，表内没有便签。保留非唯一 B-tree 索引 `ix_notes_updated_at(updated_at)`，新增非唯一 B-tree 索引 `ix_notes_title(title, id)`。[ORM 与唯一迁移终点](check_orm.py)检查通过。
- 在同一个临时 PostgreSQL 实例新建独立库，升到 0002 后[写入两条同名便签](seed_migration.sql)。新应用的 `/health` 返回 200，`/ready` 返回 503。升到 0003 后核对了两个索引、版本号、两条记录的 ID、标题、正文和时间戳。随后[实际启动、停止并重新启动后端](verify_upgrade.py)，确认就绪、写入、重启后读取和删除均成功。

## 如何复查

WSL Ubuntu 24.04、PostgreSQL 16.13、DBOS Worker，文案由 Windows Edge 执行。仓库根目录设置 `PYTHONUTF8=1 PYTHONPATH=.:.thesis-work/p3-check`。本机临时脚本不入库，复查时可按[桌面端操作](../../development/p1-desktop.md#给同一任务分工)和[队首验收说明](../../development/p2-verification.md#文案和迁移验收)重做。

- `.venv/bin/python -B .thesis-work/p3-check/p09_managed.py migration` 和 `... p09_managed.py copy` 分别执行上表两次验证。每次构建和验收各用一份执行资源，四份均已释放，原存储挂载状态已还原。
- `.venv/bin/python -B .thesis-work/p3-check/p09_inputs_check.py` 在临时库验证单人文案追加、先选迁移题再分工。跳过初版、跨题和重复追加均被拒绝。
- WSL 用 `.venv/bin/python -B -X utf8 -` 做构建输入检查。原项目 r1 摘要不变，两个版本的 0003 摘要不同。错误版本、断链、分叉、额外迁移和改写旧脚本均被拒绝。开发环境与预览版本选择另用工作区文件和模拟 Docker、SQL 返回值验证，未实跑独立开发环境和正式预览。开发库不允许复用改写前的同号迁移。
- `.venv/bin/python -B -m scripts.p1.check_public_contracts` 核对三份 OpenAPI 通过。Windows 的 `npm.cmd --prefix apps/desktop run build`、React 表单静态渲染和 `cargo test --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml allows_p3_routes_and_rejects_traversal_or_unknown` 通过。Vite 提示主包 742.74 kB。未在 Tauri 窗口走完整流程。

下表为 Hub 登记的验收文件与轮次的 SHA-256，和[逐文件摘要](preparation.sha256)用途不同。B 本轮只核对登记内容，正式验收见 [P08](../p3/p08.md)。

| 要求 | 检查数 | 验收资产摘要 |
| --- | --- | --- |
| `copy-initial` | 51 | `5a035802a6612a6715dc7eec671d12728a17567921d4b5739089a7307d3a3141` |
| `copy-revised` | 51 | `860daeadf6063effdd0fb8503b6f30c3a67d60533de8a8b0a428105e07d77c1d` |
| `title` | 52 | `e406547ba163363e8c16632f131b7fa21e8fd8a42ad9819e5a19ea925323d2e8` |
| `body` | 52 | `5fde3939d6a6f27955e7f21e73ac6835148fbf4230e26a5d07121112f4113ff9` |
| `migration-initial` | 53 | `e302b961007183b0ee9aa9a9813fd95e78583176ff932949e125c68c1d62abd5` |
| `migration-revised` | 53 | `d8e112d5b8bbe943b57af621ccafb097f857289a986ff23f377021826c6edd2e` |
