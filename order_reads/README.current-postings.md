# G01 第二轮：现行订单列表契约

本补充仅涉及 `order_reads/seller_orders_v2.py` 的 `order list` 与 `order export`，不覆盖其他包或生产写入权限。来源为本轮提供的 MCP `seller_postings_current.json` 契约描述；未读取外部文件、未实测平台。旧列表方法此前的 `seller_read_failed` 不能作为已成功替代证据。

## 替代映射

| scheme | 旧列表方法 | 当前方法 | 网关对应路径 |
| --- | --- | --- | --- |
| fbs | PostingAPI_GetFbsPostingListV3 | PostingFbsList | POST /v4/posting/fbs/list |
| fbo | PostingAPI_GetFboPostingList | PostingFboList | POST /v3/posting/fbo/list |

仅通过既有 `readonly_mcp.seller_read(store, operation, params)` 边界发起只读请求。本包不持有凭据、不实现传输。网关需同步放行上述两项只读方法。异常只记录脱敏缺口，不重发、不切换旧方法。

## 参数与分页

- 显式 `live=seller`、单店 `store`、`scheme=fbo|fbs`。
- `from/to` 为含首尾业务日，必须给 `tz`；仅支持 `date_field=created_at`（默认）。结束边界为次日零点，不更改既有业务日语义。
- UTC 请求边界使用 `Z`。`status` 为一个非空字符串，传给平台时转换成单元素数组；不传则省略。
- `limit` 为 1–1000，默认 100；`max_pages` 为 1–100，默认 1。
- list/export 的 `cursor` 为不含控制字符、最长 4096 字符的原样字符串，首屏默认空串；不再按 offset 递增。字符串 `0` 也是不透明游标，不表示首屏。
- `order show`、`order unfulfilled`、退货及客服动作保留既有方法、参数与权限限制。

合成输入示例（不是平台实测）：

```json
{"cursor":"","filter":{"since":"2026-11-30T21:00:00Z","to":"2026-12-02T21:00:00Z","status":["awaiting_packaging"]},"limit":100}
```

现行响应须为根对象或明确的 `result` 对象包裹，包含 `postings` 数组、布尔 `has_next`、字符串 `cursor`：

```json
{"postings":[],"has_next":false,"cursor":""}
```

不接受旧 FBO 数组列表或根据条数推测 has_next；有后页时使用返回游标。空页仍声称后续、重复记录无进展、空续页游标、重复/循环游标均停止并标记不完整。达到页数上限返回下一游标；成功空末页是有效空结果。

输出继续采用字段白名单：不输出买家、地址、商品名、任意附加字段或异常原文。商品行 ID、时限等缺失仍明确列缺口，不虚构实收或履约事件。

## 回归与未验项

已修改 `test_seller_orders_v2.py` 的旧列表夹具，并补充两渠道 list/export 的根/包裹结构、确切方法及请求体、UTC Z 边界、状态数组、不透明游标、截断、重复游标、空页、异常结构和中途失败不重发测试。所有传输均为合成 Mock。

本轮无 shell，未运行测试。由监工在项目根执行：

```
python3.12 -m unittest order_reads.test_seller_orders_v2
python3.12 -m unittest discover
```

未验证：真实免费只读权限、网关现行方法映射、平台返回值、真实 CLI 导出与全量回归。无真实请求、无生产写入。不能据此宣称旧脚本完整替代或平台验收通过。
