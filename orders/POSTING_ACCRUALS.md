# posting-detail 应计事件补充契约（rev70）

适用于现有 `order list/export --store demo --archive-kind posting-detail --snapshot raw.json` 本地回放；不新增命令、联网或生产操作。

- 只有发运单唯一且 SKU 唯一命中商品行的白名单事件进入 `accruals`，沿用商品行 `line_id`。
- 发运单唯一但无法唯一归商品行的事件进入该发运单独立的 `unallocated_accruals`，绝不同时进入 `accruals`。包括 SKU 缺失、SKU 未命中、重复 SKU 商品行。不能因只有一行商品就推断归属。
- SKU 未知保留 `sku: null`；数量未知保留 `quantity: null`。已知原数量保留符号及类型，不以商品数量填补。未分摊事件没有推断的 `line_id`。
- 两类均保留原事件的 `[group_index, event_index]` 作为 `source_index`、原发运单和通过白名单校验的会计字段；相同内容的不同原行不擅自合并。每个原行最多进入一个集合。
- 发运单缺失或不唯一时，仍拒绝挂载事件，不复制到多个发运单。非法非对象事件仍拒绝。
- 原缺口不消除，仍返回 partial；没有直接分摊证据时原 `posting_accrual_evidence_missing` 仍保留。不新增合计、分摊、净额或利润推算。

合成回归：`python3.12 -m unittest orders.test_posting_archive orders.test_posting_archive_unallocated`（项目根执行）。新测试覆盖 17 单、53 条直接命中和 9 条未知 SKU/数量，共 62 条事件的互斥可追溯保留，以及重复商品行、单商品行不推断、缺失/歧义发运单、嵌套敏感字段反例。

本轮仅写源码、合成测试和本文，未运行测试或读取真实快照。真实同输入回放与完整入口回归由主代理执行；上述合成数量不构成平台实测证据。既有文件读取、安全限制和分页完整性缺口不变。
