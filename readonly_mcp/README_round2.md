# 第二轮：专用 Seller 只读白名单补齐

供货后续补充：`SupplyOrderBundle` 的专用契约仅接受一个已核实 bundle_id、
limit 1..100 与可选 last_id；仍必须运行时 describe safety=read，当前 write 则零业务执行。
`SupplyOrderGet` 每批最多50单。详见 [接口证据及当前阻塞](../trade_reads/FBO_SUPPLY.md)。
以下其余内容为第二轮快照记录，供货参数上限与验证以本段补充为准。

## 实际修改

- `__init__.py`：仅扩展 `seller_read` 的独立业务读取注册表和参数验证；原 `OPERATIONS` 四项、`call` 白名单、`collect` 及其返回约定均未改动。
- `test_business_reads.py`：新增纯合成传输测试，不启动 MCP、不访问平台。
- 此文档为补充说明，不覆盖首轮 README。

## 专用入口

Python 调用：`seller_read('demo', operation_id, params)`，返回平台业务响应字典。不注册 CLI 通用透传命令。

| operation_id | 固定 HTTP 方法和路径 | 下游动作/原需求 |
|---|---|---|
| Promos | GET /v1/actions | E03 promo list |
| ActionsCandidates | POST /v2/actions/candidates | E03 promo candidates |
| ActionsProducts | POST /v2/actions/products | E03 promo members |
| WarehouseListV2 | POST /v2/warehouse/list | F01 warehouse list |
| SupplyOrderList | POST /v3/supply-order/list | F03 supply list |
| SupplyOrderGet | POST /v3/supply-order/get | F03 supply show；不保证 items/acceptance 数据 |
| PostingAPI_GetFboPostingList | POST /v2/posting/fbo/list | G01 FBO list/export |
| PostingAPI_GetFboPosting | POST /v2/posting/fbo/get | G01 FBO show |
| PostingAPI_GetFbsPostingUnfulfilledList | POST /v3/posting/fbs/unfulfilled/list | G01 FBS unfulfilled |
| PostingAPI_GetFbsPostingListV3 | POST /v3/posting/fbs/list | G01 FBS list/export |
| PostingAPI_GetFbsPostingV3 | POST /v3/posting/fbs/get | G01 FBS show |
| returnsList | POST /v1/returns/list | G02 return list/reconcile 的读取来源 |
| FinanceAPI_FinanceCashFlowStatementList | POST /v1/finance/cash-flow-statement/list | J01 finance cashflow |
| FinanceAPI_FinanceTransactionListV3 | POST /v3/finance/transaction/list | J01 finance transactions |

每次在业务调用前要求 describe 的 `operation_id/api/method/path/safety` 全部精确匹配；api 固定 seller，safety 固定 read。Promos 仅接受空字典，其余固定 POST。不根据 HTTP 动词猜测安全性。先验证请求及身份，再建立传输；元数据不匹配时不得发送业务调用。沿用无重试的传输路径。

## 请求验证

必填项与顶层字段按所附 14 项索引定义；额外字段拒绝。integer 必须是 Python int（非 bool），ID、页数为正整数，offset 和整数 last_id 可为 0；limit/page_size 本地上限 1000。字符串拒绝控制字符及超长值；posting_number、方向/枚举文本非空。标识数组限 1–1000 个正整数，不把字符串 ID 隐式转换成数值；boolean 必须是 bool。

引用的 filter/with/date schema 要求 object，递归检查有界 JSON 类型、深度及大小，拒绝嵌套确认、执行和凭据字段。请求体本地限制 12000 字节。索引未提供引用 schema 的成员、日期细节与枚举取值，故**不声称完成这些嵌套 schema 的平台级验证**；sort_by/sort_dir 仅验证非空字符串，不编造有效枚举。具体平台限制可能比本地边界更严格。

合成本地示例（不是平台实测）：

```python
seller_read('demo', 'Promos', {})
seller_read('demo', 'ActionsProducts', {'action_id': 1, 'limit': 100})
seller_read('demo', 'WarehouseListV2', {'limit': 100})
seller_read('demo', 'SupplyOrderGet', {'order_ids': [1]})
seller_read('demo', 'PostingAPI_GetFbsPostingListV3',
            {'filter': {}, 'limit': 100, 'offset': 0})
seller_read('demo', 'FinanceAPI_FinanceTransactionListV3',
            {'page': 1, 'page_size': 1000})
```

仅合成测试使用内部传输替身。真实读取仍需既有受信 MCP 二进制、显式同店配置及凭据；本文示例不授权运行。响应保留原结构，分页、脱敏、业务口径与完整度由既有专用下游适配器负责；此层不新增采集器，不产生写入计划，不发业务写请求。

## 验证及缺口

测试覆盖：14 项独立固定元数据、单次请求与原参数保留；五个元数据字段逐项篡改；必填缺失、顶层未知字段、类型错误、嵌套确认零传输；Promos 空参；原 call 白名单不扩大；店铺/凭据失败；异常脱敏与不重试。旧 collect 实现及既有测试保留。

本执行者未运行测试。交由监工从项目根执行：

```text
python3.12 -m unittest readonly_mcp.test_seller_read readonly_mcp.test_business_reads
python3.12 -m unittest discover
```

离线测试：已编写、未运行。实际免费只读：未验证。生产写入：禁止、未执行。347 文件审核、旧仓复扫及完整替代举证不在此包修改范围，未声称完成。引用 schema、枚举、真实套餐/权限与响应形状仍须监工核验；不能据此宣称下游动作已完整替代旧脚本。
