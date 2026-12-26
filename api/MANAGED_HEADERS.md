# rev70 · Seller 受管身份 header 修复

## 行为

`build_request` 解引用 Swagger parameter 后，仅对 Seller 的 `in: header`、名称为 `Client-Id` 或 `Api-Key`（HTTP header 名大小写不敏感）跳过调用方必填校验。这两个身份 header 由受管传输层注入；构造结果不新增 header 字段，也不读取凭据。

`params`、`path-params`、`query-params` 中的凭据字段递归拒绝；本轮补充 `client_id` 禁用键，覆盖 `Client-Id`、`client_id`、`CLIENT ID` 等现有归一化形式。异常不回显字段值。

其他未知必填 header 继续阻断。query/path/body 必填校验不豁免。Performance 不获得 Seller 身份 header 豁免。MCP 四个精确 operation/path 配对及生产写入禁令不变。

## 调用形态

以下仅是参数示例，未在本轮执行（显式 MCP 调用可能联网，只由主代理在获准环境实测）：

```text
python3.12 -m core api call --source mcp --api seller --store demo --method ProductAPI_GetProductInfoList --params '{"sku":["001"]}'
```

不要在参数中加入 Client-Id、Api-Key 或其值。店铺和传输凭据仍由既有受管适配器验证。

## 合成回归

新增 `test_managed_headers.py`，全部使用临时 Swagger 和 mock `readonly_mcp`：

- OpenAPI 3 `#/components/parameters/Client-Id`、`Api-Key` 引用形态，四个核准方法各调用 mock 一次；只含 SKU 的基础查询不再被 header 必填检查阻断。
- 路径级继承、操作级 inline parameter、header 大小写。
- 未知必填 header、身份名称误置 query/path、缺 body 必填字段均零适配调用。
- 三个参数对象及嵌套列表中的身份字段拒绝，错误不含合成凭据值。
- Performance、未核准方法和 W 分类不因 header 豁免获得权限。

由主代理从项目根执行：

```text
python3.12 -m unittest api.test_managed_headers api.test_api api.test_api_regressions
python3.12 -m unittest discover
```

本实现者没有运行测试、联网、读取凭据或进行平台操作。真实 Swagger/传输端到端结果、全量回归和真实只读验收仍待主代理确认。离线无传输仍返回 `transport_unavailable`；此修复不证明平台权限、店铺归属或凭据有效。
