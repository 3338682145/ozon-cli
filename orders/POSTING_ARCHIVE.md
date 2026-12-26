# G01：旧 Agent posting-detail raw.json 同输入只读回放

本文件补充现有 README；仅新增 `order list` / `order export` 的本地来源。不替换原 fixture 或 Seller 适配器，不增加任何在线命令。

## 参数与例子

- `--store STORE`：必填单个字符串，与文件 store 精确相同；禁止跨店、多店及行覆盖来源。
- `--archive-kind posting-detail --snapshot PATH`：必须成对提供，均为单个字符串，无默认值。
- `--scheme fbs|fbo`：回放可省略，省略时按每条 `_schema` 保留两渠道；普通订单来源仍须指定。
- 沿用 `--posting --status --sku --offer-id --product-id`，多个商品标识须匹配同一行。保留整个 posting，`matched_line_ids` 标示命中商品行。
- 沿用 `--limit --max-pages --cursor`：默认 100、1、0，均为本地分页，cursor 是非负偏移，不是平台游标。分页总量仅指本地筛选后的记录数，不代表平台总量。
- 沿用 `--from --to --tz --date-field`：业务日窗口需同时提供起止和时区。默认字段仍是 `created_at`；旧文件常只有 `in_process_at`，须明确指定。原采集窗口单独输出，不能据此推断采集筛选字段或完整度。
- `--as-of` 不能将无观测时刻的文件变成历史证据；返回 partial、空 records 和 `history_unavailable`，不使用 mtime、窗口 end、应计日期或当前时间伪造 observed_at。
- 不得混合 `live/fixture/input/source/apply/simulate/confirm-stdin/plan`，即使夹具为空也拒绝。非空 data 同样拒绝。回放没有发送入口。

从项目根运行（均为合成样例；预期 partial / 退出码 4）：

```text
python3.12 -m core order list --store demo --archive-kind posting-detail --snapshot orders/examples/posting-detail.raw.json
python3.12 -m core order export --store demo --archive-kind posting-detail --snapshot orders/examples/posting-detail.raw.json --scheme fbs --sku 001 --date-field in_process_at --from 2026-12-01 --to 2026-12-07 --tz UTC --format csv --out postings.csv
```

示例不是任何账户的真实查询，不应标为平台实测。

## 文件、投影和关联

仅允许不超过 **20 × 1024 × 1024 bytes** 的本地普通 UTF-8 JSON，可带 BOM。拒绝末端或路径组件符号链接、目录、管道、压缩包、非标准 NaN/Infinity、重复对象键及非对象顶层；不会解析 URL、访问网络、安装包或读取凭据。输出 SHA-256 针对完整输入字节，而非重序列化 JSON。输出不包含本地绝对路径。

顶层结构为 `{store,sku,window:{start,end},postings:[...],accruals:[...]}`。store 必须为匹配字符串，sku 可为数值或字符串（字符串保留前导零），window 为有序 UTC ISO 时间。每条 posting 必须有 `_schema: fbs|fbo`。所有 posting **仅调用 `order_reads.seller_orders_v2._posting` 白名单投影**，不透传 customer、地址、IMEI、analytics 或其他私有原文。其派生 line_id 是本地关联键，不冒充平台 ID。

应计组以 posting_number 精确关联唯一 posting；事件以 sku 精确关联唯一商品行。跨渠道重号、重复 posting、重复 SKU 行、缺 SKU/缺单号均不猜测关联，不将同一事件复制到多个目标，并报告缺口。关联成功后事件置于 posting 的 `accruals`，不在每个商品行再复制：

- 仅输出 posting、sku、line_id（可用时）、source_index（原组和事件的零基索引）、type_id、accrued.amount/currency、accrual_date、quantity。
- type_id 保留整数或 ASCII 类型标识字符串（字母、数字、下划线、冒号、连字符，最多128字符）；amount 保留正负号、十进制精度（小数字面量读取为字符串，不经 float）；quantity 保留整数或有符号整数字符串。
- accrual_date 保留原合法 ISO 日期或带时区时间，不替换为其他事件时间。
- 不求和、不按金额去重（相同金额可能是不同原行）、不从收入计算净利，不将应计条数解释为退货件数。不匹配和不合法的证据只报告缺口，不返回原始私有载荷。未关联事件不会计入任何金额，不能以输出子集宣称账单全量。

## 完整度与替代边界

原 raw.json 没有分页终止证明，也没有 observed_at；即使空列表也始终 partial，source.complete=false，source.observed_at=null。即使文件自行添加 complete/observed_at 或 posting 中添加该字段，也不采信。返回 source.sha256、original_window、archive_sku、原 posting 数量及 platform_verified=false。平台总量未知，缺应计、期限、商品件数、日期或关联证据继续列 missing_reasons。

复用现有 order handle 的筛选、时间窗口、去重和分页，非归档来源继续原路径。core 顶层 observed_at 是 CLI 运行时刻，不是归档数据观测时刻；历史可用性必须看逐项 source.observed_at。不涉及其他命令、在线补数、财务公式、生产写入或其他包修改。

替代范围：旧订单详情 raw.json 的同文件只读比较与导出；不是旧 Agent 的在线采集、分页证明或完整财务替代。普通 fixture 和既有平台只读路径维持原权限。

## 验证交付

新增 `test_posting_archive.py`：合成文件覆盖白名单/私有字段、原符号精度、日期、类型数量、跨渠道和商品行关联、重复/歧义不复制、本地分页、时间过滤、as-of 不可用、跨店、互斥、20MB上限、符号链接和畸形 JSON；另有 core 入口 JSON/JSONL/CSV 及空 fixture 互斥回归。

监工可在项目根执行：

```text
python3.12 -m unittest orders.test_posting_archive
python3.12 -m unittest discover
```

本实现者没有 shell/测试执行权限，**未运行以上测试**；真实免费只读对照由主代理完成。真实旧文件、完整基线回归、CLI live 与 snapshot 在 core 入口发请求前的互斥集成均需主代理复核。无生产写入、付费或外发授权。
