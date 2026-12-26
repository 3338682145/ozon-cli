# rev70 · seller doctor 契约修复

仅修改 core/seller_doctor_reads.py 与 core/test_seller_doctor_reads.py。

- 固定调用 readonly_mcp.seller_read(store, 'SellerAPI_SellerInfo', {})，每次最多一次，不重试。
- 仅接受精确单字段对象 {"available": true}；false、整数 1、字符串、嵌套结果、企业原始字段及额外字段均阻断，不传给业务 handler，不输出原响应或异常文本。
- collect 接收 CLI effective 中自动附加的 row_id；仅从 options 校验副本移除此标签，row 的来源、身份、查询参数校验仍保留。没有扩大 CLI 参数许可。
- 使用模块本地 import_module 引用作为测试 seam，避免 patch 共享 importlib.import_module 污染 CLI 路由。
- 回归包括真实 CLI main 到合成 handler 的脱敏交接、失败禁止调用 handler、实际 api 注册表及业务 handler 集成（gateway 仍为合成 Mock）。

待主代理执行：项目根运行 python3.12 -m unittest core.test_seller_doctor_reads，然后执行 python3.12 -m unittest discover。

本实现者无 shell，未运行测试；未联网，未验证真实店铺、套餐、权限或生产行为。合成测试不构成平台实测。探针仅证明 seller/info 可用性，不证明店铺别名归属或其他接口权限。其他包未修改。
