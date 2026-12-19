# 方案 B · 按最大窗口构建的全量压缩线测试集

> 本文记录 90% 触发线下的历史切点。导出脚本仅在重建这批固定样本时沿用 90%。当前独立回放使用默认 85% 触发线，原样本已超过新触发线。表中摘要计数与额度属于旧版提示词，不能作为新版实测值。

2026-12-16。使用 [原生长会话](history-b.md) 的合成材料重新编排并重跑 Supervisor 图。数据在 backend/dev/history-b/windows/，原 sets 与 replay 未覆盖。六档共享同一条 133 轮时间线，1M 另有一个带独立输入限制的切点。

## 窗口与校准

k = 1,000。共享窗口 W 预留主输出 20,000 和安全余量 10,000，触发线 H = floor(0.90 × (W − 30,000))。附加档 1000k-luna 将上轮观测的 922,000 当作独立输入上限，H = floor(0.90 × (min(W − 20,000, 922,000) − 10,000))。此上限是为此次评测采用的保守假设。主模型和摘要模型都使用指定窗口，不根据测得的输入临时放大窗口。两者分别进行容量检查。

表中主请求含系统指令、工具定义、历史和续聊任务。摘要请求含摘要指令、文件名清单、来源标记与完整的模型可见历史，排除最后追加的续聊任务。服务端数据来自 gpt-6-luna medium 的 Responses input_tokens.count，未请求生成。此前一轮估算使用同一探针和工具定义，减去最后一个完整历史轮次的开销，仅用于确认触发边界。

| 目录 | 轮次 / 消息 | 历史附件 | H | 前一轮估算 | 主请求估算 | 主请求服务端 | 摘要服务端 | 摘要输出上限 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 64k | 5 / 22 | 6 | 30,600 | 29,696 | 30,927 | 30,881 | 32,095 | 7,597 |
| 128k | 14 / 62 | 16 | 88,200 | 87,713 | 88,971 | 88,909 | 91,710 | 17,560 |
| 256k | 31 / 136 | 35 | 203,400 | 197,186 | 203,836 | 203,742 | 209,484 | 22,369 |
| 512k | 66 / 290 | 74 | 433,800 | 428,803 | 434,483 | 434,357 | 446,184 | 29,577 |
| 900k | 119 / 516 | 137 | 783,000 | 778,476 | 784,998 | 784,809 | 805,918 | 36,475 |
| 1000k-luna | 125 / 544 | 144 | 820,800 | 815,445 | 822,246 | 822,040 | 844,257 | 37,086 |
| 1000k | 133 / 580 | 152 | 873,000 | 867,125 | 873,676 | 873,453 | 897,053 | 37,929 |

以上针对关闭工具预览、附件省略及当前轮折叠的独立 A/B 评测。生产默认组合会先精简历史并使用不同的计数器，不能据此断言同样的历史一定触发生产摘要。A 的初始输入留在硬预算内，后续回查可能越界。B-auto 仅用模拟混合摘要 验证自动触发与重组路径，不代表真实摘要质量。

## 数据与校验

- 在原始前 147 轮中按完整轮次的输入开销，排除 14 轮独立的普通公司讨论。保留这个范围内全部 query 和真实岗位分析、投递暂停及恢复讨论、简历修订与后续撤回。原始轮次映射见 original_turns.json。没有拆分工具链、裁剪附件或重复填充。
- 每档保留 messages.jsonl、task.json、expected.json、audit.json、recovery.json。另附 query-history.xml，从离线交接提取程序重建的 query 记录，不含模拟模型正文。按该轮之前已出现的决策及已分析的中间岗位生成任务。expected 只供评分。sets/cuts.json 包含消息哈希、主请求与摘要请求哈希、预算及计数。每个切点重开 checkpoint，与 JSONL 逐条比对，并核对文件授权、来源版本、query、简历和目标 JD 原文。1M 共 152 附件，146 个可通过来源工具回查，其余受既有敏感内容规则过滤。
- 按结构化关键信息与自由文本混合提示词校准。attachment 标签仅需 name 属性，附件内容或用途仍可简述。同名版本按首次上传顺序分列，ID 仍由内部授权和索引使用。生成和恢复时均不强制校验摘要格式。使用 v6 稳定用户索引工具定义，成功 query 由程序全量提供，普通文本只由模型选择索引。
- 本地数据库与附件保存在 windows/replay，使用 recovery.json 中的 thread_id 和 checkpoint_id 恢复。不要写入源库。压缩包不含数据库、密钥和日志，内含重建所需的冻结数据。重新生成的附件 ID 和快照 ID 可能不同，须重新生成索引与计数。

## 使用

在 backend 下执行，需本地 o200k_base 词表缓存。下列命令只读校验和离线回放。shared 使用标准窗口，luna 仅替换 1M 切点。

~~~powershell
uv run --frozen python -m tests.history_b.window_audit --check-only
uv run --frozen python -m tests.history_b.evaluate --windows shared --mode A B-auto --effort medium
uv run --frozen python -m tests.history_b.evaluate --windows luna --sizes 1000 --mode A B-auto --effort medium
~~~

在另一份同版本 backend 的独立目录中，使用冻结的 windows/timeline.json、oracle.json 和 original_turns.json 重建数据库后导出并审计。下列步骤会重新生成该副本的 sets，请先保留原计数。第二步仅在显式添加 --provider-count 时重新发送合成请求进行服务端计数。

~~~powershell
uv run --frozen python -m tests.history_b.generate --timeline dev/history-b/windows/timeline.json --output-dir dev/history-b/windows/replay --thread-id history-b-windows
uv run --frozen python -m tests.history_b.windows
uv run --frozen python -m tests.history_b.window_audit
~~~

如果仅有原方案 B 的 timeline.json 与 oracle.json，可在 windows 目录尚不存在时改用 tests.history_b.windows --rebuild 重新选取轮次并生成数据，再执行 window_audit。历史结果保留在原评测目录，新窗口回放写入 windows 下的独立目录。

## 后续回放的步数统计

独立问答默认最多 100 步，使用 --steps 调整。主模型每次返回计一步，包含最终答复。同一步内多个工具调用分别计入 tool_calls。摘要生成和网络重试单列，未获得响应的请求不计作答步数。续跑的 steps_used 包含重放的前缀。每份记录保存 step_limit、steps_used、answer_step、tool_calls、summary_calls 和 retries。未作答时 answer_step 为空。

新 A/B 问答按步数上限分目录，避免跳过或覆盖旧版结果。真实回放后在 backend 运行以下命令，按窗口、模式和思考强度汇总。mean_steps、median_steps、max_steps 包含失败样本，median_answer_step 只统计作答样本。answered_by_12 用于对照旧回合限制，作答不代表语义正确。

~~~powershell
uv run --frozen python -m tests.history_b.results --steps-dir dev/history-b/windows/evaluation-v5/medium/steps-100
~~~
