# search_archive · Agent 74/75 本地去重搜索归档

Python 3.12 标准库。包根提供 `adapt(command, merged) -> growth data dict`，仅支持 `market search`、`archive_kind=ozon-market`、`source=ozon-market`。不注册独立业务命令，不联网、不读凭据、不执行文件内容、不访问其中的 URL/路径，不写共享状态。

## 输入与保留规则

`snapshot` 必填：至多 20,000,000 字节的 UTF-8 JSON 普通文件；根数组，每行非空字符串 `query`。精确原词必须唯一，重复词拒绝，避免擅自合并冲突。拒绝重复 JSON 键、非有限数值、符号链接（包括祖先目录）、特殊文件、父目录跳转和 URL。使用目录描述符与 NOFOLLOW 打开，读取时再次限制字节数。

`store` 必填非空字符串，是调用者指定的本地路由上下文，**不是自店归属或自店指标证据**。可选 `archive_store` 只能与 store 相同，不能作为归档本身的归属证明。`query` 必填，精确匹配，不裁空格、不改大小写或语言。`observed_at` 可选，带时区时间，仅标为调用者提供的观测时刻，不推定统计期或文件创建时间。fixture/input/live/collect 禁止混用，apply 拒绝。

仅保留七个业务字段：`query, add_to_cart, avg_price, client_count, conversion_to_cart, items_views, sellers_count`，另加固定来源 `source=ozon-market` 与供 growth 筛选的本地 `store` 路由字段。指标接受原始字符串、数字或 null；缺字段保持不存在，null 保持 null，不补零、不解析显示字符串、不换算百分比。不推测自然排名、广告位、自店成交或分母关系。未知额外字段全部丢弃；不会从归档透传路径、令牌、买家信息等额外字段。白名单字段自身应由调用方提供脱敏市场数据。

输出在 `growth.market_search`，含 records、原始行数 total、observed_at 与 provenance。provenance 记录原始文件 SHA-256、筛选前行数、匹配行数、缺字段、原分母解释和缺口，不输出文件路径。SHA-256 仅追溯输入，不证明真实性。没有服务端分页证据，pages 为 null；total 为本地归档行数，非市场规模。归档无统计期、地区和市场覆盖证据，所以 complete 始终为 false，经 growth 返回 partial；无匹配也明确列缺口，不能声称成功空查询。传入 from/to 或 as-of 时，不造日期补过 growth 的窗口/历史校验。

## 运行示例与接线边界

从项目根直接运行（无需改其他包）：

```sh
python3.12 -c 'import json; from search_archive import adapt; print(json.dumps(adapt("market search", dict(archive_kind="ozon-market", source="ozon-market", store="demo", query="пример", snapshot="search_archive/example.json")), ensure_ascii=False))'
python3.12 -m unittest search_archive.test_search_archive
```

目标 CLI（需主代理在 growth 白名单接线后验证）：

```sh
python3.12 -m core market search --store demo --archive-kind ozon-market --source ozon-market --query пример --snapshot search_archive/example.json
```

主代理应在 `growth.archive_route.KINDS` 添加 `ozon-market: search_archive`，并仅在 `COMMAND_KINDS['market search']` 添加 `ozon-market`，同步帮助。现有 service 在 _load 前调用路由并移除 snapshot/fixture/archive 参数的契约可直接复用。本包未跨目录修改这些文件，当前附件白名单尚无此来源，故不声称 CLI 已可用。

## 替代与验收

替代范围：Agent 旧脚本 74/75 已去重结果 JSON 的离线读取、原词筛选和来源追溯（I03 search），不替代原脚本联网采集、市场全量覆盖或自店分析。example.json 全为合成数据，不是平台实测。

test_search_archive.py 覆盖原值/空缺、精确匹配、无匹配、重复词、JSON 形状/重复键/非有限数、时间、参数互斥、错店、符号链接/祖先链接/目录/FIFO、大小限制及参数不变性。未运行测试；由主代理统一执行。真实免费只读对照、CLI 接线回归及旧脚本同输入对照未验证。没有生产执行能力。撤销仅移除本包及主代理另行增加的路由项，无业务恢复动作。
