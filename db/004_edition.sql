BEGIN;
SET LOCAL lock_timeout='4s';
DO $$ BEGIN IF current_database()<>'aiops_rag' THEN RAISE EXCEPTION 'wrong database'; END IF; END $$;
CREATE TABLE IF NOT EXISTS kb_edition (
 document_id text NOT NULL, version integer NOT NULL, content_hash text NOT NULL,
 payload jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(document_id,version),
 FOREIGN KEY(document_id,version) REFERENCES kb_document_version(document_id,version));
COMMENT ON TABLE kb_edition IS 'B1.4 脱敏阅读内容，不用于生成回答';
GRANT SELECT,INSERT,UPDATE ON kb_edition TO aiops_rag_app;
COMMIT;
