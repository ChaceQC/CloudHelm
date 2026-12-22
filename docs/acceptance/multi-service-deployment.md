# 第五批多服务交付实测

2026-12-22，按[执行方案 T25～T29](../implementation/ai-deployment-plan.md#第五批验证多服务存量数据和故障恢复)和[设计决定](../decisions/2026-12-22-deployment-multi.md)实施。下表时间使用 UTC。A 场景保留[第四批首装、升级和错误候选的记录](static-site-deployment.md)。

## 1. 环境和方法

- 软件 0.35.0，工作流应用 0.15.0，Hub API r28、Runner 消息 r3、Remote 通道 0.13.0。每轮使用 WSL Ubuntu 24.04 的独立 PostgreSQL 空库、Hub 业务处理器和 DBOS Worker。候选在同一项目中排队合并，按队首提交构建。
- 独立 Linux amd64 主机的 `p4-node-builder` 用 Docker 29.1.3、Python 3.12.10 和预热的公开依赖做离线构建与隔离验收。发布前在新的资源组里加载同一批 OCI 归档试跑。目标机使用另一套 Docker，按 OCI config 核对容器。Remote Agent 对构建归档只读。
- 项目使用专用样例和测试账号。受托审批通过 Hub 应用层提交，按每步在线许可运行，人工测试策略为 `disabled`。没有提交人工测试结果。未调用模型，没有模型费用。未测公网、生产整机资源硬上限、整机重启或真实用户流量。
- 检查使用[演练入口](../../scripts/multi_service/validate.py)、[实机核对](../../scripts/multi_service/observe.py)和[故障注入](../../scripts/multi_service/faults.py)。节点查询只返回本轮容器身份、检查结果和测试数据编号。原有常驻便签占用 58080，演练使用其他回环端口和独立安装编号。

## 2. B 场景的两个构建目录

[项目](../../examples/node-pair/README.md) `trial-pair`，导入 `d98b846d05b6a83f563114e7e8429719e7174ecb`。安装 `4b490efbb3974e15af2b0e59a23a7536`，绑定 `binding-4e8b69727e12975bcc58c7c8a4ff0f5f870c127b719695892958fa9e6324f895`，配置 `cfg-6ba3857fe203ba43125159e7`。两次独立检查都通过 `web.home` 和 `api.status`。每个归档 79,914,496 字节。

| 项目 | 首装 | 只改入口 |
| --- | --- | --- |
| 集成提交 | `306fb168f5a57d254978bbccc8e5971c6852f2a8` | `a952b5a53b7b591e626c5e1059a21f6a086d42b3` |
| 构建 | `build-operation-db913e31d88544a7a2aa0757b5b72ebf` | `build-operation-2d8066a793b14d839136afe869544ee4` |
| 验收 | `verification-dee0b90c20c74e66be55a0af53168710` | `verification-116bd1ba3d8e47318503eb3fa7edda44` |
| 试跑 | `f509e17caf9e4b25b58b1af3acd552cb`，30.89216 秒，14 次 | `446e9fc97fae4c548db0a3172c440a2e`，30.592272 秒，14 次 |
| 发布 | `release-2eb135263d9e2261b402efe7d18d5fb929538c6e6f32dd91f6da1647640a33c6` | `release-4e08c86482742784678c377949a147c7032ec66ca120f6680939f9e3e48bf0e2` |
| 计划 | `plan-91d13146ea290c523e541b13774b6172c6349cdbabdcc3e42b10ffba9197362b` | `plan-9099c2cea48c9912bbbcf961573b6b65ceeecb14caac16cc416a9e3cc8c74c62` |
| 部署 | `deployment-35b7086fc8be01fcdabe15ae4f8ec584ce693488a7e7a53a8fc254e94ccd11e9` | `deployment-1a86c46b6b068fc9858a790e2e6c9e075674400d05cbe9a69d3d95edcfe6e1d6` |
| 成功时间与观察 | 13:56:47，30.144629 秒，16 次 | 14:01:01，30.143553 秒，16 次 |
| web 镜像 SHA-256 | `e38c548c768a306ced39444c2f2b32be67bb2a36aec7c141598f4aa2aff08dc9` | `acbb9d383242170a419d4825702a4a29c45e0c111a2b7e8dcb1cb10acd2fceea` |

API 两次归档的 SHA-256 均为 `8bfec0557fc13a7016a3072cceb8bd8440ff97f7b58dedc2b1fbb4eff2706d79`，运行镜像为 `e079f7c3ccd49af8251fecf71c5803cf4aa9b57ce4ccab4a113c025bf90e94b0`。两次 Docker 读取的 API 容器均为 `c2823ac27437e7a0832db76a90b674a76a5c2ee0774d9ff725ea2e64cc4e3493`，启动时间均为 `13:56:09.90681195Z`。入口容器从 `97419cd2cf06` 变为 `269a198c3c43`，58130 端口的首页从 `v1` 变为 `v2`。API 的 `/status` 与经入口的 `/api/status` 均通过。

前期调试遇到容器检查失败、构建未通过和演练脚本读取试跑证据时缺少导入。调整了非 root 运行用户的文件访问权限，在构建中核对文件和目录权限，补上脚本导入。前两轮未保留细分失败原因。最终一轮两版各一次通过，节点 8 项预留全部释放，14:01:31 确认清理本次安装。WSL 回收 9 GiB 构建盘，进程退出码 0。

## 3. C 场景的改名便签和故障恢复

[改名便签](../../examples/renamed-notes/README.md)使用原便签源码，入口改为 58140，服务依次为 `store → api → web`。项目 `trial-renamed` 导入提交 `2ab63f745fbb442ba10b15a860e6cf54deaffbd1`。两版各通过原便签的 50 项独立检查，验收包 SHA-256 为 `5900f2e38ae34485b8ef52fca42856fe8c24ebdbbb4b06b329e9c59aa424bfdf`。两次发布前试跑都在新库中核对结构、数据与应用查询。

安装 `d025834ea7314d0388dc0c32631df2b4`，绑定 `binding-45b649d61335735670cae2c10713ff53189190e48dfb857b8e9fe7988b7371d6`，配置 `config-d025834ea7314d0388dc0c32631df2b4`。运行镜像列为 SHA-256。

| 项目 | 空库首装 | 存量升级 |
| --- | --- | --- |
| 集成提交 | `2356ee0c2325d2767ae4741e1bf46feda34ab52a` | `57444fb2959a6d2c8ac43bffd480d23ab388b3b5` |
| 构建 | `build-operation-501a923611a14fefb0fd146c7dd38b82` | `build-operation-1bf12f602e5f4b7a85f2afeab96a65c8` |
| 独立报告 | `verification-ad40bc8442a44b0d9e93ab0b8de9ae45` | `verification-dd01990596134ba09aa5f89a3da7e46f` |
| 试跑 | `99b580e965bb4430aa06cd20d9d1f225`，31.573334 秒，12 次 | `f523c527c5a446c18637c422f07b1d2b`，31.507248 秒，12 次 |
| 发布 | `release-371ed19b8dd1c1baba9ff00ae93c03fd017832fd89e1cb294b27a00e30944342` | `release-b9a7aa432310788b2cddbfeffa3f3379dd9f8cbb0aea07515406ca4488ac7f6e` |
| 原计划 | `plan-dc7b9b2f8926dda73f2be7485ca99a624195159e92fad89f01028f0a44a529d8` | `plan-89bffcbfdf836985197221c9c0b8c3e5c91cfdd54499a844600606725989f4e0` |
| 原部署 | `deployment-4439145aa2d5158d9b52c44b557fb12deb5c2bb87db8c5e98eb8abb439f0abf1` | `deployment-1624e23dd00561dda47e67d58449d094b823037e2de033f40b5adb8490c10b97` |
| api 运行镜像 | `ad40d864ce6fe2887bb56b9f5aacf51b850ecf159572a4187606584168b80909` | `b6ea1a1c5d6e48bfe25da72b2f0f47d52ae870b0b4f7c2fd72ab6abca129e9d1` |
| store 运行镜像 | `f7ebf09eb01b02bb9904972705248217baeaed03e2a0a7ed24a77740b0aee98c` | `f7ebf09eb01b02bb9904972705248217baeaed03e2a0a7ed24a77740b0aee98c` |
| web 运行镜像 | `7e9599ff4c4960f10ffb7463e58191b08f7d3c784c3db19420c38fd4db115229` | `4d9c7c061a0437d83e96b2c250aba4cf491623083818c5ad14810206e1ee0777` |

1. 首装于 14:11:14 成功，健康观察 32.633631 秒、13 次采样。实际版本为 `0002_add_updated_at_index`，版本行 `xmin=733`，标题索引不存在。通过本轮 HTTP 入口创建编号 1 的便签，正文使用本轮安装编号。
2. 升级时，演练执行器在迁移事务提交后丢弃响应。按原部署操作和输入摘要 `e74e5fa6582b16254f362e2551b3b339d62e452f141c6a1081c1fb704a0d5403` 查询，取回 `schema_integrity`、`data_integrity` 和 `application_probe`。查询事务只读。
3. 随后临时移走本轮入口镜像标签。新 API 已运行，入口创建失败，节点返回 `remote_service_update_failed`。现场只有 `store`、`api`，没有完整 Release，未执行健康步骤。故障注入结束后恢复原标签。14:16:45 请求停止，14:16:50 收到停止确认。
4. 重新审批 `plan-d8693d7beec02f83880706d3bedce07115ddf4603cff8a9c3365c859cba2cdbf`。恢复操作 `deployment-c22c02b5e4068735499926b34a3ba5b1e8b548918ddce0c550f91cb62c553075` 只补建 `web` 并检查健康，未再执行迁移。14:17:40 成功，观察 31.337025 秒、12 次采样。
5. 恢复后，数据库仍为容器 `9f2e3ac1da5815955272bd533de49c625eb3878d9371c5096c088704099acb14`，版本 `0003_notes_title`，`xmin=747`，标题索引存在。再次读取编号 1 的便签，标题和正文均与原记录一致。迁移账本从 1 条变为 2 条。升级调用跟踪只有一次执行、一次原操作查询，API 仍归属于升级操作。

首装一次成功，升级按预期部分失败一次，重新审批恢复一次成功。14:17:51 远端确认清理，8 项节点预留均已释放。WSL 业务进程退出 0，清理进程首次退出 1，原因为 `storage_loop_detach_not_confirmed`。查到 `wsl-pro-service` 所在挂载命名空间仍持有本轮卷。核对后备文件、设备和挂载点后，仅卸载该卷并用原存储编号 `dev-storage-feab4aba54a54379b3ce381b6c015e3a` 运行 `development_storage_maintenance remove`。14:18:57 确认回收 9,663,676,416 字节，剩余占用为零。

## 4. C 场景的原服务名回归

项目 `trial-notes` 使用 [standalone-project](../../examples/standalone-project/) 的前后端源码、原服务名和原验收包。导入提交 `4784d0f81df381e6fde05326e0c98d43df73f362`。按本批的项目描述和源 Compose 声明 `postgres → backend → frontend`，使用 58141 端口。保留常驻实例和它的 58080 端口。此项覆盖新声明流程，旧版在线 Compose 没有原样用于实机部署。

安装 `9d781863855a45f5aa282f6874df74d0`，绑定 `binding-2c934a29eb3e462f540f833f4638681429aefc207c035dfad354d8c2b9e3d648`，配置 `config-9d781863855a45f5aa282f6874df74d0`。两版各通过 50 项原便签检查。运行镜像列为 SHA-256。

| 项目 | 首装 | 正常升级 |
| --- | --- | --- |
| 集成提交 | `6a4b7837bc17b5d15331f8cf617c3fdf13e167d5` | `70d3308f0eee3721f41ddf633046a352a8e2e72a` |
| 构建 | `build-operation-b65c368c1e2c4583ba6628fd9ddea35a` | `build-operation-22ce4aca0e58434394739ac687fb6427` |
| 独立报告 | `verification-09a3c8de9ff9480b80f94e285dadb113` | `verification-4e0fc637fab64b8794411522d448d241` |
| 试跑 | `c9ef237d447845e983f64c442bf239ae`，31.551013 秒，12 次 | `a4867f78fdfa4926a3a542b02fa2b5f1`，31.494323 秒，12 次 |
| 发布 | `release-1a0a8cdbe4e75a546513cf3f06295b93789ba4e1270e681f5d836e8474d78a8d` | `release-9ca73d7d47ea26fdd1b4029d6f42185dc72893a54f480540cef209d20b16dbbf` |
| 原计划 | `plan-305813f646041db3f81ba22894d4cb8e667eac518cddb4bb9b3767986b21b4b3` | `plan-d6072430ad937d6b191a92b0d3caeabe7c02a9cbc8f829acc1488087e88e33b3` |
| 原部署 | `deployment-4773c57c3b7b7650ae801c1b4a728baff3c238e03ccdc68fab221479a80a951b` | `deployment-5209d310e44afbccef97011eace45485fb9aa0280300721ee3e56c9382425330` |
| backend 运行镜像 | `940efa8eca0165c5abb2d954471110227beb6b278ad84f69498bd3a6456e5414` | `f0f2cce241b21fd672b0de2b1bc07ebcffc9326ae781b391ef65997e1a1c4605` |
| frontend 运行镜像 | `d7235c53413b218b7cf6a07c5bd4548877ebd78f44ae4c11c3882af7fabfb4d3` | `bd97141f4a912997921666495977e6082ad6a77c0672d75bf3234bc755df5c1b` |
| postgres 运行镜像 | `f7ebf09eb01b02bb9904972705248217baeaed03e2a0a7ed24a77740b0aee98c` | `f7ebf09eb01b02bb9904972705248217baeaed03e2a0a7ed24a77740b0aee98c` |

14:27:54 首装完成，观察 30.055705 秒，采样 12 次。14:34:22 升级完成，观察 32.650649 秒，采样 13 次。数据库容器 `5c4552dc50d27260f973b7b90da7f178dbc8ac34616f394be62cba7f9537ea6e` 未变。再次从入口读取了原编号 1 的便签，核对标题和正文。真实版本从 `0002_add_updated_at_index` 变为 `0003_notes_title`，标题索引从无到有，成功账本从 1 条增至 2 条。首装、升级各一次成功。14:34:34 清理本轮部署，8 项节点资源释放，WSL 回收 9 GiB，退出 0。

两轮实机升级后又加强了 `0003_notes_title` 的节点后置检查，增加标题索引和便签正文核对。[WSL 专项检查](../../scripts/multi_service/check_migration.py)在临时 PostgreSQL 中验证跨实例被拒、写入后升级、丢弃响应后按原操作查回成功以及删除目标索引后返回 `unknown`。该增强未再进行整轮跨机部署。

## 5. B 场景的共享镜像和依赖故障

[共享目录用法](../../examples/node-pair/README.md)让两个服务都从 `./web` 构建。项目 `trial-shared` 导入 `23d078b26a3f28353555a6c995126cc0ca088914`，集成提交 `aacae839ddbbb96a594d5fbf917a565f0fbfe1d0`。安装 `7f8e5afc1c264ca584cec0b6c6cec84e`，绑定 `binding-504c4f046dd0ec7a75a18980b95aacb1d0bbcc2049449911cef0355296aa4bc5`，配置 `cfg-1de58aff09514dfb248da575`。

| 阶段 | 原操作和实测 |
| --- | --- |
| 构建 | `build-operation-769099b33fae40ad8294eb7b9bbca037` 只构建一次。两个服务共用一份 79,914,496 字节的归档，SHA-256 为 `99ef3a8ead62ae68635d05441b4cdfc61a78b21cdf691945fd333bc62f81bd0d` |
| 独立验收与试跑 | `verification-e38f0d89f7354981b473b46776ccfcb4` 通过两项检查。`7b77b27a33c2463c8087f7c90ab403c7` 持续 32.164485 秒，采样 15 次 |
| 首次计划 | `release-21d8f2ba53e8b70e429d60fcab51b2ead1390e1fba4466f8dee10cd0af701bbd`，`plan-c566f857a69afa0e007ad5e82a59fba3a87c38d526df0983142f054e6164291c` |
| 依赖故障 | `deployment-cef868b7a8f3e24618f6d8f5b8b09b4fe8fac130568bea2093968a73c1ae590d` 在启动入口前停掉演练 API。14:39:54 Docker 只看到停止的 API，两个服务的本地标签都指向 `e38c548c768a`，58130 未监听。等待就绪超时后得到 `remote_health_failed`，健康步骤未启动 |
| 恢复 | 14:40:36 确认停止。审批 `plan-5bb71666aecc9ce2dd9f866d10a8505a2c5720efd45b20f74d750813cf743dc8` 后，`deployment-a533ef563a728bce1d282b6f6d21e3df716f4fa313afb7ba1736e2a5960cae70` 按 `api → web` 重建并完成健康检查，30.154283 秒、16 次采样 |

首装按预期失败一次，恢复一次成功。恢复后两个容器 ID 分别为 `1db2fb745d45` 和 `c30b436dd231`，运行镜像相同。首页返回 `v1`，经入口读取 API 返回预期 JSON。14:41:53 确认远端清理，5 项节点预留释放。业务进程退出 0，WSL 清理首次退出 1。按第 3 节相同方法处理 `wsl-pro-service` 保留的本轮挂载，14:42:50 用存储编号 `dev-storage-ea81b5a13eca44d8a6eec49b7e9f34dd` 确认回收 9 GiB，剩余占用为零。

## 6. 复测方法与限制

在 WSL Ubuntu 仓库根目录先运行 `.venv/bin/python -X utf8 -B -m scripts.multi_service.check_inputs` 和 `.venv/bin/python -X utf8 -B -m scripts.multi_service.check_migration`。前者读取真实示例，用内存制品和连接检查端口重映射、服务改名、缺少检查、依赖环、共享归档冲突、第三方来源、迁移断链与分支、未知起点和不支持的停机声明。Hub 检查凭据引用，节点才核对实际连接指向的服务及库名。后者单独运行一次性 PostgreSQL。

跨机复测先按[独立节点说明](../development/p1-independent-runner.md)准备专用工具、公开缓存和已核对身份的 SSH 连接。设置 `P4_NODE_TOOLS`、`P4_SFTP_TARGET`、`P4_SFTP_IDENTITY_FILE`，用 Windows OpenSSH 时另设 `P4_SFTP_CLIENT=windows`。不要把私钥或数据库密码放进命令参数。确保 58088、58089 以及相应的演练入口空闲。对同一台演练机依次运行以下命令，不能同时启动多轮。

```bash
DELIVERY_SCENARIO=pair .venv/bin/python -X utf8 -B -u -m scripts.static_site.validate
DELIVERY_SCENARIO=renamed .venv/bin/python -X utf8 -B -u -m scripts.static_site.validate
DELIVERY_SCENARIO=notes .venv/bin/python -X utf8 -B -u -m scripts.static_site.validate
DELIVERY_SCENARIO=shared .venv/bin/python -X utf8 -B -u -m scripts.static_site.validate
```

以上命令使用 WSL 的 root 启动专用工作盘和资源控制，业务进程降权到 `cloudhelm`。每轮重建临时仓库与空库，提交和操作编号会变化。输出保留提交、验收包、逐服务归档、试跑、计划和执行结果。演练结束回收临时库和制品。14:42:51 复查，原便签 58080 返回 HTTP 200，已有 Remote Agent、专用 Docker 和独立 Runner 仍运行，本批容器、镜像标签、端口和节点临时目录均已清理。

未采集整轮资源峰值。本批未重新运行 A 的完整实机流程，未做 Windows 原生窗口操作、独立人工验收、SSH 一键安装或旧生产库接管。现有环境继续使用原配套组件，历史操作按原账本核对。切换时按[执行方案第 12 节](../implementation/ai-deployment-plan.md#12-设计评审与同版切换)先查明在途操作，单独安装同版控制面。
