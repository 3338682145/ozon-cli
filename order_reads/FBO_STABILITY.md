# 第四轮：FBO/FBS 只读稳定性

范围仅为 `seller_orders_v2.py` 的失败投影和查单响应验证；保留命令、操作 ID、参数和分页协议。不更换接口、不降级、不重试、不新增外部动作。

## 修正点

- `AdapterError` 仍返回 `seller_read_failed`。仅当异常恰含一个原生字符串参数，且该参数精确属于 `_READ_FAILURE_REASONS` 固定集合时，增加对应分类。包含附加文本、多参数、未知码和复合对象的异常只保留通用分类；不输出异常原文，也不匹配前缀或子串。
- show 支持 `result` 包装和直接单条对象。原实现仅对 list/return 允许直接对象，直接 show 对象因此在取 payload 时丢失，继而误报分页不完整。
- show 必须有有效 `posting_number` 且与请求严格相同，才能到达查询终点。缺少身份、身份冲突、列表或错误结构不能成为成功空结果，也不尝试其他接口。
- `meta.complete`/`reached_end` 延续分页覆盖语义；只有同身份详情才能完成查单覆盖。业务快照 `orders.complete` 仍要求无任何缺口；缺少商品行或发货期限仍为 partial，保留 `deadline_unknown`，不推断期限、事件或其他未知字段。

## 合成回归

新增 `test_fbo_stability.py`：固定分类及非白名单异常、FBO/FBS 单次失败无重试、详情包装/直接对象、错身份/坏结构、字段缺失、第二页失败保留第一页且不切换接口。保留原测试文件。

受无 shell 限制，本轮未执行测试，未实测平台；由监工在项目根运行 `python3.12 -m unittest order_reads.test_fbo_stability order_reads.test_seller_orders_v2 order_reads.test_resume_coverage`，再执行项目完整回归。本文不将合成来源认定为平台验证。
