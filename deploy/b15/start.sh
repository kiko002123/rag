#!/bin/bash
set -eu
cd /opt/aiops-b15
umask 077
mkdir -p private
grep -E '^(AI_PROVIDER|AI_API_KEY|AI_BASE_URL|AI_MODEL|RAG_EMBEDDING_BASE_URL|EMBEDDING_API_KEY|AI_EMBEDDING_DIMENSIONS|AI_EMBEDDING_MODEL)=' /opt/mw/.env >private/settings
grep -E '^(MINIO_ENDPOINT|MINIO_BUCKET|MINIO_ACCESS_KEY|MINIO_SECRET_KEY)=' /opt/mw/.env >>private/settings
cp /opt/mw/.aiops-rag/pgpass private/pgpass
chmod 600 private/*
for mode in demo synthetic; do
 port=${DEMO_PORT:-18094}
 if [ "$mode" = synthetic ]; then port=${SYN_PORT:-18095}; fi
 for kind in api worker; do
  name=aiops-b15-$mode-$kind
  args=(-m app.worker)
  if [ "$kind" = api ]; then args=(-m uvicorn app.b12:app --host 127.0.0.1 --port "$port" --no-access-log --log-level warning); fi
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker run -d --name "$name" --restart unless-stopped --network host --read-only --tmpfs /tmp:size=256m --memory 1500m --pids-limit 128 --cap-drop ALL --security-opt no-new-privileges --user 0:0 \
   -v "$PWD/private:/run/b12:ro" -v "$PWD/site:/site:ro" -v "$PWD/packages:/packages:ro" \
   -w /site -e PYTHONPATH=/site:/packages -e B12_SOURCE=b11-$mode \
   --entrypoint python aiops-b15:1 -B "${args[@]}" >/dev/null
 done
done
sleep 18
for port in ${DEMO_PORT:-18094} ${SYN_PORT:-18095}; do
 curl --retry 6 --retry-connrefused -fsS "http://127.0.0.1:$port/api/auth/status"
done
for mode in demo synthetic; do
 test "$(docker inspect -f '{{.RestartCount}}' aiops-b15-$mode-worker)" = 0
done
