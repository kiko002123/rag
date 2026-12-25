#!/bin/bash
set -euo pipefail
dir=$(realpath "$1")
cd "$(dirname "$0")"
: "${COMPOSE_PROJECT_NAME:?use a new project name}"
test ! -e .env && test ! -e private || exit 2
(cd "$dir";sha256sum -c SHA256SUMS)
umask 077
tar xf "$dir/private.tar"
sed -i "s/^PORT=.*/PORT=${RESTORE_PORT:-18394}/" .env
docker compose create --no-build db objects
for spec in db:/var/lib/postgresql/data objects:/data; do
  service=${spec%%:*}
  id=$(docker compose ps -aq "$service")
  docker run --rm -i --volumes-from "$id" --entrypoint sh pgvector/pgvector:0.8.0-pg16 -ec 'cd "$1"; test -z "$(ls -A)"; tar xf -' sh "${spec#*:}" <"$dir/$service.tar"
done
docker compose up -d --no-build --wait
bash healthcheck.sh
