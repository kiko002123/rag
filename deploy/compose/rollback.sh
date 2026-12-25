#!/bin/bash
set -eu
cd "$(dirname "$0")"
docker tag zhixu:rollback "$(sed -n 's/^IMAGE=//p' .env)"
docker compose up -d --force-recreate --no-build --wait api worker
bash healthcheck.sh
