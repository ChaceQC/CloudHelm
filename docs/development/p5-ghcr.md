# 按批准的摘要推送和核对 GHCR 镜像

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

## 本地检查

在 WSL Ubuntu 的仓库根目录执行 `.venv/bin/python -m scripts.p5_ghcr_check`。脚本用合成镜像和内存中的 HTTP 响应，覆盖越权、配额、替换归档、丢响应查证、损坏与下载跳转。真实 GHCR 的权限、上传、下载和配额需要用单独获准的包、作业和制品验证。
