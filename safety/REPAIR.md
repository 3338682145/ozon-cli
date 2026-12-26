# safety 第二轮修复记录

仅改 safety：guard.py 定点修改；新增 identity.py、test_safety_regressions.py 与本文。原 test_safety.py 保留。

- 已有状态目录必须属于当前用户且权限恰为 0700；已有状态文件必须属于当前用户、为单硬链接普通文件且权限恰为 0600。不再 chmod/fchmod，不截断已有文件；不安全则 ValueError。拒绝目标符号链接及硬链接文件。共享目录请另选新私有目录，不由 CLI 修改权限。
- 计划文件采用不覆盖发布；存在时先校验文件安全性及内容一致性。加载计划亦拒绝硬链接。
- 身份从行、impact、request（递归包含 payload/product）、payload、before 提取，保留标识字符串和前导零；按批次闭包识别别名桥接。price set 同商品不同请求拒绝签发。stock set 按仓库/履约方式，广告单款按 campaign_id 与商品，活动按 action_id（排队另含日期）区分范围。计划级广告按 campaign_id。未知标识关联不能凭空推断，仍依赖模块提供已解析身份。
- 新回归覆盖共享权限不变、内容不截断、软硬链接拒绝、trade 形状的别名冲突、before 别名桥接、库存/广告/活动粒度，以及成功/失败/未知/未发送混合批次。混合批次在 issue_confirmation 阶段断言 blocked 且不输出凭证，尾项独立计划可另行批准。

来源仅为任务提供的静态快照和合成数据，不代表平台实测。未联网、未执行生产发送、未安装。无 shell，未运行测试；由监工从项目根运行 `python3.12 -m unittest discover`，重点检查原用例与新增 safety.test_safety_regressions。真实 CLI/core 集成由对应实现者验证。

风险/缺口：本地 POSIX 路径检查不替代防御同 UID 恶意进程的完整目录描述符沙箱；父目录链应由运行环境信任。身份提取依赖预览中的正确关联，不查询平台或建立映射数据库。生产发送始终禁用；仅封闭模拟器。代码回退只撤销本轮文件改动，不删除状态账本，不重放业务请求。
