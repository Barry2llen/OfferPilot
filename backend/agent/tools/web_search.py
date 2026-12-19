import asyncio
import json
import re
from collections.abc import Callable
from contextvars import Context
from typing import Any, cast

import httpx
from langchain_core.tools import BaseTool, ToolException, tool
from pydantic import Field

from schemas.config import Config, load_config
from utils.logger import logger
from utils.message_content import extract_text_content

type _WebSearchToolsCacheKey = tuple[str | None, str, int, str | None]

_web_search_tools_cache: dict[_WebSearchToolsCacheKey, tuple[BaseTool, ...]] = {}
_web_search_tools_locks: dict[_WebSearchToolsCacheKey, asyncio.Lock] = {}
_MCP_FETCH_ERROR = "Error fetching URL(s): "


def _web_search_tools_cache_key(config: Config) -> _WebSearchToolsCacheKey:
    return (
        config.exa_api_key,
        config.web_search.type,
        config.web_search.max_characters,
        config.web_search.guiding_query,
    )


def _clear_web_search_tools_cache() -> None:
    _web_search_tools_cache.clear()
    _web_search_tools_locks.clear()


async def get_web_search_tools(config: Config | None = None) -> list[BaseTool]:
    target_config = config or load_config()
    cache_key = _web_search_tools_cache_key(target_config)
    cached_tools = _web_search_tools_cache.get(cache_key)
    if cached_tools is not None:
        return list(cached_tools)

    lock = _web_search_tools_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        cached_tools = _web_search_tools_cache.get(cache_key)
        if cached_tools is not None:
            return list(cached_tools)

        tools = await _load_web_search_tools(target_config)
        _web_search_tools_cache[cache_key] = tuple(tools)
        return list(tools)


def _url_matcher(urls: list[str]) -> Callable[[str], str | None]:
    """Find the original request URL without guessing between ambiguous aliases."""

    def without_scheme(url: str) -> str:
        return url.removeprefix("https://").removeprefix("http://")

    requested = set(urls)
    aliases: dict[str, str | None] = {}
    relaxed: dict[str, str | None] = {}
    for url in requested:
        path = without_scheme(url)
        for mapping, alias in ((aliases, path), (relaxed, path.rstrip("/"))):
            if mapping.setdefault(alias, url) != url:
                mapping[alias] = None

    def match(value: str) -> str | None:
        if value in requested:
            return value
        # Exa IDs can omit the scheme while still distinguishing /job and /job/.
        path = without_scheme(value)
        return aliases.get(path) or relaxed.get(path.rstrip("/"))

    return match


def _mcp_failure_statuses(details: list[str]) -> list[dict[str, Any]]:
    """Keep Exa's per-page tags, never arbitrary server diagnostics."""
    statuses = []
    for detail in details:
        url, separator, tag = detail.rpartition(": ")
        if url and separator and re.fullmatch(r"[A-Z][A-Z0-9_]*", tag):
            statuses.append({"id": url, "status": "error", "error": {"tag": tag}})
    return statuses


def _mcp_fetch_output(urls: list[str], output: Any) -> Any:
    """Exa appends a final error paragraph to the successful Markdown pages."""
    blocks = output if isinstance(output, list) else [output]
    text = "\n\n".join(extract_text_content([block]) for block in blocks)
    if "Error fetching " not in text:
        return output

    lines = text.rstrip().splitlines()
    details = []
    while lines and lines[-1].startswith("Error fetching "):
        details.append(lines.pop().removeprefix("Error fetching "))
        while lines and not lines[-1].strip():
            lines.pop()
    statuses = _mcp_failure_statuses(details)
    match_url = _url_matcher(urls)
    if not any(match_url(status["id"]) for status in statuses):
        return output

    # Page text can itself contain URLs. Split only on requested page headers.
    body = "\n".join(lines)
    headers = [
        match
        for match in re.finditer(
            r"(?:^|\n\n)(?:# ([^\n]*)\n)?URL: ([^\n]+)(?:\n|$)", body
        )
        if match_url(match[2])
    ]
    results = []
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(body)
        results.append(
            {
                "url": match_url(header[2]),
                "title": header[1],
                "text": body[header.end() : end].strip(),
            }
        )
    return _fetch_output(urls, results, statuses, None)


def _mcp_tools() -> list[BaseTool]:
    """Bind stable local schemas without contacting Exa during app startup."""
    discovery: asyncio.Task[dict[str, BaseTool]] | None = None

    async def discover() -> dict[str, BaseTool]:
        from ..mcps.web_search import get_web_search_mcp_tools

        async with asyncio.timeout(10):
            return {t.name: t for t in await get_web_search_mcp_tools()}

    async def invoke(name: str, args: dict[str, Any]) -> Any:
        nonlocal discovery
        if (
            discovery is None
            or discovery.cancelled()
            or (discovery.done() and discovery.exception() is not None)
        ):
            # The shared discovery task must not retain the first chat's runtime.
            discovery = asyncio.create_task(discover(), context=Context())
        current = discovery
        try:
            tools = await asyncio.shield(current)
            async with asyncio.timeout(45):
                return await tools[name].ainvoke(args)
        except Exception as error:
            if (
                name == "web_fetch_exa"
                and isinstance(error, ToolException)
                and str(error).startswith(_MCP_FETCH_ERROR)
            ):
                # A completed crawl with no successful pages is a tool error,
                # but the server and its discovered tools are still available.
                details = str(error).removeprefix(_MCP_FETCH_ERROR).split("; ")
                return _fetch_output(
                    args["urls"], [], _mcp_failure_statuses(details), None
                )
            if discovery is current:
                discovery = None
            logger.warning("Exa MCP {} failed: {}", name, type(error).__name__)
            raise ToolException(
                "Exa MCP is unavailable. Report the failure and retry on the next request."
            ) from error

    @tool
    async def web_search(
        query: str, num_results: int = 10, objective: str | None = None
    ) -> Any:
        """Search the web for sources. Use web_fetch to read known URLs."""
        args: dict[str, Any] = {"query": query, "numResults": num_results}
        if objective:
            args["objective"] = objective
        return await invoke("web_search_exa", args)

    @tool
    async def web_fetch(
        urls: list[str], offset: int = 0, max_characters: int | None = None
    ) -> Any:
        """Read known URLs. Use offset to continue a partially returned page."""
        args: dict[str, Any] = {"urls": urls, "offset": offset}
        if max_characters is not None:
            args["maxCharacters"] = max_characters
        return _mcp_fetch_output(urls, await invoke("web_fetch_exa", args))

    web_search.handle_tool_error = web_fetch.handle_tool_error = True
    return [web_search, web_fetch]


def _fetch_output(
    urls: list[str],
    results: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    pattern: re.Pattern[str] | None,
) -> str:
    """Match by request ID or URL, never by position in a sparse success list."""

    key = _url_matcher(urls)
    by_url = {
        key(value): item
        for item in results
        for value in (item.get("url"), item.get("id"))
        if isinstance(value, str)
    }
    by_id = {key(s["id"]): s for s in statuses if isinstance(s.get("id"), str)}
    pages = []
    failures = []
    for index, url in enumerate(urls):
        status = by_id.get(url, {})
        item = by_url.get(url)
        if status.get("status") not in (None, "success") or status.get("error"):
            failure: dict[str, Any] = {"url": url, "error": "fetch_failed"}
            detail = status.get("error")
            if isinstance(detail, dict):
                code = detail.get("httpStatusCode")
                if isinstance(code, int) and 100 <= code <= 599:
                    failure["http_status"] = code
                if isinstance(tag := detail.get("tag"), str):
                    failure["tag"] = tag
            failures.append(failure)
        elif not item or not (item.get("text") or "").strip():
            failures.append({"url": url, "error": "no_content"})
        else:
            page = {
                k: v
                for k, v in item.items()
                if v is not None and k not in ("id", "image")
            }
            page["index"] = index
            page["url"] = item.get("url") or url
            if pattern and (extras := page.get("extras")):
                links = [
                    link for link in extras.get("links", []) if pattern.search(link)
                ]
                page["extras"] = {**extras, "links": links}
            pages.append(page)

    payload = json.dumps(
        {
            "fetch": urls,
            "results": pages,
            "failures": failures,
            "status": "failed" if not pages else "partial" if failures else "success",
        },
        ensure_ascii=False,
    )
    if not pages:
        raise ToolException(payload)
    return payload


async def _load_web_search_tools(target_config: Config) -> list[BaseTool]:
    if not target_config.exa_api_key:
        return _mcp_tools()

    from exa_py import AsyncExa
    from exa_py.api import ContentsOptions, Result, SearchResponse, to_snake_case

    exa = AsyncExa(target_config.exa_api_key)

    def _convert_search_result(result: Result) -> dict:
        """
        Convert a single search result into a dict.
        """

        # Remove None values and any keys that are non-primitive types with empty values to reduce noise
        # Additionally, remove 'id' and 'image' fields which are duplicative with field 'url' or useless for non-multimodal tools (just for now, can be made optional in the future)
        return {
            k: v
            for k, v in result.__dict__.items()
            if v is not None
            and k not in ("id", "image")
            and (isinstance(v, int | float | bool) or v)
        }

    def _optimize_search_response(
        target: str,
        resp: SearchResponse[Result],
        *,
        target_name: str = "query",
    ) -> str:
        """
        Convert the search response into a LLM-optimized json format.
        """

        results = [
            {"rank": rank, **_convert_search_result(item)}
            for rank, item in enumerate(resp.results, start=1)
        ]
        res = {
            target_name: target,
            "results": results,
        }

        return json.dumps(res, indent=2, ensure_ascii=False)

    @tool
    async def web_search(
        query: str = Field(
            description=(
                "Precise natural-language search query. Include topic, entity, "
                "time window, location, or source preference when relevant."
            )
        ),
        num_results: int = Field(
            default=10,
            gt=1,
            lt=100,
            description=(
                "Number of search results. Use 5-10 normally; increase only for "
                "broader coverage."
            ),
        ),
        max_age_hours: int | None = Field(
            default=None,
            description=(
                "Max cache age in hours before fresh crawl. Use 0 for always "
                "fresh, -1 for cache only, or None for Exa default."
            ),
        ),
        include_domains: list[str] | None = Field(
            default=None,
            description=(
                "Optional domains to search within, such as ['sec.gov', 'openai.com']."
            ),
        ),
        exclude_domains: list[str] | None = Field(
            default=None,
            description=("Optional domains to exclude from results."),
        ),
    ) -> str:
        """
        Search the live web with Exa for current or source-verifiable
        information. Use for discovery when the exact URL is unknown; use
        web_fetch when you already have URLs to read.
        """

        contents = cast(
            ContentsOptions,
            {
                "highlights": {
                    "max_characters": target_config.web_search.max_characters,
                    "guiding_query": target_config.web_search.guiding_query,
                }
            },
        )
        if max_age_hours is not None:
            contents["max_age_hours"] = max_age_hours

        response = await exa.search(
            query,
            num_results=num_results,
            type=target_config.web_search.type,
            stream=False,
            user_location="CN",
            include_domains=include_domains,
            exclude_domains=exclude_domains,
            contents=contents,
        )
        return _optimize_search_response(query, response)

    @tool
    async def web_fetch(
        urls: list[str] = Field(
            min_length=1,
            description=(
                "Exact URLs to read, including webpages or PDF URLs from search "
                "results or user input."
            ),
        ),
        livecrawl: bool = Field(
            default=False,
            description=(
                "Set true to force fresh page content. Useful for rapidly "
                "changing pages, newly found URLs, or stale search snippets."
            ),
        ),
        links: int = Field(
            default=0,
            description=(
                "Number of outgoing page links to include. Use this to discover "
                "attachment/download links; 0 reads content only, -1 includes all."
            ),
        ),
        link_regex: str | None = Field(
            default=None,
            description=(
                "Optional regex to keep matching outgoing URLs, such as "
                "'\\.pdf$' or '/download/'."
            ),
        ),
    ) -> str:
        """
        Fetch known URLs with Exa and return extracted content, metadata, and
        optional outgoing links. Use after search, when the user provides URLs,
        or to inspect PDF URLs.
        """

        options: dict[str, Any] = {
            "urls": urls,
            "text": {"verbosity": "compact"},
            "extras": {"links": links if links >= 0 else 1000},
        }
        if livecrawl:
            options["maxAgeHours"] = 0
        pattern = re.compile(link_regex) if link_regex else None
        # exa-py 2.12 get_contents discards statuses[].error (tag and HTTP code).
        try:
            response = await exa.async_request("/contents", options)
        except (httpx.HTTPError, ValueError) as error:
            logger.warning("Exa contents request failed: {}", type(error).__name__)
            response = {"statuses": [{"id": url, "status": "error"} for url in urls]}
        if not isinstance(response, dict):
            raise ToolException("Unexpected Exa contents response.")
        results = [to_snake_case(item) for item in response.get("results") or []]
        return _fetch_output(urls, results, response.get("statuses") or [], pattern)

    web_fetch.handle_tool_error = True

    @tool
    async def find_similar(
        url: str = Field(
            description=("Known reference URL used to discover similar pages.")
        ),
        num_results: int | None = Field(
            gt=2,
            default=None,
            description=(
                "Number of similar pages. Leave unset for Exa's default; use "
                "5-10 when a specific amount is needed."
            ),
        ),
        include_domains: list[str] | None = Field(
            default=None,
            description=(
                "Optional list of domains to restrict similar-page discovery to."
            ),
        ),
        exclude_domains: list[str] | None = Field(
            default=None,
            description=(
                "Optional list of domains to exclude from similar-page results."
            ),
        ),
        exclude_source_domain: bool = Field(
            default=False,
            description=(
                "Exclude the reference URL's domain when independent sources or "
                "competitors are needed."
            ),
        ),
    ) -> str:
        """
        Find pages similar to a known URL with Exa. Use for related coverage,
        alternatives, competitors, or corroborating sources.
        """

        response = await exa.find_similar(
            url,
            num_results=num_results,
            include_domains=include_domains,
            exclude_domains=exclude_domains,
            exclude_source_domain=exclude_source_domain,
        )
        return _optimize_search_response(url, response, target_name="url")

    return [web_search, web_fetch, find_similar]


get_web_search_tools.cache_clear = _clear_web_search_tools_cache

__all__ = [
    "get_web_search_tools",
]
