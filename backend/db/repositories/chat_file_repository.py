from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from db.models import ChatFileORM, ChatThreadFileORM


class ChatFileRepository:
    """Repository for tb_chat_file persistence and listing."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, record: ChatFileORM) -> ChatFileORM:
        self._session.add(record)
        self._session.flush()
        self._session.refresh(record)
        return record

    def get_by_id(self, file_id: str) -> ChatFileORM | None:
        return self._session.get(ChatFileORM, file_id)

    @staticmethod
    def _visible_to(thread_id: str | None = None) -> ColumnElement[bool]:
        # Pasted text is linked to its owner in the same transaction as storage.
        # With no owner supplied (library, reuse, analysis) hide every paste.
        private = select(ChatThreadFileORM.file_id).where(
            ChatThreadFileORM.injection_mode == "paste"
        )
        if thread_id is not None:
            private = private.where(ChatThreadFileORM.thread_id != thread_id)
        return ChatFileORM.id.not_in(private)

    def find_accessible(
        self, file_id: str, *, thread_id: str | None = None
    ) -> ChatFileORM | None:
        return self._session.scalar(
            select(ChatFileORM).where(
                ChatFileORM.id == file_id, self._visible_to(thread_id)
            )
        )

    def list_all_with_reference_count(self) -> list[tuple[ChatFileORM, int]]:
        statement = (
            select(ChatFileORM, func.count(ChatThreadFileORM.file_id))
            .outerjoin(ChatThreadFileORM, ChatThreadFileORM.file_id == ChatFileORM.id)
            .where(self._visible_to())
            .group_by(ChatFileORM.id)
            .order_by(ChatFileORM.created_at.desc(), ChatFileORM.id.desc())
        )
        return [
            (record, int(reference_count))
            for record, reference_count in self._session.execute(statement).all()
        ]

    def get_with_reference_count(
        self, file_id: str, *, thread_id: str | None = None
    ) -> tuple[ChatFileORM, int] | None:
        statement = (
            select(ChatFileORM, func.count(ChatThreadFileORM.file_id))
            .outerjoin(ChatThreadFileORM, ChatThreadFileORM.file_id == ChatFileORM.id)
            .where(ChatFileORM.id == file_id, self._visible_to(thread_id))
            .group_by(ChatFileORM.id)
        )
        row = self._session.execute(statement).first()
        if row is None:
            return None
        record, reference_count = row
        return record, int(reference_count)

    def delete(self, file_id: str) -> bool:
        record = self._session.get(ChatFileORM, file_id)
        if record is None:
            return False

        self._session.delete(record)
        self._session.flush()
        return True


__all__ = ["ChatFileRepository"]
