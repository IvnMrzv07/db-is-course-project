from typing import Protocol
from uuid import UUID
from content_service.application.dtos.document_query import DocumentQuery


class StoreUnavailable(Exception):
    """The document database cannot commit now (shard or primary absent, timeout).

    The batch itself is valid: consumers requeue it without spending a processing attempt, so an outage of any
    length delays writes but never quarantines data or fails a job.
    """


class EditConflict(Exception):
    """The document has changed since the operator loaded it."""


class DocumentNotEditable(Exception):
    """Only published documents in the prepared synthetic corpus are editable."""


class CorpusStore(Protocol):
    async def browse(self, query: DocumentQuery) -> dict: ...
    async def read(self, document_id: UUID) -> dict | None: ...
    async def statistics(self) -> dict: ...
    async def persist_batch(self, batch: dict) -> dict: ...
    async def edit(self, document_id: UUID, version: int, title: str, text: str) -> dict: ...
