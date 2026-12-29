# Ozon CLI

这是本地 Ozon CLI 的首份私有源码快照。包含 Python 3.12 入口、业务模块、只读适配器、合成样例和离线测试。工作区仍在独立开发。内部任务记录、脚本盘点工具、真实回执、店铺配置和凭据均未随快照发布。

## 本地验证

在仓库根目录运行 `bin/ozon --help`。未安装执行入口时可用 `python3.12 -B -m core --help`。

用 `bin/ozon supply items --store demo --supply-id s1 --fixture trade/example.json` 检查送仓单样例。预期返回 SKU 001，单据件数 3，来源为本地样例。样例无法证明线上接口权限或完整性。

用 `python3.12 -B -m unittest discover` 运行离线测试。临时目录及其上级目录需要避开符号链接。首次快照使用真实绝对路径作为 TMPDIR，839 项中 838 项通过，1 项外部利润引擎对照跳过。

## 接口边界

[入口](bin/README_launcher.md)的 fbo 别名用于销售订单。送仓单使用 [supply 命令](trade/README.md)，真实读取需显式指定店铺和来源，受[只读适配器](trade_reads/README.md)限制。已实现受安全闸门约束的多商品包/分页读取；当前 MCP 将 Bundle 标为 write，真实商品明细仍被阻塞且件数为未知，详见 [FBO 送仓查询](trade_reads/FBO_SUPPLY.md)。禁止将生产密钥、原始订单或本机维护资料写入仓库和 issue。
