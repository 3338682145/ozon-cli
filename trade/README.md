# trade · E01–E06 / F01–F05

送仓单的 Seller 实时来源另见 [FBO 只读查询](../trade_reads/FBO_SUPPLY.md)：
`--live seller` 支持列表状态/排序/过滤和多包分页；当前 Bundle safety=write，
实际商品读取仍阻塞。下文数据契约与本地切片说明仅适用于离线快照。

Python 3.12 标准库；本目录就是 `trade` 包。导出 `COMMANDS` 与同步 `handle(command, options, row, data)`。无网络、凭据、安装、共享状态写入或发送器。只读本地快照，不将夹具称为平台实测。W 只返回单个确定性业务请求，交给 core/safety；不处理确认、不执行模拟、更不真实执行。R/P 明确拒绝 apply。不注册 J04 `price simulate`，该动作由 finance 负责。

## 来源与替代边界

当前可用入口是 core 的 `--fixture` JSON 文件（例如 `trade/example.json`），不是线上采集器。原需求路径未访问，不能宣称逐文件完成替代，也没有验证任何 API endpoint。替代关系仅按需求动作：

|动作|本地替代来源|剩余缺口|
|---|---|---|
|E01 show/history/quarantine|prices/history|前台和绿标须独立提供，不后台补值；隔离只查询|
|E02 set|seller prices、显式限制|实时限制、真实提交与生效回读未接入|
|E03 list/candidates/members/pending|promotions/promo_candidates/promo_members/promo_pending|平台分页、报名期限实时核验|
|E04 join/update/leave|候选、活动及成员快照|真实受理、成员回读|
|E05 disable-auto/remove-pending/leave-except|独立 promo_auto/promo_pending/promo_members|三动作独立请求；完整性由本地证据声明，不是平台证明|
|E06 list/simulate/approve|discounts、rules 文件|实时复查、真实批准未接入；无自动轮询批准或拒绝|
|F01 warehouse list / stock show/history|warehouses/stocks/history|缺仓不补零；不跨源相加|
|F02 stock set|单仓 stocks、warehouses|必须同店、唯一、启用 FBS 仓；真实数量回读缺口|
|F03 supply list/show/items/acceptance|supplies|保留原始明细、标签引用、实收差异；不下载标签，不计入可售|
|F04 coverage|同仓 sales/stocks/inbound|库存耗用的显式本地预测，不采购、不调拨；不新建数据库|
|F05 supply preview / warehouse preview|本地 items/draft、warehouses、supply_capabilities|仅 P，不创建、预约或建仓；无真实可用动作探测|

## 数据契约

顶层字典，各数据源是对象列表。所有对象有 `store`，商品相关行至少带 sku/offer_id/product_id 之一，多个标识必须同时匹配 products。标识必须是字符串，保留前导零；重复参数通常由 core 拆行，模块拒绝单行重复店铺/商品标识。所有快照建议含带时区 `observed_at`，W 依赖必须有该字段。金额是十进制**字符串**，拒绝 float、NaN、负数和多余小数位；RUB/CNY/USD/EUR 2 位、JPY 0 位，不做舍入。数量为非负整数，bool 不可用。执行窗口与新鲜度必须由安全层再次检查；本地快照不能证明线上仍有效。

- `products`: store/sku/offer_id/product_id/title，商品唯一映射。
- `prices`: 商品标识、source（后台写入基线必须为 seller）、currency、price/old_price/min_price/promo_price/front_price/green_price、quarantine/quarantine_reason。写预览要求 `constraints_verified:true` 和当前 price/min_price；可有 promo_floor/promo_ceiling。零 old_price 表示不设置原价；min_price 不能高于 price。
- `history`: 商品标识、`kind:price|stock`、observed_at，可含 business_date、effective_at、window_end 和原业务字段。history 必传 `--as-of`，排除截止后观测、未来生效与窗口；无可见记录 history_unavailable。不以当前值重建历史。业务日过滤依赖 business_date，未提供不猜日期；日期时区边界由 core 负责。
- `promotions`: store/action_id/observed_at、registration_open/constraints_verified、currency/min_price/max_price/available_quantity，可保留报名期限、开始结束窗口等原字段。资格/开放/约束布尔值必须显式 true。
- `promo_candidates`: 商品标识/action_id/eligible/observed_at。
- `promo_members`: 商品标识/action_id/price/quantity/observed_at。
- `promo_pending`: 商品标识/action_id/auto_add_date/observed_at；不是当前成员。
- `promo_auto`: 商品标识/enabled（布尔）/observed_at，仅表示该商品自动加入设置。没有全店设置默认值。
- `discounts`: 商品标识/request_id/state/currency/requested_price/min_price/expires_at/observed_at。approve 每行仅一个请求，已处理跳过、过期阻断；明确价格在下限与请求价之间。安全执行时必须再次只读复查有效期与状态。simulate 的 rules 文件为 `{ "currency":"RUB", "min_price":"70.00" }`，仅给规则价格筛选，不代表未来有效资格。
- `warehouses`: store/warehouse_id/scheme/active/observed_at。
- `stocks`: 商品标识/warehouse_id/scheme/quantity/sellable/reserved/in_transit/unsellable/observed_at。quantity 是平台原始目标数量字段；set 不声称 sellable 同步改变。
- `supplies`: store/supply_id/bundle_id/status/observed_at，items 列表，acceptance 列表（expected/received/difference），label_refs。原字段原样返回，缺 section 标 partial。
- `sales`: 商品标识/warehouse_id/scheme/window_days/effective_days/units/source/complete/observed_at。coverage 强制同一仓、履约、窗口唯一来源，effective_days > 0 且 <= window。
- `inbound`: 商品标识/warehouse_id/scheme/batch_id/eta_days/quantity/observed_at。include 要求完整清单；到货前逐批扣预计销量，输出衔接缺口；不加进实际可售。Decimal 除法使用标准 28 位有效精度，输出字符串；零销量 coverage_days=null，不除零。
- `supply_capabilities`: store/warehouse_id/actions（book/create）/slots/observed_at，仅离线能力证据。
- `completeness`: `{ "demo": { "stocks":true, "promo_members":true } }`，按店按源显式声明。缺声明列表 partial；E05 目标源或 E04 成员源不完整直接 blocked。禁止因当前页空或数量少推断完整。

## 命令选项与最小样例

公共参数由 core 提供：store/fixture/input/out/format/limit/max-pages/cursor/from/to/tz/as-of 等。handle 的 row 已合并 options，行优先。分页是**本地切片**，cursor 为非负十进制偏移，limit 默认100、max-pages 默认1，最小均1；total_basis=local_snapshot_only，完整性声明不等于线上总数证明。

商品命令都支持 `--sku` / `--offer-id` / `--product-id` 至少一种；其他标识必须指向同一对象。W 单行单店；批处理由 core 去重、拆行、阻断冲突并交 safety。

|命令|额外参数（无说明则可选）|
|---|---|
|price show/history/quarantine|source、currency；history 必填 as-of|
|price set|currency 必填；price/old-price/min-price 至少一个，未给不改|
|promo list/candidates/members/pending|action-id、auto-add-date，可选商品标识|
|promo join/update|action-id 必填；price/quantity 至少一个；量为件数|
|promo leave|action-id 必填，不更改自动加入设置|
|promo disable-auto|keep-action-ids 必填，仅关闭指定商品自动加入，不退成员、不移排队|
|promo remove-pending|action-id、auto-add-date（YYYY-MM-DD）、keep-action-ids 必填，仅移匹配日期排队项|
|promo leave-except|keep-action-ids 必填，仅退当前非保护成员，不改自动/排队|
|discount list|request-ids 可重复或逗号分隔|
|discount simulate|request-ids、rules（JSON路径）必填，只计算|
|discount approve|request-ids（每行仅1个）、price、currency 必填|
|warehouse list|无额外参数|
|stock show/history|warehouse-id、scheme；history 必填 as-of|
|stock set|scheme 必须 fbs；warehouse-id、quantity 必填；0有效，缺参报错|
|stock coverage|window（天）、inbound=include/exclude、warehouse-id、scheme 必填；lead-days 默认0；scenario 为展示标签|
|supply list|supply-id/bundle-id/status/all；本地始终显式分页，all 不绕过上限|
|supply show/items/acceptance|至少 supply-id/bundle-id 之一；status 可选|
|supply preview|action=book/create、warehouse-id、items JSON路径必填；book 需可用 slot|
|warehouse preview|draft JSON路径必填|

E05 保护名单必须 Ops 明示，支持重复或逗号分隔。显式无保护写 `--keep-action-ids none`（保留字，不能与其他 ID 混用）；不从旧白名单推导。不完整影响清单不签发预览。remove-pending 即使同活动已有当前成员也不退成员。

F05 items 文件是非空 `[{"sku":"001","quantity":2}]`，不接受重复 sku、跨店、零件数。draft 是 `{ "name":"离线仓", "scheme":"fbs", "address":"合成地址" }`，缺字段返回 partial。P request 有 executable=false，仅本地业务描述，不是发送器请求。

从项目根（由监工执行，本文未执行）：

```text
python3.12 -m core price show --store demo --sku 001 --fixture trade/example.json
python3.12 -m core stock set --store demo --sku 001 --scheme fbs --warehouse-id w1 --quantity 0 --fixture trade/example.json
python3.12 -m core promo remove-pending --store demo --sku 001 --action-id a2 --auto-add-date 2026-12-28 --keep-action-ids a1 --fixture trade/example.json
python3.12 -m unittest discover
```

## 验收、安装与撤销

无依赖安装，将本目录保留为项目根 `trade/`。`test_trade.py` 使用临时目录生成文件，逐动词包含只读/预览及关键反例：E05 隔离/保护/缺完整性、FBS 跨店/FBO/缺数/零/负数、金额精度、未来历史、单请求批准、P 强行 apply、无来源/截断等。测试**已编写、未执行**；真实 CLI 集成、CSV/JSONL、行冲突、core 退出码、safety 单发/并发/崩溃/恢复均待监工统一验收。各动作离线实际结果、实际只读、生产写入均未验证，发送器不存在，未发生网络请求。不宣称静态原仓复扫、真实 API 回执或正式替代完成。

风险：快照完整性与布尔约束由输入提供，不能视为授权或实时事实；未实现在线适配器、完整 API 映射、超时轮询、平台规范化、生效核验。W 请求为业务意图而非硬编码未经证实的 HTTP 路径。core/safety 必须重新验证预览依赖、绑定整个 before/after/impact/request 与身份版本、只允许显式模拟，禁止直接生产发送。代码撤销删除本包或移除注册；未执行任何业务操作，无业务恢复。将来恢复旧价/库存/活动同样必须作为新写动作重新授权。
