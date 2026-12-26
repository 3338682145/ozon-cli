# history_reads · 固定 Ozondata 本地只读适配

Python 3.12 标准库；新包，不改 core、growth 或其他并行包。导出 `COMMAND_SET` 和同步 `collect(command, options, row) -> (data, meta)`。没有 handle、写命令、数据库、采集器、凭据读取或联网后备。

## 命令与参数

白名单只包括实际可映射的三个读取动作：

| 命令 | growth 输入 | 替代范围 |
|---|---|---|
| `ops history` | `growth.history.records` | I04：按日已知经营事实；不是动作日志完整替代 |
| `ops daily` | 默认 `growth.ops_metrics.records` | I05：已有日指标，不补零、不外推 |
| `ops weekly` | 同上 | I05：逐日原值交给既有域处理，不自行计算跨 SKU 人数或利润 |

必填字符串：单店 `store`、单款 `sku`、含首尾业务日的 `from` / `to`（YYYY-MM-DD）、带时区 `as_of`。SKU 保留前导零。`options` 与 `row` 合并、行优先，内部键使用下划线。单值列表仅长度1有效。窗口最多3661天；未来 as_of 拒绝；尚未结束的业务日不纳入可见记录。

可选 `tz` 为 IANA 时区，默认 UTC。`ops daily/weekly` 支持 `include=history,ops_metrics,keywords` 任意非空子集，只输出选定来源；一次 Ozondata sku 读取返回复合快照，不能细分其本地文件读取。`ops history` 不支持 include，与既有 growth 验证契约一致。列表分页/导出留给现有域与 core，本适配器不会虚构平台页数。

禁止 apply、simulate、collect；禁止混用 fixture、source、snapshot；live 若提供只能是 ozondata。不能以 offer_id/product_id、batch/entity/group 筛选，因为源 schema 无对应映射证据，直接参数错误而非扩大查询。

**analytics 边界：** 词表可供经营组合的 `keywords` 来源消费，但不在白名单注册 `analytics search/keywords/funnel`。现有 growth 对独立 analytics 要求 shop_id/商品店铺归属及权限证据，而给定 Ozondata schema 只有 store/sku，无 shop_id、账号/订阅授权或完整分页证据。不能用用户输入的 shop_id 伪造来源事实。analytics 完整替代仍受阻；不提供永远 blocked 的占位白名单。ads、ledger/actions/playbook、batch/compare、inspect 也未注册，不把日汇总冒充其证据。

## 真实本地入口

core 应将 `--live ozondata` 经白名单分派到本包；本包未修改 core，因此 **端到端 live 接线未验证**。运行环境必须显式设置 `OZON_DATA_HOME` 为已有的绝对本地目录，不创建目录、不 ingest。

固定脚本位置为本项目同级 `Ozondata/ozon_data.py`，无自定义 executable/script 参数。执行前验证普通文件、非末级软链及 SHA256：

```
110d22ba9c40c4cfd02ef69d288425a92857b72216f0e7abab15af6f6e4caccb
```

唯一子进程 argv：

```
sys.executable -IB <固定脚本> sku ID --store S --from YYYY-MM-DD --to YYYY-MM-DD --as-of ISO-WITH-TZ --format json
```

不使用 shell；环境仅 `OZON_DATA_HOME`，不继承令牌、代理或 PATH；stdin/stderr 丢弃，超时30秒，非零退出不重试。仅解析至多20MB结果；注意目前使用 PIPE 捕获后检查大小，非流式内存硬上限。没有 ingest、报表创建、源刷新或网络调用代码。工具缺失、目录缺失、哈希变更、超时/错误、坏 JSON 均不回退到合成样例。子进程的原始诊断、命令路径不进入返回值。

运行示例（仅供监工获授权后执行，本轮未运行）：

```python
from history_reads import collect
row = {'store': 'demo', 'sku': '001', 'from': '2020-12-12',
       'to': '2020-12-21', 'as_of': '2020-12-21T10:00:00Z',
       'tz': 'UTC', 'include': 'history,keywords'}
data, meta = collect('ops daily', {'live': 'ozondata'}, row)
# core 使用原始 options/row 调 growth.handle(command, options, row, data)，另附 meta。
# 无本地目录、工具或历史时将明确 blocked/failed；不读取 example.json。
```

## 来源结构与回放

输入严格对应附件的 `query/coverage/daily/keywords/sources`，可含未使用的 `ads`。query 的 store、sku、from、to、asOf、format 必须与实际请求一致。data 是既有 growth 可消费的 products + growth 来源信封；products 只绑定本地查询 store/sku，不声称平台确权或另造 shop_id。

- `daily.businessDate`（或 date）为业务日，`present=true` 才是已知记录。businessWindow 必须恰好是请求 tz 下的该完整业务日。
- 同日所有 `sources.businessDate/observedAt` 的最晚时刻作为保守观测上界。没有证据则排除；任何贡献在截止后、或业务窗口结束晚于截止，整日排除。不能拿旧批次时间为后来补入的日汇总背书。无法精确识别 kind 关联时宁可少报，不选择性忽略后补来源。
- 保留 carts、currency、orders、pdp、revenue、views 原始数值/数字显示字符串，不加总、不变成浮点计算。缺值为 null，不补0。未知 ordersSemantics 自由文本不输出，显式 `orders_semantics_unmapped`；history[] 事件结构未提供，非空时报 `history_events_schema_unavailable`，不猜测动作事实或复制隐私文本。
- 日期型窗口的 to 按含首尾日期解释，时间戳型 to 按右开边界解释。keywords 使用自身 window/observedAt；截止后或未来窗口全部排除。不匹配请求窗口的历史词表可以在经营组合中作为已知独立来源保留，但 meta 明确 `keyword_window_mismatch`，不视为该期间完整词表。
- query -> word，保留 gmv/orders/position/searchUsers/viewConversion/viewUsers 和原显示数值；不推导新分母或把搜索成交当广告归因。保留不同词原文，不归一化合并；重复词失败。含路径分隔符、邮箱符号、控制字符的词不输出。源 note/path/locators/任意嵌套原文均不复制。
- rowCount 不是总词数/分页完成证据，所以关键词始终标 `keyword_pagination_unverified`，不伪造 pages=1/total_words。ads.daily 未映射，不宣称广告日报适配完成。

meta 必含 source、status、missing_reasons、observed_at（UTC ISO）、coverage、keyword_window。coverage 重算可见日、请求日及缺失日列表；任何缺天或词窗不匹配均 partial。没有选定来源的可见记录时 data={}、status=blocked。来源契约错误/子进程错误可为 failed。observed_at 在有记录时取来源最新可见观测；collected_at 是适配器采读时刻；无来源可用时 observed_at 仅表示诊断时刻。pages=null 表示无分页证据；platform_verified=false，network_requests=0 指本适配器无网络发送。

## 合成验收与未验项

`example.json` 是**合成工具输出**，不是 CLI fixture、不是平台实测，也绝不作为运行时后备。使用2020年而非附件未来日期，以满足禁止未来回放边界：12–21日十天中仅12、20日两天可见；18日截止后补入，23日未来窗口；词窗止于12日。测试 mock 唯一工具边界，不执行该脚本。

项目根可由监工统一执行：

```
python3.12 -m unittest history_reads.test_history_reads
python3.12 -m unittest discover
```

新增测试覆盖三个 ops 动词、2/10日、词窗差异、未来词窗、后补排除、零值/缺值、字段白名单、隐私路径剔除、单店/标识/时间/禁写参数、工具缺失/超时、SHA锁定、精确 argv/最小环境/无重试；另有可选既有 growth 消费回归。本轮无 shell，**未运行任何测试或真实读取**。

没有复扫347文件、没有读取两个旧仓、没有核验 rev25/272测试基线；不能据此宣称旧脚本全部替代。I04 动作事实、I05 批次/比较与整卡证据、独立 analytics 授权归属、完整词分页、广告、实际 CLI 接线及真实 Ozondata schema/时区表现均未验。生产写入始终禁止。

安装为项目内纯 Python 包，无外部依赖。撤销仅移除 history_reads 包并由集成人撤销对应路由（若以后添加）；没有业务恢复动作或生产状态变更。
