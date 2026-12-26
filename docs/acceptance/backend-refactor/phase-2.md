# 阶段 2 验证记录

2026-12-26 从 `dev / bb5a5f7` 接着完成 [RUN-01～05](../../implementation/backend-refactor/02-execution.md)。Hub 接口为 `p1-hub-api-r31`，工作流应用为 `0.18.0`。在 WSL Ubuntu 24.04 使用临时 PostgreSQL 和独立执行器记录，桌面端在 Windows 构建。

## 站点部署和同机竞争

用 Docker 部署[观星手册](fixtures.md)，提交为 `11f12f3f17329b4e6d89a0d786ddf3986008a151`。预授权环境完成 4 个步骤，健康检查采样 16 次，首页返回 200。另一环境仍待审批。站点使用 500 毫核、256 MiB 内存、1 GiB 磁盘配额和 64 个进程名额。Hub 显示该安装还剩一半额度。

检查读取了容器实际的 CPU、内存和进程数上限。磁盘用临时目录模拟，镜像从本机加载。测试结束后清理了本轮创建的 1 个容器、1 个网络和 2 个镜像标签。

另用两个 PostgreSQL 事务争用同一台 8 GiB 宿主。线上环境先占 5 GiB，构建和另一安装的部署各申请 2 GiB。先到的事务拿到资源，另一个等它提交后被拒绝。调换申请顺序结果相同。

## 定向检查

当时从仓库根目录运行 `.venv/bin/python -B -m scripts.<下表模块>`（阶段 3 目录整理后已迁入 `tests/` 对应路径）。下表各项通过。

| 当时模块及参数（现行路径） | 核对结果 |
|---|---|
| `backend_refactor.operation_check`（现 [operation_isolation.py](../../../tests/integration/execution/operation_isolation.py)） | 跨项目查询返回 404。重复请求只入队一次，同一操作 ID 换内容被拒。模拟 Git 已写入但响应丢失，恢复时只查询原操作。共享和独立操作的取消规则通过 |
| `p4_resource_access`（现 [resource_access.py](../../../tests/integration/execution/resource_access.py)） | 非项目成员收到 403。首次申请工作盘时空间不足，整组回滚。再次申请成功，后续操作复用工作盘 |
| `backend_refactor.release_request_check after_acceptance`（现 [release_request_order.py](../../../tests/integration/delivery/release_request_order.py)） | 发布验证使用项目授权。模拟 Runner 在预留后执行失败，释放资源后仍只有原开发任务。人工预览通过 Worker 进入就绪状态，复查测试会话、候选、报告、期限和资源，AgentRun 数量不变 |
| `backend_refactor.cleanup_check`（现 [task_cleanup.py](../../../tests/integration/collaboration/task_cleanup.py)） | 两台代理都确认撤销后停止开发预览，工作区仍能写。验收进程停止后等磁盘回收，再确认取消 |
| `p1.check_deployment_analysis`（现 [deployment_analysis.py](../../../tests/integration/delivery/deployment_analysis.py)） | 离线模型跑完分析和调查，均未创建开发任务。撤权、取消、采纳、分支变化、收件箱、原 Run 恢复及迟到账单通过。手动和自动调查共用预算 |
| `backend_refactor.binding_check`（现 [runner_binding.py](../../../tests/integration/execution/runner_binding.py)） | 随机节点名可用。同名异机、缺绑定、匹配多个节点和归档库不符时拒绝构建或读取 |
| `p4_node_artifact_check`（现 [node_artifact_handoff.py](../../../tests/integration/delivery/node_artifact_handoff.py)） | 只读复制、同库复用和 Hub 下载通过。拒绝跨库复用、缺失和损坏的归档 |
| `backend_refactor.capacity_check`（现 [host_capacity.py](../../../tests/integration/execution/host_capacity.py)） | 同机竞争、单安装上限和重复步骤通过。模拟 Runner 断连后按原 ID 核对。进程停止后只保留磁盘，回收后归还，发现未登记容器时暂停分配 |
| `p4_runner_check`（现 [runner_ledger.py](../../../tests/integration/execution/runner_ledger.py)） | 使用临时 SQLite 和模拟执行器检查重复启动、失联、停止、残留容器和账本缺失 |
| `backend_refactor.authorization_check`（现 [deployment_authorization.py](../../../tests/integration/delivery/deployment_authorization.py)） | 无配额时两个环境都出现待办。手填 192 MiB 后，另一个环境使用项目默认的 256 MiB。修改授权和撤销后不再发放新许可 |
| `backend_refactor.site_check`（现 [dual_env_static_site.py](../../../tests/integration/delivery/dual_env_static_site.py)） | 实际容器上限、首页和两个环境的部署状态见上文 |
| `p1.check_database`（现 [init_and_roles.py](../../../tests/integration/database/init_and_roles.py)） | 空库安装 109 张业务表，重复初始化、事务回滚和角色权限检查通过 |
| `p1.check_public_contracts`（现 [public_openapi.py](../../../tests/contracts/public_openapi.py)） | Hub 195 条路径、236 个操作，Remote 18 条路径，Runner 13 条路径，均与 OpenAPI 一致 |

Windows 下以下命令通过。Tauri 路由测试共 8 项。Vite 仍提示交付模块与运维、模型模块之间有两处循环依赖。

```powershell
node apps/desktop/scripts/generate-agent-contract.mjs --check
npm.cmd --prefix apps/desktop run build
cargo test --locked --manifest-path apps/desktop/src-tauri/Cargo.toml security::tests::
```

## 复测和限制

- 清理演练最初缺少验收操作登记，补齐输入后通过。只读会话检查有一次返回 `401 authentication_failed`，保留认证规则，在新隔离库单独重跑通过，未确定原因。
- 用 Python AST 核对了 795 份源码。`collaboration` 之外没有直接写入 `work_items` 的代码。与 `bb5a5f7` 对照，未新增缺失导入。部分旧演练脚本仍引用已删除的参考项目和迁移常量，这批脚本未执行。
- 未调用付费模型，未做真实 SSH 安装、跨机断网、物理盘回收和 Tauri 窗口操作。SSH 专用 cgroup 与挂载盘仍须符合[部署配额](../../development/delivery.md)。
