-- All test rows roll back, including on failure. No business rows are selected.
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL aiops.source='schema-check';
DO $$
DECLARE
 doc text:=gen_random_uuid()::text;
 cid uuid:=gen_random_uuid();
 batch uuid:=gen_random_uuid();
 second_batch uuid:=gen_random_uuid();
 ref bigint;
 v vector(512):=array_fill(1.0::real,ARRAY[512])::vector;
BEGIN
 IF current_database()<>'aiops_rag' THEN RAISE EXCEPTION 'wrong database'; END IF;
 INSERT INTO kb_source(source_id,enabled) VALUES('schema-check',true);
 INSERT INTO kb_document(document_id,source_id) VALUES(doc,'schema-check');
 INSERT INTO kb_document_version VALUES(doc,1,'synthetic','case','a','active','{}');
 BEGIN
  INSERT INTO kb_document_version VALUES(doc,2,'synthetic','case','b','active','{}');
  RAISE EXCEPTION 'double active';
 EXCEPTION WHEN unique_violation THEN NULL;
 END;
 INSERT INTO kb_chunk(chunk_id,document_id,version,content,section_kind,block_start,metadata)
 VALUES(cid,doc,1,'synthetic','steps',1,'{"release_status":"published"}') RETURNING id INTO ref;
 INSERT INTO kb_chunk_term VALUES(ref,to_tsvector('simple','alpha'),'{}');
 INSERT INTO kb_asset VALUES(doc,1,'source','rag-b11/check/source',NULL);
 INSERT INTO kb_embedding_index VALUES(batch,'schema-check','a',512,'test',true);
 BEGIN
  INSERT INTO kb_embedding VALUES(batch,ref,'[1,2,3]');
  RAISE EXCEPTION 'dimension mismatch accepted';
 EXCEPTION WHEN data_exception THEN NULL;
 END;
 INSERT INTO kb_embedding VALUES(batch,ref,v);
 IF NOT EXISTS(SELECT FROM rag_chunks WHERE langchain_id=cid AND (embedding <=> v)<0.001)
 OR NOT EXISTS(SELECT FROM kb_p4_terms WHERE terms @@ to_tsquery('simple','alpha')) THEN RAISE EXCEPTION 'recall'; END IF;
 INSERT INTO kb_embedding_index VALUES(second_batch,'schema-check','b',512,'test',false);
 INSERT INTO kb_embedding VALUES(second_batch,ref,v);
 UPDATE kb_embedding_index SET active=false WHERE batch_id=batch;
 UPDATE kb_embedding_index SET active=true WHERE batch_id=second_batch;
 IF (SELECT count(*) FROM rag_chunks WHERE embedding_model='b')<>1 OR EXISTS(SELECT FROM rag_chunks WHERE embedding_model='a') THEN RAISE EXCEPTION 'model isolation'; END IF;
 PERFORM set_config('aiops.source','no-match',true);
 IF EXISTS(SELECT FROM rag_chunks WHERE langchain_id=cid) THEN RAISE EXCEPTION 'scope'; END IF;
 PERFORM set_config('aiops.source','schema-check',true);
 UPDATE kb_document_version SET status='withdrawn' WHERE document_id=doc;
 IF EXISTS(SELECT FROM rag_chunks WHERE langchain_id=cid) OR EXISTS(SELECT FROM kb_p4_terms WHERE chunk_id=cid) THEN RAISE EXCEPTION 'withdraw'; END IF;
END $$;
ROLLBACK;
