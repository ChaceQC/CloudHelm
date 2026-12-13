# FastAPI 便签示例后端

本目录是 P0.2 阶段建立的示例便签后端，不是 CloudHelm 主体服务。Python 版本锁定为 3.12.13；FastAPI、SQLAlchemy、Alembic、Pydantic 与 psycopg 对齐根目录锁定版本，本目录单独维护 `uv.lock`。Dockerfile 中的 Python 基础镜像标签目前为候选版本，后续统一锁定。

在 WSL（Ubuntu-24.04）下进入本目录安装依赖：

```sh
uv sync --locked
```

配置环境变量 `DATABASE_URL`（驱动方案使用 `postgresql+psycopg://`）后，先显式运行数据库迁移，再启动 API：

```sh
uv run alembic upgrade head
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

连接串只从进程环境变量读取，不写入文件或日志。应用启动不会自动建表或升级表结构；当数据库不可用或未迁移到唯一 head 时，`/ready` 返回 503，而 `/health` 只报告 API 进程本身是否存活。

构建 Docker 镜像时以本目录为构建上下文。运行镜像不包含数据库地址，部署时由运行环境注入 `DATABASE_URL`；迁移通过同一镜像显式运行 `alembic upgrade head` 执行。本示例无身份验证，仅限本地隔离测试使用。
