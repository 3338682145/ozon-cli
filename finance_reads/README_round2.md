# finance_reads 第二轮增量说明

本轮仅改本包，不改 finance/core/readonly_mcp。未执行测试、未联网、未读取凭据。现有 README 与功能保留；本文件为增量契约。

## 独立应计读取

主入口继续导出 `COMMAND_SET` 与 `collect(command, options, row)`，新增 `finance accruals`。
CLI 集成示例（仅说明，不表示已执行）：

```text
python3.12 -m core finance accruals --live seller --store demo --from 2026-12-01 --to 2026-12-02 --tz Europe/Moscow --limit 1000 --max-pages 10
```

主程序仍需注册并允许此 live 命令，网关需批准 `GetFinanceAccrualByDay`；本包不修改其他包的白名单。

- 只调既有 `seller_read(store, "GetFinanceAccrualByDay", {"date":"YYYY-MM-DD"})`，续页额外传字符串 `last_id`。绝不调用 transactions 作为应计来源，也不从应计推造交易。
- 接收根对象 `accruals` 列表、字符串 `last_id`；空字符串表示该日结束，随后从下一日第一页开始。缺失/非字符串游标不视作完成。
- 日期含首尾；来源按莫斯科业务日，默认 Europe/Moscow，其他时区明确阻断而不暗改请求日。窗口记录对应 UTC 半开边界及来源日历。
- `limit` 默认 1000、上限 100000；`max_pages` 默认 10、上限 100，跨所有日期共享。页数上限、行数上限、重复游标、带续页标记的空页均返回缺口，不重试。不会向此接口添加未证明支持的 page/page_size。
- `cursor` 是开始日期上的原始 last_id 字符串，不是页码；非空会标记前页缺失。输出 next_cursor 含 date/last_id，恢复时须用该 date 作为新的 from，并传该 last_id；并非无损替代完整区间读取。
- 必须有明确 accrual_id/date；日期须与当前请求业务日一致。规范化保留 row_id/accrual_id、原符号与精度的 amount、currency、type（accrued_category）、posting、products 中的 sku/quantity。不会输出买家、凭据或任意原始字段。
- 以应计 ID 跨日跨页去重；相同规范化内容只计一次。内容冲突移除该 ID 的已有行并标记 `conflicting_accrual_id`，避免选取任一金额充当可信总计。
- 不把跨 SKU 应计分摊到商品，不产生顶层 sku/offer_id/product_id。产品/批次过滤因归属不能证明而阻断；posting/type 过滤暂不支持并报参数错误；as_of 返回 history_unavailable。货币可由后续财务处理器过滤，采集本身不伪造缺币种。
- 金额缺失/不合法、来源浮点、币种或科目缺失均标缺口。浮点金额不进入精确账本；来源有效十进制字符串保留原符号和精度。没有补零或默认 RUB。

本地合成响应样例（不是平台实测）：

```json
{"accruals":[{"accrual_id":"001","date":"2026-12-01","accrued_category":"commission","total_amount":{"amount":"-10.2300","currency":"RUB"},"posting":{"posting_number":"0007","products":[{"sku":"001","quantity":2},{"sku":"002","quantity":1}]}}],"last_id":""}
```

## cashflow 分项

既有 cash_flows 行处理不改成应计或余额。明确存在的 commission_amount、item_delivery_and_return_amount、orders_amount、returns_amount、services_amount 逐项保留在 `meta.cashflow_sections[].components`，附原期间、币种、页码。缺失分项不补零。仅有分项但没有 amount 时，行 amount 仍为 null，状态保持 partial；不会求和假造总计或生成发生时刻。现有 observed_at 仅为读取观测时间。

## 替代关系和验收边界

- J01 accruals：新增 OPS GetFinanceAccrualByDay 专用适配，不能作为交易、余额、结算或净利工具的完整替代证据。
- J01 transactions：保留现有端点；监工报告旧端点 HTTP404，本包如实返回 seller_http_404，一次调用后停止，不猜路径、不隐式回退。
- J01 cashflow：补已知分项展示，不宣称得到完整现金流总额。
- 新增 test_accruals_round2.py；原 test_seller_finance_round2.py 仅更新命令集合及新命令适用时区。测试覆盖分页跨日、准确请求体、符号精度、身份去重/冲突、共享上限、结构缺失、零请求拦截、404 不回退及分项元数据。
- 监工可从项目根运行 `python3.12 -m unittest finance_reads.test_seller_finance_round2 finance_reads.test_accruals_round2`。本实现者无 shell，未运行或声称通过。
- 真实权限、响应、分页终止语义及 CLI 入口注册由监工验证。未审核其他包、347 文件或两个旧工作树，不宣称整体旧脚本替代完成。所有生产写入仍禁止。
