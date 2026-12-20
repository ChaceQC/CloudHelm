# 离线备份与隔离还原

用 `python -B -m scripts.p4_backup` 分别保存 Hub、单个项目或执行器账本。每次还原都要新建目录，恢复 PostgreSQL 时还要新建库。工具不会启动 API、Worker、Remote Agent，也不会切换项目流量。

## 1. 先确定范围和恢复目标

按 [D05 §9](../design/05-security-sync-operations.md#9-备份与旧控制面恢复) 分开登记三份 `BackupPolicy`。恢复项目数据时只处理这个项目。原执行器账本丢失后，用找回的记录核对曾经执行过的操作。

| 范围 | 负责人 | 一次备份包含的内容 | 何时备份 |
|---|---|---|---|
| Hub | 平台管理员 | 同一库中的业务和 DBOS 数据、托管 Git、制品目录和索引、版本及凭据托管编号 | 本次在写入用户并将工作流入队后停写，备份一次 |
| 单个项目 | 项目数据负责人 | 独立 PostgreSQL 业务库、上传文件、对象存储导出和业务文件卷 | 本次在删除订单前备份一次 |
| 执行器 | 目标机管理员 | 一份 Remote Agent 或 Runner 的 SQLite 账本，另附维护、交还或资源记录目录 | 本次在模拟丢失账本前备份一次 |

本地演练每次保留一套，验完随临时目录清理。三类数据各自要求恢复点距模拟故障不超过 **60 秒**，从故障到隔离环境验数通过不超过 **120 秒**。演练只使用临时数据和私有目录，未建立异地副本，未启用备份加密。生产保护状态仍为**未保护**。

接入实际环境前，负责人要登记允许停写的时间、备份频率、保留期、异地加密存储位置、密钥托管位置及生产 RPO/RTO。保留与备份匹配的代码提交或镜像，另行保管模型加密密钥、数据库凭据、证书和身份恢复材料。定期在异地副本上复核恢复时间，计入重新建立执行器信任、重新审批和恢复业务流量所需的时间。

## 2. 准备备份

在 WSL Ubuntu 24.04 的仓库根目录使用当前版 `uv` 虚拟环境和 PostgreSQL 16 客户端。按[安装说明](p1-hub.md#2-数据库初始化)使用 PostgreSQL 16.13 或更高的 16.x 补丁版本。以下示例假定已激活虚拟环境，路径变量均指向 Linux 文件系统，`$BACKUPS` 和 `$REVIEW` 是已经建好的私有父目录。

1. 先停写。Hub 要停 API、Worker、执行器通道和对 Git、归档目录的写入。项目要同时冻结业务库和文件写入，按同一时间点导出对象和挂载卷。账本要暂停新操作和维护记录写入。核实进程都已停写后登记 `--freeze-id`，直到备份结束再解除。命令本身不会替你暂停服务。
2. 只传专用数据目录。Hub 的 Git 和制品根目录由当前账号持有，权限为 `0700`。项目将上传文件、对象和业务文件卷按子目录整理到 `$PROJECT_DATA`，不要包含 PostgreSQL 数据目录。没有外部文件时给一个空目录。符号链接、特殊文件和常见密钥路径会被拒绝，其他自定义密钥文件需要提前分开。
3. 按对象设置 libpq 的 `PGHOST`、`PGPORT`、`PGUSER` 和指向私有凭据文件的 `PGPASSFILE`。凭据文件使用 `0600`，放在备份范围外。命令只接收库名。`--code-ref` 填实际部署的提交或镜像摘要，`--escrow-id` 只填凭据托管登记编号。

```bash
PGUSER=cloudhelm_migrator python -B -m scripts.p4_backup hub "$BACKUPS/hub-01" \
  --database cloudhelm --git "$GIT_ROOT" --artifacts "$ARTIFACT_ROOT" \
  --code-ref "$HUB_COMMIT" --freeze-id hub-stop-01 --escrow-id hub-keys-01

PGUSER="$PROJECT_BACKUP_ROLE" python -B -m scripts.p4_backup project "$BACKUPS/orders-01" \
  --database orders --project-id orders --data "$PROJECT_DATA" \
  --code-ref "$PROJECT_COMMIT" --freeze-id orders-stop-01 --escrow-id orders-keys-01

python -B -m scripts.p4_backup ledger "$BACKUPS/remote-01" \
  --executor-id "$EXECUTOR_ID" --ledger "$LEDGER_DIR/ledger.sqlite3" --records "$RECORDS" \
  --code-ref "$EXECUTOR_COMMIT" --freeze-id remote-stop-01 --escrow-id remote-identity-01
```

项目备份账号需要读取全部项目数据。Hub 使用维护账号。工具导出 PostgreSQL 只读事务的快照，再用一次 `pg_dump --format=custom --snapshot` 保存整个数据库。Hub 会逐一检查已登记的 Git 仓库和构建制品，制品缺失或与登记不符时报告不可用并中止。执行器用 SQLite 备份接口合并已提交的 WAL 数据，检查完整性并记录表名和版本。没有独立维护记录目录时可省略 `--records`，有多份账本时每份单独备份。

完成时会生成 `manifest.json`。清单记录对象、停写编号、托管编号、UTC 时间、运行版本、目录、权限、文件大小和 SHA-256。Hub 另记业务版本、DBOS SDK、DBOS 迁移表读数、工作流 `application_version` 和 PydanticAI 版本。安装记录的 `dbos_schema_version` 可以为空。把输出的 `manifest_sha256` 单独保存到可信登记处。

## 3. 核对和还原

`list` 只列目录中已有清单和备份耗时。`verify` 需要从可信登记处取回的摘要，核对清单和所有文件，并检查 PostgreSQL 归档目录或 SQLite 完整性。实际还原会自动执行同样的检查。

```bash
python -B -m scripts.p4_backup list "$BACKUPS"
python -B -m scripts.p4_backup verify "$BACKUPS/hub-01" --digest "$HUB_SHA256"
```

只还原来自可信来源的归档。将 libpq 连接改到隔离的 PostgreSQL 实例，补丁版本不得低于备份时的版本。核对同版代码或镜像、凭据托管和实际安装标识后再开始。

还原账号要能连接 `postgres` 并建库。恢复 Hub 前，按[安装脚本](../../scripts/cloudhelm_stack.py)建立 `cloudhelm_migrator`、`cloudhelm_api`、`cloudhelm_worker` 和 `cloudhelm_dbos_runtime` 四个角色，并确保还原账号能切换到 `cloudhelm_migrator`。不要预建目标库或对它执行数据库初始化。

```bash
python -B -m scripts.p4_backup restore "$BACKUPS/hub-01" \
  --digest "$HUB_SHA256" --database recovered_hub --to "$REVIEW/hub"
python -B -m scripts.p4_backup restore "$BACKUPS/orders-01" \
  --digest "$PROJECT_SHA256" --database recovered_orders --to "$REVIEW/orders"
python -B -m scripts.p4_backup restore "$BACKUPS/remote-01" \
  --digest "$LEDGER_SHA256" --to "$REVIEW/remote"
```

还原时工具先核对复制出的文件，再创建初始禁止连接的新库，撤销 `PUBLIC` 权限后用 `pg_restore --single-transaction` 写入。已有库和目录不会被覆盖。发生错误时，新建的目录或数据库可能保留供排查，确认原因后换新目标重试。

- **Hub** 返回 `recovery_required` 和 `recovery_id`。工具先单独提交隔离状态，再核对版本、Git 和制品。核对通过后，恢复审计记录本次清单摘要。将 `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` 指向新库的维护连接文件，执行 `python -B -m scripts.p4_recovery inspect`。核清旧进程、授权、工作流、会话、等待和新身份前，保持 API 与 Worker 停止。
- **项目** 返回 `isolated`。逐项比对行数、关键记录、迁移版本和上传文件。项目还原未复制原账号授权，切回前要重配权限。获批方案须写明恢复点之后哪些新写入会丢失。
- **执行器** 返回 `review_only`。只将 `ledger.review.sqlite3` 和附加记录用于盘查，不能把它直接放回运行目录。丢失账本后用新身份接入，核对宿主进程、容器、资源占用和维护锁。无法核清交还记录时保持普通部署和应急禁用。

## 4. 重复演练

WSL 中使用普通用户，确保本地 Docker 已有仓库指定的 PostgreSQL 16.13 镜像。执行以下命令即可在两个先后创建的临时容器中完成演练。

```bash
.venv/bin/python -B -m scripts.p4_backup_drill
```

演练使用私有 Unix 套接字，关闭容器外部网络，不映射宿主端口。脚本在原库写入用户、通过 DBOS 客户端入队，另建项目库写入两条订单和上传文件，再写 Remote Agent 账本及维护记录。备份后模拟删除订单和丢失原目录，销毁原库容器后再从备份还原。

2026-12-19 在 WSL Ubuntu 24.04、Python 3.12.13、PostgreSQL 16.13 和 16.16 客户端上完成演练。各列单位为秒。

| 对象 | 备份 | 还原命令内部耗时 | 恢复点距故障 | 故障到隔离验数 | 核对结果 |
|---|---:|---:|---:|---:|---|
| Hub | 0.274 | 0.823 | 9.148 | 18.429 | 用户和 Git 仓库找回，队列保持 `ENQUEUED`，运行账号无连接权限，恢复审计的清单摘要相符 |
| 单项目 | 0.107 | 0.188 | 0.350 | 22.995 | 误删的订单和另一条订单都在，上传文件内容一致 |
| 执行器 | 0.033 | 0.006 | 0.383 | 18.429 | SQLite 中的环境记录和单独的维护记录都能读取 |

三项均达到本次演练目标。故障时间取模拟误删或移除原目录的开始时刻，验数时间取三类数据全部核对完成的时刻。该时段包含更换数据库容器、启动还原命令和核对业务数据。完整脚本用时 105.771 秒，还包括初始化、本地列表与清单检查、拒绝覆盖同名库和目录、缺少上传文件时拒绝还原，以及清理临时环境。

这次只用了一个空的 Git 裸仓库和空制品目录，尚未测量已登记 Git 项目和大体积 OCI 归档的恢复时间。未演练异地取回、密钥找回、新执行器接管、恢复业务流量和正式环境容量。

## 5. 在 Desktop 离线查看恢复点和演练结果

在 Desktop 连接页展开「离线查看备份与恢复演练」。Hub 停机时也能打开。每次粘贴一条完整的 JSON 输出，或选择只含这条输出的 UTF-8 `.json` 文件。只使用可信的维护命令输出，不要导入 `manifest.json`、备份内容、日志或凭据。

1. 先导入第 3 节的 `list` 输出，从「选择恢复点」查看对象、时间、备份耗时、清单摘要和恢复影响。时间按本机时区显示。每次导入列表都会替换当前恢复点及其核验、还原记录，所有恢复点重新显示为「未核对」。
2. 从可信登记处取回摘要，在 WSL 执行 `verify`。导入它的输出后，Desktop 按清单摘要选中对应恢复点。已经执行过隔离还原时，还可以导入 `restore` 的输出，查看还原结果、耗时和 Hub 恢复编号。核验只反映命令执行时的情况，实际还原前仍需核对备份和可信摘要。
3. 导入第 4 节 `p4_backup_drill` 的输出，查看三类对象的实测耗时和达标情况。多次导入时保留完成时间最近的一份。演练使用独立的临时数据，与选中的恢复点无关，生产保护状态仍为「未保护」。

Desktop 只在当前页面内存中保留展示所需的数据，不上传或保存导入内容。点击「清空记录」或离开连接页即可清除。备份、核验和还原均由有权限的维护人员在 WSL 执行。

## 6. 启动前比对任务和目标机

还原 Hub 后，保持 API、Worker 和原执行器通道停机。目标机停止派发和本机维护操作，保留 Docker、应用和数据库的实际运行状态。直到授权完成前都要保持停写。下例在同版代码的仓库根目录执行，使用私有目录和 `jq`。

### 准备两份独立来源

- 还原库的维护连接文件仍由 `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` 指定。如果备份里有任务，用 `$CURRENT_HUB_FILE` 指向原安装停写后最新库的维护连接文件。维护命令用只读事务查询这个库，要求安装 ID 相同、模式为 `ready`，且 API 和 Worker 已断开。还原库自身不能作对照。原库丢失时，需先从独立材料找回最新记录并确认时间点。无法判断备份之后是否又有任务完成时，保留隔离。
- 每台已登记的目标机都要用当前账本和实际容器重新盘点。先执行下列命令获取本次还原的请求。缺少盘点资料时 `inspect` 返回 1，标准输出中仍有 `target_requests`。逐台设置 `$REMOTE_INSTALLATION_ID`，只把对应的请求文件通过可信渠道交给该机管理员。

```bash
umask 077
python -B -m scripts.p4_recovery inspect > "$REVIEW/inspect.json"
jq -e --arg id "$REMOTE_INSTALLATION_ID" '.target_requests[$id]' \
  "$REVIEW/inspect.json" > "$REVIEW/request.json"
```

### 在每台目标机上盘点

由 Remote Agent 的运行账号执行。将 `$REQUEST_FILE` 指向刚收到的请求，`$REMOTE_CONFIG` 指向本机现有的私有配置。盘点程序用维护模式打开原账本，调用 Remote Agent 的容器和数据库查询逻辑，核对本机维护锁、未结束操作和额外环境。它不连接 Hub，也不领取许可或执行迁移。

```bash
umask 077
python -B -m scripts.p4_restore_compare --request "$REQUEST_FILE" \
  --config "$REMOTE_CONFIG" > "$INVENTORY_FILE"
```

命令成功后，把盘点文件通过可信渠道送回维护人员。请求摘要绑定本次恢复编号、安装和环境清单，文件未签名，需由维护人员确认来源。账本找不到、现场变化或盘点失败时，先核对原操作，重新盘点。不要把旧账本副本放回运行目录。

### 回到还原库核对

```bash
python -B -m scripts.p4_recovery inspect \
  --current-hub-file "$CURRENT_HUB_FILE" --target-inventory "$INVENTORY_FILE"
```

每台安装各传一次 `--target-inventory`。没有任务时可省略 `--current-hub-file`，没有远端安装时可省略 `--target-inventory`。查看 `blockers` 决定如何处理。

| 检查结果 | 处理方式 |
|---|---|
| `task_inventory_missing`、`task_installation_mismatch` | 找到同一安装最新的任务记录。 |
| `changed_tasks` | 对照任务 ID、状态和完成报告编号。已有完成报告时禁止重新派发旧任务，优先在最新库核清后重新备份。 |
| `target_inventory_scope`、`target_inventory_mismatch` | 确认每台安装都提供了本次请求对应的文件，逐项核对安装、执行器版本号和绑定。 |
| `target_unresolved`、`changed_environments` | 核对维护交还、原操作、实际服务、环境修订和数据库版本。数据库已变更时按原操作查询迁移结果，不能重放旧迁移。 |

没有阻塞项后，再按 [Worker 恢复说明](../../services/hub-worker/README.md#还原旧备份)逐项审批。授权时传入相同的连接文件和盘点文件，命令会重新查询最新库、读取盘点文件并核对 `review_digest`。若现场发生变化，重新采集盘点文件并重新检查。比对程序不会改写任务、部署或 DBOS 记录。复现步骤见[旧备份与较新现场演练](../acceptance/p4/restore-compare.md)。
