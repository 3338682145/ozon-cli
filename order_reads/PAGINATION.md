# 续查分页覆盖修复（第二轮）

适用：`seller_orders_v2.collect` 的 order list/export（FBO、FBS）、
return list/reconcile 及 FBS order unfulfilled。仅修改本包，无新增网络或写入入口。

## 结果契约

- `meta.reached_end`：本次分页是否确实遇到末页。
- `meta.complete`：从首页开始并到达末页的分页覆盖；仍不代表字段证据完整。
- 非空订单游标、正 return last_id 或正 unfulfilled offset 表示续查，
  始终保留 `earlier_pages_not_requested`，成功读取仍只报 `partial`。
- 续查到末页：`reached_end=true`、`complete=false`、`next_cursor=null`。
  不额外添加 `pages_incomplete`，因为后续页确实已取完。
- 未到末页：`reached_end=false`，保留下一游标及 `pages_incomplete`。
- `data.orders.complete` / `data.returns.complete` 还要求没有其他证据缺口。
- 从首页开始（订单 cursor=""，退货/未履约 cursor=0）及单号详情原有语义不变。
  空末页同样适用，续查空末页不得宣称全量成功。

## 合成验收

新增 `test_resume_coverage.py`，覆盖双渠道 list/export、空/非空末页、
包装/非包装响应、return list/reconcile、正 offset 未履约、续查多页、
页数截断，以及首页和详情不回归。测试仅使用内存模拟的 readonly_mcp。
现有快照测试中从首页到尾的 complete=True 断言仍有效，未改写这些断言。

供监工在项目根执行：

```text
python3.12 -m unittest order_reads.test_resume_coverage order_reads.test_seller_orders_v2 order_reads.test_round2_regressions
python3.12 -m unittest discover
```

本实现者未运行测试，未联网，未验证平台真实响应、347 文件替代盘点或生产行为。
不以合成响应作为平台实测证据；实际只读集成仍待监工验收。
