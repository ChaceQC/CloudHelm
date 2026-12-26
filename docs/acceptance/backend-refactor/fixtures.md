# PRE-02 验收样本

在 WSL Ubuntu 的仓库根目录使用已锁定的 Python 环境，指定一个尚不存在的输出目录。[重建脚本](../../../tests/fixtures/samples/__main__.py)（原 `scripts/backend_refactor/fixtures/__main__.py`）从 Git 提交 `830f893f00c9f9feda252f5dc96ce1839b56a355` 取出示例文件，需要本地有这次提交。它不会复制工作区中未提交的配置、依赖目录或构建产物。

```bash
root=$(mktemp -d)/pre02
.venv/bin/python -X utf8 -B -m tests.fixtures.samples "$root"
git -C "$root/static-site" show-ref
git -C "$root/notes" show-ref
git -C "$root/notes" diff candidate signed -- compose.yaml
```

## 两个独立 Git 项目

两个项目都默认检出 `main`，`delivery` 分支从同一次提交开始。验证非默认分支时，指定 `delivery` 为合入目标，检查操作记录中的分支名。合入后应只有 `delivery` 前进。

| 项目与 Git 引用 | 提交前缀 | 验收输入 |
| --- | --- | --- |
| `static-site` 的 `main`、`delivery` | `11f12f3f1732` | [观星手册](../../../examples/static-site/)已包含部署声明，只有 `site`，无数据库、迁移或待填配置。 |
| `notes` 的 `main`、`delivery` | `2d04b9ee5c32` | [便签应用](../../../examples/standalone-project/)沿用[自定义服务名](../../../examples/renamed-notes/)，增加一次性初始化服务 `seed`，尚未声明签章配置。 |
| `notes` 的 `candidate` 标签 | `5ba82d648cfa` | `api` 新增无默认值的 `SIGN_API_URL`、令牌 `API_TOKEN` 和客户证书 `client_cert`。启动时按 `SIGN_CERT_FILE` 读取二进制文件，路径为 `/run/secrets/draft.p12`。 |
| `notes` 的 `signed` 标签 | `f96e9f38d92c` | 挂载目标和路径变量一起改成 `/run/secrets/client.p12`。文件仍仅供 `api` 只读，权限为 `0400`。 |

便签的数据库服务 `store` 就绪后，先用 `api` 镜像执行 `alembic upgrade head`，再运行 `seed`。迁移顺序为 `0001_create_notes` → `0002_add_updated_at_index`。[初始化程序](../../../tests/fixtures/samples/seed.py)（原 `scripts/backend_refactor/fixtures/seed.py`）只在便签表为空时插入欢迎便签。`seed` 成功退出后才能启动 `api`，`web` 等 `api` 健康检查通过后启动。

## 两个环境的输入

`$root/environments/` 在两个 Git 仓库之外。下列 JSON 供 `signed` 版本的 `bind_environment_config` 使用。地址使用保留域名 `.invalid`，凭据只给出版本引用，不含证书正文、令牌或数据库连接串。

| 输入文件 | 用途 |
| --- | --- |
| `blue/ready.json` | 第一环境选用 `blue` 下的四个凭据引用，签章地址为 `https://sign.blue.invalid`。 |
| `green/missing-cert.json` | 第二环境使用独立的 `green` 引用和 `https://sign.green.invalid`，缺少客户证书。 |
| `green/ready.json` | 同一环境补齐证书，配置修订由 `green-1` 变为 `green-2`，其余取值不变。 |

## 2026-12-25 重建结果

在 WSL Ubuntu 24.04 用 `.venv/bin/python -X utf8 -B -` 在两个临时目录调用 `prepare`。两轮的 Git 引用一致，各项目工作区干净，四次提交都通过项目描述与 Compose 校验。Alembic 脚本目录只有上述一条迁移链。

用测试镜像摘要编译 `signed` 的运行规格。两份完整配置都只给 `api` 挂载 `0400` 的证书，缺证书时绑定函数返回 `secret_reference_set_mismatch`。本次只核对本地输入，未构建镜像、连接数据库、执行签章或部署。真实文件挂载、缺配置待办和补齐后继续交付留给[部署配置专题](../../implementation/backend-refactor/08-deployment-config.md#checks)的后续验证。
