# rev70 · Seller continuation 修复

仅修改 core；无联网、凭据访问、生产写入或跨包修改。

- `live_reads.py`：将 `return reconcile`、`finance accruals`、`finance export` 纳入 `SELLER_REMOTE_PAGINATION`。沿用 cli.execute 既有逻辑：适配器收到原始 cursor，随后仅从 handler 的 options 与 row 两份副本移除已消费 cursor；离线调用不变。
- Finance 上述两命令同 transactions/cashflow 将 envelope 的 next_cursor 补到 read_meta；export 读取 `finance.transactions`，不读取 `finance.export`。适配器已提供 read_meta.next_cursor 时不覆盖。
- `test_seller_pagination.py`：新增真实 orders.handle 的 reconcile 合成端到端回归（cursor=100、include=posting-lines、远端一行仍保留）；新增真实 finance.handle 的 accruals/export 续页回归；扩展全远端分页命令的双参数去 cursor 契约测试，并修正其 export 数据键。

所有新增回归通过 mock 只读适配器 collect 边界运行真实 CLI main 与真实业务 handler，不是平台实测，也不验证实际 HTTP 请求结构。原有 trade 传输 mock 回归保持不变。

待主代理运行：`python3.12 -m unittest core.test_seller_pagination`，随后全量 `python3.12 -m unittest discover`。本实现者未运行测试。

剩余边界：可消费 Finance 字符串令牌的发放、日期/last_id 恢复与真实 orders 商品行采集由对应适配器负责；本轮只负责路由、已消费游标隔离与公开元数据。真实免费只读验证由主代理执行。没有生产写入入口变化。
