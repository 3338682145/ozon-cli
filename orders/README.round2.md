# orders 第二轮修复补充（既有 README.md 的补充，不替换原文）

本轮仅修改 `implementation.py`、`validation.py`，新增 `test_inbound_regressions.py` 与本文；原命令、原测试及其他模块保持不变。仅标准库、合成快照，无联网、凭证读取或真实发送。

## K07：业务计划与安全计划分离

- 新增 `--inbound-plan <本地普通 JSON 文件>`：一行对应一张入库草稿。结构沿用 `example_inbound.json`，不接受多动作对象。
- 仅预览时兼容旧 `--plan inbound.json`。预览同时提供 `--inbound-plan` 与 `--plan` 会报参数歧义；重复业务计划参数（列表值）、空路径、无效文件同样拒绝。
- `--apply` 时必须用 `--inbound-plan` 提供业务计划；`--plan` 完全归 core/safety 所有，orders 不读取它，不将其内容或路径放入业务请求。旧 `--apply --plan inbound.json` 拒绝。
- `--input` 每行使用 `inbound_plan` 字段（下划线内部键）；行值覆盖全局值。每行生成独立确定性请求，不合并为多动作请求。
- orders 即使收到 `apply/simulate` 也仅返回预览，不执行模拟或真实发送；执行授权由 core/safety 决定。

预览示例（从项目根）：

```text
python3.12 -m core erp inbound-draft --store demo --fixture local-fixture.json --inbound-plan orders/example_inbound.json
```

其中 `local-fixture.json` 由调用者提供，含启用且已审批、规格匹配的 ERP 商品；测试中的 `fixture()` 提供合成结构。不得将示意路径当作已交付文件或平台证据。

模拟调用参数关系（安全计划须先由 core/safety 按其契约生成，不能拿业务 JSON 替代）：

```text
python3.12 -m core erp inbound-draft --store demo --fixture local-fixture.json --inbound-plan orders/example_inbound.json --apply --simulate --plan approved-safety-plan.json --confirm-stdin
```

批量 JSON 输入示例（每个路径相对 CLI 当前工作目录）：

```json
[
  {"row_id":"1","store":"demo","inbound_plan":"inbound-1.json"},
  {"row_id":"2","store":"demo","inbound_plan":"inbound-2.json"}
]
```

每张计划仍需独立 `inbound_key`；分批计划需 `batch`、非空 `remark`，原有商品启用、审批、规格、数量及重复检查不变。

## K04/K07：完整性不能由商品筛选推断

来源仍为 `data.erp_adapter`、`data.erp_products`、`data.erp_inbounds` 本地快照（`records/complete/observed_at` 信封），不是平台实测，也不新增外部适配器执行路径。

- K04 先在店铺、商户及选定批次范围内检查入库明细，再按货号匹配。缺明细单保留在 `inbound_drafts`，返回 `partial`、`inbound_details_missing`、`write_eligible=false`，不得把它解释成无相关入库单。
- 明细必须为非空对象列表；每行需非空字符串 `erp_id/owner_sku_code/specification` 与正整数 `quantity`。`items_complete=false` 或 `details_complete=false` 也视为明细不全。完整但货号不匹配的单仍可正常过滤。
- K07 对完整入库查重快照中的所有单检查明细，缺明细或分页不全均 `blocked/inbound_dedup_incomplete`，不产生请求；即使不同入库键或已有同键单也不能绕过完整性检查。完整空列表仍可证明没有既有单。
- K04 明确批次之外的单不纳入匹配；来源分页不全仍使 `write_eligible=false`。K07 查重不局限于业务批次。

## 回归及验收缺口

新增测试覆盖新旧预览等价、apply 不读取安全计划、缺参/歧义/重复参数、逐行业务计划覆盖、缺失/空/畸形/不全明细、完整非匹配单、批次范围、分页不全阻断；原有 K07 重复跳过与冲突测试保留。

监工可从项目根执行：

```text
python3.12 -m unittest orders.test_orders orders.test_inbound_regressions
python3.12 -m unittest discover
```

本实现者未运行测试。core 注册解析、真实 CLI 批量入口、safety 计划生成及模拟授权链需监工集成验证；本地 handle 测试不等于模拟发送成功。生产写入、外部适配器权限、实际分页与回读均未验证。无真实发送路径，本轮仅解决业务计划命名冲突与保守完整性检查；夹具完整性声明的真实性仍由来源提供方负责。
