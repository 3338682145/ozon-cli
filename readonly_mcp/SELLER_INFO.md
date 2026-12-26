# seller/info 专用只读适配补充

入口：`seller_read(store, 'SellerAPI_SellerInfo', {})`。
仅允许空对象；不注册 CLI 命令，也不扩展 `call()` 原四方法白名单。

沿用店铺绑定、凭据检查及独立 MCP 传输。发送前逐字段核对 describe：
`operation_id=SellerAPI_SellerInfo`、`api=seller`、`method=POST`、
`path=/v1/seller/info`、`safety=read`。缺失、变化、非对象均拒绝业务调用。
通过后仅发送一次 `ozon_call_method`，无重试。

成功信封（`ok=true`）只返回 `{"available": true}` 或
`{"available": false}`。检查 `response`，以及必要时其对象型 `result`：
- name/inn：非空白字符串；
- ratings：非空对象或列表；
- subscription：非空对象或非空白字符串。
任一有效字段即可判为 available；空值、错误类型、未知字段不构成证据。
缺失或非对象 response 返回 false。权限、平台错误及传输失败仍抛出既有
脱敏 AdapterError，不伪装成成功的不可用结果。

不返回企业名称、税号、评级、套餐、账户字段或原始信封；不缓存、不记录。
不采集历史，不执行写入，不增加直接 HTTP 通道。

合成回归：`python3.12 -m unittest readonly_mcp.test_seller_info`（项目根）。
覆盖字段脱敏、嵌套 result、空值/错误类型、请求参数白名单、describe 每字段、
店铺/凭据门禁、原四方法隔离、错误脱敏和发送次数。
本轮未运行测试；真实 MCP describe/响应结构及平台只读调用由主代理另行验证。
