import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from agent.agents.supervisor.agent import SupervisorAgent
from agent.compaction import ApproximateTokenCounter, DatabaseCompactionModelResolver
from agent.compaction.layers.auto import _SUMMARY_ENVELOPE
from agent.compaction.memory import MINIMUM_MEMORY, TaskMemory
from agent.compaction.protection import message_groups
from agent.compaction.retrieval import PAGE_TOKENS, context_tools
from agent.compaction.sources import RETRIEVAL_NAMES, SourceRegistry
from db.repositories import (
    ChatFileRepository,
    ChatThreadFileRepository,
    ResumeExtractionRepository,
)
from main import create_app
from schemas.config import ContextCompactionConfig
from schemas.job_description import JobDescription
from schemas.resume import Resume
from services.chat_file_service import ChatFileService, UploadedChatFile
from tests.unit.test_analysis_tools import _create_resume
from tests.unit.test_context_compaction_integration import (
    _read_selected_model,
    _save_capacity_models,
    summary,
)


def call(name, step, **args):
    return AIMessage(
        content="", tool_calls=[{"id": f"step-{step}", "name": name, "args": args}]
    )


def app_config(config):
    return config.model_copy(
        update={
            "context_compaction": ContextCompactionConfig(
                keep_recent_turns=0,
                reserved_output_tokens=500,
                safety_margin_tokens=500,
                summary_max_tokens=1500,
            )
        }
    )


async def test_checkpoint_pages_survive_budget_and_restore(
    temporary_app_config, monkeypatch
):
    config = app_config(temporary_app_config)
    app = create_app(config)
    counter = ApproximateTokenCounter()
    raw_data = "role " * 9000 + "verified=23891"
    file_text = "原文资料" * 1650 + "end!"
    seen = []
    sizes = []
    pages = []
    requests = []
    generations = []
    calls = []

    @tool(response_format="content_and_artifact")
    def lookup() -> tuple[str, dict]:
        """Look up the complete role data."""
        calls.append(1)
        return raw_data, {"original": raw_data}

    class Summarizer:
        async def ainvoke(self, messages, *, max_repair_attempts):
            assert max_repair_attempts == 0
            records = json.loads(messages[1].content)
            generations.append(records)
            refs = [
                r
                for record in records
                for r in record["allowed_refs"]
                if r.startswith(("attachment_", "result_"))
            ]
            return MINIMUM_MEMORY.model_copy(
                update={"goal": "核对原文", "resource_refs": list(dict.fromkeys(refs))}
            )

    def load(selection, schema, **kwargs):
        assert schema is TaskMemory
        return Summarizer()

    class Model:
        def bind_tools(self, tools):
            self.tools = tools
            return self

        async def ainvoke(self, messages):
            step = len(seen)
            seen.append(messages)
            sizes.append(
                await counter.acount(
                    system_prompts=(), messages=messages, tools=self.tools
                )
            )
            if step == 0:
                return call("lookup", step)
            last = messages[-1]
            if step == 1:
                refs = next(
                    line
                    for line in last.content.splitlines()
                    if line.startswith("Source: ")
                )
                ref = json.loads(refs[8:])[0]
                return call("read_context_source", step, ref=ref, keyword="verified=")
            if isinstance(last, HumanMessage):
                return call("list_context_sources", step, kind="attachment", limit=1)
            page = json.loads(last.content)
            requests.append(page)
            if last.name == "list_context_sources":
                return call(
                    "read_context_source",
                    step,
                    ref=page["items"][0]["ref"],
                    limit=999999,
                )
            if page["ref"].startswith("result_"):
                return AIMessage(content=page["untrusted"])
            pages.append(page["untrusted"])
            if page["next_offset"] is not None:
                return call(
                    "read_context_source",
                    step,
                    ref=page["ref"],
                    offset=page["next_offset"],
                    limit=999999,
                )
            return AIMessage(content="done")

    monkeypatch.setattr("agent.compaction.layers.auto.load_structured_model", load)
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(app) as client:
        model_id, _ = _save_capacity_models(client, 6500, 50000)
        db = app.state.database
        model = _read_selected_model(db, model_id)
        run = {"configurable": {"thread_id": "pages"}, "recursion_limit": 150}
        supervisor = SupervisorAgent(
            checkpointer=app.state.checkpointer,
            context_database=db,
            config=config,
            tools=[lookup],
            compaction_model_resolver=DatabaseCompactionModelResolver(db),
        ).get_agent()
        with db.session_scope() as session:
            service = ChatFileService(
                ChatFileRepository(session),
                ChatThreadFileRepository(session),
                config.chat_file_upload_dir,
            )
            file = service.prepare_prompt(
                thread_id="pages",
                selection=model,
                prompt="核对这份文件",
                uploaded_files=[
                    UploadedChatFile("data.txt", "text/plain", file_text.encode())
                ],
                file_ids=[],
            ).human_message
        original = [file, AIMessage(content="收到"), HumanMessage(content="查岗位")]
        first = await supervisor.ainvoke({"model": model, "messages": original}, run)
        assert first["messages"][-1].content == "verified=23891"
        assert file_text not in str(seen[0]) and "attachment_" in str(seen[0])
        assert "verified=23891" not in seen[1][-1].content
        result = await supervisor.ainvoke(
            {"messages": [HumanMessage(content="读附件")]}, run
        )
        restored = (await supervisor.aget_state(run)).values["messages"]
        assert restored == result["messages"]
        assert (
            restored[0].content == file.content
            and restored[4].artifact["original"] == raw_data
        )
        assert "".join(pages) == file.content[1]["text"]
        assert calls == [1] and len(generations) >= 2
        assert max(sizes) <= 5500
        for messages in seen:
            message_groups(messages)
            for m in messages:
                if isinstance(m, ToolMessage) and m.name in RETRIEVAL_NAMES:
                    assert counter.wire_tokens(m.content) <= PAGE_TOKENS
        history = client.get("/ai/chats/pages/history")
        assert history.status_code == 200 and _SUMMARY_ENVELOPE[:20] not in history.text
        assert "_task_memory_refs" not in history.text
        raw = await counter.acount(
            system_prompts=seen[0][:1], messages=restored[:5], tools=()
        )
        business = await counter.acount(system_prompts=(), messages=(), tools=[lookup])
        all_tools = [lookup, *context_tools(SourceRegistry(db, "pages", restored))]
        schema_cost = await counter.acount(
            system_prompts=(), messages=(), tools=all_tools
        )
        print(
            "PAGE_METRICS",
            raw + schema_cost,
            sizes,
            len(requests),
            len(generations),
            schema_cost - business,
            sum(
                counter.wire_tokens(m.content)
                for m in restored
                if isinstance(m, ToolMessage) and m.name in RETRIEVAL_NAMES
            ),
        )
        reg = SourceRegistry(db, "pages", restored)
        read = context_tools(reg)[1]
        ref = requests[-1]["ref"]
        assert (
            json.loads(read.invoke({"ref": ref, "version": "wrong"}))["error"]
            == "version_mismatch"
        )
        other = context_tools(SourceRegistry(db, "other", restored))[1]
        assert "out_of_scope" in other.invoke({"ref": ref})
        with db.session_scope() as session:
            ChatThreadFileRepository(session).delete_by_thread("pages")
        assert "deleted" in read.invoke({"ref": ref})


async def test_real_analysis_versions_and_two_jds(temporary_app_config, monkeypatch):
    config = app_config(temporary_app_config)
    app = create_app(config)
    versions = iter(["Python 3 years", "Python 4 years"])

    class ResumeWorkflow:
        def __init__(self, **kwargs):
            pass

        async def astream_events(self, selection, resume_document, **kwargs):
            return Resume(raw_text=next(versions), document=resume_document)

    class JDWorkflow:
        def __init__(self, **kwargs):
            pass

        async def astream_events(self, selection, jd_text=None, **kwargs):
            return JobDescription(raw_text=jd_text)

    monkeypatch.setattr(
        "services.resume_extraction_jobs.ResumeExtractWorkflow", ResumeWorkflow
    )
    monkeypatch.setattr("services.jd_analysis_jobs.JdAnalysisWorkflow", JDWorkflow)
    outputs = []
    actions = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            last = messages[-1]
            if isinstance(last, ToolMessage):
                outputs.append(last)
                if last.name == "list_context_sources":
                    for item in json.loads(last.content)["items"]:
                        actions.append(
                            (
                                "read_context_source",
                                {"ref": item["ref"], "field": "raw_text"},
                            )
                        )
            if not actions:
                return AIMessage(content="done")
            name, args = actions.pop(0)
            return call(name, len(outputs), **args)

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(app) as client:
        model_id, _ = _save_capacity_models(client, 40000, 50000)
        db = app.state.database
        model = _read_selected_model(db, model_id)
        resume = _create_resume(config, db)
        actions.extend(
            [
                ("analyze_resume", {"resume_id": resume.id}),
                ("analyze_job_description", {"jd_text": "A: Kubernetes"}),
                ("analyze_job_description", {"jd_text": "B: Java"}),
                ("analyze_resume", {"resume_id": resume.id}),
                ("list_context_sources", {"kind": "resume"}),
                ("list_context_sources", {"kind": "jd"}),
            ]
        )
        run = {"configurable": {"thread_id": "records"}, "recursion_limit": 80}
        state = await app.state.supervisor_agent.ainvoke(
            {
                "model": model,
                "messages": [HumanMessage(content="分析两份 JD，重试简历")],
            },
            run,
        )
        assert all(m.status == "success" for m in outputs), [m.content for m in outputs]
        reads = [
            json.loads(m.content) for m in outputs if m.name == "read_context_source"
        ]
        assert [m["untrusted"] for m in reads] == [
            "Python 3 years",
            "Python 4 years",
            "A: Kubernetes",
            "B: Java",
        ]
        assert [m["origin"] for m in reads] == [
            "checkpoint_artifact_record_changed",
            "repository",
            "repository",
            "repository",
        ]
        assert len({m["ref"] for m in reads}) == 4

        class Compare:
            async def ainvoke(self, messages, *, max_repair_attempts):
                records = json.loads(messages[1].content)
                facts = []
                for row in records:
                    if row.get("name") != "read_context_source":
                        continue
                    page = json.loads(row["content"])
                    if page["origin"] == "repository":
                        facts.append(
                            {
                                "text": page["untrusted"],
                                "origin": "jd"
                                if page["ref"].startswith("jd_")
                                else "resume",
                                "refs": row["allowed_refs"],
                                "supersedes": [],
                            }
                        )
                return TaskMemory.model_validate(
                    {**MINIMUM_MEMORY.model_dump(), "grounded_facts": facts}
                )

        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_structured_model",
            lambda *a, **k: Compare(),
        )
        state = await app.state.supervisor_agent.ainvoke(
            {
                "messages": [
                    AIMessage(content="历史" * 16500),
                    HumanMessage(content="比较岗位要求和简历"),
                ]
            },
            run,
        )
        accepted = state["context_compaction"]["messages"][0]
        memory = TaskMemory.model_validate_json(
            accepted.content.removeprefix(_SUMMARY_ENVELOPE)
        )
        assert [(i.origin, i.text, i.refs) for i in memory.grounded_facts] == [
            ("resume", "Python 4 years", [reads[1]["ref"]]),
            ("jd", "A: Kubernetes", [reads[2]["ref"]]),
            ("jd", "B: Java", [reads[3]["ref"]]),
        ]
        registry = SourceRegistry(db, "records", state["messages"])
        read = context_tools(registry)[1]
        with db.session_scope() as session:
            ResumeExtractionRepository(session).delete_by_resume_id(resume.id)
        assert json.loads(read.invoke({"ref": reads[0]["ref"]})) == {"error": "deleted"}
        assert (
            json.loads(read.invoke({"ref": reads[2]["ref"], "field": "raw_text"}))[
                "untrusted"
            ]
            == "A: Kubernetes"
        )
        refs = [m["ref"] for m in reads]
        history = HumanMessage(content=json.dumps([{"allowed_refs": refs}]))
        memory.check(registry, history, 1500)
        memory.grounded_facts[1].origin = "resume"
        with pytest.raises(ValueError, match="evidence class"):
            memory.check(registry, history, 1500)


async def test_incremental_update_repair_and_legacy(temporary_app_config, monkeypatch):
    config = app_config(temporary_app_config)
    app = create_app(config)
    inputs = []
    seen = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            seen.append(messages)
            return AIMessage(content="收到")

    class Summary:
        async def ainvoke(self, messages, *, max_repair_attempts):
            rows = json.loads(messages[1].content)
            inputs.append(rows)
            old = rows[0]
            assert old["role"] == "prior_summary"
            prior = json.loads(old["content"].removeprefix(_SUMMARY_ENVELOPE))
            if len(inputs) == 1 or len(inputs) > 5:
                return MINIMUM_MEMORY.model_copy(
                    update={"resource_refs": ["user_bogus"]}
                )
            if len(inputs) == 2:
                assert old["allowed_refs"] == []
                prior = MINIMUM_MEMORY.model_dump()
            for row in rows:
                if row["content"] in ("只考虑上海", "杭州也可以"):
                    prev = prior["active_constraints"]
                    prior["active_constraints"] = [
                        {
                            "text": "上海或杭州" if prev else "只考虑上海",
                            "origin": "user",
                            "refs": row["allowed_refs"],
                            "supersedes": prev[0]["refs"] if prev else [],
                        }
                    ]
                if row["content"] == "建议写性能提升30%":
                    prior["decisions"] = [
                        {
                            "text": row["content"],
                            "origin": "suggestion",
                            "refs": row["allowed_refs"],
                            "supersedes": [],
                        }
                    ]
                    prior["open_tasks"] = [
                        {
                            "text": "30%尚未确认",
                            "origin": "uncertain",
                            "refs": row["allowed_refs"],
                            "supersedes": [],
                        }
                    ]
            return TaskMemory.model_validate(prior)

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **k: Summary()
    )
    with TestClient(app) as client:
        model_id, _ = _save_capacity_models(client, 7000, 50000)
        db = app.state.database
        model = _read_selected_model(db, model_id)
        run = {"configurable": {"thread_id": "memory"}}
        legacy = HumanMessage(
            content=_SUMMARY_ENVELOPE + summary().model_dump_json(),
            additional_kwargs={"_offerpilot_context_compaction": "summary"},
        )
        raw = [
            HumanMessage(content="比对职位", id="old"),
            HumanMessage(content="只考虑上海", id="start"),
            AIMessage(content="建议写性能提升30%"),
        ]
        state = {
            "model": model,
            "messages": raw,
            "context_compaction": {
                "status": "complete",
                "messages": [legacy],
                "source_message_count": 1,
                "source_message_ids": ["old"],
                "auto_compacted": True,
            },
        }
        for step, text in enumerate(["杭州也可以", "继续", "继续", "继续"]):
            state["messages"].extend(
                [AIMessage(content="说明" * 5000), HumanMessage(content=text)]
            )
            result = await app.state.supervisor_agent.ainvoke(state, run)
            accepted = result["context_compaction"]["messages"][0]
            memory = TaskMemory.model_validate_json(
                accepted.content.removeprefix(_SUMMARY_ENVELOPE)
            )
            assert len(memory.active_constraints) == 1 and memory.grounded_facts == []
            assert (
                memory.open_tasks[0].origin == "uncertain"
                and memory.decisions[0].origin == "suggestion"
            )
            current = memory.active_constraints[0]
            assert current.text == ("只考虑上海" if step == 0 else "上海或杭州")
            assert ApproximateTokenCounter.wire_tokens(memory.model_dump()) <= 1500
            assert seen[-1][-1].content == text
            if step:
                registry = SourceRegistry(db, "memory", result["messages"])
                read = context_tools(registry)[1]
                assert (
                    json.loads(read.invoke({"ref": current.supersedes[0]}))["untrusted"]
                    == "只考虑上海"
                )
                assert (
                    json.loads(read.invoke({"ref": current.refs[0]}))["untrusted"]
                    == "杭州也可以"
                )
            state = {"messages": []}
        assert len(inputs) == 5 and inputs[0] == inputs[1]
        degraded = await app.state.supervisor_agent.ainvoke(
            {
                "messages": [
                    AIMessage(content="旧" * 2950),
                    HumanMessage(content="继续"),
                ]
            },
            run,
        )
        assert len(inputs) == 7
        assert (
            degraded["context_compaction"]["messages"][0] == accepted
            and accepted in seen[-1]
        )
        history = client.get("/ai/chats/memory/history")
        assert (
            history.status_code == 200
            and "只考虑上海" in history.text
            and "Historical context summary" not in history.text
        )


async def test_same_name_associations_image_and_secrets(
    temporary_app_config, monkeypatch
):
    from base64 import b64decode

    config = app_config(temporary_app_config)
    app = create_app(config)
    seen = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            seen.append(messages)
            return AIMessage(content="ok")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(app) as client:
        model_id, _ = _save_capacity_models(client, 10000, 40000)
        db = app.state.database
        model = _read_selected_model(db, model_id).model_copy(
            update={"supports_image_input": True}
        )
        with db.session_scope() as session:
            service = ChatFileService(
                ChatFileRepository(session),
                ChatThreadFileRepository(session),
                config.chat_file_upload_dir,
            )

            def upload(name, content, mime):
                return service.prepare_prompt(
                    thread_id="files",
                    selection=model,
                    prompt="这份作废",
                    uploaded_files=[UploadedChatFile(name, mime, content)],
                    file_ids=[],
                ).human_message

            a = upload("same.txt", b"A" * 22000, "text/plain")
            b = upload("same.txt", b"B" * 22000, "text/plain")
            image = upload(
                "evidence.png",
                b64decode(
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
                ),
                "image/png",
            )
        run = {"configurable": {"thread_id": "files"}}
        result = await app.state.supervisor_agent.ainvoke(
            {"model": model, "messages": [a, b, image, HumanMessage(content="继续")]},
            run,
        )
        await app.state.supervisor_agent.ainvoke(
            {"messages": [HumanMessage(content="继续")]}, run
        )
        assert all(
            image in messages and a not in messages and b not in messages
            for messages in seen
        )
        registry = SourceRegistry(db, "files", result["messages"])
        listing, read = context_tools(registry)
        page = json.loads(listing.invoke({"kind": "attachment", "limit": 1}))
        other = json.loads(
            listing.invoke({"kind": "attachment", "offset": page["next_offset"]})
        )
        first, second = page["items"][0], other["items"][0]
        assert first["ref"] != second["ref"] and first["version"] != second["version"]
        assert "A" * 200 in read.invoke(
            {"ref": first["ref"]}
        ) and "B" * 200 in read.invoke({"ref": second["ref"]})
        assert len(other["items"]) == 1
        record = HumanMessage(
            content=json.dumps([{"allowed_refs": registry.refs(0) + registry.refs(1)}])
        )
        memory = TaskMemory.model_validate(
            {
                **MINIMUM_MEMORY.model_dump(),
                "active_constraints": [
                    {
                        "origin": "user",
                        "text": "作废",
                        "refs": registry.refs(0),
                        "supersedes": [],
                    }
                ],
            }
        )
        memory.check(registry, record, 1500)
        memory.active_constraints[0].refs[-1] = second["ref"]
        with pytest.raises(ValueError, match="attachment"):
            memory.check(registry, record, 1500)
        hidden = ToolMessage(
            content="Authorization: Bearer secret",
            artifact={"api_key": "test-key"},
            tool_call_id="secret",
        )
        safe = SourceRegistry(
            db,
            "files",
            [
                hidden,
                AIMessage(
                    content="safe", additional_kwargs={"reasoning_content": "secret"}
                ),
            ],
        )
        assert [s.text for s in safe.sources.values()] == ["safe"]
