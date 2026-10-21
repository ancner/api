#!/bin/sh
set -eu
test "${CI_DEBUG_TRACE:-false}" != true
set +x
umask 077
preflight_step=ci_context
trap 'preflight_result=$?; if test "$preflight_result" != 0; then echo "Image delivery preflight failed: $preflight_step; values suppressed." >&2; fi' EXIT
test "${CI:-}" = true
test "${CI_PROJECT_ID:-}" = 4
test "${CI_PROJECT_PATH:-}" = ancner/api
test "${CI_SERVER_HOST:-}" = git.anid.cn
test "${CI_JOB_NAME:-}" = image_delivery
test "${CI_COMMIT_BRANCH:-}" = main
test "${CI_COMMIT_REF_PROTECTED:-}" = true
case "${CI_PIPELINE_SOURCE:-}" in push|web) ;; *) exit 1 ;; esac
preflight_step=docker_endpoint
test "${DOCKER_HOST:-}" = tcp://docker:2376
test "${DOCKER_TLS_VERIFY:-}" = 1
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
preflight_step=runtime_platform
case "$(docker info --format '{{.OSType}}/{{.Architecture}}')" in
  linux/x86_64|linux/amd64) ;; *) exit 1 ;;
esac
preflight_step=commit_identity
printf '%s\n' "${CI_COMMIT_SHA:-}" | grep -Eq '^[0-9a-f]{40}$'
for number in "${CI_PIPELINE_ID:-}" "${CI_JOB_ID:-}"; do
  case "$number" in ''|*[!0-9]*) exit 1 ;; esac
done
preflight_step=registry_address
case "${CI_REGISTRY:-}" in ''|*[!a-zA-Z0-9.:-]*) exit 1 ;; esac
preflight_step=registry_project_path
test "${CI_REGISTRY_IMAGE:-}" = "$CI_REGISTRY/ancner/api"
preflight_step=registry_username
test -n "${CI_REGISTRY_USER:-}"
preflight_step=registry_password
test -n "${CI_REGISTRY_PASSWORD:-}"
preflight_step=workspace
test -n "${CI_PROJECT_DIR:-}"
directory="$CI_PROJECT_DIR/.cache/image-delivery-$CI_JOB_ID"
test ! -e "$directory"
mkdir -p "$directory/docker-config"
export DOCKER_CONFIG="$directory/docker-config"
version="sha-$CI_COMMIT_SHA-p$CI_PIPELINE_ID-j$CI_JOB_ID"
project="api-ci-$CI_PROJECT_ID-$CI_PIPELINE_ID-$CI_JOB_ID"
backend="$CI_REGISTRY_IMAGE/backend:$version"
frontend="$CI_REGISTRY_IMAGE/frontend:$version"
backend_digest='' frontend_digest=''
complete=0
cleanup() {
  result=$?
  trap - EXIT
  for ref in "$backend" "$frontend" "$backend_digest" "$frontend_digest" \
    "$project-backend" "$project-frontend"; do
    if test -n "$ref"; then docker image rm "$ref" >/dev/null 2>&1 || true; fi
  done
  rm -f "$directory/handoff.tsv" "$DOCKER_CONFIG/config.json" "$directory/manifest.tmp"
  rmdir "$DOCKER_CONFIG" 2>/dev/null || true
  if test -e "$DOCKER_CONFIG" || \
    test -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" || \
    test -n "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"; then
    result=1
  fi
  for ref in "$backend" "$frontend" "$backend_digest" "$frontend_digest"; do
    if test -n "$ref" && docker image inspect "$ref" >/dev/null 2>&1; then result=1; fi
  done
  if test "$result" != 0 || test "$complete" != 1; then
    rm -f "$directory/output/manifest.json" "$directory/output/README.md"
    rmdir "$directory/output" 2>/dev/null || true
    echo 'Image delivery failed; no completed delivery manifest. Remote partial tags are retained.' >&2
    test "$result" != 0 || result=1
  else
    echo 'Image delivery local images, containers, network and temporary authentication cleanup passed.'
  fi
  rmdir "$directory" 2>/dev/null || true
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
API_CI_IMAGE_DELIVERY=1 sh ci/container-acceptance.sh
test "$(wc -l < "$directory/handoff.tsv" | tr -d ' ')" = 2
backend_id=$(awk -F '\t' '$1 == "backend" {print $2}' "$directory/handoff.tsv")
frontend_id=$(awk -F '\t' '$1 == "frontend" {print $2}' "$directory/handoff.tsv")
for image_id in "$backend_id" "$frontend_id"; do
  printf '%s\n' "$image_id" | grep -Eq '^sha256:[0-9a-f]{64}$'
done
test "$(docker image inspect --format '{{.Id}}' "$backend")" = "$backend_id"
test "$(docker image inspect --format '{{.Id}}' "$frontend")" = "$frontend_id"
# Tests execute in the existing backend runtime, not in the Windows environment.
IMAGE_DELIVERY_SHELL_SOURCE=$(cat ci/image-delivery.sh)
IMAGE_DELIVERY_CI_SOURCE=$(cat .gitlab-ci.yml)
export IMAGE_DELIVERY_SHELL_SOURCE IMAGE_DELIVERY_CI_SOURCE
docker run --rm -i --log-driver none --network none --read-only --tmpfs /tmp \
  --memory 512m --cpus 1 -e IMAGE_DELIVERY_SHELL_SOURCE -e IMAGE_DELIVERY_CI_SOURCE \
  --entrypoint python "$backend" - < ci/test_image_delivery.py
unset IMAGE_DELIVERY_SHELL_SOURCE IMAGE_DELIVERY_CI_SOURCE
printf '%s' "$CI_REGISTRY_PASSWORD" | \
  docker login "$CI_REGISTRY" --username "$CI_REGISTRY_USER" --password-stdin
for service in backend frontend; do
  repository="$CI_REGISTRY_IMAGE/$service"
  target="$repository:$version"
  docker push "$target"
  digest_ref=''
  for candidate in $(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$target"); do
    case "$candidate" in
      "$repository@sha256:"*)
        printf '%s\n' "${candidate#"$repository@sha256:"}" | grep -Eq '^[0-9a-f]{64}$'
        test -z "$digest_ref"
        digest_ref="$candidate"
        ;;
    esac
  done
  test -n "$digest_ref"
  case "$service" in
    backend) backend_digest="$digest_ref"; expected_id="$backend_id" ;;
    frontend) frontend_digest="$digest_ref"; expected_id="$frontend_id" ;;
  esac
  docker image rm "$target" >/dev/null
  docker pull --platform linux/amd64 "$digest_ref"
  test "$(docker image inspect --format '{{.Id}}' "$digest_ref")" = "$expected_id"
done
export IMAGE_DELIVERY_BACKEND_ID="$backend_id" IMAGE_DELIVERY_FRONTEND_ID="$frontend_id"
export IMAGE_DELIVERY_BACKEND_DIGEST="$backend_digest" IMAGE_DELIVERY_FRONTEND_DIGEST="$frontend_digest"
docker run --rm -i --log-driver none --network none --read-only --tmpfs /tmp \
  --memory 256m --cpus 1 --entrypoint python \
  -e IMAGE_DELIVERY_ACTION=manifest -e CI -e CI_PROJECT_ID -e CI_PROJECT_PATH \
  -e CI_SERVER_HOST -e CI_JOB_NAME -e CI_COMMIT_BRANCH -e CI_COMMIT_REF_PROTECTED \
  -e CI_PIPELINE_SOURCE -e CI_COMMIT_SHA -e CI_PIPELINE_ID -e CI_JOB_ID \
  -e CI_REGISTRY -e CI_REGISTRY_IMAGE -e IMAGE_DELIVERY_BACKEND_ID \
  -e IMAGE_DELIVERY_FRONTEND_ID -e IMAGE_DELIVERY_BACKEND_DIGEST -e IMAGE_DELIVERY_FRONTEND_DIGEST \
  "$backend_digest" - < ci/test_image_delivery.py > "$directory/manifest.tmp"
test -s "$directory/manifest.tmp"
mkdir "$directory/output"
mv "$directory/manifest.tmp" "$directory/output/manifest.json"
cp docs/image-delivery-usage.md "$directory/output/README.md"
complete=1
echo 'Both private application images pushed and pulled by digest; Image IDs match acceptance.'
