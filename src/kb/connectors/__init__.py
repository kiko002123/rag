"""Contract shared by ingest connectors."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from src.kb.connectors.policy import SourcePolicy


def stable_id(*parts: object) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(["ops-rag-p2", *parts], ensure_ascii=False, separators=(",", ":"))))


@dataclass(frozen=True, slots=True)
class SourceDocumentRef:
    source_id: str
    external_id: str
    uri: str
    modified_at: datetime
    version_hint: tuple[int, int, int, int]

    @property
    def document_id(self) -> str:
        return stable_id(self.source_id, self.external_id)


@dataclass(frozen=True, slots=True)
class RawDocument:
    ref: SourceDocumentRef
    content: bytes
    mime: str
    filename: str
    source_metadata: dict[str, str]
    fetched_at: datetime
    content_hash: str


class ConnectorError(ValueError):
    """An operator-facing error with a fixed code and no private text."""


class Connector(Protocol):
    type: str

    def validate(self, source: SourcePolicy) -> list[str]: ...

    def list_documents(self, source: SourcePolicy, since: datetime | None = None) -> list[SourceDocumentRef]: ...

    def fetch(self, ref: SourceDocumentRef) -> RawDocument: ...

    def capabilities(self) -> frozenset[str]: ...
