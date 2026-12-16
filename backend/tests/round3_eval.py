"""Paid v4 replay variant. Keep quoted background in completed history."""

import os
from xml.etree import ElementTree

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from tests import round2_cases as cases
from tests import round2_eval as replay


@pytest.mark.parametrize("run", os.getenv("ROUND3", "").split(","))
async def test_split_history(
    run,
    temporary_chat_file_upload_dir,
    temporary_database_manager,
    temporary_async_database_manager,
    monkeypatch,
):
    if not run:
        pytest.skip("Paid evaluation disabled")
    assert run.split("-")[3] in cases.TASKS
    assert run.split("-")[2] in ("raw", "pressure")
    original = cases.extra_stage
    send = replay.Meter.send
    inputs: list[str] = []
    previous = ""

    def split(case: str, i: int) -> list:
        history = original(case, i)
        background, boundary, prompt = history.pop().content.partition("』\n")
        assert boundary and prompt
        inputs.append(prompt)
        return [
            *history,
            AIMessage(content=background + "』"),
            HumanMessage(content=prompt),
        ]

    async def audited_send(self, body, name, kind, limit, started, estimate):
        nonlocal previous
        messages = body["messages"]
        contents = [m.get("content") or "" for m in messages]
        if kind == "summary":
            assert all(inputs[-1] not in text for text in contents)
            if previous:
                assert contents.count(previous) == 1
        else:
            assert (
                sum(
                    m["role"] == "user" and m.get("content") == inputs[-1]
                    for m in messages
                )
                == 1
            )
            summaries = [
                text
                for text in contents
                if text.startswith("[Historical context summary]")
            ]
            if summaries:
                assert len(summaries) == 1
                previous = (
                    summaries[0][summaries[0].index("<summary>") :].split(
                        "</summary>", 1
                    )[0]
                    + "</summary>"
                )
                nodes = ElementTree.fromstring(previous).findall(
                    "user_history/user_input"
                )
                # The files case also contains two earlier upload messages.
                offset = 2 if run.split("-")[3] == "files" else 0
                assert len(nodes) == offset + len(inputs) - 1
                assert [n.text for n in nodes[offset:]] == inputs[:-1]
        return await send(self, body, name, kind, limit, started, estimate)

    monkeypatch.setattr(cases, "extra_stage", split)
    monkeypatch.setattr(replay.Meter, "send", audited_send)
    await replay.test_trace(
        run,
        temporary_chat_file_upload_dir,
        temporary_database_manager,
        temporary_async_database_manager,
        monkeypatch,
    )
