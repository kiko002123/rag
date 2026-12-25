#!/bin/bash
set -eu
cd "$(dirname "$0")"
if [ "${NO_BUILD:-0}" != 1 ]; then docker build -t "$(sed -n 's/^IMAGE=//p' .env)" -f Dockerfile ../..; fi
docker run --rm -v "$PWD:/work" -w /work "$(sed -n 's/^IMAGE=//p' .env)" prepare.py
docker compose up -d --no-build --wait
docker compose exec -T api python -B -c 'from app.b12 import storage as s
if not s.client.bucket_exists(s.bucket): s.client.make_bucket(s.bucket)'
docker compose exec -T db psql -X -U postgres -d aiops_rag -Atc "SELECT count(*) FROM ws_config WHERE s='b11-demo' AND (bootstrap IS NOT NULL OR EXISTS(SELECT FROM ws_user WHERE role='admin' AND enabled))" | grep -qx 1
bash healthcheck.sh
