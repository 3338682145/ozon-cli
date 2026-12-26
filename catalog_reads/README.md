# catalog_reads：显式 Seller 商品辅助只读源

独立新包；Python 3.12 标准库。仅依赖既有 `readonly_mcp.seller_read` 和 `AdapterError`。本包不注册业务命令、不实现网络传输、不读凭据、不写文件、不重试、不创建任务，不提供通用 API 透传。此次仅写当前包，未改 core/catalog/readonly_mcp，未联网、未运行测试。

## 接口与集成

```python
from catalog_reads import collect, COMMAND_SET
data, meta = collect('product list',
                     {'live': 'seller', 'store': 'demo'},
                     {'limit': '100', 'max_pages': '2'})
```

上述调用是使用说明，开发期没有执行。`collect(command, options, row)` 合并参数，行优先；键使用下划线。只接受 `--live seller`，禁止出现 `fixture`/`source`（即使值为空）、apply/simulate/confirm_stdin。店铺必须为单个非空字符串；实际店铺与凭据归属继续由 readonly_mcp 强校验。缺必填业务参数返回 blocked、零请求；非法类型/范围抛 ValueError。当前源不能满足历史窗口，as_of/from/to 均零请求阻断。

返回 `(data, meta)`：
- data 是现有 catalog.handle 可消费的快照形状；没有来源时 `{}`，绝不回退合成数据。
- meta 必含 source=`seller`、status、missing_reasons、UTC observed_at；另含 store、operations、pages（成功返回的 Seller 业务读取数，包括 schema/base 依赖）、completeness。列表可能附 total/total_basis/next_cursor，诊断可附 diagnostic_evidence，导入状态可附 receipt_items。
- **core 必须保留 meta 并将 partial/blocked 缺口合并到最终状态**。catalog.handle 原有固定 `local_fixture` 来源不能作为实时结果的来源标签；其本地分页 total 也不是平台总数。本包未修改该行为，core 负责人须完成覆盖/合并。不能仅传 data 就宣称平台完整实测。
- 一源失败保留此前成功的数据；首个来源失败且无数据 blocked；空的成功集合是有效数据。AdapterError 统一转固定原因，不输出异常正文或凭据。
- 只读快照已提供 seller_read 白名单，但其当前运行版本与实际 MCP 权限仍需监工核实。

## 支持命令与字段映射

| ID / 命令 | Seller operation_id | data / 替代范围与缺口 |
|---|---|---|
| B01 product list | ProductAPI_GetProductList | products，product_id/offer_id/可选 sku、原布尔状态；不编造标题或 SKU。替代 dump_products 的列表部分，不替代 info/attrs。 |
| B03 category tree | DescriptionCategoryAPI_GetTree | categories，按 parent_id 展平；description_category_id 转字符串，类型叶用 `type:<type_id>` 作为本地节点键并保留 type_id。 |
| B03 category search | DescriptionCategoryAPI_GetTree | 现有 handle 对 categories 做名称文本搜索；不是平台搜索引擎，也不是字典搜索。传 attribute_id 时明确阻断并提示改用 values --text。 |
| B03 category attributes | DescriptionCategoryAPI_GetAttributes | category_schemas[].attributes；is_required→required，dictionary_id→dictionary，保留 unit/complex_id/组合属性信息，不补默认必填规则。 |
| B03 category values | GetAttributes + DescriptionCategoryAPI_GetAttributeValues | 先确认属性属于该类目/类型，再枚举 values；保留字典值 id/value/info/picture。 |
| B03 category values --text | GetAttributes + DescriptionCategoryAPI_SearchAttributeValues | 精确构造 value 查询；搜索接口无 language/cursor 参数，不发送这些字段。满 limit 无法证明全量时 partial。 |
| B04 product rating | ProductAPI_GetProductInfoList + ProductAPI_GetProductRatingBySku | 先 AND 核对全部标识，再按 sku 关联乱序评分；products[].rating 保留 rating/score/scale/groups/content_rating 原值，不自定评分尺度。 |
| B04 product errors | ProductAPI_GetProductInfoList | 仅响应明确 errors 数组可返回错误；错误只留技术 code/field/attribute_id/state/status/is_error/level，不返回任意自由文本；有错误时注明文本省略。缺数组返回 partial，不伪装无错误。 |
| B04 product sellability | ProductAPI_GetProductInfoList | 仅保留明确的归档、FBO/FBS 可见布尔值和受限 statuses 作为诊断证据。不能由可见/有库存推断可售，始终标 sellability 未证明；无仓级诊断。 |
| C06 listing status | ProductAPI_GetImportProductsInfo | listing_tasks，task_id/items 按标识逐项关联，原状态保留 platform_status；imported→accepted、pending→pending、failed→failed，其余 unknown。回执不是生效，永远 partial，handle 无 actual 时 pending。 |

B01 resolve / B02 show 由既有 readonly_mcp 负责，本包 COMMAND_SET 不重复抢占。C06 verify/diff 需要实际内容回读、基线、期望和延迟证据，本包不宣称覆盖。没有 listing_observations，不把回执拼成实际商品。混合任务无单项标识时，meta.receipt_items 保留所有脱敏回执，但既有 handle 需要调用方逐项指定 offer_id/product_id；不能将多项任务冒充单项成功。

## 参数、分页和最小调用

以下仅为拟定 CLI 帮助样例，需 core 完成 live 分发后再由监工执行；本轮没有实测：

```text
python3.12 -m core product list --live seller --store demo --visibility ALL --limit 100 --max-pages 2
python3.12 -m core category tree --live seller --store demo --language RU
python3.12 -m core category attributes --live seller --store demo --category-id 10 --type-id 20
python3.12 -m core category values --live seller --store demo --category-id 10 --type-id 20 --attribute-id 3 --text Red
python3.12 -m core category search --live seller --store demo --text Toys --language EN
python3.12 -m core product rating --live seller --store demo --sku 1
python3.12 -m core product errors --live seller --store demo --offer-id demo-a
python3.12 -m core product sellability --live seller --store demo --product-id 20
python3.12 -m core listing status --live seller --store demo --task-id 123 --offer-id demo-a
```

- 所有命令单店。store/文本/标识为单字符串，禁止重复列表参数与控制字符。
- category_id、type_id、attribute_id、task_id 转 Seller 正整数（1..2^63-1）；本地 schema 与任务键仍保留输入字符串。语言严格为 DEFAULT/RU/EN/TR/ZH_HANS，大小写不暗改。
- limit 默认 100，1..1000；max_pages 默认 1，1..100。没有无限轮询。
- 商品列表支持 visibility（Seller 大写枚举）、offer_id、product_id；category_id/sku 筛选白名单不支持，零请求 blocked。返回对象还要 AND 核对标识，避免 OR 过滤错配。
- 商品列表按 last_id/total 分页，字典按 last_value_id/has_next 分页；遇到空异常页、重复游标/字典值、无法证明完整、达到页上限均 partial。树/属性为单次读取，后续本地展示分页由 handle 实现。
- **非零/非空 --cursor 暂阻断**：现有 handle 将 cursor 解释为本地数字偏移，而 Seller 是远程续传游标；直接传递会二次截断或参数错误。meta.next_cursor 只作为来源续传证据，不声称目前 CLI 可直接恢复；需要 core 后续区分来源游标与展示偏移后才可开放。cursor=0 可作为初始页。
- 对 --warehouse-id 的诊断零请求阻断，避免把全局结果冒充仓级；listing status 不接受 plan/expected/baseline 替代内容回读。不实现 timeout/interval 轮询（单次已有任务读取），不发起新导入。
- 数字 SKU/product_id 的平台响应若丢失原输入前导零，无法证明同一标识时阻断；不会猜测或重建标识。offer_id 原样保留。

## 合成测试与验收边界

`test_catalog_reads.py` 对 seller_read 完全 mock，覆盖各支持动词、catalog.handle 数据消费、标识冲突/乱序、类目归属、分页/截断/空页/重复游标、无重试、缺参零调用、隐私脱敏、live 互斥以及回执不等于生效。`example_responses.json` 仅是可供 mock 的合成返回结构，不是 fixture 回退来源。

监工可从项目根执行（本实现者未执行）：

```text
python3.12 -m unittest catalog_reads.test_catalog_reads
python3.12 -m unittest discover
```

替代依据来自任务附件列出的 dump_products、prepare-category-schema、content_rating、unsellable_triage、poll_attrs/check_result 动作族，未访问旧仓，未复核 347 文件或内容哈希。不能据此声称逐文件替代通过。

实际免费只读：未验证；生产写入：本包无入口、不适用。CLI 帮助注册、core live 选源/覆盖 meta、实际 MCP describe 权限、真实响应形状、超时与限流行为、跨店配置、非零游标恢复及其余旧脚本替代均待监工验收。撤销本包代码不等于业务恢复；本包没有任何业务修改可恢复。
