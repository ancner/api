#!/bin/sh
# Extends trial_acceptance after its complete original assertions; no new runner privileges.
set -eu
set +x
umask 077
test "${CI:-}" = true
test "${CI_PROJECT_ID:-}" = 4
test "${CI_SERVER_HOST:-}" = git.anid.cn
test "${DOCKER_HOST:-}" = tcp://docker:2376
test "${DOCKER_TLS_VERIFY:-}" = 1
test "${CI_DEBUG_TRACE:-false}" != true
project="api-bundle-ci-$CI_PIPELINE_ID-$CI_JOB_ID"
export BUNDLE_PROJECT="$project" BUNDLE_CI_CONFIG_VOLUME="$project-configuration"
export CI CI_PROJECT_ID CI_SERVER_HOST
version="sha-${CI_COMMIT_SHA:?}-p$CI_PIPELINE_ID-j$CI_JOB_ID"
backend="api-platform/backend:$version"
frontend="api-platform/frontend:$version"
fixture="$project-fixture:$CI_COMMIT_SHORT_SHA"
directory="$CI_PROJECT_DIR/.cache/bundle-$CI_JOB_ID"
test ! -e "$directory"
mkdir -p "$directory"
file="$directory/compose.json"
compose() { docker compose -p "$project" -f "$file" "$@"; }
cleanup() {
  result=$?
  trap - EXIT
  docker rm -f "$project-http-probe" >/dev/null 2>&1 || true
  if test -s "$file"; then compose down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || result=1; fi
  for suffix in configuration tools credentials cache database; do
    docker volume rm "$project-$suffix" >/dev/null 2>&1 || true
  done
  docker image rm "$fixture" "$backend" "$frontend" "api-platform/postgres:$version" "api-platform/redis:$version" >/dev/null 2>&1 || true
  for ref in "$fixture" "$backend" "$frontend" "api-platform/postgres:$version" "api-platform/redis:$version"; do
    if docker image inspect "$ref" >/dev/null 2>&1; then result=1; fi
  done
  rm -f "$file" "$directory/recovery-diagnostic"
  rmdir "$directory" 2>/dev/null || true
  for kind in container volume network; do
    case "$kind" in
      container) remaining=$(docker ps -aq --filter "label=com.docker.compose.project=$project") ;;
      volume) remaining=$(docker volume ls -q --filter "label=com.docker.compose.project=$project") ;;
      network) remaining=$(docker network ls -q --filter "label=com.docker.compose.project=$project") ;;
    esac
    test -z "$remaining" || result=1
  done
  echo 'Bundle disposable resource cleanup checked.'
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker tag "${TRIAL_BACKEND_IMAGE:?}" "$backend"
docker tag "${TRIAL_FRONTEND_IMAGE:?}" "$frontend"
docker tag postgres:17.11-bookworm "api-platform/postgres:$version"
docker tag redis:7.4.7-alpine "api-platform/redis:$version"
backend_id=$(docker image inspect --format '{{.Id}}' "$backend")
frontend_id=$(docker image inspect --format '{{.Id}}' "$frontend")
postgres_id=$(docker image inspect --format '{{.Id}}' postgres:17.11-bookworm)
redis_id=$(docker image inspect --format '{{.Id}}' redis:7.4.7-alpine)
BUNDLE_RELEASE=$(printf '{"source_commit":"%s","version":"%s","platform":"linux/amd64","images":{"backend":{"tag":"%s","image_id":"%s"},"frontend":{"tag":"%s","image_id":"%s"},"postgres":{"tag":"%s","image_id":"%s"},"redis":{"tag":"%s","image_id":"%s"}}}' "$CI_COMMIT_SHA" "$version" "$backend" "$backend_id" "$frontend" "$frontend_id" "api-platform/postgres:$version" "$postgres_id" "api-platform/redis:$version" "$redis_id")
export BUNDLE_RELEASE
docker build --build-arg "BASE=$backend" --build-arg "FRONTEND=$frontend" \
  -t "$fixture" -f - . <<'DOCKERFILE'
ARG BASE
ARG FRONTEND
FROM ${FRONTEND} AS nginx
FROM ${BASE}
COPY deploy/bundle /bundle
COPY --from=nginx /etc/nginx/mime.types /bundle/mime.types
COPY ci/bundle-fixture.py /bundle-fixture.py
COPY ci/bundle-recovery-probe.py /bundle-recovery-probe.py
COPY ci/trial-fixture.py /trial-fixture.py
COPY ci/test_bundle_config.py /ci/test_bundle_config.py
COPY ci/test_bundle_cli.py /ci/test_bundle_cli.py
DOCKERFILE
for suffix in configuration tools credentials cache; do
  docker volume create --label "com.docker.compose.project=$project" \
    --label "com.docker.compose.volume=$suffix" "$project-$suffix" >/dev/null
done
# All checks execute in Linux, including multi-UID/filesystem and shell lifecycle.
docker run --rm --pull never --log-driver none --network none --read-only --tmpfs /tmp \
  --user 0:0 --memory 512m --cpus 1 --entrypoint python "$fixture" \
  -m unittest discover -s /ci -p 'test_bundle*.py'
docker run --rm --pull never --log-driver none --network none --read-only --tmpfs /tmp \
  --entrypoint sh "$fixture" -n /bundle/apictl
tool() {
  docker run --rm --pull never --log-driver none --network none --read-only --tmpfs /tmp \
    --user 0:0 --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE \
    --security-opt no-new-privileges --memory 512m --cpus 1 \
    -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST -e BUNDLE_PROJECT -e BUNDLE_CI_CONFIG_VOLUME \
    -e BUNDLE_RELEASE -v "$project-configuration:/state" -v "$project-tools:/tools" \
    -v "$project-cache:/cache" -v "$TRIAL_PROJECT_NAME-tls:/input:ro" \
    -v "$project-credentials:/credentials" \
    -v "$TRIAL_PROJECT_NAME-credentials:/input-credentials:ro" \
    --entrypoint python "$fixture" /bundle-fixture.py "$@"
}
tool prepare > "$file"
unset BUNDLE_RELEASE
compose config --quiet
tool preserve
# CI's original synthetic account/receipt is mounted only in its short-lived fixture,
# never included in normal bundle Compose, configuration, image or release artifacts.
compose up -d --no-deps --wait --wait-timeout 120 postgres redis
compose run --rm --no-deps -T ops ready
compose run --rm --no-deps -T ops empty
compose run --rm --no-deps -T ops migrate
compose run --rm --no-deps -T ops bind-data
compose run --rm --no-deps -T ops bind-task
# Reuse the existing initializer in a CI-only fixture image, not a production default user.
fixture_client() {
  docker run --rm --pull never --log-driver none --read-only --tmpfs /tmp --user 10001:10001 \
    --cap-drop ALL --security-opt no-new-privileges --memory 512m --cpus 1 \
    --network "$project-data" -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST -e BUNDLE_PROJECT \
    --mount "type=volume,source=$project-configuration,target=/run/bundle,volume-subpath=app,readonly" \
    -v "$project-credentials:/ci/credentials" -v "$TRIAL_PROJECT_NAME-tls:/ci/tls:ro" \
    --entrypoint python "$fixture" /bundle-fixture.py "$@"
}
fixture_client seed
if fixture_client seed >/dev/null 2>&1; then echo 'Bundle repeated admin initialization succeeded unexpectedly.' >&2; exit 1; fi
if compose run --rm --no-deps -T ops empty >/dev/null 2>&1; then echo 'Bundle nonempty target accepted unexpectedly.' >&2; exit 1; fi
tool mark-ready
compose up -d --wait --wait-timeout 180 backend frontend
compose run --rm --no-deps -T ops https
# The HTTP probe must also reach the edge network; data and frontend stay separate.
client_container="$project-http-probe"
http_client() {
docker create --name "$client_container" --pull never --log-driver none --read-only \
  --tmpfs /tmp --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges \
  --network "$project-data" --memory 512m --cpus 1 \
  --label "com.docker.compose.project=$project" -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST -e BUNDLE_PROJECT \
  --mount "type=volume,source=$project-configuration,target=/run/bundle,volume-subpath=app,readonly" \
  -v "$project-credentials:/ci/credentials" -v "$TRIAL_PROJECT_NAME-tls:/ci/tls:ro" \
  --entrypoint python "$fixture" /bundle-fixture.py "$1" >/dev/null
docker network connect "$project-edge" "$client_container"
docker start -a "$client_container"
test "$(docker inspect --format '{{.State.ExitCode}}' "$client_container")" = 0
docker rm "$client_container" >/dev/null
}
http_client probe
compose stop --timeout 30
compose up -d --force-recreate --wait --wait-timeout 120 postgres redis
fixture_client ready-preserved
compose up -d --no-deps --force-recreate --wait --wait-timeout 180 backend frontend
compose run --rm --no-deps -T ops https
http_client verify
tool preserve
echo 'Bundle explicit provisioning, authenticated HTTPS, permanent receipt and retained-volume restart passed.'

# Exercise exact PG-only maintenance commands early, after every original assertion.
# Suppress raw stderr: fixed enums/booleans diagnose failures without disclosing values.
maintenance() {
  phase=$1
  shift
  if compose "$@" >/dev/null 2> "$directory/recovery-diagnostic"; then
    echo "Bundle maintenance command passed: $phase"
  else
    BUNDLE_DIAGNOSTIC_PHASE=$phase docker run --rm -i --pull never --network none \
      --read-only --log-driver none -e BUNDLE_DIAGNOSTIC_PHASE --entrypoint python "$fixture" -c \
      'import os,sys,runpy,json; lib=runpy.run_path("/bundle-recovery-probe.py",run_name="library"); print("Bundle recovery fixed diagnostic: "+json.dumps(lib["fixed_diagnostic"](os.environ["BUNDLE_DIAGNOSTIC_PHASE"],1,sys.stdin.buffer.read())))' \
      < "$directory/recovery-diagnostic"
    exit 1
  fi
  rm -f "$directory/recovery-diagnostic"
}
maintenance source-stop stop --timeout 30
maintenance source-postgres up -d --no-deps postgres
pg_container=$(compose ps -a -q postgres)
test -n "$pg_container"
if test "$(docker inspect --format '{{.Image}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$pg_container")" != "$postgres_id $project postgres"; then
  echo 'Bundle PG identity rejected before maintenance start.' >&2
  docker inspect --format 'Bundle PG identity metadata: image={{.Image}} project={{index .Config.Labels "com.docker.compose.project"}} service={{index .Config.Labels "com.docker.compose.service"}}' "$pg_container" >&2
  printf 'Bundle PG expected metadata: image=%s project=%s service=postgres\n' "$postgres_id" "$project" >&2
  exit 1
fi
docker start "$pg_container" >/dev/null
attempt=0
while test "$(docker inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}} {{.Image}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$pg_container")" != "running healthy $postgres_id $project postgres"; do
  attempt=$((attempt + 1))
  if test "$attempt" -ge 120; then
    docker inspect --format 'Bundle PG health deadline: running={{.State.Running}} exit_code={{.State.ExitCode}} oom={{.State.OOMKilled}} health={{if .State.Health}}{{.State.Health.Status}}{{end}}' "$pg_container" >&2
    exit 1
  fi
  sleep 1
done
echo 'Bundle exact PG container image, project and health verified.'
test "$(docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Label "com.docker.compose.service"}}')" = postgres
maintenance operation run --rm --no-deps -T ops snapshot
maintenance database.dump exec -T postgres sh -ec \
  'export PGPASSWORD="$(cat /run/bundle/password)"; exec pg_dump -h 127.0.0.1 -U bundle -d bundle -Fc --no-owner --no-privileges'
maintenance roles.sql exec -T postgres sh -ec \
  'export PGPASSWORD="$(cat /run/bundle/password)"; exec pg_dumpall -h 127.0.0.1 -U bundle --roles-only --no-role-passwords'
echo 'Bundle stopped PG-only snapshot, dump and role metadata maintenance checks passed.'
