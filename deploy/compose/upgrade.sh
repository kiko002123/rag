#!/bin/bash
set -eu
cd "$(dirname "$0")"
bash backup.sh
old=$(docker inspect -f '{{.Image}}' "$(docker compose ps -q api)")
docker tag "$old" zhixu:rollback
bash install.sh || { bash rollback.sh;exit 1; }
