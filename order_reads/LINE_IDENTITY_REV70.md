# rev70 · 退件商品行关联（order_reads）

仅修改当前包，沿用 `collect(command, options, row)` 和现有 seller_read 白名单；没有新增传输、凭证访问、重试或业务写入。

## 接口

- `return list/reconcile` 显式 `include=posting-lines`（CLI 建议 `--include posting-lines`）才补查发运单。
- 先应用 posting、return_id、sku、offer_id、product_id 精确筛选，再按 `(schema, posting_number)` 去重补查，同次 collect 最多 20 次。每次固定当前 store；schema 只接受 Fbo/Fbs（兼容小写）。失败缓存，不重试、不切渠道、不回退其他接口。
- status 筛选尚无已核实语义，携带该筛选时不补查。reason、日期筛选仍沿用原有阻断行为。
- `meta.posting_line_queries` 记录补查次数；`meta.line_identity_counts` 记录返回的去重记录中 matched/unresolved 数量。这是身份关联计数，不是核销成功数。`meta.pages` 仍仅为主列表页数。

## 身份规则

原生 product.line_id 优先，标记 `line_identity_source=platform:line_id`、`line_identity_derived=false`。exemplars[].id 从不作行号，也不输出。

order list/show/export/unfulfilled 的商品行使用同一算法：无原生行号时，须有有效 SKU、非空 offer_id、正整数 quantity（最多 1000000），且同发运单中该 SKU 恰好一行，才产生：

```
local:posting-sku:["demo","fbs","P1","001"]
```

这是以 JSON 数组编码 `(店, 渠道, 发运单, SKU)` 的稳定本地关联键，不是平台 ID。标记 `line_identity_source=local:posting+sku`、`line_identity_derived=true`。拆行、重号或证据缺失不生成本地行号。

退件补查还要求返回 posting_number 精确一致；SKU 唯一；双方 offer_id 一致；退件 quantity 与发运数量均有效且退件不大于发运数量；双方均有 product_id 时不得冲突。关联可采用补查所得的原生行号；否则采用上述本地键。退件 quantity 单独保留，绝不替换成发运数量。身份完整后按店/渠道/退件/发运单/SKU/行去重；冲突或重复均标 partial。

## 本地合成样例

退件响应：
```json
{"returns":[{"id":12,"posting_number":"P1","schema":"Fbs","product":{"sku":"001","offer_id":"O1","quantity":1},"exemplars":[{"id":99}],"type":"ClientReturn"}],"has_next":false}
```

对应白名单 PostingAPI_GetFbsPostingV3 响应：
```json
{"result":{"posting_number":"P1","products":[{"sku":"001","offer_id":"O1","quantity":2}]}}
```

补查只投影商品标识和数量，不返回买家、地址、任意原文。type 仅作为平台枚举保留，不据此推断退件分类、签收、退款、实收、重新可售或冲正；这些仍明确缺证，结果保持 partial。

## 验收与集成缺口

新增 `test_round3_line_identity.py`（合成 Mock），原有订单测试仅调整“有效唯一商品行现在可关联”的断言。建议监工在项目根运行 `python3.12 -m unittest order_reads.test_seller_orders_v2 order_reads.test_round2_regressions order_reads.test_round3_line_identity`。实现者未运行测试、未联网、未声称平台验证。

CLI 参数注册和 orders 组合输出属其他包，本轮未修改；请主代理确认 `--include posting-lines` 能送达 collect，并保留新增身份来源与计数。真实网关若清洗 schema、offer_id、quantity 或 products，本包不重建丢失证据，返回 unresolved/partial；需由该适配器负责人核实。原生 line_id 若被上游清洗，无法声称已保留平台行号；本地派生标记明确区别。

限制：最多20个补查为每次 collect 的上限（批量逐行调用的总预算由主代理另行验证）；并非全店完整对账，退件数量不等于实收数量。跨包与生产行为均未验证。
