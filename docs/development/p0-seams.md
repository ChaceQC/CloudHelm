# P0 历史集成验证复现

P0 阶段的数据库/DBOS、模型/Gateway、崩溃恢复、Compose 与远端协议框架对接验证均已完成。当前分支已移除这些早期探针、专用适配器和临时 Compose 夹具；日常保留的检查见[日常定向检查](checks.md)，P0 决定契约检查见 [p0-decisions.md](p0-decisions.md)。

[组件基线](../decisions/p0/component-baseline.md)、[对接验证结论](../acceptance/p0/seam-summary.md)以及六张 SDK 评估卡保留了当时的阶段摘要。另外 80 份历史运行/清理报告、InputSet 和跨轮适用性 JSON 已于 2026-10-24 从工作树移除，原文件仍保存在 Git 历史中。

## 取回历史脚本

先从删除前提交 `b20a5e30fd0f3ddea50b7a7dc9b8e0fc3fbe1df1` 读取原始记录。例如在 WSL 查看 P1.2 的最终 InputSet：

```bash
git show b20a5e30fd0f3ddea50b7a7dc9b8e0fc3fbe1df1:docs/acceptance/p1/input-set-p1-2-r12.json
```

拿到记录后，按其中的 `source_commit` 和方法版本检出对应源码；如果记录里只有 `base_commit` 或工作树标识，还需对照记录中的文件摘要核实代码一致，不要直接把基础提交当作完整快照。

如需查看精简前的完整开发验证脚本，可在 WSL 建一个独立 worktree：

```bash
git worktree add --detach /tmp/cloudhelm-historical-09cf13c 09cf13c978d90433d1b99165dfc9c033e0454d23
```

随后阅读该目录里原版的 `docs/development/p0-seams.md`，按报告记录的依赖、资产和环境复现。上述命令只是只读检出，不会触碰数据库、容器或外部收费接口；请不要把历史脚本复制回当前开发目录。

## 复现注意事项

- 历史文档中的源码相对路径对应其当时的提交，当前分支已删除的路径请在独立检出目录里查看。
- 不要为了重跑实验而删除或重置旧的费用 journal、`unknown` 记录、原操作 ID 或恢复引用；涉及收费模型的历史批次不能直接重新执行。
- `s2413` 同机开发环境与独立部署机器的验证各自独立记录，详见[开发组合决定](../decisions/p0/s2413-development-envelope.md)和[支持矩阵](../acceptance/support-matrix.md)。产品代码或环境改动后，需针对新改动重新做定向验证。
