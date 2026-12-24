# 按批准的摘要推送、核对和部署 GHCR 镜像

本页说明 [GHCR 适配器](../../modules/delivery/ghcr.py) 的调用方式。它按 OCI Distribution v2 访问 `ghcr.io`，使用 Python 3.12 标准库 HTTPS 客户端。一次处理一个 `linux/amd64` OCI 镜像。创建引用只读本地文件，沿用归档交付的项目无需提供 GHCR 凭据。

## 准备批准范围

1. 从项目的构建记录选择一个 `BuildArtifactRecord`，通过 `ArtifactStore.open_archive` 打开对应只读归档。确认该制品允许上传到指定 GHCR 包，并检查包的可见性、存储及流量额度。
2. 调用 `ghcr_image_from_archive(stream, project_id=..., repository=..., artifact=..., pull_identity=..., max_bytes=...)`。仓库写成小写的 `owner/package`，不要附加域名、标签或摘要。调用方按项目保管仓库授权，不能从待发布项目的代码中读取授权范围。
3. 单独批准该镜像、推送身份和上传行为后，才可创建 `GhcrUploadApproval(image=..., push_identity=..., approved_for_upload=True)`。保存批准记录和 `operation_id`。更换制品、目标仓库、身份或额度后需要重新批准。

`max_bytes` 按单个原始归档计，最高 1 GiB。核对时要下载清单、配置和所有层，并为临时文件预留至少一个归档的空间。每次额外核对都消耗下载流量。调用方仍需管理项目总配额、作业时限和物理磁盘。

## 分别提供凭据

推送和拉取作业各自从私有配置创建 `GhcrCredential(identity, username, token, project_id, repository, access)`。两个身份编号必须不同，`token` 传 `SecretStr`。采用 GitHub Actions 时可由同一账号启动两个作业，各用本作业的 `GITHUB_TOKEN`。

| 作业 | `access` | GitHub Packages 权限 | 申请的仓库范围 |
| --- | --- | --- | --- |
| 推送 | `push` | `packages: write` | `pull,push` |
| 核对或拉取 | `pull` | `packages: read` | `pull` |

项目、仓库、身份编号或用途不符时，适配器在连接前拒绝。凭据由作业分别持有，适配器无法代替 GitHub 判断令牌的实际授权。不要把令牌、上传会话地址或带签名的下载链接写入批准记录、部署计划或日志。

## 推送和查询

创建上传会话用 `blobs/uploads/`。GHCR 返回的后续上传地址有时用 `blobs/upload/`，客户端接受这两种路径。两次跳转都要核对 HTTPS、`ghcr.io` 和批准的仓库。排障时只记录状态码和路径类别，不能打印完整的响应头。

- 推送作业调用 `push_ghcr_image(approval, push, stream)`。适配器再次核对本次打开的归档，按清单摘要查询目标仓库，上传缺失的配置和层，最后提交清单。已有同一清单时不再写入。
- 拉取作业调用 `verify_ghcr_image(image, pull)`。只有完整还原归档并核对构建记录后才返回 `True`。清单查询返回 HTTP 404 时返回 `False`，权限不足、内容不符或传输失败抛出 `GhcrError`。遇到 `ghcr_transfer_unknown`，只按原记录执行查询。查不到清单时保留未确认状态，检查原上传操作和访问权限，不自动重发。
- 需要导入镜像时，调用 `download_ghcr_image(image, pull, output)`。传入作业独占的可读写临时文件，成功后文件指针位于开头。失败时丢弃临时文件。导入前仍需按[归档交付规则](../design/04-release-deployment.md#3-registry-与归档交付)检查解压空间、层内容和镜像身份。

访问路径使用 `ghcr.io/owner/package@sha256:…`，摘要取自单平台 manifest。配置摘要对应 OCI image ID。整个 tar 的摘要还覆盖成员顺序和布局文件，适配器在 `archive_layout` 中保留 tar 头、`oci-layout` 和 `index.json`，按原样还原后核对。布局信息原始长度最多 1 MiB，压缩并转成 Base64 后最多 16,384 个字符。暂不支持多平台索引、标签和其他 Registry。

## 在部署计划里选择一份 GHCR 镜像

便签项目仍按[归档交付](p1-delivery.md)构建、验收并创建 Release。一次部署可从 GHCR 拉取 `frontend`、`backend` 或 `postgres` 中的一个角色。其他角色沿用原归档。省略 `ghcr_approval` 时三个角色都使用归档，无需配置 GHCR。部署流程只读 Registry，不会上传项目镜像。

### 启动前配置

1. 管理员核实上传与按摘要查询结果后，将上述 `GhcrUploadApproval.operation_id` 填入 `CLOUDHELM_GHCR_APPROVAL_ID`。同一套 Hub 一次只接受一个编号，Hub API、Hub Worker 和 `remote-http` 需要一致。这个编号形如 `ghcr-upload-<64 位十六进制字符>`，由整份批准记录计算。运行中作业会在下一次在线许可检查时重新读取批准编号，当前步骤仍按原操作查询。
2. 用 `scripts/cloudhelm.sh` 启动普通实例时，设置启动进程的环境变量，或通过 `--env-file` 提供该编号，选择 `--profile L3 up`。恢复 `demo-full` 时，从启动进程环境传入编号，按[演示说明](demo-workflow.md)使用 `--profile L3 restore --start --foreground`。修改或撤销批准前先核对在途操作，再重启上述三个进程。对已运行实例重复执行启动命令会沿用原进程。
3. 在目标机单独准备 UTF-8 JSON 文件，包含 `identity`、`username`、`token`、`project_id`、`repository` 和 `access`。填写上表的拉取凭据，`identity` 对应 `image.pull_identity`，`access` 必须为 `pull`。使用 Remote Agent 运行账号拥有的普通文件，权限 `0600`，大小不超过 16 KiB，禁止用符号链接。令牌只保存在该文件中。
4. 给 Remote Agent 服务设置 `CLOUDHELM_GHCR_PULL_CREDENTIAL_FILE`，值为上述文件的绝对路径。SSH 引导的服务可用 `systemctl edit cloudhelm-remote-agent-<slug>.service` 添加下面的配置。替换示例路径，核对在途操作，再重启并按[节点说明](p1-remote-agent.md)重新登记。Hub 和 Runner 无需此文件。

```ini
[Service]
Environment=CLOUDHELM_GHCR_PULL_CREDENTIAL_FILE=/etc/cloudhelm/ghcr-pull.json
```

### 创建、审批与核对

以下路径均带前缀 `/api/projects/{project_id}`，写请求都要提供 `Idempotency-Key`。

1. 有 `project.manage` 权限的用户向 `POST /environments/{binding_id}/deployment-plans` 提交[建计划请求](../../packages/contracts/p1/delivery_requests.py)。保留 `release_id`、`config_revision_id`、`expected_environment_revision`、`expected_state_digest` 和 `start_before`，再增加 `ghcr_approval`，值为 `approval.model_dump(mode="json")`。传完整批准记录，勿附加计算出的编号、凭据或宿主路径。
2. Hub 核对项目、角色、平台和 Release 中的整份制品记录。带 `node_runner_id` 的 Release 继续在原节点取归档，恢复计划 `recovery_of` 只用已核对的本地镜像。升级时沿用 PostgreSQL 容器，不能通过拉取更换它的清单或配置。
3. 审批人通过 `GET /deployment-plans/{plan_id}/readiness` 查看镜像地址、平台、拉取身份、大小和配额。`deployment_ghcr_image_bound` 只说明计划选定了该镜像。此时 Hub 不访问 GHCR，另外两个角色仍需通过归档检查。核对计划后，由具备 `deployment.approve` 权限的用户向 `POST /deployment-plans/{plan_id}/approvals` 提交 `plan_digest` 与 `expires_at`。
4. 记录响应里的部署 `operation_id`，用 `GET /deployment-operations/{operation_id}` 查询步骤、现场和停止进度。这个编号与上传批准编号用途不同。更换制品、仓库、身份、额度或归档布局后，要重新批准范围、创建计划并审批。批准编号已撤销或改变时，Hub 拒绝新许可，已开始的步骤按原操作核对。

Remote Agent 取得 `artifact_prepare` 许可后先按批准的单平台清单摘要下载镜像，核对配置、层、归档原始字节和解压空间，再加载到 Docker。该角色无法改从 Hub 下载。另两个角色可复用已验证的本地副本，或按[节点归档来源](p1-remote-agent.md#23-在同一台机器上读取-runner-归档)取文件。若配置了 `CLOUDHELM_NODE_ARTIFACT_ROOT`，需确保该目录有另外两份只读归档。

节点按登记的 Docker 存储模式核对镜像 ID。经典存储 `oci_config` 使用配置摘要，containerd 存储 `oci_manifest` 使用清单摘要。下载角色按核对过的 ID 创建容器，启动前再查容器的 `Image`。后端迁移也使用同一 ID。按部署操作查询时，对照服务的 `manifest_digest`、`config_digest`、`loaded_image_id` 和 `docker_identity_kind`，确认健康检查已通过。

### 失败或断线

| 返回码 | 处理方法 |
| --- | --- |
| `deployment_ghcr_not_authorized`、`deployment_policy_changed` | 核对批准记录、三个 Hub 进程的配置、审批会话和当前权限。原批准失效时先查是否已有操作在执行。 |
| `deployment_ghcr_binding_invalid`、`deployment_ghcr_postgres_change_unsupported` | 检查项目、Release 制品、来源及数据库容器的当前版本。 |
| `remote_ghcr_access_denied` | 检查节点文件属主、权限、JSON、项目、仓库、身份及 Packages 读取权限。未经允许的下载跳转也会被拒绝。 |
| `remote_archive_content_mismatch`、`remote_loaded_image_identity_mismatch` | 停止后续部署，核对原清单、配置、分层内容、平台和 Docker 实际镜像 ID。 |
| `remote_archive_transfer_unknown`、`remote_artifact_store_unavailable` | 核对网络、清单与层是否存在、访问权限及限流。按原部署操作查询，未确认前不重新拉取。 |

若已完成导入但上报断线，节点按原操作检查完成记录、归档和 Docker 镜像。凭据不足以确认完成时保留 `unknown`。确认迁移尚未开始后，可按[迁移前中断处理](p1-remote-agent.md#21-核对迁移前中断的首装和升级)核对并清理。不可直接删除账本或重放原部署。

## 便签部署实际使用的 Compose 字段

[便签运行配方](../../modules/delivery/release_recipe.py)和[节点容器请求](../../services/remote-agent/containers.py)在两种交付方式下相同。下表列出节点实际使用的字段，GHCR 地址和拉取权限只出现在部署计划与节点配置中。

| 位置 | 配方里的值与用途 |
| --- | --- |
| `name`、`services` | `cloudhelm-notes-archive`，包含 `postgres`、`backend`、`frontend`。容器名按环境命名空间生成。 |
| 各服务 `image`、`networks`、`restart` | `cloudhelm-<角色>@sha256:…` 绑定单平台清单，接入 `application`，重启策略 `unless-stopped`。 |
| 顶层 `networks.application.internal`、`volumes.database` | 仅内部通信的 bridge 网络和本地命名卷。 |
| `postgres.environment`、`postgres.volumes[]` | `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`。挂载使用 `type=volume`、`source=database`、`target=/var/lib/postgresql/data`，默认可写。 |
| `backend.environment`、`frontend.environment` | 后端使用 `DATABASE_URL`，前端使用 `NGINX_WORKER_PROCESSES`，值为 `1` 或 `2`。 |
| `frontend.ports[]` | `host_ip=127.0.0.1`、`published=58080`、`target=80`，协议默认为 TCP。 |
| 各服务 `healthcheck.test` | 分别执行 `pg_isready`、请求后端 `/ready` 和请求前端首页。节点设置间隔 5 秒、超时 3 秒、重试 3 次、启动宽限期 5 秒。 |
| `x-cloudhelm.contract`、`parameters`、`secret_refs`、`config_files` | 使用 `cloudhelm.p1.compose-r2`。通过 `service` 和 `target` 指定参数、环境变量密钥（`kind: env`）、只读机密文件（`kind: file`）或环境配置文件槽位，参数用 `kind` 和 `allowed_values` 限定取值，密钥统一使用 Hub 托管的版本化引用。 |

节点直接调用 Docker Engine，资源上限来自环境配置，日志使用 `json-file`，每份最多 `1m`、保留 `2` 份。两个计划步骤 `artifact_prepare` 和 `service_update` 均设置 `pull=never`、`build=false`。迁移容器使用 `--pull=never`。这些是执行规则，不能在项目 Compose 中开启自动拉取或构建。

[Compose 解析器](../../modules/delivery/compose.py)可预检更多字段。便签部署只接受与上述配方一致的运行说明。运行声明中的 `build`、`privileged`、`devices`、`network_mode`、`env_file` 等触发 `unsupported_compose_feature`，未知字段触发 `unknown_compose_field`，报错包含字段路径。

## 本地检查

在 WSL Ubuntu 的仓库根目录按需执行以下命令，均使用合成制品，不访问公网。

| 命令 | 覆盖范围 |
| --- | --- |
| `.venv/bin/python -B -m scripts.p5_ghcr_check` | 内存模拟 Registry，检查越权、配额、替换归档、丢响应查证、损坏与下载跳转。 |
| `.venv/bin/python -B -m scripts.p5_ghcr_node_check` | 模拟 Registry、Hub 和 Docker，核对批准范围变更、节点凭据、摘要、断线查询、平台、启动前拒绝和原归档路径。 |
| `.venv/bin/python -B -m scripts.p5_ghcr_docker_check` | 需要本机 Linux amd64 Docker 和支持静态链接的 GCC。模拟 Registry 与 Hub，使用节点代码实际导入三份归档、按原操作查询并启动一个等待进程。脚本只清理本次的容器、内部网络和镜像标签。 |

实网复核需要另行批准的测试项目、测试包、制品和两个身份。先在独立作业中执行上文的推送和只读核对，再以同一份批准记录创建部署计划。分别记录上传批准编号、部署操作编号、清单摘要、配置摘要、归档摘要、平台、运行镜像 ID 和业务检查结果。合成程序仅验证容器启动，不提供便签服务。
