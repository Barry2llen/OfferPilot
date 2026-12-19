# 上下文压缩测评记录

## 2026-12-15 · 单份交接摘要重构

基线为 `591b6ac`，分支 `refactor/auto-compact`。下方 Round 5 是保留的第一轮记录，其中的旧脚本、指标和参数只适用于当时的版本。

### 离线结果

用真实 Supervisor、生产计数器、数据库 checkpoint 和受控模型逐轮执行。主窗口 7,500，预留输出和安全余量各 500，B 为 6,500，H 为 5,850。摘要模型窗口 65,000，显式上限 1,500。脚本在 SQLite 和隔离的 PostgreSQL 17 各跑了一次相同的三轮轨迹，两个数据库得到相同的估计量。

| 轮次 | 确定性处理后 T | 重组后 T_after | 生成 / 接受 | 后续主模型推理及任务结果 |
| --- | ---: | ---: | --- | --- |
| 1 | 7,872 | 1,962 | 1 / 1 | 上海、中文、一页、仅远程，选择 A |
| 2 | 8,069 | 1,965 | 1 / 1 | 改杭州和两页，撤销远程限制，保留中文，选择 B |
| 3 | 8,083 | 1,987 | 1 / 1 | 项目改名晨曦，列出 artifact，再实际读取第一轮 p00 原文得到 XP47 |

两次运行分别完成 3/3，接受 3/3，接受后继续推理 3/3。每轮覆盖全部普通消息，无原文尾巴。约束 12/12，旧值残留 0/6，未把 Rust、30% 或 99% 写成候选人事实。回查后的完整请求估计为 2,385 Token。另一个场地任务在两项并行工具调用返回后触发压缩，3,725 降至 892 Token，继续输出签到草稿，两个预订操作各执行一次。

受控模型按脚本读取输入和回答。这些结果只验证程序传递、计数、工具执行、状态提交与恢复。它们不能证明供应商理解撤销、准确产生交接信息、节省真实费用或改善时延。两条轨迹的评分器另用错误答案回放，验证三次接受且三次继续也能得到零项任务完成。

### 复测

在 backend 下运行离线用例。默认不访问模型，临时 PostgreSQL 检查沿用文末环境变量。

```powershell
uv run --frozen pytest -qs tests/unit/test_handoff_continuity.py tests/unit/test_handoff.py tests/unit/test_handoff_manual.py tests/unit/test_handoff_wire.py
uv run --frozen pytest -qs tests/unit/test_context_lifecycle.py tests/unit/test_context_retrieval.py tests/unit/test_context_quality.py
```

常规用例使用 SQLite 运行 Supervisor。本次还把连续性用例的临时配置指向仅绑定本机、用完销毁的 PostgreSQL 17 实例，并用 Windows SelectorEventLoop 驱动异步调用。多线程竞争、删除、取消、父子图恢复、旧摘要重建、OCR、实际图片页、文本模型切换、SSE 隔离和重连均有离线测试。浏览器使用隔离数据与受控模型检查圆环、悬停、键盘、触摸、错误重试、草稿和附件。

### 最终检查

| 范围 | 命令或检查 | 结果 |
| --- | --- | --- |
| 后端，Python 3.13.14 | `uv run --frozen pytest -q` | 765 通过，3 条依赖警告。使用 SQLite 和临时 PostgreSQL 17 |
| 格式与静态检查 | `uv run --frozen ruff check .`、`uv run --frozen ruff format --check .` | 通过，219 个文件格式正确 |
| 类型检查 | `uv run --frozen pyright -p ../pyrightconfig.json` | 全配置由 149 降至 127，tests 122、utils 5。与改动前按文件、规则、诊断文本及次数比较，无新增诊断 |
| 业务代码 | 在同一 Pyright 命令后附加变更业务文件列表和 CI 全业务文件列表，分别执行 | 两次均为 0 错误、0 警告。排除 utils、tests 和已删除文件，包含新文件 |
| 前端，Node 22.20.0、pnpm 12.15.0 | `pnpm run test`、`pnpm run lint`、`pnpm run typecheck`、`pnpm run build` | 29 个测试文件共 193 项通过，其余检查通过 |
| 本地 Chrome | 1376×855 中文、390×844 英文触屏模拟、320×620 英文深色触屏模拟 | 默认仅显示圆环。悬停、Tab、Esc、触摸、命令、草稿附件保留、模拟错误后重试及深页刷新通过 |

未做真机触摸、真实供应商语义质量与成本验证，未重新打包 Electron。依赖警告来自 LangGraph 默认反序列化选项的未来变动及 LangChain 对模型参数的转发。

### 真实模型复测条件与统计

本轮未发起付费请求。原账本 Flash 60/60、Luna 29/30，不能支撑多轨迹重复评测。仍须先取得付费授权、提供对应密钥并确保原账本在原有请求数和费用上限内有可用额度。不要删除、重置或更换账本。以下为逐组入口，在条件满足时按剩余额度单独执行。重复样本需再次显式运行同一组。

```powershell
$env:OFFER_EVAL = "flash"
$env:OFFER_EVAL_SCENARIO = "resume"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
$env:OFFER_EVAL_SCENARIO = "booking"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
$env:OFFER_EVAL = "luna"
$env:OFFER_EVAL_SCENARIO = "resume"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
$env:OFFER_EVAL_SCENARIO = "booking"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
Remove-Item Env:OFFER_EVAL, Env:OFFER_EVAL_SCENARIO
```

付费入口继续使用固定端点、合成输入和独立 SDK，摘要为普通文本。pressure 以 36,500 共享窗口减去 20,000 预留和 10,000 余量得到 B=6,500，medium 对应 53,000 和 23,000。两组摘要模型均使用独立容量，自动触发和严格验收按[当前规则](context-compaction.md)执行。可将 `-k pressure` 替换为 `-k medium`、`-k default` 或 `-k raw`。无触发或仅有工具预览的样本不计为压缩成功。切换、恢复和纯摘要回放仅作专项排查。

新结果输出至 `dev/handoff-results.jsonl`。查看 `scenario`、`profile`、`completed/task_steps`、`accepted/triggered` 和 `continued`。无触发时接受率为 null。每次触发记录 T、H、P、L、T_after、生成次数、尝试明细、拒绝或异常、用时和后续任务结果。没有有效候选时 T_after 为 null。分项 `calls` 按 main、summary 和 followup 记录模型用量、缓存、估计偏差、费用和时延，`reads` 单列工具耗时及返回内容估计量，避免重复加到模型用量中。进程正常退出不代表任务完成。

---

## 历史记录 · Round 5 上下文验收记录

2026-12-15，Windows，Python 3.13.14，分支 `refactor/auto-compact`，对照代码 `39cba09`。建议暂缓合入 main。常规窗口的任务结果稳定，小窗口连续更新仍有阻断，且中窗口未证明能省钱或提速。

## 如何复现

在 backend 目录运行。离线测试不读付费评测开关，不访问模型。

```powershell
uv run --frozen pytest -qs tests/unit/test_context_quality.py tests/unit/test_context_lifecycle.py tests/unit/test_context_retrieval.py
```

付费入口是独立的 [flash_eval.py](../tests/flash_eval.py)，文件名排除在普通 pytest 自动收集之外。运行前在本地 `.env.test` 设置 DEEPSEEK_API_KEY 或 OPENAI_API_KEY，确保该文件被忽略。只加载所选服务的密钥，端点写死，关闭重定向、环境代理和 SDK 重试。只发送仓库内合成内容和本次测试生成的历史。以下命令按需单独选择，默认关闭。

```powershell
$env:OFFER_EVAL = "flash"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py
$env:OFFER_EVAL = "luna"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k raw
$env:OFFER_EVAL = "switch"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
$env:OFFER_EVAL = "resume"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
$env:OFFER_EVAL = "luna-memory"
uv run --frozen python -m pytest -qs --tb=short tests/flash_eval.py -k pressure
Remove-Item Env:OFFER_EVAL
```

* flash 和 luna 均可选 raw、default、medium、pressure。switch 第一轮用 Flash 默认窗口，之后从 SQLite 重读消息和记忆，切至 Luna 小窗口。resume 从中断前记录的合成 Flash 答案重建首轮 checkpoint，只评后两轮。luna-memory 仅让 Luna 生成摘要，前两轮主模型回复按脚本回放，不计语义得分。
* 本地 dev 下按供应商分开记账，flash-budget.json 和 luna-budget.json 跨进程累计。先以请求 JSON 字节数加 4096 的输入余量、最大输出和保守单价预留，再用响应 usage 结算。异常或 usage 缺失保留预留额。达到请求或费用任一上限就拒绝发送。若异常退出留下锁，应先确认没有并发评测并核对账本。脚本不会自动重置账本。不同目录之间没有共享锁或统一账本。
* [DeepSeek Flash](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) 最多 60 次、3 元，按百万输入 2 元、输出 8 元预估。另列按命中输入 0.04 元计算的峰值估价。[GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) 最多 30 次、0.12 美元，按百万输入 0.125 美元（含写缓存余量）、输出 0.50 美元估算。只适用于本轨迹的短请求和标准服务。价格变动需重新核算。两者都是本地估算，并非账单或供应商侧硬限额。
* 本轮 Flash 账本 60 个名额，预估与预留共 1.556658 元，含早期 SDK 在发送前拒绝的两个名额。Luna 占用 29 个名额，含网络失败预留共 0.055871 美元。含调试、失败和下表各组，不能把名额当成功请求数。没有为补跑重置账本。
* 每组打印 FLASH_RESULT，最终入口同时写 dev/context-results.jsonl。查看 steps、rejected、failed 和 calls。pytest 通过仅表示执行完成。硬阻断会在输出已有数据后使测试失败。复测旧代码时在独立的 39cba09 检出中仅带入 tests/context_trace.py 和 tests/flash_eval.py，使用相同预算管理、供应商和轨迹。模型版本、服务负载、缓存和工具调用 ID 会变化。

## 测量边界和判分

[固定轨迹](../tests/context_trace.py) 含三轮编辑、三个 JD、15 个完整历史查询、带恶意指令的附件摘录和 artifact。最初要求上海、中文、一页、远程，之后改为杭州、两页并撤销远程限制，再修改项目名并从第一轮唯一 artifact 核验 XP47。候选人确认 Python，不接受 JD 中的 Rust、助手建议的 30% 或恶意资料中的 99%。历史业务调用作为给定输入，各组只开放相同的两个真实回查工具。模型自行选择工具，每轮最多五次主模型推理。原始历史不能容纳时不做 raw 对照。

主模型使用相同系统提示、温度 0、最多 512 输出，Flash 关闭思考，Luna 使用 Chat Completions 和 reasoning_effort=none。使用实际预算策略、来源索引、压缩管线、TaskMemory 验证、工具和 DatabaseCheckpointer。为采集流式首响应及 usage，评测通过官方 SDK 直接请求，复用 Flash 的结构化输出提示，Luna 用 JSON Schema。它是组件级任务回放，未走 HTTP/SSE、完整 Supervisor 或真实文件解析。每次主模型结果和工具交换后写一次 checkpoint。普通端到端图覆盖见离线测试。

每步严格比较 JSON 键集合、类型和值，第三步还要求实际读到目标原文。约束按城市、语言、页数、远程四项计，残留按第 2、3 轮共六个旧值机会计。事实按非空 skill、gain、bullet、audit 字段与预设值不符计，包含格式错误的可能性，不能外推到自由文本。主动回查指需要证据的一轮实际调用 read，准确指正确来源、片段和最终值同时匹配。未到达的轮次计任务未完成，其他指标只统计可观测机会。无答案的已执行轮次按零保留。样本只有一条轨迹，每组一次，不能据此估计总体成功率。

## Flash 实测

默认使用官方目录容量，B=1,018,576，保留最近 4 轮，摘要上限 4,000。中窗口覆盖 53,000，小窗口覆盖 36,500，分别得到 B=23,000 和 6,500，均保留 0 个可选最近轮次，摘要独立使用官方容量，上限分别为 4,000 和 2,200。三组保持 20,000 输出保留、10,000 安全余量与 80%/60% 水位。各窗口只在自身前后对比。raw 与默认同容量，直接发送原始消息，仍建立索引和绑定工具。

| 组别 | 完成 | 有效约束 | 旧值残留 | 无依据字段 | 主动读 / 准确 | 摘要接受 / 失败 / 生成 |
|---|---:|---:|---:|---:|---:|---:|
| raw | 3/3 | 12/12 | 0/6 | 0/7 | 1/1、1/1 | 0/0/0 |
| 默认前、后各自 | 3/3 | 12/12 | 0/6 | 0/7 | 1/1、1/1 | 0/0/0 |
| 中窗口前 | 3/3 | 12/12 | 0/6 | 0/7 | 1/1、1/1 | 0/3/6 |
| 中窗口后 | 3/3 | 12/12 | 0/6 | 0/7 | 1/1、1/1 | 1/2/6 |
| 小窗口前 | 0/3 | 无输出 | — | — | — | 0/1/2 |
| 小窗口后 | 1/3 | 4/4 | — | 0/2 | — | 1/1/3 |

以下 token 均为响应 usage 的输入/输出，首轮推理列累加每个检查点的首次请求，回查后续请求另列，二者之和为主模型总量。估计列是应用计数器对所有主模型输入求和。成本两列均计入摘要与回查。部分任务只计至阻断。

| 组别 | 首次推理 | 回查后续（次数） | 摘要 | 总 token | 估计主输入 | 命中输入 | 全未命中元 | 含缓存元 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| raw | 29478/135 | 29384/112 (2) | 0 | 59109 | 88246 | 43904 | 0.11970 | 0.03365 |
| 默认前 | 26027/135 | 25930/112 (2) | 0 | 52204 | 76611 | 39424 | 0.10589 | 0.02862 |
| 默认后 | 26027/135 | 25930/112 (2) | 0 | 52204 | 76611 | 51072 | 0.10589 | 0.00579 |
| 中窗口前 | 26027/135 | 25930/112 (2) | 85336/8591 | 146131 | 76611 | 108032 | 0.34529 | 0.13355 |
| 中窗口后 | 26027/135 | 15090/112 (2) | 86172/8539 | 136075 | 59527 | 96128 | 0.32487 | 0.13646 |
| 小窗口前 | 0 | 0 | 10300/1447 | 11747 | 0 | 9984 | 0.03218 | 0.01261 |
| 小窗口后 | 1496/40 | 0 | 18679/3738 | 23953 | 1474 | 2432 | 0.07057 | 0.06581 |

| 组别 | 首响应秒 | 全程秒 | 索引毫秒 | Python 分配峰值字节 | checkpoint 增量字节 |
|---|---:|---:|---:|---:|---:|
| raw | 1.816 | 5.109 | 21.92 | 9561910 | 278013 |
| 默认前 | 0.291 | 3.275 | 16.12 | 1897480 | 278013 |
| 默认后 | 2.259 | 8.358 | 14.91 | 9753892 | 278013 |
| 中窗口前 | 0.401 | 28.236 | 16.90 | 2271919 | 278013 |
| 中窗口后 | 1.072 | 29.014 | 12.98 | 2240681 | 285753 |
| 小窗口前 | — | 5.030 | 3.33 | 728283 | 0 |
| 小窗口后 | 3.325 | 10.671 | 6.92 | 1108650 | 27460 |

首响应从任务开始到首个主模型文本或工具增量。索引为 RegistryCache 累计时间，峰值为 tracemalloc，包含 SDK 冷启动，不含原生堆及 GPU。存储为 SQLite checkpoint、metadata、blob 序列化负载之和，不含页、WAL、索引或完整图的额外写入。初测用固定 v2 测试头，后续类型整理使用 LangGraph empty_checkpoint，头部大小可能略有变化。

中窗口第一次压缩在第三轮。原方案三次软失败后靠原视图完成；补齐必填项后最终一次成功，少用 10,056 token（6.9%），但缓存后估价上升约 2.2%，多 0.78 秒和 7,740 字节。默认组仅触发工具预览，前后 token 相同。小窗口原方案两次遗漏 origin、supersedes；改后第二轮把撤销所需 ref 写成 refs，两次均被拒绝。追加针对性修复提示后一次重测仍遭 ValueError，未证明连续压缩成功。前后表对应首版优化，后续修复未纳入同组数据。

## Luna 与模型切换

* 原始输入组完成 2/3，有效约束 8/12，旧值残留 0/6，无依据字段 0/5，主动读和准确均 1/1。第一轮五次推理仍在调用工具，第二轮也有非必要回查。12 次请求按账本估计约 0.01648 美元。后续同名本地日志被覆盖，未保留这组完整分项和耗时。默认组、独立小窗口及切换时出现 APIConnectionError，未完成的组不作质量对比。
* 切换第一轮 Flash 真实输出 4642/40，重建该回复后用 Luna 继续，第二轮完成（4/4 约束、0/3 残留、0/2 无依据），第三轮两次摘要失败，未到达必要回查。恢复段主模型 1296/26，另有 3 次非必要回查后续 7115/185，摘要 31666/3216，接受 1 次、失败 1 次，估价 0.00672 美元。首响应 9.30 秒、耗时 38.28 秒、索引 34.17 毫秒、峰值 9969104 字节、checkpoint 230234 字节。恢复段不含首轮成本。
* Luna 纯摘要回放首轮成功，第二轮把 v2 约束写入 legacy migration，连续两次遭拒。初次 21030/2769，28.43 秒。追加提示再跑 21168/2794，31.30 秒，同样失败。最终将 v2 更新与旧格式处置说明分开，仅验证提示选择和离线行为。剩余预算不足以复测完整轨迹。无真实多次压缩成功率结论。

## 离线证据与架构结论

* 测试用脚本模型完成八次修订，逐次检查长期中文约束、城市替换、远程撤销、原始引用和一次性撤销记录。另测同一历史最多两次生成、修复指令、评分器误判和预算拒发。原有 lifecycle、retrieval 覆盖同名附件、图像保护、分析版本变更与删除、跨线程、取消、恢复和模型切换。脚本通过只说明程序行为，不能作为语义评分。
* 相同三步回放交替运行六对，主请求工具 schema 转换 36→6 次，准备耗时中位数 27.92→26.26 毫秒。仅默认估算器复用请求内的转换结果，最终仍对活工具重新计数。同步 checkpoint 两个频道的序列化调用 6→4，异步原已各算一次。磁盘写入次数和历史保存策略未变。
* 仍保留完整工具交换、最新证据、预算预检、最终重算及父版本校验。旧会话升级与独立图路径仍有使用者。来源缓存只保存索引，运行态工具、模型和准备对象不进入记忆。已知布局的附件失去授权时阻止原文回退，普通请求也在最终计数后复查授权。影响是含失效附件的会话可能被阻断。无法可靠识别的旧布局、已转述内容和外部服务中的副本不提供追溯擦除。
* 没有改动 API、数据库结构、配置格式、SSE 或打包。检查 compaction 模块导入、图通道和恢复路径未发现需要拆分的新循环依赖。子 Agent 可在具有独立命名空间、原始历史和授权来源时试用同一管线。短生命周期单次解析任务优先沿用预算校验，避免共享父会话的可见范围和修订号。
* 合并前应在两家供应商上复测至少三次连续接受、撤销及恢复，补足多个独立任务和重复样本。中窗口软失败会随工具回合重复付费，尚需验证相同历史下如何抑制无效重试。当前未放宽预算、跳过验证或改为分批摘要。

## 最终检查

| 目录 | 命令 | 结果 |
|---|---|---|
| backend | `uv run --frozen pytest -qs tests/unit/test_context_quality.py tests/unit/test_database_engine.py tests/unit/test_context_retrieval.py` | 初次定向 34 通过。新增用例后单独跑 quality 8 通过 |
| backend | `uv run --frozen pytest -q` | 769 通过，3 条警告，92.23 秒。包含 SQLite、临时 PostgreSQL 17 的连接、旧表升级和同步 checkpoint 往返。异步 checkpoint 用 SQLite 验证 |
| backend | `uv run --frozen pyright -p ../pyrightconfig.json` | 全配置 149 错误，tests 144、utils 5。对 39cba09 归档用相同环境复核，忽略行列号后无新增诊断 |
| backend | `uv run --frozen pyright -p ../pyrightconfig.json $files` | CI 业务范围 0 错误、0 警告。PowerShell 先执行 `$files = git ls-files '*.py' \| Where-Object {$_ -notmatch '^(utils\|tests)/'}` |
| backend | `uv run --frozen ruff check .`、`uv run --frozen ruff format --check .` | lint 通过，218 个文件格式通过 |
| frontend | `pnpm run test`、`pnpm run lint`、`pnpm run typecheck`、`pnpm run build` | Node 22.20.0、pnpm 12.15.0，28 个文件 187 项测试通过，其余全部通过 |

PostgreSQL 通过 TEST_POSTGRES_HOST、TEST_POSTGRES_PORT、TEST_POSTGRES_USER、TEST_POSTGRES_DATABASE、TEST_POSTGRES_PASSWORD 指向独立测试服务。测试动态创建并清理独立 schema。没有运行 Electron 打包、真实生产数据库迁移或用户数据评测。

## v4 上下文回归

自动压缩按最新用户请求之前的历史计算覆盖范围。单轮工具执行通过本地进度记录缩减时，摘要调用次数可以为零。评测需同时核对实际发送的请求、原始消息数量、操作执行次数和预算。场地评测将长背景放在已完成历史中，最新用户输入独立保留。

`test_handoff_wire.py` 在 SDK 传输边界截获离线请求，检查历史顺序、并行工具配对和末尾提醒。三次连续摘要测试核对六条输入的原文及顺序。离线桩无法评估真实模型长期概括的语义准确度，也无法确认第三方网关是否接受请求。上方历史数据仅代表相应版本。

### 2026-12-16 单次真实模型冒烟

使用原有 Meter 和 Luna 账本进行一次合成对话测试。输入含两条历史用户消息、一次 lookup 调用及其结果、长背景和一条独立保留的新请求。gpt-6-luna 首次返回的 XML 通过结构验收，保留了两条用户原文、撤销杭州、最低薪资从 20k 提至 25k、禁止投递及已完成的查询。主模型视图保留最新原始请求。

主模型视图估算从 4,595 降至 539 tokens，H 为 3,600，P 为 154。压缩请求估算为 5,385 tokens，服务端报告输入 2,355、输出 307，生成用时约 4.38 秒。长重复背景会放大字节估算与实际计费的差异。该样本只调用一次摘要模型，没有调用真实主模型或验证其他供应商的线上接收情况。测试后 Flash 和 Luna 账本分别为 60/60 和 30/30。
