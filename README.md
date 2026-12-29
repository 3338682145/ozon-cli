# Ozon CLI v2.2.3

Ozon Seller 与 Performance 的 Python 命令行工具。提供商品、订单、库存、价格、广告和促销查询，支持机器可读输出。部分命令可以修改店铺数据，执行前请核对店铺和操作范围。仓库不含店铺配置、运行数据或凭据。

## 快速开始

使用支持 zoneinfo 的现代 Python 环境。可先运行本地帮助和合成草稿校验，这两条命令无需连接店铺。

    python3 -B cli.py help --json
    python3 -B cli.py --machine listing validate --draft examples/draft.json --catalog examples/catalog.json

以下示例用 `ozon` 表示 CLI 入口。仓库中的 `./ozon` 启动器依赖预先配置的 macOS 和 MCP 虚拟环境。平台接口检查、在线查询、历史数据、Seller 报表、离线入库演练及运行版本安装分别依赖外部组件。请按功能准备相应环境。

## 程序调用

用 `ozon help --json` 读取当前版本的命令和 `command_details`。按命令键查访问类型、参数或用法、别名与限制。帮助与路由共用索引，仍由各命令校验实际参数和权限。看到命令不代表已获执行授权，尤其要区分本地结案、平台写入和已阻断操作。

    ozon --machine api check
    ozon --machine market search --query demo

`--machine` 输出一个版本 1 的 JSON 对象。只接受进程退出 0 且 `version=1`、`ok=true`、`complete=true`、`exit_code=0` 的完整结果。业务内容见 `data`，诊断用 `request_id`、`duration_ms`、`errors` 和 `diagnostics`。退出 1 表示执行失败或结果不完整，2 表示参数或请求被拒绝。预览、未执行、缺页和待核查均不能按成功导入。写入机器预览不签发确认令牌，也不占用目标。需要原有数组、快照或 FBO 导出及其标准错误清单时省略此选项。

### 开发版离线验证

在本目录使用 `./ozon` 运行工作树代码。以下命令无需店铺凭据。`api check` 核对本地 MCP 的 42 个方法，包含 FBS、退货枚举和只读的自动加入清单。`--against` 仅比较本地契约文件。

    ./ozon --machine api check
    ./ozon --machine api check PostingFbsList --against contracts.json
    ./ozon --machine listing validate --draft examples/draft.json --catalog examples/catalog.json

[合成草稿](examples/draft.json) 是单件商品，支持 `--draft -` 从标准输入读取。[目录样例](examples/catalog.json) 展示同类目、同类型的完整属性规则与同货号资质记录。实际使用时需提供已核实的完整快照，按样例字段严格匹配，字典值按 ID 核对。原始分页响应或投影结果不能用作目录。缺少证据、证据矛盾或有未核实项时退出非零，详见 `data.errors` 和 `data.unverified`。此命令不读店铺、不下载图片、不确认平台资质、不提交商品。通过仅表示输入通过本地规则。

[两店离线演练](offline_pilot/README.md) 用普通 Python 采集合成数据，调用现有 OzonData 导入临时库。包含进程中断、续采和去重测试，不依赖 DBOS，不注册调度。

### 机器诊断

优先读取 `errors[0].code`。诊断使用固定分类，不回显原始异常、凭据或子进程标准错误。

| 错误码 | 检查方向 |
|---|---|
| `mcp_launch_failed`、`mcp_disconnected`、`mcp_timeout`、`mcp_protocol_error` | 本地进程启动、连接、时限和协议 |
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

## 历史数据和经营证据

    ozon data sku --store demo --sku 123456
    ozon data coverage --store demo --sku 123456 --complete-days 7 --as-of 2026-12-27T04:51:00+08:00
    ozon ops daily --store demo --sku 123456
    ozon ops weekly --store demo
    ozon ops history --live ozondata --store demo --sku 123456 --from 2026-12-19 --to 2026-12-25 --as-of 2026-12-27T04:51:00+08:00
    ozon ops tasks --store demo --sku 123456
    ozon doctor --store demo --sku 123456 --complete-days 7

`data sku`、`stock`、`price`、`coverage` 和经营复盘共用 外部 OzonData 的只读查询。常规查询省略截止时记录本次决策时间，默认取完整日。显式历史回放指定带时区的截止时刻，精度到毫秒。核对 `status`、`coverage` 和 `gaps`，`partial` 可能退出 0，`no_data` 退出 4。缺失不能当零。

`ops daily`、`weekly`、`review` 省略 SKU 时按店铺 SKU 档案逐款取证，共用截止时刻。`ops tasks` 仅调用既有引擎的只读 inspect，不运行任务、不生成经营决定。`data health` 与 `ops health` 只检查本机入口，`doctor` 汇总契约与程序版本，指定店铺和 SKU 后才核实数据覆盖。

    ozon data observations --candidate --store demo --kind stock --sku 123456 --from 2026-12-19 --to 2026-12-25 --as-of 2026-12-27T04:51:00+08:00

观察行查询需要支持 `observations` 的 OzonData。支持 `order`、`ads`、`stock`、`price`，广告仅按计划查询，不接受 SKU。结果是独立的观察行数组，不并入历史销量。FBS 缺少创建日期时按处理日筛选，保留创建日期为空。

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

店铺别名由受信启动环境提供。CLI 不自动读取配置或切换账号。映射不含授权信息。Seller 后台另需同店有效登录，Seller API 和 Performance 各需自己的凭据。更换密钥后，已运行的 MCP 进程需重新连接。

市场与分析命令复用外部 Seller 组件，联网操作默认只预览。仅在已获准查询时显式传 `--allow-network`。漏斗另需确认该店铺页面已有报表权限，再传 `--confirm-report-access`。逐词统计用 `--snapshot 文件` 查已有快照，在线采集另需 `--collect`。CLI 不代登录、开通订阅或安装依赖。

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
3. 仅 `verified` 表示回读一致。异步任务、断连或回读不符可能返回 `unknown`，禁止重发。用 `write status --store demo --intent-id ID` 核查本地记录，有任务号再用 `listing status --store demo --task-id ID` 查询平台。广告可按返回的计划号核查。状态查询不会解除未知锁。

审计记录在当前用户的 `~/.ozon-cli-lite/guard.sqlite3`。不要删除或切换状态目录绕过待核查记录。独立主机或不同用户目录不共享锁。

### 异常结案

    ozon write inspect --store demo --intent-id ID
    ozon write resolve --store demo --intent-id ID

`inspect` 只读本机审计、回执和证据摘要。未结案时退出非零，保留核查信息。先独立核对平台记录、目标、时间和回执。仅凭当前值或缺少回执无法判定是否已执行。证据不足时保留待核查状态。

已获授权的操作员可在终端按 `confirmation_format` 手工输入结论、外部核查材料的 SHA-256 和本次快照摘要。工具核对摘要格式和本地状态，外部材料真实性由操作员核实。进行中的请求不能结案。结案后记录本机用户、时间、证据摘要和 `resolved_applied` 或 `resolved_not_applied`。这只表示人工结案，`platform_verified` 仍为假。旧令牌永久失效，后续操作必须重新预览和确认。

## 接口变化

方法仍可用但已标记弃用时，查看 `items` 中的 `status=deprecated`、`operation_id` 和 `deprecation_note`。仅有弃用预警时检查仍可通过。请在下线前核实替代方法和迁移时间，工具不会自动换路或授权。

本机 MCP 说明将旧报名接口停用日列为 2026-10-13。已移除旧授权，`promo join` 和 `promo update` 共用 `ActionsProductsUpdate`。报名前检查候选资格及是否已参加，调整前核实已有成员身份。仅在回执和成员回读均吻合时确认成功。

`ozon api check` 比较本机 MCP 实际描述和[已审核契约](contracts.json)，包括当前订单覆盖定义。单查可用 `ozon api check PostingFbsList`。失败时看 `errors` 的方法、原因和字段路径。兼容新增可选字段。方法缺失、身份或权限变化、新增必填、字段类型变化、响应结构或分页字段缺失会阻断相应调用。检查偏保守，已记录但业务未直接使用的字段被删除也可能触发复核。

检查通过只表示本机契约一致。线上版本、店铺权限、限流、实际返回内容和异步结果仍需分别验证。三个广告商品操作 AddProducts、UpdateProducts 和 DeleteProducts 在本机没有成功响应结构，只凭返回成功无法确认变更。

升级 MCP 后先执行检查，保留原基线。用 `api describe` 比对差异，在隔离环境调整映射和测试，再人工审核路由、权限及新基线。维护命令 `python3 -B contracts.py --snapshot` 仅向标准输出导出候选数据，不要重定向覆盖现有文件。涉及方法改名、换路径或权限变化时先审核 [方法定义](contracts.py)，禁止自动切换或自动授权。

[只读权限清单](permissions.json) 与契约分开管理。新增普通 Seller POST 查询需人工核准，且本机描述必须为 read、路径一致、无未处理参数。未建基线会显示 `baseline_pending`。GET 仅支持已验证的方法，不能按 HTTP 动词判定是否有副作用。

升级前在隔离的候选 MCP 环境导出快照，再用当前已审核 CLI 离线执行 `ozon api check --against candidate.json`。方向固定为本地基线到候选文件。单方法可用 `ozon api check PostingFbsList --against candidate.json`。新增方法或兼容变化可见，不自动授权。用同一文件复跑，再做禁网回归和实际安装版的 `ozon api check`。

## 复验

在隔离临时 HOME、禁网环境中用 MCP 虚拟环境的 Python 运行 `-B -m unittest discover`。所有写操作仅在合成服务中验证，未实店提交。未验证的范围包括真实写权限、平台对具体类目和广告策略的限制、异步最终生效时间与跨主机并发。第三方上传、历史归档和经营判断不在本项目。
