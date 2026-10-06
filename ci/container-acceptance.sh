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

compose() {
  docker compose --project-name "$project" -f deploy/compose.yaml "$@"
}
cleanup() {
  compose down --rmi local --timeout 30 >/dev/null 2>&1 || true
}
trap cleanup EXIT

compose config --quiet
compose build --pull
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
'
echo 'Checking frontend static response and API proxy.'
compose exec -T frontend wget -q -O /dev/null http://127.0.0.1:8080/
response=$(compose exec -T frontend wget -S -O /dev/null http://127.0.0.1:8080/api/ci-missing 2>&1) && {
  echo 'Missing API resource unexpectedly returned success.' >&2
  exit 1
}
printf '%s\n' "$response" | grep -q 'HTTP/1.1 404\|HTTP/1.0 404'

echo 'Checking graceful shutdown.'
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
