# A03 · Seller doctor 专用只读证据（rev70）

入口：`python3.12 -m core api doctor --api seller --store S --live seller`。

core 负责专用只读查询；api 包不新增网络、凭据读取或通用透传。
在查找本地 Swagger 之前，仅此组合可消费 core 提供的：

```json
{"seller_probe": {"available": true, "scope": "seller_info_only"}}
```

此为适配器内部供给契约；上例仅是合成数据，不是平台实测证明。
真实入口的来源隔离、禁止 fixture/live 混用和授权由 core guard 负责。
仅有该数据而没有 `live=seller` 不改变旧离线 doctor 行为。

成功输出 `status=ok`、`scope=seller_info_only` 和固定白名单检查：
`POST /v1/seller/info` 已由上游只读探测。`network_requests=1` 表示该
上游探测的一次业务请求，不表示 api handler 再发送一次。
不复制原始响应、令牌、公司资料或供给数据中的额外字段。
店铺参数仅是输入标签，不证明真实店铺别名、订阅类型或其他 API 权限。

证据缺失、available 非严格布尔 true、scope 不符均 blocked。
非 Seller API/live、缺单值店铺、附带 method/path 或 fixture/历史窗口
同样阻断，不把 seller/info 成功推广到其他方法。阻断分支不发送请求；
其 network_requests=0 不能代替 core 对上游失败请求的计数与诊断。
旧离线诊断、Swagger 发现和 api call 路径保持不变。

## 合成回归与剩余验收

新增 `test_doctor_probe.py`：成功绕过索引、无发送、缺证据、错误范围、
严格布尔、敏感字段不回显、离线与 call 回归、apply 拒绝。
监工可从项目根运行：`python3.12 -m unittest api.test_doctor_probe api.test_api`。
本实现者未运行测试；真实免费只读探测和 core 入口整链验收由主代理执行。
未验证真实店铺、订阅、生产权限；无生产写入入口或授权。
