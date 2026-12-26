# R1：catalog 历史边界

首次错误决策：core 仅过滤公共 `history`，随后把未过滤的当前商品快照交给不支持历史回放的 catalog；原拦截仅覆盖 show/resolve，遗漏 list、rating 和其它命令。

修复：`cli.execute` 按注册表 `module == catalog` 统一拒绝 `as_of`，检查全局参数及所有合并行（含行覆盖）。整批 blocked，不调用业务 handler 或生成预览。保留 show/resolve 原有非历史来源保护；不变更 live 白名单与适配器协议。没有 catalog 模块标记的注入历史适配器继续使用既有路径。

新增 `test_catalog_history_boundary.py`：真实 main 入口的未来快照泄漏案例、当前 list/rating 正例、全部真实 catalog 注册命令的全局/行级/覆盖/混合批次、ozondata 拒绝、注入历史适配器正例及 help 文案。

未执行复现或测试：本角色无 shell/测试执行工具。请监工在项目根运行 `python3.12 -m unittest core.test_catalog_history_boundary core.test_red4 core.test_source_contract_regressions core.test_live_reads`，再运行全量回归。所有新增来源均为合成数据，不代表平台实测。
