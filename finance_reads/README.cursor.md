# rev70 日计提续读修复

适用 `finance accruals`、`finance transactions`、`finance export` 的 Seller 日计提来源；后两者仍仅为计提投影，不声称原生交易账本等价。cashflow 不变。

## 接口

`env.next_cursor` 与 `meta.next_cursor` 为相同的单个不透明字符串，可不经转换传给下一次 CLI 的 `--cursor`。保持原店、原始 from/to、时区、筛选及 limit/max-pages 等业务参数不变；out/format/row_id 等展示参数不绑定。用户须明确再次调用；不会在达到 limit 后自动重新请求同一页。页内续读会在下一次调用重新读取该页一次，然后验证摘要并从已处理原始行 offset 开始。跨页使用上游 last_id，跨日使用下一日和空 last_id。

例（日期和店名仅示意；此处未执行）：

```text
python3.12 -m core finance export --live seller --store demo --from 2026-12-01 --to 2026-12-02 --limit 1 --max-pages 5
python3.12 -m core finance export --live seller --store demo --from 2026-12-01 --to 2026-12-02 --limit 1 --max-pages 5 --cursor <上次返回的完整字符串>
```

token 内含版本、查询摘要、业务日、上游 last_id、页内 offset 及页摘要。拒绝非规范/损坏 token、查询错配、日期越界、非法 offset；有 offset 时重读页的内容、顺序、last_id 任一改变均拒绝，并且不会重试或返回漂移页的行。checksum 仅检查损坏，不是签名或权限证明；每次仍由既有只读网关负责店铺、凭据、方法和权限校验。

末日末页移除两个 next_cursor，不返回旧令牌；续查不宣称覆盖此前页面，保留 earlier_pages_not_requested 和 partial（包括空的末页）。传输中断保留原有脱敏 `resume_from: {date,last_id}`，实际续读用字符串 next_cursor。更改查询参数应开始新查询而非复用旧 token。

## 回归与未验证

新增 `test_accrual_cursor_round3.py`，从真实 finance_reads.collect 入口经合成 mock 网关验证三条命令的小页连续读取、跨页跨日、末页、max-pages、摘要漂移、跨店/窗口/筛选/参数错配、损坏及越界 token、中断诊断；更新旧中断测试中 next_cursor 字典的断言，其余诊断断言保留。

本轮没有测试执行工具，没有运行测试，也没有联网或访问凭据。由主代理在项目根运行：

```text
python3.12 -m unittest finance_reads.test_accrual_cursor_round3 finance_reads.test_accrual_interrupt_round3 finance_reads.test_accruals_round2 finance_reads.test_projection_round3
python3.12 -m unittest discover
```

CLI 端到端、真实平台和集成回归仍未验证，不能以 mock 通过替代平台实测。只对被续读的页验证漂移，不能证明已经读完的其他页面未变化；跨调用不建立全局交易数据库或完整历史去重索引。token 不提供鉴权或防恶意篡改保证。
