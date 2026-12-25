#!/bin/bash
set -eu
cd "$(dirname "$0")"
port=$(sed -n 's/^PORT=//p' .env)
curl -fsS "http://127.0.0.1:${port:-18094}/api/auth/status"
test "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${port:-18094}/api/books")" = 401
docker compose ps
docker compose exec -T worker tesseract --list-langs | grep -q chi_sim
