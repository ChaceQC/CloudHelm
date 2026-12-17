# Hub 单 worker 入口

本入口用于在本地 WSL/Linux 环境下启动单进程 Hub worker，供开发和验证使用。它加载 Task 初始与控制流程、源码/工作区/构建/开发环境/部署等工程工作流，以及 `agent_runtime.advance.v1` 单轮模型执行（Agent 的内部启动方式、模型配置和限制见 [Runtime 说明](../../docs/development/p2-runtime.md)）。实际外部执行前会检查对应执行器是否已注册、业务前置条件是否满足以及存储是否就绪，缺少注册时不会开放对应执行能力。本进程不提供原始 DBOS 管理 API、数据库升级或备份恢复入口。

在已完成数据库初始化的仓库根目录中启动：

```bash
uv run --locked --offline --no-sync python -B -m services.hub-worker
```

数据库连接通过 `CLOUDHELM_WORKER_DATABASE_URL_FILE`（指向权限隔离的 UTF-8 凭据文件）或 `CLOUDHELM_WORKER_DATABASE_URL` 环境变量提供，二者只能配置一个。不要把凭据或连接串写入命令行参数、日志或诊断附件。如果运行环境继承了 `DBOS_*` 变量，进程会在读取其值前直接拒绝启动。

启动按以下顺序执行：校验数据库维护基线与 worker 角色 -> 获取当前安装 ID 对应的进程锁 -> 构造唯一 DBOS 应用 -> 注册各领域工作流 -> 配置监听队列 -> 执行 `DBOS.launch()` -> 注册并发限制。其中 `run_migrations=False`，序列化使用公开的 `DBOSPortableJSONSerializer`。工作流参数只传最小 ID：Task 工作流传 `command_id`，工程工作流传 `operation_id`，Agent 工作流传 `run_id`。领域工作流在所属模块中注册，工作区文件、源码字节、密钥与制品归档均不进入 DBOS 参数。

普通业务池有 2 个连接，控制池 1 个，DBOS 池 4 个，另有 1 个池外 LISTEN 连接。各池不启用 overflow。五个队列默认在进程内和全局都一次处理一项工作。仅在隔离实验库使用 `--experimental-parallel-models` 时，`models` 队列两处并发才会调到 2。`orchestration`、`control`、`engineering` 和 `maintenance` 仍逐项执行。SDK executor 最多使用 4 个线程。

`maintenance` 每分钟运行预览维护 `cloudhelm-preview-maintenance-v1` 和回复超时检查 `cloudhelm-reply-timeouts-v1`。一次最多标记 32 个到期的回复等待，已收到回复或已经关闭的等待会跳过。两项维护共用同一个 Worker。API 进程通过 DBOSClient 提交工作。

工程执行器通过 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 注册，配置格式、示例便签项目与种子仓库要求、同一挂载命名空间及开发存储约定见 [工程开发说明](../../docs/development/p1-engineering.md)。每次发起新的外部副作用前，worker 都会重新校验当前权限、Task 控制状态与输入以及原操作 ID；崩溃恢复时先按原操作 ID 查询实际结果，结果未知则保持阻塞。

进程锁存放在 `/home/cloudhelm/.local/state/cloudhelm/worker-locks`（目录权限 `0700`、锁文件权限 `0600`），文件名取安装 ID 的 SHA-256。同一安装下启动第二个 worker 会立即被拒绝；不会按 PID 或超时抢锁，也不要手动删除锁文件绕过。文件锁会一直持有到操作系统进程彻底退出，DBOS SDK 停止返回后仍不会提前释放。该机制仅防止同一本机账户与状态目录下重复启动，不是多机租约或高可用方案。

stdout 仅输出带 UTC 时间戳的状态事件和必要 ID。输出 `ready` 表示进程已完成启动和队列注册；如果配置了模型密钥文件，`ready` 会附带 `agent_model` 字段，标明当前加载的模型名（见 [模型设置](../../docs/development/p2-runtime.md#启动与上下文)）。发送 `SIGTERM` 或 `SIGINT` 触发安全退出，`--shutdown-grace-seconds` 控制等待 SDK 工作流收尾的超时时间（范围 0～30 秒，默认 10 秒）。`shutdown_requested` 只表示已收到停止信号，不代表进程已退出、Task 已完成或外部子进程已停机；集成脚本必须等待子进程真正退出后，再启动下一个实例。

基础生命周期检查借助临时数据库夹具运行：通过 `fixture.environment_for("worker")` 传入凭据文件引用，启动本入口并确认读到 `ready`；在同环境下再启动第二个进程，应返回 `worker_already_running`；向第一个进程发送 `SIGTERM` 并等待其退出，然后验证新实例能正常拿到锁。工作流消费、权限校验、取消与任务结果由各领域集成测试覆盖。
