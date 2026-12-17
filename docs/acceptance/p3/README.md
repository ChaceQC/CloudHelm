# P3 便签搜索的独立检查

## P01 从同一个项目开始

2026-12-17 的[开工核对](p01-readiness.md)列出了 P2 仍需补验的项目。开发从[导入的便签项目](p01-import.md)提交 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11` 开始。CloudHelm 采用[调整后的构建清单](p01-build.md)，便签项目自身未修改。

## P01.3 两轮需求

[样例](search-cases.json)中的 `title` 轮只查标题，`body` 轮查标题和正文，任一处命中就返回。两轮都由服务端处理 `GET /api/notes?q=周报`，返回按数字 ID 升序排列的便签数组。同一条便签只返回一次。

沿用 [A00c](../a00c/independent-assertions.md) 的子串匹配规则。英文字母忽略大小写，`%25` 表示字面上的百分号。省略 `q` 时返回全部，本轮补充约定 `?q=` 也返回全部。每轮分别从三条相同的便签开始，输入和每一步的预期标题均在样例中。

## P01.5 如何复验

在[专用实例](p01-baseline.md)上先确认便签列表为空。两个脚本分别新建和清理自己的数据，按顺序运行。以下命令检查第一轮，第二轮在切换到对应的完整版本后把两处 `title` 改为 `body`。

在 WSL Ubuntu 的仓库根目录检查 HTTP 接口。

```bash
python3 -B docs/acceptance/p3/verify_search.py --base-url http://127.0.0.1:58080 --round title
```

在装有 Python Playwright 和 Microsoft Edge 的 Windows 上检查页面。

```powershell
python -X utf8 -B docs/acceptance/p3/verify_page.py --base-url http://127.0.0.1:58080 --round title
```

页面用“搜索便签”标注输入框，点击“搜索”提交，清空后再提交可查看全部。页面检查依次核对请求、返回值和列表，实际编辑、保存、新增并复查保存结果。脚本和预期值保留在 CloudHelm 仓库，不进入开发工作区或示例镜像。

**改动前的结果**　[原有 HTTP 检查通过 43 项](p01-baseline.md#原功能和搜索)。新 HTTP 检查识别出服务端忽略 `q`，Windows Edge 检查能读到列表，在首页找不到“搜索便签”输入框时失败。两次检查都以状态码 1 退出，清理后复查为空数组。本轮已经移除专用容器、网络和数据库卷。两轮搜索功能还要在 P06 用选定的前后端版本分别验证。
