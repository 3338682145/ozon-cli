# 第二轮兼容性修复（README 补充）

仅修改 reader.py、test_real_schema.py，并新增本说明；保留原 example.json 和旧测试断言。

## 来源结构与替代边界

- `sources[].businessDate` 接受旧字符串与新数组；空数组无批次证据，单元素数组可作批次键。多元素数组不与 observedAt 配对，也不广播给所有日期。
- `sources[].observedAt` 保留字符串/数组兼容；无精确记录时间时，对同一明确批次采用所有观测时间的最大值，继续排除截止后的回补。
- `daily.source` 的旧字符串仅为标签，不作为时间证据，不复制到结果。字典中的 observedAt 是精确时间。
- 选中历史版本的 source.observedAt 或版本 observedAt 优先于继承的日汇总时间；未选中历史不用于覆盖选中值。
- `history[].values` 支持 carts/orders/pdp/revenue/views；只读取 selected=true 的版本。存在 values 时，缺失指标返回 null，不借当前日汇总指标补齐；旧平铺历史指标仍兼容。金额与零值保持原类型和精度。
- 不输出来源路径、locators、任意 values 私有字段。业务日与批次日期仍分开，窗口及截止过滤不变。

本轮修复的是 I04/I05 既有本地 Ozondata 只读适配，不新增采集器、网络适配器、业务调用或写入口，也不构成 347 文件完整替代验收。

## 回归与未验项

新增合成测试覆盖真实日期数组、单元素 observedAt、空日期集合、歧义多日集合、精确日时间、选中历史 values、零值、缺值和私有字段。原 2/10 日回放及单日零值测试保持原断言。

建议监工从项目根执行：

```text
python3.12 -m unittest history_reads.test_history_reads history_reads.test_real_schema
python3.12 -m unittest discover
```

本实现者没有 shell，未运行测试、未读取真实索引、未联网、未调用 Ozondata CLI。真实只读验收与全项目集成回归仍待监工执行；生产写入始终未授权。歧义来源数组缺乏精确日/版本时间时会降低覆盖率，这是保守拒绝而非补齐历史。
