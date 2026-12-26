# 第二轮修复补充

仅修改 seller_orders_v2.py；新增 test_round2_regressions.py，保留首轮测试。

- return list / reconcile 在筛选前按 return_id + posting + sku + line_id 去重，避免同退件多商品或多行被吞掉。缺任一身份时保留原行且标 partial，不猜测身份、不合并。完全重复完整身份仍报告 duplicate_or_conflicting_identity。退件类别及退款、物流、实收、重新可售的证据缺口仍保留，不能视为完整核销。
- returnsList 的 has_next=true 且响应无 last_id 时，仅用末行 id 作为候选游标。必须是合法正整数、在有符号 64 位范围内且大于当前游标；非法或不递增时停止并标缺口，不重试。支持百万以上退件 ID；空页及页数上限仍受原有约束。
- FBS order list / export 可显式选择 --date-field in_process_at；日期窗口仍发送 since/to，结果 window.date_field 如实记录所选字段。保留真实 in_process_at，不补造 created_at。默认仍为 created_at，FBO 不新增此选项。该元数据不构成平台过滤语义的实测证明。

脱敏调用样例：

```text
python3.12 -m core order list --live seller --store demo --scheme fbs --date-field in_process_at --from 2026-12-01 --to 2026-12-02 --tz Europe/Moscow
```

此样例仅说明参数，不在本轮执行。实际 CLI 参数注册及下游 orders 校验由其负责人集成；本包直接 collect 接口已补相应合成测试。

供监工在项目根执行（本实现者未运行）：

```text
python3.12 -m unittest order_reads.test_seller_orders_v2 order_reads.test_round2_regressions
python3.12 -m unittest discover
```

验证边界：全部新增测试使用内存 mock，不接网络、不获取凭据、不调用平台业务。未运行测试，未实测分页和时间过滤语义，未审核其他包或宣称全部旧脚本可替代。真实读权限、平台响应及根 CLI 端到端兼容性待监工验证。生产写入禁令保持不变。
