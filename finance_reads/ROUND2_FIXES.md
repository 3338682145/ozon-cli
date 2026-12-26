# 第二轮 Seller 财务只读修复

仅涉及 finance_reads/seller_finance.py 与 test_seller_finance_round2.py；不修改其他包，不增加传输实现。

## 请求契约

- transactions 的 filter.date 与 cashflow 的 date 均发送 UTC `YYYY-MM-DDTHH:MM:SSZ` 整秒时间。业务窗口含首尾日期，发送末日 23:59:59，而不是微秒末尾。默认 UTC；transactions 保留指定业务时区到 UTC 的转换。cashflow 仍仅支持 UTC 业务日。
- 示例：from=2026-12-01、to=2026-12-02、tz=UTC 对应 from=2026-12-01T00:00:00Z、to=2026-12-02T23:59:59Z。元数据继续记录半开业务窗口。
- transactions 的 filter.transaction_type 缺省为 all，显式非空值保持原样。
- posting 与任意显式日期边界互斥；posting 单独筛选时不发送 filter.date。posting 保留前导零。无 posting 仍要求完整日期窗口。
- cashflow 不支持 posting/type；不支持的组合 raise ValueError，零请求。
- AdapterError 仅精确透传 method_metadata_not_approved、invalid_seller_params、seller_schema_rejected 和 seller_http_ 加三个 ASCII 数字。其他文本统一 seller_read_failed，不回显远端错误详情。未知异常仍使用原有固定码 seller_read_unexpected_failure。无重试。

## 合成回归与验收边界

既有测试更新两种方法的精确请求时间断言；增加默认及显式交易类型、莫斯科业务窗转换、posting 单独筛选、互斥组合零请求、两种方法的错误码白名单/泄漏反例和分页后安全错误保留已知行测试。测试通过 Mock 替换 readonly_mcp，不联网。

本轮没有运行测试（实现者无 shell）；由监工从项目根运行 `python3.12 -m unittest finance_reads.test_seller_finance_round2`，再运行完整发现回归。真实 Seller 请求、元数据审批及平台返回结构均未验证，不能据此宣称替代旧脚本或平台验收通过。cashflow 原有缺金额/币种时部分结果处理保持不变，不推算 accruals/balance。生产写入禁令不变。
