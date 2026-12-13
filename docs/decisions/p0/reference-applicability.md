# P0-G02a 示例项目与首条链路适用方案 r1

> 日期：2026-10-15（Asia/Shanghai）
> 工作包：P0-G02a
> 修订：核验方法 `p0-reference-applicability-r1`；使用数据模型 `p0-decisions-r1`
> 设计依据：D04 §1.1～2、§3～8；D03 §4.2～4.4；首条链路规格
> 说明：本文记录示例便签项目到产品部署规格的字段分类、编译规则和保留约束，不代表 P1 编译与部署链路已实现。

本方案依据 [D04 §1.1～2、§3～8](../../design/04-release-deployment.md)、[D03 §4.2～4.4](../../design/03-workspace-build-resources.md)、[首条交付链路规格](../../implementation/reference-chain.md) 和 [PROJECT_PLAN.md](../../../PROJECT_PLAN.md) 制定，使用 `p0-decisions-r1` 数据模型，不修改已锁定的示例项目文件或历史 InputSet。

核心结论：示例便签项目可以作为首条交付链路的源码、构建和独立验收输入，但**其开发用 `compose.yaml` 不能直接作为产品部署输入**。本文先确定字段的复用、编译和拒绝规则；后续由 P1.2/P1.3 实现编译逻辑，P1.4 生成经审批的完整部署计划并做真实交付验证。严禁通过删掉资源限制、只读根、网络或超时字段来迁就旧版实验解析器。

## 1. 核验输入与来源

| 对象 | 核验依据 | 适用范围 |
| --- | --- | --- |
| 历史来源 | 本机历史 Git 仓库提交 `3293a09c2501ee5bace398c6214dfcb7016c0824`，子树 `examples/sample-repo-python`（tree `b765b5f8ee988cd1d95f8a45dd6960597d047573`） | 仅复用 FastAPI 健康与指标检查语义；React、PostgreSQL、Alembic 与便签业务为本阶段新增 |
| 当前示例项目 | [reference InputSet r1](../../acceptance/reference/input-set-r1.json)，`source_commit` `6dd8b605a5cc4b7b641cc0f9b4f2633614c6e757`，共 36 个源码、锁、需求与独立检查文件 | 已核对工作区与该提交各文件的 SHA-256 一致，未变更原文件 |
| InputSet 清单文件 | SHA-256 `119053f06e8adb7f56a19b1c7622e5f9249f40697029a6a3c673f7ebc88e43d0` | 核验脚本先校验清单本身，清单变动则拒绝 |
| 开发 Compose | [compose.yaml](../../../examples/standalone-project/compose.yaml)，SHA-256 `3a5fcea0d2885144e06e3040b25d0d2c8aa0679dec10f0406657622c483e8132` | 包含 `postgres`/`backend`/`frontend` 三服务，仅作本地开发运行入口 |
| 旧版实验解析器 | [compose_probe.py](../../../scripts/p0/compose_probe.py) 的 `parse_source`，SHA-256 `e3e64ab0b0ded0defc823103286191d415ee09b3d97f8c05a5f26ae744c101b5` | 属于 `cloudhelm.p0.experimental` 实验探针；本次只调用纯解析函数，不调用 Docker CLI |
| 历史运行记录 | [validation-r1](../../acceptance/reference/validation-r1.md)、[Compose/Remote 验证](../../acceptance/p0/compose-remote.md) | 保持原貌，本文补充当前适用规则而不回写历史记录 |

核验历史来源时只读取指定 Git 对象，不执行历史代码：该子树包含 14 个文件，显式 GET 路由只有 `/health` 和 `/metrics`，依赖只有 FastAPI、`prometheus-client` 和 Uvicorn。若历史仓库不可用、对象缺失或任一文件摘要不符，核验脚本直接以非零退出码报错。历史记录中的 `backend`/`frontend` image ID 仅代表当时本地运行身份，不能直接充当未来归档 SHA-256 或 Registry manifest digest。

## 2. 分类含义与完整字段清单

字段分类含义如下：

- `reuse`（可复用）：语义或标准结构可直接作为后续输入。
- `controlled_compile`（编译转换）：由平台构建、配置与环境绑定模块编译为规范化运行规格，经验证后生效。
- `reject`（拒绝）：不进入产品部署声明，禁止静默忽略或降级放行。

下表覆盖原 `compose.yaml` 的全部映射字段（列表元素随原文件摘要校验）；新增字段或源文件修改均需更新决策并重新核验。

| 字段路径（`services.` 前缀按服务名展开） | 分类 | 处理规则 | P1 实现要求 |
| --- | --- | --- | --- |
| `name` | 编译转换 | Compose project 名由平台 `EnvironmentBinding`/安装身份生成并持久化 | 开发名仅作参考，不能用可改显示名接管资源 |
| `services`；`services.postgres/backend/frontend` | 可复用 | 保留三个稳定的 service key；Release 包含全部三份制品 | 不能遗漏数据库或隐式增删服务 |
| `volumes`；`volumes.reference_db` | 编译转换 | 空命名卷也需明确属主、安装命名空间、目录路径、配额、兼容与保留策略 | 不默认接管同名旧卷 |
| `postgres.image` | 可复用 | 保留 PostgreSQL 16.13 的 manifest digest | 归档另记录 archive SHA-256、image/config digest 与 `linux/amd64`，三类摘要不混用 |
| `backend.image`；`frontend.image` | 编译转换 | 由 P1.2 构建产出的 `BuildRun`/不可变制品身份替换 `p0.2-r1` 开发标签 | 可变标签不能代替不可变摘要 |
| `backend.build`；`frontend.build` | 编译转换 | 仅在 P1.2 构建环节消费 | 目标运行规格和 Remote Agent 拒绝 `build`、源码上传现场构建及自动 `pull` |
| `backend.build.context`；`frontend.build.context` | 编译转换 | 绑定 `backend`/`frontend` 目录，校验真实路径及完整上下文摘要 | 不包含仓库外文件或 `docs/acceptance/` 验收资产 |
| `backend.build.args`；`frontend.build.args` | 编译转换 | 显式参数纳入 `build_input`/变体记录 | 不从 shell 或 `.env` 继承，未知参数拒绝 |
| `backend.build.args.PYTHON_BASE_IMAGE`；`frontend.build.args.NODE_IMAGE/NGINX_IMAGE` | 编译转换 | 锁定三个已有 digest 与对应工具链 | 不回退到无 digest 标签；改动参数须生成新构建变体并重验 |
| `postgres.environment`；`backend.environment` | 编译转换 | 通过配置 Schema、参数槽和 secret 版本引用绑定 | 开发默认值不自动作为目标环境默认值 |
| `postgres.environment.POSTGRES_DB` | 编译转换 | 绑定逻辑库名、目标实例/schema 及健康检查库名 | 不开放单字段随意改名，改动需重新生成运行规格 |
| `postgres.environment.POSTGRES_USER` | 编译转换 | 区分应用运行、数据库迁移与管理三类角色权限 | 不将示例初始化用户直接用作最小权限运行凭据 |
| `postgres.environment.POSTGRES_HOST_AUTH_METHOD` | 拒绝 | `trust` 仅限合成数据本地开发 | 目标库必须配置正式认证与最小角色，删除字段不代表认证已配好 |
| `backend.environment.DATABASE_URL` | 编译转换 | 按配置 Schema 和版本化 secret 引用解析；迁移凭据单独绑定 | 模型、计划和诊断信息不存连接串或密钥，应用身份不代行迁移 |
| `postgres.volumes` | 编译转换 | 保留 `/var/lib/postgresql/data` 挂载点，编译为长语法命名卷 | 拒绝未知卷、外部卷、bind mount 及无配额路径 |
| `postgres.healthcheck`；`backend.healthcheck` | 可复用 | 保留容器内健康检查语义 | 不代替部署或业务验收；`pg_isready` 不证明迁移 head，`/ready` 另核对数据库与修订 |
| 上述两服务的 `healthcheck.test` | 可复用 | 保留既定 CMD-SHELL/CMD 测试命令 | 仅限指定镜像内及超时预算内执行，不开放任意宿主机 shell |
| 上述两服务的 `healthcheck.interval/timeout/retries` | 可复用 | 保留 2 秒间隔、原超时与 20 次重试 | P1 另设定服务观察窗口，首次 healthy 不等于持续健康 |
| 三服务的 `mem_limit` | 编译转换 | 保留各服务内存硬限，与完整资源组申请和预扣保持一致 | 单容器限制不能代替父级资源组硬限 |
| 三服务的 `cpus` | 编译转换 | 转换为精确毫核与 quota/period 硬限 | 子容器上限之和不得超过父组配额，不用 shares 替代 quota |
| `backend.dns_opt` | 编译转换 | 保留 `timeout:1`、`attempts:1` 声明 | 需在目标网络重测 DNS 故障超时，删字段不能沿用旧耗时数据 |
| `backend.depends_on`；`backend.depends_on.postgres`；其 `condition` | 编译转换 | 将 `service_healthy` 编译为显式前置条件和步骤顺序 | 数据库健康与迁移完成分别核对，Compose 不代行迁移 |
| `frontend.depends_on`；`frontend.depends_on.backend`；其 `condition` | 编译转换 | `service_started` 仅表示启动顺序 | 不等同于业务就绪或部署成功，计划另含应用健康验证 |
| `backend.read_only` | 编译转换 | 保留根文件系统只读 | 目标无法满足时直接拒绝，不得为适配旧解析器而删除 |
| `backend.tmpfs` | 编译转换 | 保留 `/tmp` 可写层，明确配置 size 上限并计入组内存 | 无 size 简写不能直接用于目标，也不改回可写根盘 |
| `frontend.ports` | 编译转换 | 仅允许 loopback 映射容器 80 端口，宿主机端口纳入配置与冲突账本 | 开发端口 58080 不自动沿用，禁止监听 `0.0.0.0` |

原 `compose.yaml` **不包含** `networks`、服务级 `networks`、`x-cloudhelm` 等扩展、`restart`、PID 或磁盘配额，这些缺失项按以下规则补齐：

| 缺失或隐含项 | 处理规则 |
| --- | --- |
| 隐式默认网络 | 拒绝把 Docker 默认 bridge 当作隔离网络。P1 为项目生成显式内部网络，保留 `frontend → backend → postgres` 的服务名解析；数据库和 backend 不暴露宿主机端口，平台代理只经获准 loopback 访问 frontend，禁用 host 网络与默认外网出站 |
| 平台扩展与配置 Schema | P1.2 在同一 InputSet 下建立版本化的 `ProjectDescriptor` 与配置 Schema：运行字段归 Compose，Descriptor 只引用构建目标、独立验收、迁移兼容性、配置与策略 |
| 完整资源与宿主绑定 | 补齐所有并发进程、镜像/归档/临时盘/持久卷/日志存储、PID、重执行槽、互斥键与共享宿主池标识；未配置或无依据的维度按零可准入处理 |
| 重启策略与镜像内置行为 | 无 `restart` 时不擅自增加无限重启；`backend` 启动命令来自镜像、`frontend` 的 `HEALTHCHECK` 在 Dockerfile 中定义，同属运行规格一部分，不得遗漏或按环境随意覆盖 |

目标环境的运行约束与本地开发并不等价。网络、认证、`tmpfs` 等任一改动都需生成新运行输入、适用性核验与差异报告；无法满足上述规则时直接拒绝，不由模型猜测配置。

## 3. 不能剥离的资源、隔离与网络约束

| 服务 | 声明内存硬限 | 声明 CPU 硬限 |
| --- | ---: | ---: |
| `postgres` | 256 MiB | 500m |
| `backend` | 512 MiB | 750m |
| `frontend` | 128 MiB | 250m |
| 声明合计 | 896 MiB | 1500m |

合计 896 MiB / 1500m 只是三个容器的上限总和，不等于完整的 `ResourceRequest` 或 s2413 可分配容量。构建器、迁移进程、预览代理、镜像加载及并存中间文件的开销须另行计入，且 `tmpfs` 占用计入内存硬限；在父级资源组、PID 和磁盘硬限未就绪前，即使容器数值在预算内也不能放行。

当前 Hub、开发 Runner 和交付验证共用 s2413，遵循 [资源管理方案](resources-task-control.md) 按单一物理宿主池计量，严禁按角色重复计算同一台机器的容量。所有 `reserved`/`active`/`releasing`/`orphaned` 占用、未确认停止的进程、残留磁盘与未知迁移继续计入占用；只有确认回收或转入保留记录后才释放磁盘配额。正式独立机器的交付验证仍留待 P1.4 完成。

以下安全与隔离约束在编译和配置展开后必须保持不变：`backend` 只读根盘与带上限的 `tmpfs`、数据库持久卷属主与写入配额、三服务及子进程的父级硬限、显式内部网络、loopback 端口、DNS 超时参数、授权 secret 解析及镜像内启动命令。特权模式、设备挂载、Docker socket、任意宿主机 bind mount、host 网络、外部共享卷/网络、`include`/`extends`/`profiles`/`env_file`、隐式环境变量插值及未知字段一律拒绝。

## 4. 从构建制品到运行声明的实现分工

| 阶段入口 | 需交付的结果 | 完成前须验证的要点 |
| --- | --- | --- |
| P1.2-01～02 隔离构建 | 锁定 `SOURCE_COMMIT`、两处构建上下文、依赖锁、基础镜像与构建参数、工具链及独立验收引用；产出两个应用制品和数据库制品集合，记录 `BuildRun`、`linux/amd64` 变体、归档 SHA-256 及 image/config digest | 被测代码不可篡改验收入口；构建过程不访问共享 Git 元数据、控制面库、长期凭据或宿主机 Docker socket；制品摘要真实可核对 |
| P1.2 运行规格与平台扩展 | 定义参数位置/类型/范围、配置 Schema、不变运行约束与完整迁移引用，将源码 `build` 与目标运行彻底分离 | 不从 Dockerfile 默认值、shell 或未审批文件偷补参数；前端采用同源 `/api/notes`，需编译进前端包的参数变更须建新构建变体 |
| P1.3-01～02 两阶段解析与资源 | 先校验源字段和归属，再结合制品编译运行规格；绑定环境后生成规范化 `deployment_spec` 及摘要，落实共享池、组硬限与路径/卷/端口归属 | 逐项拦截不支持字段；配置展开后复查镜像、服务、网络、卷、只读与资源；无法无损映射的配置在导入报告中标出由用户确认，不静默删字段；目标侧禁止 `build`/`pull` |
| P1.4-01 完整部署计划 | 组装 `ReleaseManifest`、`EnvironmentConfigRevision`、`DeploymentPlanBinding`、有序 `PlanStep`、迁移/资源/许可引用及人类审批摘要 | 替代旧版实验 `make_plan()` 字典；跨对象身份、依赖、前后置、起始状态与证据齐全，缺项即拒；由有权人类审批 |
| P1.4-02 目标部署执行 | 目标端校验并加载归档，核对 image ID、平台、专属标签和运行容器身份；每个新步骤在线取许可并查询原操作结果 | 标签被篡改视为漂移，归档摘要不等于 image ID；镜像加载作为有副作用步骤执行，不藏入只读检查；三端身份、时间、迁移与独立机器分别取证 |

## 5. 完整 PlanStep、配置与资源绑定

以下绑定直接复用 [delivery_contracts.py](../../../packages/contracts/p0/delivery_contracts.py)、[permit_contracts.py](../../../packages/contracts/p0/permit_contracts.py)、[resource_contracts.py](../../../packages/contracts/p0/resource_contracts.py) 和 [engineering_contracts.py](../../../packages/contracts/p0/engineering_contracts.py)，不新建平行协议：

1. `ReleaseManifest`：`source_ref`、`build_input_ref`、`build_run_ref`、完整 `services`（含数据库镜像）、`runtime_contract_ref`、`configuration_schema_ref`、`migration_refs`、`verification_refs`、`acceptance_assets_ref`、`descriptor_ref`、`compose_ref`、`parser_revision`、`variant_ref`。
2. `EnvironmentConfigRevision`：`config_revision_id`、`environment_id`、`revision`、`parameter_set_ref`、非空 `resource_binding_refs` 以及仅含版本引用的 `secret_refs`。
3. `DeploymentPlanBinding`：`plan_id`、`plan_digest`、`operation_id`、Release 与环境配置引用、`environment_execution_id`、`expected_environment_revision_id`、`expected_observed_state_digest`、`normalized_spec_ref`、`input_set_ref`、`parser_revision`、`target_installation_id`、`executor_instance`、`generation` 与 `approval_ref`（字段映射见 [核心模型方案 §4](core-boundaries.md#4-release配置与完整计划)）。
4. `PlanStep`：`step_id`、`kind`/`type_revision`、`input_ref`/`input_digest`、`preconditions_digest`/`postconditions_digest`、`max_runtime_seconds`、`stop_mode`、`result_query_ref`、`on_failure`/`compensation_step_id`。编译器还须验证引用存在、步骤依赖无环以及补偿目标有效。
5. `AllocationIdentity`：`reservation_id`、`operation_id`、`resource_group_id`、`resource_group_digest`、`host_resource_pool_id`、`executor_instance_id`、`hub_incarnation`、`resource_generation`、`cpu_period_us`、`conflict_keys`，须来自同一资源分配记录；其中 `executor_instance_id` 和 `resource_generation` 分别对应计划与许可中的 `executor_instance` 和 `generation`。
6. `PermitBinding`：绑定 `operation_id`、`plan_digest`、`step_id`、`input_digest`、执行器/Hub/generation、`environment_execution_id`、`environment_config_revision_id`、当前 `expected_environment_revision_id`、`control_revision`、`authorization_revision`、`predecessor_results_digest` 和 `actual_state_digest`。首步校验起始状态，后续步骤基于前序真实结果推进，原许可不可二次启动。

首条链路采用显式的五步顺序：`artifact_prepare → runtime_input_check → database_migrate → service_update → health_verify`，单步上限与停止方式遵循 [PlanStep 规则 §4](time-preview-access.md#4-planstep-类型与执行上限)。其中 `runtime_input_check` 保持只读，应用更新前明确迁移至 `0002_add_updated_at_index`（执行时不动态解析 `head`）。

数据库实例、认证角色、命名卷与资源必须先具备真实前置条件（不能用 `depends_on` 推断）。如果目标环境尚无数据库或镜像尚未加载，应先在 P1.3/P1.4 定义并执行对应的有副作用准备步骤，不能把启动数据库、建角色或 `docker load` 塞进只读检查里，也不能绕过 [数据库迁移方案](migration-contract.md) 的备份与兼容前提。

迁移是否成功由目标库实际 revision、两侧账本、三组后置检查与进程停止状态共同判定；`pg_isready`、`service_started`、CLI 退出码 0、HTTP 202、容器 healthy 或 DBOS 成功均不能替代。失败默认 `stop_and_reconcile`，不自动补偿、不自动 `downgrade`；结果未知时先按原 Operation 查询核对。

## 6. 核验方法与本轮证据

[reference_applicability.py](../../../scripts/p0/reference_applicability.py) 以只读方式校验历史与当前示例文件字节，对未改动的 `compose.yaml` 调用旧版 `parse_source()`，并清点全部字段输出 JSON（不输出环境变量值、连接串或密钥，也不调用 Compose CLI、数据库、SSH、容器或模型）。

执行命令（WSL Ubuntu-24.04，使用已有 `.venv`，`--no-sync` 避免改动依赖，`-B` 不生成字节码）：

```powershell
wsl.exe -d Ubuntu-24.04 --cd /mnt/e/Project/CloudHelm -- /usr/bin/env PYTHONUTF8=1 /home/cloudhelm/.local/bin/uv run --locked --offline --no-sync python -B -m scripts.p0.reference_applicability --historical-repository "/mnt/d/graduation project"
```

脚本预期旧解析器首先拒绝 `$.services.postgres.mem_limit: unknown or unsupported field`，实际观测到该报错才算核验通过（注意这仅是首个触发拒绝的字段，删掉它后其余不支持字段同样会被拦截）。输出中 `product_deployment_supported=false`、`compiled_runtime_spec_created=false`、`contract_instances_created=false` 如实反映当前尚未实现产品部署编译。

本轮运行记录：`2026-10-14T17:16:42Z～2026-10-14T17:16:45Z`，退出码 0，`result=passed`；环境为 Python 3.12.13、PyYAML 6.0.3、Pydantic 2.14.1、rfc8785 0.1.4、uv 0.11.29、WSL2 内核 `6.18.33.2-microsoft-standard-WSL2`；脚本 SHA-256 为 `b01b5d4eab55b4fcb39b4d7c55686966b65f405cebe25272549fc122328562023`。

核验结果：36 个示例文件与 `source_commit` 完全一致；历史提交 14 文件子树、路由及依赖吻合；旧解析器返回预期 `mem_limit` 拒绝。共清点 **52 个映射字段**（含容器映射及嵌套键），其中可复用 15 个、编译转换 36 个、拒绝 1 个；三服务声明合计 896 MiB / 1500m。实际运行编译、共享宿主配额、网络与数据库认证、归档计划及独立机器交付留待 P1/P2 各阶段落实。
