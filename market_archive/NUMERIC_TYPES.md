# rev70 JSON 数值类型修复

`adapter.py` 用私有字符串子类保留 JSON 小数/指数数值的原始文本，区别于 JSON 原生字符串。业务文本和平台编码拒绝该类型；统计值经有限数校验后转换为普通字符串输出，不经过二进制浮点或金额舍入。整数平台编码及字符串 `001`、`1.0` 的既有兼容保留。WTS variantId 同样拒绝浮点数值，避免字符串化绕过标识类型校验。

新增 `test_json_numeric_types.py`：合成归档覆盖浮点/指数平台编码拒绝、原生字符串兼容、长小数/尾零/指数原文保留、WTS 金额精度和标识类型校验。既有测试文件未改。

交由主代理在项目根执行：`python3.12 -m unittest market_archive.test_seerfar_platform market_archive.test_json_numeric_types market_archive.test_market_archive`。

本轮未运行测试，未访问真实数据源、网络、凭据或生产环境。平台实测与全量集成回归未验证。本修复不改变归档覆盖不完整、归属不明及历史窗口不可用的限制。
