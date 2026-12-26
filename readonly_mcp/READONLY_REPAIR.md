# 第二轮只读适配修复

- 旧四个 `call` 操作及经 `seller_read` 委托的调用，结构化 Seller 拒绝（包括 MCP isError 中的 schema/HTTP 分类）保持 `seller_denied_or_incomplete`。不影响元数据、身份及传输错误。
- 新增专用 `seller_read('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01', 'last_id': ''})`。date 必填，严格 ASCII YYYY-MM-DD 且为有效日历日期；last_id 可选字符串，允许空游标，沿用长度和控制字符限制。额外字段拒绝。
- 仅 POST `/v1/finance/accrual/by-day`，每次先 describe，operation_id/api/method/path/safety 必须精确匹配（safety=read），否则零业务调用。单次调用，不重试、不自动分页，返回原始业务响应。专用入口保留 schema/HTTP 错误分类。
- `OPERATIONS` 保持四项，通用 `call` 不开放新增计提接口。不注册新 CLI 命令，不启用生产写入。
- 合成回归见 `test_accrual_reads.py`；保留已有测试。建议监工在项目根执行 `python3.12 -m unittest readonly_mcp.test_readonly_mcp readonly_mcp.test_cursor_reads readonly_mcp.test_accrual_reads`。

本轮未运行测试、未启动 MCP、未联网。真实方法索引与权限、日期业务边界、响应字段及分页语义仍待授权只读验收；合成响应不代表平台实测，也不构成财务旧脚本完整替代证据。
