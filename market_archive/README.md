# market_archive：第三方市场 JSON 离线适配

Python 3.12 标准库，无安装依赖、网络、凭据、业务调用或写入接口。此包不注册独立经营命令；包根导出 `adapt(command, merged) -> dict`，返回标准 `growth` 数据，而不是最终业务结果。所有样例均为合成数据，不是平台实测。

## 消费接口与边界

由 `growth.service.handle` 在 `_load` **之前**，仅在用户显式指定 `archive_kind` 和 `snapshot` 时，从固定白名单选本包并调用 `adapt`。`merged` 是 options/row 合并后的下划线键平铺对象，行优先。调用者之后移除 `snapshot`、`fixture` 和归档新增参数，再做既有域校验并消费返回的 data。不能把原始根数组交给 growth._load，也不能动态导入文件提供的包名。本包没有权限修改 growth；服务层路由、命令帮助选项登记由主代理集成验证。

必填字符串：`archive_kind`、`source`（必须同值 wordstat/seerfar/wts）、`snapshot`（本地 JSON）、`store`（仅调用方路由上下文）。参数仅接受一个值；单元素列表会解包，重复多值须拆行。

| kind | 唯一命令 | 必填选择器 | 匹配方式 |
|---|---|---|---|
| wordstat | market search | query | 原词等于 seed 时保留该种子全部行；否则仅保留原词精确相等的 query 行 |
| seerfar | market search | query | 根 query 精确相等，证据 raw_fields.query 也必须精确相等；不合并证据 |
| wts | market product | target_sku | 原字符串精确相等，保留前导零 |

可选：`archive_store` 必须等于 store；不证明归档本身有店铺归属。`observed_at` 为显式带时区 RFC3339 观测时间；`region` 精确筛 Wordstat 实际 region。Seerfar/WTS 无地区证据时地区筛选返回无记录及缺口，不能回填用户地区。词归档不接受 target_sku，WTS 不接受 query；这些来源不支持 rank/reviews/questions、analytics 或自店 sku/offer_id/product_id 归属。

## 来源、原值和时间政策

* 输入均为根对象数组。Wordstat 保留 seed、mode、region/region_id、collected_date、period、header_total、notice、命中 rows，原分母为 provider header_total（不是店铺买家数）。每条含 archive_index、原始行数及命中行数。
* Seerfar 保留多条 evidence 的数组位置、row_index、queried_at_utc 和白名单 raw_fields：query、searchVolume、competingProducts、count30GrowthRate、absoluteRelevancy、platform。**不读取、不回传 source_file，不使用旧决策或其余 raw_fields。** 根 period_start/end 仅保留已给日期，不由查询时间推断。每条证据优先使用自己的 queried_at_utc；没有时才使用显式 observed_at。不声称各个不同观测时间是同一时点快照。
* WTS 保留 target_sku、variantId、category1/3、sessionCount、convToCart、avgPrice、soldSum、soldCount、minSellerPrice、salesDynamics、stock、fbsStock、fboStock。销量、流量、库存不转换成自店数据；未知比例单位、金额币种不自行指定。
* 数字字符串原样保留（包括精度和前导零），JSON 小数按原数值字面量字符串读取，无浮点舍入；禁止 NaN/Infinity。缺失值保留 null，不补零。原分母未知即 null。
* collected_date 是采集日期而非 RFC3339 观测时间。period 标签、查询时间不能证明统计窗起止。所有来源均明确 `archive_coverage_unverified` 与 `statistical_period_boundaries_unverified`，`complete=false`；不以本地文件行数冒充市场全量。
* `as_of` 时返回空 records + history_unavailable；带 from/to 时返回空 records + requested_window_unavailable。即使 observed_at 已知，也不假定已完成统计期，因此当前不支持历史回放或区间分析。截止过滤不接受当前值替代历史。
* 来源 envelope 的 provenance 包含原文件 SHA-256、字节数、原始对象数、匹配数、返回数、完整度和缺口。记录中有 observed_at 与原分母；缺口同时放在 error 中，以兼容现有 growth._read。由 growth 返回 partial，而不是将无匹配、未知分母或未知地区伪装成成功。
* source 标记第三方名称，market_scope 明确第三方市场统计，own_store=false，rank_type/placement=unknown；不生成产品归属表、自然位、广告归因或访问真实 API 的声明。

## 文件及隐私安全

仅打开用户显式 snapshot，不打开 JSON 中任何 URL/路径。文件和每级父目录用 dir_fd + O_NOFOLLOW 打开，拒绝符号链接（包括系统路径别名）、父目录跳转、目录和特殊文件。用 O_NONBLOCK 避免 FIFO 挂起，fstat 及有界读取限制 20,000,000 字节，并检查读取期间变化。路径含系统符号链接时请提供用户自行确认后的规范路径。无任何自动递归读取。

拒绝重复 JSON 键、非法根形状、非有限数值；仅输出业务白名单字段，业务文本限2048字符且拒绝绝对路径、URL、反斜线及控制字符。原始文件路径、source_file、未知隐私字段不回传。白名单 query/category 等本身仍应由提供者脱敏，不能将任意秘密写入业务字段后期待语义识别。原始文件摘要用于可追溯，不是来源真实性证明。

## 可运行合成样例

从项目根执行（本包不代执行）：

```sh
python3.12 -m market_archive --archive-kind wordstat --source wordstat --store demo --snapshot market_archive/example_wordstat.json --query toy --observed-at 2026-12-21T01:00:00Z
python3.12 -m market_archive --archive-kind seerfar --source seerfar --store demo --snapshot market_archive/example_seerfar.json --query toy
python3.12 -m market_archive --archive-kind wts --source wts --store demo --snapshot market_archive/example_wts.json --target-sku 001
python3.12 -m unittest market_archive.test_market_archive
```

演示入口仅输出归一化 data；不是 CLI 成功状态，也不证明增长域入口已接通。归档生产者各自的原工具保留，本包仅替代第三方 JSON 的手工读取、筛选、证据与来源整理部分（I03 search/product），不替代采集、排名、归属、历史数据库或旧脚本的全部动作。

## 验收与剩余缺口

提供合成测试覆盖三来源、精确词/种子/SKU、多证据、缺值、地区不匹配、历史阻断、摘要、原始分母、精度、命令隔离、隐私白名单、重复键、符号链接父目录、FIFO、大小上限及 growth implementation 消费。未运行测试，无 shell；由主代理在项目根统一运行。真实归档、真实只读 CLI、服务层白名单路由和帮助注册未验证；生产写入不适用且无此能力。

安装是保留本目录并由调用方白名单接入；代码撤销仅移除此包并撤回调用方本轮接线，不回退其他并行工作。本包不产生业务变更，无需业务恢复。
