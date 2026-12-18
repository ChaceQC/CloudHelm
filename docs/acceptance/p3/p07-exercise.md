# P07.4～P07.7 独立项目的自动验证

2026-12-18（Asia/Shanghai），从 CloudHelm `dev / 7f5d1f1` 开始。集成与协作模块负责合入和逐项确认，桌面端负责提交用户看到的候选编号。**两次审查都使用新空库的测试账号提供模拟输入。** Git 写入、队列处理、重新构建、独立验收和任务完成均在这个新项目中实际执行。

[原任务](p07.md)的 `fb7268f` 仍待用户批准。演练后重新读取原 Git 仓库，并把私有存档恢复到另一份空库。目标仍为 `7ec1ab8`，原操作为 `not_started`，审批记录为空，任务为 `active`，没有完成报告。原提交的 32 个文件与下表第一轮的清单摘要一致。

## 目标分支前进后重新验收

测试项目 `p07-022dcc82dbf1`，任务 `fe7675ef6f8b4e4ab7abef99cbdd3eb6`。从 [P01 起点](p01-import.md)应用第二轮前后端改动，保存组合 `compose-1dead51725664fb5abb536f76bb04bb7`。两次尝试都在同一条队列记录 `merge-entry-809eb0b6d7fe4011aff2a2188db414ba` 下。

| 核对项 | 第一次尝试 | 目标前进后 |
| --- | --- | --- |
| 审查时的目标 | `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11` | `71bdd7db485772b1662860e6ec3fe5c5299d1724` |
| 准备合入的提交 | `e6f80cfb0f9f3fbc2d0cfc006d67a7ed2d088444` | `fa3f734167399ef10a2a1594d70dc08f46babea3` |
| 清单 SHA-256 | `c8ca88acf032b211d0b7e5bf9c94c3ebd82ec6311a4b2fddc1a37ef17805d3db` | `8737002c0dcebe8f5c532220d40b61611503e06616195784423a33cfe556bfa1` |
| 构建 | `build-operation-9aefd0abe8884ae2ab0bbffcf0040477` | `build-operation-c50f6a8d4b954f49b38991a2d422ee8f` |
| 正式验收 | `verification-9f75350683254cb88ab97b2bcd747be7`，52/52 | `verification-818da17ed88441f59bfbbb2c662493cf`，52/52 |
| 模拟审查 | `merge-review-6a0449ecf32546ecb0d5b0367793612c` | `merge-review-d4146f7a4596491691deca0c40964687` |

1. 第一次模拟批准后，在写入前向测试目标分支提交一份 `team-notes.md`。旧尝试没有写入。队列以新提交为起点重新合并，清空当前审查和可选报告列表。提交旧报告时收到 `verification_not_applicable`。
2. Worker 从新提交重新构建并执行同一套检查。新版通过 52 项，此时请求合入仍收到 `integration_review_required`。第二次模拟批准后，队列变为 `merged`，目标指向报告中的 `fa3f734`。逐项核对清单，33 个文件包含新增的说明，内容与外部提交一致。
3. 按新尝试编号 `merge-attempt-00becc72492fb40f4df5d22352e7e71c8be14bf1f20510e423727e8c0dba12a7` 连查两次，均得到 `applied` 和同一提交。模拟响应丢失的步骤见[先前的 Git 层检查](p07.md)。

## 一份报告确认三个工作项

选用第二份正式报告后，先把前端请求的 `expected_candidate_id` 换成 [P06 仅查标题的候选](p06.md) `candidate-6459ab87c15447799d2b39a297c8f692`。应用返回 HTTP 409 和 `work_item_acceptance_candidate_mismatch`，任务版本不变。再用各项实际参加组合的候选提交，三次均成功。三条确认事件引用同一份报告，工作区和冻结操作都与各自的候选一致。

| 工作项 | 接受的候选 | 原始提交 |
| --- | --- | --- |
| 前端 | `candidate-8175e5bc129441bfbbc3519314b77f8b` | `a20b2226c6eaf9c8c10c49aeec1912e6319f1208` |
| 后端 | `candidate-dadda91bf3804e33a81810684a5c9c4d` | `3139d042c936c2fc0a689ee27b5eb004a0639983` |
| 集成 | `candidate-e2d2d924c6514f4d82eece9350cb6634` | `4ce09b57a2bc8fe12efcd0a23c6d400819ebfc7a` |

## 两次请求只完成一次

两个独立连接以相同任务版本、不同幂等键请求完成。首个事务提交前，第三个连接用 PostgreSQL 的 `pg_blocking_pids` 确认第二个事务正在等第一个事务释放锁。

- 命令 `3e7ab7aabdb74cc3933ed5fe83acedd2` 返回 `completed`，命令 `facbfaf024734078b431f66355989219` 返回 `already_completed` 并指向前一条命令。
- 任务版本和控制版本各增加 1。表中只有一份完成报告 `22d461ca4eaf4559a8487d91ed69458b`，事件表中只有一条 `task.completed`。报告的提交和输入与第二份验收报告一致，由报告和合入记录能查到构建、模拟审查和双方提交。

## 执行环境

WSL Ubuntu 24.04，PostgreSQL 16.13，DBOS 3.2.0，使用已登记的测试资源池。仓库根目录以 `PYTHONUTF8=1 PYTHONPATH=.:.thesis-work/p3-check` 运行本机脚本 `.venv/bin/python -B .thesis-work/p3-check/managed_check.py --exercise`。脚本调用应用处理器和 DBOS Worker，页面检查由 Windows Edge 执行。四份执行资源均已释放，存储挂载恢复，临时数据库已清理。没有调用付费模型。

WSL 的 `.venv/bin/python -B -m scripts.p1.check_public_contracts` 核对三份 OpenAPI 通过。Windows 在 `apps/desktop` 执行 `npm.cmd run build` 和 `cargo test --locked --offline --manifest-path src-tauri/Cargo.toml allows_p3_routes_and_rejects_traversal_or_unknown` 通过。Vite 提示主包超过 500 kB。没有执行原生窗口全流程和人工审批。
