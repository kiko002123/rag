-- Run with psql -X -v ON_ERROR_STOP=1. Use db/init.sql only for the historical pilot.
BEGIN;
SET LOCAL lock_timeout = '4s';
SET LOCAL search_path = public, pg_catalog;
DO $$ BEGIN
 IF current_database() <> 'aiops_rag' THEN RAISE EXCEPTION 'wrong database'; END IF;
END $$;
SELECT pg_advisory_xact_lock(80110512);
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS kb_source (
 source_id text PRIMARY KEY, enabled boolean NOT NULL DEFAULT false, updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS kb_document (
 document_id text PRIMARY KEY, source_id text NOT NULL REFERENCES kb_source,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (source_id, document_id));
CREATE TABLE IF NOT EXISTS kb_document_version (
 document_id text NOT NULL REFERENCES kb_document, version int NOT NULL CHECK(version>0),
 title text NOT NULL, doc_type text NOT NULL, content_hash text NOT NULL,
 status text NOT NULL CHECK(status IN ('active','superseded','withdrawn')),
 parents jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(document_id,version));
CREATE UNIQUE INDEX IF NOT EXISTS kb_current ON kb_document_version(document_id) WHERE status='active';
CREATE TABLE IF NOT EXISTS kb_chunk (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, chunk_id uuid NOT NULL,
 document_id text NOT NULL, version int NOT NULL, content text NOT NULL CHECK(length(content)>0),
 section_kind text NOT NULL, block_start int NOT NULL, metadata jsonb NOT NULL,
 FOREIGN KEY(document_id,version) REFERENCES kb_document_version, UNIQUE(document_id,version,chunk_id));
CREATE TABLE IF NOT EXISTS kb_embedding_index (
 batch_id uuid PRIMARY KEY, source_id text NOT NULL REFERENCES kb_source,
 model text NOT NULL, dimensions int NOT NULL CHECK(dimensions=512), fingerprint text NOT NULL,
 active boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS kb_current_batch ON kb_embedding_index(source_id) WHERE active;
CREATE TABLE IF NOT EXISTS kb_embedding (
 batch_id uuid NOT NULL REFERENCES kb_embedding_index, chunk_ref bigint NOT NULL REFERENCES kb_chunk,
 embedding vector(512) NOT NULL CHECK(vector_norm(embedding)>0), PRIMARY KEY(batch_id,chunk_ref));
CREATE TABLE IF NOT EXISTS kb_chunk_term (
 chunk_ref bigint PRIMARY KEY REFERENCES kb_chunk, terms tsvector NOT NULL, identifiers text[] NOT NULL);
CREATE INDEX IF NOT EXISTS kb_term_gin ON kb_chunk_term USING gin(terms);
CREATE TABLE IF NOT EXISTS kb_asset (
 document_id text NOT NULL, version int NOT NULL, asset_key text NOT NULL, object_path text NOT NULL,
 position int, PRIMARY KEY(document_id,version,asset_key),
 FOREIGN KEY(document_id,version) REFERENCES kb_document_version,
 CHECK(object_path LIKE 'rag-b11/%' AND object_path NOT LIKE '%..%' AND object_path NOT LIKE '%?%'));
CREATE TABLE IF NOT EXISTS kb_ocr_result (
 document_id text NOT NULL, version int NOT NULL, outcome text NOT NULL, image_count int NOT NULL CHECK(image_count>=0),
 PRIMARY KEY(document_id,version,outcome), FOREIGN KEY(document_id,version) REFERENCES kb_document_version);
CREATE TABLE IF NOT EXISTS kb_sync_job (
 job_id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES kb_embedding_index,
 documents int NOT NULL CHECK(documents>=0), chunks int NOT NULL CHECK(chunks>=0),
 created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS chat_session (
 session_id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS chat_message (
 message_id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES chat_session,
 sender text NOT NULL CHECK(sender IN ('user','assistant')), created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS chat_by_time ON chat_message(session_id,created_at);
CREATE TABLE IF NOT EXISTS chat_citation (
 message_id uuid NOT NULL REFERENCES chat_message, chunk_ref bigint NOT NULL REFERENCES kb_chunk,
 PRIMARY KEY(message_id,chunk_ref));
CREATE TABLE IF NOT EXISTS rag_feedback (
 answer_id uuid PRIMARY KEY, rating text NOT NULL CHECK(rating IN ('helpful','not_applicable','incomplete')),
 updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS rag_retrieval_trace (
 trace_id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES kb_embedding_index,
 result_count int NOT NULL CHECK(result_count>=0), duration_ms int NOT NULL CHECK(duration_ms>=0),
 created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ai_call_usage (
 call_id uuid PRIMARY KEY, model text NOT NULL, duration_ms int NOT NULL CHECK(duration_ms>=0),
 success boolean NOT NULL, created_at timestamptz NOT NULL DEFAULT now());

-- These read-only projections preserve the PgHybridIndex queries. No default corpus.
CREATE OR REPLACE VIEW kb_p3_sources AS SELECT source_id,enabled FROM kb_source
 WHERE source_id=current_setting('aiops.source',true);
CREATE OR REPLACE VIEW kb_p3_revisions AS
 SELECT d.source_id,v.document_id,v.version,v.status,jsonb_build_object('parents',v.parents) AS blocks
 FROM kb_document_version v JOIN kb_document d USING(document_id) JOIN kb_p3_sources USING(source_id)
 WHERE v.status='active';
CREATE OR REPLACE VIEW rag_chunks AS
 SELECT c.chunk_id AS langchain_id,c.content,e.embedding,c.metadata ||
 jsonb_build_object('kb_source_id',s.source_id,'kb_document_id',d.document_id,'source_version',v.version,
 'section_kind',c.section_kind,'block_start',c.block_start,'release_gate','published_only') AS langchain_metadata,
 v.title AS source_file,b.model AS embedding_model,c.id AS chunk_ref
 FROM kb_p3_sources s JOIN kb_document d USING(source_id)
 JOIN kb_document_version v USING(document_id) JOIN kb_chunk c USING(document_id,version)
 JOIN kb_embedding e ON e.chunk_ref=c.id JOIN kb_embedding_index b ON b.batch_id=e.batch_id AND b.source_id=s.source_id
 WHERE s.enabled AND b.active AND v.status='active' AND c.metadata->>'release_status'='published';
CREATE OR REPLACE VIEW kb_p4_terms AS
 SELECT c.langchain_id AS chunk_id,t.terms,t.identifiers FROM rag_chunks c JOIN kb_chunk_term t USING(chunk_ref);
COMMENT ON VIEW rag_chunks IS 'B1.1/001 仅展示当前来源、版本、批次内已发布的片段';
-- Dictionary
COMMENT ON TABLE kb_source IS '来源';
COMMENT ON COLUMN kb_source.source_id IS '来源编号';
COMMENT ON COLUMN kb_source.enabled IS '来源是否启用';
COMMENT ON COLUMN kb_source.updated_at IS '更新时间';
COMMENT ON TABLE kb_document IS '文档';
COMMENT ON COLUMN kb_document.document_id IS '稳定文档编号';
COMMENT ON COLUMN kb_document.source_id IS '来源编号';
COMMENT ON COLUMN kb_document.created_at IS '创建时间';
COMMENT ON TABLE kb_document_version IS '文档版本';
COMMENT ON COLUMN kb_document_version.document_id IS '稳定文档编号';
COMMENT ON COLUMN kb_document_version.version IS '文档版本';
COMMENT ON COLUMN kb_document_version.title IS '标题';
COMMENT ON COLUMN kb_document_version.doc_type IS '文档类型';
COMMENT ON COLUMN kb_document_version.content_hash IS '内容摘要';
COMMENT ON COLUMN kb_document_version.status IS '生效或替代或撤回';
COMMENT ON COLUMN kb_document_version.parents IS '父片段映射';
COMMENT ON COLUMN kb_document_version.created_at IS '创建时间';
COMMENT ON TABLE kb_chunk IS '知识块';
COMMENT ON COLUMN kb_chunk.id IS '内部主键';
COMMENT ON COLUMN kb_chunk.chunk_id IS '引用所用稳定片段编号';
COMMENT ON COLUMN kb_chunk.document_id IS '稳定文档编号';
COMMENT ON COLUMN kb_chunk.version IS '文档版本';
COMMENT ON COLUMN kb_chunk.content IS '可展示正文';
COMMENT ON COLUMN kb_chunk.section_kind IS '章节分类';
COMMENT ON COLUMN kb_chunk.block_start IS '原文起点';
COMMENT ON COLUMN kb_chunk.metadata IS '章节与定位扩展属性';
COMMENT ON TABLE kb_embedding_index IS '向量批次';
COMMENT ON COLUMN kb_embedding_index.batch_id IS '向量批次编号';
COMMENT ON COLUMN kb_embedding_index.source_id IS '来源编号';
COMMENT ON COLUMN kb_embedding_index.model IS '模型名';
COMMENT ON COLUMN kb_embedding_index.dimensions IS '向量维度';
COMMENT ON COLUMN kb_embedding_index.fingerprint IS '构建配置与内容指纹';
COMMENT ON COLUMN kb_embedding_index.active IS '当前生效';
COMMENT ON COLUMN kb_embedding_index.created_at IS '创建时间';
COMMENT ON TABLE kb_embedding IS '知识向量';
COMMENT ON COLUMN kb_embedding.batch_id IS '向量批次编号';
COMMENT ON COLUMN kb_embedding.chunk_ref IS '版本内知识块主键';
COMMENT ON COLUMN kb_embedding.embedding IS '语义向量';
COMMENT ON TABLE kb_chunk_term IS '全文词项';
COMMENT ON COLUMN kb_chunk_term.chunk_ref IS '版本内知识块主键';
COMMENT ON COLUMN kb_chunk_term.terms IS '全文索引词';
COMMENT ON COLUMN kb_chunk_term.identifiers IS '精确标识符';
COMMENT ON TABLE kb_asset IS '附件路径';
COMMENT ON COLUMN kb_asset.document_id IS '稳定文档编号';
COMMENT ON COLUMN kb_asset.version IS '文档版本';
COMMENT ON COLUMN kb_asset.asset_key IS '原件或图片摘要';
COMMENT ON COLUMN kb_asset.object_path IS '私有对象键';
COMMENT ON COLUMN kb_asset.position IS '图片位置';
COMMENT ON TABLE kb_ocr_result IS 'OCR分类计数';
COMMENT ON COLUMN kb_ocr_result.document_id IS '稳定文档编号';
COMMENT ON COLUMN kb_ocr_result.version IS '文档版本';
COMMENT ON COLUMN kb_ocr_result.outcome IS '识别分类';
COMMENT ON COLUMN kb_ocr_result.image_count IS '图片数';
COMMENT ON TABLE kb_sync_job IS '同步记录';
COMMENT ON COLUMN kb_sync_job.job_id IS '同步任务编号';
COMMENT ON COLUMN kb_sync_job.batch_id IS '向量批次编号';
COMMENT ON COLUMN kb_sync_job.documents IS '入库文档数';
COMMENT ON COLUMN kb_sync_job.chunks IS '入库知识块数';
COMMENT ON COLUMN kb_sync_job.created_at IS '创建时间';
COMMENT ON TABLE chat_session IS '会话';
COMMENT ON COLUMN chat_session.session_id IS '会话编号';
COMMENT ON COLUMN chat_session.created_at IS '创建时间';
COMMENT ON TABLE chat_message IS '消息标识';
COMMENT ON COLUMN chat_message.message_id IS '消息编号';
COMMENT ON COLUMN chat_message.session_id IS '会话编号';
COMMENT ON COLUMN chat_message.sender IS '发送角色';
COMMENT ON COLUMN chat_message.created_at IS '创建时间';
COMMENT ON TABLE chat_citation IS '引用';
COMMENT ON COLUMN chat_citation.message_id IS '消息编号';
COMMENT ON COLUMN chat_citation.chunk_ref IS '版本内知识块主键';
COMMENT ON TABLE rag_feedback IS '用户反馈';
COMMENT ON COLUMN rag_feedback.answer_id IS '回答编号';
COMMENT ON COLUMN rag_feedback.rating IS '评价';
COMMENT ON COLUMN rag_feedback.updated_at IS '更新时间';
COMMENT ON TABLE rag_retrieval_trace IS '检索统计';
COMMENT ON COLUMN rag_retrieval_trace.trace_id IS '检索跟踪编号';
COMMENT ON COLUMN rag_retrieval_trace.batch_id IS '向量批次编号';
COMMENT ON COLUMN rag_retrieval_trace.result_count IS '候选数';
COMMENT ON COLUMN rag_retrieval_trace.duration_ms IS '耗时毫秒';
COMMENT ON COLUMN rag_retrieval_trace.created_at IS '创建时间';
COMMENT ON TABLE ai_call_usage IS '调用统计';
COMMENT ON COLUMN ai_call_usage.call_id IS '模型调用编号';
COMMENT ON COLUMN ai_call_usage.model IS '模型名';
COMMENT ON COLUMN ai_call_usage.duration_ms IS '耗时毫秒';
COMMENT ON COLUMN ai_call_usage.success IS '是否成功';
COMMENT ON COLUMN ai_call_usage.created_at IS '创建时间';
COMMIT;
