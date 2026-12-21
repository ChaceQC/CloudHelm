# GitHub Actions 关联与触发

P5-14 先支持 GitHub.com。项目管理员应先批准一个测试仓库、一个数字工作流 ID 和一个已在该仓库的完整提交 SHA。Hub 需要核对这个 SHA 与项目锁定的提交相同。适配器不推送源码，不创建标签，拒绝关联 `ChaceQC/CloudHelm` 自己的 CI。

## 只读关联

为 Hub 配置 `CLOUDHELM_ACTIONS_READ_TOKEN_FILE`，指向当前 Linux 服务用户私有的普通文件（绝对路径，权限建议 `0600`）。文件保存 GitHub 令牌，配置中只放文件路径。只读查询需要目标仓库的 Actions 读取权限。

`read_run(target, run_id)` 用 GitHub REST API `2022-11-28` 查询指定运行。只有 run ID、仓库、提交来源仓库、工作流 ID 和 40 位小写提交 SHA 全部对应，才返回 `matched`。例如一个已经失败的运行也能关联，返回的 `status` 为 `completed`，`conclusion` 为 `failure`。缺少依据时返回 `unverified`。

## 单独授权触发

1. 另行批准工作流触发权限。为 `CLOUDHELM_ACTIONS_DISPATCH_TOKEN_FILE` 配置同样保护的文件，令牌需要目标仓库的 Actions 写权限。读取标签用只读配置，还需要 Contents 读取权限。不要在 Hub 请求、日志和仓库中填写令牌。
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

Hub 负责检查授权和并发额度，并在首次调用 `dispatch(target, correlation_id)` 前保存目标、唯一关联编号及操作记录。关联编号长度为 1～80 个字符，只用英文字母、数字、下划线和连字符。触发前条件不足或 GitHub 明确拒绝请求时返回 `rejected`。

## 响应丢失与恢复

首次调用最多发送一次 `workflow_dispatch`。收到受理响应或响应丢失后，适配器按工作流、提交和事件查询运行列表，用完整运行名称匹配关联编号，再按唯一的 run ID 读取详情。恢复时只调用 `lookup_dispatch(target, correlation_id)`，沿用原编号和原目标。

每次 HTTP 请求最多等 5 秒，读取正文最多 2 MiB。最多查 3 次列表，间隔 1 秒，每次仅查一页、最多 100 条。触发流程的 HTTP 和间隔合计最多 32 秒，恢复查询最多 22 秒。查到对应运行就返回，后续进度用 run ID 查询。

列表不完整、关联编号重复、查询失败或多次查不到时返回 `manual_review`。管理员可在目标工作流中按运行名称核对原编号、提交和 run ID，不能据此自动重发。外部 CI 成功后，仍要按项目要求通过平台验收、发布和部署审批。

## 离线检查

在 WSL Ubuntu 的仓库根目录运行 `.venv/bin/python -B -m scripts.p5_actions_check`。脚本模拟 GitHub 响应，不读取本机令牌，不连接 GitHub。真实仓库的权限、配额和运行结果需单独验证。
