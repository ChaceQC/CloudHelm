# 静态站点验收样例「观星手册」

对应 [AI 部署方案 §9.1 与 T02](../../docs/implementation/ai-deployment-plan.md#91-静态站点从零接入)。只将下方工具生成的独立 Git 仓库作为项目输入。仓库只含 `site/`，还没有部署文件。页面断言在 [check.py](../../scripts/static_site/check.py)，不会进入项目或构建产物。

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

检查依次核对首页标题、浏览器收到的入口脚本响应与渲染结果，再直接打开 `/help` 核对帮助内容。版本或内容不符时命令以非零状态退出。这里仅验证静态页面，后续仍需在平台上验证项目接入、构建和部署。
