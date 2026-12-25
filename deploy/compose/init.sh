#!/bin/bash
set -eu
test -r /bootstrap.sql || exit 1
psql -X -v ON_ERROR_STOP=1 -U postgres -d aiops_rag <<'SQL'
\getenv pw APP_PASS
CREATE ROLE aiops_rag_app LOGIN NOINHERIT PASSWORD :'pw';
\i /schema/001_aiops.sql
\i /schema/002_app.sql
\i /schema/003_reader.sql
\i /schema/004_edition.sql
INSERT INTO kb_source(source_id,enabled) VALUES('b11-demo',true);
\i /schema/005_workspace.sql
\i /bootstrap.sql
SQL
