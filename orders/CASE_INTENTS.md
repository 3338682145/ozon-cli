# 案例回复草稿：封闭业务意图

`case draft` / `case preview` 的 `--evidence` 为本地 JSON 对象。`response_points` 只接受以下精确意图标识（或表中完整标准短语），不接受任意原文、拼接文本或附加联系方式。

| 意图 | 系统生成短语 |
| --- | --- |
| `quality_registered` | 已登记质量问题，待人工核查。 |
| `logistics_check` | 已登记物流核查请求，待人工核查。 |
| `manual_review` | 已登记人工审核请求，待人工核查。 |

合成样例：

```json
{"response_points": ["quality_registered", "manual_review"]}
```

这些意图仅用于本地人工审核草稿，不证明业务事实已经平台核实。不会发送回复、退款或执行其他生产动作；`--apply` 仍拒绝。

未知要点或非字符串列表整体拒绝，错误不包含要点原文。evidence 其他字段丢弃，不进入回包；回包的 evidence 只含由系统映射生成的标准短语。缺少要点或空列表时草稿为 null，附带 `response_points_missing`，始终要求人工审核。证据文件在案例草稿链路只读取一次。

本轮新增 `test_case_intents.py`，覆盖意图与旧标准短语兼容、混合不可信输入、额外 evidence 字段不回显、空要点、底层入口和单次读取。已有 `test_red4.py` 保持不变。当前环境无执行工具，新增测试及完整回归尚待监工运行；仅使用合成数据，未联网或验证平台行为。
