# ozon 统一入口（bin）

Python 3.12 标准库。仅增加入口层，不实现业务查询、网络、引擎执行或生产写入。

## 安装与调用

监工为 `bin/ozon` 设置可执行位，并把所需命令软链指向该文件。本实现者未执行 chmod 或创建软链。入口通过 `Path(__file__).resolve()` 找到项目根，放到 `sys.path` 首位，设置 `sys.dont_write_bytecode=True`，不改变调用者 cwd。因此所有相对输入、输出和配置路径仍相对调用者目录。

```text
ozon --help
ozon product show --store demo --sku 001 --fixture demo.json
ozon fbo list --store demo --fixture orders.json
ozon fbo show --store demo --posting example --fixture orders.json
ozon fbo export --store demo --days 7 --fixture orders.json
ozon finance transactions --store demo --days 3 --fixture finance.json
ozon ops daily --store demo --days 2 --as-of 2020-01-03T12:00:00Z --fixture history.json
ozon doctor
ozon doctor --contracts --mcp-root /synthetic/ozon-mcp
ozon doctor --tools --store demo
```

示例仅说明语法，不是平台实测。普通二词命令原样交给 `core.cli.main`，保留输出流与退出码，不启动 doctor、不补默认日期、不自动开启任何数据源。`--help` 在 core 帮助之后追加入口能力。现有 core 禁写、仅显式模拟、来源选择、批量、导出与文件覆盖保护仍由 core 负责。

## FBO 与日期

- `fbo list/show/export` 仅改写为 `order list/show/export --scheme fbo`。显式同值 scheme 可保留；冲突、重复 scheme、不支持动作、任何输入行 scheme 都拒绝。FBO 别名不会改变来源；真实 Seller 只读仍须显式 `--live seller` 并满足 core 的所有限制。
- `--days N` 仅支持 order/fbo list/export、finance transactions/accruals/export、ops daily。展开为成对 `--from/--to`，含首尾日。
- 只有显式使用 `--days` 才补默认 `--tz Europe/Moscow`；显式 IANA 时区优先。有 `--as-of` 时按其在目标时区的日期计算，否则按当前日期计算。拒绝无时区或未来截止、非正整数、重复 days/tz/as-of、混用 from/to、日期下溢。
- 使用 days 时输入行不能含 days/from/to/tz/as_of（兼容连字符键）。别名和 days 的输入检查使用 core 的 JSON/JSONL/CSV 读取器；即使行值与 CLI 一致也拒绝这些覆盖。
- 无 days 的原命令日期默认完全不变；业务模块和 live guard 仍可拒绝本身不支持的历史参数，不会绕过其规则。

## 离线 doctor

路径统一使用并行包 `ozon_runtime.get_path(key, default=None)`；环境变量 > 显式 `OZON_CLI_CONFIG` JSON > 默认值的解析、类型检查由该包负责，不另写配置解析器。其 `ValueError` 以脱敏参数错误拒绝，退出 2。

检查固定适配器依赖的可发现性，以及：

|配置键|检查|
|---|---|
|OZON_DATA_SCRIPT|文件存在、history_reads.reader.SCRIPT_SHA256 匹配；默认 reader.SCRIPT|
|OZON_DATA_HOME|目录存在|
|OZON_CLI_MCP_BIN|文件存在；不运行二进制|
|OZON_FINANCE_PROFIT_FILE|finance.local_profit.ENGINE_SHA256 匹配|
|OZON_AGENT_ROOT|finance.local_quote.PINS 所列文件逐项匹配|

仅导入本项目固定诊断元数据模块，不导入或执行外部引擎代码。文件 hash 读取上限 16 MiB；路径须绝对且配置目标本身不是软链。凭据仅输出布尔提示：`seller_configured` 对应 OZON_CLIENT_ID 与 OZON_API_KEY 均存在；`store_binding_configured` 对应 OZON_CLI_STORE 存在；`performance_configured` 对应 OZON_PERFORMANCE_CLIENT_ID 与 OZON_PERFORMANCE_CLIENT_SECRET 均存在。不输出值、店名、配置路径或外部异常。新增绑定和 Performance 提示不参与既有成功判定，也不验证凭据有效性。普通离线 doctor 不创建状态目录，不调用业务 collect，不启动进程，不联网。

`--contracts` 调用 `readonly_mcp.contract.audit(root)`。root 优先级为显式 `--mcp-root` > runtime 解析的 `OZON_CLI_MCP_ROOT` > 当前用户 `~/work/ozon-mcp`。为避免外部审计详情泄露路径和店名，`contracts` 保留 status，checked 归一为数量。有效 checks 的 operation_id 必须全部属于 bin/doctor_reports.py 的固定只读白名单；逐方法仅保留固定词表内的 status、lifecycle、request_body_check、reasons。issues 保留白名单 operation_id 与固定 reason，未知原因替换为 contract_issue，未知操作不输出其标识。limitations 固定声明嵌套约束、类型、实时可用性与权限未验证，不接受外部文本。陌生或旧测试结构仍返回原有 count-only 脱敏形状，不添加 checks；异常/无效契约关闭式标为 blocked。此包装不输出审计原始 prose 或 locators。白名单为显示策略，不扩展调用权限；新增适配器方法须另行审核后更新显示白名单。`--mcp-root` 只能与 `--contracts` 同用。

### 显式工具目录入口

`ozon doctor --tools --store S`（也支持 `--store=S`、参数换序）是独立入口：严格仅接受一个 --tools 与一个非空 store，拒绝重复、控制字符、其它参数及与 --contracts/--mcp-root/--input/--live 等混用。验证参数后只调用 `readonly_mcp.tools_catalog.inventory(store)`，不运行普通 doctor 或 core，不顺带调用任何业务。此显式入口可以由适配器启动 MCP 初始化并执行 tools/list；不执行 tools/call。保留目录结果及状态，ok/partial/blocked 分别退出 0/4/3；异常仅返回固定脱敏 blocked 原因。工具名只是发现结果，不授予调用权限。实现者未实际启动或联网。

所有离线检查齐全且匹配返回 ok/0；依赖、文件、凭据、pin 或审计有缺口，顶层 partial/4。审计的 blocked 保留在 contracts 内。普通业务命令不受未配置可选能力影响。doctor 的文件匹配不代表平台权限、协议兼容或业务完整度已验证。

## 文件与待验项

- `ozon`：无后缀可执行脚本（可执行位由监工设置）。
- `__init__.py`、`launcher.py`：入口、参数改写与脱敏离线诊断。
- `test_launcher.py`：原测试保持不变。
- `doctor_reports.py`：固定白名单审计投影。
- `test_doctor_reports.py`：合成方法定位/生命周期/局限、陌生结构兼容与恶意复合字段脱敏、tools 严格参数/独立调用/退出码、凭据布尔提示及 FBO/days 边界回归。

监工在项目根执行：

```text
python3.12 -B -m unittest bin.test_launcher bin.test_doctor_reports
python3.12 -B -m unittest discover
```

本实现者只有 edit/write 工具，未读取现有目录、未运行测试，不能声称已复现或通过回归，也未确认既有文件差异。需监工核对并发基线及已有测试保留情况。尚需验证真实 core/ozon_runtime/audit 契约、直接执行与软链启动、非项目 cwd、完整集成测试。平台数据、外部脚本替代性、真实引擎执行和凭据有效性均未验证。本补丁不是旧脚本全面替代的验收证据。
