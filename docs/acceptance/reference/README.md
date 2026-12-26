# 示例便签项目的外部检查清单

[check-catalog-r1.json](check-catalog-r1.json) 对应清单修订 `reference-http-checks-r1`，直接依据外部 HTTP 验证脚本和 manifest 整理，不读取待测项目实现。清单列出全部 50 个检查 ID（含 `title` 长度 1 和 120 的展开项），覆盖 `baseline`、`seed`、`verify-persisted`、`not-ready` 四个阶段的检查集合；它本身不改变断言或用例选择规则，也不代表单次运行会执行全部检查。

清单记录了资产修订、需求与方法修订、冻结时间及检查数量。加载器以只读、禁止跟随符号链接的方式从指定目录读取清单和公开资产文件并计算 bundle 摘要，运行时不会通过解析或执行脚本来动态发现检查 ID。待测工作区不能提供或替换这份清单，公开 HTTP 请求也不能指定资产路径。

## 资产修订与文件位置

资产修订 `reference-public-assets-r2` 对应四份公开验收资产：已迁至 [示例需求规格](../../../examples/standalone-project/requirements.md) 的便签需求文档，以及 `r1/` 目录下的 [README.md](r1/README.md)、[manifest.json](r1/manifest.json) 和 [verify_http.py](r1/verify_http.py)。历史文件 `validation-r1.md` 与 `input-set-r1.json` 已随仓库文档整理移除，如需追溯可查阅 Git 历史。

HTTP 验证方法为 `reference-http-r1.1`。新增或修改脚本、检查项、方法或清单时，须独立递增修订号并在新输入下重新取证；修改断言规则还须发布新的方法修订。脚本用法见 [r1 说明](r1/README.md)，当前进度见 [项目进度](../../../PROJECT_PROGRESS.md)。
