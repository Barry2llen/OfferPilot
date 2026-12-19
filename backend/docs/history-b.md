# 方案 B · 原生长会话测试集

2026-12-16 在 OfferPilot 的 refactor/auto-compact 工作区生成，使用当前 v4 代码。所有人物、招聘页、面经、工程文章和训练题均为合成内容。目录以 backend 为工作目录。

新一轮请使用[按最大窗口构建的压缩线测试集](history-b-windows.md)。以下旧数据按历史长度命名。

## 现成数据

本地 dev/history-b/sets/ 下有六个完整轮次前缀。它们共享同一条求职时间线，适合做长度对照，不能算作六个独立用户样本。k 按 1,000 计算。为校准原始历史，将 LangChain 消息转成 Chat Completions 消息并追加“仅回复 OK。”，没有注入系统提示、工具定义或评分数据。最后一行是服务端拒绝信息中的输入计数，未产生成功推理。

|目录|轮次|消息|工具交换|附件|本地 o200k|Luna 输入|应用估算|
|---|---:|---:|---:|---:|---:|---:|---:|
|64k|10|42|11|12|63,853|63,592|82,269|
|128k|19|82|22|23|126,720|126,185|163,368|
|256k|38|166|45|45|259,608|258,471|336,508|
|512k|76|328|88|89|511,068|508,897|662,342|
|900k|134|580|156|159|901,036|897,197|1,167,115|
|1000k|148|642|173|177|1,002,395|998,120，超限|1,298,203|

本次 gpt-6-luna 接口返回的输入限制为 922,000。900k 为额外增加的直发对照。1000k 用来测试压缩前的超长历史。应用按自身计数与工具预览等策略决定是否触发，表中原始请求长度不等于最终送入摘要模型的长度。

每档包含以下文件。

- messages.jsonl 每行一条 LangChain message_to_dict，保留 artifact 和附件布局。用 messages_from_dict 还原，避免向模型直接拼接 JSONL。
- task.json 是续聊请求。expected.json 仅供评分，含当时的项目状态、query 决策、岗位信息与核验目标。早期主次方向未明确时不强制排序，恢复讨论也不能推定已恢复实际投递。
- recovery.json 记录线程、checkpoint_id、授权附件及索引数量、抽样回查参数和任务要求的 JD 原文句柄。audit.json 是消息结构与计数报告。
- usage.json 保存成功校准的模型用量。1000k 改存 capacity.json。汇总表 cuts.json 记录 SHA-256 与每档最后完整轮次。

## 生成边界与验收

Luna low 生成了 146 份工程文章、146 组招聘页与个人面经、49 份训练题，另生成 146 对针对材料的讨论，选用其中 99 对。受控脚本负责其余关键变更、工具决策和交互。全部程序 API 调用指定 gpt-6-luna、reasoning_effort=low、store=false。没有调用外部搜索服务或使用用户简历。

完整时间线 167 轮，724 条原生消息。SupervisorAgent 运行真实图，文件经 ChatFileService 写入并授权。原生 query 发生 14 次。19 次 analyze_job_description 经过业务工具、任务管理和数据库，外层模型工作流用结构化岗位字段替代。162 次 web_search 使用冻结的合成网页。文本附件包括三个同名简历版本。第 34 轮转向知识库助手，第 67–68 轮暂停及恢复讨论，第 100 轮撤销支付回调保证，第 133 轮仅恢复本地创建幂等证据并调整求职主线。没有真实 OCR、图片或外部投递。

生成阶段禁用自动摘要，受控选型窗口为 2,000,000，仅用于构造历史。每轮持久化一次。六档均已重开数据库，比较 graph.aget_state、DatabaseCheckpointer 和 JSONL，核验消息配对、文件和分析记录。逐档调用 list_context_sources 和 read_context_source，抽查附件、JD、用户消息、工具结果与 artifact，再对任务指定的岗位读取 raw_text。1000k 档 177 个文件授权有效，171 个进入附件回查索引，6 个因技术样例命中敏感字段过滤而未进入。历史恢复成功与可回查分开计数。各档非空消息没有整条重复，局部叙事仍有脚本模板。

这是数据集验收。没有将上述统计当作真实自动压缩、任务语义质量或长期退化的实测结果。

## 使用与重建

当前机器的数据库在 dev/history-b/replay/history.sqlite3，文件目录在旁边的 chat-files。用各档 recovery.json 中的 thread_id 和 checkpoint_id 指定切点。不要省略 checkpoint_id，否则会读到主线末尾。写入续聊前使用独立副本或在新目录用 --limit N 重建指定轮次，避免不同实验相互影响。生产模型接入时需重新选定真实模型并启用压缩，不能使用库里的测试选型。原始数据库使用本地绝对路径。

便携包包含冻结 timeline.json、独立 oracle.json、六份消息导出、校验文件及代码。解包到独立的同版本 backend 工作区后，以下命令离线重建完整数据库并重新导出。重新生成的文件 ID、checkpoint ID 与 SHA-256 可能不同，旧校准结果仅适用于原始校验和。新环境需事先具备 o200k_base 词表缓存。

~~~powershell
uv run --frozen python -m tests.history_b.generate --output-dir dev/history-b/replay
uv run --frozen python -m tests.history_b.cuts
uv run --frozen python -m tests.history_b.certify
~~~

只重建 64k 档可向 generate 传 --limit 10 并使用独立空目录。此时只对该目录的 messages.jsonl 执行 tests.history_b.audit。全量导出的 cuts 命令要求完整时间线。源码另附可选付费生成流程，运行前在被忽略的 .env.test 设置 OPENAI_API_KEY。只对合成数据使用以下命令。复现已有材料请优先直接使用冻结时间线。

~~~powershell
uv run --frozen python -m tests.history_b.materials --count 146
uv run --frozen python -m tests.history_b.materials --count 146 --parts 2 --stride 3
uv run --frozen python -m tests.history_b.dialogue --count 146
uv run --frozen python -m tests.history_b.assemble --count 146
# 完成离线生成后，按需追加真实输入长度校准
uv run --frozen python -m tests.history_b.cuts --measure-synthetic
~~~

每个全新批次使用独立空目录或独立工作区，避免复用旧的来源缓存。测试与静态检查采用 uv run --frozen pytest -q tests/history_b tests/unit/test_handoff_continuity.py tests/unit/test_handoff_wire.py、Ruff 和 Pyright。未改生产 API、数据库结构、业务配置、SSE 和打包。
