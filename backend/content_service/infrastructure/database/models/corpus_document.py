"""Beanie mapping for stored corpus documents with a string MongoDB identifier."""

from typing import Any

from beanie import Document
from pydantic import ConfigDict, Field


class CorpusDocument(Document):
    model_config = ConfigDict(extra='allow', populate_by_name=True)

    id: str = Field(alias='_id')
    publication_status: str
    corpus_scope: str | None = None
    title: str | None = None
    text: str | None = None
    metadata: dict[str, Any] | None = None

    class Settings:
        name = 'source_documents'
