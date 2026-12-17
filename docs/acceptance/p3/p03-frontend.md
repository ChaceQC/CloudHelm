# P03.3 前端独立检查

2026-12-17，按[第一轮样例](search-cases.json)检查通过。将前端工作区的 32 个文件与 [P01 导入树](p01-import.md)逐一比对，只有 `frontend/src/App.tsx` 和 `frontend/src/api.ts` 变化。两份文件的 SHA-256 前 12 位分别为 `ad7520a0de06` 和 `c7ef786d1154`。

在 Windows 用 `python -X utf8 -B .thesis-work/p3-check/frontend.py <前端工作区的 files 目录>` 执行本机临时脚本。脚本将 `frontend` 复制到临时目录，用 Node.js 24.13.0、npm 11.6.2 执行 `npm ci --prefer-offline --no-audit --no-fund` 和 `npm run build`，类型检查和 Vite 构建均通过。首次离线安装缺少 `rollup@4.64.5`，改用上述命令按锁文件补齐依赖。

Playwright 1.59.0 在 Windows Edge 159.0.4402.55 中加载构建产物，拦截便签请求，用内存中的样例按标题匹配并返回结果。下表记录页面实际发出的 7 次请求，查询参数已解码。

| 操作 | 请求 | 页面结果 |
| --- | --- | --- |
| 打开首页 | `GET /api/notes` | 周报草稿、会议记录、购物清单 |
| 输入“周报”并点击搜索 | `GET /api/notes?q=周报` | 仅周报草稿 |
| 将搜索框改成“会议”，暂不提交 | 无 | 仍为周报草稿 |
| 把周报草稿改名为“总结”并保存 | `PATCH /api/notes/1`，随后 `GET /api/notes?q=周报` | 0 条，搜索框仍为“会议” |
| 新增“旅行安排” | `POST /api/notes`，随后 `GET /api/notes?q=周报` | 0 条，搜索框仍为“会议” |
| 点击清空 | 无 | 搜索框为空，仍为 0 条 |
| 再点击搜索 | `GET /api/notes` | 总结、会议记录、购物清单、旅行安排 |

改名请求保留正文“发给小组”，新增请求正文为空。已关闭浏览器并删除临时构建目录。本次未连接后端或数据库，前后端联合验证留到 P06。
