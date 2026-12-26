# I06 · Seller 单 SKU 只读组合桥

新增 `core.inspect_reads`，由 `core.live_reads.collect` 对 `inspect sku` + `live=seller` 固定路由；不改变其他命令、其他包或生产写入禁令。

## 显式只读示例（本轮未执行）

在项目根运行：

```text
python3.12 -m core inspect sku --live seller --store S --sku 001 --include products,prices,stocks
python3.12 -m core inspect sku --live seller --store S --sku 001 --include prices
```

须使用既有 readonly_mcp 所要求的可信运行环境和单店授权；此桥不读取或管理凭据。这里只给调用示例，不声称连接成功。

- 只接受显式单店、单个十进制字符串 SKU，保留前导零。
- include 必填，仅 products、prices、stocks，支持逗号与重复参数；不接受空 token。
- 一次调用 `readonly_mcp.collect('product show', ...)`。fields 固定含 base（关联依赖），按选择添加 prices/stocks；不取属性，不新建网络层、不重试、不回退夹具。
- 允许 core 消费的 input/out/format/state-dir；input 仍受原 live 单行和不可覆盖 CLI 范围规则约束。历史窗口、tz、其他标识、分页、轮询和其他业务参数均在采集前拒绝，避免静默忽略。

## 数据契约

适配器 products 列表必须恰好关联同店同 SKU 的一个 product_id。依赖源行须与该对象的 store/sku/product_id/offer_id 一致；不按响应顺序关联。不符合的行丢弃并明确 partial。

转换为 finance.inspection.handle 已有契约：

- `products = {rows, complete, observed_at, pages_fetched, coverage, ...}`；仅 include products 时提供。
- `snapshots.prices/stocks` 使用相同 envelope，仅提供选中源。
- 行保留 raw、标识、来源及原观测时刻；缺失观测使用适配器的源/批次观测时刻，不伪造平台发生时间。
- coverage 明示 `requested_sku_only`，complete 仅指指定 SKU 源记录取得完整，不表示平台全量、前台价格准确或仓库可售。
- 单源失败保留其他源和已知行，并带源级缺失原因及总体 partial。整体适配器异常脱敏失败，不重发。
- finance 的 collection_performed=False 仍表示该纯组合处理器自身未采集；外层 read_meta 明示 collector_invocations=1。

## 合成验收与缺口

`test_inspect_reads.py` 从 main CLI 入口 mock readonly_mcp，覆盖单次调用、字段选源、原值/关联/观测、单源失败保留其他源、跨店/错标识拒绝、未处理参数零调用、异常脱敏及不重试。所有数据均合成，不是平台实测。

监工可在项目根运行 `python3.12 -m unittest core.test_inspect_reads`，再执行全量 discover。本实现者未运行测试，未联网、未验证真实权限/套餐/平台返回，未审核其他包或声称完成 347 文件替代验收。

替代范围仅为 I06 SKU 组合的商品/后台价格/库存源记录拼装；不替代前台价、仓可售核验、历史回放或其他 inspect 路径。撤销仅需移除 live_reads 中固定路由及 guard 校验，再移除新增文件；不涉及业务恢复。
