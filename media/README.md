# media：D01–D05 / K03 离线实现

Python 3.12 标准库；视觉比对可选 Pillow，未安装返回 `partial` 和 `optional_dependency_Pillow_missing`，不安装依赖。不联网、不读凭据、不访问来源仓库。所有样例均为合成数据，`example.invalid` 不可用作平台证据。

## 集成与边界

当前目录即 `media` 包，导出 `COMMANDS`、同步 `handle(command, options, row, data)`。12 个专用命令，不提供通用 API 透传。参数内部下划线，CLI 参数连字符；行覆盖全局参数；标识只接受字符串，保留前导零。R 仅查询/计算；W 仅预览，单次返回一个确定性业务 request；该 request **不是已确认的平台 HTTP 协议**，只能交安全层模拟。没有发送入口、上传入口、鉴权或重试。core/safety 负责 apply 拒绝、模拟确认、计划落盘、原子消费、状态及审计。不要把本包直接函数调用当作已完成全链路安全验收。

所有媒体操作要求 `--store` 且至少一种 `--sku / --offer-id / --product-id`；多标识必须全部匹配同店同一条快照，重复对象拒绝。无匹配返回明确缺口，不猜映射。列表/简报数据缺失返回 partial；写入缺当前媒体、版本或观测时间阻断；无变化 skipped。预览不修改输入数据、不落共享缓存。真实商品快照可按下列结构离线提供；当前没有可验证的既有只读工具适配器，因此不能宣称平台实测。

## 数据合同

`--fixture` 是整个 JSON 字典：

- `products`: 商品数组，含 `store,sku,offer_id,product_id,title,version,observed_at,media`；标识字符串，`observed_at` 建议带时区 RFC3339。
- `media.images`：完整有序 http(s) URL 数组，第一张主图；`media.videos`：完整有序 URL 数组；`media.rich`：`{content: 任意JSON, references: URL数组}`。富内容中单独 URL 字符串须已声明引用；本地格式不是平台富内容 schema。
- `history`: 与 products 相同的完整历史记录，必含 `observed_at`；可有带时区 `window_end`。`--as-of` 仅选截止前观测且窗口已结束记录；无历史返回 `history_unavailable`，不取当前值替代。历史快照用于只读回放；不得用历史预览授权现时写入，安全层必须重验当前版本。
- `uploads`: 已有映射数组，每条 `{store,provider:"purehub",sha256,url}`；仅本地已知映射，不代表当前 URL 可达。

`mapping` JSON 是单对象完整清单：`{store, sku或offer_id或product_id, items:[{position:1, url或file, role?, source?}, ...]}`。position 为从 1 连续且唯一的整数，禁止混店/错位；图片排序按 position，不按输入顺序。商品标识在文档与快照一致。文件路径相对进程工作目录；清单查询传 asset-dir 时，映射 file 相对该目录且不可越界。拒绝显式软链文件；不要向本地输入传不可信路径或超大文件。

`snapshot`：`{store,sku,current_version,images:[完整旧URL清单]}`。current_version 是**恢复时当前版本**，不是旧快照版本。视频/富内容恢复使用 manifest 的 current_version；检查不匹配抛 ValueError。

`manifest`：`{store,sku,videos:[URL...],rich:{content:...,references:[URL...]},current_version?,allow_clear?}`。video 只读 videos，rich 只读 rich，不修改商品其他字段。清空视频需 allow_clear=true；富内容清空用明确空 content 和空 references 对象，不接受 null。

`expected`：`{store,sku,images:[有序URL...],local_files:{"URL":"本地图片路径"}}`。视觉比对仅读取显式本地映射，绝不抓取 URL。

K03 mapping 与媒体 mapping 是不同文档：`{source,batch,items:[{sku,originals:[路径或URL],keywords:[词],source,authorized:true,...}]}`。refs 为 `{sku,url,source,authorized,...}` 数组；facts 为 `{sku,field,value,unit?,source}` 数组。商品事实与竞品参考分开输出；素材或引用缺来源/授权、事实缺来源/字段/值均列缺口。本地声明不等于证明授权真实性；不从竞品事实推导自店承诺。

## 命令、选项及最小例子

以下是项目根目录下待监工执行的离线命令，**本轮未运行**。公共参数由 core 处理（fixture/input/out/format/apply/plan/confirm-stdin/simulate 等）。公共示例前缀：

`python3.12 -m core media list --store demo --sku 001 --fixture media/sample_fixture.json --kind image`

| 命令 / ID / 模式 | 专用参数、默认与校验 | 最小参数（承接上面 store/sku/fixture） |
|---|---|---|
| media list / D01 / R | kind 必填 image/video/rich；mapping、asset-dir 可选；limit 默认100、1..10000；max-pages默认1、1..1000；cursor默认0非负整数，本地偏移 | `--kind image --limit 1` |
| media manifest / D01 / R | kind 必填；mapping、asset-dir可选；完整本地清单，目录只扫描一层 | `--kind image --mapping media/sample_mapping.json` |
| media upload / D02 / W | provider 必须 purehub；files 必填可重复，不按逗号拆分；mapping 必填，文件集合须完全对应 | `--provider purehub --files media/sample_image.svg --mapping media/sample_upload_mapping.json` |
| media main / D03 / W | url 与 mapping 必选其一；mapping恰好一项；替换主图保留副图，提升已有副图时去重 | `--url https://example.invalid/new.png` |
| media reorder / D03 / W | mapping必填；必须保持同一图片集合及数量，不接受重复 | `--mapping media/sample_mapping.json` |
| media replace / D03 / W | mapping必填；完整非空且无重复图片清单 | `--mapping media/sample_mapping.json` |
| media restore / D03 / W | snapshot必填；当前版本匹配；恢复同样新预览 | `--snapshot media/sample_snapshot.json` |
| media video / D04 / W | manifest必填；operation必填 set/restore；restore必须current_version匹配 | `--manifest media/sample_manifest.json --operation set` |
| media rich / D04 / W | 同上，只修改rich；引用需声明 | `--manifest media/sample_manifest.json --operation restore` |
| media audit / D05 / R | expected必填；compare默认url，可visual；threshold默认0.9、有限数0..1；asset-dir可限制本地图片范围；fix-list可选本地新文件路径，拒绝覆盖 | `--expected media/sample_expected.json --compare url` |
| asset brief / K03 / R | source、batch、mapping必填，refs、facts可选；不要求商品fixture | `--source synthetic --batch demo --mapping media/sample_assets.json --refs media/sample_refs.json --facts media/sample_facts.json` |
| asset check / K03 / R | 同brief，返回check_only=true和明确缺口，不改输入 | 同上 |

分页返回 total（依据本地快照）、pages_fetched、next_cursor、truncation_reason；截断为partial。manifest返回完整列表。映射文件缺失逐项exists=false。已有URL只展示，不触发上传。

upload 对每文件算 SHA-256、查同店purehub历史映射、同批按内容去重，返回文件状态和映射；已有文件跳过，缺本地文件抛参数错误。只有计划内的新文件进入一个 purehub.upload 业务请求，**不包含商品替换**。没有提供方传输实现，不创建真实URL，不验证提供方套餐/计费/schema；pending文件仅表示待外部适配器，不表示已受理。core 的 --out 可保存预览映射；不能伪造成功上传映射。

视觉算法为 RGB 转换、32×32缩放、平均绝对像素差归一化相似度（1为相同），并比较宽高比差<=0.01，逐位置核对，含主图。不是语义识别/OCR，也不是可证明的平台规范化识别。url模式URL不同为待核，不直接判错，避免CDN换址误报；数量差异为different。无本地图/Pillow为partial。`status=ok` 表示审计计算完整，不代表没有差异，应检查 differences。fix-list仅创建人工复核JSON，不生成可自动执行修复；含proposed_images、当前版本、checks，禁止自动执行。

## 替代依据与逐动词证据入口

需求文档中的以下路径**仅静态需求引用，没有访问或复扫**；不能宣称脚本完全替代。

| ID | 需求来源族 | 实现与测试证据（均待运行） |
|---|---|---|
| D01 | L/collect_listing_assets、sku_brief；A/scratch/*1688-media* | list/manifest：test_list_manifest_and_pagination、test_inventory_local_mapping |
| D02 | L/upload_clean_images；O/work/*/upload_images；A/outputs/*secondary-images | upload：test_upload_local_dedup；提供方实传受阻 |
| D03 | L/push_main_image、push_batch_main_images、push_image_set、fix_listing_images；A/outputs 的 restore_visible_old_images | main：test_main；reorder/replace：test_reorder_replace；restore：test_restore_requires_current_version |
| D04 | A/scratch/*media-video-write、restore_videos、update_rich_images | video set/restore：test_video_set_and_restore；rich set/restore：test_rich_set_restore_and_reference_validation |
| D05 | L/audit_main_images；A/engine/audit_3x4；Swift抽帧及文字检查需求 | audit：test_audit_url_and_local_fix_list、test_visual_missing_dependency_or_files_is_partial；OCR/视频抽帧未提供 |
| K03 | L/sku_brief、build_image_review、prepare_v2_refs、build_runtime_prompts、make_prompt | brief/check：test_brief_and_check；生成、翻译、发布明确留外部工具，无隐式调用 |

其他反例：test_resolution_and_missing_evidence、test_history_does_not_use_future_observation 检查字符串标识、缺版本、未来观测过滤；各写动词测试检查before/after/impact/request、确定性和输入不变。

## 验收状态、风险与撤销

- 实际已写：模块、unittest、本文和合成样例。没有shell；**没有执行任何测试**，没有实际CLI退出码、回执或读回差异。项目根计划检查：`python3.12 -m unittest discover`；可单测 `python3.12 -m unittest media.test_media`。
- 离线：全部未验证；平台只读/生产写入：全部未验证，上传真实传输受阻。当前不存在网络发送代码，设计上发送数为0；这不是经过拦截器计数验证的证据。
- core/safety全链路（帮助、CSV/JSONL、混合批次、冲突批次禁止确认、模拟单发、并发/崩溃/重启、计划漂移）由集成统一执行，本包未验证。不支持真实执行，不能凭预览开启生产。
- 视觉成功路径依赖本地PNG/JPEG等和Pillow，未实测。SVG样例用于上传预览，Pillow默认不支持SVG。不会安装Pillow。富内容目前只做通用JSON及引用清单检查，不宣称平台schema合规；视频无抽帧，文字无OCR。
- 本地文件读入、图像解码没有沙箱或容量配额；仅使用可信合成输入，勿传凭据路径、恶意图或超大文件。目录父级软链未全面隔离；fix-list是用户明确指定的本地输出，无共享台账写入。
- 历史筛选不是完整历史库：要求来源提供完整快照及观测/窗口时间，无法证明来源没有后补值。事实/授权检查为结构和声明检查，不代替人工证据审查。
- 代码撤销：移除本media包及其注册导入；不改其他模块。业务恢复：当前无实际写入；未来恢复必须重新获取当前版本、单独预览/确认，不能以代码回退替代。
