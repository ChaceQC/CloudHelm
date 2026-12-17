# P01.4 便签示例的构建前检查

2026-12-17（Asia/Shanghai）在 `dev` 工作区（起始提交 `6edda41`）核对了 [P02 的四份文件](../../implementation/p3-multi-agent-plan.md#p02-把工作分清楚)。[默认构建清单](../../../packages/contracts/p1/reference_build_scope.py)保留原有 9 条路径，新增 `frontend/src/api.ts` 和 `frontend/src/App.tsx`。前后端从同一份干净示例开始，四份文件可以分别改，也可以一起改。

## 检查方法

在 WSL Ubuntu-24.04 的仓库根目录用 `.venv/bin/python -B -`（Python 3.12.13）执行，调整清单前后各做一轮。

1. 用 `git archive --format=zip 6dd8b605a5cc4b7b641cc0f9b4f2633614c6e757:examples/standalone-project` 读取[导入版本](../../../modules/workspaces/reference_seed.py)。在内存中解包为 32 个相对路径及其原始字节，保留示例默认设置，未加 `cloudhelm.project.json`。
2. 用 `load_reference_assets` 返回的 `bundle_digest` 建立 `reference-public-assets-r2` 验收资料引用。先把原始文件交给 [Runner 的 `prepare_build`](../../../services/dev-runner/engineering_definition.py)，两轮都得到 `p1-build-definition-r1`。
3. 每次从原始输入复制一份，只在目标文件末尾追加一个换行（`b"\n"`），再调用 `prepare_build`。通过时逐个比对 Runner 保留的输入字节，并核对两份离线 Dockerfile 仍来自 `controlled_recipe`，配方摘要与试改前一致。
4. 比对 `REFERENCE_NOTES_DESCRIPTOR.mutable_path_globs` 和 `build.request` 的 `x-mutable-source-paths`，两轮中两者始终一致。

## 结果

下表同一行的多个文件分别修改，最后一行单独检查四个文件一起修改的情况。

| 试改的文件 | 调整前 | 调整后 |
| --- | --- | --- |
| `backend/app/routes.py`、`backend/openapi.json`、`frontend/index.html` | 通过 | 通过 |
| `frontend/src/api.ts`、`frontend/src/App.tsx` | `frontend_fixed_source_digest_mismatch` | 通过 |
| `backend/uv.lock`、`backend/pyproject.toml`、`backend/Dockerfile` | `backend_fixed_source_digest_mismatch` | 同样拒绝 |
| `frontend/package-lock.json`、`frontend/package.json`、`frontend/vite.config.ts`、`frontend/src/main.tsx` | `frontend_fixed_source_digest_mismatch` | 同样拒绝 |
| `frontend/Dockerfile` | `build_frontend_source_metadata_mismatch` | 同样拒绝 |
| P02 的两份后端文件和两份前端文件一起改 | `frontend_fixed_source_digest_mismatch` | 通过 |

试改只在内存中进行。`git status --short -- examples/standalone-project` 无输出，示例中除说明文档外的文件与导入版本逐字节一致。本次只验证构建前检查，未构建镜像或运行搜索验收。
