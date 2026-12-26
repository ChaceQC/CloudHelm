# 静态站点验收样例「观星手册」

本目录提供一个无数据库的单服务静态站点示例，用于验证项目导入、部署要求分析、隔离构建、独立验收、单归档 Release 创建以及同环境首装与升级流程。

示例包含三部分文件：

- `site/`：静态站点源码与构建脚本（仅使用 Node.js 内置模块与 npm v3 锁文件，不依赖额外外部 npm 包）。
- `delivery/`：接入 CloudHelm 交付所需的 4 份文件（[cloudhelm.project.json](delivery/cloudhelm.project.json)、[compose.yaml](delivery/compose.yaml)、[site/Dockerfile](delivery/site/Dockerfile) 和 [site/nginx.conf](delivery/site/nginx.conf)）。
- `upgrade/`：升级演练使用的第二版内容（[edition.js](upgrade/edition.js)）。

## 典型演练变体

| 变体 | 内容要点 | 预期验收结果 |
| --- | --- | --- |
| 第一版（`handbook-v1`） | 首页显示「观星手册」，入口脚本 `/app.js` 渲染第一版观测提示和帮助页 | 首页、入口脚本与 `/help` 路由检查全部通过 |
| 错误候选 | 将 `site/src/index.html` 中入口脚本路径误改为 `/missing.js`，服务器回退返回 HTML | 在 `site.entry_asset` 失败并阻止进入发布 |
| 第二版（`handbook-v2`） | 恢复 `/app.js` 并将 `site/src/edition.js` 替换为 [第二版内容](upgrade/edition.js) | 首页与帮助页均更新为第二版内容并通过检查 |

## 构建、验收与发布

1. 准备包含 `site/` 目录的无内嵌凭据 HTTPS Git 仓库并导入 Desktop。首次演练升级时，验收包选择 `handbook-v1`，勾选可写范围时包含下列 4 份交付文件，保留原有的 `site/src`、`site/build.mjs` 和 npm 锁文件。
2. 在开发工作区按相对路径放入 [cloudhelm.project.json](delivery/cloudhelm.project.json)、[compose.yaml](delivery/compose.yaml)、[site/Dockerfile](delivery/site/Dockerfile) 和 [site/nginx.conf](delivery/site/nginx.conf)（不要把外层 `delivery/` 目录带入项目根目录）。Dockerfile 使用 Runner 提供的 `nodebase` 和 `nginxbase` 离线基础镜像。
3. 提交候选并加入合并队列，在队首执行构建并验收，核对 `site.home`、`site.entry_asset` 与 `site.help_route` 结果。若看到 `/missing.js` 返回 `HTTP 200 text/html`，说明静态服务器将缺失脚本回退到了首页，修正脚本路径后重新提交候选并验收。
4. 正式验收通过且最终提交合入后，选择该验收报告执行发布前验证并创建 Release。本示例无数据库凭据或迁移步骤，隔离验证使用临时监听地址。

## 首装、拦截错误候选与升级

使用同一项目和同一环境，依次验证第一版首装、错误候选拦截和第二版升级。独立目标机的接入与重新登记方式见 [Remote Agent 开发说明](../../docs/development/remote-agent.md#2-单机多环境ssh-引导与重启重新登记)（一台执行器同一时间只承载一个应用入口）。

1. 在 Desktop「发布与环境」接入新节点，选择 SSH 反向隧道和「单服务静态站点 · 无数据库」，站点端口填写 `58120`（对应 [compose.yaml](delivery/compose.yaml) 中的 `127.0.0.1:58120:8080`），安装后绑定新环境。若 Release 由目标机同机 Runner 构建，确认 Remote Agent 可只读读取本机 OCI 归档。
2. 等待节点上报后选择第一版 Release 生成计划并预检，确认仅更新 `site` 且无数据库步骤。端口冲突时先核对占用进程并重新上报，审批通过后执行部署。
3. 按原部署操作 ID 核对归档准备、运行输入检查、服务更新和健康验证（持续至少 30 秒）。节点上报新修订后打开已部署应用，确认首页提示「远离路灯的观测点」、帮助页显示「第一版」。
4. 另建任务仅授权修改 `site/src/index.html`，将入口脚本改为 `/missing.js` 并以 `handbook-v1` 验收，确认 `site.entry_asset` 失败且线上第一版继续正常提供服务。
5. 新建升级任务选择 `handbook-v2`，授权修改 `site/src/edition.js` 并替换为 [第二版内容](upgrade/edition.js)，恢复 `/app.js` 后重新构建、验收、合入并生成新 Release。在同一环境预检审批并升级，核对首页提示「记录月相和当地时间」及帮助页「第二版」。

在环境的机内 HTTP 探测设置中可试跑一次并保存定期探测策略。当前支持范围与限制见 [支持矩阵](../../docs/acceptance/support-matrix.md) 和 [交付手册](../../docs/development/delivery.md)。
