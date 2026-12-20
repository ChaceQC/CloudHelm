# P4 便签项目本机升级与恢复演练

2026-12-19 在本机 WSL Ubuntu-24.04 上完成两次独立首装。一次正常升级，另一次在升级时丢弃迁移响应，并让 Docker 拒绝创建前端。两次都保留了三条原有便签，升级后还能新增并读回第四条。故障环境只补建了前端，随后又成功部署了一版应用。

## 如何复现

在仓库根目录使用已安装项目依赖的 Linux Python 环境。本次使用 Python 3.12.13、Docker Engine 29.1.3 的 containerd 镜像存储、PostgreSQL 16.13 和 Alembic 1.20.0。Docker 通过 `/var/run/docker.sock` 访问，使用 systemd 管理容器。运行前须有空闲的 `127.0.0.1:58080` 以及下表中的本机镜像，脚本不从外网拉取镜像。

```bash
python -X utf8 -u -m scripts.p4_delivery_check
```

本次在 `dev` 的 `4cb3125` 工作区运行，包含同批尚未提交的 P4 改动。实际 Python 入口是 `~/.cache/cloudhelm-r04d-env/bin/python`。命令退出码为 `0`。

| 内容 | 后端 | 前端 | PostgreSQL |
|---|---|---|---|
| 本机镜像 | `cloudhelm-reference-backend:p0.2-r1` | `cloudhelm-reference-frontend:p0.2-r1` | `postgres:16.13` |
| 首装镜像的单平台摘要前 12 位 | `dc924d57fc9c` | `251cbc7dffc8` | `3102b2114b39` |
| 升级后 | `b292f319c284` | `176c23df845c` | `3102b2114b39` |
| 恢复后继续部署 | `b292f319c284` | `72918603fd25` | `3102b2114b39` |

[镜像准备脚本](../../../scripts/p4_delivery_images.py)核对完整的 `linux/amd64` 摘要，导出单平台 OCI 归档，在临时目录中添加升级层。后端按 [P09 的索引设计](../research/p09-migration-report.md)追加 `0003_notes_title` 迁移和 ORM 索引声明。两版前端分别在首页标题加入 `0003`、`0003-r2`，方便通过 HTTP 核对实际版本。后一版沿用相同的数据库版本。

## 实际运行结果

[演练脚本](../../../scripts/p4_delivery_check.py)使用 Remote Agent 的本机验证入口 `_LocalBackend` 处理归档、配置、迁移、服务更新和健康检查。两次首装分别使用独立的内部网桥、数据卷、容器和临时凭据，按顺序使用同一个回环端口。健康检查覆盖后端 `/health`、`/ready` 及通过 `FrontendLoopback` 访问的前端首页。另通过前端代理调用 `/api/notes`，逐条比对 ID、标题、正文和两个时间字段，其中两条便签同名。

| 场景 | 操作 ID | 健康观察时间（2026-12-19，UTC） | 采样次数 |
|---|---|---|---:|
| 正常环境首装 `0002_add_updated_at_index` | `d9fc9751946143a2b6471742a7a8b66d` | 05:02:11.391936Z 至 05:02:42.323482Z | 11 |
| 正常升级至 `0003_notes_title` | `52eece050521485cb47a2057bcccea04` | 05:02:58.519130Z 至 05:03:29.642312Z | 11 |
| 故障环境首装 `0002_add_updated_at_index` | `4d5b2401680e44b4bc78bc5e4c75bea4` | 05:03:56.477417Z 至 05:04:28.158878Z | 12 |
| 补建前端后核对 `0003_notes_title` | `0663bb9bf37f4d6b976ad1e6c47ca75f` | 05:04:45.042565Z 至 05:05:17.150072Z | 11 |
| 继续部署 `0003-r2` | `4ccd5050e9ec43b9bc821d7a9f1e21bf` | 05:05:34.665684Z 至 05:06:05.406289Z | 11 |

故障发生在操作 `616cd0672dc540558c744eafcc1ccb49`。这次操作未进入健康观察。

1. 数据库提交后，脚本丢弃 `Backend.execute` 返回的迁移结果，再用原操作 ID 和步骤输入摘要调用 `Backend.query`。新的查询容器读取数据库操作记录，确认版本与三项后置检查，返回 `succeeded`。没有重发迁移命令。
2. 脚本暂时移走本次安装的前端镜像标签。后端更新成功，旧前端被移除，Docker 拒绝创建新前端。原操作查询返回 `failed_known`。现场有 PostgreSQL 和新版后端，前端缺失，整个环境的 `release_id` 为空。
3. 恢复镜像标签后，`plan_steps(..., recovery_of=原操作 ID)` 只生成服务修复和健康检查两步，更新范围为 `["frontend"]`。修复前后后端容器 ID 相同，前端属于修复操作。数据库容器从首装到后续部署均未更换。
4. 查询 PostgreSQL 确认原索引 `ix_notes_updated_at(updated_at)` 保留，新增非唯一 B-tree 索引 `ix_notes_title(title, id)`。故障发生后、补建前端后和继续部署后，版本行的 `xmin` 均为 `749`，标题索引的 OID 均为 `16422`，版本行没有重写，索引没有重建。

两次运行结束后，按 `ch-8dc357d9a9f34cab8580f95089f6ad27` 和 `ch-ed2ba32e95ff4a099b7f25b620a282f2` 分别核对，容器、数据卷、网桥和临时镜像标签均已清理。临时目录已删除，回环端口已释放，原有三个镜像标签仍指向执行前的摘要。

## 覆盖范围

本次实际运行了 Docker、PostgreSQL、Nginx 和便签后端。脚本在本机为每次操作保存临时步骤记录，读取历史计划时将 `observations.RemotePlan.model_validate_json` 替换为按操作 ID 查询本次演练配方。服务归属、数据库状态及健康检查使用实际运行结果。迁移响应丢失通过丢弃返回值模拟，未断开真实网络连接。

本次没有创建正式候选、Release 或 Hub 审批记录，也没有沿用 P09 的验收结论。未覆盖独立目标机、专用 Docker 守护进程与整组资源配额、在线许可、跨进程恢复及 Desktop 展示。上述结果只用于核对[阶段分析第七节](../../implementation/p4-analysis.md#七我最建议先做的第一项任务)中的本机执行部分。
