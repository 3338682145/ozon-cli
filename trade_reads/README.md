# trade_reads：Seller 专用只读来源

Python 3.12 标准库。只导出 `COMMAND_SET` 和同步 `collect(command, options, row) -> (data, meta)`；不注册 CLI 命令、不自行执行网络传输，不读取凭据，不写状态、不重试。唯一请求边界是 `from readonly_mcp import seller_read`。本包开发未联网、未调用业务、未运行测试。

## 集成

由 core 在明确单店 `--live seller` 时按 COMMAND_SET 调用，options 与 row 合并且行优先。禁止 fixture/source 混用、历史窗口以及执行/确认参数。多店列表、重复商品标识列表均拒绝；批量须由 core 分行。请求失败只返回固定脱敏原因，绝不回退合成数据。data 使用现有 trade.handle 的 products/prices/stocks/warehouses/promotions/promo_candidates/promo_members/supplies 和 completeness[store][key] 契约。meta 含 source=seller、status、missing_reasons、observed_at、pages、operations、coverage、next_cursor。空且已证明完整的目录可为 ok；无可用数据 blocked；截断、失败后已有页或缺字段为 partial。

core 应保留 meta 并让 blocked/partial 优先于旧域 handle 的结果；旧 handle 本身把 source 标作 local_snapshot，不能据此宣称平台来源或完整覆盖。core 还须避免将已经用于远端分页的 cursor/max_pages 再作为旧 handle 的本地数字分页游标；本包仅返回数据，不改 options。旧域 handle 不消费所有 meta 字段，完整入口集成尚未验证。

## 专用映射与替代边界

| 命令 / 需求 | Seller operation_id | 输出与缺口 |
|---|---|---|
| price show / E01 | ProductAPI_GetProductInfoList + ProductAPI_GetProductInfoPrices | 先严格关联唯一商品；保留十进制字符串、币种、后台价/原价/最低价。前台、绿标、活动价不替代，始终 partial |
| stock show / F01 | ProductAPI_GetProductInfoList + ProductAPI_GetProductInfoStocks | 保留 present/reserved/type；不推断 sellable、quantity、仓或在途，始终 partial。warehouse-id 筛选不得把无仓汇总冒充仓数据 |
| warehouse list / F01 | WarehouseListV2 | ID、名称、状态和明确白名单能力字段；不凭名称推断 active 或 FBS |
| promo list / E03 | Promos（索引 GET /v1/actions） | 店铺活动目录、时间、计数，不宣称 SKU 资格 |
| promo candidates / E03 | ActionsCandidates | 必需 action-id，按 products/last_id/total 分页；不杜撰 eligible=true |
| promo members / E03 | ActionsProducts | 同上，保留 action_price/stock 等平台原名，不偷换为可提交价格/数量 |
| supply list / F03 | SupplyOrderList | 必须显式 filter 对象和 sort_by 字符串，支持 sort_dir；仅 IDs，详情与状态缺失所以 partial |
| supply show / F03 | SupplyOrderGet | 单个 supply-id 映射 order_ids；保留状态、创建日、单号；不返回买家/联系人或未知嵌套字段 |
| supply items / acceptance / F03 | SupplyOrderGet | 只给已确认订单摘要，分节不可证明时 partial；不发明商品、标签或验收差异 |

price/stock 要求至少一种字符串 sku、offer_id、product_id；多个标识必须精确匹配同一响应对象，乱序不影响。标识保留前导零，响应与请求文本不一致不会擅自归一化。price 响应须有嵌套 price 对象。列表商品详情不自行扩成批次请求。

promo candidates/members 必须用 action-id（可转正整数），可筛 product-id；该接口没有 SKU/offer 映射，传入 sku/offer-id 会 blocked。bundle-only 供货查询 blocked；bundle-id 归属无法核实则 partial。供货 list 的 filter/sort 枚举索引未附详细结构，不自造默认状态/枚举；由 seller_read 负责完整方法元数据与结构权限检查，拒绝即 blocked。filter 是内存对象，包不读取参数文件。

所有列表支持 limit（默认100、1..100）、max_pages（默认1、1..100）、cursor（不透明字符串）。请求使用 last_id 或 cursor，检查重复游标、空页仍有下一页、显式 has_next、总量不符。达到上限明确 partial。非空起始 cursor 不能代表全量，completeness=false。每次失败立即停止，无自动重试。商品价格/库存端点仅针对已解析的单个商品；不能证明的仓/字段维度不标完整。

未纳入 COMMAND_SET：price history/quarantine、stock history/coverage、promo pending、discount 及所有 P/W。没有附录白名单和可证明字段的动作不伪装已替代。未访问参考旧仓，未审核347文件，不能声明整族脚本完整替代。

## 用法与合成验收

由 core 完成白名单路由后可使用：

```
python3.12 -m core warehouse list --store demo --live seller --limit 50 --max-pages 2
python3.12 -m core price show --store demo --sku 001 --live seller
python3.12 -m core promo members --store demo --action-id 12 --live seller --max-pages 2
python3.12 -m core supply show --store demo --supply-id 12 --live seller
```

上述是接口示例，不代表真实店铺或已运行入口。supply list 的 filter/sort_by 是否注册为 CLI 选项须由 core/trade 维护者集成，当前包不跨目录修改。可直接在合成 mock 中调用：

```python
from unittest.mock import patch
from trade_reads import collect
with patch('trade_reads.seller_read', return_value={
    'warehouses': [{'warehouse_id': 11, 'name': 'synthetic'}],
    'has_next': False, 'cursor': ''
}):
    data, meta = collect('warehouse list', {'live': 'seller', 'store': 'demo'}, {})
```

测试文件 test_trade_reads.py 覆盖支持的每个动词、空完整列表、无权限、敏感错误脱敏、响应投影、分页截断/重复/失败、标识冲突、缺必参、写入零发送及缺失字段不补值。监工可在项目根执行 `python3.12 -m unittest trade_reads.test_trade_reads` 或统一 discover；本实现者没有执行工具，不声称测试通过。

## 依赖与风险

附送 readonly_mcp 快照尚未列入这六个新 operation_id；须由其负责者扩展专用 seller_read 白名单（包括 Promos 的 GET 元数据检查），不得扩展通用 api call。未扩展时本包返回明确 blocked，不绕过。其余四个商品方法仍从 seller_read 复用。

只记录明确允许的业务字段，不保存 raw、不回显错误细节；列表只读权限仍需真实店铺、套餐、版本、分页与限流验证。source 时间是本次客户端观测 UTC，不是平台生效时间。无生产写入或付费授权，无服务端任务创建。代码撤销仅移除本新包和由集成方增加的路由；没有需要恢复的业务变更。
