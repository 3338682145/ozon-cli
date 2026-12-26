# safety · 离线写入安全边界 v1

Python 3.12 标准库；仅本包文件。实现依据为 TASK 第 2、3、6 节，**未访问**所列旧仓/MCP 路径，未复用其中任何发送器。没有网络库、凭证加载器、外部适配器、生产开关或生产发送实现。所有“受理/生效/计数”均是封闭模拟器的合成结果，不能作为平台实测证据。测试文件已交付，**未运行**。

## 接入 core

```python
from pathlib import Path
from safety import run
result = run(command, options, rows, fresh_previews, Path(state_dir))
```

- `command` 是注册表中的二词 W 命令。`guard.WRITE_COMMANDS` 按 TASK 副作用显式列出 W 动词，不依赖 HTTP 动词或 MCP 标签。未知/R/P 直接 blocked；本包不导出业务 COMMANDS，不提供通用 JSON 执行入口。
- options 键为下划线形式；开关必须是 True/False，不接受字符串 `"true"`。行参数由 core 合并，行优先。业务参数和标识格式、对象归属、多标识一致性、权限及套餐由业务模块重新核验，不能把缓存旧预览直接当 fresh_previews。
- rows/plans 是等长非空列表，按输入行顺序。每个活跃 plan 必须 status=preview，含 before、after、非空 impact 清单、**单个**非空 request dict。before=after 必须由业务模块返回 skipped。skipped 无发送意图；混合结果保留行位置。显式 failed/blocked/pending/partial 依赖不允许签发。
- 写入一次只允许一个非空字符串 store。标识保持字符串及前导零。同店同标识对应不同请求时整个批次 ValueError；完全相同请求组合并，只发一次并记每个成员。跨标识别名冲突需业务解析器证明，safety 不猜对象关系。
- `run` 默认只持久化**私有本地计划摘要**，返回 status=preview、items 原业务预览、plan_file、plan_digest、safety_plan、send_count=0。不读输入确认、不发送、不自动签发。全 skipped 返回 skipped。
- core 须保留 safety 返回的 plan_file/plan_digest/safety_plan 元数据，不可只保存 items。`--plan` 使用 plan_file 指向的 safety 文件；也接受顶层含相同 safety_plan 的 core 导出 JSON。纯业务预览 JSON 无登记记录不能执行。
- apply 必须同时 `apply=True, simulate=True, confirm_stdin=True, plan=<本地路径>`。不带 simulate 永远 `real_transport_always_disabled`。旧 yes 拦截。`simulate_enabled=False` 可作为额外离线禁用开关，不构成任何生产权限。
- 参数问题 raise ValueError；安全拦截返回 blocked。调用方把文件系统/SQLite 错误视为失败，**不可回退到无日志发送**。`InjectedCrash` 是故意留给故障验收的异常，不要据此重试 run。
- 只哈希 row_id 之外的业务行（实际不保存 row_id 原文），排除 apply/plan/confirm_stdin/simulate/simulate_fault/simulate_enabled/state_dir/out/format/input/fixture/yes/confirm_fd 这些执行或 I/O 控制。整个业务预览、请求、成员顺序、店铺和命令均绑定摘要。因此权限版本、依赖、原值、目标、影响、身份等任何被业务预览报告的变化都会失效。

**业务模块义务**：完整列出身份、当前版本、依赖来源/时刻、单位、副作用、不可逆项、恢复条件、回读方法和全量成员；缺来源应 blocked/partial，不可把 fixture 冒充实时平台。safety 校验共同结构和显式失败，不能独立证明各平台影响清单语义完整或从未报告的权限变化。真实发送因此始终禁用。

## 人工复核与安全传递单次确认

公开 API：

```python
review_plan(plan_path, state_dir)
issue_confirmation(plan_path, state_dir,
    reviewed_digest=<人工已核对的64位摘要>, reviewer=<人工标签>,
    credential_stream=<调用方创建的私有管道写端文本流>)
```

`review_plan` 返回脱敏成员摘要；复核人必须同时核对原业务预览中的实际值、身份、版本、来源及全量影响，不能只看哈希。签发是单独的显式人工操作，run 不会代签。无自动白名单、调度批准、配置批准或 `--yes` 替代。reviewer 仅保留摘要；不是身份认证服务，也不是多人员审批系统。

凭证使用 secrets 的 256 位随机值，一次有效 1800 秒，绑定已登记的精确计划。数据库只保存凭证 SHA-256 摘要；返回 JSON、审计及 CLI 参数不出现凭证。重签会撤销该计划此前未消费凭证。已启动的计划拒绝重新签发。交付失败时立即撤销新凭证。进程在交付前死亡时，凭证不可获取且最多自然存活 30 分钟，可重新签发撤销。

系统级接收端只允许非标准 FD 的私有 pipe/socket，禁止普通文件和 stdout/stderr。StringIO 仅用于隔离的合成客户端/单元测试，不得日志输出或保存其内容。调用方负责不把管道复制给日志器或无关子进程。禁止 shell 参数、环境变量、命令替换或结果字段携带 token。

项目根的独立管理入口：

```text
python3.12 -m safety --state-dir <私有目录> review --plan <plan_file>
python3.12 -m safety --state-dir <私有目录> issue --plan <plan_file> --reviewed-digest <已人工核对摘要> --reviewer <人工标签> --credential-fd <私有管道写端FD>
python3.12 -m safety --state-dir <私有目录> inspect
python3.12 -m safety --state-dir <私有目录> recover [--batch-id <id>] [--timeout 180 --interval 10]
```

上面的 FD 必须由受信客户端建立并安全继承，不能直接复制为无管道的 shell 命令。issue 的 stdout 只有非敏感元数据，写端凭证由管道送入 core `--confirm-stdin` 的 stdin；凭证行带换行，不回显。若 input JSONL 使用 stdin，core 应拒绝同时把 stdin 当凭证流；应先用文件输入业务行。

## 持久化、单发与恢复

本地目录 0700，普通状态文件 0600；拒绝直接符号链接及状态文件硬链接。SQLite `synchronous=FULL`、事务及非阻塞 flock 排他锁；并发只有一个执行者，其余 blocked/executor_busy。要求受信当前用户的本地文件系统，不支持 NFS/网络共享状态目录，不把可写父目录或同 UID 恶意篡改当作防护边界。

1. 计划文件仅含摘要 manifest，使用临时文件、fsync、replace、目录 fsync；数据库记录对应 manifest。无请求体/旧值/目标值进 journal。预览的原始业务值只由 core 在用户指定输出中展示，core 同样应脱敏并保护输出文件。
2. 执行时用**重新生成**的预览比对精确计划和店铺；校验有效期及未消费状态。一次事务原子消费凭证、建立批次、请求组和逐项成员记录。任何一步失败均不发送。
3. 每组先独立提交 intent，再进入唯一模拟边界。边界不接受 URL、body、auth、adapter 或 callback，只持久化模拟计数和模拟服务端证据，不可能网络发送。每个 `(batch_id, request_id)` 计数只能 0→1，数据库 CHECK、主键和运行时状态三重限制。不存在重试、重定向重放、鉴权刷新重发或外部适配器重试。
4. 批次开始及每个剩余请求意图前/发送前均检查批准时效；墙钟倒退到签发前拒绝，另用 monotonic 剩余期限约束。过期剩余项保留 unsent，凭证仍已消费；不能自动继续。
5. 已生效保留，已知失败不重发；unknown 只查证；unsent 必须独立重新预览、重新确认。相同已启动计划即便另行签发也不能整批重放。intent 后崩溃且没有模拟服务端证据时，保守 unknown，不把“计数 0”当平台未收到证明。回执前崩溃可从合成服务端证据补记，但绝不增加写计数。
6. 恢复旧值没有绕过入口，必须以实际当前值作为新 before，另出新 W 预览与确认。明确失败后如需人工新动作，必须真正重新核验、产生新的预览版本；禁止添加随意 nonce 来规避已启动计划限制。

`inspect_state` 返回批次、每行脱敏对象引用、request_id、send_count、状态、证据及摘要审计；不会返回批准表/凭证摘要。组总计数不重复累加共享请求的多个成员。未发送优先 blocked，其次 pending，再 failed；不吞掉混合逐项状态。尚未有业务状态/回执就标 unknown，不能解释为成功。

`recover(state_dir, batch_id=None, timeout=0, interval=1)`：默认一次快照；timeout [0,3600] 秒，interval (0,3600] 秒，monotonic 时限、指数退避上限 30 秒，最后等待裁剪到剩余时间。只更新本地查证日志。超时保留 pending，reason=readback_timeout_not_failure；不等于失败。明确受理、审核中、拒绝、规范化、待生效、实际差异、未知分别保留；normalized 无规范化等价证明不升级为 effective。生产平台查证入口未接入，只有明确标识的本地模拟证据。

## 离线故障注入与样例

`examples/synthetic-preview.json` 是本包直接 API 的输入格式（不是平台夹具协议）：顶层 command/options/rows/plans。金额为字符串，SKU `001`。业务包生成真实结构的责任不由此样例代替。样例本身不带确认凭证。

合成执行选项 `simulate_fault` / 拟定 CLI `--simulate-fault`：单个字符串对全部请求生效；逗号字符串或重复参数列表按**去重后的请求组顺序**分配。业务核心须把该长参数列为安全层公共选项。默认 ok；其余有效值：

|故障|边界发送次数/组|执行与恢复含义|
|---|---:|---|
|429 / 5xx / rejected|1|failed/rejected，不重试|
|timeout / disconnect / unknown|1|pending/unknown，不判失败，不重试|
|response_lost|1|初始未知；恢复从合成服务端记录得 effective|
|after_intent|0|抛 InjectedCrash；重启保守 unknown，剩余项 unsent|
|before_receipt|1|抛 InjectedCrash；重启补模拟回执，不重发|
|accepted / reviewing / normalized / pending / difference|1|保留对应回读阶段，pending，不宣称实际生效|
|ok|1|仅合成 effective|

非法凭证、过期、计划漂移、禁用、非 W、预览均应为 0；无法证明发送一次的路径不存在。故障注入没有生产开关意义。run 抛崩溃后由独立 recover 调查，不要自动重调 apply。

## 交付、验证与缺口

文件：`__init__.py`（公开 API）、`guard.py`（分类/审批/日志/模拟边界）、`runner.py`（skipped 与行序）、`recovery.py`（有界轮询）、`__main__.py`（本地管理）、`test_safety.py`、本 README 与本地样例。

监工可在项目根运行（本实现者未执行）：

```text
python3.12 -m unittest discover
python3.12 -m unittest safety.test_safety
python3.12 -m core --help
python3.12 -m safety --help
```

测试涵盖每个显式 W 动词的安全分类预览、P/R/未知拒绝、默认零发送、单次确认、过期/倒退/意图后过期、漂移、冲突/跨店、缺字段、凭证泄漏反例、重复组及成员、skipped、每类故障、两个崩溃窗口、混合批次、剩余项另签、并发消费、文件权限、符号链接、管道签发、CLI 管理入口和超时退避。线程并发及异常模拟不等同于真实 SIGKILL/断电/硬盘故障实测。

|验收面|当前状态|尚缺证据|
|---|---|---|
|第 3 节离线机制|代码与测试已交付，未验证|Python3.12 执行结果、退出码、真实 CLI 到 safety 的贯通|
|第 6.4 节故障反例|测试已写，未验证|进程级并发/SIGKILL/断电/磁盘满及 SQLite 损坏演练|
|历史脚本替代关系|按需求独立实现，不复用发送器|未读取旧仓、MCP tests；无文件级替代证据|
|权限/套餐/对象归属/完整影响语义|交由业务预览报告并绑定，生产阻断|既有只读工具及实时身份/版本/权限来源|
|平台受理/规范化/实际生效|仅封闭模拟，平台未验证|无真实请求、无真实回执、无生产查证|
|真实写入|始终拒绝|本轮没有授权，也无发送实现；不可据离线通过放开|

无安装步骤或第三方依赖。不访问外部资料/网络/凭据/付费。代码撤销可在停用调用后删除本包；**不要删除状态来重放待核批次**。先保留和调查 journal，恢复旧值属于新业务写入，不是代码回滚。私有计划及日志不是经营数据库，不采集历史、不写共享索引。删除状态将丢失本地跨重启防重放证据；本地文件不能抵御同用户或管理员篡改，也不声称跨机器的全局 exactly-once。
