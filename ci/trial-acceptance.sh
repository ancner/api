#!/bin/sh
set -eu
test "${DOCKER_HOST:-}" = tcp://docker:2376
test "${DOCKER_TLS_VERIFY:-}" = 1
test "${CI_DEBUG_TRACE:-false}" != true
set +x
umask 077
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
project="api-trial-ci-${CI_PROJECT_ID:?}-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
export TRIAL_PROJECT_NAME="$project"
export TRIAL_BACKEND_IMAGE="$project-backend:${CI_COMMIT_SHORT_SHA:?}"
export TRIAL_FRONTEND_IMAGE="$project-frontend:$CI_COMMIT_SHORT_SHA"
export TRIAL_FIXTURE_IMAGE="$project-fixture:$CI_COMMIT_SHORT_SHA"
export TRIAL_BIND_ADDRESS=127.0.0.1 TRIAL_HOSTNAME=trial.test TRIAL_HTTPS_PORT=8443
export TRIAL_CONFIG_DIR="${CI_PROJECT_DIR:?}/.cache/trial-${CI_JOB_ID}/config"
directory="$CI_PROJECT_DIR/.cache/trial-$CI_JOB_ID"
runtime_file="$directory/runtime.json"
compose() { docker compose -p "$project" -f deploy/trial/compose.yaml "$@"; }
runtime() { docker compose -p "$project" -f "$runtime_file" "$@"; }
cleanup() {
  if test -f "$runtime_file"; then runtime down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true; fi
  for suffix in pg-config redis-config tls nginx credentials cache database; do
    docker volume rm "$project-$suffix" >/dev/null 2>&1 || true
  done
  docker image rm "$TRIAL_FIXTURE_IMAGE" "$TRIAL_BACKEND_IMAGE" "$TRIAL_FRONTEND_IMAGE" >/dev/null 2>&1 || true
  case "$directory" in "$CI_PROJECT_DIR/.cache/trial-$CI_JOB_ID") rm -f "$runtime_file"; rmdir "$directory/config/postgres" "$directory/config/redis" "$directory/config/tls" "$directory/config" "$directory" 2>/dev/null || true ;; *) exit 2 ;; esac
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$TRIAL_CONFIG_DIR/postgres" "$TRIAL_CONFIG_DIR/redis" "$TRIAL_CONFIG_DIR/tls"
docker build --pull -t "$TRIAL_BACKEND_IMAGE" -f deploy/backend.Dockerfile backend
docker build --pull -t "$TRIAL_FRONTEND_IMAGE" -f deploy/frontend.Dockerfile .
docker build --build-arg "BASE=$TRIAL_BACKEND_IMAGE" -t "$TRIAL_FIXTURE_IMAGE" -f - . <<'DOCKERFILE'
ARG BASE
FROM ${BASE}
COPY ci/trial-fixture.py /trial-fixture.py
COPY ci/test_trial_config.py /test_trial_config.py
COPY deploy/trial/nginx.conf /trial-source/nginx.conf
DOCKERFILE
for suffix in pg-config redis-config tls nginx credentials cache; do
  docker volume create --label "com.docker.compose.project=$project" --label "com.docker.compose.volume=$suffix" "$project-$suffix" >/dev/null
done
environment=$(docker run --rm --log-driver none --network none --user 0:0 \
  --read-only --tmpfs /tmp --memory 512m --cpus 1 \
  --cap-drop ALL --cap-add CHOWN --security-opt no-new-privileges \
  -e TRIAL_CI=1 -v "$project-pg-config:/pg" -v "$project-redis-config:/redis" \
  -v "$project-tls:/tls" -v "$project-nginx:/nginx" -v "$project-credentials:/credentials" \
  -v "$project-cache:/cache" --entrypoint python "$TRIAL_FIXTURE_IMAGE" /trial-fixture.py prepare)
eval "$environment"
unset environment
docker run --rm --log-driver none --network none --user 0:0 --cap-drop ALL \
  --read-only --memory 128m --cpus 0.5 \
  -v "$project-nginx:/config" --entrypoint sh "$TRIAL_FRONTEND_IMAGE" \
  -c 'cp /etc/nginx/mime.types /config/mime.types; chmod 444 /config/mime.types'
for variable in TRIAL_PROJECT_NAME TRIAL_BACKEND_IMAGE TRIAL_FRONTEND_IMAGE TRIAL_BIND_ADDRESS TRIAL_HOSTNAME TRIAL_CONFIG_DIR API_DATABASE_URL API_REDIS_URL API_AUTH_JWT_PRIVATE_KEY API_AUTH_CSRF_KEY API_AUTH_ALLOWED_ORIGINS; do
  if (unset "$variable"; docker compose -f deploy/trial/compose.yaml config --quiet) >/dev/null 2>&1; then
    echo 'Trial required-setting rejection failed.' >&2; exit 1
  fi
done
TRIAL_RENDERED=$(API_DATA_ENABLED=false API_DATA_CLAIMS_ENABLED=false compose --profile ops config --format json)
export TRIAL_RENDERED
docker run --rm --log-driver none --network none --read-only --tmpfs /tmp --memory 512m --cpus 1 -e TRIAL_RENDERED --entrypoint python "$TRIAL_FIXTURE_IMAGE" /test_trial_config.py
TRIAL_RENDERED=$(compose --profile ops config --format json)
export TRIAL_RENDERED
docker run --rm --log-driver none --network none --read-only --tmpfs /tmp --memory 512m --cpus 1 -e TRIAL_RENDERED -e TRIAL_CI=1 -e TRIAL_PROJECT_NAME -e TRIAL_FIXTURE_IMAGE --entrypoint python "$TRIAL_FIXTURE_IMAGE" /trial-fixture.py runtime > "$runtime_file"
unset TRIAL_RENDERED
runtime config --quiet
runtime up --detach --wait --wait-timeout 120 postgres redis
runtime run --rm --no-deps ops python /trial-fixture.py ready
runtime run --rm --no-deps ops python -m alembic upgrade head
runtime run --rm --no-deps ops python -m api_platform.bootstrap.register_data_keys
runtime run --rm --no-deps ops python /trial-fixture.py seed
if runtime run --rm --no-deps ops python /trial-fixture.py seed >/dev/null 2>&1; then
  echo 'Trial repeated initialization unexpectedly succeeded.' >&2; exit 1
fi
runtime up --detach --wait --wait-timeout 180 backend frontend
for service in backend frontend; do
  container=$(runtime ps -q "$service")
  test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$container")" = true
done
test "$(runtime exec -T backend id -u)" = 10001
test "$(runtime exec -T frontend id -u)" = 101
test "$(docker inspect --format '{{len .NetworkSettings.Networks}}' "$(runtime ps -q frontend)")" = 1
test "$(docker inspect --format '{{len .NetworkSettings.Networks}}' "$(runtime ps -q backend)")" = 2
if runtime exec -T frontend nc -z -w 2 postgres 5432 >/dev/null 2>&1; then
  echo 'Trial frontend unexpectedly reached the database.' >&2; exit 1
fi
for service in postgres redis backend; do
  container=$(runtime ps -q "$service")
  test "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$container")" = 0
done
runtime run --rm --no-deps ops python /trial-fixture.py probe
runtime stop --timeout 30
# Recreate stopped containers with their original named volumes, then verify
# durable facts BEFORE starting apps; never seed or rewrite persistence evidence.
runtime up --detach --force-recreate --wait --wait-timeout 120 postgres redis
runtime run --rm --no-deps ops python /trial-fixture.py ready-preserved
runtime up --detach --no-deps --force-recreate --wait --wait-timeout 180 backend
runtime up --detach --no-deps --force-recreate --wait --wait-timeout 60 frontend
runtime run --rm --no-deps ops python /trial-fixture.py verify
echo 'Trial preservation restart, original receipt and encrypted payload checks passed.'
runtime stop --timeout 30
sh ci/bundle-acceptance.sh
# Exercise the same cleanup trap on an intentional failure, after all assertions.
if (trap cleanup EXIT; exit 7); then
  echo 'Trial failure cleanup probe unexpectedly succeeded.' >&2; exit 1
fi
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
test ! -f "$runtime_file"
echo 'Trial intentional-failure and success cleanup passed; only disposable job resources removed.'
