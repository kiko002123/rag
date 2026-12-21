-- Execute with psql -v source=... -v target=... . Only restore an index for the same document versions.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='4s';
SELECT set_config('aiops.source', :'source', true),set_config('aiops.target', :'target',true);
DO $$
DECLARE
 s text:=current_setting('aiops.source');
 b uuid:=current_setting('aiops.target')::uuid;
BEGIN
 IF current_database()<>'aiops_rag' OR s NOT IN ('b11-demo','b11-synthetic') THEN
  RAISE EXCEPTION 'wrong target';
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(s,0));
 IF NOT EXISTS(SELECT FROM kb_embedding_index WHERE batch_id=b AND source_id=s AND NOT active)
 OR EXISTS((SELECT chunk_ref FROM rag_chunks) EXCEPT (SELECT chunk_ref FROM kb_embedding WHERE batch_id=b))
 OR EXISTS((SELECT chunk_ref FROM kb_embedding WHERE batch_id=b) EXCEPT (SELECT chunk_ref FROM rag_chunks))
 THEN RAISE EXCEPTION 'rollback requires identical document versions'; END IF;
 UPDATE kb_embedding_index SET active=false WHERE source_id=s AND active;
 UPDATE kb_embedding_index SET active=true WHERE batch_id=b;
END $$;
COMMIT;
