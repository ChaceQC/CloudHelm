# Hub 单 worker 入口

本入口用于在本地 WSL/Linux 环境下启动单进程 Hub worker，供开发和验证使用。它加载 Task 初始与控制流程、源码/工作区/构建/开发环境/部署等工程工作流，以及 `agent_runtime.advance.v1` 单轮模型执行（Agent 的内部启动方式、模型配置和限制见 [Runtime 说明](../../docs/development/p2-runtime.md)）。实际外部执行前会检查对应执行器是否已注册、业务前置条件是否满足以及存储是否就绪，缺少注册时不会开放对应执行能力。本进程不提供原始 DBOS 管理 API、数据库升级或备份恢复入口。

在已完成数据库初始化的仓库根目录中启动：

```bash
uv run --locked --offline --no-sync python -B -m services.hub-worker
```

数据库连接通过 `CLOUDHELM_WORKER_DATABASE_URL_FILE`（指向权限隔离的 UTF-8 凭据文件）或 `CLOUDHELM_WORKER_DATABASE_URL` 环境变量提供，二者只能配置一个。不要把凭据或连接串写入命令行参数、日志或诊断附件。如果运行环境继承了 `DBOS_*` 变量，进程会在读取其值前直接拒绝启动。

启动时先校验数据库版本与 Worker 角色，获取当前安装的进程锁，然后通过 DBOS 客户端核对当前应用版本、定时任务和 `ENQUEUED`、`DELAYED`、`PENDING` 工作流。业务工作流必须与 `WorkflowBinding`、应用名、版本和队列相符。核对失败时在 `DBOS.launch()` 前退出，保留原工作流和检查点。

核对通过后，Worker 注册领域工作流、配置监听队列、调用 `DBOS.launch()` 并设置并发限制。启动使用 `run_migrations=False` 和 `DBOSPortableJSONSerializer`。Task 工作流传 `command_id`，工程工作流传 `operation_id`，Agent 工作流传 `run_id`。工作区文件、源码字节、密钥与制品归档均不进入 DBOS 参数。

普通业务池有 2 个连接，控制池 1 个，DBOS 池 4 个，另有 1 个池外 LISTEN 连接。各池不启用 overflow。六个队列默认在进程内和全局都一次处理一项工作。仅在隔离实验库使用 `--experimental-parallel-models` 时，`models` 队列两处并发才会调到 2。`orchestration`、`control`、`engineering`、`validation` 和 `maintenance` 仍逐项执行。SDK executor 最多使用 4 个线程。

`maintenance` 每分钟运行预览维护 `cloudhelm-preview-maintenance-v1` 和回复超时检查 `cloudhelm-reply-timeouts-v1`。一次最多标记 32 个到期的回复等待，已收到回复或已经关闭的等待会跳过。两项维护共用同一个 Worker。API 进程通过 DBOSClient 提交工作。

工程执行器通过 `CLOUDHELM_ENGINEERING_REGISTRY_FILE` 注册，配置格式、示例便签项目与种子仓库要求、同一挂载命名空间及开发存储约定见 [工程开发说明](../../docs/development/p1-engineering.md)。每次发起新的外部副作用前，worker 都会重新校验当前权限、Task 控制状态与输入以及原操作 ID；崩溃恢复时先按原操作 ID 查询实际结果，结果未知则保持阻塞。

进程锁存放在 `/home/cloudhelm/.local/state/cloudhelm/worker-locks`（目录权限 `0700`、锁文件权限 `0600`），文件名取安装 ID 的 SHA-256。同一安装下启动第二个 worker 会立即被拒绝；不会按 PID 或超时抢锁，也不要手动删除锁文件绕过。文件锁会一直持有到操作系统进程彻底退出，DBOS SDK 停止返回后仍不会提前释放。该机制仅防止同一本机账户与状态目录下重复启动，不是多机租约或高可用方案。

stdout 仅输出带 UTC 时间戳的状态事件和必要 ID。输出 `ready` 表示进程已完成启动和队列注册；如果配置了模型密钥文件，`ready` 会附带 `agent_model` 字段，标明当前加载的模型名（见 [模型设置](../../docs/development/p2-runtime.md#启动与上下文)）。发送 `SIGTERM` 或 `SIGINT` 触发安全退出，`--shutdown-grace-seconds` 控制等待 SDK 工作流收尾的超时时间（范围 0～30 秒，默认 10 秒）。`shutdown_requested` 只表示已收到停止信号，不代表进程已退出、Task 已完成或外部子进程已停机；集成脚本必须等待子进程真正退出后，再启动下一个实例。

基础生命周期检查借助临时数据库夹具运行：通过 `fixture.environment_for("worker")` 传入凭据文件引用，启动本入口并确认读到 `ready`；在同环境下再启动第二个进程，应返回 `worker_already_running`；向第一个进程发送 `SIGTERM` 并等待其退出，然后验证新实例能正常拿到锁。工作流消费、权限校验、取消与任务结果由各领域集成测试覆盖。

## 还原旧备份

按[备份和还原说明](../../docs/development/p4-backup.md)在隔离实例还原数据库和文件。原 Hub 停写后保持离线。还原工具将新库标为 `recovery_required`，撤销旧设备会话、授权委托、Runner 和 Remote Agent 通道凭据，并更换事件流 ID。客户端下次连接要重新登录并获取快照。

在 Linux 上用 `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` 指向还原库的私有维护连接文件，运行以下命令。第一次检查还没有提供停写记录，会返回 `blocked` 和退出码 1。保留报告，用 `target_requests` 在每台已登记的目标机上盘点。检查不会启动 Worker。

```bash
.venv/bin/python -B -m scripts.p4_recovery inspect
```

1. 对照备份清单检查 `manifest_sha256` 和 `installation_id`。核对备份后发生的任务完成、取消、合入、审批、模型请求、费用、撤权及凭据轮换。旧库无法说明备份后发生了什么，缺少后续记录时先保留隔离。
2. 对照执行器账本、运行进程、工作盘、服务和实际数据库版本核对原操作。保留用户已接管的工作区和原会话等待条件。检查 `blockers`，其中包括尚未核清的写操作、运行中的 Run、未释放的资源、未结束的预览和不兼容工作流。存在阻塞项时命令返回 1，授权也会拒绝。优先在原环境按原操作 ID 核对后重新备份，或选取已核清的恢复点。不能直接修改 DBOS 表。
3. 对每个 `runner_pools` 条目，按 [Runner 换绑步骤](../../docs/development/p4-runner.md#还原-hub-后更换登记)，使用本次报告顶层的 `hub_incarnation` 和原 `resource_generation` 加一。在每台宿主完成换绑后，把新的私有登记文件交给维护人员。对每个 `remote_targets` 条目，核对目标安装、服务现状和本机维护锁定，停用旧控制面连接。
4. 逐项确认 `workflows` 中的工作流可以继续。一个 Worker 会消费整个应用的队列，漏掉任何一项都不能启动。已有操作结果不明时不批准重放。

按[任务和目标机比对说明](../../docs/development/p4-backup.md#6-启动前比对任务和目标机)准备材料。即使备份中没有任务，也要核对最后停写时的记录。下例使用原库最后停写时通过 `export-inventory` 另存的文件和独立保管的 `inventory_sha256`。若直接查询原库，在 `inspect` 和 `authorize` 两处都将整项 `--task-inventory` 换成 `--current-hub-file "$CURRENT_HUB_FILE"`。

```bash
.venv/bin/python -B -m scripts.p4_recovery inspect \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE"
```

若仅差一个已验收、已合入任务的完成记录，先按[补记说明](../../docs/development/p4-backup.md#仅补记一个任务的完成记录)核对并批准 `restore-completion`。补记需要停写文件，完成后仍为 `recovery_required`，须重新运行 `inspect`。无法查明差异时保持隔离。

只有报告为 `reviewed` 且 `blockers` 为空时，才将最新的 `review_digest` 填入 `$REVIEW_DIGEST` 并授权。下面假设有一个待恢复工作流、一台 Runner 宿主和一个远端安装。按实际数量重复相应参数，没有该类对象时省略。刚补记完成记录的库没有待恢复工作流，应省略 `--allow-workflow`。

```bash
.venv/bin/python -B -m scripts.p4_recovery authorize \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE" \
  --review-digest "$REVIEW_DIGEST" \
  --allow-workflow "$WORKFLOW_ID" \
  --registration-file /etc/cloudhelm/host-recovered.json \
  --verified-target "$REMOTE_INSTALLATION_ID"
```

授权会重新读取任务来源和目标机盘点文件。报告变化时返回 `recovery_review_changed`，仍有阻塞项时返回 `recovery_unresolved`。漏报或多报工作流、远端安装，缺少宿主登记或沿用旧登记，都会被拒绝。每个远端安装都要同时提供 `--target-inventory` 和 `--verified-target`，Hub 不会远程连接目标机。

成功时，工具将核对摘要和批准范围写入维护审计，更新 Runner 登记，恢复 `ready` 并授予 API 与 Worker 连接权限。命令不会启动进程。按[独立 Runner](../../docs/development/p1-independent-runner.md)和 [Remote Agent](../../docs/development/p1-remote-agent.md) 的说明重新登记通道凭据，核对还原后的数据目录和运行账号连接，再启动同版 API 与 Worker。

用本次还原返回的 `recovery_id` 查询授权记录和工作流状态，运行期间也可查询。

```bash
.venv/bin/python -B -m scripts.p4_recovery status --recovery-id "$RECOVERY_ID"
```

`authorized` 表示授权已记录。逐项检查 `workflows` 的 `state` 和对应业务结果。仍为 `ENQUEUED` 的工作流还在排队，查不到状态的工作流需继续核对。查询只列本次批准的工作流。示例见[还原后启动并重启 Worker](../../docs/acceptance/p4/restore-resume.md)。

## 切换开发版本

先停 API 和其他写入入口，让同版 Worker 处理完队列，再停止 Worker。将维护连接指向旧版库，用旧版代码运行以下只读检查。

```bash
.venv/bin/python -B -m scripts.p4_recovery check-switch
```

有未完成工作流、旧进程连接或执行结果待核对时，先留在原版本处理。检查通过后按[开发版切换说明](../../docs/design/05-security-sync-operations.md#102-开发版切换)为新版准备空库。旧版检查点仍由原版本保管。
