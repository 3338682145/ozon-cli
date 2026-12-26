# posting-window：旧249/311/312/313离线窗口核算

沿用 `order export`，不增加命令，不采集、不联网、不写业务。示例（从项目根）：

```text
python3.12 -m core order export --archive-kind posting-window --store S --archive-store S --snapshot FBO.json --basis FBS.json --from 2026-01-02 --to 2026-01-03 --tz UTC --pad-days 2
```

两个文件均为原始数组，snapshot 表示 FBO，basis 表示 FBS。例如合成 FBS 文件：

```json
[{"posting_number":"P1","in_process_at":"2026-01-02T00:00:00Z","status":"delivered","products":[{"sku":11,"offer_id":"example","quantity":3}]}]
```

FBO 可为空数组。无需 created_at。SKU 必须为正整数，quantity 必须为正整数；缺失或无效不补零。仅按 in_process_at 的 UTC 日期归日，from/to 含首尾。pad-days 为非负整数字符串；扩窗超出日期范围拒绝。仅接受显式 UTC。未提供记录的日期不生成零行。

## 结果与保守边界

- 始终 partial：archive-store 只是调用方声明，归档归属未核、分页/完整度未知、观测时间未知，不能作为平台实测。
- 按 posting_number 跨源去重。完全相同字典计一次；任意字段冲突则排除整个该单并报告冲突数量，相关总量为 null，不选择第一个版本。缺发运标识不计入已知数，报告缺口。
- total_units、by_day、by_sku 和 by_status 为目标窗口内的已观察件数；known_units 明确表示可加总的已知量。by_sku 中每项包含 units、known_units、by_status。units=null 表示不能确定，不得将 known_units 当完整总量。
- 缺时间无法确定所属日，缺 SKU 无法确定其归组，冲突无法确定正确版本：保守使目标汇总及已存在分组的 units 无效。缺数量使受影响分组无效。未知 status 不输出源文本，报告 status_unknown；未列出的状态不能当作零。
- expanded_observation 另报告首尾 ±pad 天内已观察件数，observed 报告目标、扩窗、窗外、未知时间及冲突发运单量。required_collection_window 给出尚需覆盖的日期范围，collection_completed 永远 false；已有文件不构成已完成采集。
- 不输出原始发运号、offer_id、客户信息、产品标题或任意产品文本，仅输出数字 SKU、白名单状态及计数、哈希、固定元数据。

## 可选 statement 对照

追加 `--statement analytics.json`，文件必须为明确绑定同店同目标日期的对象，records 是已按 SKU 合计的行；不接受重复 SKU：

```json
{"store":"S","from":"2026-01-02","to":"2026-01-03","records":[{"sku":11,"ordered_units":5}]}
```

ordered_units 必须为非负 JSON 整数。返回逐 SKU 和总量的 `posting_units - ordered_units` 算术残差。某侧缺 SKU 不推断零，逐 SKU 残差为 null；发运量未知时残差为 null。总量仅对明确提供的记录作加总，不推断 statement 完整性。不宣称会计口径一致、不算退货率、不把残差当漏单证明。

## 隔离与兼容

拒绝 fixture（即使空参数）、live、input、source、执行开关、scheme、商品/状态筛选、分页、as-of 等不适用参数。options/row 不能互相覆盖分支参数；允许 core 的相同合并参数和 row_id。仅允许 out/format/state-dir 作为通用输出控制。out 不得覆盖任何来源文件，包括 basis 的硬链接别名。

复用 posting_archive._read：20MB 上限、普通文件、路径符号链接拒绝、严格 JSON 重复键/非标准数值拒绝。默认读取仍要求顶层对象，只有显式 allow_array 才允许数组；旧 posting-detail 入口仍要求对象，并拒绝本分支专用参数。

## 回归与未验项

`test_posting_window.py` 覆盖 FBS 无 created_at、跨源相同单去重、冲突、扩窗边界、缺时间/SKU/数量、绑定 statement 残差、混源/不适用参数、旧读取契约、输出覆盖/硬链接、符号链接及重复 JSON 键。仅合成数据。无 shell，本轮未运行测试；需监工执行项目根 `python3.12 -m unittest discover`，并验证 core 注册表及 CLI 退出码（partial 通常为 4）。旧脚本的真实采集、归属与完整度验证仍未替代。
