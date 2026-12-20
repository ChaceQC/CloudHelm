# 离线备份与隔离还原

用 `python -B -m scripts.p4_backup` 分别保存 Hub、节点上的 OCI 镜像归档、单个项目或执行器账本。**日常 Hub 备份包含制品索引，默认不带镜像文件。** 需要保留原版镜像时，在保存归档的节点另做一份 `oci` 备份。

每次还原都要新建目录，恢复 PostgreSQL 时还要新建库。工具不会启动 API、Worker、Remote Agent，也不会切换项目流量。

## 1. 先确定范围和恢复目标

按 [D05 v4.8.0 §9](../design/05-security-sync-operations.md#9-备份与旧控制面恢复) 分别登记 Hub、项目和执行器的 `BackupPolicy`。需要保留原版镜像时，另记制品所在节点、备份范围和保留期。恢复项目数据时只处理这个项目。原执行器账本丢失后，用找回的记录核对曾经执行过的操作。

| 范围 | 负责人 | 一次备份包含的内容 | 何时备份 |
|---|---|---|---|
| Hub | 平台管理员 | 同一库中的业务和 DBOS 数据、配置记录、托管 Git、制品索引、版本及凭据托管编号 | 在 Hub 和 Git 停写后备份 |
| OCI 镜像归档 | 制品所在节点的管理员 | 按 `storage_id` 选取的归档及其镜像记录，省略 `--storage-ids` 时备份整个制品库。同一备份内的相同内容只保存一次 | 需保留原版镜像时，确认归档已写完并暂停制品库写入和清理 |
| 单个项目 | 项目数据负责人 | 独立 PostgreSQL 业务库、上传文件、对象存储导出和业务文件卷 | 业务库和文件同时停写后备份 |
| 执行器 | 目标机管理员 | 一份 Remote Agent 或 Runner 的 SQLite 账本，另附维护、交还或资源记录目录 | 暂停新操作和维护记录写入后备份 |

第 4 节的本地演练每次保留一套，验完随临时目录清理。Hub、单个项目和执行器账本各自要求恢复点距模拟故障不超过 **60 秒**，从故障到隔离环境验数通过不超过 **120 秒**。这次计时不含独立 OCI 副本。演练只使用临时数据和私有目录，未建立异地副本，未启用备份加密。生产保护状态仍为**未保护**。

接入实际环境前，负责人要登记允许停写的时间、备份频率、保留期、异地加密存储位置、密钥托管位置及生产 RPO/RTO。保留与备份匹配的代码提交或镜像，另行保管模型加密密钥、数据库凭据、证书和身份恢复材料。定期在异地副本上复核恢复时间，计入重新建立执行器信任、重新审批和恢复业务流量所需的时间。

## 2. 准备备份

在 WSL Ubuntu 24.04 的仓库根目录使用当前版 `uv` 虚拟环境和 PostgreSQL 16 客户端。按[安装说明](p1-hub.md#2-数据库初始化)使用 PostgreSQL 16.13 或更高的 16.x 补丁版本。以下示例假定已激活虚拟环境，路径变量均指向 Linux 文件系统，`$BACKUPS` 和 `$REVIEW` 是已经建好的私有父目录。

1. 先停写。Hub 要停 API、Worker、执行器通道和对 Git 的写入。备份 OCI 或迁移整包时，另停对应制品库的写入和清理。项目要同时冻结业务库和文件写入，按同一时间点导出对象和挂载卷。账本要暂停新操作和维护记录写入。核实进程都已停写后登记 `--freeze-id`，直到备份结束再解除。命令本身不会替你暂停服务。
2. 只传专用数据目录。Hub 的 Git 和节点的制品根目录分别由执行备份的账号持有，权限为 `0700`。`$ARTIFACT_ROOT` 指向制品库，里面是按 `oci-<摘要>` 命名的目录。项目将上传文件、对象和业务文件卷按子目录整理到 `$PROJECT_DATA`，不要包含 PostgreSQL 数据目录。没有外部文件时给一个空目录。符号链接、特殊文件和常见密钥路径会被拒绝，其他自定义密钥文件需要提前分开。
3. 仅在备份或还原数据库时设置 libpq 的 `PGHOST`、`PGPORT`、`PGUSER` 和指向私有凭据文件的 `PGPASSFILE`。凭据文件使用 `0600`，放在备份范围外。命令只接收库名。`--code-ref` 填实际部署的提交或镜像摘要，`--escrow-id` 只填凭据托管登记编号。

下面的 `oci` 示例在制品所在节点执行，只备份一个项目的一版镜像。先核对项目、Release 和构建节点，将该版后端、前端和 PostgreSQL 的 `storage_id` 分别填入三个变量。要保留多个版本，把各版用到的 ID 都列在 `--storage-ids` 后，也可以重复传这个参数。

```bash
PGUSER=cloudhelm_migrator python -B -m scripts.p4_backup hub "$BACKUPS/hub-01" \
  --database cloudhelm --git "$GIT_ROOT" \
  --code-ref "$HUB_COMMIT" --freeze-id hub-stop-01 --escrow-id hub-keys-01

python -B -m scripts.p4_backup oci "$BACKUPS/oci-01" \
  --executor-id "$EXECUTOR_ID" --artifacts "$ARTIFACT_ROOT" \
  --storage-ids "$BACKEND_STORAGE_ID" "$FRONTEND_STORAGE_ID" "$POSTGRES_STORAGE_ID" \
  --code-ref "$EXECUTOR_COMMIT" --freeze-id node-stop-01 --escrow-id node-keys-01

PGUSER="$PROJECT_BACKUP_ROLE" python -B -m scripts.p4_backup project "$BACKUPS/orders-01" \
  --database orders --project-id orders --data "$PROJECT_DATA" \
  --code-ref "$PROJECT_COMMIT" --freeze-id orders-stop-01 --escrow-id orders-keys-01

python -B -m scripts.p4_backup ledger "$BACKUPS/remote-01" \
  --executor-id "$EXECUTOR_ID" --ledger "$LEDGER_DIR/ledger.sqlite3" --records "$RECORDS" \
  --code-ref "$EXECUTOR_COMMIT" --freeze-id remote-stop-01 --escrow-id remote-identity-01
```

项目备份账号需要读取全部项目数据。Hub 使用维护账号。工具导出 PostgreSQL 只读事务的快照，再用一次 `pg_dump --format=custom --snapshot` 保存整个数据库。执行器用 SQLite 备份接口合并已提交的 WAL 数据，检查完整性并记录表名和版本。没有独立维护记录目录时可省略 `--records`，有多份账本时每份单独备份。

### 选择镜像的保存方式

- **日常 Hub 备份**逐一检查已登记的 Git 仓库，从同一数据库快照读取 `build.content_verified` 事件。在清单的 `postgresql.hub.artifact_index` 中按事件 ID 保存项目、构建操作和各角色的制品记录，包括 `storage_id`、归档摘要、镜像身份和平台。即使节点离线也能备份索引。
- **节点独立副本**用 `oci` 读取本机制品库。`--executor-id` 只登记来源，命令不会查询项目归属。省略 `--storage-ids` 前，确认有权备份库中所有项目。重复 ID 只处理一次，指定的归档缺失时中止备份，不生成 `manifest.json`。
- **迁移整包**可在上面的 `hub` 命令中加 `--artifacts "$ARTIFACT_ROOT"`。这会原样复制整个制品目录，按构建登记逐份核对并记录 `verified_artifacts`。若登记的归档缺失或不符，整包备份会中止。已有整包仍按原清单取回。

节点独立副本中的 `archives/oci-<摘要>.json` 记录原摘要、长度、镜像身份以及按原顺序排列的 tar 文件头和成员摘要。`sha256/` 按内容摘要保存各成员，同一压缩层只写一次。

完成时会生成 `manifest.json`。清单记录对象、停写编号、托管编号、UTC 时间、运行版本、目录、权限、文件大小和 SHA-256。Hub 另记业务版本、DBOS SDK、DBOS 迁移表读数、工作流 `application_version` 和 PydanticAI 版本。安装记录的 `dbos_schema_version` 可以为空。把输出的 `manifest_sha256` 单独保存到可信登记处。

### 在原 Hub 最后一次停写时另存记录

即使备份中没有任务，也要查明备份后是否新增任务或改过权限。平台管理员在原库仍可用时，停止所有写入，确认 API 和 Worker 已断开。原库须处于 `ready`。把 `$CURRENT_HUB_FILE` 指向原库的私有维护连接文件，`$HUB_SHA256` 取自准备还原的备份清单登记，`$FINAL_FREEZE_ID` 填最后一次停写的登记编号。

在备份目录外的私有目录中指定一个新文件 `$TASK_INVENTORY`。命令用只读事务导出任务状态、各类操作摘要和每个已完成任务的原报告、授权依据及事件编号。文件权限为 `0600`，已有文件不会被覆盖。

```bash
umask 077
CLOUDHELM_MIGRATOR_DATABASE_URL_FILE="$CURRENT_HUB_FILE" \
  python -B -m scripts.p4_recovery export-inventory \
  --freeze-id "$FINAL_FREEZE_ID" --manifest-sha256 "$HUB_SHA256" --to "$TASK_INVENTORY"
```

确认返回 `exported`，核对任务数、完成报告数和等待本机确认的交还审批数 `handback_approvals`。导出的 JSON 含业务和授权资料，命令不会自动加密或传输。加密后保存到原机之外，解密凭据另行托管。

在独立可信处登记输出中的 `installation_id`、`freeze_id`、`captured_at`、`manifest_sha256` 和 `inventory_sha256`。保留停写和后续启停记录，以便确认导出后一直没有恢复写入。若重新开放过写入，下次停写时须重新导出。

## 3. 核对和还原

`list` 只列目录中已有清单和备份耗时。`verify` 使用可信登记处的摘要核对清单、文件内容和权限。对数据库和账本还会检查 PostgreSQL 归档目录或 SQLite 完整性。对 OCI，会核对每份归档记录和去重后的成员文件，实际重建镜像归档在 `restore` 时进行。还原前工具会自动重新执行清单检查。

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

还原数据库时，工具先核对复制出的文件，再创建初始禁止连接的新库，撤销 `PUBLIC` 权限后用 `pg_restore --single-transaction` 写入。已有库和目录不会被覆盖。发生错误时，新建的目录或数据库可能保留供排查，确认原因后换新目标重试。

- **Hub** 返回 `recovery_required` 和 `recovery_id`。工具先单独提交隔离状态，再核对版本和 Git。日常备份从还原库重建制品索引，与清单逐项比对。整包则检查 `$REVIEW/hub/artifacts` 下的原归档。核对通过后，恢复审计记录本次清单摘要。将 `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` 指向新库的维护连接文件，执行 `python -B -m scripts.p4_recovery inspect`。核清旧进程、授权、工作流、会话、等待和新身份前，保持 API 与 Worker 停止。
- **项目** 返回 `isolated`。逐项比对行数、关键记录、迁移版本和上传文件。项目还原未复制原账号授权，切回前要重配权限。获批方案须写明恢复点之后哪些新写入会丢失。
- **执行器** 返回 `review_only`。只将 `ledger.review.sqlite3` 和附加记录用于盘查，不能把它直接放回运行目录。丢失账本后用新身份接入，核对宿主进程、容器、资源占用和维护锁。无法核清交还记录时保持普通部署和应急禁用。

### 核对节点并按需取回 OCI

还原 Hub 后，先按发布记录和制品索引核对原节点上仍可用的归档。确实缺失时，按执行器 ID 和所需的 `storage_id` 选择独立副本。从登记处取回这份副本自己的 `$OCI_SHA256`，在隔离环境执行以下命令，无需连接数据库。

```bash
python -B -m scripts.p4_backup verify "$BACKUPS/oci-01" --digest "$OCI_SHA256"
python -B -m scripts.p4_backup restore "$BACKUPS/oci-01" \
  --digest "$OCI_SHA256" --to "$REVIEW/oci"
```

命令按记录顺序重组每份 tar，核对原归档的 SHA-256、长度、各层和镜像身份。返回 `isolated` 后，`$REVIEW/oci` 就是隔离制品库。逐项比对发布记录和 `$REVIEW/oci/<storage_id>/receipt.json` 中的 `archive_digest`、`manifest.digest`、`config.digest`、`image_id` 和 `platform`。工具不会替换节点目录、加载 Docker 镜像或批准部署。

缺少原制品时，仍可查询历史记录，不能凭索引部署或回退。若只剩源码和索引，重新构建后须重新验证并发布。演练时分别记录 Hub 恢复用时，以及找回制品、完成核对并可重新部署所需的总时间。

## 4. 重复演练

WSL 中使用普通用户，确保本地 Docker 已有仓库指定的 PostgreSQL 16.13 镜像。执行以下命令即可在两个先后创建的临时容器中完成演练。

```bash
.venv/bin/python -B -m scripts.p4_backup_drill
```

演练使用私有 Unix 套接字，关闭容器外部网络，不映射宿主端口。脚本在原库写入用户、通过 DBOS 客户端入队，另建项目库写入两条订单和上传文件，再写 Remote Agent 账本及维护记录。Hub 使用日常备份，检查没有构建记录时清单含空的制品索引，备份目录中没有镜像。备份后模拟删除订单和丢失原目录，销毁原库容器后再从备份还原。

2026-12-19 的演练使用迁移整包，包含空制品目录。2026-12-20 在 `dev` 的 `86561a9` 和本批改动上改用日常备份。两次都使用 WSL Ubuntu 24.04、Python 3.12.13、PostgreSQL 16.13 和 16.16 客户端。下表各列单位为秒。

| 对象 | 备份 | 还原命令内部耗时 | 恢复点距故障 | 故障到隔离验数 | 核对结果 |
|---|---:|---:|---:|---:|---|
| 12-20 Hub | 0.167 | 0.455 | 5.985 | 10.264 | 用户和 Git 仓库找回，队列保持 `ENQUEUED`，运行账号无连接权限，恢复审计的清单摘要相符 |
| 12-20 单项目 | 0.090 | 0.124 | 0.411 | 13.360 | 误删的订单和另一条订单都在，上传文件内容一致 |
| 12-20 执行器 | 0.013 | 0.005 | 0.316 | 10.264 | SQLite 中的环境记录和单独的维护记录都能读取 |
| 12-19 Hub | 0.274 | 0.823 | 9.148 | 18.429 | 用户、Git、队列、权限和审计核对通过 |
| 12-19 单项目 | 0.107 | 0.188 | 0.350 | 22.995 | 订单和上传文件核对通过 |
| 12-19 执行器 | 0.033 | 0.006 | 0.383 | 18.429 | 环境和维护记录核对通过 |

两次演练的三项结果均达标。故障时间取模拟误删或移除原目录的开始时刻，验数时间取三类数据全部核对完成的时刻。该时段包含更换数据库容器、启动还原命令和核对业务数据。完整脚本在 12 月 19 日用时 105.771 秒，20 日用时 32.428 秒，还包括初始化、本地列表与清单检查、拒绝覆盖同名库和目录、缺少上传文件时拒绝还原，以及清理临时环境。

计时只用了一个空的 Git 裸仓库，尚未测量已登记 Git 项目和大体积 OCI 归档的恢复时间。未演练异地取回、密钥找回、新执行器接管、恢复业务流量和正式环境容量。

同日另做了两项本机检查，不计入上表耗时。

- 运行 `.venv/bin/python -X utf8 -B -m scripts.p4_oci_backup_check`。两份共享压缩层的合成镜像经备份、列出、核验和隔离还原后与原归档逐字节相同，去重后共保存 8 份成员数据。损坏共享层后，清单核验和制品发布都拒绝了该副本。
- 在临时 PostgreSQL 中写入一条合成的 `build.content_verified` 事件，让三个角色引用同一份归档。分别用 `age` 加密再取回日常 Hub 备份、节点 OCI 副本和迁移整包。制品目录离线时，日常备份仍保留了完整登记，两个 Hub 还原库都处于 `recovery_required`。独立副本和整包取回的镜像身份均与原记录一致。另用空制品目录尝试迁移整包，工具报告制品缺失并中止。

## 5. 在 Desktop 离线查看恢复点和演练结果

在 Desktop 连接页展开「离线查看备份与恢复演练」。Hub 停机时也能打开。每次粘贴一条完整的 JSON 输出，或选择只含这条输出的 UTF-8 `.json` 文件。只使用可信的维护命令输出，不要导入 `manifest.json`、备份内容、日志或凭据。

1. 先导入第 3 节的 `list` 输出，从「选择恢复点」查看对象、时间、备份耗时、清单摘要和恢复影响。时间按本机时区显示。每次导入列表都会替换当前恢复点及其核验、还原记录，所有恢复点重新显示为「未核对」。
2. 从可信登记处取回摘要，在 WSL 执行 `verify`。导入它的输出后，Desktop 按清单摘要选中对应恢复点。已经执行过隔离还原时，还可以导入 `restore` 的输出，查看还原结果、耗时和 Hub 恢复编号。核验只反映命令执行时的情况，实际还原前仍需核对备份和可信摘要。
3. 导入第 4 节 `p4_backup_drill` 的输出，查看三类对象的实测耗时和达标情况。多次导入时保留完成时间最近的一份。演练使用独立的临时数据，与选中的恢复点无关，生产保护状态仍为「未保护」。

Desktop 只在当前页面内存中保留展示所需的数据，不上传或保存导入内容。点击「清空记录」或离开连接页即可清除。备份、核验和还原均由有权限的维护人员在 WSL 执行。

## 6. 启动前比对任务和目标机

还原 Hub 后，保持 API、Worker 和原执行器通道停机。目标机停止派发和本机维护操作，保留 Docker、应用和数据库的实际运行状态。直到授权完成前都要保持停写。下例在同版代码的仓库根目录执行，使用私有目录和 `jq`。

### 准备任务记录和目标机盘点请求

确认 `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` 已指向**还原库**。即使任务数为零，核对和授权时也要从以下两种来源中选一种。

- **原库可用**时，传 `--current-hub-file "$CURRENT_HUB_FILE"`。命令只读查询同一安装最后停写的原库，要求模式为 `ready`，且 API 和 Worker 已断开。
- **原库不可用**时，从原机之外取回第 2 节导出的文件，在私有目录解密为 `$TASK_INVENTORY`。从独立登记处取回文件摘要 `$INVENTORY_SHA256`，传 `--task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256"`。核对安装、备份清单摘要、最后停写编号和采集时间。摘要只能核对文件内容，无法判断它是否为最后一次停写的记录。

缺少可信文件或独立摘要、无法确认最后停写时间或此后是否又有写入时，列明缺失材料并保持隔离。不要用还原库、备份清单或从取回文件现算的摘要替代原机外的记录。

每台已登记的目标机都要用当前账本和实际容器重新盘点。先执行下列命令获取本次还原的请求。缺少资料时 `inspect` 返回 1，标准输出中仍有 `target_requests`。逐台设置 `$REMOTE_INSTALLATION_ID`，只把对应的请求文件通过可信渠道交给该机管理员。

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

下面以原库不可用、登记了一台目标机为例。每台安装各传一次 `--target-inventory`，没有远端安装时省略。原库可用时，可将整项 `--task-inventory` 换成 `--current-hub-file` 及其路径。

```bash
python -B -m scripts.p4_recovery inspect \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE"
```

核对 `hub_incarnation` 是否等于还原时返回的 `recovery_id`。使用文件时，将 `frozen_inventory` 中的 `freeze_id` 和 `captured_at` 与登记逐项核对。若命令返回 `rejected`，查看标准错误中的 `reason`。若返回 `blocked`，查看报告的 `blockers`。

| 检查结果 | 处理方式 |
|---|---|
| `recovery_inventory_digest_mismatch`、`recovery_inventory_backup_mismatch` | 分别检查停写记录的文件摘要、导出时指定的备份清单摘要。找回匹配的原件和登记。 |
| `task_inventory_missing`、`task_installation_mismatch`、`recovery_completion_missing` | 找到同一安装最后停写时的完整记录，核对已完成任务是否都有原报告。 |
| `changed_tasks` | 按任务 ID 对照 `backup_state`、`current_state` 和 `current_completion_report_id`。状态相同也可能有版本、控制条件或报告差异。已完成任务不得重新派发。 |
| `changed_operations` | 按列出的类别查原命令、事件、工作流、合入记录、账号权限、模型配置或节点登记。类别摘要只提示哪里有变化，需结合独立审计、原操作 ID、Git 历史和执行器账本查明具体结果。 |
| `target_inventory_scope`、`target_inventory_mismatch` | 确认每台安装都提供了本次请求对应的文件，逐项核对安装、执行器版本号和绑定。 |
| `target_unresolved`、`changed_environments` | 核对维护交还、原操作、实际服务、环境修订和数据库版本。数据库已变更时按原操作查询迁移结果，不能重放旧迁移。 |

### 仅补记一个任务的完成记录

当备份已包含验收和合入结果，最后一次停写前又有用户提交了任务完成命令时，管理员可以核对原报告并批准补记。必须同时满足以下条件。

- 使用 `--task-inventory` 提供原记录和独立摘要。若先前直接查了原库，须先按第 2 节导出，再用文件重新 `inspect`。
- `workflows` 为空。`blockers` 只有 `changed_tasks` 和 `changed_operations`，前者只列出这一个任务，后者只有 `commands` 和 `events`。
- 原完成命令来自用户，命令、授权、完成报告和事件互相对应。还原库中没有相同命令，原用户仍有权限，任务版本、控制版本、输入和验收依据一致。还原的 Git 仓库能查到原合入尝试，报告中的提交仍在目标分支历史中。

将 `$TASK_ID` 设为该任务编号，`$REVIEW_DIGEST` 取自刚才这份 `blocked` 报告的 `review_digest`。`--git` 指向第 3 节还原出的托管 Git 根目录，继续传入同一批目标机盘点文件。

```bash
python -B -m scripts.p4_recovery restore-completion \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE" \
  --review-digest "$REVIEW_DIGEST" --task-id "$TASK_ID" --git "$REVIEW/hub/git"
```

收到 `recovery_completion_scope_mismatch` 时检查任务编号、原报告、全部差异和未完工作流。收到 `recovery_completion_basis_mismatch` 或 `recovery_completion_git_mismatch` 时，分别检查任务完成依据或 Git 合入记录。若备份后才合入或迁移，或仍有差异未查明，保持隔离，在原环境核清后重新备份，或另选可核实的恢复点。不要手工改表或重放旧操作。

补记沿用原命令、报告和 `task.completed` 事件编号，更新任务并记录维护审计。同一事务内再次比对，仍有阻塞项就回滚。成功时仍返回 `recovery_required`，旧的 `review_digest` 已失效。核对返回的编号和提交，重新执行上面的 `inspect`。

### 仅补记一份待本机确认的交还审批

适用于备份中已有维护报告，原 Hub 在备份后批准交还，目标机仍未解锁的情况。使用同版盘点工具重新生成每台目标机的盘点文件。旧盘点文件缺少 `pending_maintenance`，旧停写记录也可能没有审批依据。

1. 在 `inspect` 的 `handback_approvals` 中核对项目、安装、维护编号、命令、事件和恢复结果摘要。在 `pending_maintenance` 中按安装和维护编号找到目标机报告摘要，应与审批依据相同。若为 `null`，目标机还没有完整报告。
2. 确认只有这一项维护待交还，无未完工作流、其他操作或环境差异。`changed_operations` 应只列出 `commands`、`events` 和 `targets`。确认后用本次 `review_digest` 补记。每台目标机各传一次 `--target-inventory`。

```bash
python -B -m scripts.p4_recovery restore-handback-approval \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE" \
  --review-digest "$REVIEW_DIGEST" --maintenance-id "$MAINTENANCE_ID"
```

命令核对原报告、审批人的当前权限、原命令和决定，重新检查部署、服务、迁移和执行器版本。写入原审批后在同一事务比对停写记录，仍有其他差异就回滚。成功返回 `recovery_required`，请重新执行 `inspect`，旧核对摘要已失效。

此时 Hub 登记的执行器版本比目标机高一版，仍有 `target_inventory_mismatch` 和 `target_unresolved`。若目标机已无待交还记录，Hub 却没有收到解锁确认，`handback_unconfirmed` 会阻止启动。保留双方记录和维护锁，不要手工改版本或复用旧审批。

[销毁原库后重新交还](../acceptance/p4/emergency.md)只在临时演练提供。WSL 普通开发账号运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_emergency_restore`，会创建并销毁专用的临时数据库。脚本模拟两方管理员在隔离期间重新核对和审批，收到解锁确认后重新盘点。使用相同停写记录核对时，`confirmed_handback` 单列新审批命令及重新核对、审批、解锁三条事件，其余命令与事件均须和原记录一致。生产环境没有这个进程内演练通道，缺少确认时继续隔离。

### 授权恢复

只有 `inspect` 返回 `reviewed` 且 `blockers` 为空时，才按 [Worker 恢复说明](../../services/hub-worker/README.md#还原旧备份)逐项审批。授权时传入相同的任务来源、目标机盘点文件和最新的 `review_digest`。若现场发生变化，重新盘点、核对和审批。

实测见[旧备份与较新现场](../acceptance/p4/restore-compare.md)、[原库销毁后启动 API 与 Worker](../acceptance/p4/restore-resume.md)和[补记完成报告再部署](../acceptance/p4/release-resume.md)。

## 7. 取回演练用的加密副本

在已停写的节点演练库上，可运行 `python -X utf8 -B -m scripts.p4_node_oci_check "$ARTIFACT_ROOT" --scratch "$WORK"`。用制品库所属账号执行，临时目录放在制品库外，提前安装 `age` 和 `age-keygen`。脚本单独生成临时身份，加密镜像副本，删除备份工作目录，再从密文恢复到新目录并逐字节比对。结束时删除演练副本和临时身份，保留源归档。

在 WSL 中运行 `python -X utf8 -B -u -m scripts.p4_encrypted_backup`，默认在同一主机的不同临时目录中保存项目和账本密文。需要异机演练时，设置 `P4_SFTP_TARGET` 和 `P4_SFTP_IDENTITY_FILE`，分别指定 SSH 目标和登录身份文件的路径。若使用 Windows OpenSSH，再设 `P4_SFTP_CLIENT=windows` 并使用 Windows 文件路径。先核对主机公钥，演练不会接受未知主机。

沿用这组设置，以 WSL 普通开发账号运行 `python -X utf8 -B -u -m scripts.p4_restore_resume`，可[从独立节点取回日常 Hub 备份](../acceptance/p4/restore-resume.md#p4-15-从独立节点取回日常-hub-备份)。脚本将数据库、Git 和制品索引加密成 `hub.age`，将最后停写记录另存为 `stopped.age`。上传后清除本地副本、销毁临时原库，再取回两份密文。在新库核对并授权后，实际启动 API 和 Worker，检查原工作流只执行一次。不设 `P4_SFTP_TARGET` 时直接用本地备份还原。

使用[三版发布入口](../acceptance/p4/release-resume.md)演练迁移整包时，同样支持这组设置。该入口传了 `--artifacts`，所以 `hub.age` 还包含 OCI 归档。两种演练都不上传 age 身份文件和可信摘要。

目标账号还需要通过 SSH 运行 `stat`、`cat`、`head` 和 `sha256sum`。传输中途连接断开时，工具最多重连 3 次。它先核对两端文件大小和已传部分的 SHA-256，再用 SFTP 的 `reput` 或 `reget` 续传，传完后核对整个密文。断点内容不一致时会中止，请保留原目录排查。取回后还要解密并校验全量清单。

日常 Hub 演练取回失败时，按日志找到本地 `p4-resume-transfer-*` 私有目录。保留其中的 `identity`、`digests.json` 和 `vault/`，不要打印或上传身份文件。上传完成后，`vault/transfer.json` 记录远端目录、每份密文的长度和 SHA-256。脚本核对备份清单、停写记录摘要及两者对应的安装后，才清理远端和本地传输副本。

中断发生在构建服务已停、工作盘已回收之后，可以使用 [`scripts.p4_release_retry`](../../scripts/p4_release_retry.py) 重新验证。参数 `source` 是原演练工作目录，`vault` 是本次取回两份密文的目录，两个摘要取自停写时的独立记录。脚本复制已停机的演练账本，重新创建隔离库，不接管生产进程。默认等待 Windows 原生窗口审批。核对执行结果后删除本轮 `desktop/ready.json`，脚本清理临时还原实例。传输中断遗留的临时目录应在核实本轮操作和取回结果后单独清理。

## 8. 从独立副本恢复便签应用

仅用于可销毁的便签项目。脚本保留本轮 Hub 和三版 Release，清理目标机上的原安装和专用构建盘，再在**同一台目标机的新目录**中安装和恢复。**镜像副本只留在目标机，便签快照另存到 WSL。** 整机丢失时，仅凭 WSL 的快照和 Hub 的制品索引无法恢复原版镜像。

按[目标机演练说明](../acceptance/p4/node-release.md#演练环境与复核入口)准备端口、网段和 SSH 账号，按[节点工具说明](p1-independent-runner.md#p4-演练的节点工具)设置 `P4_NODE_TOOLS`。WSL 和目标机都要安装 `age` 和 `age-keygen`。SSH 账号需能管理本轮专用服务和容器，并能通过 SFTP 下载便签密文。旧整包还原的 `p4_release_retry --node` 也使用该节点的 Python 和 `deps/`。

在 WSL 的仓库根目录检查目标机工具，再以 root 运行第二条命令。两条命令使用相同的节点和 SSH 设置。

```bash
P4_NODE_RECOVERY=1 python -X utf8 -B -u -m scripts.p4_node_tools
P4_NODE_RECOVERY=1 python -X utf8 -B -u -m scripts.p4_release_host
```

1. **在目标机备份镜像**　三版发布和升级完成后，脚本停止构建 Runner，只选取这三版 Release 引用的归档。目标机按成员去重，在构建盘外加密保存 `images.age`。镜像解密身份由目标机管理员另存，构建账号只拿到公钥。WSL 收到备份信息和清单摘要。
2. **把便签备份到 WSL**　确认账本空闲后，脚本停止本轮 Remote Agent、前端和后端，保留数据库供导出。WSL 生成另一份解密身份，把公钥发给目标机。目标机加密便签和下一编号，WSL 通过 SFTP 下载 `notes.age`。核对密文长度、SHA-256 和原部署信息后，脚本删除目标机上的 `notes.age`。
3. **在原机重新安装**　脚本从清理原安装时开始计时。回收专用构建盘后，WSL 解密并核对便签快照。目标机在本机解密镜像副本，将归档还原到新安装目录，逐一比对原三版 Release 的制品记录，供新 Remote Agent 只读挂载。脚本用新的执行器身份和空库，重新审批并部署原来的第三版。
4. **恢复读写**　新部署健康后，WSL 通过 SSH 将业务数据送回目标机。目标机核对新安装、部署操作、Release、迁移版本和索引，再导入数据。脚本通过应用接口比对三条旧便签，检查前端并写入第四条，分别记录从清理开始到归档核对完成、部署健康和恢复读写的用时。

便签快照只含 `public.notes` 的五个业务字段和下一编号。原 Release 在空库上创建数据库结构，目标表已有数据或已用过编号时拒绝导入。其他项目按第 2 节保存项目库和文件。

**演练成功后**，脚本清理新安装、目标机的临时镜像副本及解密身份、WSL 的临时演练目录。节点工具和公开依赖缓存可继续复用。

**传输中断或恢复失败时**，按日志核对两端已经生成的文件。脚本退出时仍会尝试清理安装目录和构建盘。排查完再清理本轮遗留文件，勿打印或上传解密身份。

- WSL 已创建 `offsite/` 时，脚本在失败退出时保留本轮私有目录。`expected.json` 记录目标机备份路径、原部署和归档 ID，`images.info.json` 和 `notes.info.json` 分别记录两份备份信息。`notes` 是便签解密身份，`notes.age.json` 记录传输校验值，`notes.age` 可能只下载了一部分。
- 目标机备份目录下的 `images.age` 和 `recipient` 分别是镜像密文和公钥，解密身份在该目录旁的 `<备份目录>.identity`。若尚未完成便签导出或已核对并删除远端便签密文，目录里可能没有 `notes.age`。
