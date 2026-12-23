import asyncio
import json
from collections.abc import Generator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path as FilePath
from typing import Any
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, StreamingResponse
from langchain_core.messages import message_to_dict
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUploadFile

from agent.compaction import ContextCompactionError
from db.repositories import (
    ChatFileRepository,
    ChatThreadFileRepository,
    CheckpointRepository,
    ModelSelectionRepository,
)
from exceptions import (
    ChatFileNotFoundError,
    ChatFileProcessingError,
    EmptyChatFileContentError,
    ResumeValidationError,
    UnsupportedChatFileError,
)
from schemas.ai import (
    AIChatCommand,
    AIChatHistoryDetailResponse,
    AIChatHistoryListResponse,
    AIChatRequest,
    AIChatResponse,
    AIChatStreamRequest,
    CompactChatRequest,
    CompactChatResponse,
    ThinkingOverride,
)
from schemas.chat_file import ChatFileDetail, ChatFileListItem, ChatTextPreview
from schemas.chat_run import ChatRunResponse, InputAnswer
from schemas.model_selection import ModelSelection
from services import (
    ChatFileService,
    ChatHistoryService,
    ModelSelectionService,
    UploadedChatFile,
)
from services.shell import remove_workspace
from utils.chat_media import MAX_MEDIA_BYTES, MEDIA_TYPES
from utils.i18n import public_run_error, request_locale

router = APIRouter(prefix="/ai", tags=["ai"])

_ERROR_DETAIL_SCHEMA = {
    "type": "object",
    "properties": {
        "detail": {
            "type": "string",
            "description": "Description of the error.",
        }
    },
    "required": ["detail"],
}


def _error_response(description: str, *, example: str) -> dict:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": _ERROR_DETAIL_SCHEMA,
                "example": {"detail": example},
            }
        },
    }


def _get_request_db_session(request: Request) -> Generator[Session, None, None]:
    session = request.app.state.database.get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@dataclass(slots=True)
class ParsedAIChatPayload:
    selection_id: int
    prompt: str | None
    thread_id: str | None
    command: AIChatCommand | None
    file_ids: list[str]
    uploaded_files: list[UploadedChatFile]
    thinking_override: ThinkingOverride | None = None


def _build_chat_file_service(request: Request, session: Session) -> ChatFileService:
    return ChatFileService(
        file_repository=ChatFileRepository(session),
        thread_file_repository=ChatThreadFileRepository(session),
        upload_dir=request.app.state.config.chat_file_upload_dir,
        capacity=request.app.state.context_budget_policy.capacity_service,
    )


async def _parse_ai_chat_payload(
    request: Request,
    *,
    stream: bool,
) -> ParsedAIChatPayload:
    if not _is_multipart_request(request):
        return await _parse_json_ai_chat_payload(request, stream=stream)
    return await _parse_multipart_ai_chat_payload(request, stream=stream)


def _is_multipart_request(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    return content_type.startswith("multipart/form-data")


async def _parse_json_ai_chat_payload(
    request: Request,
    *,
    stream: bool,
) -> ParsedAIChatPayload:
    try:
        body = await request.json()
    except json.JSONDecodeError as error:
        raise RequestValidationError(
            [{"loc": ("body",), "msg": str(error), "type": "json_invalid"}]
        ) from error

    try:
        if stream:
            payload = AIChatStreamRequest(**body)
            return ParsedAIChatPayload(
                selection_id=payload.selection_id,
                prompt=payload.prompt,
                thread_id=payload.thread_id,
                command=payload.command,
                file_ids=payload.file_ids,
                uploaded_files=[],
                thinking_override=payload.thinking_override,
            )

        payload = AIChatRequest(**body)
        return ParsedAIChatPayload(
            selection_id=payload.selection_id,
            prompt=payload.prompt,
            thread_id=payload.thread_id,
            command=None,
            file_ids=payload.file_ids,
            uploaded_files=[],
            thinking_override=payload.thinking_override,
        )
    except Exception as error:
        if isinstance(error, RequestValidationError):
            raise
        if hasattr(error, "errors"):
            raise RequestValidationError(error.errors()) from error  # type: ignore[arg-type]
        raise


async def _parse_multipart_ai_chat_payload(
    request: Request,
    *,
    stream: bool,
) -> ParsedAIChatPayload:
    form = await request.form()
    payload_data: dict[str, Any] = {
        "selection_id": form.get("selection_id"),
        "prompt": form.get("prompt"),
        "thread_id": _none_if_blank(form.get("thread_id")),
        "file_ids": _form_list(form, "file_ids"),
    }

    command_raw = form.get("command")
    thinking_raw = form.get("thinking_override")
    if isinstance(thinking_raw, str) and thinking_raw.strip():
        try:
            payload_data["thinking_override"] = json.loads(thinking_raw)
        except json.JSONDecodeError as error:
            raise RequestValidationError(
                [
                    {
                        "loc": ("body", "thinking_override"),
                        "msg": str(error),
                        "type": "json_invalid",
                    }
                ]
            ) from error
    if isinstance(command_raw, str) and command_raw.strip():
        try:
            payload_data["command"] = json.loads(command_raw)
        except json.JSONDecodeError as error:
            raise RequestValidationError(
                [
                    {
                        "loc": ("body", "command"),
                        "msg": str(error),
                        "type": "json_invalid",
                    }
                ]
            ) from error

    uploaded_files = await _read_uploaded_chat_files(form)

    try:
        if stream:
            payload = AIChatStreamRequest(**payload_data)
            return ParsedAIChatPayload(
                selection_id=payload.selection_id,
                prompt=payload.prompt,
                thread_id=payload.thread_id,
                command=payload.command,
                file_ids=payload.file_ids,
                uploaded_files=uploaded_files,
                thinking_override=payload.thinking_override,
            )

        payload = AIChatRequest(**payload_data)
        return ParsedAIChatPayload(
            selection_id=payload.selection_id,
            prompt=payload.prompt,
            thread_id=payload.thread_id,
            command=None,
            file_ids=payload.file_ids,
            uploaded_files=uploaded_files,
            thinking_override=payload.thinking_override,
        )
    except Exception as error:
        if hasattr(error, "errors"):
            raise RequestValidationError(error.errors()) from error  # type: ignore[arg-type]
        raise


def _form_list(form: Any, key: str) -> list[str]:
    values: list[str] = []
    for name in (key, f"{key}[]"):
        for item in form.getlist(name):
            if isinstance(item, str):
                normalized = item.strip()
                if normalized:
                    values.append(normalized)
    return values


def _none_if_blank(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


async def _read_uploaded_chat_files(form: FormData) -> list[UploadedChatFile]:
    # A single ordered list keeps paste markers aligned even when aliases mix.
    files = [
        item
        for name, item in form.multi_items()
        if name in ("files", "files[]") and isinstance(item, StarletteUploadFile)
    ]
    valid_indices = {str(index) for index in range(len(files))}
    pasted: set[str] = set()
    for key in ("pasted_file_indices", "pasted_file_indices[]"):
        for index in form.getlist(key):
            if (
                not isinstance(index, str)
                or index not in valid_indices
                or index in pasted
            ):
                raise HTTPException(422, "Invalid pasted file indices.")
            pasted.add(index)

    uploaded_files: list[UploadedChatFile] = []
    for position, item in enumerate(files):
        media = FilePath(item.filename or "").suffix.lower() in MEDIA_TYPES
        if media and item.size is not None and item.size > MAX_MEDIA_BYTES:
            raise HTTPException(413, "Media exceeds 512 MiB.")
        uploaded_files.append(
            UploadedChatFile(
                filename=item.filename or "",
                content_type=item.content_type,
                content=b"" if media else await _read_upload_file(item),
                stream=item.file if media else None,
                pasted=str(position) in pasted,
            )
        )
    return uploaded_files


async def _read_upload_file(file: StarletteUploadFile) -> bytes:
    try:
        return await file.read()
    finally:
        await file.close()


def _get_model_selection(selection_id: int, session: Session) -> ModelSelection:
    selection_service = ModelSelectionService(ModelSelectionRepository(session))
    selection = selection_service.get_by_id(selection_id)
    if selection is None:
        raise HTTPException(
            status_code=404,
            detail=f"Model selection not found: {selection_id}",
        )
    return selection


def _raise_chat_input_error(error: Exception) -> None:
    if isinstance(error, ChatFileNotFoundError):
        raise HTTPException(status_code=404, detail=str(error)) from error
    if isinstance(error, UnsupportedChatFileError):
        raise HTTPException(status_code=415, detail=str(error)) from error
    if isinstance(error, (EmptyChatFileContentError, ResumeValidationError)):
        raise HTTPException(status_code=422, detail=str(error)) from error
    if isinstance(error, ChatFileProcessingError):
        raise HTTPException(status_code=422, detail=str(error)) from error
    raise error


def _read_chat_history(
    request: Request, thread_id: str
) -> AIChatHistoryDetailResponse | None:
    # The worker owns the session through both database reads and message conversion.
    with request.app.state.database.get_session_factory()() as session:
        return ChatHistoryService(
            CheckpointRepository(session),
            request.app.state.checkpointer,
            ChatThreadFileRepository(session),
        ).get_history(thread_id, locale=request_locale(request))


@router.get(
    "/chats",
    response_model=AIChatHistoryListResponse,
    summary="List AI conversation history",
    description=(
        "Read the latest state for each thread_id from LangGraph checkpoints and return "
        "conversation titles, message previews, message counts, and update times."
    ),
    response_description="Returns conversation summaries ordered by most recent update.",
)
async def list_chat_histories(
    request: Request,
    limit: int = Query(
        default=20,
        ge=1,
        le=100,
        description="Page size, up to 100.",
        examples=[20],
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Number of items to skip.",
        examples=[0],
    ),
) -> AIChatHistoryListResponse:
    manager = request.app.state.chat_runs
    page = await asyncio.to_thread(manager.repository.conversation_page, limit, offset)
    items = []
    for row in page:
        if row["has_checkpoint"]:
            history = await asyncio.to_thread(
                _read_chat_history, request, row["thread_id"]
            )
            if history is not None:
                items.append(history)
        else:
            pending = await manager.unstarted_history(row["thread_id"])
            if pending is not None:
                items.append(AIChatHistoryDetailResponse(**pending))
    return AIChatHistoryListResponse(items=items, limit=limit, offset=offset)


@router.get(
    "/chats/{thread_id}/history",
    response_model=AIChatHistoryDetailResponse,
    response_model_exclude_none=True,
    summary="Get AI conversation history",
    description=(
        "Read the complete message history for a thread_id from the latest LangGraph checkpoint "
        "and convert it into a simplified structure for the frontend. Provider reasoning "
        "blocks and legacy reasoning metadata are exposed separately with recorded duration."
    ),
    response_description="Returns the complete history for the requested conversation.",
    responses={
        404: _error_response(
            "Conversation history was not found.",
            example="Chat history not found: conversation-001",
        ),
    },
)
async def get_chat_history(
    thread_id: str,
    request: Request,
) -> AIChatHistoryDetailResponse:
    history = await asyncio.to_thread(_read_chat_history, request, thread_id)
    if history is None:
        pending = await request.app.state.chat_runs.unstarted_history(thread_id)
        if pending is not None:
            history = AIChatHistoryDetailResponse(**pending)
    if history is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat history not found: {thread_id}",
        )
    return history


@router.delete(
    "/chats/{thread_id}",
    status_code=204,
    summary="Delete AI conversation history",
    description=(
        "Delete the LangGraph checkpoint, checkpoint blobs, and pending writes for a thread_id. "
        "Deletion removes the managed shell workspace and preserves external directories and link targets. Deletion waits for admitted preparations and active execution before deleting history and attachment links. "
        "Failed cleanup keeps the conversation closed to new runs until deletion succeeds."
    ),
    response_description="Deleted successfully with no response body.",
    responses={
        404: _error_response(
            "Conversation history was not found.",
            example="Chat history not found: conversation-001",
        ),
    },
)
async def delete_chat_history(
    request: Request,
    thread_id: str = Path(
        ...,
        description="Conversation thread ID to delete.",
        examples=["conversation-001"],
    ),
) -> Response:
    def cleanup() -> bool:
        with request.app.state.database.get_session_factory()() as session:
            history_service = ChatHistoryService(
                CheckpointRepository(session),
                request.app.state.checkpointer,
            )
            deleted = history_service.delete_history(thread_id)
            if deleted:
                remove_workspace(thread_id)
            _build_chat_file_service(request, session).delete_thread_attachments(
                thread_id
            )
            session.commit()
            return deleted

    deleted = await request.app.state.chat_runs.delete_thread(thread_id, cleanup)
    if not deleted:
        raise HTTPException(
            status_code=404, detail=f"Chat history not found: {thread_id}"
        )
    return Response(status_code=204)


@router.get(
    "/files",
    response_model=list[ChatFileListItem],
    summary="List chat files",
    description="Return reusable chat attachments and their thread reference counts. Thread-only pasted text is excluded.",
    response_description="Returns chat attachments ordered by storage time.",
)
async def list_chat_files(
    request: Request,
    session: Session = Depends(_get_request_db_session),
) -> list[ChatFileListItem]:
    return _build_chat_file_service(request, session).list_files()


@router.get(
    "/files/{file_id}",
    response_model=ChatFileDetail,
    summary="Get chat file details",
    description="Return file details and reference counts for a library file ID. Thread-only pasted text is excluded.",
    response_description="Returns the requested chat file details.",
    responses={
        404: _error_response(
            "The requested chat file was not found.",
            example="Chat file not found: A1B2C3",
        ),
    },
)
async def get_chat_file(
    request: Request,
    file_id: str = Path(
        ...,
        description="Short chat file ID.",
        examples=["A1B2C3"],
    ),
    session: Session = Depends(_get_request_db_session),
) -> ChatFileDetail:
    try:
        return _build_chat_file_service(request, session).get_file_detail(file_id)
    except ChatFileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get(
    "/files/{file_id}/raw",
    response_class=FileResponse,
    summary="Get raw chat file content",
    description="Return raw chat file content. Pasted text requires its original thread_id and cannot be reused as a library file.",
    response_description="Returns the raw chat file stream.",
    responses={
        404: _error_response(
            "The requested chat file was not found.",
            example="Chat file not found: A1B2C3",
        ),
    },
)
async def get_chat_file_raw(
    request: Request,
    file_id: str = Path(
        ...,
        description="Short chat file ID.",
        examples=["A1B2C3"],
    ),
    thread_id: str | None = Query(
        None,
        description="Required for thread-only pasted text. Omit for library files.",
        examples=["conversation-001"],
    ),
    session: Session = Depends(_get_request_db_session),
) -> FileResponse:
    try:
        stored = _build_chat_file_service(request, session).get_file_raw(
            file_id, thread_id=thread_id
        )
    except ChatFileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    return FileResponse(
        path=stored.path,
        media_type=stored.media_type,
        filename=stored.filename,
    )


@router.get(
    "/files/{file_id}/text",
    response_model=ChatTextPreview,
    summary="Preview a library text attachment",
    description=(
        "Decode a library text attachment using the same encoding detection as chat. "
        "For a thread-only paste, use the scoped raw URL and read it as UTF-8."
    ),
    response_description="Returns the decoded source text without changing the original file.",
    responses={
        404: _error_response(
            "The library file was not found.", example="Chat file not found: A1B2C3"
        ),
        415: _error_response(
            "The library file is not a supported text attachment.",
            example="Unsupported chat file type for text preview.",
        ),
        422: _error_response(
            "The text could not be decoded.",
            example="Could not decode the chat text attachment.",
        ),
    },
)
def get_chat_text_preview(
    request: Request,
    file_id: str = Path(..., description="Short library file ID.", examples=["A1B2C3"]),
    session: Session = Depends(_get_request_db_session),
) -> ChatTextPreview:
    try:
        content = _build_chat_file_service(request, session).read_text_preview(file_id)
    except ChatFileNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    except UnsupportedChatFileError as error:
        raise HTTPException(415, str(error)) from error
    except ChatFileProcessingError as error:
        raise HTTPException(422, str(error)) from error
    return ChatTextPreview(text=content)


_CHAT_MEDIA_DESCRIPTION = (
    "The 512 MiB per-file limit applies to audio and video only. "
    "Media without a declared duration can be accepted when track timestamps determine it. "
    "Images, audio and video are automatically sent in the model's supported formats "
    "only when the message contains at most 4 media attachments totaling at most "
    "8192 estimated media tokens. Otherwise the entire batch stays as references. "
    "Original files remain accessible within the conversation. "
    "UTF-8 .txt files marked by pasted_file_indices are private to that conversation."
)


_RUN_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            media: {
                "schema": {
                    "type": "object",
                    "required": ["selection_id"],
                    "properties": {
                        "selection_id": {
                            "type": "integer",
                            "description": "Model selection ID.",
                            "example": 1,
                        },
                        "prompt": {
                            "type": "string",
                            "description": "User text, preserved verbatim. Optional with attachments.",
                        },
                        "thread_id": {
                            "type": "string",
                            "description": "Omit to generate a six-character conversation ID. Supply an existing ID to continue a conversation.",
                        },
                        "thinking_override": (
                            {
                                "type": "string",
                                "description": 'JSON-encoded temporary thinking override, e.g. {"value":"high"}.',
                            }
                            if media == "multipart/form-data"
                            else {
                                "type": "object",
                                "description": "Temporary thinking value for this run; null value selects the provider default.",
                                "properties": {
                                    "value": {
                                        "anyOf": [
                                            {"type": "string"},
                                            {"type": "integer"},
                                            {"type": "null"},
                                        ]
                                    }
                                },
                            }
                        ),
                        "file_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Reusable library attachment IDs. Pasted text cannot be reused by ID.",
                        },
                        "command": {
                            "type": "string",
                            "description": "JSON-encoded prompt command. Embed the original prompt here to preserve line endings in multipart requests.",
                            "example": '{"type":"prompt","prompt":"Compare roles first."}',
                        }
                        if media == "multipart/form-data"
                        else {
                            "type": "object",
                            "description": "Prompt command with a type and optional prompt. The command prompt takes precedence when provided.",
                            "example": {
                                "type": "prompt",
                                "prompt": "Compare roles first.",
                            },
                        },
                        **(
                            {
                                "files": {
                                    "description": "Documents, images, MP3/WAV/M4A/OGG/FLAC or MP4/WebM/MOV/MKV. Maximum 512 MiB per audio or video. Media can be read by reference within the thread.",
                                    "type": "array",
                                    "items": {"type": "string", "format": "binary"},
                                },
                                "pasted_file_indices": {
                                    "description": "Zero-based positions in files (excluding file_ids) of UTF-8 .txt pastes. Repeat once per pasted file. Each is stored by reference only in this conversation.",
                                    "type": "array",
                                    "uniqueItems": True,
                                    "items": {"type": "integer", "minimum": 0},
                                    "example": [0, 2],
                                },
                            }
                            if media == "multipart/form-data"
                            else {}
                        ),
                    },
                }
            }
            for media in ("application/json", "multipart/form-data")
        },
    }
}


@router.post(
    "/chat",
    openapi_extra=_RUN_BODY,
    response_model=AIChatResponse,
    summary="Call the AI chat API",
    description=(
        "Call SupervisorAgent with the selected model and persist conversation state through "
        "DatabaseCheckpointer. Supports JSON or multipart with files[] / file_ids[]. "
        "Idempotency-Key retries return the persisted result even after the event cache expires. "
        "Requests wait in the conversation FIFO, including behind runs awaiting human input. "
        "A missing key is generated; an empty key or one longer than 128 characters returns 422. "
        "Reusing a key with a different submission locale returns 409. "
        "Supervisor checks the prepared model input against the configured hard limit when compaction is enabled. "
        "Runs needing human input fail with 502; use the interactive endpoint instead. "
        + _CHAT_MEDIA_DESCRIPTION
    ),
    response_description="Returns the AI response and the conversation thread ID.",
    responses={
        409: _error_response(
            "Conflicting idempotency key or an old run whose result cannot be reliably recovered.",
            example="The result of this run is no longer available.",
        ),
        404: _error_response(
            "The requested model selection was not found.",
            example="Model selection not found: 1",
        ),
        413: _error_response(
            "Media exceeds 512 MiB.", example="Media exceeds 512 MiB."
        ),
        415: _error_response(
            "The uploaded chat file type is not supported.",
            example="Unsupported chat file type: .exe",
        ),
        422: _error_response(
            "The chat attachment is invalid or could not be processed.",
            example="Uploaded chat file is empty.",
        ),
        502: _error_response(
            "The model could not be loaded or called, or a safe model input could not be prepared.",
            example="Model call failed after 3 retries.",
        ),
    },
)
async def chat(request: Request) -> AIChatResponse:
    run = await _submit_chat_run(request, interactive=False)
    manager = request.app.state.chat_runs
    result = await manager.result(run["run_id"])
    return AIChatResponse(thread_id=run["thread_id"], content=result)


def _chat_fingerprint(
    payload: ParsedAIChatPayload, interactive: bool, locale: str
) -> str:
    pasted = [i for i, file in enumerate(payload.uploaded_files) if file.pasted]
    return sha256(
        json.dumps(
            {
                "thread_id": payload.thread_id,
                "selection_id": payload.selection_id,
                **(
                    {"thinking_override": payload.thinking_override.model_dump()}
                    if payload.thinking_override is not None
                    else {}
                ),
                "prompt": payload.prompt,
                "command": payload.command.model_dump() if payload.command else None,
                "file_ids": payload.file_ids,
                "interactive": interactive,
                "locale": locale,
                **({"pasted_file_indices": pasted} if pasted else {}),
                "uploads": [
                    (f.filename, f.content_type, f.digest())
                    for f in payload.uploaded_files
                ],
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()


async def _submit_chat_run(
    request: Request, *, interactive: bool = True
) -> dict[str, Any]:
    try:
        return await _enqueue_chat(request, interactive)
    except ChatFileProcessingError as error:
        raise HTTPException(422, str(error)) from error
    finally:
        await request.close()


async def _enqueue_chat(request: Request, interactive: bool) -> dict[str, Any]:
    payload = await _parse_ai_chat_payload(request, stream=True)
    if payload.command and payload.command.type != "prompt":
        raise HTTPException(
            410,
            "Legacy query/retry commands are no longer supported. Submit an answer to /ai/chat/runs/{run_id}/inputs/{request_id}.",
        )
    key = request.headers.get("Idempotency-Key")
    if key is None:
        key = uuid4().hex
    if not 1 <= len(key) <= 128:
        raise HTTPException(422, "Invalid idempotency key.")
    fingerprint = await asyncio.to_thread(
        _chat_fingerprint, payload, interactive, request_locale(request)
    )
    manager = request.app.state.chat_runs
    previous = await manager.lookup_key(key, fingerprint)
    if previous:
        return previous

    def prepare(thread_id: str) -> dict[str, Any]:
        with request.app.state.database.get_session_factory()() as session:
            selection = _get_model_selection(payload.selection_id, session)
            if payload.thinking_override is not None:
                from services.chat_runs import apply_thinking_override

                try:
                    apply_thinking_override(
                        selection, payload.thinking_override.model_dump()
                    )
                except ValidationError as error:
                    raise HTTPException(
                        422,
                        "; ".join(
                            item["msg"]
                            for item in error.errors(
                                include_input=False, include_context=False
                            )
                        ),
                    ) from error
                except ValueError as error:
                    raise HTTPException(422, str(error)) from error
            service = _build_chat_file_service(request, session)
            command_prompt = payload.command.prompt if payload.command else None
            prompt = (
                command_prompt if command_prompt is not None else (payload.prompt or "")
            )
            try:
                prepared = service.prepare_prompt(
                    thread_id=thread_id,
                    selection=selection,
                    prompt=prompt,
                    file_ids=payload.file_ids,
                    uploaded_files=payload.uploaded_files,
                )
                prepared.human_message.id = uuid4().hex
                session.commit()
            except (
                ChatFileNotFoundError,
                ChatFileProcessingError,
                EmptyChatFileContentError,
                ResumeValidationError,
                UnsupportedChatFileError,
            ) as error:
                session.rollback()
                _raise_chat_input_error(error)
            return {
                "prompt": prompt,
                "selection_id": payload.selection_id,
                "thinking_override": payload.thinking_override.model_dump()
                if payload.thinking_override
                else None,
                "human_message": message_to_dict(prepared.human_message),
                "file_ids": [a.file_id for a in prepared.attachments],
                "resolved_attachments": [
                    a.model_dump(mode="json") for a in prepared.attachments
                ],
                "requires_image_input": prepared.requires_image_input,
                "attachment_count": prepared.attachment_count,
                "locale": request_locale(request),
            }

    admission = asyncio.create_task(
        manager.enqueue(
            key=key,
            fingerprint=fingerprint,
            thread_id=payload.thread_id,
            prepare=prepare,
            interactive=interactive,
        )
    )
    # The queue shields preparation from cancellation. Keep the multipart
    # streams open until the worker has finished using them.
    try:
        return await asyncio.shield(admission)
    except asyncio.CancelledError:
        await asyncio.gather(admission, return_exceptions=True)
        raise


_RUN_ERRORS: dict[int | str, dict[str, Any]] = {
    code: _error_response(description, example=description)
    for code, description in {
        404: "Chat run not found.",
        409: "Conflicting request or unavailable conversation.",
        410: "The input request has expired.",
        422: "Invalid submission or answer.",
        429: "The conversation queue is full.",
    }.items()
}

_SUBMISSION_ERRORS: dict[int | str, dict[str, Any]] = {
    **_RUN_ERRORS,
    413: _error_response("Media exceeds 512 MiB.", example="Media exceeds 512 MiB."),
    415: _error_response(
        "Unsupported attachment format.", example="Unsupported chat file type: .exe"
    ),
}

_CONTEXT_ERRORS: dict[int | str, dict[str, Any]] = {
    code: _error_response(msg, example=msg)
    for code, msg in {
        404: "Conversation or model selection not found.",
        409: "The conversation is busy or compaction is disabled.",
        422: "Invalid selection or thinking override.",
        503: "Context could not be prepared. Check capacity and retry.",
    }.items()
}


async def _context_request(
    request: Request, thread_id: str, body: CompactChatRequest, *, estimate_only: bool
) -> CompactChatResponse:
    try:
        return await request.app.state.chat_runs.compact(
            thread_id, body, estimate_only=estimate_only
        )
    except ContextCompactionError as error:
        detail = public_run_error(
            f"Context compaction failed: {error}", request_locale(request)
        )
        raise HTTPException(503, detail) from error


@router.post(
    "/chats/{thread_id}/compact",
    summary="Compact conversation context",
    description="Synchronously replace the committed inference handoff using the current selection. No new messages, model answer or chat run. The operation conflicts with submission, queued or active work, pending input, deletion and other compactions.",
    response_description="Estimated input before and after compaction and committed revision. No saving leaves the revision unchanged.",
    responses=_CONTEXT_ERRORS,
)
async def compact_chat(
    request: Request, thread_id: str, body: CompactChatRequest
) -> CompactChatResponse:
    return await _context_request(request, thread_id, body, estimate_only=False)


@router.post(
    "/chats/{thread_id}/context",
    summary="Estimate conversation context",
    description="Count the current deterministic input view including tools, system prompts and attachments. Does not generate a summary or write a checkpoint.",
    response_description="Current input estimate in both token fields and the committed revision.",
    responses=_CONTEXT_ERRORS,
)
async def estimate_chat_context(
    request: Request, thread_id: str, body: CompactChatRequest
) -> CompactChatResponse:
    return await _context_request(request, thread_id, body, estimate_only=True)


@router.post(
    "/chat/runs",
    openapi_extra=_RUN_BODY,
    response_model=ChatRunResponse,
    status_code=202,
    summary="Create a chat run",
    description=(
        "Accept JSON or multipart chat input and enqueue it in conversation order. "
        "Use Idempotency-Key to safely retry a submission. Missing keys are generated; "
        "empty keys or keys longer than 128 characters return 422. "
        "A changed submission locale with the same key returns 409. "
        "After automatic model retries are exhausted by a transient failure, the same run can request retry input. "
        + _CHAT_MEDIA_DESCRIPTION
    ),
    response_description="The accepted run and its current queue status.",
    responses=_SUBMISSION_ERRORS,
)
async def create_chat_run(
    request: Request,
    idempotency_key: str | None = Header(
        default=None,
        max_length=128,
        description="Stable key reused when retrying the same submission.",
    ),
) -> dict[str, Any]:
    return await _submit_chat_run(request)


@router.get(
    "/chat/runs",
    response_model=list[ChatRunResponse],
    summary="List conversation runs",
    description="List submitted runs in FIFO order, including pending input requests and runs lost on restart.",
    response_description="Ordered conversation runs.",
    responses=_RUN_ERRORS,
)
async def list_chat_runs(
    request: Request, thread_id: str = Query(description="Conversation ID.")
) -> list[dict[str, Any]]:
    return await request.app.state.chat_runs.list(thread_id)


@router.get(
    "/chat/runs/{run_id}",
    response_model=ChatRunResponse,
    summary="Get a chat run",
    description="Read execution state independently of any SSE subscription.",
    response_description="Run status and pending input requests.",
    responses=_RUN_ERRORS,
)
async def get_chat_run(request: Request, run_id: str) -> dict[str, Any]:
    return await request.app.state.chat_runs.get(run_id)


@router.get(
    "/chat/runs/{run_id}/events",
    summary="Subscribe to chat events",
    description="Replay events after the supplied sequence, then follow live events. A snapshot replaces expired replay history and preserves merged analysis progress, phase messages and model retry details per tool call. Disconnecting does not cancel execution.",
    response_description=(
        "Sequenced SSE events or a display snapshot. Web tool results contain source "
        "summaries, a localized message for empty results, or per-URL read failures. "
        "Mixed batches use tool_end. Entirely failed batches use tool_error. "
        "Failed media and pasted-text reads emit tool_error with a localized detail."
    ),
    responses=_RUN_ERRORS,
)
async def subscribe_chat_run(
    request: Request,
    run_id: str,
    after: int = Query(default=0, ge=0, description="Last applied event ID."),
) -> StreamingResponse:
    await request.app.state.chat_runs.get(run_id)
    return StreamingResponse(
        request.app.state.chat_runs.stream(run_id, after),
        media_type="text/event-stream",
    )


@router.post(
    "/chat/runs/{run_id}/inputs/{request_id}",
    response_model=ChatRunResponse,
    summary="Answer an input request",
    description="Decide a single permission request with type=permission and decision=approve or deny. Any client with backend access may decide. Parameters cannot be changed. Answer a pending dynamic query with selected_option_ids, optional free_text and note, or submit type=retry for an error. Single mode accepts one option or free text; multiple mode also accepts combinations. Empty answers, duplicate or unknown option IDs and invalid cardinality return 422. Wake the original execution without invoking the graph again. Identical answers (regardless of selection order) are idempotent; conflicting answers return 409.",
    response_description="Current run state.",
    responses=_RUN_ERRORS,
)
async def answer_chat_input(
    request: Request, run_id: str, request_id: str, payload: InputAnswer
) -> dict[str, Any]:
    manager = request.app.state.chat_runs
    await manager.get(run_id)
    await manager.broker.submit(run_id, request_id, payload.answer.model_dump())
    return await manager.get(run_id)


@router.post(
    "/chat/runs/{run_id}/cancel",
    response_model=ChatRunResponse,
    summary="Cancel a chat run",
    description="Cancel and await this run. Later queued messages still execute; cancel each queued run to remove it.",
    response_description="The terminated run state.",
    responses=_RUN_ERRORS,
)
async def cancel_chat_run(request: Request, run_id: str) -> dict[str, Any]:
    return await request.app.state.chat_runs.cancel(run_id)


@router.post(
    "/chat/stream",
    openapi_extra=_RUN_BODY,
    summary="Start and subscribe to a chat run",
    description=(
        "Compatibility entry point for prompt submissions. Execution survives SSE disconnection. "
        "When enabled, Supervisor compacts its model view and requests input when a safe request cannot be prepared. "
        "Transient model failures, including during media delivery, can request retry input in the same run. "
        "Permission cards use input_required/input_resolved and pending_inputs with type=permission. Answers use the separate run input endpoint. Legacy query/retry commands return 410. "
        + _CHAT_MEDIA_DESCRIPTION
    ),
    response_description=(
        "Shell tool events include command, working directory and bounded output, even on command failure. SSE events include thread, token, reasoning, tool_start/progress/end/error, input_required/resolved, "
        "run_status, snapshot, final and error. The context_compaction event reports summary attempts, "
        "accepted summaries and failures. Analysis progress identifies its record and tool_call_id. "
        "Web tool_end output lists sources or a localized message for empty results. "
        "For MCP and SDK reads, failed URLs include url, error (fetch_failed or no_content), "
        "optional http_status and tag. Mixed results use tool_end. If every page fails, "
        "tool_error carries the list. Connection failures may only include detail. "
        "Failed media and pasted-text reads emit tool_error with a localized detail."
    ),
    responses=_SUBMISSION_ERRORS,
)
async def chat_stream(request: Request) -> StreamingResponse:
    run = await _submit_chat_run(request)
    return StreamingResponse(
        request.app.state.chat_runs.stream(run["run_id"], -1),
        media_type="text/event-stream",
    )


__all__ = ["router"]
