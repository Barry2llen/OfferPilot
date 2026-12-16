"""Project handoff controls without moving the final instruction ahead of history."""

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)


def _google_history(body: list[BaseMessage]) -> list[BaseMessage]:
    """GenAI matches results globally by ID and drops text on function-call messages."""
    projected: list[BaseMessage] = []
    signatures_key = "__gemini_function_call_thought_signatures__"
    for i, m in enumerate(body):
        if isinstance(m, ToolMessage):
            continue
        if not isinstance(m, AIMessage) or not m.tool_calls:
            projected.append(m)
            continue
        results = {
            r.tool_call_id: r
            for r in body[i + 1 : i + 1 + len(m.tool_calls)]
            if isinstance(r, ToolMessage)
        }
        signatures = m.additional_kwargs.get(signatures_key, {})
        calls = []
        remapped = {}
        responses = []
        for j, call in enumerate(m.tool_calls):
            key = call["id"]
            assert key is not None
            local = f"history_{i}_{j}"
            calls.append({**call, "id": local})
            if key in signatures:
                remapped[local] = signatures[key]
            result = results[key]
            content = result.content
            if not j and m.content:
                content = (
                    f"[Assistant text before call] {m.content}\n[Result] {content}"
                )
            responses.append(
                result.model_copy(update={"tool_call_id": local, "content": content})
            )
        projected.append(
            m.model_copy(
                update={
                    "content": "",
                    "tool_calls": calls,
                    "additional_kwargs": {signatures_key: remapped} if remapped else {},
                }
            )
        )
        projected.extend(responses)
    return projected


def project_summary(
    provider: str, prompt: SystemMessage, history: tuple[BaseMessage, ...]
) -> list[BaseMessage]:
    if provider == "openai":
        return [prompt, *history]
    controls = [str(prompt.content)]
    body = list(history[:-2])
    while body and isinstance(body[0], SystemMessage):
        controls.append(str(body.pop(0).content))
    if body and isinstance(body[0], AIMessage):
        # A previous handoff can leave an assistant-first suffix. Use the real
        # opening control as the protocol's initial user-side block.
        body.insert(0, HumanMessage(content="\n".join(controls[1:])))
        controls = controls[:1]
    if provider == "google":
        body = _google_history(body)
    tail = "\n".join(str(m.content) for m in history[-2:])
    if body and isinstance(body[-1], HumanMessage):
        body[-1] = HumanMessage(content=f"{body[-1].content}\n{tail}")
    else:
        body.append(HumanMessage(content=tail))
    return [SystemMessage(content="\n".join(controls)), *body]
