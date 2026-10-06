#!/bin/sh
set -eu

# Synthetic values only. Validation does not connect to these services.
unset API_DATABASE_URL API_REDIS_URL
if docker compose -f deploy/compose.yaml config --quiet >/dev/null 2>&1; then
  echo 'Compose unexpectedly accepted missing connection settings.' >&2
  exit 1
fi
export API_DATABASE_URL='postgresql+asyncpg://ci:ci@invalid.example/ci'
if docker compose -f deploy/compose.yaml config --quiet >/dev/null 2>&1; then
  echo 'Compose unexpectedly accepted a missing Redis setting.' >&2
  exit 1
fi
export API_REDIS_URL='redis://invalid.example:6379/15'
docker compose -f deploy/compose.yaml config --quiet
echo 'Compose schema and required connection settings validated; no containers started.'
