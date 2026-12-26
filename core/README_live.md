# core 第二轮：显式只读来源接线

本补丁仅修改 core。保留既有离线夹具、模拟写入和 `--source mcp` 路径；不新增生产写入入口，不直接实现 HTTP、凭据、重试或业务计算。

## 用法

从项目根运行（示例不是平台实测）：

```text
python3.12 -m core product show --store demo --sku 001 --source mcp
python3.12 -m core inspect sku --store demo --sku 001 --live seller --include products,prices,stocks
python3.12 -m core ops history --store demo --sku 001 --live ozondata --as-of 2020-01-01T00:00:00Z --from 2019-12-01 --to 2019-12-31
python3.12 -m core ads list --store demo --live performance
```

`--live` 单值枚举 seller|ozondata|performance，无默认在线来源。必须显式 CLI `--store` 单个非空字符串，展开后恰好一行；重复店铺/标识或多行输入均不能借去重放行。行不能设置 live。仅 R，拒绝 P/W 和 apply/simulate/confirm-stdin。禁止与 source（包括 mcp）、fixture（即使空对象）、snapshot/base-snapshot/baseline 混用。当前 seller/performance 不接受 as-of 或历史对照窗；ozondata 必须 as-of，可带成对 from/to。拒绝未来截止和晚于截止业务日的窗口。公共参数类型和时区校验继续生效。

## 固定白名单

|来源|按顺序查找的包根|
|---|---|
|seller|inspect sku 固定使用 core.inspect_reads，其余按 catalog_reads、trade_reads、order_reads、finance_reads 查找|
|ozondata|history_reads|
|performance|ad_reads|

仅导入以上固定名字，缺包跳过，不从用户字符串构造导入路径。包根必须导出集合 `COMMAND_SET`；只有命令在集合内才调用 `collect(command, options, row)`。首个匹配包负责该命令，失败不改用其他来源、不回退夹具。无支持包明确 blocked。

collect 返回 `(data, meta)`，data 为原域 handle 可以消费的字典，不做跨域猜测。meta 必须包含非空 source、status(ok/partial/blocked/failed)、字符串列表 missing_reasons、UTC ISO observed_at；可保留 pages/覆盖摘要。无可用数据或空表不能被标为成功；blocked/failed 不调用业务 handle。partial 数据仍交业务处理且成功状态下调为 partial，已知字段保留。meta 原样放逐项 `read_meta`（空数据等契约修正除外），原因去重合并。异常只输出固定错误原因，绝不输出适配器异常文本。顶层来源仅标 provider，不声称 platform_verified。

core 过滤公共 data.history 中截止后观测、未来窗口和无效时间记录；全被排除时返回 history_unavailable/partial。**每个域/适配器仍必须验证自己的历史快照、后补值、窗口和字段时间，不能以当前值替代历史。** meta.observed_at 是本次读取观测时间，不必等于历史业务截止。分页、权限、隐私脱敏和精确历史完整度由适配器承担；core 不把空页解释为全量成功。

## 文件和验收边界

- cli.py：公共参数、执行前防护、只读数据接线、read_meta 和帮助。
- live_reads.py：固定来源路由、契约校验、空数据阻断和状态合并。
- test_live_reads.py：内存 mock 和临时文件回归；不导入真实适配器、不联网。
- README_live.md：本说明，未覆盖其他现有文档。

监工待执行：`python3.12 -m unittest core.test_live_reads core.test_round2_integration` 以及完整 `python3.12 -m unittest discover`。实现者未运行测试。旧脚本 347 文件审核、真实免费只读、实际平台权限/分页/隐私检查、其他包契约及生产行为均未在本补丁验证，不构成完整替代证据。生产写入继续禁止。
