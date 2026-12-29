# 复验两店离线采集

在 macOS 的仓库根目录运行。需要已安装的 MCP Python 环境和当前系统用户目录中的 `work/ozon-runtime/data/bin/ozondata`。缺少导入器时测试失败。

```sh
PY="$HOME/work/ozon-mcp/.venv/bin/python"
POLICY='(version 1)(allow default)(deny network*)'
sandbox-exec -p "$POLICY" "$PY" -B -m offline_pilot
sandbox-exec -p "$POLICY" "$PY" -B -m unittest -v offline_pilot.test_pilot
```

第一条演练命令在一个独立临时目录内跑两轮。退出时清理该目录，再执行会开始新的演练。脚本只使用合成店铺和本地接口契约，不读取店铺配置。它通过 `cli.main` 调用 `--machine`，在网关传输处返回合成响应。只有入库阶段调用本机 OzonData，子进程的 `HOME` 和 `OZON_DATA_HOME` 均指向临时目录。

- 第一轮应显示 `collected=10`、`ingested=2` 和 `new_ready=true`。每店采集商品清单、库存、价格、FBS 订单和 FBO 订单。清单写入商品绑定，库存和价格保留实际采集时间。订单按莫斯科时间 2026 年 1 月 2 日 00:15 的前一个完整日查询。
- 第二轮应显示 `collected=0`、`ingested=0` 和 `new_ready=false`，两店各自的 `run_id` 保持不变。双店回执、来源摘要和行数一致后才写一次本地 `ready.json`。
- 两店合计 4 条商品绑定和 13 条观察行，其中库存 4 条、价格 4 条、FBS 4 条、FBO 1 条。订单数按商品行计。第二店 FBO 返回完整空列表。导入器不会为其生成观察行，试点将快照摘要写入批次，不据此推断创建日销量为零。

测试会在第一店提交后强制退出采集子进程。新进程可在同一演练目录读取 `ingest_runs` 回执，只采第二店。其他用例检查并发重复启动、第二店失败后续采、跨日隔离、来源和观察行损坏，以及拒绝错店、投影和不完整结果。试点不连接真实店铺或正式库，不处理主机掉电和跨主机调度。

采集和重启时，Python 先取得同一演练目录的文件锁。导入子进程继承锁，父进程提前退出时，重启的采集器仍须等导入结束再查回执。只有空库或没有该批次回执时才尝试导入。来源摘要、回执行数或批次不匹配时直接停止。当前演练用普通 Python，不依赖 DBOS。
