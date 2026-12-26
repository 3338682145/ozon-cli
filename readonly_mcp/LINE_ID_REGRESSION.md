# rev70 原生商品行标识回归

仅调整 `_posting_response` 的商品行正向投影：额外保留有效 `line_id`，不扩大其他商品或客户字段。校验与 `order_reads.seller_orders_v2._id` 对齐：精确 str/int 类型，转字符串后非空白、最多 256 字符且不含 U+0000–U+001F；布尔、复合、浮点、null 和非法字符串被省略。字符串不做数值转换，保留前导零。其他原有投影不变。

`test_cursor_reads.py` 新增：
- 经 seller_read 网关检查 FBS/FBO 原生行标识保留、非法值剔除及隐私字段剔除。
- 使用合成 MCP 传输，经真实 seller_read → order_reads.collect 路径比较同一单唯一 SKU 的列表、详情、原生退件及详情补齐退件：均使用 platform:line_id，不派生 local 键。
- 覆盖 N1、0001、整数标识；核对补齐仅一次详情查询，客户字段不进入归一化输出。

未运行测试（当前仅有 edit/write 工具）；由主代理在项目根执行 `python3.12 -m unittest readonly_mcp.test_cursor_reads` 和全量回归。未联网、未访问凭据、未执行生产操作；合成结果不代表平台实测。仅修改当前包，不修改 order_reads。
