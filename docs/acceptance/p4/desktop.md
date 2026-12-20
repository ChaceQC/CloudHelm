# P4-10、P4-17 Windows 桌面端恢复操作检查

## P4-17 在还原库批准恢复并重新登录

2026-12-20，使用下文同一版 Windows 原生窗口和[连续发布演练](release-resume.md)第二轮的加密备份。第一次窗口操作已提交审批，但演练脚本从 `DeploymentApproval` 读取了不存在的 `value` 字段，退出码为 1。改为读取 `approval.approver_user_id` 后，在另一个还原库重新验收。

本轮由代理受托操作两个账号。WSL 临时 Hub `cfd3849a94cf407f93664adf6a09f5cb` 通过回环 HTTP 提供真实 API，Remote Agent 通过本机 HTTPS 获取许可和制品。还原后的 Worker 已完成重派检查并退出，因此窗口提示 Worker 离线。窗口连接、事件同步和 Remote Agent 的执行保持在线。

1. 从系统文件选择器导入审批账号 `desktop` 的会话。首版任务 `6f8869f3a01c470293059251b6171896` 已完成。「Runner 资源占用」中 4 项预留均已释放，3 项上报序号为 4，工作盘 `p4-volume` 的序号为 5，均显示「磁盘已回收」。
2. 原操作 `deployment-c75e636e23ae6289d8b2b28e265a8f91bc94b09d0d37cf14518a0ac5fe27fb2a` 已停止。窗口显示 3/5 步成功，数据库为 `0003_notes_title`，后端和数据库运行中，服务更新失败。核对恢复计划 `plan-e25ac2c3b197664add389bc25a19c26b382e473fa00a2736022752e4a998bf19` 只重建前端，保留迁移。
3. 八项预检均通过。勾选确认并点击「批准恢复并入队」，窗口先显示 0/2，刷新后看到 2/2 成功。操作为 `deployment-01f6dc51342ce85154b9a4b45ff2ba076a062a3b916cfa7460f0b92d518ceaf6`。后台核实后端沿用原操作，前端使用恢复操作。数据库版本行 `xmin=733` 和标题索引 `OID=16417` 未变，前端的便签 API 可读。
4. 审批命令 `6b8c0c7a52404df89b60977562db3bed` 关联审计记录 `b32985ab-435c-4cae-984c-398f103039d8`。主体 `desktop` 拥有 `deployment_approver` 角色，操作为 `deployment.approve`，结果为 `allowed`。
5. 断开并删除本机凭据，重新导入 `owner` 新会话。三项任务仍已完成，第三项版本为 v41、控制修订 r2。同一计划显示「执行成功」、审批人 `desktop`、进度 2/2。再次删除本机凭据，控制台错误和警告均为 0，关闭窗口后检查 SQLite，待核对命令和待清除响应均为 0。

## P4-17 换通道后在真实 Hub 确认交还

2026-12-20，Windows 运行 `npm.cmd --prefix apps/desktop run build` 和 `cargo build --locked --offline --features custom-protocol --manifest-path apps/desktop/src-tauri/Cargo.toml`。使用单独的测试应用标识和 WebView2 用户目录，Playwright CLI 通过 CDP 连接 Edge WebView2 `159.0.4402.72` 中的 Tauri 窗口。前端和 Rust 构建成功，Vite 提醒主包为 776.70 kB。三份 OpenAPI 核对通过，Hub 使用 `p1-hub-api-r18`。

在 WSL Ubuntu 24.04 以 `cloudhelm` 执行 `.venv/bin/python -X utf8 -B -m scripts.p4_emergency_restart --desktop`。首次等待窗口审批后，本机因 `emergency_clock_untrusted` 拒绝继续。演练改为在审批后按原授权重新校时签名，保持原维护编号和本机时钟校验。

第二次使用临时 Hub `cloudhelm-p1-05bee6f26f79`。窗口从系统文件选择器导入 `owner` 的临时会话，在「远端节点」查看维护 `maintenance-43c2d881e45649e0b36bb2eae12ed221`。原部署 `deployment-b53173679e74022e8d359a44f19213ff073c4ce93e233101dbd81f77762c0f9a` 已成功。维护动作只重启后端，三项服务均在运行，数据库修订前后都是 `0002_add_updated_at_index`。

1. Hub 通道身份变化，旧决定被拒绝。窗口显示本次核对编号 `4d354773b1694792813dbacf2c30da60`，恢复结果摘要为 `sha256:366a20a13a4f35e3f261231cd8721f98ce50fc363eb634fff9c78e5d6251c37a`。勾选核对项后点击「在 Hub 确认交还」，审批编号为 `1934f39e8ac8414b91174f649becce29`。
2. 窗口先显示「待目标机确认交还」。本机按旧摘要确认时收到 `emergency_handback_mismatch`。用新决定签名后，刷新节点显示「控制权已交还」，新执行器版本 2，环境修订 r2，解锁时间为 `2026-12-20T08:11:13.884729Z`，重新登记按钮可用。
3. 窗口核对结束后，脚本继续部署 `deployment-dffea5ed54bb4bfca83a5f80cbb2eab8037d7ff49b820f536034db20779c6b3c`，五个步骤的许可均来自新通道，环境修订升至 r3。命令退出码为 0，两轮临时容器、网络、卷和目录均已清理。

本轮审批由用户委托代理操作。Hub API、审批、SQLite 账本和本机签名使用实际实现，业务容器、构建、验收和入队使用[应急演练](emergency.md)的模拟输入。生产应急仍关闭。

## P4-10 首次窗口检查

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
