# OPS 原应计类型表：专用只读适配

## 来源与替代边界

对应 TASK J01 的财务科目/应计类型查询补项，专用入口：

```python
from readonly_mcp import seller_read
response = seller_read('demo', 'GetFinanceAccrualTypes', {})
```

此为调用示例，不是已执行证据。方法元数据必须由 MCP 实时 describe 精确返回：

| 字段 | 必须值 |
| --- | --- |
| operation_id | GetFinanceAccrualTypes |
| api | seller |
| method | POST |
| path | /v1/finance/accrual/types |
| safety | read |

只接受空对象 `{}`；非对象、日期、分页、过滤、确认等任何额外字段均在传输前拒绝。复用既有店铺绑定及凭据检查，不新增命令、凭据路径或配置项。

仅调用 `ozon_describe_method`，审核通过后调用一次标准 `ozon_call_method`。不使用 direct 适配器，不重试、不回退；`OZON_CLI_ACCRUAL_TRANSPORT` 仅影响原按日应计入口，不影响本方法，即使其值为 `direct`，类型表仍走标准 MCP。通用 `call` 与 `OPERATIONS` 白名单不扩展。

返回既有接口的业务 `response` 字典，原值原样保留。传输、元数据或权限失败明确抛出脱敏 `AdapterError`，不伪造类型表，也不将空结果解释为全量有效类型。该补项不替代交易、按日应计、结算、利润或导出流程。

## 合成验收与缺口

`test_accrual_types.py` 使用内存传输及虚构凭据，覆盖精确元数据、仅空对象、单次标准请求、direct 隔离、通用白名单不扩展、身份前置校验、错误脱敏和无重试。

供监工在项目根执行：

```text
python3.12 -m unittest readonly_mcp.test_accrual_types
python3.12 -m unittest discover
```

本实现者未运行测试，未联网、未调用真实 MCP/业务接口。平台实际权限、实时元数据、实际返回结构及 OPS 旧脚本逐文件替代性仍未验证；本轮不构成 347 文件审核或 J01 全部动词验收完成。若实时元数据不同，将保持拦截，不能绕过为 direct 或通用 API。生产写入禁令不变。
