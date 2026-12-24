BEGIN;
SET LOCAL lock_timeout='4s';
DO $$ BEGIN IF current_database()<>'aiops_rag' THEN RAISE EXCEPTION 'database'; END IF; END $$;
CREATE TABLE IF NOT EXISTS ws_config(
 s text PRIMARY KEY REFERENCES kb_source(source_id), bootstrap text, flags jsonb NOT NULL DEFAULT '{}', rev int NOT NULL DEFAULT 0);
INSERT INTO ws_config(s) SELECT source_id FROM kb_source WHERE source_id IN ('b11-demo','b11-synthetic') ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS ws_user(
 id uuid PRIMARY KEY, s text NOT NULL REFERENCES ws_config, name text NOT NULL, secret text NOT NULL,
 role text NOT NULL CHECK(role IN ('viewer','editor','admin')), enabled boolean DEFAULT true NOT NULL,
 data jsonb NOT NULL DEFAULT '[[],[]]', revision int NOT NULL DEFAULT 0, UNIQUE(s,name), UNIQUE(s,id));
CREATE TABLE IF NOT EXISTS ws_session(
 token text PRIMARY KEY, s text NOT NULL, uid uuid NOT NULL, expires timestamptz NOT NULL, FOREIGN KEY(s,uid) REFERENCES ws_user(s,id));
CREATE TABLE IF NOT EXISTS ws_invite(
 token text PRIMARY KEY,s text NOT NULL,issuer uuid NOT NULL, role text NOT NULL CHECK(role IN ('viewer','editor')),
 expires timestamptz NOT NULL, FOREIGN KEY(s,issuer) REFERENCES ws_user(s,id));
CREATE TABLE IF NOT EXISTS ws_event(
 s text NOT NULL REFERENCES ws_config,actor uuid,action text NOT NULL,target text,created timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS ws_recent ON ws_event(s,created DESC);
CREATE TABLE IF NOT EXISTS ws_job(
 id uuid PRIMARY KEY,s text NOT NULL,uid uuid NOT NULL,batch uuid NOT NULL,path text NOT NULL,kind text NOT NULL,
 size bigint NOT NULL, digest text, doc text NOT NULL, auto_ok boolean NOT NULL, approved boolean NOT NULL DEFAULT false,
 state text NOT NULL DEFAULT 'waiting',reason text DEFAULT '',stats jsonb DEFAULT '{}',preview text DEFAULT '',
 attempts int NOT NULL DEFAULT 0, created timestamptz DEFAULT now(),updated timestamptz DEFAULT now(),
 FOREIGN KEY(s,uid) REFERENCES ws_user(s,id), UNIQUE(batch,path));
CREATE INDEX IF NOT EXISTS ws_queue ON ws_job(s,state,created);
GRANT SELECT,UPDATE ON ws_config TO aiops_rag_app;
GRANT SELECT,INSERT,UPDATE ON ws_user,ws_job TO aiops_rag_app;
GRANT SELECT,INSERT,DELETE ON ws_session,ws_invite TO aiops_rag_app;
GRANT SELECT,INSERT ON ws_event TO aiops_rag_app;
COMMIT;
