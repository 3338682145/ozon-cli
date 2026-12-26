# orders · 本地快照与单动作预览（Python 3.12 标准库）

实现范围：G01–05、K01–02、K04–07，共 28 条注册命令。`__init__.py` 导出 `COMMANDS` 与同步 `handle(command, options, row, data)`。不安装依赖、不联网、不读取凭据、不写共享状态。文件仅写入本 orders 目录。没有运行测试，也没有访问任务中列出的来源路径。

## 权限与集成

- R：读取用户明确提供的本地快照，计算及分页；不创建服务端任务。
- P：只生成本地待办/证书动作草稿，`--apply` 返回 blocked，确认参数不能提权。
- W：仅产生一个确定性业务 request；成功预览必含 before/after/impact/request。无隐式第二动作。没有任何发送函数或重试器。
- `--apply`、确认、计划绑定、模拟传输、意图记录和审计由 core/safety 统一处理。模块不消费确认、不写状态、不执行生产请求。ERP request 是适配器业务意图而非已验证 HTTP 接口。尚无已接入的真实适配器，不能宣称可以生产执行。
- 字符串保留前导零；单行参数必须是单字符串，重复列表由 core 展开，否则 ValueError。行参数覆盖 options。标识为数字类型、布尔开关冒充字符串、无效范围或文件均拒绝。数量为非负整数，入库数量至少 1。金额使用 Decimal，不隐式浮点舍入。
- 本地空快照且 complete=true 与没有来源不同；缺来源返回 partial/blocked 和 missing_reasons，绝不补造平台结果。

项目根集成调用（以下是人工检查建议，未执行）：

```text
python3.12 -m core order show --store demo --scheme fbs --posting P1 --fixture orders/example_fixture.json
python3.12 -m core return rates --store demo --cohort C1 --settle-days 14 --as-of 2026-12-27T00:00:00Z --fixture orders/example_fixture.json
python3.12 -m core case draft --store demo --case-id C1 --action reply --evidence orders/example_evidence.json --fixture orders/example_fixture.json
python3.12 -m core erp create --store demo --draft orders/example_draft.json --fixture orders/example_fixture.json
python3.12 -m core erp submit --store demo --erp-id E1 --fixture orders/example_fixture.json
python3.12 -m unittest discover
```

这些调用都不发送。附带数据全部合成，`platform_verified=false`。示例 inbound 使用未启用的 E1，故应 blocked；人工构造 approved 且 enabled=true 的新快照后才可预览，不能通过模块自动审批或启用。调用输出尚未实测，退出码由 core 决定。

## 参数表

通用参数：`--store` 必填，标识 `--sku/--offer-id/--product-id` 可选、必须同一商品行；`--as-of` 为带时区 RFC3339。分页 `--limit` 正整数默认 100、`--max-pages` 正整数默认 1、`--cursor` 非负十进制本地偏移默认 0。分页结果标 local_snapshot，不谎报平台页数。列表截断返回 partial/next_cursor。导出格式/路径/input 由 core 处理。本模块不额外写导出文件。

| 命令（每个动词独立） | 级别 | 专有参数及约束 |
|---|---|---|
| order list / show / unfulfilled / export | R | `--scheme fbo或fbs` 必填；show 必填 `--posting`；可选 `--status`；`--date-field created_at或shipped_at或delivered_at或cancelled_at` 默认 created_at；`--from/--to` 同时给，必须 `--tz IANA`。含首尾日，输出次日排他边界。unfulfilled 仅包含明确待处理状态，不推测未知状态。 |
| return list / reconcile | R | 可选 `--posting/--return-id/--reason`；按 store+return_id+posting+line_id+sku 去重。 |
| return rates | R | `--cohort`、`--as-of` 必填；`--settle-days` 非负天数与 `--settle-source` 二选一。可选 `--scheme` 和商品标识。cohort 为快照内明示的固定群组，不自行把日期推断成群组。 |
| case list / show / deadlines | R | `--kind review或question或chat或return或notification` 必填；show 必填 `--case-id`；可选 `--posting`。保留事件关联、shared 标识及每条原期限，不合并丢失期限。 |
| case draft / preview | P | `--case-id/--action/--evidence` 必填。evidence 是本地 JSON，response_points 为人工提供的脱敏回复要点列表；编号组合成本地 reply_draft，不读取或复制买家原文，不凭空承诺退款。无要点时 reply_draft=null 并报告缺口。 |
| order preview | P | `--posting`、`--action ship或cancel` 必填，可选 scheme；要求唯一快照对象。没有实际发货/取消或库存联动。 |
| certificate coverage / status | R | `--hs-code/--material` 必填，按证书 hs_codes/materials 精确匹配；可选 `--certificate-id`。效期按 as-of 或快照 observed_at，不按运行机器当前时间。 |
| certificate preview | P | 同上；`--action create或bind` 必填，`--evidence` 可选 JSON。已有绑定（包括待审核）跳过，不重复建证/绑定。证据不足只列缺口，无执行入口。 |
| purchase snapshot / compare / reconcile | R | `--source/--batch` 必填；`--actual` 可选本地 JSON 列表。对齐 store/source/batch/owner_sku_code/specification；无 actual 时使用计划行 actual 子对象。缺行未知，不回写采购单。 |
| erp lookup / reconcile | R | `--owner-sku-code` 必填；可选 `--merchant-id/--batch`；reconcile 的 `--items` 为预期明细 JSON 列表。展示商户、规格、审批和启用状态、入库草稿明细。 |
| erp upload | W | `--file` 必填本地普通文件；SHA256+大小查重，已上传复用 reference；不自动建档。 |
| erp create | W | `--draft` 必填本地 JSON 对象，见下；只产生 draft、enabled=false，不隐式上传/提审。 |
| erp submit | W | `--erp-id` 必填，只允许 draft→pending，规格不可缺。 |
| erp reject | W | `--erp-id/--reason` 必填，只允许 pending→rejected。绝不自动编辑、重提或代审批。 |
| erp edit | W | `--erp-id/--specification` 必填，只允许 draft/rejected；同规格 skipped。pending/approved 停止，不自动驳回。 |
| erp resubmit | W | `--erp-id` 必填，只允许 rejected→pending。 |
| erp inbound-draft | W | `--plan` 必填单张业务计划 JSON；可选 `--batch/--remark` 必须与计划一致。分批必须有备注；多单通过 core 输入逐行独立计划/确认。止于 draft，不提交/审批/实收入库。 |

`--plan` 在 inbound-draft 同时是业务源文件参数；core/safety 的执行计划文件语义需要集成方明确区分。当前只支持无 apply 的业务预览，不能据此声称执行链已验收。

## 数据契约

每个源键为对象，非裸列表：

```json
{"source":"operator-export","observed_at":"2026-12-26T00:00:00Z","complete":true,"records":[]}
```

complete 表示**整个所需店铺/商户/期间源已穷尽**，不是本页成功；未知必须 false。每条可覆盖 observed_at。历史回放排除截止后才观测到的行，即使其发生日期更早。未来快照整体不可证明完整，history_unavailable；没有当前值代替历史。上游必须导出截止时可见的不可变记录，不能把后补值塞进早期 observed_at。模块不重建 Ozondata；`data.history` 不作为当前记录的隐式替代。

- `orders`：store/scheme/posting/cohort/eligible/created_at，delivered_at/cancelled_at/settled_at/settlement_source/status/promised_at，items=[line_id/sku/offer_id/product_id/quantity]。发运拆单由不同 posting 明示，原父单字段保留。商品筛选要求所有标识同一行；保留完整发运单并提供 matched_line_ids，避免掩盖共单商品。不同 store 不混合。
- `returns`：store/posting/return_id/line_id/sku/category/received_at/received_quantity。category 只接受 pre_shipping_cancel、delivery_failed、refused、uncollected、post_delivery_return。refund/logistics/resalable_quantity/reversal 为独立原值；未给即 unknown，不用扣费条数推算件数。reconcile 逐项返回 known/value，非凭空勾销。
- `cases`：store/kind/case_id/posting/sku/line_id/event_id/cause/shared/deadline/tz/owner/receipt。共享评价不可当作本款实绩；同因记录仍保留各期限及回执。缺 deadline/tz/owner 显式列缺口。买家原文、常见身份与凭据键递归脱敏；输入应预先脱敏，本实现不能识别任意自由文本里的个人信息。
- `certificates`：store/certificate_id/hs_codes（字符串数组）/materials（字符串数组）/valid_from、valid_to（日期）/bound/platform_status。coverage 是对给定事实的范围核对，不构成法律资质鉴定；商品事实证据仍需人工核实。
- `purchases`：store/source/batch/owner_sku_code/specification/quantity/unit_price/freight/currency，可内嵌 actual。数量与金额建议十进制字符串。actual 文件为同样标识列表；多余实际行显示 plan=null。币种不一致不计算差额；缺原单行、实际行和费用分别未知。
- `erp_adapter`：不是传输配置，只是**已授权外部只读适配器导出**的依赖声明：enabled/read_allowed 必须 true，store/merchant_id 必须唯一匹配。缺失/禁用/无读权限直接 blocked。禁止填入 session、cookie、token 或凭据。
- `erp_products`：必须为完整、已观测的本店本商户快照；records 含 store/merchant_id/erp_id/owner_sku_code/specification/approval_status/enabled。任何跨商户、重复标识或查重不全都阻断 W。lookup/reconcile 缺字段/明细返回 partial 且 write_eligible=false。
- `erp_uploads`：同源封装；store/merchant_id/sha256/reference。上传查重不全则 blocked。建档有 uploaded_references 时逐个核已上传归属，不隐式上传。
- `erp_inbounds`：同源封装；store/merchant_id/inbound_key/batch/remark/status/items。入库明细每行 erp_id/owner_sku_code/specification/quantity；只允许已 approved 且 enabled=true 商品，规格必须一致。相同 inbound_key 和完整请求一致跳过，任何差异 blocked。

`example_draft.json` 只接受 owner_sku_code/specification/title/uploaded_references，可带 store/merchant_id；未知键（包括审批、上传路径、嵌套动作）ValueError。`example_inbound.json` 只允许 inbound_key/store/merchant_id/batch/remark/items，一次只能一单；重复商品、空明细、负数和批次无备注 ValueError。文件参数是本地路径，禁止 URL。请勿将生产敏感数据直接作为夹具。

## G03 口径与保守输出

1. 输入群组固定且同一 as-of。每款独立按 store+SKU 聚合；发运单集合按 scheme+posting 去重，商品行按 line_id+sku 去重。跨款共单只关联明确的退货商品行。
2. 取消率 = 去重取消发运单 / eligible=true 的去重发运单。eligible 未知不自行推断。
3. 单退率 = 有**实际退回**本款商品的妥投发运单 / 本款妥投发运单；件退率 = 实际退回件数 / 本款妥投件数。签收两件、退回一件得到 1 和 0.5（输出是比例不是百分数）。未取/拒收/配送失败不塞进妥投后件退率。
4. 退回以 received_at≤as-of 和 received_quantity 为准，不以退款/扣费次数替代；忽略截止后事件和观测。settle-days 从签收时刻计算；settle-source 要求该单同名结算证据且 settled_at≤as-of。
5. 缺页、未来补录、未成熟、退件关联不清、件数未知、超退等均返回 known counts/coverage 和缺口；受影响的比率为 null，不发布完整比例。缺分母时不除零。known counts 为已知下界，不是补零。当前采取保守策略：源级缺口会抑制所有款的比率。

## 替代关系与证据状态

来源仅依据 TASK 的描述；未访问原仓、未复扫、未核版本，不能宣称完整替代。以下每个动词已注册专用逻辑，不是通用 JSON 透传；测试只代表已编写断言，**未运行**。每项实际只读与生产写入均未验证；P 的生产执行不适用且实现拒绝。

| ID | 独立动词 | 需求来源族 / 本地实现 / 测试锚点 |
|---|---|---|
| G01 | order list、show、unfulfilled、export | fulfillment_orders/scan_postings/周报 → order_read.py；test_g01_*（渠道、商品行、窗口、导出数据、脱敏、分页） |
| G02 | return list、reconcile | returns_fetch/return-logistics → implementation.returns；test_g02_*（去重、核销各维度缺口） |
| G03 | return rates | Q11 需求优先于旧 returns-rate；售后手册本体未读 → implementation.rates + validation.cohort_coverage；test_g03_*（2退1、多款、取消分母、成熟/缺页/零分母/未来/关联缺失） |
| G04 | case list、show、deadlines | collect_reviews_front/pull_blindbox_chat/collect_task555 → implementation.cases；test_g04_* |
| G05 | case draft、preview；order preview | build-drafts/Q14/Q16 → 本地任务与脱敏要点组合；test_g05_*（强行 apply 拦截） |
| K01 | certificate coverage、status、preview | eac/quality_docs_report/poll_dinggo_cert → implementation.certificate；test_k01_*（已绑定待核不重复） |
| K02 | purchase snapshot、compare、reconcile | purchase-sheet-snapshot/build_ledger/build_purchase_actual → implementation.purchase；test_k02_*（Decimal、缺实购） |
| K04 | erp lookup、reconcile | ego-erp-api → 既有适配器快照契约；test_k04_*（缺失/禁用/权限/商户/重复） |
| K05 | erp upload、create、submit | create-erp-products → 独立请求预览；test_k05_*（引用复用、草稿止步、查重缺口、禁止嵌套动作） |
| K06 | erp reject、edit、resubmit | update-erp-product-specs → 独立状态机预览；test_k06_*（待审批不能编辑、不得自动驳回重提） |
| K07 | erp inbound-draft | create-erp-inbound/create-erp-inbound-batches → 单单/分批逐行计划；test_k07_*（启用/审批/明细/备注、重复及冲突） |

所有执行计数在本模块结构上为零：无网络、适配器调用或共享写入代码；并未运行计数实验。尚缺 core/safety 的模拟传输计数、并发、崩溃恢复、计划漂移、入口 CSV/JSONL 回归。所有测试将由监工从项目根统一执行，不能将预期结果列为实测。

## 验收缺口与撤销

- 没有实际服务权限、ERP 只读适配器实现/版本或原仓访问；只接收其显式本地导出。没有远端分页/限流/超时实测，不能伪造空页或声称真实适配已完成。
- 目前客服同因记录保留 cause 和关联字段供调用方分组展示，未生成跨来源同因聚合视图；仅本地分页。证书范围不替代商品事实/证据鉴定，未发现来源不能自行补证。采购未复用既有账表工具，因此生产替代仍受阻。
- 通用时间窗过滤在订单实现；其他源依赖已导出正确窗口，不能把夹具全部记录当成已核时间窗。建议上游仅导出所需期间，并在 core 公共窗口集成后另验。
- --plan 的业务入库文件与 safety 执行文件需要集成区分；真实发送、恢复、审计都没有在此实现，禁止将这些预览直接透传到 ERP。
- 安装：把本目录作为 orders 包，Python 3.12；无需 pip。代码回退：移除本包新增文件/撤销集成注册即可。无业务写入，因此没有业务恢复操作；以后若发生外部动作，恢复仍需独立预览和新授权，不能用代码回退当成平台回滚。
