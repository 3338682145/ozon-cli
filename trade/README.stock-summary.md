# stock show：旧 284 print_summary.py 的离线替代

新增 R 分支，沿用 core 注册表；不访问网络、凭据或执行写入。不影响既有 fixture stock show/history/set/coverage 分支。

```text
python3.12 -m core stock show --archive-kind stock-summary --store demo --archive-store archive-demo --snapshot summary.json
```

四个来源/店铺参数必须显式来自命令行、值为单个非空字符串。`archive-kind` 仅支持 `stock-summary`。`archive-store` 必须逐字等于文件 `store_name`（不去空格、不模糊匹配）；这是操作者声明此归档属于 `store`，不是经平台核验的归属。内部店铺标识与归档显示名可以不同。输出不回显归档显示名、文件路径、企业名、姓名或其他自由文本。

不支持与 live、fixture（包括空夹具路径）、input、source、商品/仓库/scheme、分页、时间窗口、tz、include、执行/计划等任何未消费参数混用；直接 handler 传入非空 data 也拒绝。允许格式/输出/状态目录及内部 row_id；状态目录不被此分支读写。仅 `stock show` 注册归档选项；单独 snapshot 不会退回普通库存查询。

## 合成输入 summary.json

```json
{
  "store_name": "archive-demo",
  "legal_name": "Synthetic company — ignored",
  "total_lingerie_skus": 1,
  "items": [
    {
      "offer_id": "001-style-S",
      "product_id": 101,
      "fbs_present": 3,
      "fbo_present": 5,
      "fbs_reserved": 1,
      "fbo_reserved": 2,
      "price": 12.50,
      "currency": "RUB"
    }
  ]
}
```

仅输出 records 白名单：offer_id、product_id、四类数量、price、currency。price 转为无浮点误差的十进制字符串，币种逐项保留；不计算跨币种金额。records 按 offer_id 排序。totals 分别相加四类数量；by_style 取 offer_id 按 `-` 分割后的第二段，第二段缺失或为空归入 `other`，含 variants（行/变体数）及四类件数。present 是现存，不叫可售，也不减 reserved 推算可售。

身份须为非空 offer_id 与正整数 product_id；任一身份重复拒绝。四类库存须为非负 JSON 整数，拒绝布尔值、小数、缺失、负数；金额须为非负有限 JSON 数值，币种须非空字符串。非法结构整体拒绝，不填零、不跳过损坏商品。total_lingerie_skus 必须是非负整数，与行数不符则保留明确缺口；绝不据此推断完整。

文件限制：8 MiB，普通文件，拒绝符号链接（含父目录）与硬链接、`..` 路径、重复 JSON 键及非有限常量。逐层描述符打开避免跟随链接；依赖 Python 3.12 的 POSIX 文件接口。

无论汇总是否吻合，始终 `partial`、`complete=false`，保留归属未核验与来源完整度未知缺口。此替代仅覆盖归档库存汇总；不代表平台当前库存、实时查询或实店验收。

## 回归及未验项

新增 `test_stock_summary_archive.py` 使用临时合成文件覆盖排序/款号/件数、隐私白名单、同店精确声明、混源及未消费筛选、非法数量/身份/结构、声明数量差异、重复键、非有限数值、文件大小和链接拒绝。监工可从项目根运行 `python3.12 -m unittest trade.test_stock_summary_archive` 及完整 discover。本实现者未运行测试，未访问真实归档或生产；core 全流程与既有回归需监工统一实测。
