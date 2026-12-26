# core

## 收尾联调（离线，未运行验收）

请在项目根目录（不是 core 目录）运行 `python3.12 -m core --help` 和
`python3.12 -m unittest discover`。新增回归见 `core/test_final_integration.py`。

`api call --source mcp --store demo` 仅放行到 `api.handle`；四个精确 Seller
只读方法/路径配对由 API 模块验证，禁止把 POST 当作写入或只读的推断依据。
只有 `product show / resolve` 使用 collect 和 normalize。MCP 必须显式命令行
单店授权，不接受行级开启，不混用夹具、历史、样例或其他来源。
R/P 禁止 apply；W 仍只预览，显式 simulate、plan 和 confirm-stdin 才交安全层，
不存在真实发送入口。本模块不读取凭据、不联网、不访问生产。

新增端到端回归从 catalog/example_fixture.json 与 example_patch.json 读取合成数据，
覆盖库存缺失但保留商品详情、attributes 修改预览、模拟授权单次执行与重复消费拒绝、
从预览文件延迟核验 normalized。此测试使用显式 safety 测试替身，仅证明 CLI 编排；
真实 safety 签发、持久化意图、并发及恢复协议仍须由安全模块测试和监工统一验收。
API 测试使用临时 Swagger 和 mock readonly_mcp，均不是平台实测。
 · 公共入口与离线集成

版本 0.1.0；Python 3.12 标准库。此目录本身是 `core` 包，勿再套一层目录。

**代码与测试已写入，但本实现者没有 shell，未运行任何测试。** 所有例子均为合成数据；没有访问参考仓、平台、凭据、现有配置、共享数据库或网络。没有执行任务附件中的示例。

## 使用、检查与撤销

从包含 core、safety、api、catalog、media、trade、orders、growth、finance 的项目根运行，无需安装或付费依赖：

```text
python3.12 -m core --help
python3.12 -m core product --help
python3.12 -m core product show --help
python3.12 -m core product show --store demo --sku 001 --fixture core/examples/fixture.json
python3.12 -m core product show --store demo --input core/examples/mixed.csv --fixture core/examples/fixture.json --format json --out result.json
python3.12 -m unittest discover
```

商品命令是否存在、夹具是否足够，以 catalog 实际注册表与 README 为准。这里的夹具只采用共同的 products/history 结构，不承诺覆盖别包所有源键。未安装模块不伪造命令：帮助列缺口，调用未注册命令退出 2。无需复制为 `ozon` 可执行文件；若监工另提供启动脚本，应只转发到 `core.main()`。

撤销代码：删除本包或替换这些文件，不改其他包。core 不创建状态目录、后台任务、数据库或共享缓存。显式 `--out` 文件由用户自行删除；模拟状态的清理按 safety 文档处理。代码回退不等于业务恢复；本包没有生产写入入口，恢复旧值也不能通过此包绕过新预览和授权。

## 归属与来源

实现依据：TASK 的公共入口、Q8/Q9/Q13、批次与输出契约，以及并行开发契约 v1。需求中的仓库路径仅作替代关系参考，未读取或复扫，不能提供原仓脚本内容摘要、完整替代率或平台实测证据。

core 只负责注册、参数、文件、行级分派、精确去重、同标识写冲突、窗口边界、结构化导出和安全拦截；不实现 B–K 业务，不提供通用 JSON 网络调用。API 权限、商品归属、多种标识是否同一对象、分页、回读、货币精度、选源、新鲜度和业务覆盖由对应 handle 实现。core 不用当前商品快照填历史，不补零、不重算利润，不把夹具标成平台实测。

## 模块集成契约

固定导入顺序：api、catalog、media、trade、orders、growth、finance。每包导出：

```python
COMMANDS = {
    "product show": {
        "id": "B02", "mode": "R", "help": "商品详情，例如 --sku 001",
        "options": ["fields"]
    }
}
def handle(command, options, row, data):
    return {"status": "partial", "source": [],
            "missing_reasons": ["product_snapshot_missing"]}
```

上述是接口说明而非 core 的商品实现。注册表重复或未知权限等级拒绝。导入依赖缺失、无有效契约的包出现在帮助缺口，不启用替代发送路径。包导入本身必须无副作用。

* command 必须是规范的二词字符串；只支持 R/P/W。
* options 是完整的全局参数 dict；下划线键。重复参数保留列表，开关 True，其余 CLI 值保留字符串；模块专用选项的类型和互斥由模块校验。仅注册选项及公共参数可进 CLI/行输入，禁止任意透传。
* row 是合并后单行，行值优先。重复 store 展开分店，重复商品标识仍为列表，由模块解析，core 不做笛卡尔积。原 row_id 和标识覆盖业务返回的对应字段，防止乱序关联。
* data 是 fixture 完整对象（若使用全局 as-of，仅共同 history 列表会被过滤）。默认 `{}`；没有来源时模块必须明确返回缺口。core 不凭空把缺来源变为成功。
* 返回 JSON 可序列化 dict，status 属于 ok/preview/partial/blocked/pending/failed/skipped。模块 raise ValueError 变为逐行 parameter_error，保留其他行；非预期异常只输出类型，不输出异常正文。
* W 的 preview 必须含 before/after/impact/request；request 为一个非空业务请求 dict。W 返回 ok 属契约错误。对象级成员完整性、无变化、依赖、版本与单动作检查属业务模块及 safety。

## 公共参数

公共参数均放在二词命令后；支持 `--name value`、`--name=value`，不支持短参数、额外位置参数、`--yes`、环境自动批准或命令行凭据。

| 参数 | 类型/默认值/语义 |
|---|---|
| `--help` | 开关；总帮助、域帮助、命令帮助 |
| `--fixture` | 本地 UTF-8 JSON 对象路径；默认空对象，不联网 |
| `--input` | .json 对象/数组、.jsonl 每非空行一个对象、.csv 带表头；无则单行 |
| `--store` | 非空字符串，可重复；读命令分店；W 必须明确且全批一次一店 |
| `--sku --offer-id --product-id` | 非空字符串，可重复；保留前导零，JSON 数字标识拒绝，不猜标识关联 |
| `--from --to` | YYYY-MM-DD 成对，含首尾业务日；默认未指定 |
| `--tz` | IANA 时区，默认 UTC；缺操作系统时区数据时报参数错误，不安装 tzdata |
| `--as-of` | 带时区 RFC3339；默认无截止。业务历史回放必须由业务模块要求此项 |
| `--baseline-from --baseline-to` | 对照日，成对，边界规则同上 |
| `--include` | 可重复来源字符串，原样传入 handle；不主动收集任何来源 |
| `--limit --max-pages` | 正整数字符串；默认由模块决定，不在 core 假装分页完成 |
| `--cursor` | 原始字符串；由模块处理分页、重复游标、限流及截断原因 |
| `--timeout --interval` | 有限正秒数字符串；core 不轮询、不重试，由只读业务轮询使用 |
| `--format` | json（默认）/jsonl/csv |
| `--out` | 本地文件；默认 stdout；父目录必须已存在；不能覆盖 input/fixture/plan 或安全状态树 |
| `--state-dir` | 本地路径，默认 `.ozon-cli-state`；Path 传给 safety，core 不创建或写入 |
| `--plan` | 文件路径，原样传模块/安全层；也支持只读 diff/verify，core 不解释业务计划 |
| `--apply --simulate --confirm-stdin` | 开关；仅 W 可执行模拟，三者及已有 plan 文件必须同时满足 |

模块专用开关未跟值时传 True；模块必须拒绝本应带值的参数缺值。所有公共非开关必须带值，除标识/store/include 外公共参数不得重复。业务行中数值选项可用 JSON 数值，但是否接受由模块决定；共同分页限制要求字符串，与 CLI 保持一致。JSON 非整数数值按原十进制词法读为字符串，避免隐式二进制舍入，金额计算仍由业务工具负责。

行禁止覆盖 apply/simulate/confirm-stdin/plan/input/fixture/state-dir/out/format/help，以及私有下划线键；授权、计划、文件和输出参数只能全局提供。CSV 空字符串是显式空值，不悄悄继承全局值。CSV 列数不符、重复表头、JSONL 坏行是文件级参数错误，不执行整文件；合法文件中的标识/动作参数错误逐行保留。JSONL 空行忽略，空输入返回 partial/empty_input。

## 去重、冲突与行状态

完全重复定义为合并后业务行字段完全相同，排除 row_id 与控制参数；列表顺序和字符串保持原样。只调用一次，重复项仍在 items 内为 skipped，含 duplicate_of、duplicate_index。原始 row_id 不强制唯一，duplicate_index 可消歧，跨店不去重。

W 同店同一类型标识出现不同业务参数时标记 conflicting_rows，整个批次不得进入 safety；跨店 W 全批 blocked。core 不用标题或货号猜 sku/offer_id/product_id 等价，不重建商品索引；跨类型标识冲突、权限和归属由业务模块识别。R 允许同对象不同字段的独立查询，不将其当写冲突。

顶层结构包含 status、command、version、mode、items、source、window、observed_at、complete。业务来源、覆盖、新鲜度、单位、原分母、下一步等字段原样保留在逐行结果。顶层 observed_at 是 CLI 出结果时刻，不是平台观测时间。complete 只表示返回状态完整性，**不表示生产验收或来源完整**；来源覆盖以模块字段为准。安全处理另保留 previews。

状态优先级：blocked > pending > failed > partial > preview > ok；skipped 不降低成功。退出码 0 成功/预览，2 参数或本地文件错误（包括行级 ValueError，安全拦截仍优先），3 安全拦截，4 部分/缺依赖，5 待核，6 已知失败。默认结构化结果走 stdout，参数/文件诊断走 stderr；业务异常不打印敏感正文。

JSON 导出是完整 envelope。JSONL 每行、CSV 每条记录带 envelope（CSV 对嵌套字段使用 JSON 字符串），不会丢掉动作和窗口上下文；单元格不作 Excel 公式改写以保持原值，**不要直接在会执行公式的电子表格软件中打开不可信数据**。结果导出可由 json/csv 读取，但不是可直接执行的输入/授权文件；转换为输入前显式抽取支持的行字段。空结果也导出一条 envelope 记录。

## 时间窗与历史

共同时间窗用当地午夜到末日次日午夜，转换为 UTC `[start_inclusive, end_exclusive)`；保留业务日含首尾约定，不把 DST 日写死为 24 小时。core 不替业务源选择发生时间、统计时间字段或丢弃日期范围外的未知结构记录。

全局 as-of 对共同 `data.history` 数组执行保守筛选：缺 observed_at、晚于截止观测、或已识别统计窗终点晚于截止者排除。识别窗终点为 window.end_exclusive / window.end / window_end / end_at，均须带时区 RFC3339。记录排除原因，空历史明确 history_unavailable。未知领域日期键、后补值语义、各源日期窗口、行级不同 as-of 由业务模块按 row 再校验；不能把当前 products 或非 history 源当历史。全局截止筛选是整个夹具的上限，行级截止应不晚于它；需要不同回放截止应分开调用，避免用已裁剪夹具补回后观测记录。

## safety 接口与权限边界

全部唯一 W 行都成功 preview（或明确 skipped）后，调用一次：

```text
safety.run(command, options, rows, plans, state_dir)
```

rows/plans 只含需要处理的唯一 preview，按同序对齐；plans 是业务 handle 返回的预览 dict，state_dir 是 Path。安全层返回顶层 dict，必须有合法 status 和 items；items 必须与传入 rows 一一同序等长，各含合法 status。core 将原身份加回，合并重复 skipped 行，使最终 items 保持输入顺序。安全返回非法或抛异常一律 blocked，不重试、不替换提供方。

即使无 apply，也调用 safety 以便安全层生成/校验本地计划。若 safety 不可用，允许导出未经授权的业务预览，并显式 safety_available=false 和缺口；有 apply 则 blocked。此降级预览不构成安全验证通过。

本版本没有真实传输。无 simulate 的 apply 在 handle 前拒绝；R/P apply 或 confirm-stdin 在 handle 前拒绝。有效模拟仍需已有 plan 和 confirm-stdin，确认读取、凭证、摘要绑定、生产禁用开关、30 分钟、单发、原子消费、恢复与日志完全归 safety；core 不读取 stdin、不接受确认内容、不创建任何安全状态。core 不能代 safety 声称已证明一次发送。模块 handle 本身必须遵守无副作用预览契约。

## 测试与验收缺口

`test_cli.py` 使用 unittest、临时目录、合成注册表和模拟 safety；包含实际 `python -m core` 子进程的新目录测试，不导入生产工具。覆盖帮助、分店、字符串标识、三种输入、行优先、重复、乱序、参数错误、文件错误、导出、覆盖保留、截止过滤、DST、退出码、写权限、冲突、模拟交接和安全失败关闭。

待监工执行并记录实际结果：

* Python 3.12 从项目根 unittest discover；IANA 时区数据库可用性。
* 各包真实 COMMANDS/options/handle 导入、源键、文件参数、领域历史窗口与选源语义的契合。
* safety.run 等长同序返回约定、计划落盘/读取、确认输入及并发恢复。若 safety 实现采用不同返回结构，应由监工协调契约，禁止猜测结果关联。
* B02 → C03 → 模拟受理 → C06 → I06，以及各业务动词、异步/分页/限流/崩溃边界由对应包与统一验收补证。
* 两个原仓复扫、逐动作替代证据、MCP 版本与套餐、授权实际只读、生产写入、外部适配器、单发边界计数全部未验证。离线入口测试不能代替平台实测或完整替代证明。
