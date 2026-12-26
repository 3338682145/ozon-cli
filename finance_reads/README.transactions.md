# rev70：Seller transactions / export 的逐日应计兼容视图

本说明补充现有 finance_reads 文档。开发改动仅限本包；未联网、未执行测试、未访问生产或凭据。合成测试不代表平台实测。

## 真实入口与替代范围

`finance transactions --live seller` 与新增 `finance export --live seller` 均直接复用 `collect_accruals`，按同店 Europe/Moscow 业务日调用 `GetFinanceAccrualByDay`。两者返回相同的 `data.finance.transactions` 规范化快照，供 finance 模块消费；导出文件和格式仍由 core/finance 处理。本包不写文件、不建报表。

不调用已返回 HTTP404 的 `FinanceAPI_FinanceTransactionListV3`，不提供恢复该真实入口的开关。cashflow 保持原来源。已有 v3 历史快照仍可由 finance 离线处理；测试中的旧 operation_id 样例仅生成本地快照，不调用采集入口。

这里是**逐笔应计投影，不是旧交易流水的完整等价替代**。既有 Agent engine/settlement_fetch 同日核对依据不扩大本视图的覆盖承诺。meta、快照 envelope 及每行均标记 `source_basis=seller_accrual_projection`。finance 模块应据此选择应计投影口径，而非原生 transaction_flow。该消费者改动由 finance 包负责人负责，本包不跨包写入。

## 参数与日期

```text
python3.12 -m core finance transactions --live seller --store demo --from 2026-12-01 --to 2026-12-02 --tz Europe/Moscow
python3.12 -m core finance export --live seller --store demo --from 2026-12-01 --to 2026-12-02 --format json --out daily.json
```

- 必须单店、含首尾日期；无日期返回明确缺口，不扩展为全历史查询。
- 未传 tz 时采用来源日历 Europe/Moscow，meta/envelope/window 标记 `timezone_defaulted=true`；显式 Moscow 标记 false。其他有效时区返回 blocked，零请求；非法时区报参数错误，不静默转换。
- limit、max-pages、cursor、逐日分页、去重、冲突排除、partial 状态及日期校验沿用 collect_accruals。cursor 是来源 last_id，不再是 v3 页码；分页上限作用于来源请求总数，不伪造页面。
- 不翻译旧 transaction_type 枚举；posting、type、scheme、campaign-id、action-id、warehouse-id、status、reason、date-field 均报参数错误。商品与 batch 筛选沿用应计来源的归属未证实拦截。as-of 无可用历史时返回 history_unavailable，不以当前数据替代。
- currency 为精确字符串本地筛选，不作汇率转换；在有界来源读取后筛选，保留来源 partial 状态及 `coverage.source_returned`，不承诺已补齐筛选后的 limit 条。include 仅支持已有应计 `types` 选项。
- apply、simulate、fixture、source、plan 等仍受现有只读边界限制。

## 传输与失败

完全保留上一轮 collect_accruals 的显式开关 `OZON_CLI_ACCRUAL_TRANSPORT=direct`。未选择时保持既有默认 MCP。投影层不修改环境变量、不隐式切换、不重试。MCP 返回 seller_schema_rejected 时，meta.next_step 明确提示核对 MCP schema 或在新的调用中显式选择 direct；当前调用立即返回，不另发旧流水请求或直读请求。

## 行契约及本地合成样例

来源样例（合成）：

```json
{"accruals":[{"accrual_id":"0001","date":"2026-12-01","accrued_category":"commission","total_amount":{"amount":"-12.3400","currency":"RUB"},"posting":{"posting_number":"0007","products":[{"sku":"001","quantity":2},{"sku":"002","quantity":1}]}}],"last_id":""}
```

对应 `data.finance.transactions.rows` 中一条：

```json
{"store":"demo","row_id":"0001","accrual_id":"0001","date":"2026-12-01","type":"commission","category":"commission","amount":"-12.3400","currency":"RUB","posting":"0007","products":[{"sku":"001","quantity":2},{"sku":"002","quantity":1}],"source_basis":"seller_accrual_projection","source":"seller_read","source_operation_id":"GetFinanceAccrualByDay","observed_at":"2026-12-03T00:00:00+00:00"}
```

observed_at 为读取时刻，不伪造历史。保留原始正负号、小数位、日期、类别、币种和发运单；一个应计仅一行，不拆 SKU 金额，不新增 transaction_id。限额/无效行/重复及冲突的处理沿用已有应计实现，并保留缺失原因，不将丢失覆盖描述为完整账本。

## 验收与剩余缺口

- 更新 `test_seller_finance_round2.py` 的真实入口断言；保留现金流用例，新增旧 v3 样例纯离线消费回归。
- 更新 `test_accruals_round2.py` 的404回归：transactions/export 仅调用逐日应计，失败不回退。
- 新增 `test_projection_round3.py`：导出/交易同源、标记、单条单行、符号、默认/显式日历、分页去重/partial、精确币种筛选、未知筛选拦截、schema 下一步、直读选择委托。
- 监工可从项目根运行 `python3.12 -m unittest discover`；本实现者没有执行权限，未声称通过或测试数量变化。
- 真实免费只读、CLI JSON/CSV 导出端到端、finance measure 联调及 direct 传输实测由主代理完成。本包无法核实其他并行包的当前实现；无任何生产写入验收。
