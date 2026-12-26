# core 第二轮修复说明

仅改 core；无生产写入、凭据读取或真实适配器调用。本轮未执行测试（无 shell，由监工统一运行）。

## 变更

- `cli.py`：显式 CLI 店铺是范围边界，输入行不可扩大；无 CLI 店铺仍支持行店铺。业务调用的 options 商品标识和店铺同步为当前行标量，避免跨店或重复标识误传。
- 重复 sku/offer-id/product-id 按位置展开；重复维度须等长，不做标识笛卡尔积；CSV 空标识忽略。店铺重复仍支持分店只读。
- W 冲突使用本地 `data.products` 的同店商品映射，结合命令及仓库/履约/活动/计划影响范围；异仓 stock set 不互相冲突。缺商品映射时不猜测别名关系，仍依赖业务校验及 safety 兜底。
- safety 返回 blocked 且空 items 时，保留原拒绝原因，补逐项 blocked，不用预览冒充拒绝结果。
- 顶层 history_filter 仅负责公共 history 数组；无公共数组时标记 delegated，不再否定 growth 自己的历史快照。各域仍负责历史来源及截止窗口验证。
- `product show/resolve --source mcp --store demo --sku 001` 可调用已存在的 `readonly_mcp.collect`；仅显式 CLI 开启、单店、当前只读，不允许夹具、snapshot、历史窗口及 history/keywords 混用。整批检查在适配器调用前完成；输入行不可单独开启 MCP（含 api call）。其他命令不新增适配入口。
- `mcp_data.py`：纯数据转换，把 base raw 的 images/model_info/statuses 和属性实际数组转成 catalog 可读形状；保留 raw、来源、缺失；失败不回退夹具，异常正文不输出。
- 输出文件保护扩展至 patch/snapshot/draft/inbound-plan 等专用文件参数及输入行文件，含解析路径及硬链接同文件检查；`--plan` 仍由安全层使用。

## 回归与验收

新增 `test_round2.py`，全部使用临时文件、合成数据和 mock，保留首轮测试。覆盖店铺范围、标识展开与混合 CSV、别名价格冲突与异仓库存、空 safety 拒绝、域历史委托、MCP 转换/来源批次拦截/错误脱敏，以及业务文件输出覆盖拒绝。

监工从项目根执行：`python3.12 -m unittest discover`。此文不声称通过。

未验证：真实 catalog/growth 新版联调、真实 MCP 元数据与权限/套餐、真实平台只读、生产写入（本入口仍禁止）。MCP 来源仅表示所用适配入口，不表示平台实测验收通过。映射缺失、跨来源商品身份和扩展业务影响范围仍须由对应业务模块及 safety 保守阻断。
