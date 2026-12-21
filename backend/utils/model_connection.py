from collections.abc import Mapping
from os import getenv
from urllib.parse import urlsplit

from anthropic._constants import ANTHROPIC_API_VERSION
from dotenv import load_dotenv
from google.genai._base_url import get_base_url
from google.genai.types import HttpOptions
from langchain_core.utils._gateway import _resolve_gateway_config
from langchain_openai.chat_models.base import _model_prefers_responses_api
from pydantic import SecretStr

from schemas.model_provider import (
    OPENAI_COMPATIBLE_PROVIDERS,
    ModelConnection,
    ModelProvider,
)
from schemas.model_selection import ModelSelection

OPENAI_PROVIDERS = {"openai", *OPENAI_COMPATIBLE_PROVIDERS}
_OPENAI_BASE = "https://api.openai.com/v1"
_GEMINI_BASE = "https://generativelanguage.googleapis.com"


def _first_string(*values: object) -> str | None:
    return next((value for value in values if isinstance(value, str) and value), None)


def _is_official(url: str | None, host: str, path: str = "") -> bool:
    try:
        parts = urlsplit(url or "")
        return (
            parts.scheme == "https"
            and parts.netloc.lower() in {host, f"{host}:443"}
            and parts.path.rstrip("/") == path
            and not (parts.query or parts.fragment)
        )
    except ValueError:
        return False


def responses_protocol_options(params: Mapping[str, object]) -> dict[str, object]:
    """Return the advanced options that select Responses in automatic mode."""
    options = {
        key: params[key]
        for key in ("context_management", "include", "reasoning", "truncation")
        if params.get(key) is not None
    }
    # The SDK routes on the presence of these model_kwargs keys, even if null.
    options.update(
        (key, params[key]) for key in ("previous_response_id", "text") if key in params
    )
    return options


def request_protocol(selection: ModelSelection, connection: ModelConnection) -> str:
    """Mirror ChatOpenAI routing for our supported, normalized model options."""
    provider = selection.provider.provider.lower()
    if provider not in OPENAI_PROVIDERS:
        return provider
    if selection.api_mode != "auto":
        return selection.api_mode
    if (
        connection.output_version == "responses/v1"
        or _model_prefers_responses_api(selection.model_name)
        or responses_protocol_options(selection.extra_params)
    ):
        return "responses"
    return "chat_completions"


def resolve_model_connection(selection: ModelSelection) -> ModelConnection:
    return resolve_provider_connection(
        selection.provider, extra_params=selection.extra_params
    )


def resolve_provider_connection(
    config: ModelProvider, *, extra_params: Mapping[str, object] | None = None
) -> ModelConnection:
    # Match the generation adapters' environment precedence before taking a snapshot.
    load_dotenv(override=True)
    provider = config.provider.lower()
    base = config.base_url
    key = config.api_key
    extra = extra_params or {}

    if provider in OPENAI_PROVIDERS:
        configured_base = _first_string(
            extra.get("openai_api_base"),
            base,
            getenv("OPENAI_API_BASE"),
            getenv("OPENAI_BASE_URL"),
        )
        official = provider == "openai" and _is_official(
            configured_base or _OPENAI_BASE, "api.openai.com", "/v1"
        )
        return ModelConnection(
            configured_base or _OPENAI_BASE,
            key or (getenv("OPENAI_API_KEY") if official else None),
            official_api="openai" if official else None,
            project=getenv("OPENAI_PROJECT_ID"),
            organization=_first_string(
                extra.get("openai_organization"),
                extra.get("organization"),
                getenv("OPENAI_ORG_ID"),
                getenv("OPENAI_ORGANIZATION"),
            ),
            output_version=getenv("LC_OUTPUT_VERSION"),
            default_stream_usage=configured_base is None
            and not (extra.get("openai_proxy") or getenv("OPENAI_PROXY")),
        )
    if provider == "anthropic":
        route = _resolve_gateway_config(
            base_url=_first_string(extra.get("anthropic_api_url"), base),
            api_key=key,
            provider_path="anthropic",
            base_url_env=("ANTHROPIC_API_URL", "ANTHROPIC_BASE_URL"),
            api_key_env="ANTHROPIC_API_KEY",
            default_base_url="https://api.anthropic.com",
        )
        route_key = route.api_key
        return ModelConnection(
            route.base_url,
            route_key.get_secret_value()
            if isinstance(route_key, SecretStr)
            else _first_string(route_key),
            official_api="anthropic"
            if _is_official(route.base_url, "api.anthropic.com")
            else None,
            api_version=ANTHROPIC_API_VERSION,
        )
    if provider == "google":
        vertexai = (getenv("GOOGLE_GENAI_USE_VERTEXAI") or "").lower() in {
            "1",
            "true",
            "yes",
        }
        root = get_base_url(vertexai, HttpOptions(base_url=base))
        official = not vertexai and _is_official(
            root or _GEMINI_BASE,
            "generativelanguage.googleapis.com",
        )
        return ModelConnection(
            root if vertexai else root or _GEMINI_BASE,
            _first_string(key, getenv("GOOGLE_API_KEY"), getenv("GEMINI_API_KEY")),
            official_api="gemini" if official else None,
            api_version="v1beta1" if vertexai else "v1beta",
            vertexai=vertexai,
            project=getenv("GOOGLE_CLOUD_PROJECT") if vertexai else None,
            location=getenv("GOOGLE_CLOUD_LOCATION") if vertexai else None,
        )
    if provider == "deepseek":
        deepseek_base = _first_string(
            extra.get("api_base"),
            base,
            getenv("DEEPSEEK_API_BASE"),
            "https://api.deepseek.com/v1",
        )
        return ModelConnection(
            deepseek_base,
            key or getenv("DEEPSEEK_API_KEY"),
            official_api="deepseek"
            if _is_official(deepseek_base, "api.deepseek.com")
            or _is_official(deepseek_base, "api.deepseek.com", "/v1")
            else None,
        )
    return ModelConnection(base, key)
