# Accrual 专用只读传输（第二轮修复）

## 原因与范围

任务提供的本地 Swagger 核对结果：`GetFinanceAccrualByDay.date.pattern` 是字面空格 `YYYY-MM-DD`，无法匹配真实日期，且 `last_id` 被强制必填；原 OPS 首次仅传 date，续页才加 last_id。因此增加**显式选择**的单接口直连，不修改 Swagger、不扩大通用 `call` 的原四项白名单，不跳过权限发现，不在失败后切换传输。

默认（未设置环境变量）或 `OZON_CLI_ACCRUAL_TRANSPORT=mcp`：仍走原 MCP describe + call。设为 `direct` 时：仍先校验 `_identity`（店铺、原环境凭据），再要求 MCP describe 的 operation_id、api、method、path 四项及 safety=read 全部精确匹配，成功后仅此方法直连。空字符串或其他模式阻断；其他方法不受此专用开关影响。MCP 不可用或 describe 不匹配时，不会绕过。

## 用法

由用户在授权的本机进程环境设置：

```text
OZON_CLI_ACCRUAL_TRANSPORT=direct
```

同时需要既有 `OZON_CLI_STORE`、`OZON_CLIENT_ID`、`OZON_API_KEY` 和受信的绝对路径 `OZON_CLI_MCP_BIN`。不要将凭据写入命令、文件、日志或结果。

业务层既有调用示例（demo 为虚构店铺；这不是联网验收记录）：

```python
from readonly_mcp import seller_read
first = seller_read('demo', 'GetFinanceAccrualByDay', {'date': '2026-12-01'})
# 仅在业务层从上页获得真实游标后续页：
# seller_read('demo', 'GetFinanceAccrualByDay',
#             {'date': '2026-12-01', 'last_id': cursor})
```

只接受有效公历 `YYYY-MM-DD` 和可选字符串 last_id；不补空游标，不自动分页。具体 CLI finance 参数仍由 finance 包维护，本修复不改动该包。

## 传输与精度

- 标准库 `http.client.HTTPSConnection`，固定 `api-seller.ozon.ru:443`，POST `/v1/finance/accrual/by-day`，系统默认信任库、证书验证与主机名验证。
- Client-Id / Api-Key 取原环境；JSON 仅含已校验的 date 与可选 last_id。
- 不使用代理环境、不建隧道、不跟随重定向、不重试、不自动回退；一次调用最多发送一次专用业务请求。MCP 仍会收到 describe，不会收到该模式下的 call。
- 15 秒截止检查及有限 socket 超时；最多读取 4 MiB（允许额外读取一个字节用于判断超限）。拒绝压缩编码、非法 JSON、非有限数及不完整长度。
- JSON 小数 token 保留为**精确字符串**，包括尾零；整数保留 Python int。调用者以 Decimal 做金额计算，不得转 float。返回平台业务字典，不自行引入 MCP envelope。
- 不记录日志；网络、HTTP 和解析错误只返回固定错误分类，不透出服务端原文、异常原文、凭据或请求体。失败需用户另行诊断，不自动切换到其他传输。

## 回归与验收缺口

新增 `test_accrual_direct.py` 使用合成 MCP 与 HTTPS mock：固定目标/TLS/请求体、首屏和续页、精度、五项元数据、身份及参数拒绝、未知模式、默认 MCP、不扩大权限、重定向/429/5xx、超限/损坏响应、截止及异常脱敏。

监工可从项目根执行：

```text
python3.12 -m unittest readonly_mcp.test_accrual_direct
python3.12 -m unittest discover
```

本实现者没有执行测试、启动 MCP 或联网；真实免费只读验收由获授权监工进行。未核实平台实响应结构、业务分页完整性与 finance 层联调，不能据此宣称 J01 或旧脚本完整替代。生产写入权限保持禁止。撤销专用传输只需移除环境变量（恢复 MCP，不代表修复其 Swagger 校验）。
