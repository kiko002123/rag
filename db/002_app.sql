-- The operator provisions aiops_rag_app separately. No shared role memberships.
BEGIN;
SET LOCAL lock_timeout='4s';
DO $$ BEGIN
 IF current_database()<>'aiops_rag' OR NOT EXISTS(
   SELECT FROM pg_roles WHERE rolname='aiops_rag_app' AND NOT rolsuper AND NOT rolcreatedb
    AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls AND NOT rolinherit
 ) THEN RAISE EXCEPTION 'database or role precondition'; END IF;
END $$;
REVOKE ALL ON DATABASE aiops_rag FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE aiops_rag TO aiops_rag_app;
GRANT USAGE ON SCHEMA public TO aiops_rag_app;
GRANT SELECT ON kb_source,kb_document,kb_document_version,kb_chunk,kb_asset,kb_ocr_result,
 kb_embedding_index,kb_embedding,kb_chunk_term,kb_sync_job,kb_p3_sources,kb_p3_revisions,
 rag_chunks,kb_p4_terms,rag_feedback TO aiops_rag_app;
GRANT INSERT ON kb_source,kb_document,kb_document_version,kb_chunk,kb_asset,kb_ocr_result,
 kb_embedding_index,kb_embedding,kb_chunk_term,kb_sync_job,rag_feedback TO aiops_rag_app;
GRANT UPDATE(enabled,updated_at) ON kb_source TO aiops_rag_app;
GRANT UPDATE(status) ON kb_document_version TO aiops_rag_app;
GRANT UPDATE(object_path,position) ON kb_asset TO aiops_rag_app;
GRANT UPDATE(active) ON kb_embedding_index TO aiops_rag_app;
GRANT UPDATE(terms,identifiers) ON kb_chunk_term TO aiops_rag_app;
GRANT UPDATE(rating,updated_at) ON rag_feedback TO aiops_rag_app;
GRANT DELETE ON kb_ocr_result TO aiops_rag_app;
GRANT USAGE ON SEQUENCE kb_chunk_id_seq TO aiops_rag_app;
COMMIT;
