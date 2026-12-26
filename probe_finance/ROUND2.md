# 第二轮修复：inspect sku 快照探针

## 实际变更

- `__init__.py`：保留 `_samples()['fixture']` 的 products 列表反例；新增 `fixture-products`，其 products 为 `{rows, complete, observed_at, pages_fetched, total, total_basis, period_start, period_end}` 完整快照。真实 CLI 探针仅在 inspect sku 时选用此文件，其余命令的输入不变。
- 正向主例同时传 `sku=001 / offer_id=demo-a / product_id=0007`，核对同店身份、标题、仅选 products、来源完整性、观测时刻、原行与视图一致、未填零及零采集写入。仅断言成功且退出码匹配才 verified。
- `test_probes.py`：保留列表导致 partial/source_completeness_unknown 的非通过反例；增加完整快照正例、真实 CLI 路径、load_fixture 往返、身份冲突和业务结果篡改反例、main 选用正确文件的回归。JSONL 仍严格保持 command/status/check/reason/verified 五键。

## 静态契约核对

所附 `finance.interface.handle` 在多标识校验中接受 products 列表或快照 rows；`finance.inspection.handle` 将 products 原对象交给 `_records`，后者接受快照并读取 complete。列表不带 complete，返回 partial 是正确行为，不应放宽为通过。

所附 `core.cli.load_fixture` 只要求顶层 JSON 对象，不限制嵌套 products 为列表，故可加载完整快照。core.execute 的冲突身份索引仍按 products 列表遍历；快照对象在该处不能提供跨标识的规范化索引。本例为单行只读、三标识由 finance.interface 再校验，不依赖该索引；这不证明混合批次别名冲突或其他包也支持 products 快照。未修改 core 或 finance，未放宽断言。

## 验收与风险

本轮无 shell/执行工具，**未运行测试或探针**。由监工从项目根执行：

```text
python3.12 -B -m unittest probe_finance.test_probes
python3.12 -B -m probe_finance
```

默认缺既有利润/定价引擎仍不 verified，整个探针仍可返回 1；不应为求全绿删除这些缺口。新增 SKU 正例成功仅证明合成快照业务契约，不是平台实测、347 文件审核或旧脚本完整替代证据。真实引擎、真实只读数据及跨包回归留监工验证；无联网、生产写入、付费、凭据或外发操作。
