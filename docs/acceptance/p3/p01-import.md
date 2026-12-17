# P01.2　便签示例的导入与依赖核对

2026-12-17，在 WSL Ubuntu 24.04 用 Python 3.12.13 和 Git 2.43.0 执行。CloudHelm 位于 `dev`，HEAD 为 `6edda417a1a74fbc628a288b4fba080338474208`，工作区有未提交修改。[导入器](../../../modules/workspaces/source_import.py) 从当前仓库的 Git 对象读取[种子提交](../../../modules/workspaces/reference_seed.py)。临时字典只提供这一次操作对应的来源，未连接 Hub 数据库，未验证项目登记、权限或存储配额。

| 核对项 | 实际结果 |
| --- | --- |
| 种子 | `6dd8b605a5cc4b7b641cc0f9b4f2633614c6e757:examples/standalone-project` |
| 查询结果 | `p01-import-r1` 返回 `published`，查询记录与导入结果一致 |
| 独立项目的 `main` | `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`，克隆后 `git status --porcelain` 无输出 |
| 种子子树、导入树和克隆树 | 均为 `44fb9a050992e7e0e858f8eee535e0d8d151b628`，32 个文件，共 139037 字节 |
| `backend/uv.lock` SHA-256 | `ee1eaa6cb0a358d724f8a553265cf59b411248ece569d9bca05f44ae649e7bd2` |
| `frontend/package-lock.json` SHA-256 | `21b2a52e6e77526a24821f558a7a34b7b02766a0917c5a95d980f879c88e4ad4` |

## 依赖版本

以下版本取自克隆项目的两份依赖锁、Dockerfile 和 `compose.yaml`。本步未构建或启动容器。

- 后端用 Python 3.12.13 和 uv 0.11.29。锁定 Alembic 1.20.0、FastAPI 0.143.0、psycopg 和 psycopg-binary 3.3.6、Pydantic 2.14.1、SQLAlchemy 2.1.4、Uvicorn 0.54.0。
- 前端用 Node.js 22.23.2。锁定 React 和 React DOM 19.1.1、TypeScript 5.9.2、Vite 6.4.4、`@vitejs/plugin-react` 4.7.0、`@types/react` 19.1.10、`@types/react-dom` 19.1.7。
- Compose 以摘要指定 Python、Node.js、Nginx 1.29-alpine 和 PostgreSQL 16.13 镜像。

## 复现导入

在 WSL 的 CloudHelm 仓库根目录执行以下命令。需要已安装项目依赖的 `.venv` 和包含上述种子提交的 `.git`。每次在 WSL 用户主目录创建一个新目录，输出的 `notes` 路径是后续构建和复制工作区的起点。

```bash
.venv/bin/python -B - <<'PY'
from pathlib import Path
from subprocess import check_output, run
from tempfile import mkdtemp
from modules.workspaces.git_objects import managed_repository_slot
from modules.workspaces.source_import import ReferenceImportSpec, ReferenceSourceImporter
from packages.contracts.p1.workspace_git import RegisteredGitSource

root = Path(mkdtemp(prefix="cloudhelm-p01-", dir=Path.home()))
print(root, flush=True)
store = root / "git"
store.mkdir(mode=0o700)
source = RegisteredGitSource(
    project_id="p01-notes", source_id="p01-reference", source_revision=1,
    kind="managed_bare", target_branch="refs/heads/main", object_format="sha1",
    access_mode="read_write",
)
op = "p01-import-r1"
ops = {op: ReferenceImportSpec(source=source)}
importer = ReferenceSourceImporter(store, Path.cwd(), ops.__getitem__)
receipt = importer.import_reference(op)
status = importer.query(op)
importer.close()
assert status.state == "published" and status.receipt == receipt
print(status.state, receipt.import_commit, receipt.tree_id, receipt.file_count, receipt.total_bytes)
bare = store / managed_repository_slot(source)
repo = root / "notes"
run(["git", "clone", "--no-local", bare, repo], check=True)
seed_tree = check_output(["git", "rev-parse", f"{receipt.seed_commit}:{receipt.seed_prefix}"], text=True).strip()
assert seed_tree == receipt.tree_id == check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, text=True).strip()
assert check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip() == receipt.import_commit
assert not check_output(["git", "status", "--porcelain"], cwd=repo)
print(bare, repo)
run(["sha256sum", "backend/uv.lock", "frontend/package-lock.json"], cwd=repo, check=True)
PY
```
