"""Read P3's managed index by vector or by application-tokenized full text."""

import json
from contextvars import ContextVar

book_scope = ContextVar("book_scope", default=None)
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.kb.domain import RankedChunk
from src.kb.retrieval import QueryScope, Terms, index_terms, step_map


TERMS_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS kb_p4_terms (
           chunk_id uuid PRIMARY KEY REFERENCES rag_chunks(langchain_id) ON DELETE CASCADE,
           terms tsvector NOT NULL, identifiers text[] NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS kb_p4_terms_gin ON kb_p4_terms USING gin (terms)",
)
ACTIVE_JOIN = """
    FROM rag_chunks AS chunk
    LEFT JOIN kb_p3_sources AS source ON source.source_id = chunk.langchain_metadata->>'kb_source_id'
    LEFT JOIN kb_p3_revisions AS rev ON rev.document_id = chunk.langchain_metadata->>'kb_document_id'
      AND rev.version::text = chunk.langchain_metadata->>'source_version' AND rev.source_id = source.source_id
"""
ELIGIBILITY = """
    source.enabled AND rev.status = 'active'
    AND (chunk.langchain_metadata->>'release_status' = 'published'
      OR (chunk.langchain_metadata->>'release_status' = 'unknown'
        AND chunk.langchain_metadata->>'release_gate' = 'allow_unknown'))
"""
LEGACY_ELIGIBILITY = """
    NOT (chunk.langchain_metadata ?| ARRAY['kb_source_id', 'kb_document_id', 'source_version'])
    AND coalesce(chunk.langchain_metadata->>'release_status', 'published') = 'published'
"""
FIELDS = "chunk.langchain_id, chunk.content, chunk.source_file, chunk.langchain_metadata"
TERM_WRITE = text("""INSERT INTO kb_p4_terms (chunk_id, terms, identifiers)
    VALUES (:id, to_tsvector('simple', :terms), CAST(:exact AS text[]))
    ON CONFLICT (chunk_id) DO UPDATE SET terms = excluded.terms, identifiers = excluded.identifiers""")


async def write_terms(conn: AsyncConnection, chunks: list[tuple[UUID, str]]) -> None:
    if chunks:
        rows = []
        for chunk_id, content in chunks:
            words = index_terms(content)
            rows.append({"id": chunk_id, "terms": " ".join(words.tokens), "exact": list(words.exact)})
        await conn.execute(TERM_WRITE, rows)


async def backfill_legacy_terms(conn: AsyncConnection, model: str) -> None:
    batch = text(f"""SELECT chunk.langchain_id, chunk.content FROM rag_chunks AS chunk
        WHERE {LEGACY_ELIGIBILITY} AND chunk.embedding_model = :model
          AND NOT EXISTS (SELECT 1 FROM kb_p4_terms WHERE chunk_id = chunk.langchain_id)
        ORDER BY chunk.langchain_id LIMIT 500""")
    while rows := (await conn.execute(batch, {"model": model})).all():
        await write_terms(conn, rows)


def filters(scope: QueryScope, *, include_legacy: bool = False) -> tuple[str, dict]:
    eligible = f"(({ELIGIBILITY}) OR ({LEGACY_ELIGIBILITY}))" if include_legacy else ELIGIBILITY
    conditions = [eligible, "chunk.embedding_model = :model"]
    parameters = {"model": scope.model}
    if book_scope.get():
        parameters["book_id"] = book_scope.get()
        conditions.append("chunk.langchain_metadata->>'kb_document_id' = :book_id")
    if scope.system:
        conditions.append("chunk.langchain_metadata->>'system' = :system")
        parameters["system"] = scope.system
    if scope.doc_type:
        conditions.append("chunk.langchain_metadata->>'doc_type' = :doc_type")
        parameters["doc_type"] = scope.doc_type
    if scope.strict_project and scope.project:
        conditions.append("chunk.langchain_metadata->>'project_key' = :project")
        parameters["project"] = scope.project
    return " AND ".join(conditions), parameters


class PgHybridIndex:
    def __init__(self, engine: AsyncEngine, *, include_legacy: bool = False):
        self.engine = engine
        self.include_legacy = include_legacy

    async def vector(self, vector: list[float], scope: QueryScope, limit: int) -> list[RankedChunk]:
        condition, params = filters(scope, include_legacy=self.include_legacy)
        query = text(f"""SELECT {FIELDS}, chunk.embedding <=> CAST(:embedding AS vector) AS distance
            {ACTIVE_JOIN} WHERE {condition}
            ORDER BY distance, chunk.langchain_id LIMIT :limit""")
        return await self.search(query, {**params, "embedding": json.dumps(vector), "limit": limit})

    async def keyword(self, terms: Terms, scope: QueryScope, limit: int) -> list[RankedChunk]:
        if not terms.tokens:
            return []
        condition, params = filters(scope, include_legacy=self.include_legacy)
        query = text(f"""SELECT {FIELDS}, NULL AS distance,
              cardinality(ARRAY(SELECT unnest(words.identifiers) INTERSECT
                                SELECT unnest(CAST(:exact AS text[])))) AS exact_matches,
              ts_rank_cd(words.terms, to_tsquery('simple', :query)) AS term_rank
            {ACTIVE_JOIN} JOIN kb_p4_terms AS words ON words.chunk_id = chunk.langchain_id
            WHERE {condition} AND words.terms @@ to_tsquery('simple', :query)
            ORDER BY exact_matches DESC, term_rank DESC, chunk.langchain_id LIMIT :limit""")
        return await self.search(query, {**params, "query": " | ".join(terms.tokens),
                                         "exact": list(terms.exact), "limit": limit})

    async def search(self, query, params: dict) -> list[RankedChunk]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query, params)).mappings().all()
        return [RankedChunk(str(row["langchain_id"]), row["content"],
                            {**row["langchain_metadata"], "source_file": row["source_file"]}, row["distance"])
                for row in rows]

    async def related_steps(self, anchors: list[RankedChunk], scope: QueryScope) -> list[RankedChunk]:
        rows = await self.related_sections(anchors, scope, steps_only=True)
        return list(step_map(anchors, rows).values())

    async def related_sections(self, anchors, scope, *, steps_only=False):
        # Only current managed revisions can supply an out-of-recall companion.
        docs = {row.metadata["kb_document_id"] for row in anchors if row.metadata.get("kb_document_id")}
        if not docs:
            return []
        condition, params = filters(scope)
        query = text(f"""SELECT {FIELDS}, NULL AS distance
            {ACTIVE_JOIN} WHERE {condition}
              AND chunk.langchain_metadata->>'kb_document_id' IN :docs
              AND chunk.langchain_metadata->>'section_kind' IN ('steps','diagnosis','symptom')
              AND (:all_sections OR chunk.langchain_metadata->>'section_kind' = 'steps')
            ORDER BY CAST(chunk.langchain_metadata->>'block_start' AS integer), chunk.langchain_id
            """).bindparams(bindparam("docs", expanding=True))
        return await self.search(query, {**params, "docs": sorted(docs), "all_sections":not steps_only})

    async def parents(self, chunks: list[RankedChunk]) -> dict[str, str]:
        ids = [UUID(chunk.id) for chunk in chunks if chunk.id and chunk.metadata.get("parent_id")]
        if not ids:
            return {}
        query = text(f"""SELECT chunk.langchain_id, rev.blocks->'parents'->>
                          (chunk.langchain_metadata->>'parent_id') AS parent
            {ACTIVE_JOIN} WHERE {ELIGIBILITY} AND chunk.langchain_id IN :ids""").bindparams(
                bindparam("ids", expanding=True))
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query, {"ids": ids})).all()
        return {str(chunk_id): parent for chunk_id, parent in rows if parent}

    async def source(self, chunk_id: UUID, model: str):
        condition, params = filters(QueryScope(model=model), include_legacy=self.include_legacy)
        async with self.engine.connect() as conn:
            result = await conn.execute(text(f"""SELECT chunk.content, chunk.source_file, chunk.langchain_metadata
                {ACTIVE_JOIN} WHERE {condition} AND chunk.langchain_id = :id"""), {**params, "id": chunk_id})
            return result.mappings().one_or_none()
