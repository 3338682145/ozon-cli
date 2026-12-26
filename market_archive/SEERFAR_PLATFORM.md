# Seerfar platform 类型兼容回归（rev70）

- `adapter.py` 仅调整 Seerfar 白名单字段 `raw_fields.platform` 的类型校验：接受 JSON 整数编码，原样保留；继续支持既有安全字符串及 null。不建立未经证实的平台编码枚举或映射。
- 布尔、浮点编码（包括 1.0）、数组、对象仍拒绝；字符串继续通过原有 URL、路径和控制字符检查。JSON 非有限数值仍由既有解析器拒绝。
- 字段白名单不扩大；platform 不解释为自然位或广告位，`rank_type`、`placement` 仍为 unknown。市场统计不证明自店归属，覆盖仍不完整。
- `test_seerfar_platform.py` 使用临时本地 JSON，覆盖整数编码、旧字符串/null、非法类型、数值统计和 null 相关度、字段白名单与排名语义。小数统计仍由现有 JSON 解析器保留为十进制文本，不引入浮点换算。

监工可从项目根运行：

```text
python3.12 -m unittest market_archive.test_seerfar_platform market_archive.test_market_archive
```

本轮未运行测试，未联网、未读取真实归档、未验证真实平台。仅改当前包；旧归档读取、窗口回放拒绝与来源缺口逻辑不变。
