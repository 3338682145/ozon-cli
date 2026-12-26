# api · A01–A04（Python 3.12 标准库）

## 交付与边界

本包导出 `COMMANDS`、`handle(command, options, row, data)`，供 core 注册；默认离线，不直接访问凭据，不安装依赖。仅显式全局 `api call --source mcp` 可调用同项目 readonly_mcp.call；本轮开发仅使用合成数据及 mock，未联网。实现与测试已写入，**本环境没有 shell，测试尚未运行**。从项目根由监工执行：

```text
python3.12 -m unittest api.test_api
python3.12 -m unittest discover
```

各命令返回业务状态与来源。缺本地来源明确返回 partial，不把夹具标作平台实测。默认没有传输；不会执行 MCP 的 execution.py，不导入其重试、鉴权刷新或写发送链。安全层和 core 的 W 集成由相应包负责，本包没有 apply 发送入口。

## 动态来源与替代关系

`--mcp-root` 支持显式仓根（自动定位 src/ozon_mcp）或包目录，仅读取下列数据文件，不读取配置/凭据或导入 MCP 发送代码。未指定时检测 `~/work/ozon-mcp/src/ozon_mcp`，再检测本地已安装 `ozon_mcp` 包位置；显式路径缺文件不回退至其他来源：

- `data/seller_swagger.json`：seller 索引；
- `data/perf_swagger.json`：performance 索引；
- `knowledge/workflows.yaml`：流程原文、精确名字、内容 SHA-256，明确不可执行。

不使用固定方法数量。Swagger 的 operationId、路径、摘要、说明可搜索；describe 返回 operation 原结构、继承 parameters、版本、替代项和限制扩展字段。来源信息和 SHA-256 定位快照，不声称核过真实 MCP 版本。流程按实际格式的行首 `- name: ...` 分块，workflow 精确匹配名字（支持简单引号），只返回该块；缺名字或重名明确报告。未指定名字时返回全文。这不是通用 YAML 解析器，不支持锚点、多行名字等扩展。

对应替代：A01 发现与流程说明；A02 独立只读请求构造及注入传输（不复用旧发送路径）；A03 本地诊断分类，不做在线健康检查；A04 读取已有报表快照、下载快照内内容、独立创建预览。原脚本路径仅作为需求依据，未读取、扫描或举证完整替代。

## 命令与参数

所有参数是长参数；handle 内键为下划线。标识保留字符串（例如 `001`）。单值参数禁止重复，core 负责多店逐行分发和导出。

| 命令 | 参数/最小样例 |
|---|---|
| api search | `--api seller --mcp-root ./mcp --query product`，可 `--path /v3/product/info/list --method POST` |
| api describe | `--api seller --mcp-root ./mcp --method GetProductInfo`；或唯一 `--path`，歧义时加 HTTP method |
| api workflow | `--mcp-root ./mcp --workflow demo`；无 selector 返回原文，永不执行 |
| api call | `--store demo --api seller --mcp-root ./mcp --method GetProductInfo --params '{"product_id":["001"]}'` |
| api doctor | `--store demo --api seller --mcp-root ./mcp`，可 `--method` 检查索引存在性 |
| report list | `--store demo --type sales --fixture api/example_fixture.json` |
| report status | `--store demo --type sales --report-id 001 --fixture api/example_fixture.json` |
| report download | 同 status，只返回快照已有 content，不跟随 URL、不写文件；core 可 `--out` |
| report create | `--store demo --type sales --filters '{"period":"2026-02"}' --fixture api/example_fixture.json`；W 仅预览 |

api 默认 seller；api/search/describe 列表及 report/list 支持 `--limit` 正整数（默认100）、`--max-pages` 正整数（默认1）、`--cursor` 非负本地偏移（默认0）。返回页数、快照总量依据、后续游标与截断原因。call 的 cursor 是传输游标，不是本地偏移。

call 的 `--params` 与 `--params-file` 互斥（JSON 对象，默认空对象），`--path-params`、`--query-params` 为 JSON 对象。路径变量必须恰好齐全，逐值 percent-encode；GET/HEAD params 合并至查询，重复键冲突拒绝，重复查询值按列表编码；POST params 为 JSON 体，不混入查询。校验声明的 required 参数与顶层体 required 字段（Swagger2/OpenAPI3 本地引用），**不是完整 JSON Schema 校验器**。嵌套确认/执行/凭据字段拒绝。

report create 的 filters 为必填 JSON 对象，显式 `{}` 合法。现存任务同类型、同店、同 filters 且非 failed/expired 时返回 skipped 及已有 ID，避免重建。缺 reports 快照阻断预览；空列表表示合成快照确实为空，而不是平台完整性证明。create 返回单一确定性业务请求 `report.create`，并非已映射的平台 HTTP 请求；没有平台适配器，生产执行不可用。

report 的 `--timeout` / `--interval` 只接受正整数秒；离线快照不轮询、不睡眠。异步状态原样保留，超时/未知返回 pending，不重建任务。报表 download 仅消费显式 state=ready 且有 content 的记录；expired 返回原 ID 及重新查询提示，绝不追链下载。

## 明确只读与可注入传输

安全不是按 HTTP 动词判断。只允许源码中 `_SAFE` 的已审阅精确 API/动词/路径组合；外部文档 `x-cli-mode: R` **不能授予权限**，非 R 声明仍覆盖白名单并拒绝。未知 GET 同样拒绝，无运行时信任开关。`/v1/seller/info` 为 POST，GET 拒绝。测试也使用已核实的实际端点，不依赖任意路径放行。报表创建路径不在默认只读名单。

程序入口：

```python
from api import build_request, execute_readonly
request = build_request(spec, 'seller', path='/v3/product/info/list', store='demo', params={'sku': ['001']})
result = execute_readonly(spec, 'seller', path='/v3/product/info/list', store='demo', params={'sku': ['001']}, 
                          transport=lambda request: {'status_code': 200, 'data': [], 'total': 0})
```

transport 契约为 `request -> {status_code: int, data: JSON, next_cursor?: scalar, total?: int, reason?: str}`。只接受相对 path/url，不从 Swagger 获取主机，不设置凭据。默认 transport=None，返回构造请求及 transport_unavailable。注入只在 Python API 中可用，不能从 JSON、CLI 或环境动态导入代码。分页适配器需支持标准 `limit`/`cursor`，GET 放 query，POST 放 body；其他原生分页协议尚需显式适配，不宣称通用自动映射。每页至多一次调用，无重试；重复游标、空页仍有游标、有界页数、429、5xx、传输超时都会停止并保留已取内容。正常末页无 next_cursor 表示结束。传输数据不是平台总量证明。

## 显式 MCP 只读适配（A02）

例：`api call --source mcp --store demo --api seller --mcp-root ./ozon-mcp --method ProductAPI_GetProductInfoList --params '{"sku":["001"]}'`。此为接口示例，本轮未执行。`source` 默认 offline；仅全局 options 中明确 mcp 才能联网，输入行单独指定 mcp 被拒绝。mcp 不允许 fixture（包括空夹具文件）、非空 data、as-of/from/to/window、执行/确认参数；不混用历史或诊断。无 Swagger 仍明确缺来源，不猜方法。

调用适配器前核准 API= seller、POST、operationId 与路径一一配对：

| operationId | path |
|---|---|
| ProductAPI_GetProductInfoList | /v3/product/info/list |
| ProductAPI_GetProductAttributesV4 | /v4/product/info/attributes |
| ProductAPI_GetProductInfoStocks | /v4/product/info/stocks |
| ProductAPI_GetProductInfoPrices | /v5/product/info/prices |

原样传 `call(store, operation_id, params)`，不注入 limit/cursor，不调用 execution.py；适配器负责身份、凭据、权限元数据复核及参数范围校验。base 只接受标识数组；其余仅 filter.product_id 数组及整数 limit 1–100。query-params 禁止，max-pages 仅 1，cursor 禁止；返回单次原始 response，完整性仅 single_response_only，不声称全量。依赖缺失/适配错误返回 partial，无重试；参数错误抛 ValueError。未知异常不回显原异常内容，失败时发送数未知，不宣称零请求。Performance 仍仅支持离线构造/注入测试，不接此适配器。开发环境未检查任何凭据，未运行真实适配器。

## 夹具结构

`example_fixture.json` 只含虚构报表和诊断。data.products/data.history 本模块不消费。

- `reports`: 列表，每项 `store,type,report_id,state,observed_at`；可含 `filters,content`，state 为 ready/running/failed/expired/unknown；同店同类型同 ID 不能重复。
- `api_diagnostics`: 列表，每项 `api,store,reason?,status_code?,observed_at?`。仅白名单诊断字段输出；凭据不得提供。reason 可为 missing_credentials/store_mismatch/subscription_insufficient/version_unsupported/timeout；HTTP 429 为 rate_limited、403 为 permission_denied、5xx 为 server_error。无真实探测一律 not_probed，不从本地环境猜测真实授权。

## 验收状态与剩余缺口

`test_api.py` 保留九个动词、两套索引、GET 编码与重复参数、POST 请求体、路径缺失、未知/写分类、嵌套确认、默认零发送、注入计数、分页截断/循环/空页、429/超时、诊断脱敏、报表复用/预览/异步失败/过期覆盖。`test_api_regressions.py` 新增仓根/包根/已安装包/默认位置、精确流程块、外部 R 不授信、seller/info POST、四个 MCP 配对、行级联网阻断、夹具/历史互斥及失败脱敏回归。全部是**已编写、未运行**，非离线通过证据。

未验证：core 真实入口回归、safety 模拟确认、完整 Swagger/YAML 实际格式兼容、MCP 权限/套餐/限流适配、平台方法安全审查、真实 HTTP/下载、平台报表创建请求映射、在线 readback、来源时间窗口/历史回放。源码扫描及逐旧脚本替代证据未完成。未提供任何生产发送器，故不会因为模拟授权转成真实发送。

撤销只需删除本包新增文件；没有安装、数据库、共享缓存或平台变更。代码回退不等于业务恢复；此包没有发起业务变更。
