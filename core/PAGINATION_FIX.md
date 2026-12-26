# Seller 续页交接修复（第二轮）

仅 core 修改；未改其他并行包、凭据、网络或生产写入权限。

## 行为

- `live_reads.SELLER_REMOTE_PAGINATION` 明确列出消费远端 cursor 的 Seller 命令。
- `collect` 返回可交业务层的结果后，CLI 仅在调用这些命令的 handle 时，从 options 和 row 的副本同时移除 cursor。原始 CLI 参数、collect 入参、去重与返回行身份均不改变。
- 纯本地分页、非 Seller 来源、不在集合内的命令保留 cursor；blocked/failed 采集不调用 handle。
- adapter 的 partial、缺口、coverage 等仍由既有 merge 保留，续页不得因此升格为全量。
- 财务契约检查依据附带 `finance_reads/seller_finance.py`：cursor 是远端页号，next_cursor 位于 `data.finance.transactions/cashflow` envelope。因此同样移除 handle 入参中的已消费 cursor，并在 read_meta 缺少 next_cursor 时从 envelope 提升；没有下一页时为 null。不覆盖 adapter 已提供的 read_meta.next_cursor。
- read_meta.next_cursor 是远端续页入口；业务 handle 的 next_cursor/pagination 仍是其本地快照视角，不能用于远端续页。

## 合成回归

新增 `test_seller_pagination.py`：

- 真实 trade_reads.collect → mock seller_read（网络边界）→ 真实 trade.handle → CLI 输出：warehouse 不透明 cursor `abc`，保留续页仓库及远端 token。
- 同链路验证 promo members 数字 cursor `2` 不再二次截空。
- 所有列出的分页命令验证 collect 仍接收原 cursor，而 handle 的 options、row 均不含它；包含 finance envelope token 提升。
- 真实 trade.handle 的纯本地分页仍按偏移切片。

监工可从项目根执行：

```
python3.12 -m unittest core.test_seller_pagination core.test_live_reads
python3.12 -m unittest discover
```

本轮没有 shell 或测试执行工具，未运行以上测试。测试只用合成数据，不构成平台实测。product/order 的具体远端响应到真实域 handle 链路尚未单独验证，本轮对它们补的是 CLI 参数交接契约回归；不能声称已完成这些域的 mock 网络端到端验收。347 文件审核和旧脚本完整替代性不在本 core 定点修复的已验范围内。
