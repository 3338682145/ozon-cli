# 财务合成样例（J03 第二轮补充）

原 fixture.json 和首轮示例保持不变。新增 profit-native-fixture.json、profit-native-costs.json、profit-native-fx.json 三份为独立原生引擎协议示例；详细字段、来源与替代关系、限制和验收缺口见 ../J03.md。

项目根运行（前提是用户已有固定哈希的本地安装，requests 已可导入）：

```sh
OZON_FINANCE_PROFIT_FILE=/absolute/path/to/ozon_finance.py python3.12 -m core finance profit --engine ozon-finance-profit --store demo --level sku --sku 001 --batch b1 --scheme fbs --from 2026-12-01 --to 2026-12-02 --tz UTC --as-of 2026-12-04T00:00:00Z --fixture finance/examples/profit-native-fixture.json --costs finance/examples/profit-native-costs.json --fx-source finance/examples/profit-native-fx.json
```

样例不是实账。缺可信文件或依赖返回 partial；本轮未执行测试或核对真实旧引擎输出。
