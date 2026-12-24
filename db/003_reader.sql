BEGIN;
DO $$ BEGIN IF current_database() <> 'aiops_rag' THEN RAISE EXCEPTION 'wrong database'; END IF; END $$;
CREATE TABLE IF NOT EXISTS kb_reading (
 document_id text NOT NULL, version integer NOT NULL,
 markdown text NOT NULL, segments jsonb NOT NULL, format text NOT NULL,
 attachments jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(document_id,version),
 FOREIGN KEY(document_id,version) REFERENCES kb_document_version(document_id,version));
COMMENT ON TABLE kb_reading IS 'B1.2 已发布文档的脱敏阅读版本';
COMMENT ON COLUMN kb_reading.document_id IS '文档编号';
COMMENT ON COLUMN kb_reading.version IS '文档版本';
COMMENT ON COLUMN kb_reading.markdown IS '完整可阅读 Markdown';
COMMENT ON COLUMN kb_reading.segments IS '章节与原始位置';
COMMENT ON COLUMN kb_reading.format IS '原始文档格式';
COMMENT ON COLUMN kb_reading.attachments IS '私有对象键及准入状态';
COMMENT ON COLUMN kb_reading.updated_at IS '阅读版本生成时间';
GRANT SELECT,INSERT,UPDATE ON kb_reading TO aiops_rag_app;
COMMIT;