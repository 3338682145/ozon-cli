# growth — H01–H06 / I01–I05

Python 3.12 标准库、离线本地快照实现。当前目录即 `growth` 包；注册表导出 `COMMANDS`，入口为同步 `handle(command, options, row, data)`。不读旧仓、不联网、不安装、不创建共享索引、数据库或报表，不持有凭证，没有写入传输。所有结果 `requests_sent=0`；`local_snapshot` 绝非平台实测。W 仅生成确定性业务预览，由 core/safety 独立负责后续模拟与授权；传入 apply 不会使本模块发送。R 的 apply 抛 ValueError。

## 文件与运行

- `__init__.py`：包导出。
- `implementation.py`：专用命令、窗口/快照过滤、业务读数及七项写预览。
- `service.py`：公共参数、文件、归属、逐源完整度与防扩大边界。
- `example.json`：广告、漏斗、关键词合成快照。
- `replay_sample.json`：10 日仅 2 日可见、关键词止于 12 日的截止回放。
- `test_growth.py`、`test_replay.py`：标准 unittest，临时目录，不调用真实服务。

从项目根由集成方执行（本次未执行）：

```text
python3.12 -m unittest discover
python3.12 -m core ads list --store demo --fixture growth/example.json
python3.12 -m core ads bid --store demo --campaign-id c01 --sku 001 --bid 4.00 --unit RUB/click --fixture growth/example.json
python3.12 -m core analytics keywords --store demo --shop-id shop-demo --sku 001 --from 2026-12-20 --to 2026-12-20 --tz UTC --snapshot growth/example.json
python3.12 -m core ops history --store demo --from 2026-12-12 --to 2026-12-21 --tz UTC --as-of 2026-12-21T10:00:00Z --fixture growth/replay_sample.json
python3.12 -m core ops daily --store demo --sku 001 --from 2026-12-12 --to 2026-12-21 --tz UTC --as-of 2026-12-21T10:00:00Z --include history,keywords --snapshot growth/replay_sample.json
```

卸载/代码回退：仅移除本包文件。没有业务变更需恢复；若日后经安全层执行，恢复旧预算、出价或状态必须新预览、新授权。

## 参数与范围

全部命令每行必填 `--store`。所有标识以字符串处理，保留 `001`；重复标识不合并，多个值由 core 拆行为独立调用（未拆行则 ValueError）。提供任何 sku/offer-id/product-id 时，必须在 `data.products` 中同店唯一解析，多个标识必须一致；analytics 还要求商品 shop_id 匹配。输出保留原数值、币种、单位、分母、展示值；不隐式舍入。支持 Decimal 检查，金额输入推荐字符串。

公共参数：

| 参数 | 类型/默认/含义 |
|---|---|
| store | 必填单个字符串，跨店须拆行 |
| sku / offer-id / product-id | 可选商品标识；H05 必须 sku；I02 必须 sku |
| from / to | 同时提供 YYYY-MM-DD，含首尾业务日；统计、analytics、ops 汇总必填 |
| tz | IANA 字符串，默认 UTC；输出 start_inclusive / end_exclusive，支持 DST |
| as-of | RFC3339 带时区；ops history 必填；任一 R 可历史过滤；W 历史预览阻断 |
| snapshot | 普通 UTF-8 JSON 文件路径，最大 20MB，直接符号链接拒绝；完全代替 fixture，不合并 |
| limit | 每页条数正整数，默认 100 |
| max-pages | 本地页数上限正整数，默认 1 |
| cursor | 非负十进制本地偏移字符串，默认 0；非平台游标 |
| include | 仅 ops daily/weekly/batch/compare，逗号或重复字符串列表；默认 ops_metrics |

文件不存在、非对象、坏 JSON、无效日期/时区、非有限金额、重复单值参数、必填缺失等抛 ValueError。core 负责通用 fixture/input/out/format/plan/state-dir、逐行去重及 CSV/JSONL。所有缺源/缺权限作为结构化 partial/blocked 返回，不当作 0 或实测失败。

### 专用命令（每个动词独立注册）

| ID / 模式 | 命令 | 必填与额外参数 | 本地来源/结果 |
|---|---|---|---|
| H01 R | ads list | 可选 campaign-id/state/strategy | campaigns；状态列表 |
| H01 R | ads inspect | campaign-id | campaigns；计划详情 |
| H01 R | ads products | campaign-id | campaign_members；成员及原库存 |
| H01 R | ads limits | campaign-id | ads_limits；单位、最低出价、粒度 |
| H02 R | ads stats | from/to、level=campaign/sku/phrase；可选 campaign-id/report-id | ads_stats，原指标分列 |
| H02 R | ads expense | 同上 | ads_expense，按日原币种费用 |
| H02 R | ads attribution | 同上 | ads_attribution；缺归因、零单、缺日报分开 |
| H03 R | ads compare | campaign-id、from/to、baseline-from/to；可选 control/rules | 当前/基期 ads_stats、stock、prices |
| H03 R | ads increment | 同上 | 无对照明确 partial；增量为 null，绝不把归因当增量 |
| H03 R | ads health | 同上 | 同窗口证据与人工 rules；无自动停投 |
| H04 W | ads create | title/strategy/budget/period/currency | 查同名，只创建 inactive 且 members=[] |
| H05 W | ads add | campaign-id/sku/bid/unit | 商品归属、全成员清单、单款粒度、单款下限 |
| H05 W | ads remove | campaign-id/sku | 仅移除指定已存在成员 |
| H05 W | ads bid | campaign-id/sku/bid/unit | 单位精确匹配、检查 min_bid，不扩大到整组 |
| H06 W | ads budget | campaign-id/budget/period/currency | 周期、币种与当前计划一致，完整成员影响 |
| H06 W | ads activate | campaign-id | inactive/paused，所有成员有正可售库存 |
| H06 W | ads deactivate | campaign-id | 明确整计划；带单款标识阻断；已停用 skipped |
| I01 R | analytics funnel | shop-id/from/to/confirm-report-access | report_access 先核 account_verified、allowed，然后 funnel；不加总跨款人数 |
| I02 R | analytics search | shop-id/sku/from/to | search，同款区间；可选 after-from/to 对照 |
| I02 R | analytics keywords | 同上 | keywords，还校验 total_words、pages；原词对齐、单边 null |
| I03 R | market product | source/target-sku | market_product |
| I03 R | market search | source/query | market_search |
| I03 R | market rank | source/target-sku | market_rank |
| I03 R | market reviews | source/target-sku | market_reviews |
| I03 R | market questions | source/target-sku | market_questions |
| I04 R | ops ledger | 可选 entity/keyword/batch/as-of | ledger，既有索引快照 |
| I04 R | ops actions | 同上 | actions，动作事实与回执，不推断效果 |
| I04 R | ops playbook | 同上 | playbook，既有流程说明 |
| I04 R | ops history | as-of，可选 entity/keyword/batch | history，逐条双时间过滤 |
| I05 R | ops daily | from/to | 默认 ops_metrics，按来源返回已知量与覆盖 |
| I05 R | ops weekly | from/to | 不自动扩展日期或按缺日外推 |
| I05 R | ops batch | from/to/batch | 明确批次过滤，新老/未知分组、独立整卡值 |
| I05 R | ops compare | from/to/baseline-from/to | 当前/基期逐源原始值；无自建利润/因果公式 |

I02 的 `--collect` 是布尔请求意图：本实现无采集适配器，即使显式提供仍发送 0 次，返回 collection.reason。未提供时只读快照。I01 的确认也是布尔，字符串 "true" 不当作确认。I03 可选 region/query/target-sku 会过滤记录；source 必须精确匹配记录来源，原始统计位改标 rank_type=unknown，placement 未知不猜自然位。没有抓取或下载。

H03 `--control` 是对照 campaign_id；`--rules` 是至多 1MB 本地 JSON 对象路径，仅返回人工规则不执行。基期使用同一 tz。价格、库存、缺日单独呈现；当前实现不计算控制组校正增量、不声称因果效果。H04 的 strategy、period 是快照支持的业务原值；尚无真实平台枚举适配，不能据此证明平台接受。预算和出价须有限正数，currency 三位大写，单位逐字符比对，不转换精度。创建需要 capabilities[store].create_inactive_only=true 和 revision；未知能力即阻断，不自动加品或启用。

W 须完整 campaigns envelope、revision；已有计划须完整 campaign_members 且 member_count 与唯一 SKU 清单严格一致。H05 control_granularity 非 sku 则 blocked，附全部潜在成员，不改全组。H06 三项均拒绝单款意图升级整计划。预览返回 before/after/impact/request；request 为一个业务动作，不是通用 API 透传，无任何外部发送路径。revision 与所有依赖快照供 safety 绑定，但过期阈值、权限重核、确认消费、平台能力和单发保证必须由集成层完成。夹具声明 complete 不等于真实权限/新鲜度证明。

## 快照文件契约

`data` 为 fixture 整个字典。`--snapshot` 同结构。本模块不写文件，除单元测试临时目录外无副作用。

```json
{
  "products": [{"store":"demo","shop_id":"shop-demo","sku":"001","offer_id":"demo-a","product_id":"00010"}],
  "growth": {
    "campaigns": {
      "complete":true,
      "observed_at":"2026-12-21T09:00:00Z",
      "provenance":"authorized local export reference",
      "pages":1,
      "total":1,
      "next_cursor":null,
      "records":[{"store":"demo","campaign_id":"c01","revision":"v1","state":"inactive","member_count":0,"control_granularity":"sku"}]
    }
  }
}
```

所有来源使用此 envelope：`records` 对象列表、`complete` 显式 true、`observed_at` 带时区；缺一个即标不完整。`error`、`truncated_reason`、`next_cursor` 使来源 partial，保留已知记录；`pages/total/provenance` 原样显示，不伪称平台分页。列表本地分页与来源原分页独立。来源缺失用 source_unavailable，历史用 history_unavailable。也支持顶层 `data.history` 数组，但由于无全量覆盖声明始终不完整。

记录字段约定：

- 每条必须 `store`，有店铺门户数据还含 `shop_id`。campaign_id/sku/offer_id/product_id/report_id/batch/entity/group/state/strategy/region/query/target_sku 与请求同名筛选。
- 逐日数据 `date`；事件 `occurred_at`；聚合窗口 `window_start/window_end` 为带时区的左闭右开时间，必须在请求窗口内。无窗口记录在带日期过滤时不采信。关键词专用查询要求窗口完全相同，不拿子窗替代；选择快照时按商品和窗口使用独立 envelope，total_words 是该快照原总数。
- 历史每条可提供 `observed_at` 覆盖 envelope 时刻。仅接受截至时刻已观测、窗口已结束/事件已发生且 valid_from 未超截止的值。统计日按业务时区次日零点结束，不使用当天未完整统计。缺时间证据不借当前值填充。envelope observed_at 是导出观察时刻，记录 observed_at 是原值进入历史时刻，两者不混淆。
- campaign_members 含 sku、sellable_stock；ads_limits 含 sku、unit、min_bid。任何未知库存不补零。
- H02 记录含 level/date/currency/orders/modelOrders/sales/expense 等原值；计划订单与单款订单不相加。零单必须有明确 "0"，空 records 不等于零成交。
- funnel 用 scope=shop 或 sku；保留 visitors、buyers 等原值和 denominator；shop 总计独立保留。
- search/keywords 保留 word、display_value、market_buyers、sku_buyers、denominator；keywords envelope 另需 total_words 和 pages。相同比较侧同原词重复则 ValueError，不擅自汇总。
- market_* 记录 source、region、observed_at、placement、rank_type 与原 rank/评论/问题脱敏字段；缺地区标 partial。请勿提供买家原文或凭证。
- ledger/actions/playbook/history 是脱敏事实快照，不扫描或重建 Ozondata。
- ops_metrics 含 cohort=new/existing（其他进入 unknown），scope=card 的总计独立列 card_totals；不把卡总计与 SKU 相加。

ops 组合 include 允许 `ops_metrics,history,keywords,ads_stats,stock,prices,actions`，只读选择的来源，一源失败保留其余。逐源返回 complete/missing_reasons/window/observed_at/records；日数据返回覆盖，history 回放返回 visible_days/expected_days。示例 replay 的历史覆盖 2/10，词窗止于 12 日，后补历史和 23 日词窗被排除，即使未来词窗提前被观察也不能纳入。

## 来源替代与验收账

需求文档中的原仓路径仅作映射依据，本轮未读取、复扫或复用其内容，不能声称全量替代：

| ID | 需求参考族 | 本次替代方式 | 主要剩余缺口 |
|---|---|---|---|
| H01 | ads-ops / limits_readonly / ads-health | 本地 campaigns/members/limits 快照 | 真实权限、枚举及页边界 |
| H02 | ads-snapshot / ads-daily / ads-review-pack | 原日报与分层归因快照 | 实际报表 ID、过期下载、平台日报覆盖；创建走 A04 |
| H03 | ads-compare / ads-increment / price-bid-roi | 对照窗口、价格库存证据包 | 不计算因果增量，真实口径尚未对照 |
| H04 | ads-auto | 仅未激活新建预览 | 平台是否支持分拆、策略枚举和预算精度 |
| H05 | ads-auto / ads-campaign | 单 SKU 成员/出价预览，共享计划阻断 | 真实粒度与单位能力需权威导出 |
| H06 | ads-ops / stop_and_expense | 计划级预算/启停独立预览 | 激活前实时状态与库存重核 |
| I01 | seller-funnel | 门户授权快照与漏斗独立总计 | 没有授权门户适配器，套餐与账号仅本地证据 |
| I02 | seller-search / sku-keywords / ozonkw | 同店同款同窗原词快照与对照 | 不实现采集；多窗 total_words 需拆快照 |
| I03 | seo_monitor / search-exposure / competitor-playbook | 分来源本地抽样 | 真实地区与广告识别、内容脱敏依赖输入 |
| I04 | ops-query / Ozondata / action-feedback | 既有历史/索引本地导出 | 未接既有工具、无仓库复扫、无共享索引更新 |
| I05 | batch-monitor / daily-brief / review-pack | 已知量和覆盖、新老分组证据 | 不生成外推值、跨源统一指标需 Ops 确认 |

每个注册动词均有离线测试分支和缺 store 反例；H05 另测共享组拒绝，H06 测缺库存、完整成员和单款扩大，I04 测 2/10 回放，I02 测单边 null 与 collect 零请求。`test_growth.py` 还覆盖缺字段、坏单位/数值、空来源、分页截断、文件格式、标识冲突与只读 apply。仅提供了测试代码，**未运行测试**，预计值不是实际证据。

逐动词验收账统一状态：离线=未验证（测试已写），真实只读=未验证/缺授权适配器，生产写入=W 未验证/R 不适用，传输=本模块无传输调用（尚未运行计数测试），回执/回读=仅夹具字段，退出码=由 core 集成后验证。无脱敏平台回执可交付。CLI 帮助、CSV/JSONL、混合批次、去重、退出码与 safety 并发/崩溃/模拟 429 等由监工执行集成回归；本包未验证这些能力。无安装、生产、付费、外发或旧仓变更。
