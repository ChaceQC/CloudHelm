# 示例便签 HTTP 验收脚本（r1）

## 入口与修订

方法修订：`reference-http-r1.1`；需求修订：`reference-requirements-r1`。

本验收脚本依据 [`reference-requirements-r1`](../../../implementation/reference-requirements-r1.md) 独立编写，仅通过 HTTP 请求检查本地临时运行的示例便签实例，不导入或读取待测项目源码、迁移文件或构建上下文。

## 运行方式

在仓库根目录使用 Python 3.10 及以上版本运行：

```sh
python3 docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:8000
python3 docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:8000 --phase seed
# 仅重启 API 进程，保留同一份 PostgreSQL 数据。
python3 docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:8000 --phase verify-persisted
```

默认运行 `baseline` 阶段，检查健康与就绪状态、便签 HTTP 接口及参数校验边界值、测试标记清理，并确认前端首页 HTML 和一个同源 JavaScript 资源返回 HTTP 200（不包含界面交互或 Tauri/WebView 原生验证）。

验证重启后的数据持久化时，先执行 `seed`，在不重建数据库的前提下重启 API 进程，再执行 `verify-persisted`。脚本只能观察到重启后预置标记依然存在，无法自行证明进程确实重启过，因此需由执行人把两次输出与重启记录关联保存。`verify-persisted` 验证完成后只删除该预置持久化标记；`baseline` 也会在自身用例前后清理预留测试标题和该持久化标记。请始终在隔离的临时实例与数据库中运行。

验证 `REF-06` 依赖故障拒绝时，需分别准备“数据库不可用”和“缺少必需迁移 head”两种临时故障环境，在每种状态下单独执行：

```sh
python3 docs/acceptance/reference/r1/verify_http.py --base-url http://127.0.0.1:8000 --phase not-ready
```

每次执行均要求 `/health` 返回 200、`/ready` 返回 503。脚本只观测状态码，具体故障场景需由执行人与保存的结果关联登记。切勿对用户真实数据做故障注入。

## 结果绑定

脚本退出前输出一行紧凑 JSON，包含方法与需求修订号、用例总数以及通过/失败的用例名称；有失败用例时以非零状态码退出。输出中不打印响应体和异常文本。脚本还会对 HTTP 响应体筛查一组常见凭据字面量，但这种基础筛查范围有限，不能证明响应中绝对不含任何敏感信息。

## 断言范围与限制

覆盖范围与局限：

- 覆盖 `REF-02` 至 `REF-04` 的便签路由、CRUD、排序、服务端生成整数 ID、标题首尾去空格与长度限制、正文默认空值与大小限制、`PATCH` 字段规则、404 行为、UTC 响应时间戳以及重启 API 后的持久化。
- `baseline` 阶段会先按返回 ID 检查一对字典序倒排创建的标题，再删除核心 CRUD 测试便签并核对剩余存活记录，随后单独验证已删除记录返回 404。
- `REF-06` 仅观测正常态与外部构造故障态下 `/health` 和 `/ready` 的状态码，不会自动识别实际构造了哪类故障。
- 纯 HTTP 测试无法检查 Alembic 迁移图、数据库表结构、应用启动流程和 PostgreSQL 写入路径，也不能自行证明 API 进程经历过重启；持久化验证需配合临时 PostgreSQL 实例和人工重启记录，迁移与工具链需另行检查。
- `REF-01` 仅检查首页 HTML 和一个同源 JavaScript 资源能通过 HTTP 返回，不覆盖前端交互、错误提示体验和 Desktop 原生隔离验证。
- 不覆盖 `REF-05` 迁移结构以及 `REF-07` 依赖锁文件、Compose 和构建隔离检查。

本脚本本身不产生人工验收结论；修改断言规则时，需在锁定新候选和输入后发布新的方法修订号与 InputSet。
