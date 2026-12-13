# P0 决定契约的查看与校验

`p0-decisions-r1` 契约定义供 Hub 业务源码直接复用。规则范围见[核心边界](../decisions/p0/core-boundaries.md)，阶段评审结论见[统一出口评审](../acceptance/p0/exit-review.md)。当前分支只维护 JSON Schema 定义和关键纯函数校验，完整历史实验的复现方式见 [P0 历史集成验证复现](p0-seams.md)。

## 运行检查

在 WSL `Ubuntu-24.04` 仓库根目录使用已锁定的 Python 环境执行：

```bash
uv run --locked --offline --no-sync python -B -m scripts.p0.check_decisions
```

当前校验脚本修订为 `p0-decisions-check-r2`，检查契约代码语法、完整 JSON Schema 一致性，以及 `core`、`identity`、`migrations`、`resources`、`task`、`permits`、`preview` 七组核心纯函数场景。

该脚本只使用内置的合成测试数据，不连外部模型、数据库、容器或浏览器。如果只需查看契约字段结构，直接打开 [decisions-r1.schema.json](../../packages/contracts/p0/decisions-r1.schema.json) 即可。

## 历史记录与复现

历史 InputSet、运行报告以及早期的 `decision_manifest`、`closure_manifest` 和 `check_decisions --input-set` 包装已从当前分支移除，原始文件保留在 Git 历史中。

需要复现旧版本结果时，从删除前的提交查询对应的 InputSet，再按其记录的提交独立检出，步骤见 [P0 历史集成验证复现](p0-seams.md)。其它常驻检查见[日常定向检查](checks.md)。
