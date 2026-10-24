#!/bin/sh
# Called after the original data/task SQL facts, using the existing trusted browser/CA.
set -eu
set +x
test "${DOCKER_HOST:-}" = tcp://docker:2376
test "${DOCKER_TLS_VERIFY:-}" = 1
test "${CI_DEBUG_TRACE:-false}" != true
test "${CI_PROJECT_ID:-}" = 4
project="api-auto-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
old_project="api-browser-$CI_PROJECT_ID-$CI_PIPELINE_ID-$CI_JOB_ID"
app_image="$project-app:${CI_COMMIT_SHORT_SHA:?}"
fixture_image="$project-fixture:$CI_COMMIT_SHORT_SHA"
proxy_image="$project-proxy:$CI_COMMIT_SHORT_SHA"
data_volume="$project-data"
credentials_volume="$project-credentials"
work="$CI_PROJECT_DIR/.cache/appliance-$CI_JOB_ID"
mkdir -p "$work"
compose() { docker compose -p "$project" -f "$work/compose.yaml" -f "$work/ci.yaml" "$@"; }
cleanup() {
  docker rm -f "$project-browser" "$project-entry" >/dev/null 2>&1 || true
  compose down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true
  docker volume rm "$data_volume" "$credentials_volume" >/dev/null 2>&1 || true
  docker image rm "$fixture_image" "$proxy_image" "$app_image" >/dev/null 2>&1 || true
  rm -f "$work/compose.yaml" "$work/ci.yaml"
  rmdir "$work" 2>/dev/null || true
}
diagnose() {
  # Product actions emit only fixed filenames/line numbers; never dump PG/Redis logs.
  compose logs --no-color prepare initialize 2>/dev/null |
    grep -E 'Automatic deployment (refused; source=[a-zA-Z0-9_.:,]+; preserve data; private values suppressed\.|configuration verified; private material suppressed\.)' || true
}
trap 'code=$?; if test "$code" -ne 0; then diagnose; fi; cleanup' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker build --pull -f deploy/appliance.Dockerfile -t "$app_image" .
docker build --build-arg "APP_IMAGE=$app_image" -f deploy/test-appliance.Dockerfile -t "$fixture_image" .
docker build --build-arg "PROXY_IMAGE=${BROWSER_PROXY_IMAGE:?}" -f deploy/test-appliance-proxy.Dockerfile -t "$proxy_image" .
docker volume create "$data_volume" >/dev/null
docker volume create "$credentials_volume" >/dev/null
data_path=$(docker volume inspect --format '{{.Mountpoint}}' "$data_volume")
case "$data_path" in */"$data_volume"/_data) ;; *) exit 1 ;; esac
# Simulate a precreated directory owned by the Dockge operator, under the same two capabilities.
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --user 0:0 -v "$data_volume:/adoption" --entrypoint python "$fixture_image" -c \
  'import os; os.chmod("/adoption",0o700); os.chown("/adoption",1000,1000)'
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --user 0:0 --memory 256m --cpus 1 -v "$credentials_volume:/credentials" "$fixture_image" seed
AUTO_SETUP_CODE=$(docker run --rm --network none --read-only --cap-drop ALL --user 1000:1000 \
  -v "$credentials_volume:/credentials:ro" --entrypoint python "$fixture_image" -c \
  'import json; print(json.load(open("/credentials/appliance.json"))["setup_code"])')
export AUTO_SETUP_CODE
sed -e "s|api-platform/app:RELEASE_TAG|$app_image|g" \
  -e 's|api-platform/postgres:RELEASE_TAG|postgres:17.11-bookworm|g' \
  -e 's|api-platform/redis:RELEASE_TAG|redis:7.4.7-alpine|g' \
  -e "s|\./data|$data_path|g" deploy/dockge/compose.yaml > "$work/compose.yaml"
cat > "$work/ci.yaml" <<'YAML'
services:
  prepare:
    environment:
      API_PUBLIC_ORIGIN: https://api.test:8443
      API_TRUSTED_PROXIES: 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16
      API_SETUP_CODE: ${AUTO_SETUP_CODE:?}
  app:
    ports: !reset []
YAML
compose config --quiet
compose config --format json | docker run --rm --interactive --network none --read-only \
  --cap-drop ALL --user 1000:1000 "$fixture_image" config
checkpoint_program=$(cat ci/appliance-checkpoints.py)
checkpoint() {
  service=$1
  shift
  if compose run --rm --no-deps -T -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST \
    --entrypoint python "$service" -c "$checkpoint_program" "$@"; then
    echo 'Appliance checkpoint unexpectedly returned normally.' >&2
    exit 1
  else
    result=$?
    test "$result" = 137
  fi
}
fingerprint() {
  docker run --rm --network none --read-only --cap-drop ALL --user 0:0 --memory 256m --cpus 1 \
    -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST -v "$data_volume:/data:ro" \
    --entrypoint python "$app_image" -c "$checkpoint_program" fingerprint
}
echo 'Appliance acceptance: empty operator-owned directories; actual hard-exit recovery.'
checkpoint prepare prepare
original_material=$(fingerprint)
printf '%s\n' "$original_material" | grep -Eq '^[0-9a-f]{64}$'
compose up --detach --wait --wait-timeout 240 postgres redis
for stage in DEPENDENCIES_READY MIGRATION_COMMITTED SCHEMA_READY KEYS_COMMITTED KEYS_BOUND SETUP_PENDING; do
  checkpoint initialize initialize "$stage"
  compose run --rm --no-deps -T -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST \
    --entrypoint python initialize -c "$checkpoint_program" check "$stage"
  test "$(fingerprint)" = "$original_material"
done
echo 'Appliance preparation and six initialization hard-exit windows preserved original material.'
compose up --detach --wait --wait-timeout 240
# The actual preparation image retains only its approved capabilities on restart.
compose run --rm --no-deps prepare
if docker run --rm --network none --read-only --user 0:0 --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE -v "$data_volume:/data:ro" \
  -e API_PUBLIC_ORIGIN=https://api.test:8443 \
  -e API_TRUSTED_PROXIES=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16 \
  -e API_FEATURES=data,claims,devices,presence,tasks "$app_image" prepare; then
  echo 'Read-only deployment target unexpectedly accepted.' >&2
  exit 1
fi
test "$(compose ps -q --status running | wc -l | tr -d ' ')" = 3
for service in prepare initialize; do
  test "$(docker inspect --format '{{.State.ExitCode}}' "$(compose ps -aq "$service")")" = 0
done
start_proxy() {
  docker run --detach --name "$project-entry" --network "${project}_edge" --network-alias api.test \
    --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
    --memory 256m --cpus 0.5 --log-driver none -v "${old_project}_tls:/tls:ro" "$proxy_image" >/dev/null
  # Check the real unprivileged/read-only proxy before browser assertions.
  if ! docker exec "$project-entry" nginx -t >/dev/null 2>&1; then
    echo 'Appliance external test HTTPS proxy did not start; private details suppressed.' >&2
    exit 1
  fi
}
start_proxy
browser() {
  docker run --rm --name "$project-browser" --network "${project}_edge" --read-only \
    --tmpfs /tmp --tmpfs /home/node:uid=1000,gid=1000,mode=0700 --shm-size 512m \
    --cap-drop ALL --security-opt no-new-privileges --memory 2g --cpus 1 \
    -e BROWSER_SUITE=appliance -e "AUTO_PHASE=$1" \
    -v "${old_project}_ca:/ca:ro" -v "${old_project}_trust:/etc/ssl/certs:ro" \
    -v "$credentials_volume:/credentials:ro" "$BROWSER_TEST_IMAGE"
}
protocol() {
  docker run --rm --network "${project}_edge" --read-only --tmpfs /tmp --user 1000:1000 \
    --cap-drop ALL --security-opt no-new-privileges --memory 256m --cpus 1 \
    -v "${old_project}_ca:/ca:ro" -v "$credentials_volume:/credentials" "$fixture_image" "$1"
}
verify_sql() {
  app_id=$(compose ps -q app)
  # Stream trusted test code to Python; Docker archive-copy rejects a read-only rootfs.
  docker exec --interactive "$app_id" python -c \
    'import sys; exec(compile(sys.stdin.buffer.read(), "appliance-fixture.py", "exec"))' sql \
    < ci/appliance-fixture.py
}
protocol pending
browser first
protocol verify
app_id=$(compose ps -q app)
test "$(docker inspect --format '{{.Config.User}}' "$app_id")" = 10001:10001
test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$app_id")" = true
verify_sql
checkpoint initialize initialize READY
compose run --rm --no-deps -T -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST \
  --entrypoint python initialize -c "$checkpoint_program" check READY
test "$(fingerprint)" = "$original_material"
echo 'Appliance acceptance: stop/recreate with the same data; no reset, re-key or migration.'
docker rm -f "$project-entry" >/dev/null
compose down --timeout 30
compose up --detach --wait --wait-timeout 180
# Resolve the new application address on the new task-owned edge network.
start_proxy
browser restart
protocol restart
verify_sql
compose stop --timeout 30 app postgres redis
sh ci/port-only-acceptance.sh "$app_image" "$proxy_image" "$credentials_volume" "$old_project" "$fixture_image"
cleanup
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
test -z "$(docker volume ls -q --filter "name=^$data_volume$")"
test -z "$(docker volume ls -q --filter "name=^$credentials_volume$")"
for ref in "$app_image" "$fixture_image" "$proxy_image"; do
  if docker image inspect "$ref" >/dev/null 2>&1; then exit 1; fi
done
echo 'Appliance automatic setup, HTTPS, ordinary role, permanent facts, restart and cleanup passed.'
