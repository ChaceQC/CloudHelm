# P4 便签 0003 的候选、审查与发布

2026-12-20 在本机新建的隔离环境中，便签 0003 通过全部 53 项正式检查，受托审查后合入本轮项目，并成功创建一条 Release。此次发布验证在本机完成，未连接独立目标机。

本轮从空库和全新的托管 Git 仓库开始，使用 [P4 分析第七节](../../implementation/p4-analysis.md#七我最建议先做的第一项任务)指定的便签标题索引。P09 只提供迁移思路和原有独立检查脚本。本次重新提交、组合、构建并验证候选，没有采用 P09 的报告。

## 复现条件

在本机 WSL Ubuntu 24.04.4 的仓库根目录运行。使用 Python 3.12.13、Docker Engine 29.1.3、containerd 2.2.1、systemd 和 cgroup v2。本次工作区基于 `dev` 的 `cf59a23`，包含同批未提交的演练脚本。

- 需要本机 `cloudhelm` 用户，能够使用默认 Docker。宿主维护入口用 root 创建 9 GiB 的 ext4 构建盘、启动专用资源服务，并在结束后回收。本轮的 Hub、工作区、构建和验收通过普通用户进程运行。
- 预留 `127.0.0.1:55521` 给一次性 PostgreSQL，预留 `127.0.0.1:58080` 给前端。整个构建和验收期间，请暂停本机其他部署演练。Runner 在启动专用 Docker 前会核对默认 Docker 内是否有带 `cloudhelm.*` 标签的容器，已停止的容器也在检查范围内。
- 按[离线依赖准备说明](../../development/p1-engineering.md#41-离线依赖种子准备)预置 `~cloudhelm/.local/state/cloudhelm/engineering-seeds/` 和 `python-dependency-seeds/`。脚本复制离线 npm、Python 和基础镜像资料到本轮私有目录。还要在默认 Docker 的 containerd 镜像库中备好下表的三个公开镜像。

| 镜像 | SHA-256 |
| --- | --- |
| `python:3.12.13-slim-bookworm` | `4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2` |
| `postgres:16.13` | `5d143123fdf80462d1778cd4f24b9f7ca13c87174bca19141fb194c5a1ebca59` |
| `moby/buildkit:v0.34.0-rootless` | `f9fad9251904053271e79f96b918e67f0750f34cd621f439b0c341b66ca31359` |

[宿主入口](../../../scripts/p4_release_host.py)只使用新建的本机临时项目。脚本会代本轮演练项目的所有者提交受托审批，仅在有相应授权的本机演练中执行。命令结束后会清理临时数据库、Git 仓库和归档，复现时将得到新的项目、操作和报告编号。

```bash
sudo /home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -B -u -m scripts.p4_release_host
```

需要继续做本机便签部署时，在同一条命令末尾加 `--integrate`。该选项在清理前把本次 Release 和归档交给[升级演练](../../../scripts/p4_integrated.py)。运行 0002 首装场景还需准备[本机首装镜像](local-delivery.md#如何复现)。

## 审查依据

[任务准备](../../../scripts/p4_release_project.py)导入示例提交 `7ec1ab83bdc963b4d6521d832f7f53f7a874dc11`。[候选脚本](../../../scripts/p4_release_candidates.py)通过两个工作区分别修改 ORM 和 Alembic 迁移，按现有需求变更规则先登记 `migration-initial`，再登记 `migration-revised`。本轮直接提交已知的文件修改。会话只用于分配工作区，启动 Worker 前就中断了待执行的模型请求。

[发布脚本](../../../scripts/p4_release.py)通过 Hub 的应用层和 DBOS Worker 发起队首检查，使用[独立的正式验收资产](../../development/p2-verification.md#文案和迁移验收)。审查时把最终候选的全部 33 份文件和导入时的 32 份文件逐项比对，核对只有以下变化。

1. `backend/app/models.py` 新增 `ix_notes_title(title, id)` 声明，保留 `ix_notes_updated_at`。
2. `backend/migrations/versions/0003_notes_title.py` 在 `0002_add_updated_at_index` 后创建同一个非唯一索引，降级时删除新索引。

本机审批由项目所有者委托脚本提交，审批原因保存在合并队列。没有代填人工测试结论，也没有修改 CloudHelm 仓库的分支。合入目标是这次演练新建的便签 Git 仓库。

## 实际结果

| 记录 | 本轮编号或摘要 |
| --- | --- |
| 项目、任务 | `p4-37709d78ab51`、`928f5b0fb1a24b629e858bb666e57847` |
| 最终输入 | `p3-migration-input-097271f2faf8dc57da4559aab10d66f01f5560da8322a4dd996c53fa2987e5f0` |
| ORM、迁移候选提交 | `e8571720621340298217cea5d60b9eae1abe5865`、`7eccdd8c1520dfeea025bee39f394effacae5dc4` |
| 队列条目 | `merge-entry-feee574141634cabb0b3360c3da5f61a` |
| 集成尝试 | `merge-attempt-feee574141634cabb0b3360c3da5f61a` |
| 队首构建提交、合入后目标分支及 Release 来源提交 | `cbdc571293c9ddb138ead355b4fb5fb04ae690f1` |
| 构建操作 | `build-operation-13e17279a41945d1911c6c088df88323` |
| 正式验收报告 | `verification-4e8e389fb81449abac26aa6d6a47f6c4` |
| 验收资产 SHA-256 | `d8e112d5b8bbe943b57af621ccafb097f857289a986ff23f377021826c6edd2e` |
| 受托审查 | `merge-review-fd09756bd6be4ff98cc34dca78324917` |
| 归档运行验证 | `artifact-runtime-76d2eab958f04404889b2310c847fbb3` |
| 归档运行验证 SHA-256 | `53d6f06c313d3795848154d17b2688ea348c2f5ebcc956a19600dbccbd972234` |
| Release | `release-685121b18f037c9f74a657e40aaf3f9fe12f770cec364beaf898fdbd78670034` |
| Release 记录 SHA-256 | `3dd83a3706a5e9c6b688d9fffaafdfef98616b61eac95d53704dcf95aaca9f9d` |

正式验收四阶段退出码均为 `0`。`baseline` 通过 46 项，包含空库升级、带两条同名便签的 0002 旧库升级和 ORM 检查。`seed` 通过 3 项，`verify-persisted` 通过 2 项，`not-ready` 通过 2 项。没有失败、缺项或完整性错误，审查时队首只接受本轮这一份报告。

合入后，Worker 在开发 Runner 的另一个资源组中按发布配方重新加载三份归档，执行配置检查、迁移、服务更新和健康检查。数据库版本为 `0003_notes_title`，`schema_integrity`、`data_integrity` 和 `application_probe` 全部通过。健康观察从 2026-12-20 02:21:32.669141 UTC 持续到 02:22:07.270553 UTC，共采样 12 次。Worker 在确认资源组停止后登记了归档运行证据。

| 制品 | 归档字节数 | 归档 SHA-256 | OCI manifest SHA-256 |
| --- | ---: | --- | --- |
| 后端 | 62,833,152 | `5e7513833e58c9a0655d4c027fbd0362b88bb66657f46dabb975189504d5fe43` | `8e76caf437992e6688176cd46caa44bb78c6423d8bb8e24b498f4623d3363aa7` |
| 前端 | 26,081,792 | `26933e65ad739d08098ea4e1094bee186e743ba3ad3844104b3b7e1b3c7661e3` | `ccde2608acc246726a73acd5bf4dd7c53e520cce35642519e6ecd7b635885835` |
| PostgreSQL | 160,163,840 | `583c7eca614e9285b00ec975d27eb0cd498d3b723f606b2452f64a9a05346151` | `3102b2114b39383b61fa194e5929734c72a56ce366dbb391509b1f07aef10f9f` |

三个实际加载的镜像 ID 都与表中的 OCI manifest 摘要一致。`DeliveryApplication.command` 返回 `201 delivery_object_created`。相同幂等键重发得到相同结果，查询项目仍只有一条 Release，其两条证据分别是本轮正式验收和归档运行验证。此时任务仍为 `active`，模型请求数为零。

## 同一份 Release 的本机联调

首次联调在发布成功后保留了临时实例，通过本机套接字先后调用两次 [p4_integrated.py](../../../scripts/p4_integrated.py)。第一次执行正常升级和故障恢复，第二次单独检查迁移中撤销审批会话。下表属于这轮分开执行的记录。后续移除了调试中提前返回的代码，宿主入口直接串行运行三个场景。

这三组环境各自使用独立的容器、数据卷、网桥、节点凭据和操作账本，共用本机默认 Docker。Hub 与节点通过本机 HTTPS 传递部署许可、归档和结果。两次首装 0002 使用本机镜像及演练脚本准备的发布记录，跳过了 0002 的正式发布检查。所有 0003 操作都使用上表的新 Release。

| 场景 | 操作 ID | 实际结果 |
| --- | --- | --- |
| 正常环境首装 0002 | `deployment-531f857936c5c00e0921734885f7de6e4a417aa98f397822570970eaf51db7b9` | 通过，健康采样 12 次 |
| 正常升级 0003 | `deployment-a4c1ed28e08846df60dd3cb4edc1d4a95e2ccdb9058bbdc1a5c13e955ebf4d02` | 通过，健康采样 11 次 |
| 故障环境首装 0002 | `deployment-ca67f091a830a88c230490fd831e1a161f1faa27f833147e67edb7c4b6db088a` | 通过，健康采样 11 次 |
| 升级中丢弃迁移响应，随后前端创建失败 | `deployment-4c9a18aa2288e84793784b72408915110d574d4efffa116ade00823699257b1f` | 原迁移查询成功，服务更新为 `failed_known`，环境为 `partially_applied` |
| 只恢复前端 | `deployment-9d7d222d5a3df127e42cd2871eab764585a4058f997367c458a2f1fc2e8bb047` | 通过，健康采样 12 次 |
| 再次部署同一份 0003 | `deployment-983435ddf8d00fb574a608026b9ad1aea88faef67d3c9bc4ded54c665c84daf3` | 通过，健康采样 12 次 |
| 直接首装 0003，迁移过程中撤销临时审批会话 | `deployment-a76cd63c9f6dee02f275b2a455383223bad6d1b2a6fe1dd5947f870f4a68ec4d` | 迁移完成，未启动服务更新及健康观察 |
| 有效会话重新审批，恢复两个应用 | `deployment-8244b191637dd1035b214f527f7f7b2b62d35fa680dfacfe3aa03a7991889b86` | 通过，健康采样 13 次 |

正常升级和故障恢复都保留了三条便签，并成功新增、读回第四条。故障场景中，节点在数据库提交后丢弃迁移返回值，再按原操作查询。脚本临时移走了前端镜像标签，Docker 未能创建前端，现场只有数据库和新版后端。提交取消后 0.825 秒收到停止确认，重新审批只补建了前端。后端容器未被替换，数据库版本行 `xmin=749`、新索引 `OID=16422` 在修复和再次部署后保持不变。

撤销审批会话时迁移容器仍在运行。撤权后 1.779 秒确认进程已退出，2.365 秒确认 Hub 已收到停止记录。恢复前后数据库版本均为 `0003_notes_title`，版本行 `xmin=733`，索引 `OID=16417`。本次未在不同物理机上执行，也未验证另一份后续 Release。

## 复现中遇到的问题

第一次检查在验收后误用只接受目标分支历史的 Git 读取接口核对待合入提交，返回 `git_commit_outside_target`。改用 [read_snapshot_bytes](../../../modules/integration/merge_builds.py) 按合并队列的候选清单读取。第二次构建成功后，其他演练占用默认 Docker，启动正式验收资源时返回 `engineering_resource_start_unconfirmed`。两次都核对并停止了本轮资源，清理了临时库与构建盘。错开其他演练后从空库重做，以上成功记录均来自第三次执行。

## 清理与中断

第三次执行中，发布及部署联调进程退出码为 `0`。四个执行资源组均已释放，构建盘的预留仍为 `releasing`，需等实际收回磁盘后才能清理。另一场演练在此期间创建了独立挂载命名空间，继承了本轮专用盘的挂载。宿主卸载后发现 loop 设备仍在用，返回 `storage_loop_detach_not_confirmed`，外层命令退出码为 `1`。

等另一场演练正常退出后，再次核对本轮五条资源记录均为 `stopped`、四个执行组已回收磁盘、该 loop 设备已脱离。随后调用存储维护入口，对原编号 `dev-storage-22e3ecdeb37f4167a3b60a289bcd2227` 执行 `remove`，确认磁盘文件已删除，可用空间增加 9,663,696,896 字节。临时数据库、归档及本轮私有目录已清理。复现时请避开其他会复制当前挂载的演练。

整理入口后，在另一套空库执行定向中断检查。等首次输出 `migration-initial` 时向宿主脚本发送一次 `SIGINT`。演练进程因中断返回 `1`，宿主卸载并删除了专用盘，可用空间增加 9,663,688,704 字节。检查程序核对临时目录已删除，`127.0.0.1:55521` 可重新绑定，退出码为 `0`。这次只验证了提交候选时中断的清理，没有再跑完整构建和联调。

之后一次联调在补建前端、写入 SQLite 后中断子进程，另一个进程按原身份补报了结果。会话中断后确认临时目录已清理，未能取回最后一组的结果和退出码。这轮没有计作整场通过。

## 重新发布与进程中断演练

2026-12-20 在 `dev / ac46e59` 工作区加入本批许可、停止与重新登记的修改，使用新的临时项目。WSL Ubuntu-24.04 以 root 运行下列命令，普通用户负责候选、审查、构建及部署。本轮没有复用前面几次演练的数据或报告。

```bash
/home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -B -u -m scripts.p4_release_host --integrate
```

| 项目记录 | 本次编号 |
|---|---|
| 项目与任务 | `p4-d00d9c4cd482`、`5cc254912d7f4205af8f7255e6f6e201` |
| 队首提交和受托审查 | `e061637bbca186037283e4c10549fce4636a4e7c`、`merge-review-5a9da99ed87044449b00788590d89dfc` |
| 构建与验收 | `build-operation-5bcdf714675e45279885b484585c3101`、`verification-62c7918ab11b4da1b5386d40b8c4d7c4` |
| 归档运行验证 | `artifact-runtime-cc7ec1c5cee44b5fbe3f2c67e6069edd` |
| Release | `release-0e4229a2e1de4c97684b7431ac06a8f12a375a0840f88ed1076e7dad8e3b45db` |
| Release 记录 SHA-256 | `e811ea99a7e51e1128fbb6a0db5c44cbeabae6978cf14055c1f093fc7b47c8c3` |

四个阶段依次通过 46、3、2、2 项检查，合计 53 项。合入本轮临时便签仓库后重新加载归档，三项数据库检查全部通过。健康观察从 `2026-12-20T05:13:25.765709Z` 到 `2026-12-20T05:14:01.184358Z`，采样 13 次。同一请求重发后仍只有一条正式 Release，模型请求为零。

| 操作 | 操作 ID | 实际结果 |
|---|---|---|
| 正常组首装 `0002` | `deployment-129ab0fa1c87bfef13adb2aec7bda0669c617bcd10561c14eebb55e7217951f1` | 通过，健康采样 12 次 |
| 正常升级 `0003` | `deployment-73044541bed3f803ea81047e1f2fa418786d1288e14fe0670d182a2a04564369` | 通过，健康采样 12 次，保留三条旧便签并写入、读回第四条 |
| 故障组首装 `0002` | `deployment-1145ac4a4d8f587c107bbd8a9990d6c11713d980f598fb632b8c73c83e4b6516` | 通过，健康采样 13 次 |
| 迁移响应丢失，前端创建失败 | `deployment-3dfdd106da7e46375871375224b17b3bc9989f4da9fbadb00382a39459982b5a` | 查回原迁移成功。取消后 0.650 秒收到停止确认 |
| 补建前端后中断进程 | `deployment-5f81e55329f1531e5ec431e7068a3f096f9511634ec4060ab8d8c465249dc140` | 维护进程补报成功结果，原健康检查没有启动。申请取消后确认停止 |
| 重新登记后审批恢复 | `deployment-0362d6c3bd5051a339e303a9224885c383352e610bb87fa0589d5b9347d56084` | 重建服务列表为空，健康采样 13 次。前端容器 ID 保持不变 |
| 故障组再次部署 `0003` | `deployment-914e4c926e8ba7e6006048d37376fbe8a65e14c127e835a932749c44a856c62d` | 五步通过，健康采样 13 次，仍能读回四条便签 |
| 直接首装 `0003`，迁移中撤销审批会话 | `deployment-bfa1f2a986681bec3f43c55e0787bd4ab4527b0ff068a1e2f7a8cb6d24822fc7` | 迁移完成，未启动服务更新和健康检查 |
| 换有效会话重新审批 | `deployment-2b647b7739922fa6f53d50e3ee2983b6e38fc5520c32aa28ef6314f530bed368` | 恢复后端和前端，健康采样 13 次 |

[中断演练](../../../scripts/p4_integrated.py)在前端创建成功、结果写入原 SQLite 账本后，向执行子进程 `43362` 发送 `SIGKILL`。此时 Hub 只看到服务更新正在执行。另一进程改用新实例 ID 和时钟后，正常轮询收到 `remote_executor_stale`。按原操作核对时，成功补报了服务更新，健康检查仍未执行。

[登记检查](../../../scripts/p4_executor_restart.py)先申请取消。确认停止前，Hub 拒绝登记，返回 `target_executor_replacement_active_operation_pending`。确认停止后，节点列表中的进行中操作数为 0，环境仍保留原操作 ID。故意漏报这个 ID 时，SSH 脚本的账本检查返回 `remote_executor_reconcile_ledger_busy`。提供完整列表后通过。

新实例以 `generation=2` 登记，重复查询同一请求返回原结果。新实例上报前，Hub 不提供恢复版本。现场与停止记录一致后，重新审批的计划没有要求重建任何服务。核对前端容器 `53dbda1e7625`、后端容器和各自来源操作，均与中断时相同。此时 SSH 脚本再次检查账本通过。这里实际执行了子进程中断、HTTPS 请求、Hub 登记事务和 SQLite 检查。SSH 主机指纹与启动信息由脚本模拟，没有通过 SSH 重启 systemd 服务。

故障组在迁移后和再次部署后比对了原数据库容器、版本行 `xmin=749`、标题索引 `OID=16422` 和两个索引的定义。数据库容器未变，版本行和索引没有重建。恢复后重新部署的仍是同一份 `0003`，未构建后续版本。

撤权时迁移容器 `614de61e7297` 仍在运行。撤权后 1.574 秒确认迁移进程已退出，2.116 秒确认 Hub 收到停止记录。换用有效会话重新审批，恢复应用前后均为 `0003_notes_title`、`xmin=733`、`OID=16417`。

这次由同一个宿主入口连续运行三组场景，测试进程和宿主命令退出码均为 0。四个执行资源组均为 `released`，构建盘在删除前仍为 `releasing`。随后确认 loop 设备脱离、磁盘文件删除，可用空间增加 9,663,696,896 字节。复查本轮数据库和三组环境的容器、卷、网络、镜像标签以及临时目录均无残留，端口不再监听。
