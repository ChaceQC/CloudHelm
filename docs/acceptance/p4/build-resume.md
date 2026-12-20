# P4-16 真实构建完成后，Worker 中断会不会重复构建

这项演练在便签首版构建完成、Hub 尚未登记结果时强制结束 Worker。Runner 已经生成后端、前端和 PostgreSQL 三份 OCI 归档。恢复时，Worker 需要按原操作编号找到这些归档，核对并登记结果，再继续首版的正式验收。

## 复现

在 WSL Ubuntu-24.04 的仓库根目录运行[三版发布和恢复演练](../../../scripts/p4_release_host.py)。按[发布演练说明](release.md#复现条件)准备构建盘空间、镜像和离线依赖。演练独占本机构建资源，只在新建的临时项目中执行。

```bash
sudo env P4_INTERRUPT_BUILD=1 /home/cloudhelm/.cache/cloudhelm-r04d-env/bin/python -X utf8 -B -u -m scripts.p4_release_host --integrate
```

[中断脚本](../../../scripts/p4_build_resume.py)复用首版的正式构建。首个 Worker 由 `spawn` 启动，自行连接本轮临时 PostgreSQL。子进程在向 Hub 登记结果前读回 Runner 已写入的最终观察记录，确认使用真实构建方法后向自身发送 `SIGKILL`。数据库和专用 Docker 在此期间继续运行。

## 核对项

| 时点 | 脚本检查的内容 |
| --- | --- |
| 首个 Worker 已退出 | 验收停在 `building`，Hub 只记录了构建请求，状态为 `accepted`。按原操作查询 Runner，构建退出码为 0，专用 Docker 的资源组仍为 `running`。原构建工作流为 `PENDING`，执行 1 次，尚未完成任何步骤。 |
| 同一安装实例再次启动 Worker | 原构建工作流为 `SUCCESS`，执行次数为 2，仅完成一次 `delivery.build.apply.v1`。首版任务只有一条构建记录。请求摘要、输入、最终观察记录和三份制品的标识与中断前一致。 |
| 首版验收结束 | Hub 只有一条 `build.content_verified` 和一条 `build.execution_observed` 事件。原资源预留已释放，Runner 确认同一进程组已移除、运行时临时文件系统已回收。三版共用的构建盘由宿主在发布结束后另行回收。 |

这里中断的是构建工作流登记结果的环节。BuildKit 在生成镜像期间被终止、宿主重启和独立 Runner 接管未在此演练中覆盖。多 Agent 的重复回复、写入权、候选和费用检查见[会话恢复记录](worker-replies.md)。

## 验证记录

2026-12-20（Asia/Shanghai），在 `dev` 的 `35ad797` 工作区运行上面的首版中断检查。本轮使用 `--desktop` 继续进行三版联调和原生窗口验收。临时安装为 `f2de9ba76edf48fbbf65615094baf25b`，项目为 `p4-615094baf25b`，首版任务为 `6f8869f3a01c470293059251b6171896`。

| 时间（UTC） | 实际结果 |
| --- | --- |
| 07:48:13.614104 | Worker 进程 `10686` 就绪，工作流版本 `0.7.0`。 |
| 07:50:47.278774 | 构建 `build-operation-1dd245f60c1f4f0c842040f68bdf8e4c` 的最终观察 `engineering-build-1dd245f60c1f4f0c842040f68bdf8e4c` 已落盘。进程收到 `SIGKILL` 后，Hub 仍为 `accepted`，工作流为 `PENDING`，原预留 `engineering-resource-74c029a9a60a858c59ae3032692323349974e6e6` 的上报序号为 3。 |
| 07:51:21.872349 | 进程 `1029` 恢复原工作流。执行次数为 2，成功步骤只有 1 个。原预留上报序号为 4，状态为 `stopped`。构建登记及事件条数符合上表，首版验收 `verification-6e6b1d0b4b5b4e8584d48ede450bd9cb` 通过 50 项。 |

原构建请求摘要为 `sha256:77b74ddeab393c66045e27d247bce105acd862b3721e06c83475b00ea3cf2ac4`。首次尝试启动本轮联调时，另一轮桌面验收尚有应用容器，Runner 拒绝启动构建环境，脚本回收了专用盘。等该轮应用退出后，才另建上表中的项目。
