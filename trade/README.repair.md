# trade 第二轮修复说明

本文件补充既有 README.md；仅使用原有合成夹具，不访问来源仓库或平台。

## E03 活动列表边界

- `promo list --store demo --sku 001 [--action-id a1]` 读取 `fixture.promotions` 店铺活动目录，只按 `store` 和可选 `action_id` 筛选。商品标识及 `auto_add_date` 不用于筛掉店铺级活动。返回 `scope=store`、`eligibility_verified=false` 和中文资格提示；目录存在不代表此 SKU 可参加。
- `promo candidates / members / pending` 仍读取各自商品级数据集，保留商品标识、店铺、活动和自动加入日期筛选，不扩大范围。
- 本地样例继续使用 `test_trade.py::fixture()`：demo 店铺有 a1/a2 两个仅店铺维度活动；SKU 001 为 a1 候选、a2 成员及排队商品。新增测试混入 other 店铺同活动、同商品记录，验证隔离。

## E02/F02 统一影响标识

`price set` 原已在 `impact[0]` 平铺解析后商品的 `store/sku/offer_id/product_id`。`stock set` 现在采用同样结构并平铺 `warehouse_id`。字段值来自唯一匹配的 `products` 快照；缺失别名不臆造。安全层可依据该结构识别不同输入别名指向同款，库存仍可按仓区分。

两个动作的 `request` 均保持原样，仍是单个确定性离线业务请求；未向请求加入额外身份字段或声称该结构可直接发送到平台。商品仍位于 `request.payload.product`。新增测试验证 SKU、offer_id、product_id 三种输入生成相同请求，并断言请求字段集合不变。预览不发送、不修改快照。

## 验证与缺口

保留原 `test_every_read_verb` 等全部断言，新增活动层级、跨店、商品筛选和别名回归。受本轮无 shell 限制，未运行测试；由监工在项目根执行 `python3.12 -m unittest discover`。本模块测试未证明安全层已消费平铺 impact，相关冲突拦截仍需集成验证。平台请求适配、生产发送及回读均未验证，不以夹具替代平台实测。
