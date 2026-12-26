# rev70：本地归档路由增量

保留既有 wordstat/seerfar/wts → market_archive、cockpit → daily_archive。
新增固定白名单（不接受任意模块名）：

| 命令 | archive-kind | source | 适配包 |
|---|---|---|---|
| ops daily / ops weekly | workbook | 无新增要求 | workbook_archive |
| market search | ozon-market | 必须为单值 ozon-market | search_archive |

适配包接口保持 `adapt(command, merged)`，其中 merged 为扁平参数字典的副本；返回标准 growth data 对象。growth 不读取归档内部路径或 URL，不实现适配包自身的文件解析。缺包、非字典返回、命令与 kind 不匹配均报 ValueError。

示例（在项目根执行；路径应指向用户授权的本地归档）：

```text
python3.12 -m core ops daily --store demo --archive-kind workbook --snapshot /tmp/workbook.json --from 2026-12-20 --to 2026-12-20 --tz Europe/Moscow
python3.12 -m core ops weekly --store demo --archive-kind workbook --snapshot /tmp/workbook.json --from 2026-12-14 --to 2026-12-20 --tz Europe/Moscow
python3.12 -m core market search --store demo --archive-kind ozon-market --source ozon-market --query toy --snapshot /tmp/search.json
```

必须提供 snapshot；维持普通本地 JSON、至多20MB、禁止符号链接及符号链接祖先的检查。archive-kind 与 fixture/input/live/collect 按键是否存在互斥（即使值为空或 False），非空 data 也拒绝；检查发生在动态导入和适配器调用之前。旧路由和新路由共用此边界。不把归档或合成夹具标为平台实测。

## 回归与验收边界

`test_archive_route.py` 改用系统 `TemporaryDirectory()`，并 resolve 临时目录实际路径，避免 macOS `/var` 等系统别名触发符号链接检查；测试不再向源码树写临时归档。新增两类路由、来源/命令错配、混合输入在导入和加载前拒绝的合成回归，适配器全部为 Mock。

交由主代理运行：

```text
python3.12 -m unittest growth.test_archive_route
python3.12 -m unittest discover
```

本实现者无 shell，未运行测试或实际 CLI；实际适配包契约、真实归档解析及同输入只读对照仍须主代理验证。本轮未联网、未生产写入、未修改其他包。撤销代码增量不等于业务恢复；本轮没有业务写入需恢复。
