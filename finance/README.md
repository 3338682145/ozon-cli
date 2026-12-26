# finance：J01–J04、I06（离线适配版本 1）

Python 3.12 标准库；当前目录就是 `finance` 包。不安装依赖，不联网，不读凭据，不建数据库，不调用平台写入口。所有 14 个命令注册为 **R**，任何 `--apply` 都 `raise ValueError`。不使用 fixture 冒充平台实测。当前只有合成快照与宿主注入接口，**不能宣称完整替代外部脚本或生产验收通过**。

## 文件与入口

- `__init__.py`：`COMMANDS`、`handle(command, options, row, data)`、`configure_adapters`。
- `interface.py`：公共校验、商品一致性、利润期间与成本证据、费率有效日。
- `implementation.py`：账单、对账及外部引擎适配；无传输代码。
- `inspection.py`：五类只读组合视图；逐源隔离。
- `test_finance.py`：标准 unittest，临时目录、纯合成数据。
- `examples/`：fixture、basis、statement、costs、fx、rates、scenarios 七份可读 JSON。

由项目根的 core 负责全局参数、JSON/CSV/JSONL、输出、退出码、逐行去重与分店调用。本包接收的是完整 fixture 字典，不自行读 `--fixture`。内部参数名用下划线；注册表用无前缀连字符。字符串标识不转整数；行参数覆盖 options。每行只接收一个店铺，多店列表须由 core 拆行。多个商品标识只有在同店 `data.products` 唯一匹配时才接受。单个标识按来源行同店精确筛选，不据此声称平台权限已核实。

## 命令、参数与最小调用

以下从**项目根**执行，示例仅供监工运行；本次未执行。公共 `--fixture` 可放在 core 接受的位置。

```text
python3.12 -m core finance transactions --store demo --fixture finance/examples/fixture.json
python3.12 -m core finance accruals --store demo --fixture finance/examples/fixture.json
python3.12 -m core finance settlement --store demo --fixture finance/examples/fixture.json
python3.12 -m core finance cashflow --store demo --fixture finance/examples/fixture.json
python3.12 -m core finance balance --store demo --fixture finance/examples/fixture.json
python3.12 -m core finance export --store demo --fixture finance/examples/fixture.json --format csv --out bill.csv
python3.12 -m core finance reconcile --store demo --basis finance/examples/basis.json --statement finance/examples/statement.json
python3.12 -m core finance profit --store demo --sku 001 --level sku --costs finance/examples/costs.json --fx-source finance/examples/fx.json --fixture finance/examples/fixture.json
python3.12 -m core price simulate --store demo --currency RUB --scheme fbs --scenarios finance/examples/scenarios.json --costs finance/examples/costs.json --rates finance/examples/rates.json
python3.12 -m core inspect sku --store demo --sku 001 --include products,history --fixture finance/examples/fixture.json --from 2026-12-12 --to 2026-12-21 --tz Europe/Moscow --as-of 2026-12-21T10:00:00Z
python3.12 -m core inspect ads --store demo --campaign-id c1 --include ads --fixture finance/examples/fixture.json
python3.12 -m core inspect promotion --store demo --action-id a1 --sku 001 --include promotions,prices,profit --fixture finance/examples/fixture.json
python3.12 -m core inspect change --store demo --sku 001 --include changes --as-of 2026-12-21T10:00:00Z --fixture finance/examples/fixture.json
python3.12 -m core inspect batch --store demo --batch b1 --include batches --fixture finance/examples/fixture.json
```

`profit`、`price simulate` 默认因未注入既有引擎而 `partial`，不自行计算。promotion 示例也故意没有 profit 快照，保留已有价格与成员。history 示例明确只覆盖 2/10 天，排除 23 日观测，不补齐其他天。

### 参数类型与约束

| 参数 | 类型、单位、默认及限制 |
|---|---|
| store | 必填字符串，每行一店，无默认 |
| sku / offer-id / product-id | 不透明字符串；保留前导零；可并列但必须唯一关联同对象 |
| posting / type / currency / batch | 可选字符串，按原值精确筛选，不跨币种换算 |
| from / to | 必须同时给 `YYYY-MM-DD`；含首尾业务日；默认不筛日期 |
| tz | IANA 名称，默认 UTC；输出 UTC 左闭右开边界 |
| as-of | 可选带时区 RFC3339；历史回放必须显式提供，不以当前值补历史 |
| limit / max-pages | 正整数，默认 1000 / 100；不自动翻页；预合并快照超过页上限时不伪造切页，返回缺口 |
| cursor | 字符串，必须匹配快照 `cursor`；默认无；不触发外部请求 |
| basis / statement | reconcile 必填本地 JSON 文件路径；两者都只读，不互斥 |
| level | profit 必填 `sku` 或 `store`；sku 级必须商品标识 |
| costs / fx-source | profit 必填 JSON 路径；costs 也是 simulate 必填；inspect 中 costs 仅检查完整度，不重算利润 |
| scheme | simulate 必填 `fbs` 或 `fbo`；profit 可选筛选维度 |
| scenarios / rates | simulate 必填 JSON 路径，无默认模型 |
| ad-spend | 可选精确非负十进制，单位为传入 currency；默认未知，不补零 |
| return-rate | 可选十进制比例 0–1（不是百分数），默认未知 |
| include | inspect 必填，逗号分隔字符串或重复参数列表；重复源只读一次，无默认采集 |
| campaign-id | inspect ads 必填不透明字符串 |
| action-id | inspect promotion 必填不透明字符串 |
| plan | inspect change 可选现有 JSON 路径；与 as-of 至少一个；只验证文件对象，不执行或公开请求体 |
| batch | inspect batch 必填字符串，不推断新老分组 |

所有文件限制 16 MiB、UTF-8 JSON。无远程 URL、动态模块路径、执行代码或上传行为。`--apply` 禁止；其他 core 安全参数不授予此包权限。只读权限仅本地文件访问；没有凭据意味着没有平台查询权限。

## 归一化快照契约

业务金额推荐十进制**字符串**（例如 `"-10.2500"`）；整数也接受，二进制 float 金额拒绝。原行原值保留；合计用 Decimal、分币种输出，不按两位小数擅自量化。JSON 参数文件用 `parse_float=str` 保留 JSON 数字文本精度。引擎输出接受 Decimal 并序列化为字符串，拒绝浮点输出，避免隐式浮点金额舍入。

一个来源为对象：

```json
{
  "rows": [{"row_id":"r1", "store":"demo", "sku":"001", "amount":"-10.25", "currency":"RUB", "occurred_at":"2026-12-01T12:00:00Z", "observed_at":"2026-12-03T01:00:00Z"}],
  "complete": true,
  "observed_at": "2026-12-03T01:00:00Z",
  "period_start": "2026-12-01T00:00:00Z",
  "period_end": "2026-12-03T00:00:00Z",
  "pages_fetched": 1, "total": 1, "total_basis": "source_report",
  "cursor": "page-1", "next_cursor": null,
  "coverage": {"known_days": 2, "requested_days": 10}
}
```

- 也接受行列表，但无法证明分页完整，返回 `partial`。空且 complete=true 的来源是已知空集，不是缺源。
- `complete` 只有显式 true 才视作来源完整。`error`、`next_cursor`、未知完整度、limit 截断都会保留已知行并 `partial`。不会发起分页、刷新、报表创建或重试；源系统限流/过期/空页异常应在 error 与 complete 中传入。
- 每行必须自带 store；不继承成其他店。标识、币种、履约、批次等指定筛选项缺失时不猜归属。
- 时间保留原 `occurred_at`、`date`、`period_start`/`period_end` 与 `observed_at`；观测时刻可继承来源 envelope。
- 日期过滤优先发生时间，其次 date，再其次统计期开始。统计期记录应由上游按所需窗口归一化，本包不拆分或按天外推聚合行。
- 回放排除截止之后才观测到的行、截止之后发生的行、period_end 越过截止的整窗；缺观测时刻或事件时间不准入。缺历史返回 `history_unavailable` 等原因，不退回 products 当前值、不补零。
- `coverage` 原样保留，是上游声明的覆盖，不是本包重新验证的完整页证据；筛后行数见 pagination。新鲜度列出来源与逐行观测时刻，不自动设 stale 阈值，由 Ops 决定。

### J01：账单读取与导出

`data.finance` 下六种业务读取源键如下：

| 命令 | 源键 | 业务口径 |
|---|---|---|
| transactions | transactions | 逐笔交易，保留正负号、transaction_id、科目与日期 |
| accruals | accruals | 应计记录，另可提供 finance.types 给既有引擎 |
| settlement | settlement | 结算净额，不冒充收入或现金流 |
| cashflow | cashflow | 期间现金流，不混入余额 |
| balance | balance | 时点余额原行，明确**不合计**多个时点 |
| export | transactions | 原行可追溯副本 export_rows；格式和落盘交给 core |

`known_row_totals` 仅是当前已取行的分币种合计，**不是平台全量合计**；没有 amount/currency 列缺口。原行可含任意来源字段以保留科目、单位、精度与原分母，不能把扣费行数当成退件数量。

### J02：逐项对账

basis、statement 各为上面的快照对象。每行必须有 row_id、store、posting、sku、component、currency、amount。

- 关联键为 `(store, posting, sku, component, currency)`。component 由上游归一化，例如 shipment、commission、forward_logistics、reverse_logistics、storage、refund、reversal，不能把不同科目混合抵消。
- 同侧完全相同的 row_id 去重；同 row_id 不同内容拒绝。相同键的多条合法流水合计，但保留各原行号。
- difference = statement - basis。没有匹配的一侧为 null，并列出 missing_basis/missing_statement；不当成零。差额、缺页或缺源返回 partial。
- 不根据金额或扣费条数推断退款件数、实收、可售恢复；这些数量须来自订单/退件快照。

### J03：利润引擎适配（无自造公式）

costs 为 `{"allocation_policy":"actual_supersedes_estimate","items":[...]}`，每条 item 必需采购 procurement、物流 logistics、税费 tax 精确金额，currency、source、period_start、period_end、store；SKU 级还需相同商品标识。历史计算需 item.observed_at；按 batch 计算需匹配批次。关键成本未知只能 partial。

accruals envelope 必须提供完整统计期；成本期必须完全相同；若指定业务日区间，需与 envelope 左闭右开边界一致。FX 文件字段 rub_to_cny、source、method(batch/transaction)、observed_at，汇率必须正值，历史不可用未来观测。真正逐笔/批次 FX 分配、实际成本覆盖估值的核销由**已有引擎**完成；本包只检查 allocation_policy 证据，不声称证明了其内部算法。

宿主可使用已授权、已安装的既有本地模块显式注入（此示例不是本次已接通的依赖）：

```python
from finance import configure_adapters
# existing_module 由宿主提供；本包不会 import 任意用户模块。
configure_adapters(analyze=existing_module.analyze,
                   compute_profit=existing_module.compute_profit)
```

调用严格为 `analyze(accruals, types)`，再 `compute_profit(result, costs, rub_to_cny=Decimal(...))`。传入归一化原行、finance.types 与成本文件整体的副本；不自造净利、单位利润或税率公式。宿主负责把归一化结构接到既有工具版本，并确保 callable **纯本地只读**。默认缺适配器 `partial`；缺关键成本/账单完整度不调用引擎。异常仅回显异常类型，不泄露引擎内部内容。

返回 result 为现有引擎原输出，`net_profit_confirmed=false`：本地数据与配置不等于平台实账审计，必须取得引擎成本核销、汇率和期间对齐证据后由外部验收，不将一次适配调用宣传为确定净利。

### J04：价格情景测算（无自造公式）

scenarios 为非空列表，每条唯一 id、正 price、`at: YYYY-MM-DD`，可有正 promotion_price 与 currency。rates 至少 category_id、dimensions（含单位）、scheme、currency、effective_from/to、source；情景日期必须在有效期内，履约和币种须一致。costs 同上。类目尺寸对应的佣金档、单位贡献、盈亏平衡等由既有 pricing 引擎提供：

```python
configure_adapters(pricing=existing_pricing_adapter)
# existing_pricing_adapter(context) -> JSON-compatible existing-engine result
```

context 包含 scenarios/rates/costs/currency/scheme/ad_spend/return_rate/window/store。预测与实账、广告增量严格分开，不从平台归因推新增成交。没有引擎时返回情景原值和缺口，**不填造测算结果**。费率真实性、尺寸定义、币种换算与 commission tiers 的语义核验尚依赖既有引擎，不能凭样例 rates 视为平台实测。

### I06：五种组合视图

`include` 仅允许 products、listing、prices、stocks、orders、returns、ads、promotions、history、keywords、finance、profit、changes、batches。

- products 从 `data.products`（共同约定）；history 从 `data.history`（共同约定）。
- 其余均从 `data.snapshots.<source>` 读取**已归一化快照**，包括 finance/profit。不会调用本包 finance profit，也不会自动拼接 finance 原始账单当作利润。
- 只读选中的源；单源错误/结构无效保留其他源；每源给状态、观测时刻、新鲜度、覆盖、失败原因、已知行。
- inspect sku：product_view 按源展示商品事实，不将前台价缺失替换为后台价。
- inspect ads：advertising_view 按 level=campaign/sku/其他分别展示；即使给 sku 仍保留所选计划总计。orders、modelOrders 等字段原样分列，不相加、不宣称增量。campaign-id 只筛 ads，不错误筛掉库存或商品上下文。
- inspect promotion：成员、商品价格与既有利润输出分列；action-id 只筛 promotions，prices/profit 是商品上下文，**不假设为活动归因利润**。请用 sku 锁定单款。
- inspect change：changes 原行提供 before/after/expected 对象；逐字段比较保留“缺字段”和 null 的区别，不自动接受规范化；回读匹配与经营效果分开。plan 仅本地引用检查，不作为发送请求，不自动从任意计划结构猜 expected。
- inspect batch：按显式 group 分组保留各源商品/整卡记录；缺 group 为 unclassified，不推断新老，不合计整卡与单款、不外推缺日。

`--include` 不授予采集权。不读取他包 handle，不触发报表、写入口、共享索引、服务或外部发送。来源快照必须保留原分母、统计期、发生时间、观测时间、币种、单位与已有错误；本包不发明缺失指标。

## 替代关系与验收记录

依据仅为 TASK 的需求文本，**未访问来源路径或复扫两个原工作树**。

| ID / 动词 | 参考来源族 | 本次替代方式 | 离线测试入口（预期；实际未运行） |
|---|---|---|---|
| J01 transactions/accruals/settlement/cashflow/balance/export | export_bill、settlement_report、settlement_fetch | 本地专用快照读取、分口径与原行导出；无远程采集 | test_all_j01_verbs_and_signs、test_exact_decimals_separate_currencies、test_filters_and_row_precedence |
| J02 reconcile | bill、park-logistics、finance-bot/queries | 明确科目逐项关联与差额，无数量推算 | test_reconcile_components_duplicates_and_differences |
| J03 profit | ozon_finance.analyze/compute_profit、jellyfish_unit_economics | 既有引擎签名适配；缺依赖拒绝确定净利 | test_profit_dependency_and_existing_engine_signature、test_profit_missing_cost_engine_error_and_bad_fx |
| J04 price simulate | commission_tier、pricing_engine、category-commission | 本地 pricing callable 上下文适配；无公式替代 | test_price_simulate_external_engine_only |
| I06 inspect sku | B02 + F/G/I/J 快照 | 逐源 SKU 事实视图 | InspectionTests.test_five_paths |
| I06 inspect ads | H 计划与单款快照 | 分层归因指标视图，不加总 | 同上 |
| I06 inspect promotion | E + J 快照 | 活动、价格、既有利润分列 | 同上 |
| I06 inspect change | C06 与 changes 快照 | before/after/expected 字段差异 | test_readback_diff_not_effect |
| I06 inspect batch | 多源批次快照 | 显式分组与分层记录保留 | test_five_paths |

通用反例测试：缺源、limit/cursor、时区含首尾日期、未来窗口、后补观测、来源失败隔离、非法参数、成本缺失/错期、引擎异常、全部命令 apply 禁止、商品标识冲突。测试不读旧仓、不访问网络。

建议监工从项目根执行（本次无 shell，**没有执行过**）：

```text
python3.12 -m unittest finance.test_finance -v
python3.12 -m unittest discover
python3.12 -m core --help
```

所有动词：离线实际结果/退出码/回执/回读证据均**未验证**；平台实际只读**未验证**；生产写入**不适用**（R），并无发送模块。没有捕获实际 HTTP、没有声称真实发送次数实测为零。core 的全局 CSV 形状、退出码与 CLI 入口仍需集成验收；本包返回 JSON 可序列化业务结果，由 core 决定最终导出。

## 缺口与风险

1. 未接通真实来源/只读 MCP/利润引擎/价格引擎；本地引擎注入是宿主集成入口，不是凭据或执行路径。未经审核的 callable 可能有副作用，不能注入；本包无法沙箱证明任意 Python callable 纯只读。
2. 归一化来源的 complete/coverage、科目映射、退件关联、成本核销、汇率分配、费率/尺寸语义必须由原系统提供证据。本模块不复刻采集服务、历史库、税率或利润公式。
3. 未做旧仓覆盖复扫，不能保证 59 组动作完整替代。本包只覆盖授权 J01–04、I06。
4. 列表不自动翻页或轮询，需上游提供有界完整快照；重复游标、限流、超时、报表过期等在来源 error 中保留，真实适配器传输测试尚缺。
5. `inspect change` 支持归一化三态对象差异，不自动解码任意其他模块 plan；C03→C06→I06 真实端到端需监工提供 normalized changes 适配。
6. 不输出确认凭证或任意 plan 请求体；账单输入应已脱敏，原行导出仍会保留上游未知字段，调用方须先剔除敏感字段。

撤销：移除本包文件和 core 注册引用即可，无安装、共享状态或后台服务；这只是代码回退，不执行任何业务恢复。
