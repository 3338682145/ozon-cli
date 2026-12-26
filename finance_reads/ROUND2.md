# finance_reads 第二轮：Seller 只读边界

## 文件与接口

- 包根导出 `COMMAND_SET`、同步 `collect(command, options, row) -> (data, meta)`。
- `seller_finance.py` 只调用 `from readonly_mcp import seller_read`；无直接 HTTP、凭证、子进程、业务写入或重试。
- `test_seller_finance_round2.py` 使用 sys.modules 合成模块和 mock，不调用服务。另含既有 finance.handle 消费契约测试。
- 本文件是增补说明；未声称审计了其他包、347 文件或完整替代旧脚本。

## 命令与参数

支持且仅支持 `finance transactions`、`finance cashflow`。由主项目 core 显式选择本包，预期入口（尚未执行验证）：

```text
python3.12 -m core finance transactions --live seller --store demo --from 2026-12-01 --to 2026-12-02 --tz UTC --max-pages 2 --limit 1000
python3.12 -m core finance cashflow --live seller --store demo --from 2026-12-01 --to 2026-12-02 --tz UTC
python3.12 -m unittest finance_reads.test_seller_finance_round2
```

以上真实入口示例会选择只读来源，不是测试夹具，不应在本轮自动执行。

必需单店、显式 live=seller、成对业务日期。行参数覆盖全局参数，内部键下划线。拒绝执行、模拟、确认、计划、fixture 和 source。历史 as_of 不以当前采集替代；商品、采购批次归属无法证明时阻断。transactions 的 posting/type 分别映射 posting_number/transaction_type，不接受用户任意请求体。currency 由既有域 handler 本地精确筛选。

limit 默认 1000，上限 100000；max_pages 默认 10，上限 100；请求 page_size 不超过 1000。cursor 为从 1 开始的页码，非首起页明确标记覆盖不完整。源 page_count 可用于结束；缺页数时继续请求至空页或本地边界，不凭短页断言完成。达到边界、重复记录、异常空页、限流/依赖错误均保留已知数据并标缺口；不自动重试。

## 来源与现有域契约

| 命令 | 唯一操作 ID | 快照键 | 替代范围 |
|---|---|---|---|
| transactions | FinanceAPI_FinanceTransactionListV3 | finance.transactions | J01 逐笔列表只读采集入口 |
| cashflow | FinanceAPI_FinanceCashFlowStatementList | finance.cashflow | J01 现金流报表读取与覆盖检查 |

每个快照含 rows、observed_at、complete、pages_fetched、游标与缺口；每行含 store。原始操作 ID 保留字符串前导零，金额保留符号和原十进制文本，不换汇、不补币种、不推导应计、不把余额当流量。若上游已转浮点，仅保留其显示文本并明确精度无法证明。实际源常见缺币种，因此不能将 RUB 作为默认值。

transaction 合成输入样例（仅 mock 数据）：

```json
{"result":{"operations":[{"operation_id":"001","operation_date":"2026-12-01T12:00:00Z","operation_type":"sale","amount":"-10.2300","currency_code":"RUB","posting":{"posting_number":"0001"}}],"page_count":1}}
```

对应输出形状：`{"finance":{"transactions":{"rows":[{"store":"demo","transaction_id":"001","amount":"-10.2300","currency":"RUB"}],"complete":true}}}`（省略时间和分页字段）。meta 为 JSON dict，source=seller_read，status 为 ok/partial/blocked，含 missing_reasons、UTC observed_at、pages 和 coverage。

Cashflow 只承认源明确提供的 period.begin/end、amount、currency_code/currency；details 中的 accruals、payments、balance 不能猜测为统一 amount。仅有报表分节时返回已知期间和空金额，明确 `cashflow_section_mapping_unavailable`，不能宣称现金流全量替代。上面的显式 amount 形状是合成契约用例，不是平台结构实测。cashflow 目前仅支持 UTC 日期区间，不假装支持报表业务时区或逐发运单筛选。

## 隐私与验收缺口

仅白名单字段输出；不回传 raw 响应、买家、地址、联系方式、密钥或远端异常文本。交易时间缺时区则明确缺口，不臆定平台时区。meta 的 observed_at 是本次采集观测时刻，不是交易发生时间。

本轮没有可用读取目录、shell 或测试执行工具：未读取既有 finance_reads 文件、未运行回归、未联网。新增实现与包根导出已写入；包根既有导出兼容性须由监工与基线核对，无法据此保证首轮功能完整保留。其他包保持未触碰。readonly_mcp 快照中尚未含 seller_read，此依赖若未集成会明确 blocked；不能绕过其白名单。主 core 白名单路由和退出码尚未实际验证。

真实响应结构、权限、页码/日期边界含义、服务分页限额和精度尚未实测。现金流复杂分节结构尚需获授权源样本及明确业务映射，不能依靠本文件完成旧 export_bill/settlement_report 的完整替代。accruals、settlement、balance、profit、export 不在本包 live 白名单内。
