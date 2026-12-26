# catalog · B01–B05 / C01–C06

Python 3.12 标准库。`catalog.__init__` 导出 `COMMANDS` 与同步 `handle(command, options, row, data)`。无网络、凭据、生产开关、发送器、共享缓存或持久状态。行参数覆盖全局参数；所有对象标识必须为字符串，保留前导零。本模块不导入其他业务包。

**交付状态：已写实现、合成样例和 unittest；未运行测试。** 平台实际只读和生产写入均未验证。没有访问 TASK 所列原仓及 MCP，所以本交付不是原脚本逐文件替代证明，也不是平台 API 兼容性证明。无快照时明确 blocked/partial/pending，不将夹具称为平台实测。

## 接口与安全边界

- R 为本地只读/校验；P 只有预览；W 默认且始终只返回预览，由 core/safety 另行处理批准和显式模拟。
- W 有变更时返回 `status=preview, before, after, impact, request`，`request` 是一个确定性业务请求，不是任意 API JSON 透传。无变化 `skipped`。没有自动批准、重试、上传、任务创建或执行。
- `request` 是本地业务意图，不声称已验证的 HTTP 请求；未来真实适配器必须由安全层重新校验及单发。本包绝不能被当成真实执行器。
- `listing update` 请求只携带内容，不携带库存、价格、原始错误、观测或版本字段；预览的 before/after 可以保留完整快照。依赖中保留版本与观测时间，重新校验由安全层负责。
- `listing relist` **只预览创建新商品这一动作**，旧商品保持不变。归档旧卡必须另外执行 `listing archive` 并独立确认。无删卡、自动改号或补库存。
- `product rename-offer` 是 P，`request.executable=false`；即使带确认也不可升级权限。R/P 携带 `apply` 会抛 ValueError。
- `handle` 不处理批准令牌、有效期、文件导出、去重、CSV/JSONL、退出码或实际模拟发送。这些属于 core/safety。W 上的 apply 仍只返回预览，安全层应拒绝未显式 simulate 的 apply。
- 本模块不自动写出计划、待办或快照，不向 fixture 写回。参数及文件格式错误抛 ValueError，业务证据不足返回结构化缺口。

## 入口与文件

从项目根（由 core 注册本包）执行，例如：

```text
python3.12 -m core product show --store demo --sku 001 --fields base,attrs,description,stocks --fixture catalog/example_fixture.json
python3.12 -m core category values --category-id toys --type-id toy --attribute-id color --language ru --fixture catalog/example_fixture.json
python3.12 -m core listing validate --store demo --draft catalog/example_draft.json --fixture catalog/example_fixture.json
python3.12 -m core listing update --store demo --offer-id demo-a --mode attributes --patch catalog/example_patch.json --fixture catalog/example_fixture.json --out plan.json
python3.12 -m core listing verify --store demo --sku 001 --task-id task-a --plan plan.json --timeout 10 --interval 5 --fixture catalog/example_fixture.json
python3.12 -m core listing verify --store demo --sku 001 --task-id task-a --plan plan.json --timeout 30 --interval 5 --fixture catalog/example_fixture.json
python3.12 -m unittest discover
```

这些是待监工运行的检查命令，不是已执行证据。示例 `--out plan.json` 是否位于当前允许的写入目录由调用方约束；本包只读取选项指定的 JSON。

随附文件：

- `example_fixture.json`：虚构玩具/服饰、同名跨店、属性、类目、混合任务回执、延迟回读。
- `example_draft.json`：商品事实来源、mm/g 单位、资质证据引用、新货号与试单批次。
- `example_patch.json`：只改标题，包含连续空白以演示规范化。
- `example_expected.json`：显式核验目标字段，可配合 `--task-id task-a --sku 001 --expected ...`。
- `test_catalog.py`：临时目录内写 JSON 文件，直接调用同步契约。测试代码覆盖每个注册动词；尚未执行。

## 参数约定

表中只列业务参数；`fixture/input/out/format/state-dir/plan/apply/confirm-stdin/simulate` 等公共选项由 core 接收。`plan` 在核验时作为 JSON 文件读取，不当作已授权证明。

| 类型 | 规则 |
|---|---|
| 店铺与标识 | `store, sku, offer-id, product-id` 单值字符串，不能重复成列表；非 category 命令必填 store；目标商品至少一个标识，多个必须同时匹配同店唯一对象。批量/重复 store 请由 core 拆行。 |
| 列表 | `fields, members, clear-fields` 接受逗号分隔字符串或重复参数列表，保持顺序去重，拒绝空项。members 的元素仅为本店 SKU。 |
| 分页 | `limit` 正整数，默认 100，上限 10000；`max-pages` 默认 1，上限 1000；`cursor` 非负整数偏移，默认 0，不得超出快照长度。报告本地页数、总量依据、下一游标、截断原因；不是平台游标。 |
| 文件 | `draft, patch, base-snapshot, assets, evidence, baseline, expected, plan` 是 UTF-8 JSON 文件路径，顶层对象，不接受内联 JSON/URL/不存在文件。无读写副作用。 |
| 时间 | `timeout` 整数秒 0..86400，默认 180；`interval` 整数秒 1..3600，默认 10。本地回放不 sleep、不请求；interval 记录调用者意图，不模拟实际轮询调度。 |
| 数值 | 重量必须 g、长宽高必须 mm，数值为正有限十进制字符串或 JSON 数值。本模块不计算金额，原币种和金额字符串原样返回。 |
| 默认 | 非文中列出的参数无业务默认值；title/description 等字符串不自动规范化写入；不推断商品承诺。 |

## 命令逐动词说明与替代关系

来源列仅基于 TASK 的需求族；未读取引用路径，不能宣称已复用原实现。每个动词实际入口都是注册表对应二词命令。

| ID / 来源族 | 动词 | 参数、结果、限制 |
|---|---|---|
| B01 / sku_stats、dump_products、ozon-sku | `product resolve` | store + 至少一种标识；返回三标识映射，歧义、错配及归属不明阻断。跨店不合并。 |
| B01 | `product list` | store；可选 visibility/category-id/分页；仅在 data.products 内筛选，未提供源 blocked，空列表与缺源不同。 |
| B02 / goods_ledger、check_result | `product show` | 标识；fields 默认 base,attrs,description,media,prices,stocks,model,status。字段独立合并，一源失败不丢其他。description 同时给顶层、4191、有效值、23171。材质只保留实际类目原属性，无统一猜测。 |
| B03 / attr_fill、prepare-category-schema | `category tree` | 可选 category-id 与 language；返回扁平层级节点并保留 parent_id；指定节点包括全部后代；支持分页。 |
| B03 | `category search` | text 必填；可选 category-id/language；对本地 name 大小写无关子串匹配。 |
| B03 | `category attributes` | category-id/type-id 必填，language 可选；返回原必填、单位、组合/字典元数据，分页。 |
| B03 | `category values` | 上述参数 + attribute-id；可选 text；只查询精确类目类型内的属性字典，非本类目属性 blocked。 |
| B04 / content_rating、unsellable_triage | `product rating` | 标识；返回评分和原分母/尺度、观测，缺数据 partial；不推断评分。 |
| B04 | `product errors` | 标识；返回平台原错误；保留审核、文档待核、价格隔离、库存、可见性，不自动重推。 |
| B04 | `product sellability` | 标识；可选 warehouse-id，按仓只读 sellability_by_warehouse；缺仓不借商品级值。 |
| B05 / model-images/finish | `product rename-offer` | offer-id/new-offer-id 必填；同店冲突阻断；列旧新映射、台账人工复核；P 无执行入口。 |
| C01 / borrow、build_listing_prep、gate_spu_dedup | `listing prepare` | draft 必填；category-id/type-id 可由草稿提供但不得冲突；可选 source-sku/assets/evidence；列事实、单位、必填、字典、品牌、重复货号、资质缺口；不生成猜测承诺。 |
| C01 | `listing validate` | 与 prepare 同一严格本地检查，返回 valid 和逐项原因；不修正草稿，不联网。 |
| C02 / launch_listings、build_payload | `listing create` | draft/stage 必填；stage=single/canary/rest；rest 必须同 batch 已核实试单证据；只预览单商品创建，不夹库存价格。预览 task_id=null，不伪造任务号。 |
| C02 | `listing borrow` | 同 create，另必填 source-sku；校验同店来源，列来源与目标差异，保持来源引用；不自动复制竞品事实。 |
| C03 / content-update、listing-optimize、SEO | `listing update` | patch + mode=attributes/full；目标标识必填；完整替换必须 base-snapshot，逐字段严格比对当前快照；内容未改字段保留；清空需要 clear-fields。属性补丁按 id 合并并按本类目字典核验。 |
| C04 / archive_products、relist_p17 | `listing archive` | 标识/reason 必填；只预览 visibility=archived，已归档 skipped。 |
| C04 | `listing restore` | 标识/reason 必填；只预览 visibility=visible，已可见 skipped。 |
| C04 | `listing relist` | 标识/reason/draft/new-offer-id 必填；新货号必须一致且无冲突；只创建新卡，旧卡独立留存，列未执行步骤。 |
| C05 / variant-merge、split_choc_cards、jellyfish-merge | `variant inspect` | members 必填；逐成员返回标识和 model_info；无 model_info 为 partial。 |
| C05 | `variant merge` | 至少两个不同成员，aspect/target-model 必填；核同类目、类型、品牌及区分值；精确类目规则才允许 9048；完整店铺快照并枚举相关整卡成员，否则阻断。 |
| C05 | `variant split` | members/aspect 必填；同样校验；只预览明确成员脱离 model，split 不借 target-model 隐式合并。 |
| C06 / poll_attrs、verify_merge、check_result | `listing status` | task-id 或 plan 必填；可选目标标识/expected/baseline；每行匹配原回执，混合任务需指定行标识或可展开的计划。受理不等于生效。 |
| C06 | `listing verify` | 同 status；有 expected/计划目标时按请求字段核验，而非对比整个 stale 快照；本地观测在 timeout 内按 observed_at 取末条。 |
| C06 | `listing diff` | 同 verify；返回 baseline/expected/actual、差异与规范化证据。缺目标或回读 pending，不补零，不把超时当失败。 |

`prepare/validate`、`status/verify/diff` 分别共享检查/核验引擎，但均为注册的独立命令，不是通用请求透传。

## fixture 数据协议

`data` 就是 core 加载的 `--fixture` 整个对象。默认 `{}`。所有快照都由用户另行从授权只读工具导出，本包不内置真实适配入口，不访问外部库。

- `products`: 对象列表；每项含字符串 `store/sku/offer_id/product_id` 及 title/category_id/type_id/brand。允许缺部分标识但 resolve 标记 partial。其他键为 attrs（推荐 id->原值字典；查询也支持平台 `[{id,values}]`）、description/media/prices/stocks/model_info/status/rating/errors/sellability、sellability_by_warehouse、moderation/documents/price_quarantine/visibility/version/observed_at。
- `source_errors`: 商品项内按字段存原因，例如 `{"stocks":"timeout"}`。仍保留该字段已知值，并将商品详情标为 partial。
- `categories`: 扁平节点列表 `category_id,parent_id,name,language`，支持空快照。
- `category_schemas`: 列表，精确 `category_id/type_id/language` 标识；可有 observed_at、certificate_required、attributes。attributes 原样保留 required/dictionary/unit/complex_id 及其他元数据；values 为 `[{id,value}]`。字典校验不向其他类目搜索。若同类目类型多语言而调用未选语言导致不唯一，会列 schema_unavailable。
- `variant_rule`: schema 内对象，`aspects:["color"]`，可含 attribute_id；若为 9048，必须 `attribute_9048_applicable:true`。商品 `variant_values` 必须含对应区分属性。
- `products_complete:true`: 调用者对合成/导出店铺商品快照完整性的明示；没有该标志时合拆卡预览阻断。本地标志不能替代真实平台完整性验证。
- 草稿：见 example_draft.json。source 必须是对象且含非空 facts；evidence 是资质引用，不能证明资质真实/有效。未知草稿字段阻断，以防夹带价格库存或其他副作用。create_payload 会剔除来源/证据/批次元数据，但保留在预览依赖。
- 补丁：对象键限 title,description,tags,rich,dimensions,weight,attrs（或 attributes 二者择一）；不支持改标识/品牌/类目/库存/价格。属性更新要求当前 attrs 和补丁均为字典；清空属性值需 `--clear-fields attrs`，未给的属性保留。其他清空需对应字段名。嵌套 attrs 的显式 null 会保留为 null 目标，不自动删除键。
- `canary_verifications`: `{store,batch,verified:true,evidence:{...}}` 列表；只有同店同批且证据非空才放行 rest 预览。试单与余批仍独立计划/确认。
- `listing_tasks`: `[{store,task_id,items:[{sku,offer_id,product_id,state,errors}]}]`。每条 item 须包含核验用的全部标识，禁止按数组位置关联。state 示例 accepted/reviewing/rejected/completed/failed；回执原样保留。task-id 单独对应多条且无对象标识时 blocked，避免默选首条。
- `listing_observations`: `[{store,sku,offer_id,product_id,task_id,elapsed_seconds,observed_at,actual:{...}}]`。actual 必须含目标要求的标识和业务字段，observed_at 为带时区 RFC3339，elapsed_seconds 为有限非负秒数。显式 timeout 截断只读本地回放，不等待、不造回读、不刷新源。
- `plan`: 读取本模块单预览或 core 的 `{items:[预览]}`（亦接受 plans 列表）。按店铺与标识选择。核验计划只提取真正请求字段，排除 version/observed_at 等元数据。合拆计划含数组目标，须逐成员使用 `--task-id --expected` 独立提供 model_info 核验目标，不自动猜测平台回读结构。
- `expected/baseline`: 商品 JSON 对象；expected 只给需要验证的字段即可，dict 为递归子集比较，数组按顺序精确比较。可直接指定 attrs/media/model_info，因此覆盖标题、描述、标签、富内容、属性、媒体和变体回读，不以导入任务成功代替生效。
- `history`: 遵守公共 observed_at 约定，但本包未提供历史回放命令；不会以当前 products 伪造过去值。

### 核验状态

先关联逐项回执，拒绝/明确失败为 failed；无目标或回读为 pending；目标匹配为 effective，只有机械规范化为 normalized（status=ok）。只认可 **Unicode NFC + 连续空白折叠** 的标题规范化，保留期望与原回读及证明；不认可大小写、标点、词序、截断或改词。审核中/已受理未匹配，或业务值仍等于 baseline，列 pending_effect。已完成但真实不同为 partial / actual_difference。超时从不直接推导 failed。

## 测试与验收缺口

`test_catalog.py` 为每个动词编写了成功/缺源或参数反例，并覆盖：三标识与前导零、跨店与乱序输入、字段缺源仍保留已知值、玩具/服饰、类目外字典、改号 P 拦截、试单门禁、完整快照漂移、显式清空、属性合并、合拆 9048 适用性、整卡影响扩大拒绝、混合回执关联、标题规范化/实际差异、延迟回读与预览计划到核验。使用临时目录及合成文件；一个测试拦截 socket，证明调用路径不应发送。**上述是测试意图，不是运行结果。**

| 验收层 | 状态 |
|---|---|
| 独立包 unittest | 已编写，未运行；等待统一 `python3.12 -m unittest discover` |
| core CLI 帮助/文件/CSV/去重/错误码 | 未验证，依赖其他包集成 |
| B02 → C03 → C06 纯本地链 | 已编写测试，未运行；本模块不模拟受理 |
| safety 模拟受理、单发、并发、崩溃恢复 | 本包不实现、不声明通过，交 safety/core 集成验收 |
| 真实只读权限/API 版本/套餐/限流/分页 | 缺授权来源与适配器，未验证；本地分页不能替代平台分页 |
| 生产写入 | 禁用且未验证；只有业务意图，无真实端点/发送器 |
| 原仓逐文件复扫与替代证据 | 未授权访问、未实施；本文件来源仅为 TASK 引用 |

额外缺口：品牌真实性、完整类目联合/组合约束、资质有效期及来源事实可信度不能由非空字段证明；媒体/富内容的格式与授权需要专属媒体模块/平台 schema。full 模式只覆盖本模块内容字段，不等同于已验证的 Ozon 全量导入格式。当前属性更新要求规范 attrs 对象，平台列表型属性需调用者先提供授权的规范化快照；不擅自转换字典语义。没有实际实时轮询/有界网络退避，仅有有界本地观测回放。生产前必须补全这些前置验证，不能将本地 preview 当作可直接发送的生产请求。

安装：无需安装第三方依赖；由根 core 导入 catalog。代码撤销可移除本包新增文件并取消根注册。业务恢复不等于撤销代码，本包从未执行平台操作；未来恢复旧值必须另建计划和批准。
