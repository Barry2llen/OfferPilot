# 网页搜索的 32K 上下文回归

[Issue #27](https://github.com/Barry2llen/OfferPilot/issues/27) 的 32K 验收项仍待处理。默认预算下，完整 Supervisor 在首次调用模型之前就报错，尚未执行搜索。本次保持工具输出、上下文压缩逻辑及默认预算不变。

## 复验条件

在临时 SQLite 数据库中用 `create_app` 启动后端，启用 SDK、分析工具和历史回查工具。通过 `app.state.supervisor_agent.ainvoke` 向空线程发送 `Compare job openings.`。模型使用共享窗口，容量设为 32,768，安全余量为 10,000，触发比例为 0.85。

原始 99 条样例未在仓库中找到。本次用脚本模型依次调用 `web_search(query="jobs N", num_results=99)`，N 从 0 开始，达到指定次数后返回完成标记。替换 `AsyncExa.search` 的网络调用，每轮返回 99 条模拟结果。第 i 条的标题为 `Role i`，网址为 `https://example.com/jobs/i`，摘要为 `Engineering position. ` 重复 90 次，i 从 0 到 98。

## 结果

| 输出预留 | 计划调用次数 | 模型实际收到的请求数 | 结果 |
| ---: | ---: | ---: | --- |
| 20,000（默认） | 1 或 4 | 0 | 固定上下文超限 |
| 4,096（仅对照实验） | 1 | 2 | 继续生成，每次工具调用保留 99 条来源 |
| 4,096（仅对照实验） | 4 | 5 | 继续生成，每次工具调用保留 99 条来源 |

默认配置下可用输入上限为 2,768 token。对照实验中，使用项目的 `ApproximateTokenCounter` 估算首次请求约需 3,053 token。默认配置的异常为 `Context compaction failed: Fixed context exceeds the compaction limit.`。

对照实验检查了工具消息和来源摘要，每次均保留 99 个网址。现有压缩机制处理后，最后一轮发给模型的请求中能直接找到 3 个不同的样例网址。这个实验仅验证调用能否继续及来源是否保留，不衡量真实模型的回答质量。
