"""Beanie mapping of a replay job in `replay_jobs`: used for job history reads and history management.

Staging, dispatch and completion stay on PyMongo: they run many small statements inside one transaction and
the outbox claim relies on `find_one_and_update` with a lease filter.
"""
from datetime import datetime

from beanie import Document
from pydantic import ConfigDict, Field


class ReplayJobDocument(Document):
    model_config = ConfigDict(extra='allow', populate_by_name=True)

    id: str = Field(alias='_id')
    idempotency_key: str
    request_hash: str
    snapshot_id: str
    snapshot_hash: str
    status: str
    total: int
    target_rate: int
    validation_rejected: int = 0
    produced: int = 0
    inserted: int = 0
    duplicates: int = 0
    rejected: int = 0
    checkpoint: int = 0
    next_at: datetime
    created_at: datetime
    updated_at: datetime
    error: str | None = None

    class Settings:
        name = 'replay_jobs'

    def as_row(self) -> dict:
        """Stored shape with `_id`, as the PyMongo paths of the store return it."""
        return self.model_dump(by_alias=True, exclude_unset=True)
