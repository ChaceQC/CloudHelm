# 全栈示例项目：便签

本目录提供 CloudHelm 首个端到端链路使用的可运行示例应用，包含 React/TypeScript 前端、FastAPI 后端、PostgreSQL 以及两条线性 Alembic 迁移脚本。对应的需求规格与外部验收脚本保存在 [需求规格](../../docs/implementation/reference-requirements-r1.md) 和 [外部验收入口](../../docs/acceptance/reference/r1/README.md)，不进入镜像构建上下文。

本示例只用于本地隔离测试与合成数据：入口绑定 `127.0.0.1:58080`，数据库不暴露宿主机端口且内部使用 trust 认证，不含用户认证，不适用于生产部署。后端启动时不会自动执行数据库迁移，必须显式运行。

在 WSL 的仓库根目录依次执行：

```bash
docker compose -f examples/standalone-project/compose.yaml build
docker compose -f examples/standalone-project/compose.yaml up -d postgres
docker compose -f examples/standalone-project/compose.yaml run --rm backend alembic upgrade head
docker compose -f examples/standalone-project/compose.yaml up -d --wait
python3 docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:58080
```

浏览器打开 `http://127.0.0.1:58080` 即可创建、编辑和删除便签。`/health` 检查 API 进程存活，`/ready` 检查数据库连接和迁移 head。执行 `docker compose -f examples/standalone-project/compose.yaml restart backend` 不会删除数据库卷，可用于验证重启后的数据持久化。

测试完成后，用 `docker compose -f examples/standalone-project/compose.yaml down --volumes` 定向清理本示例的容器与合成数据库，不影响其他项目。本目录中的 `0.0.0` 工程版本号与临时镜像标签仅作示例占位，不代表 CloudHelm 发布版本；完整来源、输入与支持范围见 [示例链路规格](../../docs/implementation/reference-chain.md)。
