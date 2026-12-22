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

要检查已启动的站点，在 Windows 将下列示例地址换成站点根地址。最后一个参数指定预期版本，可选 `v1` 或 `v2`。

```powershell
uv run --no-project --python 3.12 --with playwright==1.59.0 python -X utf8 -m scripts.static_site.check http://127.0.0.1:58120 v2
```

检查依次核对首页标题、浏览器收到的入口脚本响应与渲染结果，再直接打开 `/help` 核对帮助内容。版本或内容不符时命令以非零状态退出。单独执行脚本只检查页面。要验证交付流程，请按下节操作。

## 构建、验收和发布

1. 导入独立仓库，按要交付的版本选 `handbook-v1` 或 `handbook-v2`。故障样例 `broken` 使用第一版的预期。勾选可写范围时包含以下四个文件，保留仓库中原有的 `site/src`、`site/build.mjs` 和 npm 文件。
2. 在开发工作区按相对路径放入 [cloudhelm.project.json](delivery/cloudhelm.project.json)、[compose.yaml](delivery/compose.yaml)、[site/Dockerfile](delivery/site/Dockerfile) 和 [site/nginx.conf](delivery/site/nginx.conf)。不要把外层 `delivery/` 目录带入项目。Dockerfile 使用 Runner 提供的 `nodebase` 和 `nginxbase` 离线镜像，须与已审核文件逐字节一致。
3. 提交候选并加入合并队列，在队首点「构建并验收」。检查 `site.home`、`site.entry_asset`、`site.help_route` 的结果。若看到 `/missing.js HTTP 200 text/html`，说明服务器把不存在的脚本回退到了首页。修复脚本路径后提交新候选，重新构建和验收。
4. 正式报告通过且最终提交已合入后，选择该报告，点「验证并准备发布」。核对运行验证与正式验收引用，再创建 Release。站点验证配置无数据库凭据或迁移版本。当前到此为止，`127.0.0.1:58120` 是源文件声明的部署端口，隔离检查使用临时地址。

集成验证入口与实测摘要见[第三批验收记录](../../docs/acceptance/static-site-release.md)。本例仅使用 Node.js 内置模块，依赖锁为 npm v3 格式，暂不支持额外安装 npm 包。
