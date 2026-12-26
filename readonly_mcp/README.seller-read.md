# readonly_mcp 第二轮补充：Seller 只读通信层

本文件补充原 README，不替换原有说明。仅本包源码和合成测试有变更；未联网、未启动 MCP、未运行测试。

## 公共接口

```python
from readonly_mcp import seller_read, collect, COMMAND_SET

# 仅展示调用形状，本文示例不构成联网或业务调用授权。
response = seller_read('demo', 'DescriptionCategoryAPI_GetAttributes', {
    'description_category_id': 1, 'type_id': 2, 'language': 'EN',
})
data, meta = collect('product resolve', {'live': 'seller'}, {
    'store': 'demo', 'sku': '001',
})
```

`seller_read(store, operation_id, params)` 返回平台原始业务响应 dict；失败抛脱敏 `AdapterError`。这是给专用域适配器复用的受限 Python 通信函数，不注册通用 CLI 执行命令。不得把原始响应直接作为日志或审计输出。

`collect` 现在统一返回 `(data, meta)`。支持集合为 `COMMAND_SET = {'product show', 'product resolve'}`；域数据结构仍为 products、attributes、prices、stocks、sources、observed_at 等。meta 必含 source、status、missing_reasons、UTC observed_at；无可用商品时 blocked，已有商品而附属源缺失时 partial，不使用夹具补齐。现有 `--source mcp` 选择仍保留；新增 `--live seller` 选择不能同时出现 source/fixture，单店、历史窗口及执行标志约束不变。调用方须解包二元组；旧的 dict 返回约定已废止。

## 白名单与原权限边界

原四个商品信息、属性、价格、库存方法直接复用 `call`，其 `OPERATIONS` 和原参数权限完全不扩张。新增白名单仅含需求附录七个方法：

| operation_id | POST 路径 | 必填参数 |
|---|---|---|
| DescriptionCategoryAPI_GetTree | /v1/description-category/tree | 无 |
| DescriptionCategoryAPI_GetAttributes | /v1/description-category/attribute | description_category_id,type_id |
| DescriptionCategoryAPI_GetAttributeValues | /v1/description-category/attribute/values | attribute_id,description_category_id,limit,type_id |
| DescriptionCategoryAPI_SearchAttributeValues | /v1/description-category/attribute/values/search | attribute_id,description_category_id,limit,type_id,value |
| ProductAPI_GetImportProductsInfo | /v1/product/import/info | task_id |
| ProductAPI_GetProductList | /v3/product/list | 无 |
| ProductAPI_GetProductRatingBySku | /v1/product/rating-by-sku | skus |

所有请求先核单店环境绑定和凭据，然后复用 transport.describe 审核 operation_id/api/method/path/safety，必须与固定 Seller POST/read 元数据完全一致才执行一次 call。当前白名单没有 GET；describe 若变为 GET 则拒绝，绝不发送 GET 参数或依据元数据动态扩大权限。

允许键严格列举，未知字段及嵌套确认字段拒绝。整数 ID 必须为正整数且不接受 bool；last_value_id 允许 0；limit 为 1..1000。skus 为 1..100 个正整数或十进制字符串；标识字符串不改写。language 仅接受 DEFAULT/RU/EN/TR/ZH_HANS。product list.filter 仅接受 offer_id/product_id 标识字符串数组与已列举 visibility；last_id 为有界字符串。保守校验不声称覆盖平台全部未来枚举或全部容量。

## 分页、来源及替代边界

通信函数仅取一页原始数据，无自动分页、重试、报表创建、外部缓存或合成回退。专用调用方必须有界循环并检测 has_next、游标重复、空页、页数上限，未证明完整时返回 partial。不能将通信函数单页成功解释成全量完成。

本包 collect 仍只替代商品详情/标识解析的只读请求链，返回 requested_objects_only 覆盖；附属数据达到 100 项时报告 pagination_not_proven。新增函数为类目树/属性/字典搜索、导入任务查询、商品列表及评分提供通信入口，业务转换和各命令验收由对应域适配包承担，不宣称单凭该函数已替代这些旧脚本。未访问旧仓，未审核或复扫 347 文件，未核验平台 Swagger 当前版本、套餐权限、真实 CLI 集成及生产结果。

## 离线回归

监工可从项目根执行：

```text
python3.12 -m unittest readonly_mcp.test_readonly_mcp readonly_mcp.test_seller_read
```

原测试仅适配新二元组及无数据 blocked 约定，保留原用例。新增 mock 覆盖全部新增白名单、原四方法委托、原 call 不扩权、非法参数零传输、元数据漂移仅 describe、GET 拒绝、凭据与店铺失败、故障不重试和脱敏、新 collect 元数据与混源拦截。测试数据为虚构数据，不是平台实测。测试未由本实现者运行。

生产写入仍完全禁止；本包未增写入口，不安装、不提交、不改其他包。代码撤销应仅撤销本轮本包差异，并让依赖方同步恢复旧返回接口；与业务恢复无关，本轮没有业务写入可恢复。
