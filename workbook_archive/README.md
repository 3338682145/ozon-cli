# workbook_archive · cockpit.v3 离线经营快照

Python 3.12 标准库；本包只导出 `adapt(command, merged) -> dict`，不注册 CLI 命令、不联网、不读凭据、不执行快照中的 URL/路径、不写业务数据。

## 接口与集成

仅接受 `ops daily` / `ops weekly`，平铺下划线参数：

- 必填 `archive_kind="workbook"`, `snapshot`（本地 JSON 路径）、`store`（字符串）、`from` / `to`（含首尾 YYYY-MM-DD）、`tz`（必须显式匹配快照 timezone）。
- 可选 `sku`：字符串，保留前导零；`offer_id` / `product_id` 仅可和 SKU 一起用于一致性校验。
- 可选 `archive_store` 必须等于 `store`；`observed_at` 只接受与 `exportedAt` 同一时刻，不能改写来源时间。
- 可选 `as_of` 为带时区 ISO 时间，排除截止后观测及尚未结束的业务日。
- 重复/非字符串的业务参数、错店、错标识、错误命令/版本、重复日期/JSON键、非法指标均抛 `ValueError`。禁止 fixture/input/live/collect 混源，即使开关为 false。

返回 `products` 和 `growth.ops_metrics` 标准 envelope。growth 之后应移除 snapshot/fixture/archive_kind/archive_store/observed_at，再执行其原有域校验和 include/分页逻辑。本包不透传任意 envelope，也不改其他包。

**现有附件路由尚未支持 workbook**：集成者需要在 growth/archive_route.py 的固定白名单增加 `workbook: workbook_archive`，并允许 ops daily/weekly；同步帮助文案。此处未越权修改，不能声称真实 CLI 入口已可用。

## 数据与口径

输入为完整 `cockpit.v3` 导出：store、timezone、exportedAt、coverage、skus；全店读取 `netOrders.days`，指定 SKU 则只读取 `workbook.skuDays[sku]`，不从全店拆算，不以其他 SKU 或当前值补足。单 SKU 缺日/缺源只返回缺口，不降级全店。每个输入日必须有明确日期，缺日不造行，缺指标不填零。日/周均保留日明细，不额外推导总计或利润。

保留全店原字段名：platformOrderedUnits/platformSessions/platformCart/platformAmountRub/fakeAmountRub/realAmountRub/amountStatus/sessionToCart/postingUnits/fakeUnits/realUnits/sessionToRealOrder/status/reason。SKU 原字段名为 cart/impressions/orders/realOrders/realRevenue/revenue/sessions。人数、订单、件数、金额、比率不相加、不互相替代；RUB 金额无换算，JSON 小数以十进制字符串解析以保留精度，整数保持整数，null 保留。状态 partial/incomplete/failed/error/pending/unknown/missing 会明确降低完整度；不臆测其他平台状态语义。

来源 provenance 含文件 SHA-256（原始字节）、来源位置、timezone、exportedAt、coverage 原始分母（dateFrom/dateTo/closedDays/skuCount/latestClosedBusinessDate）、原始行数、可见日数、请求日数和缺口。closedDays 接受非负整数或明确日期列表。分母缺失、计数不匹配、未证明已闭合、窗口超界、缺天、缺指标、历史不可见均使 complete=false，固定 error 同步给 growth；完整度不表示平台实测或来源可信性认证。

输出不含文件路径、店名、商品名、URL、品牌、素材、未知输入字段。商品仅映射 sku/offer/productId 到标准归属索引。status/reason/amountStatus 仅允许长度受限的简单文本，路径或 URL 等文本省略并报缺口；非数值指标拒绝。SHA-256 仅为摘要而非签名。

文件限制：至多 20,000,000 字节普通 UTF-8 JSON；拒绝符号链接（含祖先）、特殊文件、无效 JSON、重复键、NaN/Infinity。打开时校验 inode/类型并限制读取大小。目录树不应由对手并发改名；本地授权文件与目录权限仍由调用方负责。

## 可运行合成示例

从项目根执行（不依赖路由更改）：

```sh
python3.12 - <<'PY'
import json
from workbook_archive import adapt
options = dict(archive_kind='workbook', snapshot='workbook_archive/example.json',
               store='demo', tz='Europe/Moscow',
               **{'from':'2026-12-21', 'to':'2026-12-21'})
for sku in (None, '001'):
    query = dict(options)
    if sku is not None:
        query['sku'] = sku
    print(json.dumps(adapt('ops daily', query), ensure_ascii=False, indent=2))
PY
python3.12 -m unittest workbook_archive.test_workbook_archive
```

路由集成后目标 CLI 示例（本轮未验证）：

```sh
python3.12 -m core ops weekly --store demo --archive-kind workbook --snapshot workbook_archive/example.json --from 2026-12-21 --to 2026-12-21 --tz Europe/Moscow --sku 001
```

## 替代关系与验收边界

对应 I05 daily/weekly 中已有 cockpit workbook 导出读取环节；不是采集器，也不完整替代 batch/compare 或旧报表生成、广告、利润、采购、发布动作。来源仅为用户授权本地导出，无网络请求。

合成测试覆盖全店/单款、缺日缺值、无匹配窗口、错店/标识、历史截止、精度、字段白名单、文件与 JSON 安全边界、可用时的 growth 域直连契约。测试由主代理运行；本轮未执行测试，未核真实导出，未核真实 CLI 路由，未核 347 文件或全部旧脚本替代性，未作平台实测。新包可独立移除以撤销代码；没有业务写入需要恢复。
