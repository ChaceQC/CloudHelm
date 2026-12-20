# P4-10 Windows 桌面端恢复操作检查

2026-12-20 在 Windows 上用 Playwright CLI 操作 CloudHelm 0.30.0 的 Tauri 2.12.5 原生窗口，Edge WebView2 版本为 `159.0.4402.72`。本轮验证了桌面端展示、按钮可用条件、Rust 桥接发出的请求和收到响应后的界面变化。Hub 的 HTTP 响应、事件流、远端运行结果和备份记录均由本机样例提供。真实部署和停止许可的检查分别见[本机交付](local-delivery.md)和[恢复与停止许可](permits.md)。

## 测试环境

在 `dev` 的 `1f413e0` 工作区使用同批桌面改动（随后提交为 `cf59a23`）。先运行 `npm.cmd --prefix apps/desktop run build`，再用 `TAURI_CONFIG` 单独指定测试应用标识，运行 `cargo build --locked --offline --features custom-protocol --manifest-path apps/desktop/src-tauri/Cargo.toml`。两步均成功，前端主包为 `index-Ci3fE9U8.js`，Vite 提示超过 500 kB。

启动调试程序，使用独立 WebView2 数据目录和临时 Windows 会话凭据。模拟 Hub 只监听 `127.0.0.1:55571`，响应头使用 `p1-hub-api-r17`。用 `playwright-cli.cmd -s=p410d20 attach --cdp=http://127.0.0.1:55572` 连接此程序的 `http://tauri.localhost/`，通过窗口控件操作。未修改前端或替换 Tauri 命令。临时脚本不入库。

## 部署部分更新、停止与恢复

| 操作和模拟输入 | 窗口实测结果 |
|---|---|
| 在「部署批准」打开 `upgrade`，原操作 `original` 已完成迁移，更新服务时失败 | 显示成功 3/5，服务更新失败，健康检查未开始。后端为 `rel3`，前端仍为 `rel2` 且镜像不同。环境整体版本尚未确认。PostgreSQL 仍用原容器，镜像与数据库修订 `0003_notes_title` 均符合计划。 |
| 点「申请取消部署」并确认，接口返回 HTTP 202 和 `cancel_requested` | 请求带原计划摘要和控制修订 1。窗口提示等待节点确认、保留资源，不能重复申请取消或生成恢复计划。 |
| 模拟节点确认 `stopped`，刷新并勾选已核对，点「生成恢复计划」 | 请求带原操作、目标 `rel3`、配置 `cfg3`、环境修订 2、现场摘要和执行期限。新计划 `repair` 只重建前端并检查健康状况，保留数据库修订，没有迁移步骤。 |
| 先让资源预检报告磁盘空间不足，再重新预检 | 首次显示阻塞原因，确认框和批准按钮均禁用。第二次通过后，仍需勾选确认才能批准。 |
| 点「批准恢复并入队」，接口返回 HTTP 202 和 `awaiting_remote_agent` | 请求带恢复计划摘要与有效期。窗口显示新操作 `fix-op` 待远端执行，成功 0/2。收到模拟成功结果并刷新后，显示 2/2，节点与 Hub 均为 r3，三项服务均符合计划。 |
| 从恢复计划点击原操作编号 | 操作查询仍显示原操作已停止，保留服务更新失败原因 `remote_service_update_failed`。页面说明原计划对应 r2，当前服务表来自 r3。 |

模拟端收到取消、生成计划、批准三个写请求，每个各一次，均带不同的幂等键。未触发真实调度、容器变更或数据库迁移。

## 控制权交还

单独提供一条前端重启维护记录。在「远端节点」展开「目标机维护与控制权交还」，确认前不能提交。勾选后在 Hub 确认交还，模拟端收到一次审批请求，恢复结果摘要和资源范围与记录一致。

HTTP 200 返回的确认编号位于 `hub_confirmation_ref.object_id`。界面显示「待目标机确认交还」，继续提示暂停普通部署，并禁用重新登记。模拟本机管理员确认并上报解锁记录后，点击「刷新节点」，界面才显示双方已确认、解锁时间和环境修订 r4，重新登记按钮恢复可用。本轮未操作实际目标机。

## 离线查看备份

连接 Hub 前，在「离线查看备份与恢复演练」粘贴单项目隔离还原样例。界面显示恢复点、核验结果、还原耗时和丢失后续写入的风险。再导入含 Hub、单项目、执行器账本的演练样例，三列均展示结果。粘贴含 `files` 字段的样例后，界面拒绝导入并保留前面的记录。样例耗时仅用于检查展示，本轮没有执行备份或还原。

检查结束时，WebView2 控制台没有报告错误或警告。本机 SQLite 中的待确认命令和待清除响应均为 0。已关闭测试窗口和模拟服务，清理临时凭据、测试档案及浏览器数据。

## 任务的 Runner 资源占用

2026-12-20 在 `dev` 的 `cf59a23` 上加入 `TaskResources.tsx`、任务详情入口和 Rust 查询路由后，按上面的命令重新构建前端和 Tauri，均成功。前端主包为 `index-IP7ygyOZ.js`，Vite 仍提示超过 500 kB。通过 Playwright CLI 连接新建的 Tauri 原生窗口，Edge WebView2 版本和隔离端口同上。本轮由模拟 Hub 提供任务、权限列表和资源记录，未执行真实 Hub 鉴权、Runner 停止或磁盘回收。

在「任务工作台」打开 `job410` 的「概览与控制」。模拟任务可见但权限列表不含 `resource.read` 时，页面没有「Runner 资源占用」入口。将权限列表改为仅含 `resource.read` 并点击「刷新状态」后出现入口，展开前没有发出资源查询。

展开后依次点击「刷新占用」，对比同一笔预留 `res410`。每次成功查询都能看到来源操作 `op410`、执行器 `runner410` 和宿主资源池 `pool410`。页面提示记录来自 Hub，不能据此判断 Runner 是否在线。

| 模拟 Hub 返回的状态和上报序号 | 窗口实测结果 |
|---|---|
| `orphaned`，`unknown`，序号 2 | 显示「待核对」和「结果不明」。仍占 CPU 1 核、内存 512 MiB、磁盘 1.00 GiB、PID 64 和重执行槽 1。提示恢复原 Runner 连接，按原预留 ID 核对账本和进程。 |
| `releasing`，`stopped`，序号 3 | 同时显示「释放中」和「已停止」。只剩磁盘 256 MiB，提示核对保留文件和磁盘回收情况。 |
| `released`，`stopped`，序号 4，磁盘已回收 | 页面提示当前任务没有尚未释放的资源预留。展开「已释放的预留（1）」后，原记录显示「已释放」、仍占额度为「无」，并提示磁盘已回收。 |
| 再次刷新返回 HTTP 403 和 `permission_denied` | 旧记录消失，页面显示「读取资源占用失败」和错误码。 |

模拟 Hub 共收到 4 次 `GET /api/tasks/job410/resource-reservations`，没有收到资源写请求。WebView2 控制台错误和警告均为 0，测试档案中待确认命令和待清除响应均为 0。已关闭测试窗口和模拟 Hub，确认两个端口均已停止监听，并清理临时凭据、测试档案和 WebView2 数据。

同日在 WSL Ubuntu-24.04 用 `.venv/bin/python -B -` 调用 `scripts.p1.check_public_contracts.check()`，Hub、Remote 和 Runner 的 OpenAPI 均与仓库文件一致。另用模拟事务调用 `ResourceApplication.list`，确认查询前按任务检查 `resource.read`，尚未收到上报的预留返回序号 0 和空的上报状态。用 SQLAlchemy 的 PostgreSQL 方言编译查询，确认按任务与所属项目筛选，优先显示未释放的预留，最多返回 128 条。本次未连接数据库，未验证实际会话授权或跨项目拒绝。

## Hub 会话与项目权限

2026-12-20 在 `dev / ac46e59` 加上本批查询代码后，用 WSL Ubuntu-24.04 运行 `.venv/bin/python -X utf8 -B -u -m scripts.p4_resource_access`，退出码为 0。[脚本](../../../scripts/p4_resource_access.py)在临时 PostgreSQL 中创建测试项目、任务、用户、两份会话和 Runner 登记，通过 FastAPI TestClient 访问 Hub 路由。会话凭据仅在内存中生成，数据库保存摘要。

项目负责人申请一笔预留得到 HTTP 202，查询得到 HTTP 200。返回的唯一一笔预留与申请结果一致，状态为 `reserved`，上报序号为 0，上报状态、磁盘回收状态和剩余字节数均为空。项目外的用户查询同一任务得到 HTTP 403 和 `permission_denied`。审计表中有且只有一条该用户的拒绝记录，动作为 `resource.read`。测试没有启动 Runner 或分配实际工作盘。

在 Windows 运行 `cargo test --locked --offline --manifest-path apps/desktop/src-tauri/Cargo.toml security::tests`，路由检查 1 项通过。Tauri 允许读取任务资源，拒绝从此入口提交资源预留。原生窗口与实际数据库分开验证。

## 节点重启时的提示

同日在 `dev / 52ea15d` 后补充等待停止、登记新实例和核对账本的操作提示。在 Windows 运行 `npm.cmd --prefix apps/desktop run build`，TypeScript 检查与 Vite 构建通过。主包 `index-LnOlPqyd.js` 为 776.41 kB，Vite 提示超过 500 kB。此次只改提示文字，没有重新操作原生窗口。
