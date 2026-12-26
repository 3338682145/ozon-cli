# readonly_mcp：可选 Seller 只读数据源

Python 3.12 标准库，无 COMMANDS，不注册通用透传命令，不发送业务写入。只写本目录的 `__init__.py`、`test_readonly_mcp.py`、本文和 `example.json`。

## 集成接口

后续 core 在用户**显式**传入 `--source mcp` 时调用：

```python
from readonly_mcp import collect
result = collect('product show',
                 {'source': 'mcp', 'fields': 'base,attrs,prices,stocks'},
                 {'store': 'demo', 'sku': '001'})
```

另支持 `product resolve`（只查询基础映射）。当前 CLI 集成由 core 负责，本包不声称已完成入口回归。返回值本身是业务数据字典，含 `products/attributes/prices/stocks/sources/status/missing_reasons/observed_at`，不是额外包一层 `data`。core 可把它作为 catalog 的 data 输入。无来源、标识冲突和缺行不伪造空库存或补零。每个产品保留原始 `raw`，标识规范化为字符串，价格不转浮点。数值响应无法恢复平台已经丢失的前导零；严格比较不擅自等同 `001` 和 `1`。

`call(store, operation_id, params)` 是显式程序调用入口，返回原始业务 `response`，无来源选择参数，调用方必须先完成同样的显式 source opt-in。异常 `AdapterError` 为固定脱敏原因；参数错误为 `ValueError`。本接口不接受任意 API、路径、命令、确认字段和套餐覆盖。

### 参数

- `source`：必须是字符串 `mcp`；重复列表不接受。
- `store`：一个非空字符串，必须精确等于本地 `OZON_CLI_STORE`；行值优先。
- `sku / offer_id / product_id`：至少一种，字符串或字符串列表，每类 1–100 项；SKU、product ID 限 ASCII 十进制字符串。保留原文本和前导零。多个种类按交集校验，任何未解析值返回 partial，不以响应顺序关联。
- `fields`：逗号字符串或列表。支持 `base,attrs,description,media,prices,stocks,model,status`，默认全部。attrs/description 读取属性源，prices/stocks 各读取对应源，其余仅基础响应。raw 中保留属性 4191/23171，不虚构描述、标签或类目材质解释。
- 不支持历史窗口、历史回放或在线分页遍历，`as_of/from/to` 拒绝；apply、simulate、confirm_stdin 拒绝。其它公共选项不用于构造 MCP 请求。没有文件读取或 fixture 选项；示例文件仅用于说明合成数据形状。

## 运行依赖与边界

用户另行部署并信任绝对路径的已安装 `ozon-mcp` 可执行文件，通过本地环境 `OZON_CLI_MCP_BIN` 指定；文件名须为 `ozon-mcp`，不能通过 CLI 注入启动参数。只从本地环境读取 `OZON_CLIENT_ID`、`OZON_API_KEY`；子进程环境**仅**这两个变量，临时空 cwd，固定 stdio，无 shell，无继承 PATH/HOME、配置与日志输出，stderr 丢弃。本包不会安装、寻找源码或访问参考仓。

已安装二进制本身是可信计算边界：不能从本包证明该外部程序不会使用其自身配置、联网重试或外发。所用程序必须原生支持 stdio 和最小环境；依赖 `/usr/bin/env` 查找 Python 的脚本可能无法启动，应由部署方提供可在该环境启动的安装入口。初始化失败不回退到其他工具，不打印密钥。

会话发送换行 JSON-RPC `initialize`（协议 `2024-11-05`）、`notifications/initialized`、`tools/call`。工具结果支持 dict 型 `structuredContent` 或唯一 `content.text` JSON 对象。15 秒每 RPC、4 MiB 响应上限，无适配器重试；未知服务端请求拒绝。每个业务 call 开一个独立会话，先 describe 再 call，精确验证以下元数据：`api=seller, method=POST, safety=read`，以及 operation_id、path 全部一致；未知或另一种安全元数据结构均关闭式拒绝。

| operation_id | 审定路径 | 请求体 |
|---|---|---|
| ProductAPI_GetProductInfoList | /v3/product/info/list | sku/offer_id/product_id 字符串数组 |
| ProductAPI_GetProductAttributesV4 | /v4/product/info/attributes | filter.product_id 数组 + limit |
| ProductAPI_GetProductInfoStocks | /v4/product/info/stocks | 同上 |
| ProductAPI_GetProductInfoPrices | /v5/product/info/prices | 同上 |

分别使用 `ozon_describe_method(operation_id)`、`ozon_call_method(operation_id, params)`；后一结果必须 `ok is True` 且 `response` 为对象。业务列表只接受 `items` 或 `result.items`。附属记录只按基础查询查出的 product_id 关联，并携带同一 store/sku/offer_id/product_id。基础失败不查询附属数据，某附属失败保留其它结果。

## 来源、替代关系和未验收项

依据任务给出的四个已核实方法及 B01 resolve、B02 show 契约实现可选只读适配；参考路径仅作需求背景，未访问原仓，也未验证 MCP 版本。实际只读来源在用户启用后为已安装 MCP 的 Seller 响应；这不是夹具伪装的平台实测。`observed_at` 是本地采集开始时刻，并非平台更新时间。`sources` 记录每源操作、数量、页数和失败，整体 missing_reasons 汇总缺行/关联异常。

完整度最多为 `requested_objects_only`，不代表店铺全量、字段完整或全部库存仓覆盖。平台显式分页元数据、重复游标处理、限流细分与自动分页尚未集成；附属满 100 项标记 pagination_not_proven，不生成全量结论。基础源原始字段通过 raw 暴露，并不保证商品必有描述、媒体、model 或状态；字段语义由 catalog 继续判断，缺字段不得推断为完整。MCP 错误统一为固定原因，不能据此宣称已区分套餐和权限。

测试全为假传输，含 resolve/show、乱序关联、多标识冲突、缺源、元数据变化、禁止写方法/嵌套确认、越店、缺二进制和文本内容解包。可由监督者在项目根运行：

```text
python3.12 -m unittest readonly_mcp.test_readonly_mcp
python3.12 -m unittest discover
```

本实现者未运行测试、未启动真实子进程、未读凭据、未联网。真实协议互操作、外部二进制最小环境、权限、超时/断流、原始 CLI 集成和产品字段语义仍未验证。没有生产写入入口。卸载/代码回退只需移除本包及 core 的可选集成，不涉及业务恢复。
