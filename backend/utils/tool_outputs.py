import json
import re
from typing import Any

from langchain_core.messages import BaseMessage

from utils.i18n import DEFAULT_LOCALE, Locale, translate

SEARCH_RESULT_TOOL_NAMES = {
    "web_search",
    "web_search_exa",
    "find_similar",
    "find_similar_exa",
    "web_fetch",
    "web_fetch_exa",
}
SEARCH_RESULTS_EMPTY_MESSAGE = translate("searchEmpty")
QUERY_TOOL_NAME = "query"
ANALYSIS_TOOL_NAMES = {"analyze_resume", "analyze_job_description"}
PASTE_TOOL_NAME = "read_pasted_text"
ATTACHMENT_TOOL_NAMES = {"read_media_attachment", PASTE_TOOL_NAME}
_ATTACHMENT_ERRORS = {
    "original_missing": "attachmentMissing",
    "unknown_or_out_of_scope": "attachmentUnavailable",
    "invalid_arguments": "attachmentArguments",
    "invalid_range": "attachmentRange",
    "unsupported_model_or_protocol": "attachmentUnsupported",
    "read_limit": "attachmentLimit",
    "invalid_media": "mediaReadFailed",
    "repository_unavailable": "attachmentReadFailed",
    "text_read_failed": "attachmentReadFailed",
    "paste_page_not_delivered": "pastePageNotDelivered",
    "context_budget_exhausted": "attachmentContextBudget",
}

_SEARCH_RESULT_FRONTEND_FIELDS = ("url", "title", "favicon")
_SEARCH_RESULT_TEXT_FIELD_MAP = {
    "URL": "url",
    "Title": "title",
    "Favicon": "favicon",
}
_REPR_FIELD_PATTERN = re.compile(
    r"(?P<key>url|title|favicon)=['\"](?P<value>[^'\"]+)['\"]",
    re.IGNORECASE,
)


def attachment_error_key(tool_name: str, output: Any) -> str | None:
    if tool_name not in ATTACHMENT_TOOL_NAMES:
        return None
    content = output.content if isinstance(output, BaseMessage) else output
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (ValueError, RecursionError):
            return None
    if isinstance(content, dict) and isinstance(code := content.get("error"), str):
        return _ATTACHMENT_ERRORS.get(code, "attachmentReadFailed")
    return None


def summarize_tool_output(
    tool_name: str, output: Any, *, locale: Locale = DEFAULT_LOCALE
) -> Any:
    artifact = getattr(output, "artifact", None)
    if isinstance(artifact, dict) and artifact.get("error") == "user_denied":
        return artifact
    if key := attachment_error_key(tool_name, output):
        return translate(key, locale)
    if tool_name == "shell":
        artifact = getattr(output, "artifact", None)
        return (
            artifact
            if isinstance(artifact, dict)
            else getattr(output, "content", output)
        )
    if tool_name == QUERY_TOOL_NAME:
        return summarize_query_tool_output(output)

    if tool_name in ANALYSIS_TOOL_NAMES:
        return summarize_analysis_tool_output(output)

    if tool_name not in SEARCH_RESULT_TOOL_NAMES:
        return output

    summaries = summarize_search_tool_output(output)
    return summaries if summaries else {"message": translate("searchEmpty", locale)}


def summarize_analysis_tool_output(output: Any) -> dict[str, Any]:
    if isinstance(output, BaseMessage):
        artifact = getattr(output, "artifact", None)
        if isinstance(artifact, dict):
            return artifact
        output = output.content

    if isinstance(output, str):
        try:
            output = json.loads(output)
        except json.JSONDecodeError:
            return {"status": "unknown", "detail": output}

    if isinstance(output, dict):
        return output
    return {"status": "unknown", "detail": str(output)}


def is_tool_output_error(output: Any) -> bool:
    if getattr(output, "status", None) == "error":
        return True

    artifact = getattr(output, "artifact", None)
    if isinstance(artifact, dict) and artifact.get("status") == "failed":
        return True

    content = getattr(output, "content", None)
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("status") in {"error", "failed"}:
            return True

    if isinstance(output, dict):
        return output.get("status") in {"error", "failed"}

    return False


def summarize_query_tool_output(output: Any) -> dict[str, Any]:
    if isinstance(output, BaseMessage):
        artifact = getattr(output, "artifact", None)
        content = output.content
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except json.JSONDecodeError:
                content = {"choice": "", "note": content}
        if isinstance(content, dict) and isinstance(artifact, dict):
            output = {**artifact, **content}
        elif isinstance(artifact, dict):
            output = artifact
        else:
            output = content

    if isinstance(output, str):
        try:
            output = json.loads(output)
        except json.JSONDecodeError:
            return {"question": "", "choice": "", "note": output}

    if not isinstance(output, dict):
        return {"question": "", "choice": "", "note": None}

    if "selected_options" in output:
        return {
            "question": output.get("question", ""),
            "selection_mode": output.get("selection_mode"),
            "options": output.get("options", []),
            "selected_options": output["selected_options"],
            "free_text": output.get("free_text"),
            "note": output.get("note"),
        }

    question = output.get("question")
    choice = output.get("choice")
    note = output.get("note")
    first_choice = output.get("firstChoice")
    first_choice_description = output.get("firstChoiceDescription")
    second_choice = output.get("secondChoice")
    second_choice_description = output.get("secondChoiceDescription")
    third_choice = output.get("thirdChoice")
    third_choice_description = output.get("thirdChoiceDescription")
    return {
        "question": question if isinstance(question, str) else "",
        "choice": choice if isinstance(choice, str) else "",
        "note": note if isinstance(note, str) else None,
        "firstChoice": first_choice if isinstance(first_choice, str) else "",
        "firstChoiceDescription": (
            first_choice_description
            if isinstance(first_choice_description, str)
            else ""
        ),
        "secondChoice": second_choice if isinstance(second_choice, str) else "",
        "secondChoiceDescription": (
            second_choice_description
            if isinstance(second_choice_description, str)
            else ""
        ),
        "thirdChoice": third_choice if isinstance(third_choice, str) else "",
        "thirdChoiceDescription": (
            third_choice_description
            if isinstance(third_choice_description, str)
            else ""
        ),
    }


def summarize_search_tool_output(output: Any) -> list[dict[str, Any]]:
    results = _extract_search_results(output)
    if results is None:
        return []

    summaries: list[dict[str, Any]] = []
    for result in results:
        summary = {
            field: _get_field_value(result, field)
            for field in _SEARCH_RESULT_FRONTEND_FIELDS
        }
        clean_summary = {
            field: value for field, value in summary.items() if value is not None
        }
        if isinstance(result, dict) and result.get("error") in (
            "fetch_failed",
            "no_content",
        ):
            clean_summary["error"] = result["error"]
            for key in ("http_status", "tag"):
                if key in result:
                    clean_summary[key] = result[key]
        if "url" in clean_summary:
            summaries.append(clean_summary)
    return summaries


def _get_field_value(value: Any, field: str) -> Any:
    if isinstance(value, dict):
        return value.get(field)
    return getattr(value, field, None)


def _extract_text_blocks(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        text = value.get("text")
        if isinstance(text, str):
            return text
        content = value.get("content")
        if content is not None:
            return _extract_text_blocks(content)
        return ""
    if isinstance(value, list | tuple):
        return "\n\n".join(
            text for item in value if (text := _extract_text_blocks(item))
        )
    return ""


def _has_url_field(value: Any) -> bool:
    return _get_field_value(value, "url") is not None


def _extract_search_results(output: Any) -> list[Any] | None:
    if isinstance(output, BaseMessage):
        output = output.content

    if isinstance(output, str):
        try:
            output = json.loads(output)
        except json.JSONDecodeError:
            parsed_results = _parse_search_result_text(output)
            return parsed_results if parsed_results else None

    if isinstance(output, dict):
        results = _get_results_collection(output)
        if isinstance(results, list | tuple):
            return [*results, *_fetch_failures(output)]
        if _has_url_field(output):
            return [output]
        parsed_results = _parse_search_result_text(_extract_text_blocks(output))
        return parsed_results if parsed_results else None
    elif isinstance(output, list | tuple):
        if any(_has_url_field(item) for item in output):
            results = output
        else:
            parsed_results = _parse_search_result_text(_extract_text_blocks(output))
            return parsed_results if parsed_results else None
    else:
        results = getattr(output, "results", None)

    return list(results) if isinstance(results, list | tuple) else None


def _fetch_failures(output: dict[str, Any]) -> list[dict[str, Any]]:
    failures = output.get("failures")
    if not isinstance(failures, list):
        return []
    return [
        item
        for item in failures
        if isinstance(item, dict)
        and item.get("error") in ("fetch_failed", "no_content")
    ]


def _get_results_collection(output: dict[str, Any]) -> Any:
    results = output.get("results")
    if isinstance(results, list | tuple):
        return results
    return None


def _parse_search_result_text(output: str) -> list[dict[str, str]]:
    colon_results = _parse_colon_search_result_text(output)
    if colon_results:
        return colon_results
    return _parse_repr_search_result_text(output)


def _parse_colon_search_result_text(output: str) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for block in output.split("\n\n"):
        result: dict[str, str] = {}
        for line in block.splitlines():
            key, separator, value = line.partition(":")
            if not separator:
                continue

            field = _SEARCH_RESULT_TEXT_FIELD_MAP.get(key.strip())
            if field is None:
                continue

            cleaned_value = value.strip()
            if cleaned_value and cleaned_value != "None":
                result[field] = cleaned_value

        if "url" in result:
            results.append(result)

    return results


def _parse_repr_search_result_text(output: str) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for block in re.split(r"(?=SearchResult\(|Result\()", output):
        result = {
            match.group("key").lower(): match.group("value")
            for match in _REPR_FIELD_PATTERN.finditer(block)
            if match.group("value") != "None"
        }
        if "url" in result:
            results.append(
                {
                    key: value
                    for key, value in result.items()
                    if key in _SEARCH_RESULT_FRONTEND_FIELDS
                }
            )
    return results


__all__ = [
    "ATTACHMENT_TOOL_NAMES",
    "PASTE_TOOL_NAME",
    "attachment_error_key",
    "QUERY_TOOL_NAME",
    "ANALYSIS_TOOL_NAMES",
    "SEARCH_RESULT_TOOL_NAMES",
    "SEARCH_RESULTS_EMPTY_MESSAGE",
    "is_tool_output_error",
    "summarize_analysis_tool_output",
    "summarize_query_tool_output",
    "summarize_search_tool_output",
    "summarize_tool_output",
]
