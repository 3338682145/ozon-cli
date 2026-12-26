# daily_archive · cockpit 离线适配

Python 3.12 标准库；本包仅提供 `adapt(command, merged) -> data`，不是新的经营命令域。仅支持 `ops daily`、`ops weekly`。无联网、采集、凭据、业务写入、共享缓存或依赖安装。

## 集成接口

`growth.service.handle` 应在 `_load` **之前**，仅在显式 `archive_kind=cockpit` 与 `snapshot` 同时存在时，通过固定白名单导入 `daily_archive.adapt`；传入行覆盖后的平铺下划线参数。返回值就是标准 `growth.handle` 的 `data`。随后调用方删除 `snapshot`、`fixture`、`archive_kind`、`archive_store`、`observed_at`，再走原域校验、商品归属和读取逻辑。**本轮没有跨包修改该调用点或命令注册表**；主代理需接线并验证真实 CLI。

必填参数：`archive_kind` 固定 cockpit、`snapshot` 本地 JSON 路径、`store`、`archive_store`、`from`、`to`。两个 store 必须逐字相同，仅表示用户声明归属，不是平台证明。日期 YYYY-MM-DD，含首尾；`tz` 为 IANA 时区，默认 UTC（与 growth 默认一致并标注来源），不推断原归档时区。`as_of` 带时区 ISO 时间；可选 `observed_at` 是用户显式声明的观测时刻，不能早于原有效 queriedAt。重复单值参数仅允许一个元素。

## 来源与替代边界

适配 Agent 慢采/配置 SKU 日表的原结构：`dateFrom/dateTo/queriedAt/rows/coverage/metrics/sku_sum/sourceBasis`。只访问显式 snapshot 文件，不访问内部 URL、路径或任何其他数据源。禁止文件及任意父目录符号链接、FIFO、设备、目录、父目录跳转；以 no-follow 文件描述符逐层打开并检查普通文件，最多 20,000,000 字节。拒绝重复 JSON 键、非有限数、非法日期及负指标。

`rows` 必须为字符串 SKU → 指标对象；SKU 保留前导零，仅允许字母数字、下划线、点、短横线，最长200字符。白名单指标 impressions/sessions/cart/orders 为非负整数或 null，revenue 为非负数或 null。不经浮点转换，JSON 小数解析为原十进制字符串；字符串数值保留原值。缺指标输出 null，不补零。未知字段丢弃。

- 默认保留 **所有** SKU，生成 `growth.ops_metrics.records` 与仅含 SKU 的 `products` 映射，均明确标注用户归属声明。单 SKU 请求仍把所有原记录交给 growth，由 `_scope` 过滤；原分母始终记录归档 SKU 行数。未知 SKU 不产生成功结果。offer/product ID 没有对应关系，不能伪造；由 growth 的产品校验阻断。
- 单日保留原 `date`；多日只输出带原 `window_start/window_end` 的总计，不拆日、不推断缺日。只接受原统计期完整包含在请求期中；不裁切总计。多日不计作已知日覆盖。
- 不构造独立整店、整卡、cohort/new/existing、batch/group 记录；分组或其他缺失维度筛选返回空记录及缺口。所有记录 scope=sku，增长域只能列入 unknown 组。
- 有效 queriedAt 必须带时区；原时间缺失、无时区或非法均有缺口，不把文件 mtime 或业务日期当观测时间。CLI 时间只作用户声明并标注来源，不消除原时间问题。
- as_of 排除统计期尚未结束、截止后才观测或观测时间未知的记录。无可见记录时，原聚合指标也不输出，避免从 provenance 泄露未来数值。
- provenance 记录文件 sha256、原统计期、时区与时间来源、原 SKU/期间分母、空值数、日覆盖。原 `metrics/sku_sum` 仅保留白名单原值，不推算总数，不视为独立店铺人数；筛选 SKU 或历史/窗口不可见时不输出这些聚合值。coverage/sourceBasis 是不可信自由文本，仅记录摘要，防止透传隐私及路径。原文件未知字段、原路径、原自由文本不回显。
- `complete` 始终 false：配置 SKU 列表不证明整店覆盖，归属是用户声明，币种和指标去重口径未证明。缺口在 envelope.error（兼容现有 growth 读取）及 missing_reasons 中，所有经营结果应为 partial/blocked，而非平台成功。其他 include 来源由原 growth 按缺源处理。

## 可运行合成示例

从项目根执行（无需联网）：

```text
python3.12 -m daily_archive --snapshot daily_archive/example.json --store demo --archive-store demo --from 2026-12-20 --to 2026-12-21 --tz UTC
python3.12 -m unittest daily_archive.test_adapter
```

`example.json` 仅为合成数据。适配结果不是业务平台实测。接线后预期入口：

```text
python3.12 -m core ops daily --store demo --archive-kind cockpit --archive-store demo --snapshot daily_archive/example.json --from 2026-12-20 --to 2026-12-21 --tz UTC
```

第二条 CLI 依赖主代理的 growth/core 接线，本包未修改这些文件。测试使用临时目录，覆盖单日/多日、所有 SKU、空值、缺日、时间来源、历史截止、归属和筛选、隐私、重复键、文件安全。未在本轮运行测试，未验证真实归档或生产链路；由主代理统一实测。只覆盖 I05 日/周离线来源入口，不宣称完整替代旧经营脚本或审核其他包。
