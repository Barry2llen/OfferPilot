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
from agent.compaction.index import RegistryCache
from agent.compaction.protection import message_groups
from agent.compaction.retrieval import PAGE_TOKENS, context_tools
from agent.compaction.sources import RETRIEVAL_NAMES, SourceRegistry
from agent.compaction.summary_input import SUMMARY_ENVELOPE as _SUMMARY_ENVELOPE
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
from tests.handoff_fixture import records as native_records
from tests.handoff_fixture import xml_reply
from tests.unit.test_analysis_tools import _create_resume
from tests.unit.test_context_compaction_integration import (
    _read_selected_model,
    _save_capacity_models,
)


def call(name, step, **args):
    return AIMessage(
        content="", tool_calls=[{"id": f"step-{step}", "name": name, "args": args}]
    )


def app_config(config):
    return config.model_copy(
        update={
            "context_compaction": ContextCompactionConfig(
                reserved_output_tokens=500,
                safety_margin_tokens=500,
                summary_token_cap=1500,
            )
        }
    )


def test_file_grants_follow_the_indexed_prefix(
    temporary_database_manager, temporary_chat_file_upload_dir
):
    from tests.unit.test_context_compaction_integration import selection

    db = temporary_database_manager
    db.initialize_tables()
    cache = RegistryCache(db)
    thread = "queued-uploads"

    def upload(name):
        with db.session_scope() as session:
            return ChatFileService(
                ChatFileRepository(session),
                ChatThreadFileRepository(session),
                temporary_chat_file_upload_dir,
            ).prepare_prompt(
                thread_id=thread,
                selection=selection("main"),
                prompt="Review the file",
                file_ids=[],
                uploaded_files=[UploadedChatFile(name, "text/plain", name.encode())],
            )

    first = upload("current.txt")
    history = [first.human_message]
    current = cache.build(thread, history)
    queued = upload("queued.txt")
    queued_id = queued.attachments[0].file_id
    assert current.file_grants_current() and current.still_current(history)
    assert cache.build(thread, history) is current

    extended = [*history, queued.human_message]
    following = cache.build(thread, extended)
    assert cache.stats.incremental == 1
    queued_ref = following.files[1][queued_id]
    assert "queued.txt" in following.resolve(queued_ref)[0].text
    with pytest.raises(LookupError, match="out_of_scope"):
        current.resolve(queued_ref)

    def change_mode(mode):
        with db.session_scope() as session:
            grant = ChatThreadFileRepository(session).get(thread, queued_id)
            assert grant is not None
            grant.injection_mode = mode

    change_mode("ocr_text")
    assert current.still_current(history)
    assert not following.file_grants_current()
    assert not following.still_current(extended)
    assert cache.build(thread, extended).missing_file_grant
    change_mode("text")
    restored = cache.build(thread, extended)
    assert restored.still_current(extended)
    assert restored.prefixes == following.prefixes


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
        async def ainvoke(self, messages, **kwargs):
            records = native_records(messages)
            generations.append(records)
            return AIMessage(content=xml_reply(messages, "核对原文。"))

    def load(selection, **kwargs):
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
            if isinstance(last, HumanMessage) and "核对原文。" not in last.content:
                return call("list_context_sources", step, kind="attachment", limit=1)
            assert isinstance(last.content, str)
            page = json.loads(last.content.split("核对原文。")[-1])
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

    monkeypatch.setattr("agent.compaction.layers.auto.load_chat_model", load)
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
        assert calls == [1] and not generations
        assert any("current_turn_progress" in str(batch) for batch in seen)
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
                    for item in json.loads(str(last.content))["items"]:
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
            async def ainvoke(self, messages, **kwargs):
                records = native_records(messages)
                facts = []
                for row in records:
                    if row.get("name") == "read_context_source":
                        page = json.loads(row["content"])
                        if page["origin"] == "repository":
                            facts.append(page["untrusted"])
                return AIMessage(content=xml_reply(messages, " | ".join(facts)))

        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_chat_model",
            lambda *a, **k: Compare(),
        )
        state = await app.state.supervisor_agent.ainvoke(
            {
                "messages": [
                    AIMessage(content="历史" * 17600),
                    HumanMessage(content="比较岗位要求和简历"),
                ]
            },
            run,
        )
        assert (
            "Python 4 years | A: Kubernetes | B: Java"
            in state["context_compaction"]["summary"]
        )
        cache = RegistryCache(db)
        cache.build("records", state["messages"][:4])
        registry = cache.build("records", state["messages"])
        listing, read = context_tools(registry)
        saved = state["context_compaction"]
        assert read_snapshot(state, state["messages"], registry.for_request()) == saved
        assert registry.references_available({reads[0]["ref"]})
        refs = [m["ref"] for m in reads]
        with db.session_scope() as session:
            ResumeExtractionRepository(session).delete_by_resume_id(resume.id)
        assert json.loads(read.invoke({"ref": reads[0]["ref"]})) == {"error": "deleted"}
        assert (
            json.loads(read.invoke({"ref": reads[2]["ref"], "field": "raw_text"}))[
                "untrusted"
            ]
            == "A: Kubernetes"
        )
        assert read_snapshot(state, state["messages"], registry.for_request()) is None
        assert not json.loads(listing.invoke({"kind": "resume"}))["items"]
        jd_id = registry.sources[reads[2]["ref"]].resource_id
        assert jd_id is not None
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
        assert isinstance(prepared, AIMessage)
        assert prepared.tool_calls[0]["args"] == {}
        assert prepared.tool_calls[1] == pair.tool_calls[1]
        assert pair.tool_calls[0]["args"] == {"jd_text": "A: Kubernetes"}

        scoped = registry.for_request()
        assert read_snapshot(state, state["messages"], scoped) is None
        entries = view_entries(state["messages"], None, scoped)
        message_groups([entry.rendered for entry in entries])
        assert scoped.deleted
        for index in scoped.deleted:
            assert scoped.refs(index) == []
            assert entries[index].rendered.content == '{"error":"deleted"}'
            rendered = entries[index].rendered
            assert isinstance(rendered, ToolMessage) and rendered.artifact is None
            assert state["messages"][index].content != entries[index].rendered.content
        assert (
            state["messages"][registry.origins[refs[1]]].artifact["detail"]["raw_text"]
            == "Python 4 years"
        )

        # Rebuild from the same checkpoint with neither deleted projections nor
        # their equivalent tool results and historical read pages.
        attempts = []

        class Rebuild:
            async def ainvoke(self, messages, **kwargs):
                rows = native_records(messages)
                attempts.append(rows)
                return AIMessage(content=xml_reply(messages, refs[3]))

        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_chat_model",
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
        assert refs[3] in rebuilt["context_compaction"]["summary"]
        assert rebuilt["messages"][: len(state["messages"])] == state["messages"]

        # A deletion racing generation invalidates the prepared view even when
        # the candidate itself has stopped citing the deleted analysis.
        def delete_remaining_job():
            with db.session_scope() as session:
                rid = registry.sources[refs[3]].resource_id
                assert rid is not None
                assert JobDescriptionAnalysisRepository(session).delete(rid)

        class DeleteDuringGeneration:
            async def ainvoke(self, messages, **kwargs):
                await asyncio.to_thread(delete_remaining_job)
                return AIMessage(content=xml_reply(messages, "updated"))

        async def stop(request):
            raise RuntimeError(request["message"])

        monkeypatch.setattr("agent.graphs.model_call.ask_user", stop)
        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_chat_model",
            lambda *a, **k: DeleteDuringGeneration(),
        )
        with pytest.raises(RuntimeError, match="Context changed"):
            await app.state.supervisor_agent.ainvoke(
                {
                    "messages": [
                        AIMessage(content="历史" * 17600),
                        HumanMessage(content="再比较"),
                    ]
                },
                run,
                durability="sync",
            )
        restored = await app.state.supervisor_agent.aget_state(run)
        assert restored.values["context_compaction"] == rebuilt["context_compaction"]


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
            image not in messages and a not in messages and b not in messages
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
        assert first["ref"] in registry.refs(0) and second["ref"] not in registry.refs(
            0
        )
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

    assert original != answer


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
    assert registry.missing_file_grant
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

    settings = ContextCompactionConfig(default_max_context_tokens=40000)
    old = HumanMessage(content="禁止自动投递" + "x" * 120000, id="old")
    suffix = AIMessage(content="y" * (31000 if hard else 24000), id="reply")
    current = HumanMessage(content="继续", id="latest")
    legacy = HumanMessage(
        content=_SUMMARY_ENVELOPE + '{"primary_request_and_intent":"continue"}',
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
        "agent.compaction.layers.auto.load_chat_model",
        lambda *a, **k: pytest.fail("summary preflight must stop generation"),
    )
    with pytest.raises(
        ContextCompactionError, match="summary model's context capacity"
    ):
        await pipeline.acompact(req)
    assert req.runtime.state["context_compaction"]["messages"] == [legacy]
    assert req.runtime.state.get("messages") == raw


async def test_legacy_image_page_and_ocr_are_really_delivered_once(
    temporary_app_config, monkeypatch
):
    from base64 import b64decode

    from agent.compaction import ApproximateTokenCounter

    config = app_config(temporary_app_config)
    app = create_app(config)
    seen = []

    class Main:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            seen.append(messages)
            last = messages[-1]
            if last.content == "查看图像":
                return call("list_context_sources", "image", kind="file")
            if isinstance(last, ToolMessage) and last.name == "list_context_sources":
                ref = json.loads(str(last.content))["items"][0]["ref"]
                return call("read_context_source", "read", ref=ref)
            return AIMessage(content="done")

    class Handoff:
        async def ainvoke(self, messages, **kwargs):
            assert "base64" not in str(messages) and "OCR transcript" not in str(
                messages
            )
            assert messages[0].content.count('<attachment name="same.png"/>') == 2
            return AIMessage(
                content=(
                    '<attachment name="same.png">图像</attachment>\n'
                    '<attachment name="same.png">OCR</attachment>\n'
                    "有两份附件，待读取"
                )
            )

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Main())
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Handoff()
    )
    monkeypatch.setattr(
        "services.chat_file_service.extract_ocr_text", lambda _: "OCR transcript"
    )
    with TestClient(app) as client:
        mid, _ = _save_capacity_models(client, 10000, 50000)
        db = app.state.database
        text = _read_selected_model(db, mid)
        vision = text.model_copy(
            update={"model_name": "vision", "supports_image_input": False}
        )
        app.state.context_budget_policy.capacity_service.observe_media(
            text, {"image"}, supported=False
        )
        graph = app.state.supervisor_agent
        tid = "evidence"
        run: RunnableConfig = {"configurable": {"thread_id": tid}}
        with db.session_scope() as session:
            service = ChatFileService(
                ChatFileRepository(session),
                ChatThreadFileRepository(session),
                config.chat_file_upload_dir,
            )
            png = b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
            )

            def upload(model):
                # Reproduce pre-upgrade checkpoint blocks and matching database grants.
                monkeypatch.setattr(
                    service,
                    "_resolve_injection_mode",
                    lambda *_: "image" if model is vision else "ocr_text",
                )
                return service.prepare_prompt(
                    thread_id=tid,
                    selection=model,
                    prompt="附件",
                    file_ids=[],
                    uploaded_files=[UploadedChatFile("same.png", "image/png", png)],
                ).human_message

            image = upload(vision)
            ocr = upload(text)
            # Older releases predate the attachment layout metadata.
            from utils.chat_attachment_content import ATTACHMENT_LAYOUT_KEY

            for legacy in (image, ocr):
                del legacy.additional_kwargs[ATTACHMENT_LAYOUT_KEY]
        await graph.ainvoke(
            {"model": vision, "messages": [image]}, run, durability="sync"
        )
        assert "base64" in str(seen[-1])
        await graph.ainvoke({"model": text, "messages": [ocr]}, run, durability="sync")
        assert "OCR transcript" not in str(seen[-1]) and "base64" not in str(seen[-1])
        assert "same.png" in str(seen[-1])
        state = await graph.ainvoke(
            {
                "model": text,
                "messages": [
                    AIMessage(content="大" * 10000),
                    HumanMessage(content="继续"),
                ],
            },
            run,
            durability="sync",
        )
        assert "base64" not in str(seen[-1]) and "OCR transcript" not in str(seen[-1])
        assert str(seen[-1][1].content).count('name="same.png"') == 2
        registry = SourceRegistry(db, tid, state["messages"])
        assert "vision_model_required" in context_tools(registry)[1].invoke(
            {"ref": next(iter(registry.images))}
        )
        assert "OCR transcript" in context_tools(registry)[1].invoke(
            {"ref": registry.files[2][next(iter(registry.files[2]))]}
        )
        restored = await graph.ainvoke(
            {"model": vision, "messages": [HumanMessage(content="查看图像")]},
            run,
            durability="sync",
        )
        assert "base64" in str(seen[-1][-1].content)
        assert seen[-1][-1].content[-1] == image.content[1]
        assert (
            await ApproximateTokenCounter().acount(
                system_prompts=(), messages=[seen[-1][-1]], tools=()
            )
            >= 2048
        )
        assert "base64" not in str(restored["messages"][1:])
        await graph.ainvoke(
            {"model": text, "messages": [HumanMessage(content="继续")]},
            run,
            durability="sync",
        )
        assert "base64" not in str(seen[-1])
        with db.session_scope() as session:
            ChatThreadFileRepository(session).delete_by_thread(tid)
        assert "deleted" in context_tools(registry, vision=True)[1].invoke(
            {"ref": next(iter(registry.images))}
        )
