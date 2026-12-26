# H05 第二轮修复补充

仅修复共享计划单款控制不可用的阻断输出；其余入口和原有样例、测试不变。

## 来源与替代

需求 H05：共享计划不能单独控制时，展示全部影响并阻断，不得扩大至全组。本地 `implementation.py` 现在直接返回 impact；`service.py` 不再覆盖它。未接入旧脚本发送链或生产平台。

`example_h05_shared.json` 为独立合成快照，非平台实测：products 含 001、002 两个商品；growth.campaigns 与 campaign_members 是 complete/observed_at/records 信封，shared01 实际列出两名成员，member_count=2，control_granularity=campaign。

## 本地验收调用（项目根）

```text
python3.12 -m core ads remove --store demo --campaign-id shared01 --sku 001 --fixture growth/example_h05_shared.json
python3.12 -m core ads bid --store demo --campaign-id shared01 --sku 001 --bid 5.00 --unit RUB/click --fixture growth/example_h05_shared.json
python3.12 -m unittest growth.test_h05_shared
python3.12 -m unittest discover
```

参数沿用原接口：store/campaign-id/sku 为字符串（保留前导零）；bid 为正数；unit 为出价单位；fixture 为本地 JSON 路径，也可用模块 snapshot 参数。不提供 apply，不进行任何发送。

预期逐项 status=blocked，requests_sent=0；impact.members 为 [001,002]（字符串），scope=blocked_campaign_wide_effect，requested_scope=single_sku，保留请求的 SKU 与计划编号。该 scope 仅警示潜在整组影响，不是批准范围；side_effects=[]。无 request、before 或 after，不生成替代整组请求。完整成员清单仍是前置条件，缺页或数量不符继续按原逻辑阻断。

该分支 sources 仅保留固定来源元数据及 store/campaign_id/sku 对象引用，不回显原始记录中的密钥、买家原文、自定义元数据或自由格式 provenance。对象编号视为非敏感引用，夹具不应将凭据放入编号字段。

## 回归与缺口

新增 test_h05_shared.py 覆盖两个入口、三种成员动作、多成员清单、确定性、输入不变、无请求、敏感字段不回显、本地文件以及缺清单/数量不符。保留原有 test_growth.py。

本轮未运行测试（无 shell），需监工统一执行。实际只读权限、平台单款控制能力、生产写入及传输计数均未验证；本模块无传输适配器。代码恢复可撤销两处修改并移除本补充及新增测试/样例；没有业务写入需要恢复。
