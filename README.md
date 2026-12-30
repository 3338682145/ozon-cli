# Ozon CLI v2.2.3

面向 Ozon Seller 和 Performance 的 Python 命令行工具。支持只读查询、上架预检、促销巡检和经人工确认的写入。仓库不含凭据、店铺配置或运行数据。

## 快速开始

使用 Python 3.11 或更新版本，系统需支持 POSIX 文件锁和时区数据库。源码目录中的以下命令无需店铺、Go 或 MCP。

    ./ozon --help
    python3 -B cli.py --machine listing validate --draft examples/draft.json --catalog examples/catalog.json
    python3 -B cli.py --machine api check --against contracts.json
    python3 -B -m unittest discover

如需独立安装，可在虚拟环境中运行 `python3 -m pip install .`，开发时也可以使用 `python3 -m pip install -e .`。安装后支持 `ozon`、`ozon-lite` 和 `python3 -m ozon_cli`。Python 调用方可使用 `from ozon_cli import run` 和 `run(["help", "--json"], capture_output=True, text=True)`。它返回子进程的 `CompletedProcess`。内部模块在独立解释器中运行，避免与调用方的同名模块冲突。示例和演练请从源码目录运行。

## 运行路径

仅从受信启动环境设置绝对路径。配置错误时直接失败。子进程继续使用独立的最小环境。源码启动器优先使用 `OZON_PYTHON_BIN`，其次使用已有 MCP 虚拟环境，最后尝试 PATH 中的 `python3`。pip 安装的命令直接使用安装环境的解释器。

| 变量 | 用途 |
|---|---|
| `OZON_MCP_BIN` | ozon-mcp 可执行文件。直连操作还需要当前 Python 环境可导入 MCP 的传输模块 |
| `OZON_DATA_BIN`、`OZON_DATA_DB` | ozondata 程序和数据根目录。数据根传给子进程的 `OZON_DATA_HOME`，不要填写 SQLite 文件路径 |
| `OZON_DATA_CANDIDATE_BIN`、`OZON_DATA_CANDIDATE_DB` | `--candidate` 专用程序和数据根。省略后者时取候选程序的上两级目录 |
| `OZON_SKU_TABLE` | 经过确认的 SKU 档案 |
| `OZON_OPS_ENGINE`、`OZON_OPS_DB` | Ops 引擎脚本和任务数据库文件 |
| `OZON_SELLER_PATH` | Seller 子进程专用搜索路径，冒号分隔可信绝对目录，默认 `/usr/bin:/bin` |

未指定时沿用 [兼容路径](runtime_config.py)。`release.py` 管理的运行副本仍固定受校验的外部依赖和随版文件，忽略这些开发路径覆盖，避免更换已核验的程序。旧 SKU 档案只接受原有固定摘要，其他档案需显式确认。

## 用当前 Chrome 登录读取 RU 自店报表

保持 Galley Bridge 在本机 18766 可用，并保留一个目标店铺的[销售漏斗页](https://seller.ozon.ru/app/analytics/graphs)。下例使用已配置的示例店铺 demo。

    OZON_CLI_STORE=demo ozon analytics search --store demo --complete-days 7 --allow-network --allow-browser

同样适用于 `analytics keywords --sku SKU --collect` 和已确认报表权限的 `analytics funnel --confirm-report-access`。缺少页面、匹配不唯一或店铺不符时停止。无需导出登录信息。省略 `--allow-browser` 沿用原路径。

    ozon help --json
    ozon api check
    ozon api describe ProductAPI_GetProductList

## 程序调用

用 `ozon help --json` 读取当前版本的命令和 `command_details`。按命令键查访问类型、参数或用法、别名与限制。帮助与路由共用索引，仍由各命令校验实际参数和权限。看到命令不代表已获执行授权，尤其要区分本地结案、平台写入和已阻断操作。

    ozon --machine api check
    ozon --machine market search --query demo

`--machine` 输出一个版本 1 的 JSON 对象。只接受进程退出 0 且 `version=1`、`ok=true`、`complete=true`、`exit_code=0` 的完整结果。业务内容见 `data`，诊断用 `request_id`、`duration_ms`、`errors` 和 `diagnostics`。退出 1 表示执行失败或结果不完整，2 表示参数或请求被拒绝。预览、未执行、缺页和待核查均不能按成功导入。写入机器预览不签发确认令牌，也不占用目标。需要原有数组、快照或 FBO 导出及其标准错误清单时省略此选项。

### 开发版离线验证

在本目录使用 `./ozon` 运行工作树代码。以下命令无需店铺凭据。`api check` 核对本地 MCP 的 44 个方法，包含 FBS、退货枚举和只读的自动加入清单。`--against` 仅比较本地契约文件。

    ./ozon --machine api check
    ./ozon --machine api check PostingFbsList --against contracts.json
    ./ozon --machine listing validate --draft examples/draft.json --catalog examples/catalog.json

[合成草稿](examples/draft.json) 是单件商品，支持 `--draft -` 从标准输入读取。[目录样例](examples/catalog.json) 展示同类目、同类型的完整属性规则与同货号资质记录。实际使用时需提供已核实的完整快照，按样例字段严格匹配，字典值按 ID 核对。原始分页响应或投影结果不能用作目录。缺少证据、证据矛盾或有未核实项时退出非零，详见 `data.errors` 和 `data.unverified`。此命令不读店铺、不下载图片、不确认平台资质、不提交商品。通过仅表示输入通过本地规则。

[两店离线演练](offline_pilot/README.md) 用普通 Python 采集合成数据，调用现有 OzonData 导入临时库。包含进程中断、续采和去重测试，不依赖 DBOS，不注册调度。

### 机器诊断

优先读取 `errors[0].code`。诊断使用固定分类，不回显原始异常、凭据或子进程标准错误。MCP 仅保留本次 RPC 末尾 4096 字节的标准错误用于故障分类，明确的超时和结构化拒绝优先。

| 错误码 | 检查方向 |
|---|---|
| `mcp_launch_failed`、`mcp_disconnected`、`mcp_timeout`、`mcp_protocol_error`、`mcp_certificate_error` | 本地进程启动、连接、时限、协议和证书校验 |
| `store_mismatch`、`authentication_failed`、`permission_denied` | 店铺绑定、明确的 401 或 403 |
| `contract_mismatch`、`pagination_incomplete` | 契约差异、页数或游标完整性 |
| `upstream_failed`、`incomplete_result` | 上游失败或证据不完整，查看业务结果中的缺口 |
| `write_unknown` | 保留意图 ID，核查原请求，禁止自动重发 |

## 查询一家店

由受信的启动环境注入 `OZON_CLI_STORE` 和同一店的 `OZON_CLIENT_ID`、`OZON_API_KEY`。广告另需同店的 `OZON_PERFORMANCE_CLIENT_ID`、`OZON_PERFORMANCE_CLIENT_SECRET`。店铺标识与凭据的对应关系由注入方保证。不要把密钥放进命令、输入文件或项目。以下示例假设已显式设置同名的 `OZON_DEFAULT_STORE`，否则加 `--store 店铺标识`。

    ozon product get --sku 123456 --full --json
    ozon price get --offer A001 --fields offer_id,price
    ozon stock get --input products.csv --fields offer_id,stock
    ozon ads stats --days 7
    ozon fbo list --status COMPLETED --limit 1 --json
    ozon order list --scheme fbs --days 7
    ozon api call ProductAPI_GetProductList --filter '{"visibility":"ALL"}' --limit 1

货号、SKU 和商品 ID 每批选一种。CSV 单列表头用 `offer`、`sku` 或 `product_id`。也可用 `--input -` 输入 CSV 或 JSON 数组。日期按莫斯科时间，最近 N 天包括今天，查完整日用 `--from` 和 `--to`。

业务查询在管道中输出 JSON。退出码 1 时保留已有结果，查看 `errors` 和 `meta.next_cursor`。订单与送仓单默认最多查 20 页，显式 `--limit` 只查一页，搭配 `--all` 可继续自动翻页。使用 `--cursor` 从有效游标续查。退出码 2 表示输入或配置需要检查。

通用调用只读，默认返回一页原始 JSON。复杂请求用 `--body 文件` 或 `--body -`。有明确分页规则的方法支持 `--all --max-pages 20`。达到上限后先看 `complete` 和 `meta.resumable`，仅当可续查时使用 `meta.next_params`。广告日报和已核准的 GET 使用 MCP 底层客户端传递查询参数。广告计划的路径参数必须是正整数。

    ozon api call GetProductsV2 --campaignId 123 --page 1 --pageSize 20
    ozon api call ProductAPI_GetProductList --filter '{"visibility":"ALL"}' --all --max-pages 2

## 送仓、发运、退货与应计

    ozon supply export --store demo --live seller --supply-id 123
    ozon order list --store demo --live seller --scheme fbo --complete-days 7 --tz Europe/Moscow --limit 100 --max-pages 20
    ozon return list --store demo --live seller --offer-id A001
    ozon return reconcile --store demo --live seller --include posting-lines
    ozon finance accruals --store demo --live seller --complete-days 3

`supply export` 不指定单号时遍历 11 种状态。标准输出只在完整时生成一个 `fbo-supply.v1` 对象，标准错误单独给出清单。上游不完整或店铺不符退出 3，参数错误退出 2。调用方须先检查退出码和清单再导入。CLI 不写库。`fbo list` 仍查送仓单，销售发运请用 `order list --scheme fbo`。原 `fbo export` 与 `order export` 使用销售发运查询。

`--days N` 含当天，`--complete-days N` 截至昨天，二者与显式日期区间互斥。广告日报和按日应计使用莫斯科日历。商品、库存和价格的 `show` 可代替 `get`，`--offer-id` 可代替 `--offer`。订单、广告日报、库存、价格 JSON 含结束时刻 `capturedAt`。取部分字段、按状态或商品筛选订单、从游标续查订单时 `meta.projected=true`，不得当作完整快照导入。

查询的 `complete` 只描述本次请求的覆盖情况。Go 导入还要检查来源标识、日期、指标类型及嵌套商品身份。只有点击量的广告行、缺少货号的库存行或不符合价格类型要求的行可能被拒收。不要为通过导入补零、改币种或拼接不同批次。

退货按来源标识核对，发运行证据不足会标缺口，不能据此确认退款、签收或再次可售。退货日期与商品 ID 筛选缺少可靠依据时会报告不完整。`finance transactions` 展示按日应计的兼容视图，不能用于确认现金到账。

### 按包裹交叉核对应计和 FBS 错误指数

    printf '%s' '{"posting_numbers":["TEST-1"]}' | ozon --machine api call GetFinanceAccrualPostings --store demo --body -
    printf '%s' '{"filter":{"date_from":"2025-01-01T00:00:00Z","date_to":"2025-01-31T23:59:59Z","posting_numbers":["TEST-1"]},"limit":100}' | ozon --machine api call RatingAPI_ListFBSRatingIndexPostingsV1 --store demo --body -

按包裹查应计时传 1–200 个不同的发运单号。返回的包裹集合须与请求一致。保留金额字符串、币种和符号。缺少 SKU 的费用只能归到包裹。订单级收单费可能仅出现在按日应计，缺行不能当作零。用日期、单号、费用类型、币种和有符号金额逐笔对照，保留重复行的次数，两个来源只记一次。

FBS 错误指数查询要求带时区的起止时间和 1–1000 的整数 `limit`。如需限定包裹，传 1–1000 个不同的单号。仅此方法的 `data.errors` 是业务记录，外层 `errors` 仍表示 CLI 失败。指数中的收费信息只供核对，不能叠加扣减。两种查询均使用单页模式。遇到 `has_next=true` 时机器模式返回不完整，保留原始页。保持筛选和页大小不变，将 `data.cursor` 放入下一次请求的顶层 `cursor`，检查游标无重复并读到 `has_next=false`。末页成功只说明当前请求完成。

## 历史数据和经营证据

    ozon data sku --store demo --sku 123456
    ozon data coverage --store demo --sku 123456 --complete-days 7 --as-of 2026-12-27T04:51:00+08:00
    ozon ops daily --store demo --sku 123456
    ozon ops weekly --store demo
    ozon ops history --live ozondata --store demo --sku 123456 --from 2026-12-19 --to 2026-12-25 --as-of 2026-12-27T04:51:00+08:00
    ozon ops tasks --store demo --sku 123456
    ozon doctor --store demo --sku 123456 --complete-days 7

`data sku`、`stock`、`price`、`coverage` 和经营复盘共用 [Go 试点](../Ozondata/PILOT.md) 的只读查询。常规查询省略截止时记录本次决策时间，默认取完整日。显式历史回放指定带时区的截止时刻，精度到毫秒。核对 `status`、`coverage` 和 `gaps`，`partial` 可能退出 0，`no_data` 退出 4。缺失不能当零。

`ops daily`、`weekly`、`review` 省略 SKU 时按[本店档案](../OzonOps/operations/sku.md)逐款取证，共用截止时刻。`ops tasks` 仅调用既有引擎的只读 inspect，不运行任务、不生成经营决定。`data health` 与 `ops health` 只检查本机入口，`doctor` 汇总契约与程序版本，指定店铺和 SKU 后才核实数据覆盖。

    ozon data observations --candidate --store demo --kind stock --sku 123456 --from 2026-12-19 --to 2026-12-25 --as-of 2026-12-27T04:51:00+08:00

观察行查询需要支持 `observations` 的 Go 版本。程序默认使用 `~/work/ozon-runtime/data/bin/ozondata`，数据根为 `~/Data/Ozon/databases/ozondata`。显式 `--candidate` 才使用 `~/Data/ozon-replay/cli-candidate` 及其中的 bin/ozondata。缺失时直接报错。支持 `order`、`ads`、`stock`、`price`，广告仅按计划查询，不接受 SKU。结果是独立的观察行数组，不并入历史销量。FBS 缺少创建日期时按处理日筛选，保留创建日期为空。

### 审核整店商品范围

开发版默认读 `~/Workspace/OzonOps/operations/sku.md`，安装版只读本版本的 `deps/ops/operations/sku.md`。更新源档案不会自动修改已安装版本。预览从相同路径读取，不查询平台或写回文件。

1. 在隔离工作副本整理待审核档案，保留店铺行与三列表头。换版时先在副本移除上次的独立 `SKU-ROSTER` 声明，再修改连续的商品行。不要在在用档案中临时撤销声明。核对新增、移除和换绑的每一款。
2. 用开发版预览待审副本。以下示例中 `REVIEW_HOME` 指向已准备好的临时目录，副本位于 `$REVIEW_HOME/Workspace/OzonOps/operations/sku.md`。先在原环境确定两个绝对路径，再仅为预览进程切换 HOME。单独切换工作目录仍会读取原 HOME 的档案。版本和 UTC 生效时间由负责人确定。

       PY="$HOME/work/ozon-mcp/.venv/bin/python"
       CLI="$HOME/Workspace/ozon-cli/history.py"
       HOME="${REVIEW_HOME:?需指定临时目录绝对路径}" "$PY" -B "$CLI" --preview-roster --store demo --version audit-2 --effective 2026-01-10T00:00:00Z

3. 预览生成数量与摘要。建议行中的 `confirmed=no` 不生效。负责人核完店铺、完整的 SKU 与货号配对、版本和时点后，才可将该行末尾改为 `confirmed=yes`，作为唯一独立声明放在店铺行下方。身份或生效信息调整后重新预览。仅改备注无需重算。摘要用于发现误改，不能证明审批人身份。
4. 在隔离环境用 `doctor --store demo --sku 101` 核对 `sku_roster`，再用同店 `ops daily` 核对 `roster`、逐款结果和截止时间。核查失败、缺数据和部分成功分别记录。正式替换与发布另行批准。

原试点六款仅在店铺和全部身份匹配原始指纹且无声明时兼容，标记 `legacy_unconfirmed`，历史成员范围仍有不确定性。新档案按确认的生效时间限制整店回放。更早的时点需使用当时留存的可信版本，或明确指定 SKU 单独核证，不能从现行清单推断当时的商品范围。货号冲突时检查失败项，禁止据此归属经营结果。

### 观察行分页与错误

`data observations` 传 `--limit 1..500` 或 `--cursor TOKEN` 返回 v2 分页对象。按 `next_cursor` 继续，保持其他条件不变。机器模式下有下一页会返回非零，仍可从 `data` 读取当前页和游标。未带分页参数时自动合并为旧数组，超过 16 MiB 请分页面读取。`empty` 表示已采集但没有匹配记录，`not_collected` 缺少采集证据，`uninitialized` 表示表未就绪。后两种均非成功，禁止补零。

程序按 `errors[].code` 处理历史查询失败。CLI 在错误产生处给出分类，机器封装不解析人类诊断文案。`history_timeout` 表示超时，`history_unsupported` 表示版本不支持，`history_output_limit` 表示输出超限，`history_query_failed` 表示查询或响应校验失败，`usage_error` 表示参数错误。诊断不回显子进程原始错误。旧 Go 对单条观察超限仅返回通用 invalid_request，适配器仍按该版完整错误对象识别此特例。

**空数据边界**　仅在 Go 有明确证据时接受 `empty`。目前 CLI 的空广告响应仍会标记不完整，空库存的商品字段也可能使 Go 拒绝登记空采集。合成空快照通过只证明读取端能区分这些状态。

## Seller 受管入口

    ozon market search --query 'набор отверток' --pages 1
    ozon market offers --sku 123456
    ozon market keywords --store demo --query 'набор отверток' --pages 1
    ozon analytics search --store demo --complete-days 7

受信环境可提供非秘密映射 `OZON_CLI_STORES`，例如 `{"demo":{"aliases":["shop"],"account":"example","shop_id":"123","host":"ru"}}`。示例仅演示格式。显式别名解析成规范店名，`OZON_CLI_STORE` 仍须匹配。Seller 账号和店铺 ID 必须按已授权身份提供，不从店名推算。

本机已核验的别名保存在用户私有的 `~/.config/ozon-cli/stores.json`。在受信启动环境中将该文件的 JSON 内容传给 `OZON_CLI_STORES`，将规范店名传给 `OZON_CLI_STORE`。CLI 不自动读取配置或切换账号。映射不含授权信息。Seller 后台另需同店有效登录，Seller API 和 Performance 各需自己的凭据。更换密钥后，已运行的 MCP 进程需重新连接。

市场与分析命令复用[受管技能](../ozon-seller/README.md)，联网操作默认只预览。仅在已获准查询时显式传 `--allow-network`。漏斗另需确认该店铺页面已有报表权限，再传 `--confirm-report-access`。逐词统计用 `--snapshot 文件` 查已有快照，在线采集另需 `--collect`。CLI 不代登录、开通订阅或安装依赖。

`market wts` 查询会使用浏览器，须另行明确允许 `--allow-browser`。上游报告失败页时会保留可用行并标记不完整。市场关键词、评论与问答只在本次的临时目录接收结果。自店报表须指定已映射店铺。要按决策截止查逐词报告，请使用本地快照并指定 `--as-of`。

请求窗口的日期约定不保证平台按同一时区统计。请查看上游的 `time_zone` 和 `time_zone_note`，空值或缺失表示未核实。漏斗中的 `totals_scope` 和 `row_scope` 区分全店总计和逐款行，独立买家不能跨款相加。查看搜索数据时保留 `search_attribution` 和 `ranking`，避免把统计排名当实时自然位或把搜索数据当广告归因。

## 预览与核查

以下是演示参数。预览会查询店铺当前状态并创建本地确认记录，不向平台提交变更。写命令必须明确指定店铺。试用时保持生产开关关闭。

    ozon price set --store demo --product-id 7 --price 100.00 --currency RUB
    ozon stock set --store demo --product-id 7 --warehouse-id 8 --quantity 10
    ozon ads budget --store demo --campaign-id 9 --daily-budget 1000
    ozon listing archive --store demo --product-id 7
    ozon image main --store demo --offer A001 --image https://cdn.example.org/main.jpg
    ozon promo join --store demo --action-id 9 --product-id 7 --price 89.25 --currency RUB

| 业务 | 查询 | 变更与约束 |
|---|---|---|
| 价格与库存 | price get、stock get、warehouse list、stock warehouse | price set 指明币种，stock set 指明仓库和非负数量 |
| CPC 广告 | ads list、products、objects、stats | create、add、remove、bid、budget、activate、deactivate。金额按卢布输入，自动策略按周预算，手动 TARGET_BIDS 按日预算 |
| 商品 | product get、listing status、listing validate（离线） | listing create、update、archive、restore。创建和更新需要完整参数，尺寸用毫米，重量用克。属性文件为属性数组 |
| 图片 | image list | main 选现有图，reorder 传全部原图的新顺序，replace 传全部目标图。重复传 --image，首张为主图。仅接受 HTTPS 地址 |
| 平台活动 | promo list、candidates、members、audit | join、update。候选和成员查询在安装的 MCP 中被分类为 write，仅专用列表调用允许访问这两个固定查询，通用入口拒绝 |

### 单店促销巡检

    ./ozon --machine promo audit --store demo --action-id 9

这条只读命令需要已绑定的店铺和真实活动 ID。按 `scope` 区分当前成员、候选商品和指定日期的自动加入清单。自动加入开关单独从价格接口读取。候选资格或开关开启均不能证明已排期，排期也不能保证最终加入。`action_price_delta` 为同币种活动价减商品价。缺页、重复商品、成员数冲突、价格或开关缺失时查看 `errors` 与 `unverified`。每个列表最多 20 页，每页 100 条，自动加入最多查 20 个日期、合计 2,000 条。巡检与上架预检均不接受 `--apply`。

### 写入前后的核对

广告单品出价会核对整组 SKU 和出价。新品首次设置正库存须同时有商品无库存记录及仓库明确空终页的证据。图片单项仅报 `pics_http_error` 时允许预览整组替换，仍须确认和回读。描述属性 4191 接受换行，CRLF 统一为 LF。

**活动报名和调整可能改写商品卡限价**，即使已有限价也可能被覆盖。超过部分活动上限可能导致退出。确认前核对活动规则、价格和币种。

`promo leave` 已阻断。普通活动退出旧接口已过停用日期，v2 删除接口只适用于促销码。当前本机文档对其他活动退出所需的价格方向给出相互矛盾的说明，工具不会代改价格。请在卖家后台核实活动类型和退出规则。

1. 核对店铺、目标、现值与变更。预览返回的 `confirmation` 仅供本次人工确认，30 分钟有效。禁止存入日志、直接管道自动确认或与他人共享。
2. 只有另行获准生产操作后，才可使用写开关 `OZON_LITE_ENABLE_WRITES=1`。执行时原命令加 `--apply`，从标准输入单行提供确认短语。账号、命令、目标或已绑定的前态改变会使确认失效。令牌在提交前原子消费，提交路径关闭重试。
3. 建卡、更新商品和传图仅提交一次。收到匹配的无错误 `pending` 任务后，最多再等 1、2、4 秒各查询一次，不含请求本身耗时。等待期间记录 `waiting` 审计事件并保持写锁。
4. 仅 `verified` 表示回读一致。异步任务、断连或回读不符可能返回 `unknown`，禁止重发。用 `write status --store demo --intent-id ID` 核查本地记录，有任务号再用 `listing status --store demo --task-id ID` 查询平台。广告可按返回的计划号核查。状态查询不会解除未知锁。

审计记录在当前用户的 `~/.ozon-cli-lite/guard.sqlite3`。不要删除或切换状态目录绕过待核查记录。独立主机或不同用户目录不共享锁。

### 异常结案

    ozon write inspect --store demo --intent-id ID
    ozon write resolve --store demo --intent-id ID

`inspect` 只读本机审计、回执和证据摘要。未结案时退出非零，保留核查信息。先独立核对平台记录、目标、时间和回执。仅凭当前值或缺少回执无法判定是否已执行。证据不足时保留待核查状态。

已获授权的操作员可在终端按 `confirmation_format` 手工输入结论、外部核查材料的 SHA-256 和本次快照摘要。工具核对摘要格式和本地状态，外部材料真实性由操作员核实。进行中的请求不能结案。结案后记录本机用户、时间、证据摘要和 `resolved_applied` 或 `resolved_not_applied`。这只表示人工结案，`platform_verified` 仍为假。旧令牌永久失效，后续操作必须重新预览和确认。

## 接口变化

### 查找受影响的脚本

从源码目录运行。第一条只读本机 MCP 的方法描述，不查店铺。后两条直接比较本地文件，不启动 MCP。把 `contracts.json` 换成待验的 v1 快照即可检查上游变化。

    ./ozon doctor --contracts --text
    ./ozon doctor --contracts --against contracts.json --json
    ./ozon --machine doctor --contracts --against contracts.json

默认输出 JSON。查看 `mcp.changes`，机器模式查看 `data.mcp.changes`。每条差异包含方法、基线路径、请求或响应范围、字段、是否阻断、消费脚本及其命令、采集接口编号和 Workflow。改名按删除旧字段和增加新字段分别报告。类型变更只展示类型名，不展示样例、凭据或候选约束值。联合类型在 JSON 中保留数组，文本示例为 `integer -> integer | null`。

| 结果 | 如何判断 |
|---|---|
| `removed_fields`、`type_changed`、`new_required_params` | 查 `consumers`。例如删除 `result[].attributes[].id` 命中 `listing.py`，而 `result[].id` 类型改变也命中 `business.py`。新增必填参数影响该方法的全部调用方。 |
| `unsupported_parameter` | 新增参数超出网关支持范围。即便是可选的请求头、无法绑定的路径参数，或与请求体或路径参数重名的查询参数，也会阻断对应方法。 |
| `review_required`、`review_operations` | 新声明的可选字段或新增必填响应字段命中已登记的业务依赖时，报告 `previously_unverified_field_added`，文本标注 `[REVIEW]`。查看该条的 `consumers`、命令和 Workflow。仅有此类提示时仍退出 0。 |
| `affected_scripts`、`affected_commands` | 汇总阻断项的直接依赖。强依赖、条件读取、请求字段和整方法影响分别标为 `required`、`optional`、`request`、`operation`。 |
| `blocked_operations`、`affected_workflows` | 以严格契约为准。即使没有脚本直接读取被删字段，原有闸门仍会阻断该方法。Workflow 按方法关联，不代表每个工作流都消费了该字段。 |
| `unavailable_operations` | 缺少可信描述或无法生成差异。仅候选快照明确缺少方法时报告 `operation_removed`。 |
| `unverified_operations` | 基线无法证明的字段、兼容别名或无响应结构的 `*`。这些是已知覆盖缺口，单独列出，不代表本次发生变化。 |

送仓明细方法 `SupplyOrderBundle` 依赖已审核的 `safety_reason`。新版 v1 快照只保留这条已知判定依据，未识别的说明不原样输出。旧快照缺少该项时报告 `permission_changed` 并阻断送仓明细。请从本机 MCP 重新导出候选快照，核对后再使用。

退出 0 表示本轮检查通过，允许兼容的可选新增。退出 1 表示不兼容或检查未完成，退出 2 表示参数有误。自动化调用必须先检查退出码。诊断不改基线、不授权、不触发采集。保持普通 `doctor` 与 `api check` 的原有用途。

### 维护字段和 Workflow 对照

[lineage.json](lineage.json) 按 44 个 operation_id 登记脚本、命令、请求字段和 HTTP 200 响应字段。仅透传的通用调用没有固定字段依赖。网关对广告日报、送仓、建卡有专门的参数处理。专用送仓查询要求根级必填集合完全一致，详细诊断也会阻断必填项变成可选的情况。订单列表当前发送 `filter.status`，基线声明 `filter.statuses`，尚需核验。广告日报的基线只有 `contentType`，不能据此确认报表行。每个具名的 `unverified_fields` 条目都要在消费脚本下登记到 `unverified_request_fields` 或 `unverified_response_fields`。例如 `accruals[].posting.products[].quantity` 和 `returns[].type` 由 `records.py` 读取。上游开始声明字段时，先核实实际返回，再人工迁移到已确认字段。变更适配器时同步更新血缘，并执行以下检查。第二条仅在另有 Workflow 清单时使用。

    python3 -B check_lineage.py
    python3 -B check_lineage.py --workflow ../ozon-workflow/API-MAPPING.md

检查器核对方法、路由、已声明字段、脚本存在性和业务源码中的方法名常量。动态分发、间接调用和字段语义仍需人工核对，运行 CLI 无需 Workflow 仓库。2026-12-29 的清单中，73 个采集接口有 28 个已有入口，其中 25 个通用只读、3 个专用读取。其余 14 个 CLI 契约没有采集编号。50 号广告日报按方法关联，契约路径以 `/daily` 结尾，网关请求追加 `/json`。

| 核对项 | 当前覆盖和缺口 |
|---|---|
| [送仓 PR #3](https://github.com/3338682145/ozon-cli/pull/3) · WF13 · 40–42 | 已合并的 PR 覆盖只读查询。当前版本用 `fbo list` 查摘要、`supply export` 导出，父单详情每批最多 50，按子单逐包每页最多 100，重复 SKU 需一致。父单字段是 `orders[].order_id` 和 `orders[].state`。旧 PR 的 `supply items` 和 `supply list --with-items` 不能直接用于当前版本。导出不完整时不提供完整数量，也不证明已入库。 |
| A1 · WF11 · 51 | 现有 50 是计划日报，缺按 SKU 的 CPC 明细。 |
| A2 · WF03、WF04 · 16 | 缺店铺汇总与 SKU 漏斗，需分别核对分页与访客去重。 |
| A3 · WF06、WF15 · 31、32 | 缺 FBO 分仓库存和可售风险，现有 FBS 分仓不能替代。 |

Workflow 建议中的 45 个待接接口未加入授权或基线。A5 属于已有 56 号退货查询的增强，日期回补和状态追踪仍需另验。

### 审核与升级

方法仍可用但已标记弃用时，查看 `items` 中的 `status=deprecated`、`operation_id` 和 `deprecation_note`。仅有弃用预警时检查仍可通过。请在下线前核实替代方法和迁移时间，工具不会自动换路或授权。

本机 MCP 说明将旧报名接口停用日列为 2026-10-13。已移除旧授权，`promo join` 和 `promo update` 共用 `ActionsProductsUpdate`。报名前检查候选资格及是否已参加，调整前核实已有成员身份。仅在回执和成员回读均吻合时确认成功。

`ozon api check` 比较本机 MCP 实际描述和[已审核契约](contracts.json)，包括当前订单覆盖定义。单查可用 `ozon api check PostingFbsList`。失败时看 `errors` 的方法、原因和字段路径。兼容新增可选字段。方法缺失、身份或权限变化、新增必填、字段类型变化、响应结构或分页字段缺失会阻断相应调用。检查偏保守，已记录但业务未直接使用的字段被删除也可能触发复核。

检查通过只表示本机契约一致。线上版本、店铺权限、限流、实际返回内容和异步结果仍需分别验证。三个广告商品操作 AddProducts、UpdateProducts 和 DeleteProducts 在本机没有成功响应结构，只凭返回成功无法确认变更。

升级 MCP 后先执行检查，保留原基线。用 `api describe` 比对差异，在隔离环境调整映射和测试，再人工审核路由、权限及新基线。维护命令 `~/work/ozon-mcp/.venv/bin/python -B contracts.py --snapshot` 仅向标准输出导出候选数据，不要重定向覆盖现有文件。涉及方法改名、换路径或权限变化时先审核 [方法定义](contracts.py)，禁止自动切换或自动授权。

[只读权限清单](permissions.json) 与契约分开管理。新增普通 Seller POST 查询需人工核准，且本机描述必须为 read、路径一致、无未处理参数。未建基线会显示 `baseline_pending`。GET 仅支持已验证的方法，不能按 HTTP 动词判定是否有副作用。

升级前在隔离的候选 MCP 环境导出快照，再用当前已审核 CLI 离线执行 `ozon api check --against candidate.json`。方向固定为本地基线到候选文件。单方法可用 `ozon api check PostingFbsList --against candidate.json`。新增方法或兼容变化可见，不自动授权。用同一文件复跑，再做禁网回归和实际安装版的 `ozon api check`。

## 运行副本与回退

以下只在已有的独立演练目录执行。`ROOT` 必须是空的临时目录或既有演练根，`VERSION` 为新版本名，`PREVIOUS` 为其中已经核验过的旧版本名。使用实际运行账户的 HOME 和 MCP Python。不要把演练根指向正式目录。

    cd ~/Workspace/ozon-cli
    PY="$HOME/work/ozon-mcp/.venv/bin/python"
    "$PY" -B release.py install --root "$ROOT" --version "$VERSION" --source "$PWD" --ops "$HOME/Workspace/OzonOps" --seller "$HOME/Workspace/ozon-seller" --no-activate
    "$PY" -B release.py verify --directory "$ROOT/releases/$VERSION"
    "$ROOT/releases/$VERSION/ozon" api check
    "$PY" -B release.py rollback --root "$ROOT" --version "$VERSION"
    "$PY" -B release.py list --root "$ROOT"
    "$PY" -B release.py rollback --root "$ROOT" --version "$PREVIOUS"

`rollback` 选择已安装并通过校验的版本，原子替换 `current`。省略 `--no-activate` 会在安装后直接切换。发布包含 CLI、Ops 引擎和 SKU 档案、Seller 源文件与入口，固定外部 Go、MCP、Python 和 Seller 环境的版本及指纹。清单在每版的 `release.json`。不复制业务库、登录状态或确认库。回退前外部依赖也要与目标版本匹配。没有该清单的旧 v2 不适用此回退命令，保留原入口和旧交接流程。

完整校验在安装、切换、显式验证和安装版诊断时进行。普通调用不逐个校验依赖文件。执行 `ozon doctor --store demo --sku 123456` 前先配置受信店铺映射与 `OZON_CLI_STORE`。查看 `checks` 的各项状态和 `observation_tables.kinds`。未指定范围的 `not_checked` 不能当作通过。仅查 MCP 时可用 `ozon doctor --contracts`。

默认诊断按莫斯科时区查最近七个完整日的订单和广告，库存与价格额外查截止当日已采集的快照。显式传入 `--complete-days` 时四类都限定为完整日。实际窗口见 `checks.observation_tables.windows`。基础检查通过时，历史覆盖仍可能是 `partial`，应按商品检查缺口。观测表单独查询，不会自动补齐历史汇总。

## 复验

在隔离临时 HOME、禁网环境中运行 `python3 -B -m unittest discover`。默认通过测试替身验证导入契约。真实 OzonData 另按[两店演练](offline_pilot/README.md)复验。所有写操作仅在合成服务中验证，未实店提交。未验证的范围包括真实写权限、平台对具体类目和广告策略的限制、异步最终生效时间与跨主机并发。第三方上传、历史归档和经营判断不在本项目。详见 [v2 验收记录](../archive/2026-12-29/ozon-cli-lite/.project/tasks/v2/STATE.md) 和 [v1 真实只读记录](../archive/2026-12-29/ozon-cli-lite/.project/tasks/v1/STATE.md)。版本切换与回退见[交接记录](.project/tasks/promote-v2/STATE.md)。
