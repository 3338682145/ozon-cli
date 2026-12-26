# 离线接口契约诊断

`from readonly_mcp.contract import audit`，调用 `audit(root)`，root 为本机 MCP 仓根或包目录；依次寻找 `data/seller_swagger.json`、`src/ozon_mcp/data/seller_swagger.json`。不导入 MCP，不读配置或凭据，不联网，不修改任何白名单。

结果包含 `status`（ok/partial/blocked）、`checked`、`issues`、`checks` 和 `network_requests: 0`。每个核准 operation 独立输出检查结果；issues 只含核准 operation_id 和固定 reason，不返回 Swagger 正文、源文件路径、未知字段名或异常原文。来源不可读时 checked=0，全部方法列为未验；成功加载时 checked 是检查的注册方法数量，而不是成功数量。

检查 operationId 唯一性、方法、路径和 deprecated；缺省 deprecated 按 Swagger 规范视为 false。current/deprecated 仅描述本地快照，不证明线上仍有效。过期、缺失的旧方法只影响自己的结果，不遮蔽现役 FBO 的 checks。

支持文档内 JSON Pointer、请求体/参数/schema 引用及 allOf 顶层 required 合并。外部引用不读取、不联网，相关方法标记 partial；无法解析、循环、条件 schema、歧义或没有 POST 请求体证据均诚实标记未验。新增未知必填字段仅比较顶层字段与适配器接受集合，不回显字段名；嵌套约束、类型、实时可用性和权限不在验收范围。ok 仅表示这些有限离线检查无问题。

运行时二进制位置仅由 `ozon_runtime.get_path('OZON_CLI_MCP_BIN')` 提供；ValueError 固定转换为 trusted_binary_unavailable，无环境回退。原有绝对路径、文件名、可执行检查、凭据隔离和 stdio 协议不变。

新增 test_contract.py、test_mcp_runtime_path.py 均使用合成数据/模拟进程；本轮无 shell，尚未执行，由监工运行测试。未验证真实 MCP、线上接口或并行 ozon_runtime 集成。
