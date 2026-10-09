#!/bin/sh
set -eu
test "${DOCKER_HOST:-}" = tcp://docker:2376
test "${DOCKER_TLS_VERIFY:-}" = 1
test "${CI_DEBUG_TRACE:-false}" != true
set +x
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
compose run --rm --no-deps --user 0:0 fixture prepare
compose up --detach --wait --wait-timeout 120 postgres redis
compose run --rm --no-deps fixture initialize
compose run --rm --no-deps trust
compose up --detach --wait --wait-timeout 180 backend frontend
# Test startup configuration before serving requests; no native request logs enabled.
compose run --rm --no-deps entry nginx -t
compose up --detach --wait --wait-timeout 60 entry
compose run --rm --no-deps browser
compose run --rm --no-deps fixture verify
echo 'B01/B02/B05/B07/B08/B10/B11/B13 batch: trusted HTTPS security cross-site unknown-write and cross-tab persistence passed.'
# Cleanup is also an explicit success-path assertion, not just a best-effort trap.
compose down --volumes --remove-orphans --timeout 30
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
echo 'Disposable browser containers, volumes and network removed.'
