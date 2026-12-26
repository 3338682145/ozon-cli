# transactions / export 的 Seller 应计投影兼容

本轮仅调整 finance 域读取结果标注，不采集数据，不修复或回退其他包。

## 来源契约

仅当 `data.finance.transactions` 是对象，且其 `source_basis` 精确等于
`seller_accrual_projection` 时，`finance transactions` 和 `finance export` 返回：

- 顶层和 `source` 中的 `source_basis=seller_accrual_projection`；
- `measure=accrual_flow`；
- `legacy_transaction_equivalent=false`；
- `qualification` 明确说明不是原生交易流水、结算、余额或净利；合计仅为已知应计行合计。

该标记说明提供方的来源口径，不构成平台实测认证；不提升 `platform_verified`。
选项、输入行及来源行中的同名字段不会触发标注，未知来源标签也不会触发。
旧离线 transactions 保持原行为。其他财务动作不因该标签改变口径。

## 合成本地样例

通过既有 `--fixture` 入口传入以下 JSON（仅合成数据）：

```json
{"finance":{"transactions":{"source_basis":"seller_accrual_projection","complete":false,"pages_fetched":1,"next_cursor":{"date":"2026-12-01","last_id":"0001"},"rows":[{"store":"demo","row_id":"0001","accrual_id":"0001","date":"2026-12-01","amount":"-10.2500","currency":"RUB","type":"commission"}]}}}
```

日期沿用既有 `date` 业务日筛选，不虚构 `occurred_at` 或 `transaction_id`。
原行字段、accrual_id、带符号金额字符串、币种保留；既有 envelope 观测时间补充规则不变。
导出行深拷贝自筛选结果。缺页、游标、截断和来源错误仍按原规则返回 partial，
不会因可计算已知金额合计而变为完整。

## 验收与限制

新增 `test_transaction_projection.py`：覆盖两个读取动作、原行与精度、按日筛选、
多币种、缺页截断、选项及行字段注入、未知来源、旧离线兼容、非目标动作和空结果。
主代理可在项目根执行 `python3.12 -m unittest finance.test_transaction_projection`，
并统一执行原有回归。本实现者未运行测试，未联网，未验证真实交易 404 修复。
真实适配器及其交易来源投影由 finance_reads 负责人验证；本改动不声称替代原生流水。
