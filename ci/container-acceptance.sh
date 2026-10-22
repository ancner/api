#!/bin/sh
set -eu

# Never run this against the host daemon or a production engine.
test "${DOCKER_HOST:-}" = 'tcp://docker:2376'
test "${DOCKER_TLS_VERIFY:-}" = 1
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
project="api-ci-${CI_PROJECT_ID:?}-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
export API_ENVIRONMENT=development
# The foundation creates clients lazily. Dependency connectivity is tested
# separately using disposable PostgreSQL/Redis services, not these addresses.
export API_DATABASE_URL='postgresql+asyncpg://ci:ci@invalid.example/ci'
export API_REDIS_URL='redis://invalid.example:6379/15'
# No CI tracing: generated signing secrets must not appear in expanded command logs.
test "${CI_DEBUG_TRACE:-false}" != true
set +x
# Required parser-only placeholders permit building the image; never run with them.
export API_AUTH_JWT_PRIVATE_KEY='parser-only-invalid-key'
export API_AUTH_JWT_PUBLIC_KEYS='{}'
export API_AUTH_JWT_ACTIVE_KID='parser-only'
export API_AUTH_JWT_ISSUER='parser-only'
export API_AUTH_JWT_AUDIENCE='parser-only'
export API_AUTH_CSRF_KEY='parser-only-invalid-key'
export API_AUTH_ALLOWED_ORIGINS='["https://ci.invalid"]'

compose() {
  docker compose --project-name "$project" -f deploy/compose.yaml "$@"
}
cleanup() {
  compose down --rmi local --timeout 30 >/dev/null 2>&1 || true
}
trap cleanup EXIT

compose config --quiet
compose build --pull
# Generate actual test-only keys inside the newly built image, with no network,
# capture in memory, and export only shell-quoted values from our fixed local script.
auth_environment=$(docker run --rm -i --log-driver none --network none --entrypoint python "$project-backend" - < ci/test-auth-environment.py)
eval "$auth_environment"
unset auth_environment
compose up --detach --wait --wait-timeout 180
echo 'Checking container health and read-only configuration.'
for service in backend frontend; do
  container=$(compose ps --quiet "$service")
  test -n "$container"
  docker inspect --format 'Health={{.State.Health.Status}} ReadonlyRootfs={{.HostConfig.ReadonlyRootfs}}' "$container"
  test "$(docker inspect --format '{{.State.Health.Status}}' "$container")" = healthy
  test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$container")" = true
done
echo 'Checking runtime user IDs.'
compose exec -T backend id -u
compose exec -T frontend id -u
test "$(compose exec -T backend id -u)" = 10001
test "$(compose exec -T frontend id -u)" = 101

echo 'Checking backend filesystem and HTTP response.'
compose exec -T backend python -c '
import errno, http.client, json, os, tempfile
assert os.getuid() == 10001
try:
    os.open("/ci-readonly-check", os.O_WRONLY | os.O_CREAT, 0o600)
except OSError as exc:
    assert exc.errno == errno.EROFS
else:
    raise AssertionError("Root filesystem is writable")
with tempfile.TemporaryFile(dir="/tmp") as stream:
    stream.write(b"temporary storage check")
connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
connection.request("GET", "/")
response = connection.getresponse()
assert response.status == 404
assert json.loads(response.read())["code"] == 404
connection.close()
connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
connection.request("POST", "/api/v1/auth/context", "{}", {"Content-Type": "application/json"})
response = connection.getresponse()
assert response.status == 403
assert response.getheader("Cache-Control") == "no-store"
assert json.loads(response.read())["data"]["error_code"] == "AUTH_CSRF_INVALID"
connection.close()
'
echo 'Checking frontend static response and API proxy.'
compose exec -T frontend wget -q -O /dev/null http://127.0.0.1:8080/
for page in login account password users sessions tokens audit users/00000000-0000-4000-8000-000000000001/sessions users/00000000-0000-4000-8000-000000000001/tokens; do
  compose exec -T frontend wget -q -O - "http://127.0.0.1:8080/$page" | grep -q 'id="root"'
done
response=$(compose exec -T frontend wget -S -O /dev/null http://127.0.0.1:8080/api/ci-missing 2>&1) && {
  echo 'Missing API resource unexpectedly returned success.' >&2
  exit 1
}
printf '%s\n' "$response" | grep -q 'HTTP/1.1 404\|HTTP/1.0 404'

echo 'Checking graceful shutdown.'
echo 'Checking scoped data request limits at the proxy.'
compose exec -T backend python -c '
import http.client, json
for path, method, limit, error in (
    ("/api/v1/data-types", "POST", 65536, "PAYLOAD_TOO_LARGE"),
    ("/api/v1/data-records", "POST", 65536, "PAYLOAD_TOO_LARGE"),
    ("/api/v1/data-publications/00000000-0000-4000-8000-000000000001", "PUT", 16384, "REQUEST_TOO_LARGE"),
    ("/api/v1/data-claims", "POST", 16384, "REQUEST_TOO_LARGE"),
    ("/api/v1/devices", "POST", 16384, "REQUEST_TOO_LARGE"),
    ("/api/v1/device-heartbeats", "POST", 16384, "REQUEST_TOO_LARGE"),
    ("/api/v1/device-presence", "GET", 16384, "REQUEST_TOO_LARGE"),
    ("/api/v1/device-tasks", "POST", 16384, "REQUEST_TOO_LARGE"),
    ("/api/v1/device-task-pulls", "POST", 16384, "REQUEST_TOO_LARGE"),
):
    connection = http.client.HTTPConnection("frontend", 8080, timeout=5)
    connection.request(method, path, b"x" * (limit + 1), {"Content-Type": "application/json"})
    response = connection.getresponse()
    assert response.status == 413
    assert response.getheader("Content-Type").startswith("application/json")
    assert response.getheader("Cache-Control") == "no-store"
    assert response.getheader("Set-Cookie") is None
    assert json.loads(response.read()) == {"code": 413, "message": "Request rejected", "data": {"error_code": error}}
    connection.close()
'
# Default-off routes must remain JSON API 404s, never SPA HTML.
compose exec -T backend python -c '
import http.client, json
for path, method in (("/api/v1/device-heartbeats", "POST"), ("/api/v1/device-presence", "GET"), ("/api/v1/device-tasks", "POST"), ("/api/v1/device-task-pulls", "POST")):
    connection = http.client.HTTPConnection("frontend", 8080, timeout=5)
    connection.request(method, path, "{}" if method == "POST" else None, {"Content-Type": "application/json"})
    response = connection.getresponse()
    assert response.status == 404
    assert response.getheader("Cache-Control") == "no-store"
    assert response.getheader("Content-Type").startswith("application/json")
    assert json.loads(response.read())["code"] == 404
    connection.close()
'
echo 'Scoped data request limits and no-store JSON rejection validated.'
backend_container=$(compose ps --quiet backend)
frontend_container=$(compose ps --quiet frontend)
compose stop --timeout 30
for container in "$backend_container" "$frontend_container"; do
  docker inspect --format 'ExitCode={{.State.ExitCode}} OOMKilled={{.State.OOMKilled}}' "$container"
  exit_code=$(docker inspect --format '{{.State.ExitCode}}' "$container")
  if [ "$container" = "$backend_container" ]; then
    # Uvicorn re-raises SIGTERM after completing graceful shutdown.
    # The lifecycle event below must also prove application cleanup completed.
    test "$exit_code" = 0 || test "$exit_code" = 143
  else
    test "$exit_code" = 0
  fi
  test "$(docker inspect --format '{{.State.OOMKilled}}' "$container")" = false
done

echo 'Checking application shutdown lifecycle event.'
docker logs "$backend_container" 2>&1 | grep -q application_stopped
echo 'Application images, non-root users, read-only runtime, health, proxy 404 and graceful shutdown validated.'

# Optional ADR-032 offline handoff: ordinary acceptance/cleanup stays unchanged.
if test "${API_CI_IMAGE_DELIVERY:-0}" = 1; then
  docker run --rm -i --log-driver none --network none --read-only --tmpfs /tmp \
    --memory 256m --cpus 1 --entrypoint python \
    -e IMAGE_DELIVERY_ACTION=validate \
    -e CI -e CI_PROJECT_ID -e CI_PROJECT_PATH -e CI_SERVER_HOST \
    -e CI_JOB_NAME -e CI_COMMIT_BRANCH -e CI_COMMIT_REF_PROTECTED \
    -e CI_PIPELINE_SOURCE -e CI_COMMIT_SHA -e CI_PIPELINE_ID -e CI_JOB_ID \
    "$project-backend" - < ci/test_image_delivery.py
  handoff="$CI_PROJECT_DIR/.cache/image-delivery-$CI_JOB_ID/handoff.tsv"
  test -d "${handoff%/*}"
  test ! -e "$handoff"
  version="sha-$CI_COMMIT_SHA-p$CI_PIPELINE_ID-j$CI_JOB_ID"
  services='backend frontend'
  IMAGE_DELIVERY_EXPECTED_IMAGES=2
  if test "${API_CI_BUNDLE_EXPORT:-0}" = 1; then
    docker pull postgres:17.11-bookworm >/dev/null
    docker pull redis:7.4.7-alpine >/dev/null
    services='backend frontend postgres redis'
    IMAGE_DELIVERY_EXPECTED_IMAGES=4
  fi
  export IMAGE_DELIVERY_EXPECTED_IMAGES
  set --
  for service in $services; do
    case "$service" in
      backend|frontend) ref="$project-$service"; target="api-platform/$service:$version" ;;
      postgres) ref=postgres:17.11-bookworm; target="api-platform/postgres:$version" ;;
      redis) ref=redis:7.4.7-alpine; target="api-platform/redis:$version" ;;
    esac
    test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")" = linux/amd64
    image_id=$(docker image inspect --format '{{.Id}}' "$ref")
    if test "$ref" != "$target"; then docker tag "$ref" "$target"; fi
    printf '%s\t%s\n' "$service" "$image_id" >> "$handoff"
    set -- "$@" "$target"
  done
  # Scan and compress the same saved layer/config bytes; never extract.
  scan_program=$(cat ci/test_image_delivery.py)
  (
    set -o pipefail
    docker image save "$@" | \
      docker run --rm -i --log-driver none --network none --read-only --tmpfs /tmp \
        --memory 256m --cpus 1 --entrypoint python \
        -e IMAGE_DELIVERY_ACTION=pack -e IMAGE_DELIVERY_EXPECTED_IMAGES -e API_AUTH_JWT_PRIVATE_KEY \
        -e API_AUTH_CSRF_KEY -e CI_JOB_TOKEN -e CI_REGISTRY_PASSWORD -e CI_REGISTRY_USER \
        "$project-backend" -c "$scan_program"
  ) > "${handoff%/*}/images.tmp"
  unset scan_program
  echo 'Validated application images packed; synthetic keys and job credentials absent from saved layers.'
fi
