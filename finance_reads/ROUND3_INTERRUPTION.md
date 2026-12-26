# rev70：只读中断分类与测试隔离

本轮仅改 finance_reads，无联网、生产操作、重试或传输切换。

- `test_projection_round3.py`：通过 `importlib.import_module` 取得调用时实际解析的 projection 模块后 patch。`patch.dict(sys.modules)` 恢复模块表时不会同步恢复父包属性，不能用父包上可能残留的旧模块对象。保留一次委托、参数、环境不变和 seller mock 零调用的原断言。
- `accruals.py`：保留原有三个 Seller 安全错误，以及 direct 已有固定分类：`credentials_missing`、`accrual_timeout`、`accrual_http_failed`、`accrual_encoding_unsupported`、`accrual_response_invalid`、`accrual_response_too_large`、`accrual_transport_failed`。仅完整匹配 ASCII 三位码 `seller_http_NNN` / `accrual_http_NNN`；不解析 HTTP 响应或异常原文中的子串，未知 AdapterError 仍为 `seller_read_failed`，其他异常仍为 `seller_read_unexpected_failure`。
- 日读取异常保留已有行和 partial，新增 `meta.interrupted_date` 与 `meta.resume_from = {date,last_id}`；后者对应已有 envelope 的 `next_cursor`。这是续查证据，不会自动续查或重试。调用者可显式新调用，以中断日期作为 `--from`，保持原终止日期与 Moscow 日历；非空 last_id 可作为 `--cursor`，续页仍标 earlier_pages_not_requested。不要把日期对象当成字符串 cursor。
- `test_accrual_interrupt_round3.py`：合成第八日失败、三个入口、固定错误和安全数字码、未知/带原文/非 ASCII 错误脱敏、异常零重试、页内游标保留。返回行并非平台实测。

## 待主代理执行

从项目根执行：

```text
python3.12 -m unittest finance_reads.test_projection_round3
python3.12 -m unittest finance_reads.test_accrual_interrupt_round3
python3.12 -m unittest discover
```

当前实现者无 shell，未运行测试；单跑、全量与真实跨日只读验证均由主代理验收。未修改 readonly_mcp 或其他包。直接传输的具体 HTTP 状态若上游仅提供 accrual_http_failed，仍不能推断状态码。没有声称原生交易账本等价性或完整替代。
