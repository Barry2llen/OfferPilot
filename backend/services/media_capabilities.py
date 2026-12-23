"""Model and wire protocol checks shared by chat and JD screenshot analysis."""

import re

from schemas.model_selection import ModelSelection
from services.model_capacity_service import ModelCapacityService
from utils.model_connection import request_protocol, resolve_model_connection

_TRANSPORTS = {
    "image": {
        "chat_completions": "image",
        "responses": "image",
        "google": "image",
        "anthropic": "image",
    },
    "audio": {"chat_completions": "chat_completions", "google": "google"},
    "video": {"google": "google"},
}


def media_protocol(
    selection: ModelSelection, capacity: ModelCapacityService, kind: str
) -> str:
    """Unknown capability allows a first attempt only with a known serializer."""
    connection = selection._prepared_connection or resolve_model_connection(selection)
    protocol = request_protocol(selection, connection)
    transport = _TRANSPORTS.get(kind, {}).get(protocol)
    if not transport:
        return ""
    facts = capacity.resolve(selection, connection).metadata
    return "" if getattr(facts, f"{kind}_input") is False else transport


_OTHER_FAILURE = re.compile(
    r"\b(?:auth\w*|unauthorized|forbidden|permission|quota|rate limits?|api key|"
    r"timed? out|timeout|connection|network|exceed\w*|too (?:many|large|long|big)|"
    r"size|dimensions?|resolution|pixels?|duration|multiple|limit|maximum|"
    r"larger|bigger|smaller|longer|\d+ ?(?:kb|mb|gb|mib)|"
    r"format|file type|mime|codecs?|encoding|encoded|decode\w*|base64|malformed|"
    r"png|jpe?g|webp|gif|mp[34]|wav|flac|webm|system messages?|tool messages?|"
    r"corrupt\w*|generation|outputs?)\b|"
    r"(?:鉴权|权限|限流|配额|超时|大小|尺寸|过大|超出|格式|编码|解码|生成|输出|系统消息|工具消息)"
)
_MODALITY = (
    r"\b(?:input )?(?:images?|audio|video)(?: url)?"
    r"(?: (?:inputs?(?: modality)?|modalit(?:y|ies)|content|messages?))?\b"
)
_MODALITIES = rf"{_MODALITY}(?:(?:, |,? (?:and|or) ){_MODALITY}){{0,2}}"
_COMBINED_INPUT = re.compile(
    r"\b(?:simultaneous\w*|at the same time|in combination|mixed modalities|"
    r"(?:images?|audio|video|inputs?|modalities) together)\b"
    r"|(?:同时|混合输入|组合输入)"
)
# A restriction on a particular file, message role or request option is not
# evidence against an entire modality. Accept only an unqualified rejection
# or a qualifier identifying the model, deployment or endpoint itself.
_REJECTION = re.compile(
    r"(?:\b(?:(?:does not|doesn't|cannot|can't) (?:support|accept)|unsupported)"
    rf"(?: the)?(?: (?:input )?(?:modalit(?:y|ies)|content type|input type))? ({_MODALITIES})"
    rf"|({_MODALITIES}) (?:(?:is|are) )?(?:not (?:supported|allowed|accepted|enabled)|"
    r"unsupported|only supported (?:by|for) (?:certain|some|specific) models))"
    r"(?: (?:by|for|in|on|with) (?:this |the )?(?:selected |current |requested )?"
    rf"(?:model|deployment|endpoint))?(?=$|[.!?;]|,(?! (?:and |or )?{_MODALITY}))"
)


def _rejected_kinds(error: BaseException, kinds: set[str]) -> set[str]:
    """Require an explicit modality rejection, never infer from HTTP 400 alone."""
    if isinstance(error, (TimeoutError, ConnectionError)):
        return set()
    # Google wraps ClientError. Use the provider's status and message if present.
    cause = error.__cause__
    if cause is not None and (
        hasattr(cause, "status_code") or isinstance(getattr(cause, "code", None), int)
    ):
        error = cause
    code = getattr(error, "code", None)
    status = getattr(error, "status_code", None) or getattr(
        getattr(error, "response", None), "status_code", None
    )
    if status is None and isinstance(code, int):
        status = code
    if status is not None and status not in (400, 422):
        return set()

    body = getattr(error, "body", None)
    if isinstance(body, dict):
        body = body.get("error", body)
    if not isinstance(body, dict):
        body = {}
    message = str(body.get("message") or getattr(error, "message", None) or error)
    reason = str(body.get("code") or code or "").lower()
    text = re.sub(r"[\s_]+", " ", message.lower())
    if (
        _OTHER_FAILURE.search(text)
        or _OTHER_FAILURE.search(reason.replace("_", " "))
        or _COMBINED_INPUT.search(text)
    ):
        return set()
    if re.search(
        r"\bonly supports? text(?: inputs?)?[.! ]*$|\btext inputs? only\b", text
    ):
        return kinds.copy()
    rejected: set[str] = set()
    for kind, chinese in (("image", "图片|图像"), ("audio", "音频"), ("video", "视频")):
        if reason in {
            f"unsupported_{kind}_input",
            f"{kind}_input_not_supported",
            f"unsupported_input_{kind}",
        } or re.search(
            rf"(?:不支持|无法接受)(?:输入)?(?:{chinese})(?:输入)?"
            r"(?=\s*(?:$|[。！？.!?]))",
            text,
        ):
            rejected.add(kind)
    # Quotes, JSON list brackets and punctuation are common in provider errors.
    text = re.sub(r"""(?<!\w)'|'(?!\w)|["‘’“”\[\]():]+""", " ", text)
    text = re.sub(r"\s+([.!?,;])", r"\1", " ".join(text.split()))
    for match in _REJECTION.finditer(text):
        rejected.update(re.findall(r"image|audio|video", match[1] or match[2]))
    return rejected & kinds


def record_rejection(
    selection: ModelSelection,
    capacity: ModelCapacityService,
    error: BaseException,
    kinds: set[str],
) -> set[str]:
    rejected = _rejected_kinds(error, kinds)
    if rejected:
        capacity.observe_media(selection, rejected, supported=False)
    return rejected


def record_success(
    selection: ModelSelection, capacity: ModelCapacityService, kinds: set[str]
) -> None:
    if kinds:
        capacity.observe_media(selection, kinds, supported=True)


__all__ = ["media_protocol", "record_rejection", "record_success"]
