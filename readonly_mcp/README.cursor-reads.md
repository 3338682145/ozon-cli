# 第二轮：Seller 游标列表与失败分类

本补充不替代既有 README；仅变更当前包。依据是任务提供的 `seller_postings_current.json` 结构说明，并非本实现者的平台实测。

## 新增严格准入

仅 `seller_read` 新增：

| operation_id | HTTP | 路径 |
| --- | --- | --- |
| PostingFbsList | POST | /v4/posting/fbs/list |
| PostingFboList | POST | /v3/posting/fbo/list |

两者必须传 `cursor`（首屏空串）、`limit`（整数 1..1000）、`filter`。filter 必含 `since`、`to`，为 UTC Z 时间，since < to；可选 `status` 为非空字符串数组。禁止其他字段，包括 offset、with、确认与执行字段。仍需店铺匹配、凭据和实时 describe 五字段完全匹配。单次只读调用，不自动分页或重试。

合成本地调用样例（只能在替换私有测试传输后执行；正常调用会访问真实依赖）：

```python
params = {
    'cursor': '', 'limit': 100,
    'filter': {'since': '2026-12-01T00:00:00Z',
               'to': '2026-12-02T00:00:00Z',
               'status': ['awaiting_packaging']},
}
# seller_read('demo', 'PostingFbsList', params)
```

返回严格检查根 `postings` 数组、`has_next` 布尔、`cursor` 字符串。仅保留订单业务标识、状态、时间、取消原因编号和商品业务字段。买家、联系方式、地址、analytics_data 及未知嵌套字段不透传。保留游标供调用方下一页使用；本包不宣称已取全量。

旧 PostingAPI_* 注册项和参数仍保留，不改写为新版本，不改变旧响应形状。通用 `call` 的四项 OPERATIONS 白名单不扩展。旧入口的历史失败不因本补丁被标记为成功。

## 固定失败分类

`AdapterError.args[0]` 不包含平台原文：

- `method_metadata_not_approved`：实时元数据不匹配。
- `invalid_seller_params`：本地参数验证失败。
- `seller_schema_rejected`：结构化 error_type 为 OzonClientValidationError 或 error，存在非空 error（且没有明确 HTTP 错误码），或新订单响应形状错误。
- `seller_http_400` 等：结构化 status_code/http_status/http_status_code/status 为 400..599 三位状态码；包括结构化 response/error 内的状态码。明确 schema 类型优先，其次 HTTP 状态，再次通用 error。
- 无结构化分类依据仍保留既有依赖/传输/不完整响应分类；不从自由文本推断状态，不泄露服务器文本。

MCP isError 的 structuredContent 或单段 JSON text 同样按上述固定分类处理。没有增加重试。

## 验收与剩余缺口

新增 `test_cursor_reads.py`：两项精确请求、首屏/续页、隐私字段丢弃、严格参数零调用、元数据拦截、两财务方法失败分类、MCP error envelope、响应形状反例。既有 `test_business_reads.py` 保留，用于旧 14 项兼容回归。

本实现者未运行测试、未启动 MCP、未联网、未访问凭据或生产业务。监工需从项目根执行 `python3.12 -m unittest discover`，再按授权验证真实免费只读。财务两方法此前实测失败，本补丁仅改善诊断，不修复平台权限或 schema，不宣称可替代旧脚本。347 文件审核及其他业务包不在当前实现范围。
