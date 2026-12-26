# 第二轮：total 与筛选范围回归

仅修改本包 implementation.py、test_ad_reads.py；本文件为补充说明，不替换既有 README。

## total

分页 total 接受非负整数或仅含 ASCII 0–9 的非空字符串，允许前导零；字符串规范化为整数后比较跨页总数。拒绝布尔、浮点、符号、空白、小数、指数及 Unicode 数字。原有 inconsistent_total、短页、重复页、重复对象、未知续页和 max-pages 保护保持不变。转换超过运行时整数长度限制时安全返回 inconsistent_total，不泄露响应。

## scope

- campaigns：campaign_id、state、adv_object_type 发送为服务端筛选；返回非空记录逐项验证这些筛选，缺字段或不一致返回 campaign_filter_not_honored，不提供全店结果冒充筛选结果。空列表只表示平台返回空结果，不构成独立的平台筛选正确性证明。
- products：仅支持明确 campaign_id；state、adv_object_type 和单品/策略筛选在 OAuth 前阻断。
- limits：平台入口本身为全店读取，随后明确按 campaign_id 本地筛选。meta.request_scope 与 result_scope 区分实际读取范围和输出范围，filter_application 标明本地筛选。不能保证只读单计划的服务端传输范围；需要这种保证时不得使用 limits 入口。
- 单品和策略筛选保持零请求拒绝，不允许静默忽略后查询全店。

## 新增合成回归

覆盖首批 10 条且 total="10"、字符串/整数混合总数、前导零、空列表 total="0"、非法 total、跨页总数变化/小于已取数、短页、重复页、未知续页和页数截断；覆盖未处理筛选零请求、返回筛选不匹配及 limits 范围声明。已有分页测试的模拟响应补齐其所声明的 state/advObjectType。

未运行测试：当前仅允许 edit/write，无执行工具。由监工从项目根执行 python3.12 -m unittest ad_reads.test_ad_reads。全部网络调用在测试中 mock；本轮未联网、未获取凭据、未执行任何业务或生产写入。真实平台回归及 CLI 集成仍待监工验证；不据合成测试宣称旧脚本完整替代。
