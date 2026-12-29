# FBO 送仓单只读查询（Refs #1，部分覆盖）

**当前部署仍阻塞真实商品明细。** 2026-12-29 对 ozon-mcp 0.6.0 仅执行
`ozon_describe_method`：`SupplyOrderBundle` 返回 `safety=write`，原因是
`POST without read indicators (default-to-write)`。官方契约说明它是读取商品组成，
但这不是绕过安全分类的授权。本变更不修改 MCP safety、部署、经营白名单或凭据；
遇到 write、缺失/未知 safety、describe 失败时，**零 Bundle 业务执行**，不传写确认，
不直连 API。真实双包单和试点 SKU 尚未核验，不能声称已查出线上送仓数量。

## 接口证据与边界

来源：ozon-mcp 0.6.0 随包 `seller_swagger.json`，OpenAPI info.version=2.1，
SHA-256 `aacd83bc8b941ec06313f747c457eae380f926c4b5be09ed6ddf9388df07c64e`。
官方文档入口：<https://docs.ozon.ru/api/seller/>。
这里仅记录 schema/元数据，不包含经营响应、店铺身份或凭据。

| Operation | 契约与用途 |
|---|---|
| SupplyOrderList | POST `/v3/supply-order/list`；`filter.states`、limit 1..100、sort_by 必填；返回 order_ids/last_id |
| SupplyOrderGet | POST `/v3/supply-order/get`；每批最多50个 order_ids；返回 orders[].supplies[]，含子 supply_id/bundle_id/state，不含商品行 |
| SupplyOrderBundle | POST `/v1/supply-order/bundle`；官方说明 `получить товарный состав`（获取商品组成）；bundle_ids、limit 必填；返回 items/total_count/has_next/last_id |
| SupplyOrderActProductGet | POST `/v1/supply-order/act/product/get`；supply_id 指子供货；读取验收单商品，不可替代待送仓单商品组成 |
| AnalyticsAPI_AnalyticsStocks | POST `/v1/analytics/stocks`；transit_stock_count 是 SKU/仓或集群库存分析指标，不是订单行，不与单据数量相加 |

Bundle 官方 limit 最大100；knowledge 中出现的1000不适用。items.quantity 是商品件数，
quant 是包装件数，**不相乘、不互相补值**。响应行无 bundle_id，所以专用入口仅接受
每次一个 bundle_id，并先从父订单的全部 supplies 验证归属；不开放通用透传、query、
item_tags_calculation 或确认参数。每页均沿用 seller_read 的身份和精确元数据闸门。

## CLI

以下 `demo` 为合成店铺占位，实际需既有受信运行环境与显式同店身份；示例不是执行授权。
`fbo list/show` 仍是消费者销售订单，送仓使用 `supply`。

```sh
# 单个父订单：保留旧 --supply-id 含义，它不是子 supplies[].supply_id
bin/ozon supply show --store demo --supply-id 12 --live seller
bin/ozon supply items --store demo --supply-id 12 --live seller --max-pages 20
# 指定经父单核实的包；输出 items_scope=bundle，不冒充整个订单件数
bin/ozon supply items --store demo --supply-id 12 --bundle-id synthetic-b2 --live seller
# 按真实 IN_TRANSIT 状态发现单据，并遍历其所有包
bin/ozon supply list --store demo --live seller --status IN_TRANSIT --with-items --max-pages 20
# JSON 对象是内联参数，不读文件；可用官方 timeslot_from_range 限制预约范围
bin/ozon supply list --store demo --live seller \
  --filter '{"states":["IN_TRANSIT"],"timeslot_from_range":{"from":"2026-12-01T00:00:00Z","to":"2026-12-31T00:00:00Z","timeslot_filter_type":"BY_UTC_TIME"}}' \
  --sort-by ORDER_STATE_UPDATED_AT --sort-dir ASC --max-pages 20
```

- list 默认查询全部11种已知状态（含终态），排序 ORDER_CREATION / DESC；
  `--status` 限定父订单状态，不能和 filter.states 冲突。`--all` 不绕过分页上限。
- sort_by：ORDER_CREATION、ORDER_STATE_UPDATED_AT、TIMESLOT_FROM_UTC、TIMESLOT_FROM_LOCAL；
  sort_dir：ASC/DESC。旧示例的 CREATED_AT 不是这个接口的合法枚举。
- list 默认只读摘要，`--with-items` 才查商品；空且完整的成功列表与请求失败严格区分。
  缺失详情的订单保留占位行，details_complete=false，而不是从结果中消失。
- `--limit` 1..100（默认100），`--max-pages` 1..100（默认1）；上限分别作用于
  订单发现及**每个包**。Get 分批50个。所有包都遍历，不只首包。
  `--cursor` 仅用于 list 的不透明订单游标；续页永远不能代表全量。
- List 到 Get 之间状态变化或未知状态保留为缺口（partial），不会本地过滤成空结果；
  `matches_status_filter=false/null` 明示不满足/无法判定。不存在历史快照一致性保证。
- `--from/--to/--as-of` 历史通用参数仍拒绝；上述 timeslot 范围仅为平台预约时间过滤，
  不代表按历史时点重建状态。嵌套 filter 的额外约束仍由平台验证。
- acceptance 保留原来的“摘要可读但验收分节未接入”的 partial 行为，不拿 Bundle 商品
  假扮 expected/received/difference。离线 fixture 命令和本地分页语义不变。

## 输出口径与完整性

CLI 保持现有 envelope，商品在 `items[].records[]` 的订单对象内：

- `order_id` 为父订单；同级 `supply_id` 保留旧参数语义；`child_supplies` 保留实际子 ID/状态。
  每个 `bundle_reads` 另含子 supply_id/bundle_id，便于对账与定位缺口。
- `in_transit=true` 仅表示对应父单/包的明确 IN_TRANSIT；READY_TO_SUPPLY、填单、接收、
  验收等不是正在运输，未知为 null。父单状态不能替代子供货状态。
- 计划时段放 `planned_timeslot`；`confirmed_eta=null`。不使用已 deprecated 的
  storage_warehouse.arrival_date 推断确认 ETA，不导出地址/联系人。
- `quantity_total` 仅在查询 scope 的全部包、全部页、全部行已核实时给出；否则 null。
  `known_quantity_subtotal` 仅为已知有效行的小计；无有效行且未证完整时也是 null，绝不补0。
  显式 total_count=0、has_next=false 的完整空包才允许总数0。
- 每行保留 sku/offer_id/quantity 和 `sources` 包级件数。SKU 按字符串精确匹配，
  不通过商品位置或其他标识猜测。跨页同一 SKU 完全相同则重放去重，数量/offer 冲突隔离。
  跨包只有父单给出唯一独立 supply_id/bundle_id，且同 SKU 的 offer_id 一致时可相加；
  重复子供货/包归属无法证明则不请求或不聚合，不把共享包算两次。
- 每包 `complete`/`missing_reasons`；整单 `items_complete`。缺页、缺字段、未知 safety、
  权限拒绝、游标循环/空页、总量变化、不完整总量都不能升格为完整。
  摘要可用时 partial；无可用数据 blocked；错误文本不回显。

这是**平台单据件数**，不是实收、可售库存或采购在途量，不修改任何库存。

## 验证与未覆盖范围

离线：`python3.12 -B -m unittest trade_reads.test_supply trade_reads.test_trade_reads readonly_mcp.test_business_reads trade.test_trade core.test_live_reads core.test_seller_pagination`。
合成用例覆盖多包/跨页/重放/混合 SKU/同款跨包、空包、错店、缺字段/缺数量、部分失败、
状态差异、过滤参数经真实 CLI 传递、Get 50单分批和 fail-closed 安全边界。
元数据实测未执行业务读取或写入；真实商品数量仍待安全分类经拥有者独立审核后验证。

Refs #1 的剩余范围：本 PR **不提供** Ozondata `fbo-supply.v1` 自动导出、导入去重/历史回查，
不完成真实双包单和三款 SKU 对账，不更改 MCP 的 Bundle safety，也不自动关闭整个 issue。
普通 CLI JSON envelope 不是该导出格式，不可直接宣称已完成 Ozondata ingest 闭环。
