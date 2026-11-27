"""Keep the pilot's pgvector lookup behind a framework-neutral index interface."""

from typing import cast

from langchain_core.embeddings import Embeddings
from langchain_postgres import PGEngine, PGVectorStore
from sqlalchemy.ext.asyncio import AsyncEngine

from src.kb.domain import EmbeddingProvider, RankedChunk


class PgVectorIndex:
    def __init__(self, store: PGVectorStore):
        self.store = store

    @classmethod
    async def create(cls, engine: AsyncEngine, embeddings: EmbeddingProvider) -> "PgVectorIndex":
        store = await PGVectorStore.create(
            engine=PGEngine.from_engine(engine),
            table_name="rag_chunks",
            # The index uses only by-vector lookup. The pinned store retains this
            # argument at creation and does not invoke it for that lookup.
            embedding_service=cast(Embeddings, embeddings),
            metadata_columns=["source_file", "embedding_model"],
        )
        return cls(store)

    async def search_by_vector(
        self, vector: list[float], *, limit: int, embedding_model: str,
    ) -> list[RankedChunk]:
        matches = await self.store.asimilarity_search_with_score_by_vector(
            vector, k=limit, filter={"embedding_model": embedding_model},
        )
        return [RankedChunk(doc.id, doc.page_content, doc.metadata, distance) for doc, distance in matches]
