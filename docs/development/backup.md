# 离线备份、隔离还原与环境在线备份

CloudHelm 提供两层互补的备份能力：

1. **平台与离线备份工具**（`python -B -m scripts.ops.backup`、`scripts.ops.recovery`、`scripts.ops.target_inventory`）：用于备份和隔离还原 Hub 控制库与托管 Git、节点 OCI 镜像归档、单个业务项目库与文件、以及 Remote Agent / Runner SQLite 账本。
2. **环境在线加密备份与还原**（Hub API `/backups` 与 `/restores`）：用于在线对已部署环境的数据库和持久化命名卷执行加密备份与 SHA-256 校验还原。

每次离线还原都必须指向新目录与新数据库，工具不会自动启动 API、Worker 或 Remote Agent，也不会自动切流。数据库初始化见[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)，备份策略规则见[D05 §9](../design/05-security-sync-operations.md#9-备份与旧控制面恢复)。

## 1. 环境在线加密备份与还原

对于已上线的任意多服务环境，可在桌面端「发布与环境 → 环境详情 → 备份与回滚」或通过 Hub API 发起在线加密备份与还原（契约见 [backups.py](../../packages/contracts/maintenance/backups.py)，节点实现见 [backups.py](../../services/remote-agent/backups.py)）：

| 接口（前缀 `/api/projects/{project_id}/environments/{binding_id}`） | 用途 |
| --- | --- |
| `GET /backups`、`POST /backups` | 列出备份或发起备份申请（选 `include_database` / `include_volumes` 与备注） |
| `POST /backups/{backup_id}/approve`、`POST /backups/{backup_id}/delete` | 审批执行备份或删除过期备份 |
| `POST /backups/{backup_id}/restore`、`GET /restores`、`POST /restores/{restore_id}/approve` | 提交还原申请（须核对 `expected_sha256`、`expected_environment_revision` 与停机确认 `acknowledge_downtime`）并审批还原 |

- **备份内容与加密**：支持执行 `cloudhelm.project.json` 中声明的 `backup.dump_command`/`restore_command` 以及归档声明的命名数据卷。文件采用 `CHBK1` 分块 AEAD 格式加密（密钥读自目标机 `CLOUDHELM_BACKUP_KEY_FILE`，未指定时自动在状态目录生成 `0600` 的 `backup.key`），单份上限 4 GiB，执行前核对至少 64 MiB 可用磁盘空间。
- **摘要校验还原**：还原前 Remote Agent 校验目标备份文件 SHA-256 与审批摘要一致，不匹配返回 `restore_digest_mismatch`。搭配常规版本回滚时，建议先完成在线备份再确认回滚（见[持续运维](operations.md#常规版本回滚)）。

## 2. 离线备份范围与准备

离线备份覆盖四类对象，**日常 Hub 备份只记录制品索引，默认不打包镜像归档**；需要保留原始镜像文件时，请在存放制品的节点单独做 `oci` 备份，或在 `hub` 命令中加 `--artifacts` 制作迁移整包：

| 范围 | 负责人 | 一次备份包含的内容 | 停写前提 |
| --- | --- | --- | --- |
| `hub` | 平台管理员 | 同一库中的业务与 DBOS 数据、托管 Git、制品索引、版本及凭据托管编号 | 停止 Hub API、Worker、执行器通道与 Git 写入 |
| `oci` | 制品节点管理员 | 按 `--storage-ids` 选取的归档及镜像记录（省略时备份整个制品库），同备份内压缩层按内容去重 | 确认归档落盘并停止制品库写入与清理 |
| `project` | 项目数据负责人 | 独立业务 PostgreSQL 库、上传文件、对象存储导出与业务文件卷 | 同时冻结业务库与文件写入 |
| `ledger` | 目标机管理员 | Remote Agent 或 Runner 的 SQLite 账本（经 SQLite 备份接口合并 WAL）及可选维护记录目录 | 暂停新操作与维护记录写入 |

### 备份前准备

在 WSL `Ubuntu-24.04` 仓库根目录使用锁定 Python 环境与 PostgreSQL 16（`>= 16.13`）客户端，`$BACKUPS` 和 `$REVIEW` 为 Linux 私有父目录（`0700`）：

1. 核实目标进程均已停写并登记 `--freeze-id`（命令不代停服务）。
2. 仅传入专用数据目录，排除 PostgreSQL 数据目录、符号链接、特殊文件与私钥/凭据文件（工具遇到常见密钥文件名会自动拒绝）。
3. 备份或还原数据库时设置 `PGHOST`、`PGPORT`、`PGUSER` 与 `0600` 权限的 `PGPASSFILE`（放在备份范围外）；`--code-ref` 填当前代码提交或镜像摘要，`--escrow-id` 仅填凭据托管编号。

### 执行离线备份

```bash
# 1. 日常 Hub 备份（加 --artifacts "$ARTIFACT_ROOT" 可打包迁移整包）
PGUSER=cloudhelm_migrator uv run --locked --offline --no-sync python -B -m scripts.ops.backup hub "$BACKUPS/hub-01" \
  --database cloudhelm --git "$GIT_ROOT" \
  --code-ref "$HUB_COMMIT" --freeze-id hub-stop-01 --escrow-id hub-keys-01

# 2. 节点 OCI 镜像归档备份（支持按 --storage-ids 选定一个或多个版本）
uv run --locked --offline --no-sync python -B -m scripts.ops.backup oci "$BACKUPS/oci-01" \
  --executor-id "$EXECUTOR_ID" --artifacts "$ARTIFACT_ROOT" \
  --storage-ids "$STORAGE_ID_1" "$STORAGE_ID_2" \
  --code-ref "$EXECUTOR_COMMIT" --freeze-id node-stop-01 --escrow-id node-keys-01

# 3. 单业务项目备份
PGUSER="$PROJECT_BACKUP_ROLE" uv run --locked --offline --no-sync python -B -m scripts.ops.backup project "$BACKUPS/proj-01" \
  --database appdb --project-id my-project --data "$PROJECT_DATA" \
  --code-ref "$PROJECT_COMMIT" --freeze-id proj-stop-01 --escrow-id proj-keys-01

# 4. 执行器 SQLite 账本备份（无维护目录可省略 --records）
uv run --locked --offline --no-sync python -B -m scripts.ops.backup ledger "$BACKUPS/remote-01" \
  --executor-id "$EXECUTOR_ID" --ledger "$LEDGER_DIR/ledger.sqlite3" --records "$RECORDS" \
  --code-ref "$EXECUTOR_COMMIT" --freeze-id remote-stop-01 --escrow-id remote-identity-01
```

备份完成后生成 `manifest.json` 并输出 `manifest_sha256`，请将摘要单独登记到可信记录处。

### 在原 Hub 最后一次停写时导出任务盘点

若计划后续离线还原 Hub，在原库仍处于 `ready` 且已彻底停写时导出任务与授权清单（输出文件权限 `0600`，不覆盖已有文件）：

```bash
umask 077
CLOUDHELM_MIGRATOR_DATABASE_URL_FILE="$CURRENT_HUB_FILE" \
  uv run --locked --offline --no-sync python -B -m scripts.ops.recovery export-inventory \
  --freeze-id "$FINAL_FREEZE_ID" --manifest-sha256 "$HUB_SHA256" --to "$TASK_INVENTORY"
```

加密后将 `$TASK_INVENTORY` 异地保存，并在可信处记录 `installation_id`、`freeze_id`、`captured_at`、`manifest_sha256` 与 `inventory_sha256`。

## 3. 核对清单与隔离还原

还原前先用可信摘要校验清单与归档完整性：

```bash
uv run --locked --offline --no-sync python -B -m scripts.ops.backup list "$BACKUPS"
uv run --locked --offline --no-sync python -B -m scripts.ops.backup verify "$BACKUPS/hub-01" --digest "$HUB_SHA256"
```

还原到新 PostgreSQL 实例（补丁版本不得低于备份时版本，且先建好 `cloudhelm_migrator`、`cloudhelm_api`、`cloudhelm_worker`、`cloudhelm_dbos_runtime` 四个角色，不要预建目标库）：

```bash
uv run --locked --offline --no-sync python -B -m scripts.ops.backup restore "$BACKUPS/hub-01" \
  --digest "$HUB_SHA256" --database recovered_hub --to "$REVIEW/hub"

uv run --locked --offline --no-sync python -B -m scripts.ops.backup restore "$BACKUPS/oci-01" \
  --digest "$OCI_SHA256" --to "$REVIEW/oci"

uv run --locked --offline --no-sync python -B -m scripts.ops.backup restore "$BACKUPS/proj-01" \
  --digest "$PROJECT_SHA256" --database recovered_proj --to "$REVIEW/proj"

uv run --locked --offline --no-sync python -B -m scripts.ops.backup restore "$BACKUPS/remote-01" \
  --digest "$LEDGER_SHA256" --to "$REVIEW/remote"
```

- **Hub** 还原后返回 `recovery_required` 与 `recovery_id`，运行账号暂不能连接，须先完成第 4 节比对与授权。
- **OCI** 还原在 `$REVIEW/oci` 按原顺序重组 tar 并校验 SHA-256、各层与镜像身份（返回 `isolated`），不会自动覆盖节点目录或加载 Docker 镜像。
- **项目** 返回 `isolated`，核对数据行数、迁移版本与业务文件后单独规划切流。
- **执行器** 返回 `review_only`，生成的 `ledger.review.sqlite3` 仅供核查历史操作，不得直接覆盖运行账本目录。

### 在 Desktop 离线查看恢复点

在 Desktop「设置 → 连接与诊断」打开离线备份查看工具（Hub 停机时也可用），可依次导入 `scripts.ops.backup` 的 `list`、`verify` 与 `restore` JSON 输出，按本机时区浏览恢复点、校验状态与恢复编号。数据只驻留当前页面内存，不落盘也不上传。

## 4. 启动还原 Hub 前的比对、补记与授权

还原 Hub 后保持 API、Worker 与通道停机，目标机停止新派发但保留容器运行现状。将 `CLOUDHELM_MIGRATOR_DATABASE_URL_FILE` 指向**还原库**：

1. **生成各目标机盘点请求**：

```bash
umask 077
uv run --locked --offline --no-sync python -B -m scripts.ops.recovery inspect > "$REVIEW/inspect.json"
jq -e --arg id "$REMOTE_INSTALLATION_ID" '.target_requests[$id]' \
  "$REVIEW/inspect.json" > "$REVIEW/request.json"
```

2. **在每台目标机执行只读盘点**（不连接 Hub、不改账本）：

```bash
umask 077
uv run --locked --offline --no-sync python -B -m scripts.ops.target_inventory \
  --request "$REQUEST_FILE" --config "$REMOTE_CONFIG" > "$INVENTORY_FILE"
```

3. **回到还原库比对任务与目标机**（原库可用时可改用 `--current-hub-file "$CURRENT_HUB_FILE"` 替代 `--task-inventory`）：

```bash
uv run --locked --offline --no-sync python -B -m scripts.ops.recovery inspect \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE"
```

若 `blockers` 仅因备份后提交了单个任务完成或单份待解锁交还审批引起，且无未决工作流或其他差异，可分别用以下隔离命令补记后重新 `inspect`：

```bash
# 仅补记一个已完成任务的完成报告
uv run --locked --offline --no-sync python -B -m scripts.ops.recovery restore-completion \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE" \
  --review-digest "$REVIEW_DIGEST" --task-id "$TASK_ID" --git "$REVIEW/hub/git"

# 仅补记一份待本机确认的应急交还审批
uv run --locked --offline --no-sync python -B -m scripts.ops.recovery restore-handback-approval \
  --task-inventory "$TASK_INVENTORY" "$INVENTORY_SHA256" \
  --target-inventory "$INVENTORY_FILE" \
  --review-digest "$REVIEW_DIGEST" --maintenance-id "$MAINTENANCE_ID"
```

当 `inspect` 返回 `status="reviewed"` 且 `blockers` 为空时，按[Worker 恢复说明](../../services/hub-worker/README.md)使用 `scripts.ops.recovery authorize` 逐项授权工作流并恢复服务；启动后可用 `scripts.ops.recovery status --recovery-id <ID>` 查询本次恢复记录。

## 5. 自动验证命令

在 WSL `Ubuntu-24.04` 仓库根目录运行以下备份与还原集成测试：

```bash
# Hub、单项目与执行器账本的备份、清单校验与隔离还原演练
uv run --locked --offline --no-sync python -B -m tests.integration.operations.backup_restore

# OCI 镜像归档去重备份、损坏拒绝与逐字节还原
uv run --locked --offline --no-sync python -B -m tests.integration.operations.oci_backup
uv run --locked --offline --no-sync python -B -m tests.integration.operations.oci_selection_backup

# 目标机在线加密备份与 SHA-256 校验还原（含在 universal_monitoring 全链路中）
uv run --locked --offline --no-sync python -B -m tests.e2e.universal_monitoring
```
