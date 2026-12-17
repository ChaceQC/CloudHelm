# P01.2　便签示例改动前的运行结果

2026-12-17（Asia/Shanghai），在 WSL Ubuntu 24.04 用[本轮导入的项目](p01-import.md) `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11` 验证。原有便签功能通过了 43 项 HTTP 检查。**搜索“周报”时，服务端返回 HTTP 200，却把三条便签全部返回。** 前后端开发从这个版本开始。

## 构建和启动

使用 Docker Engine 29.1.3、Compose 2.40.3 和独立项目 `cloudhelm-p012`。启动前确认 58080 端口空闲，且该项目下没有容器和数据库卷。在导入的 `notes` 目录运行以下命令。

```bash
docker compose -p cloudhelm-p012 --progress plain build
```

前端完成了 `npm ci` 和 `npm run build`。构建开始约 4 分 47 秒后，后端仍在执行 `uv sync --locked --no-dev`，本次主动停止了该命令。未确认联网安装能否完成。

本机已缓存安装 uv 0.11.29 的镜像层和后端依赖包。逐一比对文件名和 SHA-256，Linux amd64 所需的 20 个 wheel 均与 `backend/uv.lock` 相符，`tzdata` 只在 Windows 使用。通过标准输入把离线安装命令交给 Docker，保留原始 Dockerfile 和依赖锁。

复现时，如果上一步已构建成功，可跳过下面的离线构建。使用离线构建时，将 `wheels` 指向已核对的包目录。

```bash
wheels="$HOME/.local/state/cloudhelm/python-dependency-seeds/24c0cd1fc33538a10d6ee316b64c85b2fdd4ad28111cbed58de4db9ac637a26b/wheels"
base=$(awk '/PYTHON_BASE_IMAGE:/ {print $2}' compose.yaml)
sed '/^RUN uv sync --locked --no-dev$/c\
RUN --mount=type=bind,from=wheels,target=/wheels uv venv --offline \&\& uv export --offline --frozen --no-dev --no-emit-project --format requirements-txt -o /tmp/locked.txt \&\& uv pip install --offline --no-index --find-links=/wheels --require-hashes -r /tmp/locked.txt' backend/Dockerfile |
docker build --progress plain --build-arg PYTHON_BASE_IMAGE="$base" --build-context wheels="$wheels" -t cloudhelm-reference-backend:p0.2-r1 -f - backend
```

启动数据库后执行迁移，再启动其余服务。

```bash
docker compose -p cloudhelm-p012 up -d postgres
docker compose -p cloudhelm-p012 run --rm backend alembic upgrade head
docker compose -p cloudhelm-p012 up -d --wait
```

Compose 新建了 `cloudhelm-p012_reference_db` 卷，Alembic 从空库依次执行 `0001_create_notes` 和 `0002_add_updated_at_index`。前端、后端和 PostgreSQL 都显示 `healthy`，镜像 ID 前缀依次为 `c5bed5aa1fc9`、`840e005fad4f` 和 `5d143123fdf8`。只有前端向主机提供 `127.0.0.1:58080`。运行前后导入项目的 `git status --porcelain` 均无输出。

## 原功能和搜索

在 CloudHelm 仓库根目录用 Python 3.12.3 运行[原有 HTTP 检查](../reference/r1/README.md)和[第一轮搜索检查](verify_search.py)。检查开始前和每次检查结束后各查询一次便签列表，三次均返回空数组。

```bash
base=http://127.0.0.1:58080
curl -fsS "$base/api/notes"
python3 -B docs/acceptance/reference/r1/verify_http.py --base-url "$base"
curl -fsS "$base/api/notes"
python3 -B docs/acceptance/p3/verify_search.py --base-url "$base" --round title
curl -fsS "$base/api/notes"
```

原有检查 `reference-http-r1.1` 默认阶段 `baseline` 通过 43/43 项。新增返回 201，读取和单字段编辑后回读均成功，删除返回 204，删除后再读返回 404。健康检查、数据库就绪检查、字段校验、排序、首页和同源 JavaScript 加载也通过。本次未执行重启持久化或依赖故障检查。

搜索脚本按[样例](search-cases.json)插入三条便签。第一次请求 `GET /api/notes?q=%E5%91%A8%E6%8A%A5`（搜索“周报”）返回 HTTP 200。下表保留响应中的 ID、标题、正文及顺序。

| ID | 标题 | 正文 | 第一轮只查标题时应返回 |
| --- | --- | --- | --- |
| 8 | 周报草稿 | 发给小组 | 是 |
| 9 | 会议记录 | 附周报 | 否 |
| 10 | 购物清单 | 空字符串 | 否 |

第一轮只应返回 ID 8。ID 10 的标题和正文都没有“周报”，说明这次查询没有按搜索词过滤。脚本在第一项断言失败，退出码为 1，尚未执行改名、新增、清空搜索词或 A00c 检查。后端访问日志显示，搜索失败后只删除了刚创建的 ID 8、9、10，各返回 204，随后 `GET /api/notes` 返回 HTTP 200 和 `[]`。

Windows 访问首页返回 HTTP 200，页面交互另行检查。完成页面检查后，在同一个 `notes` 目录执行 `docker compose -p cloudhelm-p012 down --volumes` 即可移除本次容器、网络和专用数据库卷。
