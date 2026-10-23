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
unset API_AUTH_JWT_PRIVATE_KEY API_AUTH_JWT_PUBLIC_KEYS API_AUTH_JWT_ACTIVE_KID
unset API_AUTH_JWT_ISSUER API_AUTH_JWT_AUDIENCE API_AUTH_CSRF_KEY API_AUTH_ALLOWED_ORIGINS
if docker compose -f deploy/compose.yaml config --quiet >/dev/null 2>&1; then
  echo 'Compose unexpectedly accepted missing identity settings.' >&2
  exit 1
fi
# Parser-only placeholders; never launch an application with these values.
export API_AUTH_JWT_PRIVATE_KEY='parser-only-invalid-key'
export API_AUTH_JWT_PUBLIC_KEYS='{}'
export API_AUTH_JWT_ACTIVE_KID='parser-only'
export API_AUTH_JWT_ISSUER='parser-only'
export API_AUTH_JWT_AUDIENCE='parser-only'
export API_AUTH_CSRF_KEY='parser-only-invalid-key'
export API_AUTH_ALLOWED_ORIGINS='["https://invalid.example"]'
docker compose -f deploy/compose.yaml config --quiet
echo 'Compose schema and required connection/identity settings validated; no containers started.'

# Validate the real production file without loading secret files or starting services.
unset BACKEND_IMAGE FRONTEND_IMAGE POSTGRES_IMAGE REDIS_IMAGE API_HOSTNAME
if docker compose -f deploy/dockge/manual-compose.yaml config --quiet >/dev/null 2>&1; then
  echo 'Dockge unexpectedly accepted missing release/address settings.' >&2
  exit 1
fi
export BACKEND_IMAGE='api-platform/backend:compose-validation-only'
export FRONTEND_IMAGE='api-platform/frontend:compose-validation-only'
export POSTGRES_IMAGE='api-platform/postgres:compose-validation-only'
export REDIS_IMAGE='api-platform/redis:compose-validation-only'
export API_HOSTNAME='compose-validation.invalid'
docker compose -f deploy/dockge/manual-compose.yaml config --quiet
echo 'Legacy Dockge Compose and required image/address settings validated; no deployment executed.'
docker compose -f deploy/dockge/compose.yaml config --quiet
echo 'Automatic Dockge source Compose schema validated; no services started.'
