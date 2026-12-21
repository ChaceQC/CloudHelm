# GitHub Actions 关联与触发

P5-14 先支持 GitHub.com。项目管理员应先批准一个测试仓库、一个数字工作流 ID 和一个已在该仓库的完整提交 SHA。Hub 只关联项目已导入的提交，不推送源码、不创建标签，也不接受 `ChaceQC/CloudHelm` 自己的 CI。

## 配置 Hub API

当前一套 Hub API 配置对应一个项目和一个工作流。先用同版组件和新空库[初始化 Hub](p1-hub.md#2-数据库初始化)，完成项目源码导入，再为所有 API 进程设置相同的环境变量。

| 变量 | 填写内容 |
| --- | --- |
| `CLOUDHELM_ACTIONS_PROJECT_ID` | 已导入源码的项目 ID |
| `CLOUDHELM_ACTIONS_REPOSITORY` | 已获授权的 GitHub 仓库，格式为 `owner/repository` |
| `CLOUDHELM_ACTIONS_WORKFLOW_ID` | 工作流的数字 ID |
| `CLOUDHELM_ACTIONS_COMMIT` | 项目导入记录中的 40 位小写提交 SHA |
| `CLOUDHELM_ACTIONS_READ_TOKEN_FILE` | 只读令牌的文件路径 |
| `CLOUDHELM_ACTIONS_ALLOW_DISPATCH` | 默认关闭。完成下方触发授权和工作流配置后设为 `1` |
| `CLOUDHELM_ACTIONS_DISPATCH_TOKEN_FILE` | 仅在启用触发时配置，填写写入令牌的文件路径 |

令牌文件使用 Linux 服务用户拥有的普通文件，路径必须为绝对路径，权限建议 `0600`。请把令牌保存在私有目录，配置中只填路径。不要把令牌放进 Hub 请求、日志或仓库。

项目概览返回 `not_configured` 时先检查项目 ID，返回 `invalid_configuration` 时检查仓库、工作流和提交格式。`source_mismatch` 表示 Hub 无法从项目导入记录核实该提交。修正后重启 API 再查概览，状态为 `ready` 表示本地目标已核对，令牌和外部运行仍需实际查询。

## 只读关联

用户需要项目的 `resource.read` 权限，只读令牌需要目标仓库的 Actions 读取权限。提供数字 run ID 后，Hub 用 GitHub REST API `2022-11-28` 查询该次运行。

只有 run ID、仓库、提交来源仓库、工作流 ID 和提交 SHA 全部对应，才返回 `matched`。例如一个已经失败的运行也能关联，返回的 `status` 为 `completed`，`conclusion` 为 `failure`。缺少依据时返回 `unverified`。

## 单独授权触发

1. 项目负责人可以触发工作流。如需其他成员操作，请在项目的 `deployment_approver` 角色中另行授予 `resource.read` 和 `actions.dispatch`。写入令牌需要目标仓库的 Actions 写权限。Hub 用只读令牌读取标签，因此该令牌还需要 Contents 读取权限。
2. 在测试仓库准备轻量标签 `cloudhelm-<完整提交 SHA>`，禁止移动和删除。默认分支和目标标签上都要有指定工作流。适配器在触发前读取标签，核对它直接指向批准的提交。标签保护由仓库管理员设置。
3. 在工作流开头加入下面的运行名称和必填输入，保留项目原有的检查任务。

```yaml
run-name: CloudHelm ${{ inputs.cloudhelm_id }}
on:
  workflow_dispatch:
    inputs:
      cloudhelm_id:
        required: true
        type: string
```

同一仓库和工作流一次最多有一条未决触发。Hub 会先把目标、操作编号、命令、审计和事件写入数据库，提交事务后才访问 GitHub。触发的关联编号 `correlation_id` 与操作编号 `operation_id` 相同。GitHub 明确拒绝请求或触发前的凭据、标签检查失败时会记录 `rejected`，用户可在修正后重新发起。

## 项目接口

以下路径均相对于 `/api/projects/{project_id}/github-actions`。使用登录会话，所有 POST 都要带 `Idempotency-Key` 和 JSON 请求体。每次新操作或主动刷新使用新键，重试同一请求时沿用原键。

| 方法与路径 | 请求体 | 结果 |
| --- | --- | --- |
| `GET` 前缀本身 | 无 | 只查本地，返回 `target`、`reason`、`can_dispatch` 和最多 50 条操作，未决触发排在前面 |
| `POST /link` | `{"run_id":42}` | 只读关联指定的外部运行 |
| `POST /dispatch` | 原样传入概览的 `target`，含 `repository`、`workflow_id`、`commit` | 仅在授权和当前目标核对通过后尝试触发 |
| `POST /{operation_id}/refresh` | `{}` | 按原目标和原操作查询进度 |

POST 返回 HTTP 200 时，请查看 `result`。其中 `state` 说明是否匹配运行，`status` 和 `conclusion` 说明 GitHub 执行进度与结论。若 `result` 仍为空，请按原操作刷新。重复命令只读本地记录，键相同但内容变化会返回 409。撤权后重复请求同样会被拒绝。

## 响应丢失与恢复

首次调用最多发送一次 `workflow_dispatch`。收到受理响应或响应丢失后，Hub 按工作流、提交和事件查询运行列表，用完整运行名称匹配关联编号，再按唯一的 run ID 读取详情。API 重启后先看概览，刷新原操作。找到 run ID 后，后续刷新只查这次运行，并再次核对触发事件和运行名称。

每次 HTTP 请求最多等 5 秒，读取正文最多 2 MiB。最多查 3 次列表，间隔 1 秒，每次仅查一页、最多 100 条。触发流程的 HTTP 和间隔合计最多 32 秒，恢复查询最多 22 秒。查到对应运行就返回，后续进度用 run ID 查询。

列表不完整、关联编号重复、查询失败或多次查不到时返回 `manual_review`。管理员可在目标工作流中按运行名称核对原编号、提交和 run ID。未能核实或仍在运行时，新的触发请求会返回 409 和 `actions_dispatch_active`。当前只支持刷新原操作，不提供强制重发或人工改写结果。外部 CI 成功后，仍要按项目要求通过平台验收、发布和部署审批。

[还原盘点](p4-backup.md)会列出 `pending_actions`，并与原库停写时的操作记录摘要比对。隔离期间只查数据库，不访问 GitHub。获准恢复后，使用原项目和原目标刷新未决操作，确认已结束再切换配置。

## 离线检查

在 WSL Ubuntu 的仓库根目录运行下列命令。两项检查都模拟 GitHub 响应，不读取本机 GitHub 令牌，不连接 GitHub。第二项需要本地 Docker 和 PostgreSQL 测试镜像，会创建并清理临时空库，导入示例仓库，检查 Hub 路由、权限、审计、丢响应后的重启查询和还原隔离。真实仓库的权限、配额和运行结果需单独验证。

```bash
.venv/bin/python -B -m scripts.p5_actions_check
.venv/bin/python -B -m scripts.p5_actions_hub_check
```
