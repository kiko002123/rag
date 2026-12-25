#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
dest="$PWD/backups/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$dest"
docker compose stop worker api objects db
trap 'docker compose up -d --no-build --wait' EXIT
for spec in db:/var/lib/postgresql/data objects:/data; do
  service=${spec%%:*}
  id=$(docker compose ps -aq "$service")
  test -n "$id"
  docker run --rm --volumes-from "$id:ro" --entrypoint tar pgvector/pgvector:0.8.0-pg16 -C "${spec#*:}" -cf - . >"$dest/$service.tar"
done
tar cf "$dest/private.tar" .env private bootstrap.sql
(cd "$dest";sha256sum *.tar >SHA256SUMS)
echo "$dest"
