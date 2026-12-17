# P03.2 第一轮后端自测

2026-12-17（Asia/Shanghai），在 WSL Ubuntu 24.04 用 Python 3.12.3 和 Docker Engine 29.1.3 检查后端开发 Agent 写好的代码。**服务端只查标题，9 次列表检查全部通过。** 本次未启动前端，前后端联调留到 P06。

## 输入和运行方式

从 CloudHelm `dev` 的 `2524f6d` 用 `git archive --format=zip 6dd8b605a5cc4b7b641cc0f9b4f2633614c6e757:examples/standalone-project` 读取[导入起点](p01-import.md)的 32 个文件。运行前后逐一比对路径和内容，只有下列两份文件改动，差异与[保存的补丁](round-1/backend.patch)一致。

| 文件 | 本次运行的 SHA-256 |
| --- | --- |
| `backend/app/routes.py` | `4984845cabe734194a298a4d015c5569709b3e9630c681812a995116db250e23` |
| `backend/openapi.json` | `a52b3ddc2ed25db3666cc2c57103920b800cc3a5ed525479174919d04b2595a9` |

复用 [P01 的后端镜像](p01-baseline.md) `cloudhelm-reference-backend:p0.2-r1`（`840e005fad4f`），将后端工作区的 `backend/app` 只读挂到 `/app/app`。临时 PostgreSQL 16.13（`5d143123fdf8`）使用内存文件系统，初始业务表为 0。数据库只监听容器内的 `127.0.0.1`，后端共用它的网络，主机只开放后端的 `127.0.0.1:32769`。

在同配置的一次性后端容器中执行 `alembic upgrade head`，查得版本 `0002_add_updated_at_index`。启动后端，等 `/ready` 返回 `{"status":"ready"}`。在 CloudHelm 仓库根目录运行以下检查，`files` 指向后端工作区根目录。

```bash
base=http://127.0.0.1:32769
python3 -B - "$base" "$files" <<'PY'
import json, sys
from pathlib import Path
from urllib.request import urlopen
with urlopen(sys.argv[1] + "/openapi.json", timeout=5) as response:
    assert json.load(response) == json.loads((Path(sys.argv[2]) / "backend/openapi.json").read_text(encoding="utf-8"))
PY
curl -fsS "$base/api/notes"
python3 -B docs/acceptance/p3/verify_search.py --base-url "$base" --round title
curl -fsS "$base/api/notes"
```

## 实际返回

`GET /openapi.json` 返回 200，解析后的完整内容与工作区文件一致。`GET /api/notes` 的 `q` 是可省略的字符串，默认值为 `""`。下表列出[样例](search-cases.json)每次查询返回的 ID 和标题，均为 HTTP 200。[检查脚本](verify_search.py)还比对了正文及排列顺序。

| 数据变化 | 请求 | 按顺序返回 |
| --- | --- | --- |
| 新增三条便签 | `GET /api/notes?q=周报` | 1 周报草稿。正文含“周报”的 2 会议记录未返回 |
| 将 ID 1 改名为“总结” | 同上 | `[]` |
| 新增“旅行安排” | 同上 | `[]` |
| 清空搜索词，再省略参数 | `GET /api/notes?q=`、`GET /api/notes` | 两次均为 1 总结、2 会议记录、3 购物清单、4 旅行安排 |
| 换用 A00c 样例 | `GET /api/notes` | 5 A00C Alder、6 a00c ALMANAC、7 A00C Birch |
| 不改数据 | `GET /api/notes?q=AL` | 5 A00C Alder、6 a00c ALMANAC |
| 搜索字面百分号 | `GET /api/notes?q=%25` | `[]` |
| 新增“完成 50%” | 同上 | 8 完成 50% |

脚本退出码为 0，前后两次独立查询都返回 `[]`。最后一次核对文件摘要时，终端给第二个路径附加了回车，去掉后重新核对两份文件，结果与运行前一致。本次容器和专用网络已移除。
