# 使用自定义服务名交付便签

以[便签示例](../standalone-project/)为项目根目录，保留其中的 `frontend/` 和 `backend/`，把本目录的 [Compose](compose.yaml) 和[项目描述](cloudhelm.project.json)放到根目录。独立验收包选择「便签应用（含服务改名版）」。

| 服务 | 来源与启动条件 |
| --- | --- |
| `store` | 已批准的 PostgreSQL 16.13 镜像。数据库名为 `reference_notes`，使用 `database` 卷 |
| `api` | `backend/` 的离线构建。等待数据库就绪，迁移进程使用该版本镜像。运行时额外提供 `backend` 网络别名，供原 Nginx 配置访问 |
| `web` | `frontend/` 的离线构建。等待 API 的 `/ready` 通过，再提供 `127.0.0.1:58140` 入口 |

请在独立环境首装。将数据库凭据保存在受保护的运行配置或环境密钥中，应用连接中的主机名使用 `store`，Hub 只登记版本引用。便签默认 SSH 引导使用 `postgres` 和 58080，本示例需要按[远端手册](../../docs/development/remote-agent.md)单独配置。不要给已有数据库改名或把其他环境的数据卷直接接到新安装上。

数据库升级沿用线性 Alembic 迁移链（例如从 `0002_add_updated_at_index` 升级至 `0003_notes_title`）。迁移结果丢失时按原操作 ID 查询，部分更新中断后先确认停止，再按现场状态审批恢复。示例不支持任意数据库、变更数据库所有者、改卷、先停旧应用再迁移或自动降级。更多支持范围见[支持矩阵](../../docs/acceptance/support-matrix.md)。
