# 示例便签项目的外部检查清单

`check-catalog-r1.json` 对应清单修订 `reference-http-checks-r1`，直接依据外部 HTTP 验证脚本和 manifest 整理，不读取待测项目实现。清单显式列出全部 50 个检查 ID（含 `title` 长度 1 和 120 的展开项），覆盖 `baseline`、`seed`、`verify-persisted`、`not-ready` 四个阶段的检查集合；它本身不改变断言或用例选择规则，也不代表单次运行会执行全部检查。

清单记录了资产修订、需求与方法修订、冻结时间及检查数量。加载器以只读、禁止跟随符号链接的方式从仓库指定目录直接读取清单和公开资产文件，计算 bundle 摘要，运行时不会解析或执行脚本来动态发现检查 ID。待测工作区不能提供或替换这份清单，公开 HTTP 请求也不能指定资产路径。

## 资产修订与历史说明

资产修订 `reference-public-assets-r2` 登记当前的四份公开验收资产（需求文档与 `r1/` 下的三个文件）；旧的 `input-set-r1.json` 仅用于历史来源追溯。在历史提交 `3801ce8` 修改 `r1/README.md` 后，其 SHA-256 由旧 InputSet 中的 `d6f93dc9c2968d4a47d38389de65a8d1a79198cc1f77793986e76bfca5fe38c0` 变为 `5ce65632a8162b5e39ca25d71241b37f5a9bafa3e57e39398147631a10da1ac5`（对应当时登记的四文件 bundle `sha256:243157984c880154a62a79d53b1368f3a252fde281e414cdd39bd16d027e2b74`），因此早期校验旧清单的加载器会拒绝当前文件树；后续通过登记新修订 `reference-public-assets-r2` 解决，未改写历史通过记录。

HTTP 验证方法仍为 `reference-http-r1.1`。加载器将四份公开资产和 `check-catalog-r1.json` 本身的路径与摘要一并纳入 bundle 摘要计算，并使用清单中的冻结时间；因此每次资产或清单修订都会形成新的方法引用与 Task InputSet，不会回写旧任务记录。

新增或修改脚本、检查项、方法或清单时，须独立递增修订号并在新输入下重新取证；修改断言规则还须发布新的方法修订。脚本用法见 [r1 说明](r1/README.md)，当前进度见 [项目进度](../../../PROJECT_PROGRESS.md)。
