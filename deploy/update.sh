#!/usr/bin/env bash
# Обновление прода: свежий main, пересборка, миграции, перезапуск.
# Запуск на сервере из корня репозитория: ./deploy/update.sh
set -euo pipefail
cd "$(dirname "$0")/.."

git pull --ff-only
docker compose -f deploy/docker-compose.prod.yml --env-file .env up -d --build --remove-orphans
docker image prune -f >/dev/null
docker compose -f deploy/docker-compose.prod.yml --env-file .env ps
