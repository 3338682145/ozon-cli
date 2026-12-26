# J02 原始物流归档对照（独立分支）

依据 TASK 第243/283行 J02 及本轮确认的旧物流统计口径。未设置 archive-kind 时原有归一化 reconcile 保持不变，不对原始归档调用利润引擎。

从项目根调用（此处为离线样例，不代表平台验收）：

```text
python3.12 -m core finance reconcile --archive-kind logistics --store S --archive-store S --basis finance/examples/logistics-basis.json --statement finance/examples/logistics-quantities.json --from 2026-12-01 --to 2026-12-02
```

## 参数和来源

- `archive-kind`：单值字符串，仅 logistics；无默认值。
- `store` / `archive-store`：必填单店，精确一致。仅用户对归档归属的声明，**不是平台身份、凭据或归属验证**。
- `basis` / `statement`：必填普通 UTF-8 JSON 文件，各自上限20 MiB；拒绝软链（含父目录）、目录、父级穿越、非普通文件、冲突重复 JSON 键。仅解析数据，不执行脚本、不导入任意模块。不输出路径或原始行；返回原始字节 SHA-256、字节数和行数。
- `from` / `to`：必填 YYYY-MM-DD，含首尾的归档 date 日，结束不得早于开始。原始 date 无时区和 observed_at，不能提供历史截止回放；tz 不重新解释源日期。
- 可选 `posting`、`sku`、`offer-id`、`currency` 精确字符串筛选，保留前导零；原始格式无 product_id/batch/type/cursor/as-of 证据，这些参数拒绝；本分支完整扫描本地有界归档，不支持 limit/max-pages，以免截断应计后改变多应计排除口径。多商品标识仍受公共一致性校验约束。
- 禁止 live/source/fixture，包含空 fixture 或非空 data 也拒绝。只读 R，apply 拒绝。未使用任何联网、凭据或发送适配器。

basis 为原始按日数组，元素含 accrual_id、date、posting。posting=null 为非发运应计，不要求 unit_number，窗口内去重后单独计入 excluded.non_posting，不进入商品分组。posting 非 null 时必须为对象，unit_number 必填；products 必须为数组，每个元素必须为对象且 SKU 为非空字符串或整数。缺 posting 键、错误结构或非法标识均报错，不当作非发运吞掉。products[] 内含 sku、commission.sale_amount、delivery.total_accrued、delivery.services[]；每项服务含 type_id、accrued。金额对象为 `{amount: "-10.00", currency: "RUB"}`，Decimal 精确解析；不隐式填零。

statement 为发运单号对象映射，值含 status 和 products[]（sku、offer_id、quantity）。quantity 必须为正整数件数；原始应计无数量字段，因此不能声称独立核验了应计数量，也不从扣费条数推断数量。

## 顺序排除与去重

全输入按 accrual_id 精确去重，同 ID 不同原行阻断，包括窗口外冲突；重复映射键冲突同样阻断。窗口内逐个展开 posting.products 元素，按 (unit_number, str(product.sku)) 归组；一个应计中的不同 SKU 分开判断，相同 SKU 的多个元素也计为多个组内条目。

每组仅计首个排除原因：无数量映射或非 delivered `not_confirmed_delivered` → 数量表 products 长度不为1（包括空数组）`mixed_sku` → 该表 SKU 不同/缺失或数量无效/缺失 `quantity_mismatch` → 组内条目数不为1 `multiple_accruals` → sale_amount 缺或<=0、total_accrued 缺或>=0 `not_forward_sale` → 币种检查 → 服务类型不在16/17/28/29/30/32/42/43/44 `other_services` → 服务和与 total 差绝对值>0.02 `service_sum_mismatch`。正向金额缺值在 detail.missing_fields 单列，金额不补零；其他必要字段缺失保留 `missing_values` 与说明，币种不一致为 `currency_mismatch`。数量表的非法对象/数组结构报错，不作为缺失或多商品吞掉。

statement 中没有应计的发运单不进入物流费用样本；不声称双向全量核销。返回 excluded 计数、exclusions 白名单解释（unit_number、sku、reason、detail）、窗口外条数、去重条数。non_posting 单独按非发运应计计数，不虚构发运单或商品标识，也不生成商品组解释。

## summary 与局限

按 (offer_id, sku) 统计，同时以 currency 隔离不同币种，绝不跨币种相加：

- orders、units；weighted_mean = 负 total_accrued 合计 / statement 件数；min_unit/max_unit 为各订单的负 total / 件数。
- single_orders 为 quantity=1 的订单数；single_mean/median/p80 只取这些订单。p80 为最近秩 ceil(0.8*n)，无单件单返回 null。
- single_logistic_range：类型32；single_dropoff_range：16+17+42；single_last_range：28+29+30。每个单件订单先合计该组实际出现的服务，再汇总 min/max/orders。整组未出现则不进入该组样本，空范围为 null；**服务缺失不是已收费零元**。orders 表示实际有该组记录的单件订单数。
- 金额最终统一 ROUND_HALF_UP 舍入两位，保留字符串；中间 Decimal 运算，不用二进制浮点。

输出白名单不含买家、额外商品属性、原始请求、任意源字段或凭据。总是 partial（CLI 预计退出码4），因归档完整性、观测历史、店铺归属未被证明。不是净利、完整账单、退件率或平台实测。

## 回归与验收状态

新增 `test_logistics_archive.py`：合成成功样本、加权与单件统计/最近秩、各级排除、null posting、服务缺值、0.02容差、服务分组、重复冲突、窗口、筛选、币种隔离、来源混用、白名单、链接/目录/超限/冲突JSON键。保留 `test_finance.py` 原 reconcile 回归。

本轮补充合成回归：null posting 无/非法 unit_number、非发运去重、非法 posting 结构、逐产品分组及相同 SKU 重复元素、空数量表、缺数量、缺正向金额 detail。上述测试由监工执行，本实现者未运行。

由主代理运行：`python3.12 -m unittest finance.test_logistics_archive finance.test_finance`，再全量 `python3.12 -m unittest discover`。本实现者没有运行测试，也没有执行任何真实只读或生产写入。实际同输入旧脚本对照、CLI端到端、超大金额边界及真实归档完整性均未验证；不得声称完整替代。代码撤销仅移除 interface 分支、注册参数及新增文件，不涉及平台业务恢复。
