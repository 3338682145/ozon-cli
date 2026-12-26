# 应计类型表（旧脚本 190 的补充读取）

用法（项目根 CLI；仅为示例，本轮未执行）：

```text
python3.12 -m core finance accruals --live seller --store demo --from 2026-12-01 --to 2026-12-01 --tz Europe/Moscow --include types
```

`--include` 仅允许 `types`，支持重复及逗号分隔的相同选项，未知值、空值拒绝。未提供时保持原行为，不读取类型表。

日应计全部完成且通过既有字段、分页和窗口校验后，才额外调用一次
`readonly_mcp.seller_read(store, "GetFinanceAccrualTypes", {})`。
不重试、不切换来源；预检拦截、应计失败、数据异常或截断时不读取类型表。
正常空日列表也是有效来源结果。

原 OPS 响应必须为根 `accrual_types` 数组，每行包含 `id`（非空字符串或整数）、
`name`、`description`（字符串）。仅保留这三个字段，不传出任意原始字段。
合成响应示例：

```json
{"accrual_types":[{"id":"001","name":"Commission","description":"Synthetic commission"}]}
```

返回 `meta.accrual_types`，含 `source=seller_read`、
`operation_id=GetFinanceAccrualTypes`、`observed_at`、`status`、`rows`、`missing_reasons`。
类型表读取异常或格式错误时，总体 `meta.status=partial`，保留已取得应计行，
缺失原因使用固定安全代码，不输出异常原文；不根据类型表生成应计或分摊金额。
类型表失败时整体完整度为 false；日读取页数仍只计日应计请求。

回归文件：`test_accrual_types.py`（mock，无网络）。监工可从项目根运行
`python3.12 -m unittest finance_reads.test_accrual_types finance_reads.test_accruals_round2`。
本轮未运行测试、未验证 CLI 注册表与真实接口权限，也未开展生产操作。
该补丁仅补旧脚本 190 的类型表读取，不代表其全部业务动作已经完成替代验收。
