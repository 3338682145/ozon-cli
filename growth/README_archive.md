# growth 本地归档接线（rev70）

本页补充既有 README，不替代原快照功能。归档仅作本地数据：不联网、不读取凭据、不访问归档内 URL/路径，不创建采集或生产请求。离线结果不等于平台实测。

## 明确入口

仅以下命令注册三个新参数：

| 命令 | --archive-kind | 适配包根函数 |
|---|---|---|
| market search / product | wordstat、seerfar、wts | market_archive.adapt(command, merged) |
| ops daily / weekly | cockpit | daily_archive.adapt(command, merged) |

* `--archive-kind`：必填单字符串，白名单，不允许模块路径。
* `--snapshot PATH`：必填本地 JSON 普通文件，最多 20,000,000 字节；拒绝文件及祖先符号链接、特殊文件。适配器仍须安全打开文件并在读取时执行大小限制，防止校验与读取之间的文件替换。
* `--archive-store STRING`：可选原归档店铺选择器；不替代必填 `--store`，不推断归属。
* `--observed-at RFC3339`：可选带时区观测证据；不是业务发生日期、统计期或自动补齐历史的许可。

禁止与 `--fixture`、`--input`、`--live`、`--collect` 混合（即使传假值）；直接调用 handle 时也拒绝非空外部 data。其他命令及孤立 archive-store/observed-at 均拒绝。未指定这些参数时保留既有 snapshot 行为。

service 在 `_load` 之前选择包根 adapt，传入下划线键的平铺 options/row 合并副本；返回标准 growth data 字典。随后移除 snapshot、fixture 和三个新参数，交既有域校验与筛选。归档文件不交 `_load` 再读。适配包缺失、非法结果或异常不能回退为普通快照成功。

market 仍要求 `--source`，search 要求 `--query`，product 要求 `--target-sku`；原店铺、query、target_sku 和 source 筛选均保留。筛选后无记录标 partial / archive_no_matching_records，不宣称成功。经营汇总仍要求 from/to；历史 as-of 仍排除截止后观测与窗口，没有日期证据不猜日期、不补零。

## 适配器数据与来源责任

包根 adapt 必须返回标准 `data.growth.<source>` envelope，记录店铺与筛选字段。来源包括 market_search、market_product、ops_metrics；保留 provenance 中的内容 sha256 摘要、原始分母、完整度、观测时刻与缺口，不把路径、URL、凭据或任意原始字段透传为来源。缺值为 null/缺口，不填零。growth 保留来源摘要并继续计算窗口覆盖；本次接线不实现或冒充上述两个适配包。

## 从项目根调用

使用已获授权、脱敏的真实本地导出（文件结构以相应适配包 README 为准）：

```sh
python3.12 -m core market search --store demo --archive-kind wordstat --snapshot local-wordstat.json --source wordstat --query toy
python3.12 -m core market product --store demo --archive-kind seerfar --snapshot local-seerfar.json --source seerfar --target-sku 001
python3.12 -m core ops daily --store demo --archive-kind cockpit --snapshot local-cockpit.json --from 2026-12-20 --to 2026-12-20 --tz UTC
python3.12 -m unittest growth.test_archive_route
python3.12 -m unittest discover
```

测试文件 `test_archive_route.py` 内含可运行的合成包根 adapt mock 示例，覆盖白名单映射、参数传递、无二次外部读取、互斥、源/词/商品筛选、无日期历史、文件限制及缺失适配器。不会导入或运行真实业务适配器。

验收状态：本实现者无 shell，未执行测试。主代理须执行入口回归、检查两个真实适配包的文件安全/脱敏/摘要/完整度契约，并用授权免费只读归档实测。未核验真实导出结构、实际 source 标识或生产数据。不可据合成测试声称完成旧脚本替代。
