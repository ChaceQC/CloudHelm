# GitHub 协作与合并流程

## 1. 仓库与分支约定

- 仓库地址：[ChaceQC/CloudHelm](https://github.com/ChaceQC/CloudHelm)（公开仓库），远端名为 `origin`，克隆地址 `https://github.com/ChaceQC/CloudHelm.git`。
- `main` 为受保护的默认主分支，所有合入必须通过 Pull Request。
- `dev` 为日常开发分支，正常开发可直接提交并推送到 `dev`，通常在阶段交付时创建 `dev → main` 的 PR。
- 提交或推送代码只代表代码入库，不自动代表通过验收，合并到 `main` 也不会自动生成 tag 或 Release。

## 2. 日常小步提交步骤

开始任务前，先阅读 `AGENTS.md`、`docs/design/README.md`、D06 及对应领域的详细设计，并结合 `PROJECT_PLAN.md` 确认当前任务范围。

每完成一个可验证的小步改动后，按以下顺序操作：

1. 同步更新受影响的接口定义、设计说明、使用手册与 `PROJECT_PROGRESS.md`；检查 `README.md`、`AGENTS.md` 和子目录 README 是否需要跟着调整。
2. 运行 `git status` 和 `git diff` 核对改动范围，确保不影响他人的未提交修改。
3. 执行与本次改动相关的必要检查，并如实记录实际结果；纯文档或配置修改不需要跑无关的业务测试。
4. 按路径暂存，检查格式以及 `.gitignore` 是否正确排除了本地私有文件。
5. 使用清晰的中文提交信息 commit，并推送到当前开发分支。

```powershell
git status --short --branch
git diff
git add <本次改动的文件路径>
git diff --cached --stat
git diff --cached --check
git commit -m "docs: 同步当前任务的设计与进度"
git push
```

工作树只保留当前设计，历史版本从 Git 历史查阅。运行备份、密钥、依赖目录、构建产物和 `.thesis-work/` 严禁提交；公开配置模板只能使用占位值。

## 3. GitHub Actions 检查

仓库的 CI 工作流为 `.github/workflows/check.yml`，工作流名为 **仓库验证**，必需检查项为 **check**（界面显示为 `仓库验证 / check`）。

该工作流覆盖：必需文件检查、UTF-8 编码、禁入库路径、`.thesis-work/` 忽略规则、提交差异格式、锁定依赖、全仓 Python 源码（含 `scripts/` 与 `tests/`）语法与 AST 内部导入校验、核心契约规则（`tests.contracts.rules`）、Hub/Remote/Runner 三份 OpenAPI 一致性（`tests.contracts.public_openapi`）、示例项目 OpenAPI 与依赖锁、Git 文件视图与 OCI 归档校验（`tests.contracts.workspace_git`、`tests.contracts.artifact_content`）、示例前端构建以及 Desktop 契约类型校验与前端构建。

需要数据库、容器、模型调用或真机环境的集成验证由各自脚本独立运行并记录，不包含在上述轻量 CI 检查中。

## 4. 分支保护规则

| 分支 | 保护规则 |
|---|---|
| `main` | 必须通过 PR 合并；强制要求 GitHub Actions 检查 `check` 通过；对管理员同样生效；禁止强推与删除 |
| `dev` | 禁止强推与删除；日常提交不要求 PR 或合并前检查 |

分支保护在 GitHub 仓库设置中配置并核对。若受账户权限或套餐限制无法开启某项规则，在 `PROJECT_PROGRESS.md` 如实记录限制。严禁使用 `--admin`、临时关闭保护或强推绕过规则。

## 5. 合并到 `main` 的流程

1. 将当前开发分支推送到远端，并创建指向 `main` 的 PR，写明主要改动、已跑验证和尚未覆盖的范围。
2. 检查远端最新状态，确保 PR 分支已经包含 `origin/main` 的最新提交；如落后，先在开发分支合并 `origin/main`、解决冲突、重新验证并推送。
3. 等待 PR 最新提交关联的全部 GitHub Actions 通过（尤其是必需项 `check`）。若存在失败、运行中、取消、跳过或缺失检查结果，不得合并。
4. PR 新增提交或 `main` 更新后，需重新核对提交包含关系和最新检查结果。
5. 经用户确认授权后执行正常合并（`dev` 长期复用，优先使用 merge commit 保留历史，不删除 `dev`），随后更新本地分支。

```powershell
git fetch origin
git switch dev
git merge --no-edit origin/main
git push origin dev
gh pr create --base main --head dev --title "交付当前阶段" --body-file <PR说明文件>
gh pr checks <PR编号> --required
```

## 6. 版本号与发布

- 软件采用语义版本号 `X.Y.Z`，Git tag 和 Release 名称使用 `vX.Y.Z`（开发阶段 `v0.y.z`，正式稳定版从 `v1.0.0` 起）。
- 设计文档版本（如 `v4.13` / `v4.13.x`）、软件版本、数据库迁移版本、DBOS SDK 版本、工作流应用版本和接口协议版本各自独立管理。
- 仅在用户明确要求发布时更新发布元数据、打 tag 或创建 Release。
