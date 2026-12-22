from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import ModelMediaObservationORM

type MediaFacts = dict[str, tuple[bool, datetime]]


class MediaObservationRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def load_since(self, since: datetime) -> dict[tuple[str, str], MediaFacts]:
        statement = select(ModelMediaObservationORM).where(
            ModelMediaObservationORM.observed_at >= since
        )
        result: dict[tuple[str, str], MediaFacts] = {}
        for row in self._session.scalars(statement):
            time = row.observed_at
            result.setdefault((row.provider_name, row.fingerprint), {})[
                row.modality
            ] = (
                row.supported,
                time if time.tzinfo else time.replace(tzinfo=UTC),
            )
        return result

    def store(self, provider_name: str, fingerprint: str, facts: MediaFacts) -> None:
        for kind, (supported, observed_at) in facts.items():
            self._session.merge(
                ModelMediaObservationORM(
                    provider_name=provider_name,
                    fingerprint=fingerprint,
                    modality=kind,
                    supported=supported,
                    observed_at=observed_at,
                )
            )


__all__ = ["MediaFacts", "MediaObservationRepository"]
