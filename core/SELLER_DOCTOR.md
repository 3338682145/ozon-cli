# 固定 Seller 诊断只读入口

调用：`python3.12 -m core api doctor --api seller --store demo --live seller`

本轮 core 仅提供路由；api 域负责消费 `data.seller_probe`，readonly_mcp 域负责专用 `SellerAPI_SellerInfo` 白名单、身份校验和传输成功校验。依赖未就绪时阻断，不回退本地 Swagger、夹具、通用 api call 或其他适配器。

- 仅接受显式单值 api=seller、live=seller、store。可额外指定 `--format json|jsonl|csv`。
- 禁止 method、path、mcp-root、请求参数、时间窗口、input、fixture、out、state-dir、source、分页与执行参数。CLI 在打开输入文件前拒绝不合约的调用（退出码 2）；collect/guard 也独立校验，阻断非法直接调用。
- 一次调用 `readonly_mcp.seller_read(store, 'SellerAPI_SellerInfo', {})`，无重试、无备用请求。网关内部单发保证仍由网关负责验证。
- 仅检查响应顶层或 result 对象是否存在已知字段 company、subscription、seller_id，不读取这些字段的值；字段存在不等于完整身份、订阅有效或其他 API 有权限。
- 成功数据固定为 `{"seller_probe":{"available":true,"scope":"seller_info_only"}}`。不向业务 handler 或输出透传原响应、身份字段值、账号、密钥、异常消息。缺已知字段、网关缺失或异常均 blocked。
- 此探针仅证明 SellerInfo 专用依赖授权可用，不代表套餐、其他业务权限或所有接口健康。不得将合成测试称为平台实测。

文件：seller_doctor_reads.py；live_reads.py 固定路由；cli.py 文件读取前校验与帮助；test_seller_doctor_reads.py 合成回归。

交监工执行：`python3.12 -m unittest core.test_seller_doctor_reads core.test_live_reads`，再执行全量 unittest discover。测试未由本实现者运行；未联网、未读取凭据、未验证真实 SellerInfo 响应字段及 API 域集成。若真实版本字段不同，应由监工核对脱敏 schema 后修改显式字段集合，禁止放宽为任意非空响应。
