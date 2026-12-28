# GitHub Actions 关联与触发

本手册说明如何将外部 GitHub.com 或 GitHub Enterprise Server（GHE）的 Actions 工作流只读关联到 CloudHelm 项目，或在单独授权后安全触发获批工作流。Hub 只关联项目已导入的提交，不代推代码、不自建标签，并拒绝指向 `ChaceQC/CloudHelm` 自身仓库的 CI。

## 1. 配置 Hub API

先按[Hub 开发与维护](hub.md#2-数据库初始化增量迁移与-10-个-dbos-队列)完成数据库初始化与项目源码导入，再为所有 Hub API 进程设置一致的环境变量（当前一套 API 环境变量对应一个项目和一个工作流）：

| 环境变量 | 说明 |
| --- | --- |
| `CLOUDHELM_ACTIONS_PROJECT_ID` | 已导入源码的目标项目 ID |
| `CLOUDHELM_ACTIONS_REPOSITORY` | 获授权仓库，格式 `owner/repository` |
| `CLOUDHELM_ACTIONS_WORKFLOW_ID` | 目标工作流的数字 ID |
| `CLOUDHELM_ACTIONS_COMMIT` | 项目导入记录中的 40 位小写提交 SHA |
| `CLOUDHELM_ACTIONS_READ_TOKEN_FILE` | 只读令牌文件路径（服务用户所有的绝对路径普通文件，权限 `0600`） |
| `CLOUDHELM_ACTIONS_ALLOW_DISPATCH` | 默认关闭；完成触发授权与工作流配置后设为 `1` |
| `CLOUDHELM_ACTIONS_DISPATCH_TOKEN_FILE` | 启用触发时必填，写入令牌文件路径（权限 `0600`） |
| `CLOUDHELM_ACTIONS_API_BASE_URL` | 可选，用于接入 GitHub Enterprise Server（如 `https://ghe.example.com/api/v3`，仅允许 HTTPS 或本机回环 HTTP） |
| `CLOUDHELM_ACTIONS_REF` | 可选，覆盖默认触发标签 `refs/tags/cloudhelm-<提交 SHA>` |
| `CLOUDHELM_ACTIONS_CORRELATION_INPUT` | 可选，覆盖默认关联输入名 `cloudhelm_id`（留空可禁用关联输入） |
| `CLOUDHELM_ACTIONS_TITLE_PREFIX` | 可选，覆盖默认运行标题前缀 `CloudHelm ` |
| `CLOUDHELM_ACTIONS_INPUTS_JSON` | 可选，JSON 字符串对象，附加静态工作流输入参数 |

令牌必须存放在私有目录的文件中，绝不写入请求体、日志或代码仓库。重启 API 后查询概览接口：

- `not_configured`：检查 `CLOUDHELM_ACTIONS_PROJECT_ID`；
- `invalid_configuration`：检查仓库名、工作流 ID、提交 SHA 或自定义 URL/输入格式；
- `source_mismatch`：核对项目导入记录中是否包含该提交；
- `ready`：本地配置核对通过，可执行只读关联或触发。

## 2. 只读关联与单独授权触发

在 Desktop 侧边栏进入「设置 → 代码仓库」，展开底部的「GitHub Actions 集成与 CI」即可使用以下能力：

### 只读关联已有运行

- 需要项目 `resource.read` 权限，只读令牌具备目标仓库 Actions 读权限。
- 输入数字 `run_id` 后，Hub 通过 GitHub REST API `2022-11-28` 核对运行记录；仅当 `run_id`、仓库、来源仓库、工作流 ID 与提交 SHA 全部一致时返回 `matched`（包括已失败的运行），缺少依据返回 `unverified`。

### 单独授权触发工作流

1. **权限与令牌**：项目负责人或获授 `resource.read` + `actions.dispatch` 权限的成员可触发；写入令牌需具备 Actions 写权限，只读令牌需具备 Contents 读权限（用于核对标签）。
2. **准备不可变标签与工作流输入**：在目标仓库为批准的提交创建受保护的轻量标签 `cloudhelm-<完整提交 SHA>`（或通过 `CLOUDHELM_ACTIONS_REF` 指定分支/标签），并在工作流中配置 `workflow_dispatch` 与关联名称：

```yaml
run-name: CloudHelm ${{ inputs.cloudhelm_id }}
on:
  workflow_dispatch:
    inputs:
      cloudhelm_id:
        required: true
        type: string
```

3. **先记账后触发**：同一仓库和工作流同时最多存在一条未决触发。Hub 先在同一事务中写入操作记录（`correlation_id` 等于 `operation_id`）、命令、审计与事件，提交后再向 GitHub 发送 `workflow_dispatch`。

## 3. HTTP 接口（前缀 `/api/projects/{project_id}/github-actions`）

所有 `POST` 请求须携带 `Idempotency-Key`（新操作或主动刷新使用新键，重试同一请求沿用原键）：

| 方法与路径 | 请求体 | 用途与返回 |
| --- | --- | --- |
| `GET`（前缀本身） | 无 | 只读本地状态，返回 `target`、`reason`、`can_dispatch` 及最多 50 条操作记录（未决触发置顶） |
| `POST /link` | `{"run_id": 42}` | 只读关联指定外部运行 |
| `POST /dispatch` | 原样传入概览的 `target` | 核对权限与目标一致后触发一次工作流 |
| `POST /{operation_id}/refresh` | `{}` | 按原目标和原操作 ID 查询外部运行最新进度 |

## 4. 响应丢失恢复与备份比对

- 首次触发最多发送一次 `workflow_dispatch`。若请求超时或 API 重启导致响应丢失，Hub 通过查询工作流运行列表按完整运行名称匹配 `correlation_id`，锁定唯一 `run_id` 后改用单条运行接口追踪进度。
- 单次 HTTP 请求超时 5 秒、响应上限 2 MiB，最多轮询 3 次列表（间隔 1 秒，每次 100 条）。列表不完整、匹配重复或多次未查到时标记 `manual_review`，并在该操作未核清前阻止新的触发请求（返回 409 `actions_dispatch_active`）。
- 离线恢复核对（见[备份与恢复](backup.md#4-启动还原-hub-前的比对补记与授权)）会列出 `pending_actions`，隔离检查期间不访问外部 GitHub，恢复启动后再刷新未决操作。
- 外部 CI 通过后，发布上线仍需按项目策略通过平台[正式验收](verification.md)和[部署审批](delivery.md)。

## 5. 离线自动检查

在 WSL `Ubuntu-24.04` 仓库根目录运行 GitHub Actions 集成测试（离线模拟 GitHub/GHE 响应，验证参数校验、权限、审计、丢响应恢复与备份隔离，不读取本机令牌或访问外网）：

```bash
uv run --locked --offline --no-sync python -B -m tests.integration.collaboration.github_actions
```
