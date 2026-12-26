# 商品只读续页补充（第二轮）

仅 `--live seller` 的 `product list` 消费远端 `--cursor`。它是 Seller `last_id` 的不透明字符串，原样发送，不转整数、不按本地偏移切片。省略或空字符串表示首页；字符串 `0` 也是非空远端令牌。

从项目根使用（示例仅说明调用，不表示已联网验收）：

```text
python3.12 -m core product list --live seller --store demo --limit 100 --max-pages 2
python3.12 -m core product list --live seller --store demo --limit 100 --max-pages 2 --cursor '上一结果read_meta.next_cursor'
```

保持同一店铺和筛选条件，直接使用结果 `items[0].read_meta.next_cursor`。没有该字段则不继续。页数上限默认 1、最大 100；每页默认 100、最大 1000。

- 非首页成功取得数据（包括空集合）一律 `partial`，包含 `earlier_pages_not_requested`，`products_complete=false`；不声称前页已读取。
- `total` 保留 Seller 原始全局总量及 `total_basis=seller_response`，不作为续页剩余量。
- 空页或明确空 `last_id` 结束，不回传旧游标。首页若与平台总量矛盾则报告缺口。
- 初始游标即纳入环路集合；返回相同游标或绕回初始游标即停止，删除不可用游标。
- 达到页数上限保留可继续的游标并报告 `max_pages`。传输失败不重试、不回退其他来源。
- core 须在调用本地领域 handle 前，从 options 和 row 两处移除已被远端消费的 cursor；附带入口回归验证此约定。

其他命令不改变：类目字典仍从首页按数字 `last_value_id` 内部分页。当前 core 的远端游标名单不包含 `category values`，所以本包未开放其非零续页，避免本地 handle 再次切片。扩展该入口需要另行同步 core（不在本轮目录权限内）。

## 验收范围

`test_catalog_reads.py` 增加不透明令牌、初始环路、多页绕回、末页、全局总量、非法类型零调用及 core 入口模拟回归。所有 Seller 调用均 mock；未运行测试、未联网、未验证真实平台游标行为。由监工从项目根执行 `python3.12 -m unittest catalog_reads.test_catalog_reads`。生产写入禁令不变。
