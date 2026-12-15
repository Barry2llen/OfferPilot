import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import SecretStr

from agent.agents.supervisor.agent import SupervisorAgent
from agent.compaction import (
    ApproximateTokenCounter,
    ContextCompactionError,
    DatabaseCompactionModelResolver,
    build_supervisor_compactor,
)
from agent.compaction.durable import valid_memory
from agent.compaction.index import RegistryCache
from agent.compaction.layers.auto import _SUMMARY_ENVELOPE
from agent.compaction.memory import MINIMUM_MEMORY, TaskMemory
from agent.compaction.protection import message_groups
from agent.compaction.retrieval import PAGE_TOKENS, context_tools
from agent.compaction.sources import RETRIEVAL_NAMES, SourceRegistry
from agent.compaction.views import read_snapshot, view_entries
from db.repositories import (
    ChatFileRepository,
    ChatThreadFileRepository,
    JobDescriptionAnalysisRepository,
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
        run: RunnableConfig = {
            "configurable": {"thread_id": "pages"},
            "recursion_limit": 150,
        }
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
        assert isinstance(file.content[1], dict)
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
        cache = RegistryCache(db)
        cache.build("pages", restored[:1])
        reg = cache.build("pages", restored)
        baseline = SourceRegistry(db, "pages", restored)
        assert (
            cache.stats.incremental == 1
            and reg.files == baseline.files
            and reg.sources == baseline.sources
        )
        assert reg.prefixes == baseline.prefixes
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
        assert not json.loads(context_tools(reg)[0].invoke({"kind": "attachment"}))[
            "items"
        ]
        revoked = cache.build("pages", restored)
        assert cache.stats.full == 2 and ref not in revoked.sources
        assert revoked.prefixes == SourceRegistry(db, "pages", restored).prefixes
        assert revoked.prefixes != reg.prefixes
        # A lost grant must not silently restore the original blocks or old read pages.
        from dataclasses import replace

        from tests.unit.test_context_compaction_integration import request

        compactor = build_supervisor_compactor(config)
        assert compactor
        req = request(restored, model=model, settings=config.context_compaction)
        with pytest.raises(ContextCompactionError, match="Attachment access"):
            await compactor.acompact(replace(req, tools=tuple(context_tools(revoked))))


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
            assert isinstance(jd_text, str)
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
                    assert isinstance(last.content, str)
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
        cache = RegistryCache(db)
        cache.build("records", state["messages"][:4])
        registry = cache.build("records", state["messages"])
        listing, read = context_tools(registry)
        saved = state["context_compaction"]
        assert valid_memory(saved, registry)
        before_deletion = registry.for_request()
        assert registry.references_available({reads[0]["ref"]})
        refs = [m["ref"] for m in reads]
        history = HumanMessage(content=json.dumps([{"allowed_refs": refs}]))
        memory.check(registry, history, 1500)
        memory.grounded_facts[1].origin = "resume"
        with pytest.raises(ValueError, match="evidence class"):
            memory.check(registry, history, 1500)
        memory.grounded_facts[1].origin = "jd"
        with db.session_scope() as session:
            ResumeExtractionRepository(session).delete_by_resume_id(resume.id)
        assert json.loads(read.invoke({"ref": reads[0]["ref"]})) == {"error": "deleted"}
        assert (
            json.loads(read.invoke({"ref": reads[2]["ref"], "field": "raw_text"}))[
                "untrusted"
            ]
            == "A: Kubernetes"
        )
        assert not valid_memory(saved, registry)
        assert not valid_memory(saved, before_deletion)
        with pytest.raises(ValueError, match="Invalid references"):
            memory.check(registry, history, 1500)
        assert not json.loads(listing.invoke({"kind": "resume"}))["items"]
        jd_id = registry.sources[reads[2]["ref"]].resource_id
        with db.session_scope() as session:
            assert JobDescriptionAnalysisRepository(session).delete(jd_id)
        assert cache.build("records", state["messages"]) is registry
        assert registry.references_available({reads[3]["ref"]})
        for ref in refs[:3]:
            index = registry.origins[ref]
            aliases = registry.refs(index)
            assert {"result", "artifact"} <= {registry.sources[r].kind for r in aliases}
            for alias in aliases:
                assert json.loads(read.invoke({"ref": alias})) == {"error": "deleted"}
                candidate = MINIMUM_MEMORY.model_copy(update={"resource_refs": [alias]})
                with pytest.raises(ValueError, match="Invalid references"):
                    candidate.check(
                        registry,
                        HumanMessage(content=json.dumps([{"allowed_refs": aliases}])),
                        1500,
                    )
        # One assistant can issue multiple calls. Only the deleted sibling loses its args.
        jobs = [state["messages"][registry.origins[r]] for r in refs[2:]]
        pair = AIMessage(
            content="",
            tool_calls=[
                dict(
                    name=m.name,
                    id=m.tool_call_id,
                    args={"jd_text": m.artifact["detail"]["raw_text"]},
                )
                for m in jobs
            ],
        )
        pair_cache = RegistryCache(db)
        pair_cache.build("records", [pair])
        paired = pair_cache.build("records", [pair, *jobs])
        hidden, live = paired.refs(0)
        with pytest.raises(LookupError, match="deleted"):
            paired.resolve(hidden)
        assert "B: Java" in paired.resolve(live)[0].text
        projection = paired.for_request()
        assert projection.refs(0) == [live]
        prepared = projection.request_message(0, pair)
        assert prepared.tool_calls[0]["args"] == {}
        assert prepared.tool_calls[1] == pair.tool_calls[1]
        assert pair.tool_calls[0]["args"] == {"jd_text": "A: Kubernetes"}

        scoped = registry.for_request()
        assert read_snapshot(state, state["messages"], scoped) is None
        entries, _ = view_entries(state["messages"], None, scoped)
        message_groups([entry.rendered for entry in entries])
        for index in scoped.deleted:
            assert scoped.refs(index) == []
            assert entries[index].rendered.content == '{"error":"deleted"}'
            assert entries[index].rendered.artifact is None
            assert state["messages"][index].content != entries[index].rendered.content
        assert (
            state["messages"][registry.origins[refs[1]]].artifact["detail"]["raw_text"]
            == "Python 4 years"
        )

        # Rebuild from the same checkpoint with neither deleted projections nor
        # their equivalent tool results and historical read pages.
        attempts = []

        class Rebuild:
            async def ainvoke(self, messages, *, max_repair_attempts):
                rows = json.loads(messages[1].content)
                attempts.append(rows)
                return MINIMUM_MEMORY.model_copy(update={"resource_refs": [refs[3]]})

        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_structured_model",
            lambda *a, **k: Rebuild(),
        )
        rebuilt = await app.state.supervisor_agent.ainvoke(
            {"messages": [HumanMessage(content="继续比较")]}, run
        )
        assert len(attempts) == 1
        assert not any(row["role"] == "prior_summary" for row in attempts[0])
        assert "Python 4 years" not in str(attempts[0]) and "A: Kubernetes" not in str(
            attempts[0]
        )
        assert rebuilt["context_compaction"]["revision"] == saved["revision"] + 1
        assert set(rebuilt["context_compaction"]["evidence"]) == {refs[3]}
        assert rebuilt["messages"][: len(state["messages"])] == state["messages"]

        # A deletion racing generation invalidates the prepared view even when
        # the candidate itself has stopped citing the deleted analysis.
        def delete_remaining_job():
            with db.session_scope() as session:
                assert JobDescriptionAnalysisRepository(session).delete(
                    registry.sources[refs[3]].resource_id
                )

        class DeleteDuringGeneration:
            async def ainvoke(self, messages, *, max_repair_attempts):
                await asyncio.to_thread(delete_remaining_job)
                return MINIMUM_MEMORY

        async def stop(request):
            raise RuntimeError(request["message"])

        monkeypatch.setattr("agent.graphs.model_call.ask_user", stop)
        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_structured_model",
            lambda *a, **k: DeleteDuringGeneration(),
        )
        with pytest.raises(RuntimeError, match="Context changed"):
            await app.state.supervisor_agent.ainvoke(
                {
                    "messages": [
                        AIMessage(content="历史" * 16500),
                        HumanMessage(content="再比较"),
                    ]
                },
                run,
                durability="sync",
            )
        restored = await app.state.supervisor_agent.aget_state(run)
        assert restored.values["context_compaction"] == rebuilt["context_compaction"]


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
                assert rows[1]["recovered"] and rows[1]["allowed_refs"]
                assert rows[1]["content"] == "禁止自动投递"
                with pytest.raises(ValueError, match="Legacy constraints"):
                    MINIMUM_MEMORY.check(registry, messages[1], 1500)
                prior = MINIMUM_MEMORY.model_dump()
                assert old["legacy_constraints"] == ["禁止自动投递"]
                prior["migration"] = [
                    dict(
                        index=0,
                        disposition="kept",
                        target=0,
                        refs=rows[1]["allowed_refs"],
                    )
                ]
            for row in rows:
                if row["content"] == "禁止自动投递":
                    prior["active_constraints"].append(
                        dict(
                            text=row["content"],
                            origin="user",
                            refs=row["allowed_refs"],
                            supersedes=[],
                        )
                    )
                if row["content"] in ("只考虑上海", "杭州也可以"):
                    prev = prior["active_constraints"][1:]
                    prior["active_constraints"][1:] = [
                        {
                            "text": "上海或杭州" if prev else "只考虑上海",
                            "origin": "user",
                            "refs": row["allowed_refs"],
                            "supersedes": [prev[0]["constraint_id"]] if prev else [],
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
            content=_SUMMARY_ENVELOPE
            + summary()
            .model_copy(update={"key_context_and_constraints": ["禁止自动投递"]})
            .model_dump_json(),
            additional_kwargs={"_offerpilot_context_compaction": "summary"},
        )
        raw = [
            HumanMessage(content="禁止自动投递", id="old"),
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
        registry = SourceRegistry(db, "memory", raw)
        for step, text in enumerate(["杭州也可以", "继续", "继续", "继续"]):
            state["messages"].extend(
                [AIMessage(content="说明" * 5000), HumanMessage(content=text)]
            )
            result = await app.state.supervisor_agent.ainvoke(state, run)
            accepted = result["context_compaction"]["messages"][0]
            memory = TaskMemory.model_validate_json(
                accepted.content.removeprefix(_SUMMARY_ENVELOPE)
            )
            assert len(memory.active_constraints) == 2 and memory.grounded_facts == []
            assert (
                memory.open_tasks[0].origin == "uncertain"
                and memory.decisions[0].origin == "suggestion"
            )
            restriction, current = memory.active_constraints
            registry = SourceRegistry(db, "memory", result["messages"])
            assert restriction.text == "禁止自动投递"
            assert restriction.refs == registry.refs(0)
            if not step:
                original_id = current.constraint_id
            assert current.text == ("只考虑上海" if step == 0 else "上海或杭州")
            assert ApproximateTokenCounter.wire_tokens(memory.model_dump()) <= 1500
            assert seen[-1][-1].content == text
            if step:
                registry = SourceRegistry(db, "memory", result["messages"])
                read = context_tools(registry)[1]
                assert current.supersedes == [original_id]
                assert original_id not in memory.references()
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


def test_independent_constraints_from_one_message_and_query_answer(
    temporary_database_manager,
):
    raw = [
        HumanMessage(content="只考虑上海，月薪不低于 20k，禁止自动投递"),
        ToolMessage(
            name="query",
            tool_call_id="q",
            content=json.dumps({"free_text": "杭州也可以"}),
            artifact={"question": "地点？"},
        ),
    ]
    registry = SourceRegistry(temporary_database_manager, "decisions", raw)
    original, answer = registry.refs(0)[0], registry.refs(1)[0]
    assert registry.sources[answer].kind == "user"
    assert [registry.sources[ref].kind for ref in registry.refs(1)] == [
        "user",
        "result",
        "artifact",
    ]

    def constraint(text, ref, replaces=()):
        return dict(text=text, origin="user", refs=[ref], supersedes=list(replaces))

    def memory(items):
        return TaskMemory.model_validate(
            {**MINIMUM_MEMORY.model_dump(), "active_constraints": items}
        )

    first = memory(
        [
            constraint(text, original)
            for text in ["上海", "月薪不低于 20k", "禁止自动投递"]
        ]
    )
    city, salary, apply = first.active_constraints
    history = HumanMessage(
        content=json.dumps(
            [
                {
                    "allowed_refs": [original, answer],
                    "prior_constraints": first.model_dump()["active_constraints"],
                }
            ]
        )
    )
    update = constraint("上海或杭州", answer, [city.constraint_id])
    with pytest.raises(ValueError, match="Missing prior constraint"):
        memory([update]).check(registry, history, 1500)
    with pytest.raises(ValueError, match="later user evidence"):
        memory(
            [constraint("上海或杭州", original, [city.constraint_id]), salary, apply]
        ).check(registry, history, 1500)
    current = memory([update, salary, apply])
    current.check(registry, history, 1500)
    assert current.references() == {original, answer}
    assert len({item.constraint_id for item in first.active_constraints}) == 3
    with pytest.raises(ValueError, match="remains active"):
        memory([city, update, salary, apply]).check(registry, history, 1500)
    with pytest.raises(ValueError, match="Unknown replacement"):
        memory([constraint("上海或杭州", answer, [original])]).check(
            registry, history, 1500
        )


def test_legacy_attachment_user_source_excludes_payload(temporary_database_manager):
    legacy = HumanMessage(
        content=[
            {"type": "text", "text": "question and references"},
            {"type": "text", "text": "private document"},
        ],
        additional_kwargs={
            "attachments": [{"file_id": "A"}],
            "display_content": "question",
        },
    )
    registry = SourceRegistry(temporary_database_manager, "copy", [legacy])
    assert [source.text for source in registry.sources.values()] == ["question"]
    assert "private document" not in context_tools(registry)[1].invoke(
        {"ref": registry.refs(0)[0]}
    )


def test_responses_replay_metadata_counts_toward_input():
    from langchain_openai import ChatOpenAI

    message = AIMessage(
        content=[{"type": "text", "text": "ok"}],
        additional_kwargs={
            "reasoning": {
                "id": "rs_example",
                "type": "reasoning",
                "summary": [{"type": "summary_text", "text": "reason " * 3000}],
            },
            "tool_outputs": [{"type": "code_interpreter_call", "code": "x" * 6000}],
            "refusal": "y" * 3000,
        },
    )
    wire = ChatOpenAI(
        model="gpt-4o", api_key=SecretStr("test"), use_responses_api=True
    )._get_request_payload([message])["input"]
    counter = ApproximateTokenCounter()
    assert counter._message_tokens(message) >= counter.wire_tokens(wire) - 100 > 9000


@pytest.mark.parametrize("hard", [False, True])
async def test_legacy_migration_over_summary_budget_keeps_original(
    temporary_database_manager, monkeypatch, hard
):
    from dataclasses import replace

    from agent.compaction import ContextCompactionError, build_supervisor_compactor
    from schemas.config import Config
    from tests.unit.test_context_compaction_integration import request, selection

    settings = ContextCompactionConfig(
        default_max_context_tokens=40000, keep_recent_turns=0
    )
    old = HumanMessage(content="禁止自动投递" + "x" * 120000, id="old")
    suffix = AIMessage(content="y" * (31000 if hard else 24000), id="reply")
    current = HumanMessage(content="继续", id="latest")
    legacy = HumanMessage(
        content=_SUMMARY_ENVELOPE + summary().model_dump_json(),
        additional_kwargs={"_offerpilot_context_compaction": "summary"},
    )
    raw = [old, suffix, current]
    registry = SourceRegistry(temporary_database_manager, "migration", raw)
    req = replace(
        request(raw, model=selection("main"), settings=settings),
        tools=tuple(context_tools(registry)),
    )
    req.runtime.state["context_compaction"] = {
        "messages": [legacy],
        "source_message_count": 1,
        "source_message_ids": ["old"],
        "status": "complete",
        "auto_compacted": True,
    }
    pipeline = build_supervisor_compactor(Config(context_compaction=settings))
    assert pipeline is not None
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model",
        lambda *a, **k: pytest.fail("summary preflight must stop generation"),
    )
    if hard:
        with pytest.raises(
            ContextCompactionError, match="summary model's context capacity"
        ) as caught:
            await pipeline.acompact(req)
        result = caught.value.partial_result
        assert result is not None and result.snapshot_status == "pending_auto_compact"
    else:
        result = await pipeline.acompact(req)
        assert any("summary model's context capacity" in w for w in result.warnings)
    assert result.model_messages == [legacy, suffix, current]
    assert req.runtime.state.get("messages") == raw
