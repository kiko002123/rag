#!/bin/bash
set -eu
cd /opt/aiops-b13
umask 077
mkdir -p private
grep -E '^(AI_PROVIDER|AI_API_KEY|AI_BASE_URL|AI_MODEL|RAG_EMBEDDING_BASE_URL|EMBEDDING_API_KEY|AI_EMBEDDING_DIMENSIONS|AI_EMBEDDING_MODEL)=' /opt/mw/.env >private/settings
grep -E '^(MINIO_ENDPOINT|MINIO_BUCKET|MINIO_ACCESS_KEY|MINIO_SECRET_KEY)=' /opt/mw/.env >>private/settings
cp /opt/mw/.aiops-rag/pgpass private/pgpass
chmod 600 private/*
for mode in demo synthetic; do
 port=${DEMO_PORT:-18094}
 if [ "$mode" = synthetic ]; then port=${SYN_PORT:-18095}; fi
 name=aiops-b13-$mode
 docker rm -f "$name" >/dev/null 2>&1 || true
 docker run -d --name "$name" --network host --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --user 0:0 \
  -v "$PWD/private:/run/b12:ro" -v "$PWD/site:/site:ro" -v "$PWD/packages:/packages:ro" \
  -w /site -e PYTHONPATH=/site:/packages -e B12_SOURCE=b11-$mode \
  --entrypoint python aiops-p1-candidate:38b5b78 -B -m uvicorn app.b12:app --host 127.0.0.1 --port "$port" --no-access-log --log-level warning >/dev/null
done
sleep 12
for port in ${DEMO_PORT:-18094} ${SYN_PORT:-18095}; do
 curl -fsS "http://127.0.0.1:$port/api/books" | /usr/libexec/platform-python -c 'import sys,json;x=json.load(sys.stdin);print(len(x["books"]),sum(b["images"] for b in x["books"]))'
done
