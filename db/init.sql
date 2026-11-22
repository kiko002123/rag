CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE rag_chunks (
    langchain_id uuid PRIMARY KEY,
    content text NOT NULL,
    embedding vector(512) NOT NULL,
    langchain_metadata jsonb NOT NULL,
    source_file text NOT NULL,
    embedding_model text NOT NULL
);

CREATE INDEX rag_chunks_source_model_idx ON rag_chunks (source_file, embedding_model);
