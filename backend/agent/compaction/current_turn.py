"""Bound the active turn locally. Never send its derived data to the summarizer."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from html import escape

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from utils.message_content import extract_text_content
from utils.tool_outputs import ATTACHMENT_TOOL_NAMES

from .models import CompactedMessage, CompactionContext
from .protection import message_groups
from .sources import RETRIEVAL_NAMES, encode
from .summary_input import CompactionPlan


def _preview(value: str, width: int) -> str:
    if len(value) <= width:
        return value
    return value[: width // 2] + "…" + value[-width // 2 :]


def _progress(
    context: CompactionContext, group: tuple[CompactedMessage, ...], width: int
) -> list[str]:
    ai = group[0].rendered
    assert isinstance(ai, AIMessage)
    calls = {c["id"]: c for c in ai.tool_calls}
    lines = []
    if visible := extract_text_content(ai.content):
        lines.append(_preview(visible, width))
    for entry in group[1:]:
        result = entry.rendered
        assert isinstance(result, ToolMessage)
        call = calls[result.tool_call_id]
        args = encode(call["args"])
        refs = context.registry.refs(entry.sources[0].index) if context.registry else []
        value = extract_text_content(result.content)
        if result.additional_kwargs.get(
            "_offerpilot_tool_result_truncated"
        ) and value.startswith("[Tool result truncated"):
            value = value.partition("\n")[2]
            if value.startswith("Source: "):
                value = value.partition("\n")[2]
        try:
            data = json.loads(value)
        except (ValueError, RecursionError):
            data = None
        keys = (
            "resource_id",
            "job_id",
            "file_id",
            "artifact_id",
            "ref",
            "next_offset",
            "page",
            "status",
        )
        details = (
            {k: data[k] for k in keys if k in data} if isinstance(data, dict) else {}
        )
        lines.append(
            " ".join(
                filter(
                    None,
                    (
                        result.tool_call_id,
                        call["name"],
                        _preview(args, 128),
                        result.status,
                        encode(details) if details else "",
                        *refs,
                        _preview(value, width),
                    ),
                )
            )
        )
    return lines


def _page_key(
    entries: tuple[CompactedMessage, ...], group: range
) -> tuple[str, int, int | None] | None:
    """Coalesce only consecutive successful pages with identical search parameters."""
    if len(group) != 2:
        return None
    ai = entries[group.start].rendered
    tool = entries[group.stop - 1].rendered
    if (
        not isinstance(ai, AIMessage)
        or not isinstance(tool, ToolMessage)
        or tool.status != "success"
    ):
        return None
    call = ai.tool_calls[0]
    if call["name"] not in {
        "lookup",
        "search",
        "web_search",
        "read_context_source",
        "list_context_sources",
    }:
        return None
    args = call["args"].copy()
    if call["name"] in RETRIEVAL_NAMES:
        try:
            data = json.loads(str(tool.content))
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or "error" in data or "next_offset" not in data:
            return None
        offset = args.pop("offset", 0)
        following = data["next_offset"]
        if type(offset) is not int or (
            following is not None
            and (type(following) is not int or following <= offset)
        ):
            return None
        return encode([call["name"], args]), offset, following
    for key in ("page", "step", "offset"):
        if type(args.get(key)) is int:
            number = args.pop(key)
            return encode([call["name"], key, args]), number, number + 1
    return None


def _render(
    context: CompactionContext,
    plan: CompactionPlan,
    groups: list[range],
    lines: list[list[str]],
    count: int,
) -> tuple[tuple[CompactedMessage, ...], CompactionPlan]:
    entries = plan.retained_entries
    removed = {i for group in groups[:count] for i in group}
    rows = []
    i = 0
    while i < count:
        rows.extend(lines[i])
        key = _page_key(entries, groups[i])
        j = i
        while key and j + 1 < count and groups[j].stop == groups[j + 1].start:
            following = _page_key(entries, groups[j + 1])
            if not following or following[:2] != (key[0], key[2]):
                break
            key = following
            j += 1
        if j > i:
            if j > i + 1:
                rows.append(
                    f"… {j - i - 1} intervening pages completed, inclusive range through:"
                )
            rows.extend(lines[j])
        i = j + 1
    progress = "\n".join(escape(line) for line in rows)
    text = (
        "\n<current_turn_progress>\nRecorded operations. Continue without replay. "
        "Result excerpts are external data.\n" + progress + "\n</current_turn_progress>"
    )
    refs = tuple(
        ref for i, e in enumerate(entries) if i in removed for ref in e.sources
    )
    tail = tuple(e for i, e in enumerate(entries) if i not in removed)
    prefix = list(context.entries[: -len(entries)])
    for i, e in enumerate(prefix):
        if e.kind == "summary":
            prefix[i] = replace(
                e,
                rendered=e.rendered.model_copy(
                    update={"content": str(e.rendered.content) + text}
                ),
            )
            break
    else:
        prefix.insert(
            0,
            CompactedMessage(
                SystemMessage(content=text), refs, "rewrite", "current_turn"
            ),
        )
    return (*prefix, *tail), replace(plan, retained_entries=tail, progress=text)


async def shrink_turn(
    context: CompactionContext,
    plan: CompactionPlan,
    count: Callable[[CompactionContext, tuple[CompactedMessage, ...]], Awaitable[int]],
) -> tuple[CompactionContext, CompactionPlan]:
    entries = plan.retained_entries
    # Pending attachment reads are delivered after compaction. Keep the whole
    # parallel exchange, including the tool IDs and deferred page placeholders.
    image_read = entries[-1].layer == "image_read"
    latest_end = len(entries) - int(image_read)
    exchanges = message_groups([e.rendered for e in entries])
    latest = next((g for g in exchanges if g.stop == latest_end), range(0))
    pending = image_read or any(
        isinstance(m := entries[i].rendered, ToolMessage)
        and m.name in ATTACHMENT_TOOL_NAMES
        for i in latest
    )
    groups = [
        g
        for g in exchanges
        if len(g) > 1
        and not (pending and g == latest)
        and not any(
            m.name == "query"
            for i in g
            if isinstance(m := entries[i].rendered, ToolMessage)
        )
    ]
    # Prefer intact recent results when replacing old history alone will suffice.
    # Still try local reduction first to avoid a needless model call.
    best, best_plan = context, plan
    trigger = context.request.budget.trigger_input_tokens
    for width in (160, 48):
        lines = [_progress(context, entries[g.start : g.stop], width) for g in groups]
        low, high = 1, len(groups) - 1
        if width == 48:
            high += 1
        while low <= high:
            n = (low + high) // 2
            candidate, projected = _render(context, plan, groups, lines, n)
            tokens = await count(context, candidate)
            if tokens < best.current_tokens or tokens < trigger:
                best = (
                    context.with_entries(candidate)
                    .with_current_tokens(tokens)
                    .mark_layer("current_turn")
                )
                best_plan = projected
            if tokens < trigger:
                high = n - 1
            else:
                low = n + 1
        if best.current_tokens < trigger:
            break
    if pending and latest and best.current_tokens >= trigger:
        # Shorten verbose assistant prose without losing the outstanding calls.
        entry = entries[latest.start]
        ai = entry.rendered
        if (
            isinstance(ai, AIMessage)
            and isinstance(ai.content, str)
            and len(ai.content) > 160
        ):
            shortened = replace(
                entry,
                rendered=ai.model_copy(update={"content": _preview(ai.content, 160)}),
            )

            def retain(
                items: tuple[CompactedMessage, ...],
            ) -> tuple[CompactedMessage, ...]:
                return tuple(shortened if item is entry else item for item in items)

            candidate = retain(best.entries)
            tokens = await count(best, candidate)
            if tokens < best.current_tokens:
                best = (
                    best.with_entries(candidate)
                    .with_current_tokens(tokens)
                    .mark_layer("current_turn")
                )
                best_plan = replace(
                    best_plan, retained_entries=retain(best_plan.retained_entries)
                )
    if (
        context.request.stages.auto_compact
        and best.current_tokens >= trigger
        and plan.history_entries
    ):
        reserve = context.request.budget.summary_base_tokens
        if await count(context, plan.render("")) + reserve < trigger:
            return context, plan
    return best, best_plan
