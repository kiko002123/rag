"""Domain values and interfaces used by the legacy import and query paths."""

from dataclasses import dataclass
from typing import Protocol, TypedDict


class ChunkLocation(TypedDict):
    case_id: str
    title: str
    section: str
    block_start: int
    block_end: int


@dataclass(frozen=True, slots=True)
class Chunk:
    page_content: str
    metadata: ChunkLocation


@dataclass(frozen=True, slots=True)
class RankedChunk:
    id: str | None
    page_content: str
    metadata: dict[str, object]
    distance: float | None


Message = tuple[str, str]
Ranking = list[tuple[int, float]]


class ProviderUnavailable(RuntimeError):
    """A provider could not supply a result."""


class EmbeddingProvider(Protocol):
    async def aembed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def aembed_query(self, text: str) -> list[float]: ...


class GenerationProvider(Protocol):
    async def ainvoke(self, messages: list[Message]) -> object: ...


class RerankProvider(Protocol):
    async def arerank(self, query: str, candidates: list[str]) -> Ranking: ...


class VectorIndex(Protocol):
    async def search_by_vector(
        self, vector: list[float], *, limit: int, embedding_model: str,
    ) -> list[RankedChunk]: ...
