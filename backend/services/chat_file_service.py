import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO, Literal, TypedDict

from langchain_core.messages import HumanMessage
from PIL import Image

from db.models import ChatFileORM, ChatThreadFileORM
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from exceptions import (
    ChatFileNotFoundError,
    ChatFileProcessingError,
    EmptyChatFileContentError,
    ResumeParsingError,
    ResumePreviewError,
    ResumeValidationError,
    UnsupportedChatFileError,
    UnsupportedResumeFileError,
)
from schemas.chat_file import (
    ChatAttachmentRef,
    ChatFileDetail,
    ChatFileListItem,
    StoredChatFile,
)
from schemas.model_selection import ModelSelection
from services.model_capacity_service import ModelCapacityService
from utils.chat_attachment_content import (
    ATTACHMENT_LAYOUT_KEY,
    ATTACHMENT_LAYOUT_VERSION,
    AttachmentSpan,
    visible_attachment_prompt,
)
from utils.chat_media import IMAGE_TYPES, MAX_MEDIA_BYTES, MEDIA_TYPES, inspect_media
from utils.document_assets import (
    ImageURLContentBlock,
    decode_text_file,
    extract_ocr_text,
    is_chat_image_document,
    is_supported_chat_file_suffix,
    is_textual_chat_file,
    render_file_to_images,
)
from utils.model_connection import resolve_model_connection

_FILE_ID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


class _TextContentBlock(TypedDict):
    type: Literal["text"]
    text: str


@dataclass(slots=True)
class UploadedChatFile:
    filename: str
    content_type: str | None
    content: bytes
    stream: BinaryIO | None = None
    pasted: bool = False

    def chunks(self) -> Iterator[bytes]:
        if self.stream is None:
            yield self.content
            return
        self.stream.seek(0)
        total = 0
        while chunk := self.stream.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_MEDIA_BYTES:
                raise ChatFileProcessingError("Media exceeds 512 MiB.")
            yield chunk

    def digest(self) -> str:
        h = sha256()
        for chunk in self.chunks():
            h.update(chunk)
        return h.hexdigest()


@dataclass(slots=True)
class PreparedChatPrompt:
    human_message: HumanMessage
    attachments: list[ChatAttachmentRef]
    requires_image_input: bool
    attachment_count: int
    created_file_paths: list[Path]


@dataclass(slots=True)
class StoredChatFiles:
    records: list[ChatFileORM]
    created_file_paths: list[Path]


class ChatFileService:
    """Service for chat attachment storage, prompt injection, and cleanup."""

    def __init__(
        self,
        file_repository: ChatFileRepository,
        thread_file_repository: ChatThreadFileRepository,
        upload_dir: str | Path,
        capacity: ModelCapacityService | None = None,
    ) -> None:
        self._file_repository = file_repository
        self._thread_file_repository = thread_file_repository
        self._upload_dir = Path(upload_dir)
        self._capacity = capacity

    def list_files(self) -> list[ChatFileListItem]:
        return [
            self._to_list_item(record, reference_count)
            for record, reference_count in self._file_repository.list_all_with_reference_count()
        ]

    def get_file_detail(
        self, file_id: str, *, thread_id: str | None = None
    ) -> ChatFileDetail:
        row = self._file_repository.get_with_reference_count(
            file_id, thread_id=thread_id
        )
        if row is None:
            raise ChatFileNotFoundError(f"Chat file not found: {file_id}")
        record, reference_count = row
        return ChatFileDetail(
            **self._to_list_item(record, reference_count).model_dump()
        )

    def get_file_raw(
        self, file_id: str, *, thread_id: str | None = None
    ) -> StoredChatFile:
        record = self._file_repository.find_accessible(file_id, thread_id=thread_id)
        if record is None:
            raise ChatFileNotFoundError(f"Chat file not found: {file_id}")

        return StoredChatFile(
            path=str(self._resolve_storage_path(record.storage_path)),
            media_type=record.media_type,
            filename=record.original_filename,
        )

    def read_text_preview(self, file_id: str) -> str:
        stored = self.get_file_raw(file_id)
        path = Path(stored.path)
        if not is_textual_chat_file(path):
            raise UnsupportedChatFileError(
                "Unsupported chat file type for text preview."
            )
        try:
            return decode_text_file(path)
        except (ResumeParsingError, OSError) as error:
            raise ChatFileProcessingError(
                "Could not decode the chat text attachment."
            ) from error

    def store_files(
        self,
        uploaded_files: list[UploadedChatFile],
        *,
        paste_thread_id: str | None = None,
    ) -> StoredChatFiles:
        created_file_paths: list[Path] = []
        records: list[ChatFileORM] = []
        try:
            for uploaded_file in uploaded_files:
                if uploaded_file.pasted and not paste_thread_id:
                    raise ChatFileProcessingError(
                        "Pasted text requires a conversation."
                    )
                stored = self._create_file_record(uploaded_file)
                records.append(stored)
                created_file_paths.append(
                    self._resolve_storage_path(
                        stored.storage_path, require_exists=False
                    )
                )
                if uploaded_file.pasted:
                    self._thread_file_repository.create(
                        ChatThreadFileORM(
                            thread_id=paste_thread_id,
                            file_id=stored.id,
                            injection_mode="paste",
                        )
                    )
        except Exception:
            for path in created_file_paths:
                self._delete_file_quietly(path)
            raise

        return StoredChatFiles(records=records, created_file_paths=created_file_paths)

    def prepare_prompt(
        self,
        *,
        thread_id: str,
        selection: ModelSelection,
        prompt: str,
        file_ids: list[str],
        uploaded_files: list[UploadedChatFile],
    ) -> PreparedChatPrompt:
        uploads = self.store_files(uploaded_files, paste_thread_id=thread_id)
        created_file_paths = uploads.created_file_paths
        try:
            stored_records = uploads.records
            for file_id in file_ids:
                record = self._file_repository.find_accessible(file_id)
                if record is None:
                    raise ChatFileNotFoundError(f"Chat file not found: {file_id}")
                stored_records.append(record)

            if not stored_records:
                if not prompt.strip():
                    raise ResumeValidationError(
                        "Prompt or at least one attachment is required for chat requests."
                    )
                return PreparedChatPrompt(
                    human_message=HumanMessage(content=prompt),
                    attachments=[],
                    requires_image_input=self.thread_requires_image_input(thread_id),
                    attachment_count=self._thread_file_repository.count_by_thread(
                        thread_id
                    ),
                    created_file_paths=created_file_paths,
                )

            attachments: list[ChatAttachmentRef] = []
            visible_block: _TextContentBlock = {"type": "text", "text": ""}
            content_blocks: list[_TextContentBlock | ImageURLContentBlock] = [
                visible_block
            ]
            payload_spans: list[AttachmentSpan] = []
            reference_lines: list[str] = []

            for record in stored_records:
                thread_record = self._thread_file_repository.get(thread_id, record.id)
                is_new_to_thread = thread_record is None
                injection_mode = (
                    thread_record.injection_mode
                    if thread_record is not None
                    else self._resolve_injection_mode(record, selection)
                )
                if is_new_to_thread:
                    self._thread_file_repository.create(
                        ChatThreadFileORM(
                            thread_id=thread_id,
                            file_id=record.id,
                            injection_mode=injection_mode,
                        )
                    )

                attachment = ChatAttachmentRef(
                    file_id=record.id,
                    original_filename=record.original_filename,
                    media_type=record.media_type,
                    injection_mode=injection_mode,
                )
                attachments.append(attachment)
                reference_lines.append(
                    f"- {attachment.file_id} ({attachment.original_filename}, mode={attachment.injection_mode})"
                )

                if not is_new_to_thread or injection_mode in ("media", "paste"):
                    continue

                start = len(content_blocks)
                try:
                    if injection_mode == "image":
                        content_blocks.extend(self._build_image_blocks(record))
                    else:
                        extracted_text = self._extract_attachment_text(
                            record, injection_mode
                        )
                        content_blocks.append(
                            {
                                "type": "text",
                                "text": self._build_attachment_text_block(
                                    attachment,
                                    extracted_text,
                                    injection_mode,
                                ),
                            }
                        )
                except (
                    UnsupportedResumeFileError,
                    ResumeParsingError,
                    ResumePreviewError,
                ) as error:
                    raise ChatFileProcessingError(str(error)) from error
                if len(content_blocks) > start:
                    payload_spans.append(
                        AttachmentSpan(
                            file_id=record.id,
                            injection_mode=injection_mode,
                            start=start,
                            end=len(content_blocks),
                        )
                    )

            visible_block["text"] = visible_attachment_prompt(prompt, reference_lines)

            requires_image_input = self.thread_requires_image_input(thread_id)
            return PreparedChatPrompt(
                human_message=HumanMessage(
                    content=[dict(block) for block in content_blocks],
                    additional_kwargs={
                        "display_content": prompt,
                        "attachments": [
                            attachment.model_dump(mode="json")
                            for attachment in attachments
                        ],
                        "requires_image_input": requires_image_input,
                        ATTACHMENT_LAYOUT_KEY: {
                            "version": ATTACHMENT_LAYOUT_VERSION,
                            "spans": payload_spans,
                        },
                    },
                ),
                attachments=attachments,
                requires_image_input=requires_image_input,
                attachment_count=self._thread_file_repository.count_by_thread(
                    thread_id
                ),
                created_file_paths=created_file_paths,
            )
        except Exception:
            for path in created_file_paths:
                self._delete_file_quietly(path)
            raise

    def thread_requires_image_input(self, thread_id: str) -> bool:
        return self._thread_file_repository.has_image_mode(thread_id)

    def delete_thread_attachments(self, thread_id: str) -> None:
        file_ids = self._thread_file_repository.delete_by_thread(thread_id)
        for file_id in file_ids:
            if self._thread_file_repository.count_references_for_file(file_id) > 0:
                continue

            record = self._file_repository.get_by_id(file_id)
            if record is None:
                continue

            resolved_path = self._resolve_storage_path(
                record.storage_path,
                require_exists=False,
            )
            self._file_repository.delete(file_id)
            self._delete_file_quietly(resolved_path)

    def _create_file_record(self, uploaded_file: UploadedChatFile) -> ChatFileORM:
        filename = Path(uploaded_file.filename).name
        if not filename:
            raise ResumeValidationError("Uploaded file name is required.")
        if not uploaded_file.content and uploaded_file.stream is None:
            raise EmptyChatFileContentError("Uploaded chat file is empty.")

        suffix = Path(filename).suffix.lower()
        if uploaded_file.pasted:
            invalid_paste = "Pasted text must be a UTF-8 .txt file."
            if suffix != ".txt" or uploaded_file.stream is not None:
                raise ChatFileProcessingError(invalid_paste)
            try:
                uploaded_file.content.decode("utf-8")
            except UnicodeDecodeError as error:
                raise ChatFileProcessingError(invalid_paste) from error
        if suffix == ".doc":
            raise UnsupportedChatFileError("Legacy .doc files are not supported.")
        if not is_supported_chat_file_suffix(suffix):
            raise UnsupportedChatFileError(
                f"Unsupported chat file type: {suffix or '<missing>'}"
            )

        saved_path = self._upload_dir / f"{secrets.token_hex(16)}{suffix}"
        saved_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            media_type = (
                "text/plain" if uploaded_file.pasted else uploaded_file.content_type
            )
            with saved_path.open("xb") as output:
                for chunk in uploaded_file.chunks():
                    output.write(chunk)
                size = output.tell()
            if suffix in IMAGE_TYPES:
                try:
                    inspect_media(saved_path, validate=True)
                except (
                    OSError,
                    ValueError,
                    OverflowError,
                    Image.DecompressionBombError,
                ) as error:
                    raise ChatFileProcessingError("Invalid image file.") from error
                media_type = "image/png" if suffix == ".png" else "image/jpeg"
            if suffix in MEDIA_TYPES:
                if size > MAX_MEDIA_BYTES:
                    raise ChatFileProcessingError("Media exceeds 512 MiB.")
                try:
                    inspect_media(saved_path, validate=True)
                except (ValueError, OSError, OverflowError) as error:
                    raise ChatFileProcessingError(
                        "Invalid audio or video file."
                    ) from error
                media_type = MEDIA_TYPES[suffix]
            for _ in range(16):
                file_id = self._generate_file_id()
                if self._file_repository.get_by_id(file_id) is not None:
                    continue
                return self._file_repository.create(
                    ChatFileORM(
                        id=file_id,
                        storage_path=self._to_storage_path(saved_path),
                        original_filename=filename,
                        media_type=media_type,
                        size_bytes=size,
                    )
                )
        except Exception:
            saved_path.unlink(missing_ok=True)
            raise

        saved_path.unlink(missing_ok=True)
        raise ChatFileProcessingError("Failed to allocate a unique chat file id.")

    def _resolve_injection_mode(
        self,
        record: ChatFileORM,
        selection: ModelSelection,
    ) -> str:
        file_path = self._resolve_storage_path(record.storage_path)
        if file_path.suffix.lower() in MEDIA_TYPES.keys() | IMAGE_TYPES:
            return "media"
        if is_textual_chat_file(file_path):
            return "text"
        if is_chat_image_document(file_path):
            # Preserve the document parser for unknown or text-only models.
            if self._capacity is not None:
                facts = self._capacity.resolve(
                    selection, resolve_model_connection(selection)
                ).metadata
                if facts.image_input is True:
                    return "image"
            return "ocr_text"
        raise UnsupportedChatFileError(
            f"Unsupported chat file type: {file_path.suffix.lower() or '<missing>'}"
        )

    def _build_image_blocks(self, record: ChatFileORM) -> list[ImageURLContentBlock]:
        file_path = self._resolve_storage_path(record.storage_path)
        images = render_file_to_images(file_path)
        return [image.to_content_block() for image in images]

    def _extract_attachment_text(self, record: ChatFileORM, injection_mode: str) -> str:
        file_path = self._resolve_storage_path(record.storage_path)
        if injection_mode == "text":
            return decode_text_file(file_path)
        if injection_mode == "ocr_text":
            return extract_ocr_text(file_path)
        raise ChatFileProcessingError(f"Unsupported injection mode: {injection_mode}")

    def _build_attachment_text_block(
        self,
        attachment: ChatAttachmentRef,
        extracted_text: str,
        injection_mode: str,
    ) -> str:
        label = "OCR 文本" if injection_mode == "ocr_text" else "文本内容"
        return (
            f"[附件 {attachment.file_id} | {attachment.original_filename} | {label}]\n"
            f"{extracted_text}"
        )

    def _to_list_item(
        self, record: ChatFileORM, reference_count: int
    ) -> ChatFileListItem:
        return ChatFileListItem(
            id=record.id,
            original_filename=record.original_filename,
            media_type=record.media_type,
            size_bytes=record.size_bytes,
            created_at=record.created_at,
            reference_count=reference_count,
            raw_url=f"/ai/files/{record.id}/raw",
        )

    def _generate_file_id(self) -> str:
        return "".join(secrets.choice(_FILE_ID_ALPHABET) for _ in range(6))

    def _to_storage_path(self, file_path: Path) -> str:
        resolved_path = file_path.resolve()
        try:
            return resolved_path.relative_to(Path.cwd().resolve()).as_posix()
        except ValueError:
            return resolved_path.as_posix()

    def _resolve_storage_path(
        self,
        file_path: str,
        *,
        require_exists: bool = True,
    ) -> Path:
        candidate = Path(file_path)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (Path.cwd() / candidate).resolve()
        )
        allowed_roots = (Path.cwd().resolve(), self._upload_dir.resolve())
        if not any(self._is_relative_to(resolved, root) for root in allowed_roots):
            raise ChatFileNotFoundError("Chat file not found.")
        if require_exists and not resolved.is_file():
            raise ChatFileNotFoundError("Chat file not found.")
        return resolved

    def _is_relative_to(self, path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
        except ValueError:
            return False
        return True

    def _delete_file_quietly(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return


__all__ = [
    "ChatFileService",
    "PreparedChatPrompt",
    "StoredChatFiles",
    "UploadedChatFile",
]
