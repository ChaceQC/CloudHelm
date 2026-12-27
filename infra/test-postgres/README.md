# 临时测试数据库与初始化

本目录提供 WSL（Ubuntu-24.04）下使用的临时 PostgreSQL 测试环境，仅用于本地开发验证，不用于 s2413 部署或生产环境。镜像版本锁定为 PostgreSQL 16.13（具体摘要见 Compose 文件），数据目录和 PostgreSQL 临时目录均挂载在 tmpfs 上。脚本直接连接本机 `/var/run/docker.sock`，默认监听 `127.0.0.1:55433`；端口已被占用时直接报错，不会复用已有实例。

`compose.yaml` 读取 `CLOUDHELM_TEST_PG_PORT`（本机监听端口）和 `CLOUDHELM_TEST_PG_RUNTIME_DIR`（存放临时密码文件 `bootstrap_password` 的运行目录），两个环境变量由 `tests.fixtures.database` 在临时运行目录中自动写入。

在仓库根目录执行数据库基础检查：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.database.init_and_roles
```

集成测试可以通过上下文管理器共用同一个临时 PostgreSQL 实例：

```python
from tests.fixtures.database import database_fixture

with database_fixture() as fixture:
    api_settings = fixture.settings("api")
    worker_settings = fixture.settings("worker")
    maintenance_settings = fixture.settings("migrator")
    # 传递给子进程时，只使用 fixture.environment_for(role) 返回的 *_URL_FILE 变量。
    # 不要打印 settings.url、展开密码文件，也不要把连接串写入命令行参数。
```

每个实例使用唯一的 Compose 项目名和独立 Linux 运行目录，自动生成的凭据文件权限为 `0600`、目录权限为 `0700`，均位于仓库之外。退出上下文时只清理当前实例的容器、网络和运行目录；如果无法确认容器已停止，会保留恢复材料并报错，不会执行全局 prune。

`database.settings.load_database_settings(role)` 支持 `api`、`worker`、`migrator` 三种角色，分别读取 `CLOUDHELM_API_DATABASE_URL`、`CLOUDHELM_WORKER_DATABASE_URL`、`CLOUDHELM_MIGRATOR_DATABASE_URL` 或对应的 `_FILE` 环境变量；每个角色必须且只能配置其中一个来源。凭据文件须为 UTF-8 编码，只在调用时读取，异常信息不会回显原值。

维护任务使用 `create_engine_from_settings(settings, purpose="maintenance")`。对已创建的数据库实例可执行初始化或查看状态：

```bash
python -B -m database.manage initialize --operation-id initialization-001
python -B -m database.manage status
```

这两个命令要求使用独立的 `cloudhelm_migrator` 角色及对应配置。初始化会先获取平台排他维护锁，再执行业务 Alembic 迁移与公开的 `DBOS.migrate()`，不会启动 worker。如果初始化中途中断，可通过 `status` 查看上次的初始化操作 ID，再传入相同的 `--operation-id` 断点续接；遇到来源不明的既有 schema、版本基线不一致或跨 DBOS SDK 大版本升级时，会直接拒绝。当前新库迁移基线（`0001_hub_baseline`）、工作流应用版本和 DBOS SDK 版本说明见 [Hub 数据库初始化](../../docs/development/hub.md#2-数据库初始化与-10-个-dbos-队列)。未通过公开接口查到的精确 DBOS 系统 schema 版本号保持 `null`。

API 与 worker 启动前须在短事务内调用 `database.readiness.assert_runtime_ready(connection, role=...)`；维护命令须调用 `require_maintenance_role(connection)` 和 `assert_schema_ready(connection)`。普通 worker 还必须设置 `run_migrations=False`，由 SDK 检查系统表迁移是否就绪；本测试环境不创建业务 worker 入口。

| 数据库角色 | 连接上限 | 用途说明 |
| --- | ---: | --- |
| `cloudhelm_api` | 6 | 最多 2 个 API 进程，各占普通池 2、控制池 1 |
| `cloudhelm_worker` | 16 | 单 worker：业务池、DBOS 池、池外监听及独立 `remote_http` 控制池（与 `database.readiness.ROLE_CONNECTION_LIMITS` 一致） |
| `cloudhelm_migrator` | 4 | 维护池 2；SDK 迁移时的临时连接计入同一上限 |

PostgreSQL 的 `max_connections=32` 仅用于当前测试环境，不代表生产容量指标。运行角色没有 DDL、创建角色或 schema 所有权。命令、事件、审计、完成报告等不可变记录只允许读取和追加，常规业务变更按表和列开放更新，维护基线表仅允许维护角色写入。初始化完成后会收窄 DBOS 系统表的默认权限，禁止运行角色修改迁移记录或清空系统表。

业务迁移脚本是静态快照，不导入可变化的业务元数据。后续结构变更按线性 revision 追加；首个迁移不提供 downgrade，也不支持从此处执行备份恢复、跨 SDK 升级或自动修复未知数据库。
