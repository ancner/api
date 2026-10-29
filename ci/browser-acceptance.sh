#!/bin/sh
set -eu
test "${DOCKER_HOST:-}" = tcp://docker:2376
test "${DOCKER_TLS_VERIFY:-}" = 1
test "${CI_DEBUG_TRACE:-false}" != true
set +x
export BROWSER_SUITE="${BROWSER_SUITE:-identity}"
case "$BROWSER_SUITE" in identity|data) ;; *) exit 2 ;; esac
# Follow-up suites appended after the data suite. Each one is switched on here once its
# script and fixture have been rewritten for the current interface. Override with
# BROWSER_STAGES="" (none) or a subset to narrow a run (see PROJECT_STATUS.md).
BROWSER_STAGES="${BROWSER_STAGES-claims devices presence tasks}"
stage_enabled() { case " $BROWSER_STAGES " in *" $1 "*) return 0 ;; esac; return 1; }
fixture() {
  fixture_user=10001:10001
  if [ "$1" = prepare ]; then fixture_user=0:0; fi
  if [ "$BROWSER_SUITE" = data ]; then
    compose run --rm --no-deps --user "$fixture_user" --entrypoint python fixture /data-browser-fixture.py "$@"
  else
    compose run --rm --no-deps --user "$fixture_user" fixture "$@"
  fi
}
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
project="api-browser-${CI_PROJECT_ID:?}-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
export BROWSER_BACKEND_IMAGE="$project-backend:${CI_COMMIT_SHORT_SHA:?}"
export BROWSER_FRONTEND_IMAGE="$project-frontend:$CI_COMMIT_SHORT_SHA"
export BROWSER_PROXY_IMAGE="$project-proxy:$CI_COMMIT_SHORT_SHA"
export BROWSER_TEST_IMAGE="$project-tests:$CI_COMMIT_SHORT_SHA"
base_image="$project-base-backend:$CI_COMMIT_SHORT_SHA"
resource_directory="$CI_PROJECT_DIR/.cache/browser-resources-$CI_JOB_ID"
compose() { docker compose -p "$project" -f ci/browser-compose.yaml "$@"; }
cleanup() {
  compose down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true
  docker image rm "$BROWSER_BACKEND_IMAGE" "$BROWSER_FRONTEND_IMAGE" "$BROWSER_PROXY_IMAGE" "$BROWSER_TEST_IMAGE" "$base_image" >/dev/null 2>&1 || true
  rm -f "$resource_directory/chrome-headless-shell-linux64.zip"
  rmdir "$resource_directory" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
compose config --quiet
docker build --pull -t "$base_image" -f deploy/backend.Dockerfile backend
docker build --build-arg "BACKEND_IMAGE=$base_image" -t "$BROWSER_BACKEND_IMAGE" -f deploy/test-browser-backend.Dockerfile .
docker build --pull -t "$BROWSER_FRONTEND_IMAGE" -f deploy/frontend.Dockerfile .
docker build --pull -t "$BROWSER_PROXY_IMAGE" -f deploy/test-browser-proxy.Dockerfile .
mkdir -p "$resource_directory"
echo 'Downloading pinned private browser resource; authentication is not printed.'
docker run --rm -i --log-driver none --read-only --tmpfs /tmp:size=192m \
  --memory 512m --cpus 1 --cap-drop ALL --security-opt no-new-privileges \
  -e CI_API_V4_URL -e CI_PROJECT_ID -e CI_JOB_TOKEN --entrypoint python \
  "$BROWSER_BACKEND_IMAGE" /browser-resource-download.py < ci/browser-resources.json \
  > "$resource_directory/chrome-headless-shell-linux64.zip"
docker build --pull --build-context "browser-assets=$resource_directory" \
  -t "$BROWSER_TEST_IMAGE" -f deploy/test-browser.Dockerfile .
fixture prepare
compose up --detach --wait --wait-timeout 120 postgres redis
fixture initialize
compose run --rm --no-deps trust
compose up --detach --wait --wait-timeout 180 backend frontend
# Test startup configuration before serving requests; no native request logs enabled.
compose run --rm --no-deps entry nginx -t
compose up --detach --wait --wait-timeout 60 entry
if [ "$BROWSER_SUITE" = data ]; then
  test "$(compose ps --status running -q backend | wc -l | tr -d ' ')" = 1
  for service in backend postgres redis; do
    container_id=$(compose ps -q "$service")
    test "$(docker inspect --format '{{.HostConfig.Memory}}' "$container_id")" = 536870912
    test "$(docker inspect --format '{{.HostConfig.NanoCpus}}' "$container_id")" = 1000000000
  done
  echo 'Data measurement runtime validated: one backend container; backend/PostgreSQL/Redis each 1 CPU and 512 MiB.'
fi
# Browser requests only four fixed fault actions through its private /tmp.
# The job CLI retains all Docker access; no socket or controller is exposed to tests.
browser_name="$project-browser"
if [ "$BROWSER_SUITE" = data ]; then
  compose run --rm --no-deps --name "$browser_name" browser
else
compose run --rm --no-deps --name "$browser_name" browser &
browser_pid=$!
fault_step=0
last_fault=''
while kill -0 "$browser_pid" 2>/dev/null; do
  # Container teardown can make exec fail with a diagnostic on stdout.
  # Only a successful read may supply a control action; never parse failed output.
  if fault=$(docker exec "$browser_name" cat /tmp/browser-fault-request 2>/dev/null); then
    :
  else
    fault=''
  fi
  if [ -n "$fault" ] && [ "$fault" != "$last_fault" ]; then
    case "$fault_step:$fault" in
      0:redis-down) compose stop --timeout 5 redis >/dev/null; fault_step=1 ;;
      1:redis-up) compose up --detach --no-deps --wait --wait-timeout 30 redis >/dev/null; fault_step=2 ;;
      2:postgres-down) compose stop --timeout 5 postgres >/dev/null; fault_step=3 ;;
      3:postgres-up) compose up --detach --no-deps --wait --wait-timeout 30 postgres >/dev/null; fault_step=4 ;;
      *) echo 'Rejected invalid browser fault action.' >&2; exit 1 ;;
    esac
    docker exec "$browser_name" node -e \
      'require("node:fs").writeFileSync("/tmp/browser-fault-ack", process.argv[1])' "$fault"
    last_fault=$fault
    echo "Disposable dependency action completed: $fault"
  fi
  sleep 1
done
wait "$browser_pid"
test "$fault_step" = 4
fi
fixture verify
if [ "$BROWSER_SUITE" = data ]; then
  echo 'Data browser batch: trusted HTTPS receive deduplication reconciliation payload and persistence passed.'
  if stage_enabled claims; then
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /claims-browser-fixture.py initialize
    # Restart only existing disposable application services so the approved default-off
    # feature becomes enabled after the original P4 facts have been checked.
    for service in backend frontend entry; do
      compose up --detach --no-deps --force-recreate --wait --wait-timeout 180 "$service"
    done
    compose run --rm --no-deps --name "$browser_name" -e BROWSER_SUITE=claims browser
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /claims-browser-fixture.py verify
  fi
  if stage_enabled devices; then
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /device-browser-fixture.py initialize
    for service in backend frontend entry; do
      compose up --detach --no-deps --force-recreate --wait --wait-timeout 180 "$service"
    done
    compose run --rm --no-deps --name "$browser_name" -e BROWSER_SUITE=devices browser
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /device-browser-fixture.py verify
  fi
  if stage_enabled presence; then
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /presence-browser-fixture.py initialize
    for service in backend frontend entry; do
      compose up --detach --no-deps --force-recreate --wait --wait-timeout 180 "$service"
    done
    compose run --rm --no-deps --name "$browser_name" -e BROWSER_SUITE=presence browser
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /presence-browser-fixture.py verify
  fi
  # Append only after all original B22 facts have passed; never replace earlier SQL.
  if stage_enabled tasks; then
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /task-browser-fixture.py initialize
    for service in backend frontend entry; do
      compose up --detach --no-deps --force-recreate --wait --wait-timeout 180 "$service"
    done
    compose run --rm --no-deps --name "$browser_name" -e BROWSER_SUITE=tasks browser
    compose run --rm --no-deps --user 10001:10001 --entrypoint python fixture /task-browser-fixture.py verify
  fi
  # Original assertions have all completed. Free their runtime resources before
  # validating the separately approved image-only deployment with the same CA/browser.
  compose stop --timeout 30 backend frontend entry postgres redis
  sh ci/appliance-acceptance.sh
else
  echo 'B01/B02/B05/B07/B08/B10/B11/B13 batch: trusted HTTPS security cross-site unknown-write and cross-tab persistence passed.'
fi
# Cleanup is also an explicit success-path assertion, not just a best-effort trap.
compose down --volumes --remove-orphans --timeout 30
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
echo 'Disposable browser containers, volumes and network removed.'
