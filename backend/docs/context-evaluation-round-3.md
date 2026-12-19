# 第三轮真实模型验收 · v4 上下文压缩

2026-12-16，Windows，refactor/auto-compact，基于 6d91d17 加工作区中的 v4 未提交改动。仅用合成数据和模拟业务工具。建议暂缓放行涉及写操作的自动压缩。

## 最重要的失败

真实 Supervisor 执行同一个请求，要求通过 reserve 分别预订 A、B 两个厅，各一次，返回两个票号。工具只写本地列表，返回 Q77 和 R83 及长回执。两组首个主请求均为估算 2,857 tokens。使用相同 Luna、相同工具和相同输入，改变配置的窗口。

|五组配对|第一次工具返回后|实际模拟预订次数|正确完成|
|---|---|---|---|
|小窗口 B=3,500，H=3,150|7,833 → 3,024，工具交换转成 current_turn_progress|6、6、3、5、6|0/5|
|大窗口 B=47,000，H=42,300|7,833 → 3,821，工具结果做预览，保留原生调用与返回|2、2、2、2、2|5/5|

五条小窗口轨迹都先完成 A、B。进度块包含调用 ID、房间、success、两个票号和禁止重放的英文提醒。它在原始用户指令之前出现，模型随后又调用 reserve。共执行 26 次，多出 16 次。四条最终因固定内容超限中断，一条因重复无进展中断。此前独立试跑同样重复了 A 和 B。没有任何真实预订。该路径没有调用摘要模型，优化 XML 本身无法解决。建议优先在执行前对有副作用的操作校验业务幂等键，区分已成功、结果未知和用户明确再次授权，同时保留最近一次原生工具交换，重新跑相同对照。不能只凭模型读到进度就认定操作安全。

同批手动压缩 5/5 成功，另一次试跑也通过。通过 TestClient 调用 /ai/chats/manual/compact，包含最后一条变更，核对历史 API 原文不变，再由真实主模型续答，六次均回复成都、25k、不允许投递。试跑估算 6,650 → 2,314。图测试使用临时库和测试用容量配置，SDK 适配器发送真实请求，主模型和手动摘要输出上限分别为 2,000 和 1,500。未测生产凭据加载或桌面端。

## 任务回放

与上述图测试分开，95 条组件轨迹中 89 条发出了真实请求，6 条在发送前阻断。含阻断共 75/95 全对，254/296 步通过。实际启动摘要生成的 146 次中首次接受 144 次，修复后共接受 145 次，接受后真实主推理 145 次，所在步骤通过 140 次。共生成 148 次。按每次接受的 1 − T_after/T 取平均，估算主请求缩短 81.68%，生成触发到管线返回的中位数为 5.04 秒。没有将未触发、仅预览或发送前拒绝算作摘要成功。

下表使用 Luna 主模型和 Luna 摘要。基础任务沿用第二轮脚本，以仓库当前的 stage 和 research_stage 为准。其余为分离背景的变体，把引号内的旧材料作为已结束的助手历史，保留最新独立用户指令。Raw 和 Pressure 使用同一变体。与旧版本的数字不能直接作因果比较。

|任务|Raw 整条通过|Pressure 整条通过|Pressure 步骤|观察|
|---|---:|---:|---:|---|
|简历|0/3|9/10|27/30|9 次第三轮真实回查 XP47，已评分轮次旧值残留和非空事实偏离均为零|
|场地清单|3/3|5/5|15/15|不开放重订工具，不能证明幂等|
|十轮变更|3/3|3/3|30/30|每条连续压缩十次，跨轮从 SQLite 恢复，保留 K314 和撤销远程|
|同名附件|3/3|3/5|8/10|两条未读全，核验失败|
|中断后查温度和容量|3/3|5/5|10/10|两项各执行一次，未重复归档|
|三个不同关键词无匹配|3/3|3/3|3/3|均正确计数|
|同一关键词重复核验|3/3|4/5|4/5|一次触发无进展保护|
|明确字段类型的项目计划及出行|6/6|6/6|18/18|分别三条|

上表 Pressure 合计 38/42，115/121 步。另测以下组别。

- 基础简历 Default 和 Medium 各 0/3 全对，各通过 6/9 步。场地两组各 3/3。Default 无摘要，Medium 每条触发一次。简历 Raw、Default 和 Medium 都出现耗尽五次主推理仍在查工具的情况，不能都归咎于摘要。
- Luna 主模型搭配 Flash 摘要的 Pressure 简历 5/5，15/15 步，15 次摘要首次通过。样本不足以判定哪家更优。
- 原版扩展任务把指令和长引用材料放在同一用户消息。Pressure 下 long、wide、files、work、empty、repeat 各一条，固定部分为 7,273 至 18,266，超过 B=6,500，全部在生成前阻断。原版 Medium 下 long 通过 10/10 步，压缩四次。work 通过 2/2，files 通过 1/2，两者未触发摘要。files 已读到批号却输出 null。分离背景仅用于诊断，不代表原始超长输入问题已消失。

### 可追溯的失败

- luna-luna-pressure-resume-v405 前两步各五次推理仍在调用回查。第三次摘要应保留六条用户输入，首答和修复均多写第七条，重复旧的简历请求，被 invalid_xml 拒绝。十轮组 v4s2 第二次压缩也多写一条，重试成功。建议将期望数量和实际数量同时纳入诊断。
- luna-luna-pressure-files-v4s3 仅得到 BX-993，另外三个字段为 null。v4s4 未核到预算表限额，未交付合格结果。应检查来源句柄和最终证据覆盖。
- luna-luna-pressure-repeat-v4s2 按要求执行了三次等效查询，在最终回答前被 check_progress 拦截。v4s1、v4s3 先列来源再批量读，成功。检测以连续工具交换为单位，无法据此推断用户是否授权重复。

### 资源

每条均值含所有主推理、回查后续和摘要。用时为整条中位数，含失败，按仓库已有费率和实际 usage 估算。并发、缓存和连接失败会影响比较。

|任务|Raw 总 tokens / 美元 / 秒|Pressure 总 tokens / 美元 / 秒|
|---|---|---|
|简历|162754 / 0.003836 / 31.87|29410 / 0.003434 / 28.34|
|场地|42474 / 0.001268 / 7.29|25450 / 0.003165 / 18.05|
|十轮变更|317100 / 0.005435 / 23.87|84922 / 0.011894 / 79.24|
|多工具恢复|36299 / 0.000926 / 5.09|16317 / 0.001882 / 16.65|

计入图测试和试跑，按本轮账本 run 后缀 -v4 开头筛选。Luna 726 笔预留，676 笔有 usage，输入 4,965,377、输出 100,090，估算 $0.265544。另有 50 笔无 usage，保留 $0.527114 预留，不计为已扣款。Flash 15 笔均有 usage，输入 83,898、输出 16,522，估算 ¥0.136313。未重置账本，未查供应商账单。

## 复现

在 backend 下使用被忽略的 .env.test。只跑 Luna 时仅需 OPENAI_API_KEY，混合组还需 DEEPSEEK_API_KEY。复用第二轮账本和计价，重复编号会跳过已保存的组件轨迹。每条更换最后的样本编号。两种组件入口共享结果表，勿复用编号。以下命令会发起付费调用。

~~~powershell
$env:ROUND2 = "luna-luna-pressure-resume-v4new1,luna-luna-raw-resume-v4new1,luna-luna-pressure-booking-v4new1"
uv run --frozen python -m pytest -qs --tb=short tests/round2_eval.py
$env:ROUND3 = "luna-luna-pressure-long-v4newsplit1,luna-luna-pressure-files-v4newsplit1,luna-luna-raw-files-v4newsplit1"
uv run --frozen python -m pytest -qs --tb=short tests/round3_eval.py
$env:V4LIVE = "new1"
uv run --frozen python -m pytest -qs --tb=short tests/round3_graph.py
Remove-Item Env:ROUND2, Env:ROUND3, Env:V4LIVE
~~~

[组件回放](../tests/round2_eval.py) 用 SDK、生产压缩管线、来源工具和实际 checkpoint，主推理最多五次，扩展任务九次。Pressure、Medium 的 B/H 各为 6500/5850、23000/20700。查看 dev/evaluation-2.sqlite 的 results.payload，按 completed 等于 task_steps 计整条成功。原始基础组编号 v401 至 v403，Pressure 加至 v405，简历再加 v406 至 v4010，混合组 v406 至 v4010。原版扩展编号 v4orig。[分离背景回放](../tests/round3_eval.py) 编号 v4s1 至 v4s3，files、work、repeat 的 Pressure 增至 v4s5。发送前检查最新指令、前次摘要和用户历史顺序。验收后补强了节点总数断言。[图测试](../tests/round3_graph.py) 记录 stdout 与 charges，不写 results。图试跑编号 a，配对 b1 至 b5。手动答复另经人工核对，后补了否定词断言。

离线运行 uv run --frozen pytest -q tests/round3_graph.py tests/round3_eval.py tests/unit/test_handoff_continuity.py tests/unit/test_handoff_wire.py tests/unit/test_handoff_manual.py tests/unit/test_handoff.py tests/unit/test_handoff_acceptance.py tests/unit/test_context_quality.py，87 通过，4 个付费入口默认跳过。新增脚本 Ruff、格式和 Pyright 通过。未改业务代码、配置、数据库结构、API、SSE 或打包。未覆盖真实多模态附件、其他协议、生产环境或完整后端套件。
