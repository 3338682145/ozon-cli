# ozon_runtime：显式路径解析

公共接口：`from ozon_runtime import get_path`，调用 `get_path(key, default=None) -> str | None`。仅依赖 Python 3.12 标准库，不导入业务包、不执行脚本、不读取凭据、不联网。

## 优先级与失败行为

1. 同名环境变量存在时直接校验并返回；显式空串报错，不读取配置。
2. 否则，仅当环境变量 `OZON_CLI_CONFIG` 存在时读取其指向的 JSON 文件。空配置变量同样报错。整个配置对象必须有效，不仅校验当前请求的键。
3. 有效配置缺少所需键，或未设置配置变量时，使用 default；default 为 None 返回 None，Path 转为字符串。default 也必须是绝对字面路径。

允许的键只有：

- OZON_CLI_MCP_BIN
- OZON_CLI_MCP_ROOT
- OZON_DATA_HOME
- OZON_DATA_SCRIPT
- OZON_FINANCE_PROFIT_FILE
- OZON_AGENT_ROOT

未知键（包括凭据键）一律拒绝；JSON 顶层必须是对象，禁止重复键、非字符串路径和非标准 NaN/Infinity。路径必须非空、绝对，不含 NUL、`$` 或 `~`；不展开变量、不展开用户目录、不补全相对路径。路径值不要求已存在，亦不执行目标。环境变量只检查当前请求的键，不扫描其他环境变量。

配置文件最多 16384 字节，UTF-8，必须为当前实际用户所有的普通文件，不得组可写或其他用户可写。拒绝末级符号链接，使用 O_NOFOLLOW/O_NONBLOCK 打开，再校验文件身份与权限，读取前后校验元数据。上级目录按操作系统规则解析，不宣称沙箱或对恶意同 UID 进程提供完整隔离。实现面向项目现有的 macOS/Linux POSIX 环境；缺失必需系统接口时拒绝配置读取。

所有配置、路径、权限和解析异常统一 `ValueError("Invalid runtime path configuration")`，不回显路径、内容或底层异常，不回退；未配置且没有默认值不属异常。没有缓存，也不隐式查找配置文件。配置中的目标程序是否可执行、数据文件内容及其业务权限由调用模块另行验证。

合成配置示例（不是平台实测）：

```json
{"OZON_DATA_HOME":"/synthetic/data","OZON_CLI_MCP_BIN":"/synthetic/bin/reader"}
```

## 验收边界

新增 `__init__.py`、`test_runtime_paths.py`、本说明；不修改其他包、不实现 doctor、不接入任何真实业务调用。测试覆盖优先级、显式空值、默认 Path、全配置校验、未知/重复键、路径限制、文件大小/编码/类型/所有者/权限、符号链接、文件身份替换及不缓存。

无 shell 权限，实施者未运行测试，也未在当前文件系统复现缺陷。监工可从项目根执行 `python3.12 -m unittest ozon_runtime.test_runtime_paths` 及全量回归。其他并行模块的实际接入、生产环境兼容性和并发恶意文件修改防护均未实测；本改动不构成业务只读来源或旧脚本替代的验证证据。
