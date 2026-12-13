# P0.1 组件与隔离环境基线

> 日期：2026-10-13（Asia/Shanghai）
> 工作包：P0.1-01
> 修订：未单列文档编号；实际组件版本以本文及依赖锁文件为准
> 设计依据：总体 v4.7；D01～D06 v4.7.0
> 首次环境诊断：2026-10-13T04:03:44.723695+00:00
> 说明：本文只记录环境观测与依赖锁定决策，各组件实际兼容性结论以六张 SDK 验证卡及集成汇总为准。

## 1. 实际环境

| 项 | 实际观测 | 适用范围与说明 |
| --- | --- | --- |
| WSL | Ubuntu-24.04，Ubuntu 24.04.4 LTS；WSL2 x86_64 | 仅用于本机隔离开发，不代替独立 Linux 主机 |
| 内核 | 6.18.33.2-microsoft-standard-WSL2，glibc 2.39 | 不推断对 rootless 构建、休眠检测或可信时钟误差的支持 |
| 仓库 | Windows `E:\Project\CloudHelm`；WSL `/mnt/e/Project/CloudHelm` | 当前 `dev` 分支；起始提交 `c7da7fb423cf37a76fa11006e0986e2a572b052d` |
| 资源 | WSL 可见内存 7531MiB、Swap 2048MiB；E 盘初始可用约 163GiB | 低于 D03/D06 的 4 核 8GiB 平台基线，不用于容量验收 |
| Docker | WSL 内 `/usr/bin/docker`，本地 Linux daemon；client/server 29.1.3 | overlayfs、cgroup v2；不读取宿主其他容器配置 |
| Compose/Buildx/BuildKit | Compose 2.40.3+ds1-0ubuntu1~24.04.1；Buildx 0.30.1；默认 docker driver 的 BuildKit v0.26.2 | Compose 集成另行验证；默认 builder 可用不代表 rootless BuildKit 可用 |
| Git/uv | Git 2.43.0；uv 0.11.29 | 使用系统 Git 与 `uv` 管理 Python 解释器和依赖 |
| JS/Rust | PATH 中的 npm 11.6.2 来自 `/mnt/d/node-v24.13.0-win-x64/npm`；Linux 下 `node`、`rustc`、`cargo` 不可调用 | P0.1 阶段尚无前端或 Rust 工程，后续在对应工程阶段安装并验证工具链 |

验证期间通过单独的 `wsl.exe -d Ubuntu-24.04 --exec /bin/sleep infinity` 进程保持 WSL 发行版存活。首次命令返回后曾发生 WSL 自动关闭导致数据库容器 `Exited(0)`，因此恢复实验前须先确认本项目 PostgreSQL 处于 healthy 状态，避免把 WSL 退出误判为 DBOS worker 故障。

## 2. 版本、来源和许可

以下 Python 依赖均已核对 PyPI 元数据并完成 `uv sync`，`uv.lock` 记录了包括间接依赖在内的完整解析结果与包哈希。安装或导入成功只代表环境就绪，实际行为兼容性以六张 SDK 验证卡为准。

| 组件 | 锁定版本 | 许可及来源 | 使用说明 |
| --- | --- | --- | --- |
| CPython | 3.12.13 | [PSF](https://docs.python.org/3/license.html)；uv 解释器清单 | 本项目独立安装，不从其他项目继承 |
| PydanticAI slim | 2.55.0 | MIT；[PyPI](https://pypi.org/project/pydantic-ai-slim/2.55.0/)、[DBOS 接入](https://ai.pydantic.dev/durable_execution/dbos/) | 仅安装 `openai` / `dbos` extras；工具、历史与检查点逐项验证 |
| DBOS Python / DBOSClient | 3.2.0 | MIT；[PyPI](https://pypi.org/project/dbos/3.2.0/)、[事务入队接口](https://docs.dbos.dev/python/reference/client#enqueue_in_transaction) | 公开接口接受同一 SQLAlchemy Connection/Session，不直接写内部表 |
| Pydantic | 2.14.1 | MIT；[PyPI](https://pypi.org/project/pydantic/2.14.1/) | 用于数据模型校验，不替代业务鉴权 |
| SQLAlchemy | 2.1.4 | MIT；[PyPI](https://pypi.org/project/SQLAlchemy/2.1.4/) | 同库短事务；兼容性绑定 SDK-01 |
| psycopg / binary | 3.3.6 | LGPL-3.0-only；[PyPI](https://pypi.org/project/psycopg/3.3.6/) | WSL PostgreSQL 实际驱动；后续打包需遵守其许可证 |
| FastAPI / Alembic | 0.143.0 / 1.20.0 | MIT；[FastAPI](https://pypi.org/project/fastapi/0.143.0/)、[Alembic](https://pypi.org/project/alembic/1.20.0/) | 版本已锁定；本阶段尚未建立产品 API 与业务迁移链 |
| OpenAI SDK / HTTPX | 3.29.0 / 0.28.1 | Apache-2.0 / BSD-3-Clause；[OpenAI](https://pypi.org/project/openai/3.29.0/)、[HTTPX](https://pypi.org/project/httpx/0.28.1/) | 自定义 Responses 服务能力以 SDK-02 实测结果为准 |
| PyYAML / RFC8785 | 6.0.3 / 0.1.4 | MIT / Apache-2.0；[PyYAML](https://pypi.org/project/PyYAML/6.0.3/)、[RFC8785 源码许可](https://github.com/trailofbits/rfc8785.py/blob/main/LICENSE) | 用于安全 YAML 解析与 JCS 规范化摘要 |
| PostgreSQL | 16.13，Debian 16.13-1.pgdg13+1 | [PostgreSQL License](https://www.postgresql.org/about/licence/)；[官方镜像](https://hub.docker.com/_/postgres) | 同库部署，业务 schema 与系统 schema 分离 |
| Docker / Compose / Buildx / BuildKit | 29.1.3 / 2.40.3 / 0.30.1 / 0.26.2 | Apache-2.0；[Moby](https://github.com/moby/moby)、[Compose](https://github.com/docker/compose)、[Buildx](https://github.com/docker/buildx)、[BuildKit](https://github.com/moby/buildkit) | 仅锁定实测环境版本，不代表 rootless 或任意 Compose 特性均已支持 |
| Git / uv | 2.43.0 / 0.11.29 | GPL-2.0 / MIT 或 Apache-2.0；[Git](https://git-scm.com/about/free-and-open-source)、[uv](https://github.com/astral-sh/uv) | 后续 JS 工程使用 npm、Rust 工程使用 Cargo 管理依赖 |

数据库镜像锁定为 `postgres:16.13@sha256:5d143123fdf80462d1778cd4f24b9f7ca13c87174bca19141fb194c5a1ebca59`，已核对镜像 tag、digest 与数据库内实际返回的版本号。

## 3. 隔离启动、诊断与数据隔离

实验工程位于根目录 `pyproject.toml`，以非打包的 `uv` 工程管理；其中版本号 `0.0.0` 仅用于本地实验元数据，不是 CloudHelm 正式发布版本。`.python-version` 用于锁定 Python 解释器，`uv.lock` 用于锁定依赖解析结果，两者各司其职。

`infra/p0/compose.yaml` 仅启动本项目专用的临时 PostgreSQL 容器：宿主机端口限制在 `127.0.0.1:55432`，数据放在 `tmpfs`，资源硬限为 256MiB 内存与 1 vCPU。`trust` 认证仅用于不含真实密钥的本地隔离实验，不用于 Hub 或生产库。各项实验使用独立的 schema，系统 schema 初始化与版本信息记录在对应的 SDK 验证卡中。容器停止并移除后会清空本轮运行数据，验证证据以脱敏卡片和输入清单形式留存。

启动、诊断与关闭步骤见 [P0 集成验证使用说明](../../development/p0-seams.md)。诊断脚本只输出版本、运行范围、连通性与汇总计数，不读取 `.env`、Docker 认证配置、用户凭据或其他项目的数据库。

授权测试使用的模型为当前 Codex 自定义 Responses 服务下的 `gpt-6-luna`（reasoning 设为 `max`）。模型配置路径作为外部环境输入传入，不将配置文件或密钥复制进仓库；凭据只在获准发起请求的步骤内读取，缺少 usage 时保留 `unknown`/`null`。离线入口默认不发起真实模型调用，`--live` 仅用于明确授权的测试批次，实际请求上限与 usage 由 SDK-02 记录。

## 4. 版本分类、限制与后续计划

| 版本类别 | 当前状态与范围 |
| --- | --- |
| 设计文档 | 总体 v4.7 / D01～D06 v4.7.0，本阶段未改动设计规则 |
| 实验输入与协议草案 | 实验输入 `p0.1-public-inputs-r1`、协议草案 `p0-draft-r1`，不属于正式执行协议 |
| DBOS SDK 与系统 schema | SDK 3.2.0；通过公开 migration 创建实验专用 schema，具体修订与序列化方式由验证卡记录 |
| 工作流应用版本 | 仅注册隔离实验用的名称和版本，尚未制定产品 `application_version` 兼容窗口 |
| 业务迁移与软件版本 | 尚未建立产品 Alembic 迁移链、正式软件发布版本及 Desktop 原生支持结论 |

P0.1 不支持的模型、工具、检查点与恢复入口已在对应验证卡中明确拦截。后续由 P0.2 提供示例项目与实际主机拓扑，P0.3 确定生产身份权限、可信时间误差、保留策略、步骤运行上限及阶段出口标准。基础设施负责人负责补齐独立主机与前端/Rust 工具链；Runtime、数据库与执行器负责人在依赖版本、输入或环境变化时复核对应验证卡；阶段出口由项目负责人确认。

版本迭代后按 `AGENTS.md` 规定，按标签和摘要定向清理不再使用的旧开发镜像（本阶段仅使用基础镜像，尚未产生旧开发镜像），不使用全局 `docker system prune` 影响其他项目。
