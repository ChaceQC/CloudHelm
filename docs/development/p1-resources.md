# 共享宿主资源与 Runner 开发说明

首次安装先按[资源账本初始化与恢复](p4-runner.md)运行一次 `initialize`。普通启动只打开原账本。旧安装缺少预留条数时先按手册处置，不能重建空账本。

本文对应 P1 共享资源模块（早期验证绑定 `0.5.0`/`0006`；当前初装见 [Hub 说明](p1-hub.md)）。scratch 后端用 `p1-resources-r1`，分维释放和工程专用后端用 r2。宿主查询读数见 [D01 验证记录](../acceptance/d01.md)，远端部署资源校验见 [Remote Agent 说明](p1-remote-agent.md)。

## 1. 注册与申请

维护者在 Linux 原生文件系统准备一份私有 JSON（目录 `0700`、文件 `0600`、硬链接数 1、禁符号链接），格式匹配 `modules.execution.cli.LocalRunnerConfiguration`，含 `pool`、`runner` 和预定义 `argv`（禁放密钥、数据库 URL 或用户自定义命令；镜像须绑精确 image ID）。

`pool` 记宿主机 ID、资源预算、实测总容量、未知占用上界、Hub `incarnation` 和 `generation`；`runner` 绑同宿主池、执行器 ID、最大资源向量、CPU period、镜像和配方摘要。每台独立节点单独实测登记，同机所有 Runner 归同一个池；常规字段不能靠重复注册覆盖。

开启预览槽走专用维护命令：先停原 `ResourceHost`，留着原登记文件再写目标登记文件，只允许改四处——把池预算/实测容量和唯一 development Runner 的 `preview_slots` 从 `0` 改为 `1`、容量修订号加 1、更新本次实测引用、指定 root 管理的预览代理服务 cgroup：

```bash
# 用原 migrator 配置和两份私有登记文件；代理服务和托管存储须先就绪
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host enable-preview-slot \
  --registration-file <original-private-host-registration.json> \
  --preview-registration-file <target-private-host-registration.json>
```

命令依次拿宿主机启动锁、本地账本锁和 Hub 池行锁，确认两端未释放预留一致后再先写本地 SQLite、再写 Hub 数据库。如果中途结果不明，保持服务停着并用相同两份文件重试恢复；成功后换目标文件启动 `ResourceHost`。

常规池与 Runner 注册用 `migrator` 角色：

```bash
$UV run --locked python -m modules.execution.cli register --registration-file /private/runner.json
```

只部署应用的宿主也要登记资源池。维护者按 [PoolRegistration](../../packages/contracts/p1/resource_protocol.py) 准备文件，运行 `uv run --locked python -m modules.execution.cli register-pool --registration-file /private/pool.json`。同机的多个安装和 Runner 使用同一个 `physical_host_id`，共用一份实测容量和配置上限。使用 `connect-runner` 新装构建节点时，脚本会一并登记资源池。

1. 在项目的「操作状态核对」查 `operation_id`，确认操作由任务、项目、测试会话还是环境管理。取消来源任务不会停止独立的发布验证。
2. 发起操作的账号用 `POST /api/operations/{operation_id}/resource-reservations` 申请资源。带上 `Idempotency-Key`，填写原操作的 `operation_request_digest`、到期时间和整组需求。Hub 一次检查 CPU、内存、进程数、磁盘、槽位和互斥项。任何一项不够，整组申请失败。
3. 收到 `202` 后用同一路径的 `GET` 查占用。按任务查看关联记录用 `GET /api/tasks/{task_id}/resource-reservations`。Runner 核对进程时使用返回的 `reservation_id`。

每一项可分配额度都取配置上限和实测容量的较小值，再扣掉线上服务、保留磁盘、未释放的预留和未知占用的上限。若无法确定上限，先核查现场。共享工作盘只扣一次，关闭预览或结束开发任务不会归还工作盘。

## 2. 执行与状态核对

以下命令由执行器控制进程以 `worker` 角色运行（不是模型或沙箱工具）。父级 systemd 资源组由特权控制器管，容器内以 UID 65534 跑；同机所有 Runner 共用同一个本地账本目录（默认 `/home/cloudhelm/.local/state/cloudhelm/resources/<observed-host-id>/`）：

```bash
$UV run --locked python -m modules.execution.cli accept --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli start --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli query --registration-file /private/runner.json --reservation-id RESERVATION_ID
$UV run --locked python -m modules.execution.cli stop --registration-file /private/runner.json --reservation-id RESERVATION_ID
```

`start` 前会复核权限、任务状态、截止时间、维护状态、能力和物理余量。丢了响应先 `query` 原 `reservation_id`，不要另建新操作；`unknown`/`orphaned`/`releasing` 继续占配额和冲突锁。即使一时找不到容器也不能当成“未启动”，遇账本丢失或无法确认停机时保留现场暂停新分配，绝不手动删 SQLite 账本腾空间。

## 3. 支持范围与验证方式

scratch 后端只跑预设只读根容器（断网、无宿主卷，`/work` 和 `/dev/shm` 硬限与 cgroup 内存/CPU/PID 硬限同时生效）；构建和持久化数据走下文工程专用后端。

纯函数决定测试见[日常检查](checks.md)，历史 P1.3-01 联调脚本与结果见 [P1.3-01 记录](../acceptance/p1/p1-3-01.md) 和 [T-SIM-06 说明](../implementation/t-sim-06-resources.md)。

## 工程专用后端执行

新项目用 r3 规格存储：维护者在 WSL PID 1 的挂载命名空间运行 `create-pool --managed-docker`。Root host 的私有配置（`HostConfiguration`）至少登记两个 Runner：
- `linux-development-storage-r1`：绑定真实 storage ref，声明磁盘上限；
- `linux-systemd-docker-development-r1`：同池同宿主，绑定同一 storage ref 及 `storage_owner_reservation_id`。

池内核算涵盖 backing 全额、瞬态磁盘、未释放预留和未知占用上界 `U`（例如 4GiB 池直接拒绝总硬限 5GiB 的组合任务）。启动命令（root，与 PID 1 同挂载命名空间，只开本机 Unix Socket）：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host register --registration-file <private-host-registration.json>
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host serve --registration-file <private-host-registration.json>
```

追加专用构建存储时，先停 `ResourceHost` 并核对运行中任务，建好空 r3 卷后准备目标登记文件（追加新的存储与构建 Runner，池容量修订加 1），运行：

```bash
uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host add-build-storage \
  --registration-file <original-private-host-registration.json> \
  --build-registration-file <target-private-host-registration.json>
```

工程登记用 `p1-engineering-registration-r2`，附带 `resource_runner_id`、`storage_runner_id` 和 `storage_owner_reservation_id`。共用托管 `dockerd` 时，所有运行中或开着自动重启的容器必须归属当前 cgroup；已停止容器不占进程配额，但磁盘仍计入 backing owner。

需要调整 Runner 配额时，先按原预留核对进程停止和磁盘回收情况，再申请新资源。停止进程只归还计算资源。磁盘未回收时，剩余字节继续计入用量。
