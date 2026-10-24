#!/bin/sh
# Original reloaded release images only; one isolated fresh database per commit window.
set -eu
set -o pipefail
set +x
test "${CI:-}" = true && test "${CI_PROJECT_ID:-}" = 4
test "${DOCKER_HOST:-}" = tcp://docker:2376 && test "${DOCKER_TLS_VERIFY:-}" = 1
base=$1
source_yaml=$2
work=$3
credentials=$4
fixture="${APPLIANCE_FIXTURE_IMAGE:?}"
proxy="${APPLIANCE_PROXY_IMAGE:?}"
project=
override="$work/fault.yaml"
compose() { docker compose -p "$project" --project-directory "$data_path" -f "$source_yaml" -f "$override" "$@"; }
cleanup() {
  if test -n "$project"; then
    docker rm -f "$project-entry" >/dev/null 2>&1 || true
    compose down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true
    docker volume rm "$project-data" >/dev/null 2>&1 || true
  fi
  rm -f "$override"
}
trap 'result=$?; cleanup; exit "$result"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
program=$(cat ci/automatic-code-checkpoint.py)
for phase in BEFORE_COMMIT AFTER_COMMIT BEFORE_DELETE AFTER_DELETE; do
  project="$base-fault-$(printf '%s' "$phase" | tr 'A-Z_' 'a-z-')"
  docker volume create --label "com.docker.compose.project=$project" "$project-data" >/dev/null
  data_path=$(docker volume inspect --format '{{.Mountpoint}}' "$project-data")
  case "$data_path" in */"$project-data"/_data) ;; *) exit 1 ;; esac
  docker run --rm --pull never --network none --read-only --cap-drop ALL \
    --cap-add CHOWN --cap-add DAC_OVERRIDE --user 0:0 --memory 256m --cpus 1 \
    -v "$project-data:/adoption" --entrypoint python "$fixture" -c \
    'import os; os.mkdir("/adoption/data",0o700); os.chown("/adoption/data",1000,1000)'
  cat > "$override" <<'YAML'
services:
  app:
    ports: !reset []
YAML
  compose up --detach --wait --wait-timeout 240
  docker logs "$(compose ps -aq prepare)" 2>&1 |
    docker run --rm --interactive --pull never --network none --read-only --tmpfs /tmp \
      --user 1000:1000 --cap-drop ALL -v "$credentials:/credentials" "$fixture" capture-code
  app=$(compose ps -q app)
  if docker run --rm --pull never --network none --read-only --cap-drop ALL --user 1000:1000 \
      -v "$credentials:/credentials:ro" --entrypoint python "$fixture" -c \
      'import sys; sys.stdout.buffer.write(open("/credentials/appliance.json","rb").read())' |
      docker exec --interactive -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST "$app" python -c "$program" crash "$phase"; then
    echo 'Automatic administrator fault unexpectedly completed.' >&2
    exit 1
  else
    test "$?" = 137
  fi
  docker exec -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST "$app" python -c "$program" check "$phase"
  compose down --timeout 30
  compose up --detach --wait --wait-timeout 240
  docker logs "$(compose ps -aq prepare)" 2>&1 |
    docker run --rm --interactive --pull never --network none --read-only --tmpfs /tmp \
      --user 1000:1000 --cap-drop ALL -v "$credentials:/credentials" "$fixture" no-code-log
  docker run --detach --pull never --name "$project-entry" --network "${project}_edge" \
    --network-alias api.test --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges --memory 256m --cpus 0.5 --log-driver none \
    -v "$base-tls:/tls:ro" "$proxy" >/dev/null
  action=delivered-verify
  if test "$phase" = BEFORE_COMMIT; then action=delivered-first; fi
  docker run --rm --pull never --network "${project}_edge" --read-only --tmpfs /tmp \
    --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges --memory 256m --cpus 1 \
    -v "$base-ca:/ca:ro" -v "$credentials:/credentials" "$fixture" "$action"
  docker exec --interactive "$(compose ps -q app)" python -c \
    'import sys; exec(compile(sys.stdin.buffer.read(), "appliance-fixture.py", "exec"))' sql < ci/appliance-fixture.py
  cleanup
  test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
  test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
  test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
  echo "Automatic administrator real commit, recovery, cleanup and permanent facts passed: $phase"
done
trap - EXIT
