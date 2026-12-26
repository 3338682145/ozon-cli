# G01 显式处理时间窗口修复

`order list`、`order export` 新增显式 `--date-field in_process_at`。
例如：`python3.12 -m core order export --store demo --scheme fbs --date-field in_process_at --from 2026-12-01 --to 2026-12-01 --tz Europe/Moscow --fixture snapshot.json`（项目根运行）。

来源仍为既有 `data.orders.records` 本地快照；记录直接保留来源的 `in_process_at`。此字段表示处理时间，不是创建时间；默认仍为 `created_at`，两者不互相回填。窗口返回实际字段及带时区的左闭右开边界，业务末日转换为次日零点。缺选定字段列 `date_field_missing`，不以其他字段替代。

本次仅扩展 list/export；show/unfulfilled 与售后统计口径不变。售后批次仍要求原始 `created_at`，不能用处理时间冒充。

回归：`python3.12 -m unittest orders.test_order_date_field`。覆盖 FBS 无创建时间、非 UTC 边界、起点包含/终点排除、缺字段、不回填、默认字段、扩展范围与售后口径保留。全部为合成数据；本实现者未运行测试，真实平台返回及整套 CLI 验证由监工执行。未联网、未发送业务请求、未改变生产写入限制。
