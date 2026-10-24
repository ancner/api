#!/bin/sh
# Exact delivered YAML and reloaded images; no build/pull or product-side tooling.
set -eu
set -o pipefail
set +x
test "${CI:-}" = true && test "${CI_PROJECT_ID:-}" = 4
test "${DOCKER_HOST:-}" = tcp://docker:2376 && test "${DOCKER_TLS_VERIFY:-}" = 1
project="api-auto-delivery-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
data_volume="$project-data"
credentials_volume="$project-credentials"
fixture_image="${APPLIANCE_FIXTURE_IMAGE:?}"
proxy_image="${APPLIANCE_PROXY_IMAGE:?}"
work="${CI_PROJECT_DIR:?}/.cache/appliance-delivery-$CI_JOB_ID"
source_yaml="$work/compose.yaml"
test -f "$source_yaml" && test ! -e "$work/ci.yaml"
if grep -Eq 'API_PUBLIC_ORIGIN|API_TRUSTED_PROXIES|API_SETUP_CODE' "$source_yaml"; then
  echo 'Delivered port-only YAML unexpectedly contains legacy network inputs.' >&2
  exit 1
fi
docker volume create --label "com.docker.compose.project=$project" "$data_volume" >/dev/null
for suffix in tls ca; do
  docker volume create --label "com.docker.compose.project=$project" "$project-$suffix" >/dev/null
done
data_path=$(docker volume inspect --format '{{.Mountpoint}}' "$data_volume")
case "$data_path" in */"$data_volume"/_data) ;; *) exit 1 ;; esac
compose() {
  docker compose -p "$project" --project-directory "$data_path" \
    -f "$source_yaml" -f "$work/ci.yaml" "$@"
}
cleanup() {
  docker rm -f "$project-entry" >/dev/null 2>&1 || true
  compose down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true
  for suffix in data tls ca; do docker volume rm "$project-$suffix" >/dev/null 2>&1 || true; done
  rm -f "$work/ci.yaml"
}
trap 'result=$?; cleanup; exit "$result"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --user 0:0 --memory 256m --cpus 1 \
  -v "$data_volume:/adoption" --entrypoint python "$fixture_image" -c \
  'import os; os.mkdir("/adoption/data",0o700); os.chown("/adoption/data",1000,1000)'
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --user 0:0 --memory 256m --cpus 1 \
  -e CI -e CI_PROJECT_ID -v "$project-tls:/tls" -v "$project-ca:/ca" "$fixture_image" tls
cat > "$work/ci.yaml" <<'YAML'
services:
  app:
    ports: !reset []
YAML
compose config --quiet
compose config --format json | docker run --rm --interactive --pull never --network none \
  --read-only --cap-drop ALL --user 1000:1000 "$fixture_image" config
compose up --detach --wait --wait-timeout 240
test "$(compose ps -q --status running | wc -l | tr -d ' ')" = 3
for service in prepare initialize; do
  test "$(docker inspect --format '{{.State.ExitCode}}' "$(compose ps -aq "$service")")" = 0
done
capture() {
  docker logs "$(compose ps -aq prepare)" 2>&1 |
    docker run --rm --interactive --pull never --network none --read-only --tmpfs /tmp \
      --user 1000:1000 --cap-drop ALL -v "$credentials_volume:/credentials" "$fixture_image" "$1"
}
capture capture-code
proxy() {
  docker run --detach --pull never --name "$project-entry" --network "${project}_edge" \
    --network-alias api.test --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges --memory 256m --cpus 0.5 --log-driver none \
    -v "$project-tls:/tls:ro" "$proxy_image" >/dev/null
  docker exec "$project-entry" nginx -t >/dev/null 2>&1
}
protocol() {
  docker run --rm --pull never --network "${project}_edge" --read-only --tmpfs /tmp \
    --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges --memory 256m --cpus 1 \
    -v "$project-ca:/ca:ro" -v "$credentials_volume:/credentials" "$fixture_image" "$1"
}
sql() {
  app_id=$(compose ps -q app)
  test "$(docker inspect --format '{{.Config.User}}' "$app_id")" = 10001:10001
  test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$app_id")" = true
  docker exec --interactive "$app_id" python -c \
    'import sys; exec(compile(sys.stdin.buffer.read(), "appliance-fixture.py", "exec"))' sql \
    < ci/appliance-fixture.py
}
proxy
protocol pending
protocol delivered-first
protocol restart
sql
docker rm -f "$project-entry" >/dev/null
compose down --timeout 30
compose up --detach --wait --wait-timeout 240
capture no-code-log
proxy
protocol delivered-restart
protocol restart
sql
sh ci/automatic-code-faults.sh "$project" "$source_yaml" "$work" "$credentials_volume"
cleanup
trap - EXIT
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
for suffix in data tls ca; do test -z "$(docker volume ls -q --filter "name=^$project-$suffix$")"; done
echo 'Appliance delivered port-only YAML, HTTP/HTTPS offline setup, ordinary SQL, original receipt and restart passed.'
