# core 第二轮来源契约修复

本次仅改 `core/cli.py`、`core/live_reads.py`，新增
`core/test_source_contract_regressions.py` 与本说明；不改其他包或生产写入限制。

## 行为

- `product show/resolve --source mcp` 在 normalize 前兼容旧字典及新
  `(data, meta)`；保留新来源元数据。部分来源或明确缺口不能报完整成功。
  空商品、缺包或无效契约返回 partial；适配器明确 blocked/failed 时不调用业务 handler。
- live 适配器返回后先按 as-of 过滤共同 history，再检测可用数据。
  非空历史被截止条件全部排除时返回 partial/history_unavailable；空对象、空表
  仍 blocked/no_usable_read_data。不会借当前值补齐历史。
- live 的路由、身份、查询参数须在 CLI 显式给定。单行 input 只允许重复相同
  参数和提供 row_id，不允许覆盖或新增其他参数。离线业务文件、快照及 *_file
  参数在适配器导入前拦截；input 本身仍可作为这种受限单行载体。
- 帮助页改为“显式只读适配 / 无生产写入入口”，说明上述约束和旧 MCP 入口。

## 合成验收与未验证项

从项目根交由监工执行：

```text
python3.12 -m unittest core.test_source_contract_regressions core.test_live_reads core.test_round2_integration
python3.12 -m unittest discover
```

新增测试使用临时文件、内存适配器和 mock；覆盖新旧 MCP、元数据部分失败、
缺包/空数据/无效返回、live 身份覆盖和离线路径拒绝、允许的同值单行输入、
历史全被过滤与真正空表的区别、帮助文字。不连接网络、不读取凭据。

实现者未执行测试。272 测试通过仅为任务给出的既有基线，不代表本补丁验收结果。
真实免费只读仍需监工独立验证；本次不核验其他包、不声称完成 347 文件审核
或全部旧脚本替代性验证。生产写入、付费和外发均未执行。

剩余边界：共同过滤器只覆盖 data.history；其他领域历史由各适配器/业务模块
校验。live 新增行级参数和离线文件的旧调用现会拒绝，需改成显式 CLI 参数或
独立离线调用。没有放宽空数据约束或添加传输重试。
