"""Publish and withdraw managed documents in PostgreSQL."""

import asyncio
import json
import math
import re
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.domain import EmbeddingProvider
from src.kb.enrich import Processing
from src.kb.parsing.formats import parse_document
from src.kb.providers.pg_hybrid import TERMS_SCHEMA, write_terms
from src.kb.retrieval import index_signature
from src.kb.sync import AUTO_APPROVAL_ACTOR, PreparedDocument, approval_id, automatic_source, prepare_source, source_report


TEST_DATABASE = re.compile(r"rag_p3_test_[a-z0-9_]{1,40}\Z")
INDEX_SCHEMA_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('rag-p3-schema', 0))")
TABLES = (
    """CREATE TABLE IF NOT EXISTS kb_p3_sources (
           source_id text PRIMARY KEY, fingerprint text NOT NULL, enabled boolean NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS kb_p3_revisions (
           source_id text NOT NULL REFERENCES kb_p3_sources,
           document_id text NOT NULL, version integer NOT NULL, content_hash text NOT NULL,
           status text NOT NULL CHECK (status IN ('active', 'superseded', 'withdrawn')),
           blocks jsonb, chunk_ids jsonb NOT NULL, withdrawn_at timestamptz,
           PRIMARY KEY (document_id, version))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS kb_p3_active_revision
       ON kb_p3_revisions (document_id) WHERE status = 'active'""",
    """CREATE TABLE IF NOT EXISTS kb_auto_sync_snapshots (
           source_id text PRIMARY KEY REFERENCES kb_p3_sources ON DELETE CASCADE,
           approval_id text NOT NULL, valid_until timestamptz, report jsonb NOT NULL)""",
)


def database_url(value: str) -> URL:
    url = make_url(value)
    if url.drivername != "postgresql+psycopg" or not TEST_DATABASE.fullmatch(url.database or ""):
        raise ConnectorError("isolated_postgres_test_database_required")
    return url


async def bootstrap(conn: AsyncConnection) -> None:
    database = await conn.scalar(text("SELECT current_database()"))
    if not TEST_DATABASE.fullmatch(database or ""):
        raise ConnectorError("isolated_postgres_test_database_required")
    await ensure_managed_schema(conn)


async def ensure_managed_schema(conn: AsyncConnection) -> None:
    if not await conn.scalar(text("SELECT to_regclass('rag_chunks') IS NOT NULL")):
        raise ConnectorError("initialize_pilot_schema_first")
    await conn.execute(INDEX_SCHEMA_LOCK)
    for statement in (*TABLES, *TERMS_SCHEMA):
        await conn.execute(text(statement))


async def cancel_documents(conn: AsyncConnection, source_id: str, document_ids: list[str]) -> None:
    if not document_ids:
        return
    for document_id in document_ids:
        params = {"source": source_id, "document": document_id}
        await conn.execute(text("""DELETE FROM rag_chunks
            WHERE langchain_metadata->>'kb_source_id' = :source
              AND langchain_metadata->>'kb_document_id' = :document"""), params)
        await conn.execute(text("""UPDATE kb_p3_revisions
            SET status = 'withdrawn', blocks = NULL, withdrawn_at = CURRENT_TIMESTAMP
            WHERE source_id = :source AND document_id = :document AND status <> 'withdrawn'"""), params)


async def disable(conn: AsyncConnection, source_id: str) -> None:
    await conn.execute(text("UPDATE kb_p3_sources SET enabled = false WHERE source_id = :source"),
                       {"source": source_id})
    documents = await conn.scalars(text("SELECT DISTINCT document_id FROM kb_p3_revisions WHERE source_id = :source"),
                                   {"source": source_id})
    await cancel_documents(conn, source_id, list(documents))
    await conn.execute(text("DELETE FROM kb_auto_sync_snapshots WHERE source_id = :source"), {"source": source_id})


async def publish(conn: AsyncConnection, document: PreparedDocument, source: SourcePolicy,
                  embeddings: EmbeddingProvider, model: str, dimensions: int, *, prepared_hash: str | None = None) -> None:
    chunks = document.blocks
    vectors = await embeddings.aembed_documents([block.embedding_text or block.text for block in chunks])
    if len(vectors) != len(chunks) or any(len(vector) != dimensions or not any(vector) or
                                        not all(math.isfinite(value) for value in vector) for vector in vectors):
        raise ConnectorError("invalid_p3_embeddings")
    document_id = document.ref.document_id
    params = {"source": source.id, "document": document_id}
    version = await conn.scalar(text("""SELECT coalesce(max(version), 0) + 1
        FROM kb_p3_revisions WHERE document_id = :document"""), params)
    await conn.execute(text("""UPDATE kb_p3_revisions SET status = 'superseded'
        WHERE document_id = :document AND status = 'active'"""), params)
    await conn.execute(text("""DELETE FROM rag_chunks
        WHERE langchain_metadata->>'kb_source_id' = :source
          AND langchain_metadata->>'kb_document_id' = :document"""), params)
    # Use a source-qualified synthetic label so legacy filename replacement cannot delete managed rows.
    basename = f"{source.id}/{chunks[0].metadata['title']}.{document.ref.external_id.rsplit('.', 1)[-1].lower()}"
    history, records, keyword_rows = [], [], []
    for chunk, vector in zip(chunks, vectors, strict=True):
        metadata = {**chunk.metadata, "kb_source_id": source.id, "kb_document_id": document_id,
                    "source_version": version, "content_hash": document.content_hash, "embedding_dim": dimensions,
                    "release_gate": source.release_gate}
        history.append({"id": chunk.chunk_id, "display_text": chunk.text, "metadata": metadata})
        records.append({"id": UUID(chunk.chunk_id), "content": chunk.text, "vector": json.dumps(vector),
                        "metadata": json.dumps(metadata, ensure_ascii=False), "file": basename, "model": model})
        keyword_rows.append((UUID(chunk.chunk_id), chunk.embedding_text or chunk.text))
    await conn.execute(text("""INSERT INTO rag_chunks
        (langchain_id, content, embedding, langchain_metadata, source_file, embedding_model)
        VALUES (:id, :content, CAST(:vector AS vector), CAST(:metadata AS jsonb), :file, :model)"""), records)
    await write_terms(conn, keyword_rows)
    revision = {"parents": document.parents, "children": history}
    if document.quarantined:
        revision["quarantined"] = document.quarantined
    if review_reasons := document.report.get("pending_issues"):
        revision["review_reasons"] = sorted(review_reasons)
    if prepared_hash is not None:
        revision["prepared_hash"] = prepared_hash
    await conn.execute(text("""INSERT INTO kb_p3_revisions
        (source_id, document_id, version, content_hash, status, blocks, chunk_ids)
        VALUES (:source, :document, :version, :hash, 'active', CAST(:blocks AS jsonb), CAST(:ids AS jsonb))"""),
                       {**params, "version": version, "hash": document.content_hash,
                        "ids": json.dumps([chunk.chunk_id for chunk in chunks]),
                        "blocks": json.dumps(revision, ensure_ascii=False)})


async def cached_report(conn: AsyncConnection, source_id: str, ticket: str) -> dict | None:
    report = await conn.scalar(text("""SELECT report FROM kb_auto_sync_snapshots
        WHERE source_id = :source AND approval_id = :approval
          AND (valid_until IS NULL OR valid_until > CURRENT_TIMESTAMP)"""), {"source": source_id, "approval": ticket})
    if report is not None:
        previous = report["sync"]
        report["sync"] = {"created": 0, "updated": 0, "unchanged": previous["updated"] + previous["unchanged"],
                          "withdrawn": 0, "active_blocks": previous["active_blocks"]}
        report["cached"] = True
    return report


async def save_snapshot(conn: AsyncConnection, source: SourcePolicy, ticket: str,
                        documents: list[PreparedDocument], report: dict) -> None:
    if any({"timeout", "engine_error"} & doc.report.get("image_status", {}).get("ocr_counts", {}).keys()
           for doc in documents):
        await conn.execute(text("DELETE FROM kb_auto_sync_snapshots WHERE source_id = :source"), {"source": source.id})
        return
    lifetime = timedelta(days=source.max_age_days or 0)
    expiry = min((doc.ref.modified_at + lifetime for doc in documents
                  if source.max_age_days and doc.eligible), default=None)
    await conn.execute(text("""INSERT INTO kb_auto_sync_snapshots (source_id, approval_id, valid_until, report)
        VALUES (:source, :approval, :expiry, CAST(:report AS jsonb))
        ON CONFLICT (source_id) DO UPDATE SET approval_id = excluded.approval_id, valid_until = excluded.valid_until,
          report = excluded.report"""), {"source": source.id, "approval": ticket, "expiry": expiry,
                                       "report": json.dumps(report, ensure_ascii=False)})


async def synchronize_postgres(engine: AsyncEngine, connector: LocalFolder, source: SourcePolicy,
                               processing: Processing, approval: str | None, *,
                               embeddings: EmbeddingProvider, model: str, dimensions: int,
                               expected_published: int | None = None, production_database: str | None = None, objects=None) -> dict:
    auto = processing.auto_admission
    if auto:
        if approval is not None:
            raise ConnectorError("manual_ticket_requires_manual_processing")
        source = automatic_source(source)
    test_database = production_database is None
    if test_database:
        database_url(engine.url.render_as_string(hide_password=False))
    elif engine.url.drivername != "postgresql+psycopg" or engine.url.database != production_database:
        raise ConnectorError("managed_postgres_database_required")

    async with engine.begin() as conn:
        if test_database:
            await bootstrap(conn)
        else:
            if await conn.scalar(text("SELECT current_database()")) != production_database:
                raise ConnectorError("managed_postgres_database_required")
            await ensure_managed_schema(conn)

    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                           {"scope": f"rag-source:{source.id}"})
        catalog = connector.scan(source)
        if not source.confirmed_by:
            catalog.issues.append("visibility_confirmation_required")
        if catalog.issues:
            await disable(conn, source.id)
            return source_report(source, catalog, [], sampled=False, processing=processing)
        ticket = approval_id(source, catalog, processing)
        if objects is not None and auto:
            ticket = sha256((ticket + objects.bucket).encode()).hexdigest()
        inputs = [source.fingerprint(), processing.fingerprint, model, dimensions, index_signature()]
        if objects:
            inputs.append(objects.bucket)
        policy = sha256(json.dumps(inputs).encode()).hexdigest()
        state = (await conn.execute(text("SELECT fingerprint, enabled FROM kb_p3_sources WHERE source_id = :source"),
                                    {"source": source.id})).mappings().one_or_none()
        if approval is not None and approval != ticket:
            raise ConnectorError("source_approval_mismatch")
        same_policy = state and state["enabled"] and state["fingerprint"] == policy
        if not same_policy and not auto and approval != ticket:
            raise ConnectorError("source_approval_required")
        if auto and same_policy and expected_published is None:
            if cached := await cached_report(conn, source.id, ticket):
                return cached
        try:
            documents = prepare_source(connector, source, catalog.refs, processing)
        except ConnectorError as error:
            if str(error) != "restricted_entries":
                raise
            catalog.issues.append(str(error))
            await disable(conn, source.id)
            return source_report(source, catalog, [], sampled=False, processing=processing)

        published = [item for item in documents if item.report.get("release_status") == "published"]
        if expected_published is not None and len(published) != expected_published:
            raise ConnectorError(f"expected_published_{expected_published}_found_{len(published)}")
        report = source_report(source, catalog, documents, sampled=False, processing=processing)
        await conn.execute(text("""INSERT INTO kb_p3_sources (source_id, fingerprint, enabled)
            VALUES (:source, :policy, true)
            ON CONFLICT (source_id) DO UPDATE SET fingerprint = excluded.fingerprint, enabled = true"""),
                           {"source": source.id, "policy": policy})
        active = {row.document_id: (row.content_hash, row.review_reasons or [], row.prepared_hash) for row in (
            await conn.execute(text("""SELECT document_id, content_hash, blocks->'review_reasons' AS review_reasons,
                blocks->>'prepared_hash' AS prepared_hash
                FROM kb_p3_revisions WHERE source_id = :source AND status = 'active'"""), {"source": source.id})
        )}
        eligible = {item.ref.document_id: item for item in documents if item.eligible}
        withdrawn = sorted(active.keys() - eligible.keys())
        await cancel_documents(conn, source.id, withdrawn)
        updated = unchanged = 0
        for document_id, document in eligible.items():
            reasons = sorted(document.report.get("pending_issues", ()))
            prepared_hash = None
            if auto:
                representation = [(block.chunk_id, block.text, block.embedding_text, block.metadata)
                                  for block in document.blocks]
                prepared_hash = sha256(json.dumps(representation, sort_keys=True).encode()).hexdigest()
            if same_policy and active.get(document_id) == (document.content_hash, reasons, prepared_hash):
                unchanged += 1
                continue
            if objects is not None and not document.quarantined and not document.report.get("sensitive_categories"):
                raw = connector.fetch(document.ref)
                if raw.content_hash != document.content_hash:
                    raise ConnectorError("source_changed")
                images = parse_document(raw, source).images
                paths = await asyncio.to_thread(objects.archive, raw, images)
                for block in document.blocks:
                    block.metadata["object_paths"] = paths
            await publish(conn, document, source, embeddings, model, dimensions, prepared_hash=prepared_hash)
            updated += 1

        final_catalog = connector.scan(source)
        if final_catalog.issues:
            await disable(conn, source.id)
            return source_report(source, final_catalog, [], sampled=False, processing=processing)
        final_ticket = approval_id(source, final_catalog, processing)
        if objects is not None and auto:
            final_ticket = sha256((final_ticket + objects.bucket).encode()).hexdigest()
        if ticket != final_ticket:
            raise ConnectorError("source_changed")
        report.update(status="synchronized", sync={"updated": updated, "unchanged": unchanged,
                      "withdrawn": len(withdrawn), "active_blocks": sum(len(doc.blocks) for doc in eligible.values())})
        if processing.block_review:
            report["published_summary"] = {
                "published_documents": len(published),
                "indexed_documents": sum(item.eligible for item in published),
                "indexed_blocks": sum(len(item.blocks) for item in published if item.eligible),
                "quarantined_blocks": sum(len(item.quarantined) for item in published),
                "images": sum(item.report["images"] for item in published),
                "images_pending_review": sum(item.report.get("image_status", {}).get("pending_review", 0)
                                             for item in published),
            }
        if auto:
            report.update(approval_actor=AUTO_APPROVAL_ACTOR, cached=False)
            report["sync"]["created"] = len(eligible.keys() - active.keys())
            await save_snapshot(conn, source, ticket, documents, report)
        return report
