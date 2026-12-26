# order_reads 第二轮只读适配

本轮写入 `seller_orders_v2.py`、`test_seller_orders_v2.py` 和本说明。精确编辑包根时工具返回 ENOENT，随后新建 `__init__.py` 导出 collect / COMMAND_SET；没有读取或改写其他包，也没有 shell、联网、凭据访问或测试执行。

## 接口

`collect(command, options, row) -> (data, meta)`，row 覆盖 options。必须 `live='seller'` 和单个字符串 store；禁止 fixture/source/apply/simulate/confirm_stdin/plan。meta 含 UTC observed_at、source、status、missing_reasons、pages，成功读取后含完整度和下页游标。成功空页与没有可用来源分开：前者可以 ok，后者 blocked 且 data={}。不使用合成回退。

唯一依赖是 `from readonly_mcp import seller_read, AdapterError`。所附 readonly_mcp 快照尚无 seller_read，此时明确 blocked；须由负责该包的实现者补齐白名单。异常正文不输出，不直接建立任何传输。

## 命令及替代边界

- G01 order list/export：scheme=fbo/fbs，必传 from/to/tz；仅已确认的 created_at 窗口。映射 FBO/FBS list，按 offset 有界分页。日期按含首尾业务日转 UTC，保留半开窗口，下游 orders 继续裁剪窗口。
- G01 order show：必传 scheme 和 posting，映射对应 get。
- G01 order unfulfilled：仅 FBS，映射专用 unfulfilled/list；使用空 filter 读取未履约集合，不把截止时间冒充创建时间。有日期条件时 blocked，等待验证该方法的过滤字段。FBO 专用未履约方法不在白名单，blocked。
- G02 return list/reconcile：映射 returnsList，last_id 有界翻页，仅输出确认可关联的退件/发运单/商品标识。reconcile 不推断退款、物流实收、可售数量或冲正；明确 partial。日期及 reason 过滤结构未经验证时 blocked；status 过滤不可验证时 partial。
- G04 case list/show/deadlines：白名单不含客服查询方法，明确 blocked；不会用退件记录伪造客服事件、责任人或期限。
- G03 return rates 不注册，不用当前列表伪造成熟 cohort 或历史回放。

`limit` 为 1..1000（默认100）；`max_pages` 为 1..100（默认1）；cursor 为非负整数（offset 或 return last_id），保留下一游标。达到页上限、重复身份、不前进、错误响应和失败均显式记录缺口。不重试。平台各方法 limit 的真实上限仍需通过监工只读验证；超限由适配器拒绝，不宣称成功。

商品标识留给既有 orders 按同一商品行核验。发运单保留商品清单，SKU/offer_id 字符串不丢前导零。不从数组位置制造 line_id；缺平台行 ID 报 partial。shipment_date 仅作发货承诺，不作为实际 shipped_at。仅白名单投影，不返回 raw、客户信息、地址、商品自由文本或异常正文。return 类别与实收证据不臆造。

## 调用样例

监工集成 CLI 后：

```
python3.12 -m core order list --live seller --store demo --scheme fbs --from 2026-12-01 --to 2026-12-02 --tz Europe/Moscow --limit 100 --max-pages 2
python3.12 -m core order show --live seller --store demo --scheme fbo --posting P1
python3.12 -m core order unfulfilled --live seller --store demo --scheme fbs
python3.12 -m core return list --live seller --store demo --max-pages 2
```

这些是接口示例，不是平台实测或获授权的执行记录。全量脚本盘点347文件及旧脚本实际替代性未验证；本轮仅依据所附 G01/G02/G04 规格和源码快照建立映射，不能宣称完整替代。

## 离线验收（交由监工执行）

项目根 `python3.12 -m unittest order_reads.test_seller_orders_v2`。测试注入合成 readonly_mcp 模块，不接触传输。覆盖两渠道查询动词、单号详情、返回游标、重复页、空页、截断、脱敏、失败无回退、互斥参数和未支持路径。当前未执行；基线272测试通过是上游提供信息，不代表本轮通过。真实 CLI 参数注册、Seller 方法描述和过滤语义、跨模块回归、真实免费只读均未验证。生产写入不适用，仍禁止。
