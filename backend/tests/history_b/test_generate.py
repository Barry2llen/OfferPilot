"""Offline smoke checks for the native history generator."""

import json
import shutil
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agent.agents.supervisor.agent import SupervisorAgent
from agent.checkpointers import DatabaseCheckpointer
from db.engine import AsyncDatabaseManager, DatabaseManager
from schemas.config import Config, ContextCompactionConfig, SQLiteDatabaseConfig
from tests.history_b.generate import generate_history, recovery_config, verify_recovery


async def test_native_history_reopens_with_tools_and_grants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        json.dumps(
            {
                "turns": [
                    {
                        "user": "请核对附件并分析这份 JD：Python 后端工程师，负责接口。",
                        "answer": "已核对接口要求并记录选择。",
                        "files": [{"name": "岗位笔记.txt", "text": "接口须支持重试。"}],
                        "search": {
                            "query": "接口重试实践",
                            "results": [
                                {
                                    "title": "重试指南",
                                    "url": "https://example.org/retry",
                                    "text": "先判断幂等性。",
                                }
                            ],
                        },
                        "decision": {
                            "question": "优先哪项？",
                            "labels": ["接口", "文档"],
                            "selected": 0,
                            "note": "先处理关键路径",
                        },
                        "jd": "Python 后端工程师，负责接口。",
                        "jd_meta": {
                            "company": "栖桥科技",
                            "role": "Python 后端工程师",
                            "city": "杭州",
                            "domain": "冷链运输",
                            "base": 20,
                        },
                    },
                    {"user": "继续整理下一步。", "answer": "先核对接口边界。"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    output = tmp_path / "output"
    manifest = await generate_history(timeline, output)
    assert manifest["complete"]
    assert manifest["turn_count"] == 2
    assert manifest["turns"][0]["tool_calls"] == [
        "web_search",
        "query",
        "analyze_job_description",
    ]
    messages = [
        json.loads(line)
        for line in (output / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    tools = [message["data"] for message in messages if message["type"] == "tool"]
    assert [message["name"] for message in tools] == manifest["turns"][0]["tool_calls"]
    assert json.loads(tools[1]["content"])["selected_options"][0]["label"] == "接口"
    assert tools[1]["artifact"]["question"] == "优先哪项？"
    assert tools[2]["artifact"]["detail"]["raw_text"] == "Python 后端工程师，负责接口。"
    jd_result = tools[2]["artifact"]["detail"]["result"]
    assert jd_result["company_name"] == "栖桥科技"
    assert jd_result["job_title"] == "Python 后端工程师"
    assert jd_result["primary_location"] == "杭州"
    assert (jd_result["salary"]["min_monthly"], jd_result["salary"]["max_monthly"]) == (
        20,
        25,
    )
    assert manifest["capacity"]["resolved_context_window"] == 2_000_000
    first = manifest["turns"][0]
    report = await verify_recovery(
        output / "history.sqlite3",
        thread_id=manifest["thread_id"],
        checkpoint_id=first["checkpoint_id"],
        expected_message_count=first["message_count"],
    )
    assert report.attachment_count == 1
    assert report.analysis_count == 1
    limited = await generate_history(timeline, tmp_path / "limited", limit=1)
    assert limited["turn_count"] == 1
    assert limited["message_count"] == first["message_count"]

    # Continue from an older checkpoint on an isolated copy of the same thread.
    branch_path = tmp_path / "branch.sqlite3"
    shutil.copy2(output / "history.sqlite3", branch_path)
    db_config = SQLiteDatabaseConfig(path=str(branch_path))
    database = DatabaseManager(db_config)
    async_database = AsyncDatabaseManager(db_config)

    class FollowUpModel:
        def bind_tools(self, _tools):
            return self

        async def ainvoke(self, _messages):
            return AIMessage(content="后续任务已完成。")

    monkeypatch.setattr(
        "agent.graphs.model_call.load_chat_model",
        lambda *_args, **_kwargs: FollowUpModel(),
    )
    try:
        graph = SupervisorAgent(
            config=Config(context_compaction=ContextCompactionConfig(enabled=False)),
            checkpointer=DatabaseCheckpointer(database, async_database),
        ).get_agent()
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content="执行独立后续任务。")]},
            recovery_config(manifest["thread_id"], first["checkpoint_id"]),
            durability="exit",
        )
        assert len(result["messages"]) == first["message_count"] + 2
        assert result["messages"][-1].content == "后续任务已完成。"
        assert not any(
            message.content == "继续整理下一步。" for message in result["messages"]
        )
    finally:
        database.dispose()
        await async_database.dispose()
