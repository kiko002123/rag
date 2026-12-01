import json
import math
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.settings import Settings
from app.word import parse_word
from src.kb.domain import VectorIndex
from src.kb.postgres_sync import INDEX_SCHEMA_LOCK
from src.kb.providers.pg_hybrid import write_terms
from src.kb.providers.pgvector import PgVectorIndex


class InvalidEmbedding(ValueError):
    pass


class CaseStore:
    def __init__(self, engine: AsyncEngine, settings: Settings):
        self.engine = engine
        self.model = settings.embedding_model
        self.dimensions = int(settings.embedding_dimensions)
        self.embeddings = settings.embeddings()

    def validate_vectors(self, vectors: list[list[float]], expected_count: int) -> None:
        if len(vectors) != expected_count or any(
            len(vector) != self.dimensions
            or not any(vector)
            or not all(math.isfinite(value) for value in vector)
            for vector in vectors
        ):
            raise InvalidEmbedding("Embedding provider returned an invalid vector")

    async def vector_store(self) -> VectorIndex:
        return await PgVectorIndex.create(self.engine, self.embeddings)

    async def ingest(self, path: Path) -> int:
        documents = parse_word(path)
        if not documents:
            raise ValueError("The Word document contains no searchable text")
        vectors = await self.embeddings.aembed_documents([doc.page_content for doc in documents])
        self.validate_vectors(vectors, len(documents))

        scope = {"file": path.name, "model": self.model}
        rows = []
        for ordinal, (doc, vector) in enumerate(zip(documents, vectors, strict=True)):
            metadata = json.dumps(doc.metadata, ensure_ascii=False)
            chunk_id = uuid5(
                NAMESPACE_URL,
                f"ops-rag:{path.name}:{self.model}:{ordinal}:{doc.page_content}:{metadata}",
            )
            rows.append({
                **scope,
                "id": chunk_id,
                "content": doc.page_content,
                "embedding": json.dumps(vector),
                "metadata": metadata,
            })
        # Publish the complete replacement only after every vector has been validated.
        async with self.engine.begin() as conn:
            await conn.execute(INDEX_SCHEMA_LOCK)
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": json.dumps([path.name, self.model])},
            )
            await conn.execute(
                text("DELETE FROM rag_chunks WHERE source_file = :file AND embedding_model = :model"),
                scope,
            )
            await conn.execute(
                text("""
                    INSERT INTO rag_chunks
                        (langchain_id, content, embedding, langchain_metadata, source_file, embedding_model)
                    VALUES (:id, :content, CAST(:embedding AS vector), CAST(:metadata AS jsonb), :file, :model)
                """),
                rows,
            )
            if await conn.scalar(text("SELECT to_regclass('kb_p4_terms') IS NOT NULL")):
                await write_terms(conn, [(row["id"], row["content"]) for row in rows])
        return len(rows)

    async def source(self, chunk_id: UUID):
        async with self.engine.connect() as conn:
            result = await conn.execute(
                text("""
                    SELECT content, source_file, langchain_metadata
                    FROM rag_chunks
                    WHERE langchain_id = :id AND embedding_model = :model
                """),
                {"id": chunk_id, "model": self.model},
            )
            return result.mappings().one_or_none()

    async def initialize_feedback(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(text("""
                CREATE TABLE IF NOT EXISTS rag_feedback (
                    answer_id uuid PRIMARY KEY,
                    rating text NOT NULL CHECK (rating IN ('helpful', 'not_applicable', 'incomplete')),
                    updated_at timestamptz NOT NULL DEFAULT now()
                )
            """))

    async def save_feedback(self, answer_id: UUID, rating: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                text("""
                    INSERT INTO rag_feedback (answer_id, rating)
                    VALUES (:answer_id, :rating)
                    ON CONFLICT (answer_id) DO UPDATE SET rating = EXCLUDED.rating, updated_at = now()
                """),
                {"answer_id": answer_id, "rating": rating},
            )
