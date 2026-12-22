# 静态站点验收样例「观星手册」

对应 [AI 部署方案 §9.1](../../docs/implementation/ai-deployment-plan.md#91-静态站点从零接入)。导入下方工具生成的独立 Git 仓库。仓库起初只含 `site/`，再在开发工作区补齐 [delivery](delivery/) 里的四个文件。页面断言在 [check.py](../../scripts/static_site/check.py)，不会进入项目或构建产物。

| 标签 | 提交前缀 | 预期结果 |
| --- | --- | --- |
| `v1` | `e2eb3f6ea0d3` | 首页显示「观星手册」，入口脚本渲染第一版提示和帮助内容 |
| `broken` | `e59bae32e6cf` | 首页仍能打开，脚本路径误写成 `/missing.js`，应在 `site.entry_asset` 失败 |
| `v2` | `f8a076f22593` | 修复脚本路径，首页和帮助页都显示第二版的新内容 |

## 重放三次提交

在 Windows 的 CloudHelm 根目录执行。需要 Git、Node.js、npm、Edge 和 Python 3.12。使用 uv 在独立环境中加载 Playwright。

```powershell
uv run --no-project --python 3.12 --with playwright==1.59.0 python -X utf8 -u -m scripts.static_site.replay
```

工具在临时目录建立仓库，逐个检出标签，在 `site/` 执行 `npm ci --offline --no-audit` 和 `npm run build`。临时服务器只监听本机随机端口，请求不存在的文件时也返回 `dist/index.html`。只有两版页面均通过，且错误版报告 `site.entry_asset /missing.js HTTP 200 text/html`，重放才成功。结束后关闭服务器并清理临时目录。

## 单独生成输入或检查已有站点

需要保留仓库时，在 WSL Ubuntu 的 CloudHelm 根目录指定一个尚不存在的目录。命令打印三个完整提交 ID，分支 `dev` 指向 `v2`。

```bash
python3 -m scripts.static_site.prepare /tmp/handbook
git -C /tmp/handbook switch --detach v1
```

在 Windows 检查已启动的站点时，将下列示例地址换成可访问的站点根地址。远端站点只监听目标机回环地址，需填写获准的隧道在 Windows 端转发的地址和端口。最后一个参数指定预期版本，可选 `v1` 或 `v2`。

```powershell
uv run --no-project --python 3.12 --with playwright==1.59.0 python -X utf8 -m scripts.static_site.check http://127.0.0.1:58120 v2
```

检查依次核对首页标题、浏览器收到的入口脚本响应与渲染结果，再直接打开 `/help` 核对帮助内容。版本或内容不符时命令以非零状态退出。单独执行脚本只检查页面。要验证交付流程，请按下节操作。

## 构建、验收和发布

1. 在 Desktop 导入无需凭据的 HTTPS Git 仓库，选择需要的提交。上面生成的本地目录仅用于准备输入，不能把本地路径填到导入地址里。要在同一环境演练升级，首次导入选 `v1`，验收包选 `handbook-v1`。勾选可写范围时包含以下四个文件，保留原有的 `site/src`、`site/build.mjs` 和 npm 文件。
2. 在开发工作区按相对路径放入 [cloudhelm.project.json](delivery/cloudhelm.project.json)、[compose.yaml](delivery/compose.yaml)、[site/Dockerfile](delivery/site/Dockerfile) 和 [site/nginx.conf](delivery/site/nginx.conf)。不要把外层 `delivery/` 目录带入项目。Dockerfile 使用 Runner 提供的 `nodebase` 和 `nginxbase` 离线镜像，须与已审核文件逐字节一致。
3. 提交候选并加入合并队列，在队首点「构建并验收」。检查 `site.home`、`site.entry_asset`、`site.help_route` 的结果。若看到 `/missing.js HTTP 200 text/html`，说明服务器把不存在的脚本回退到了首页。修复脚本路径后提交新候选，重新构建和验收。
4. 正式报告通过且最终提交已合入后，选择该报告，点「验证并准备发布」。核对运行验证与正式验收引用，再创建 Release。站点验证配置无数据库凭据或迁移版本。隔离检查使用临时地址。

集成验证入口与实测摘要见[第三批验收记录](../../docs/acceptance/static-site-release.md)。本例仅使用 Node.js 内置模块，依赖锁为 npm v3 格式，暂不支持额外安装 npm 包。

## 首装、检查错误候选和升级

使用同一项目和同一环境，分别核对第一版、错误候选和第二版。按 [Remote Agent 说明](../../docs/development/p1-remote-agent.md#2-维护ssh-自动引导与重启后重新登记)接入独立 Linux amd64 执行器。一台执行器同一时间只支持一个应用入口。

1. 在「发布与环境」点「接入新节点」，选择 SSH 反向隧道和「单服务静态站点 · 无数据库」。站点端口填 `58120`，对应 [Compose](delivery/compose.yaml) 的 `127.0.0.1:58120:8080`。安装后绑定新环境。若 Release 由目标机 Runner 构建，确认 Remote Agent 能只读取得同机归档。
2. 等节点上报后，点「部署其他版本」，选择第一版 Release 并「生成计划并预检」。确认只更新 `site`，无需数据库凭据。端口冲突时先核对占用者，等冲突解除并重新上报后再检查。由审批人核对计划并「批准部署」。
3. 按原部署操作编号确认归档准备、运行输入检查、服务更新和健康验证都成功。健康检查持续至少 30 秒。等节点上报当前修订后，点「打开已部署应用」。确认首页提示选择远离路灯的观测点，点「帮助」确认显示「第一版」。
4. 在同一项目另建任务，授权修改 `site/src/index.html`，按 `broken` 将入口脚本路径改成 `/missing.js`，继续用 `handbook-v1` 验收。确认 `site.entry_asset` 失败，重新打开线上应用核对第一版仍可用。需要诊断时，在「AI 部署分析与历史记录」填写本项目的验收报告编号和环境绑定编号，核对失败项与线上版本。自动返工沿用项目的次数和预算限制。
5. 新任务选 `handbook-v2`，授权修改 `site/src/edition.js`，将其替换为[第二版内容](upgrade/edition.js)。确认入口脚本路径为 `/app.js`，重新构建、验收、合入和创建 Release。在原环境核对起始版本与新 Release，重新预检和审批。部署成功后打开当前版本，确认首页提示记录月相和当地时间，帮助页也标明「第二版」。

在环境的「机内 HTTP · Remote Agent」中点「试跑一次」可核对当前入口。点「保存策略」后开始定期检查。只读分析、独立验收、部署健康检查和桌面页面核对分别记录，结果见[项目进度](../../PROJECT_PROGRESS.md)。
