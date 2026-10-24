#!/bin/sh
# Additional isolated format2 deployment; the original format1 acceptance is retained.
set -eu
set -o pipefail
set +x
test "${CI:-}" = true && test "${CI_PROJECT_ID:-}" = 4
test "${DOCKER_HOST:-}" = tcp://docker:2376 && test "${DOCKER_TLS_VERIFY:-}" = 1
app_image=$1
proxy_image=$2
credentials=$3
original=$4
fixture_image=$5
project="api-port-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
volume="$project-data"
work="${CI_PROJECT_DIR:?}/.cache/port-only-$CI_JOB_ID"
mkdir -p "$work"
compose() { docker compose -p "$project" -f "$work/compose.yaml" -f "$work/ci.yaml" "$@"; }
cleanup() {
  docker rm -f "$project-browser" "$project-entry" >/dev/null 2>&1 || true
  compose down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
  rm -f "$work/compose.yaml" "$work/ci.yaml"
  rmdir "$work" 2>/dev/null || true
}
trap 'result=$?; cleanup; exit "$result"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker volume create "$volume" >/dev/null
data_path=$(docker volume inspect --format '{{.Mountpoint}}' "$volume")
case "$data_path" in */"$volume"/_data) ;; *) exit 1 ;; esac
sed -e '/API_PUBLIC_ORIGIN:/d' -e '/API_TRUSTED_PROXIES:/d' \
  -e "s|api-platform/app:RELEASE_TAG|$app_image|g" \
  -e 's|api-platform/postgres:RELEASE_TAG|postgres:17.11-bookworm|g' \
  -e 's|api-platform/redis:RELEASE_TAG|redis:7.4.7-alpine|g' \
  -e "s|\./data|$data_path|g" deploy/dockge/compose.yaml > "$work/compose.yaml"
cat > "$work/ci.yaml" <<'YAML'
services:
  app:
    ports: !reset []
YAML
compose config --quiet
compose up --detach --wait --wait-timeout 240
capture() {
  docker logs "$(compose ps -aq prepare)" 2>&1 |
    docker run --rm --interactive --pull never --network none --read-only --tmpfs /tmp \
      --user 1000:1000 --cap-drop ALL -v "$credentials:/credentials" "$fixture_image" "$1"
}
capture capture-code
proxy() {
  docker run --detach --name "$project-entry" --network "${project}_edge" --network-alias api.test \
    --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
    --memory 256m --cpus 0.5 --log-driver none -v "${original}_tls:/tls:ro" "$proxy_image" >/dev/null
  docker exec "$project-entry" nginx -t >/dev/null 2>&1
}
browser() {
  docker run --rm --name "$project-browser" --network "${project}_edge" --read-only \
    --tmpfs /tmp --tmpfs /home/node:uid=1000,gid=1000,mode=0700 --shm-size 512m \
    --cap-drop ALL --security-opt no-new-privileges --memory 2g --cpus 1 \
    -e BROWSER_SUITE=port_only -e "AUTO_PHASE=$1" \
    -v "${original}_ca:/ca:ro" -v "${original}_trust:/etc/ssl/certs:ro" \
    -v "$credentials:/credentials:ro" "${BROWSER_TEST_IMAGE:?}"
}
protocol() {
  docker run --rm --network "${project}_edge" --read-only --tmpfs /tmp --user 1000:1000 \
    --cap-drop ALL --security-opt no-new-privileges --memory 256m --cpus 1 \
    -v "${original}_ca:/ca:ro" -v "$credentials:/credentials" "$fixture_image" "$1"
}
verify_sql() {
  docker exec --interactive "$(compose ps -q app)" python -c \
    'import sys; exec(compile(sys.stdin.buffer.read(), "appliance-fixture.py", "exec"))' sql \
    < ci/appliance-fixture.py
}
proxy
browser first
protocol shared-verify
verify_sql
docker rm -f "$project-entry" >/dev/null
compose down --timeout 30
compose up --detach --wait --wait-timeout 180
capture no-code-log
proxy
browser restart
protocol shared-restart
verify_sql
echo 'Port-only format2 actual HTTP shared authentication, HTTPS isolation and same-directory restart passed.'
cleanup
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
test -z "$(docker volume ls -q --filter "name=^$volume$")"
echo 'Port-only disposable containers, networks and data volume cleanup passed.'
