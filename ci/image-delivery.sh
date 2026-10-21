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
preflight_step=workspace
test -n "${CI_PROJECT_DIR:-}"
directory="$CI_PROJECT_DIR/.cache/image-delivery-$CI_JOB_ID"
test ! -e "$directory"
mkdir -p "$directory/output"
version="sha-$CI_COMMIT_SHA-p$CI_PIPELINE_ID-j$CI_JOB_ID"
project="api-ci-$CI_PROJECT_ID-$CI_PIPELINE_ID-$CI_JOB_ID"
backend="api-platform/backend:$version"
frontend="api-platform/frontend:$version"
filename="api-images-$version-linux-amd64.tar.gz"
complete=0
cleanup() {
  result=$?
  trap - EXIT
  for ref in "$backend" "$frontend" "$project-backend" "$project-frontend"; do
    docker image rm "$ref" >/dev/null 2>&1 || true
  done
  rm -f "$directory/handoff.tsv" "$directory/images.tmp" "$directory/manifest.tmp"
  if test -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" || \
    test -n "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"; then
    result=1
  fi
  for ref in "$backend" "$frontend"; do
    if docker image inspect "$ref" >/dev/null 2>&1; then result=1; fi
  done
  if test "$result" != 0 || test "$complete" != 1; then
    rm -f "$directory/output/$filename" "$directory/output/manifest.json" \
      "$directory/output/README.md" "$directory/output/SHA256SUMS"
    rmdir "$directory/output" 2>/dev/null || true
    echo 'Image delivery failed; no completed offline image artifact.' >&2
    test "$result" != 0 || result=1
  else
    echo 'Image delivery local images, containers, network and temporary files cleanup passed.'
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
test "$backend_id" != "$frontend_id"
test -s "$directory/images.tmp"
# Compose cleanup may remove any tagged reference of a labeled build image.
# Restore from the exported bytes, never depend on a retained acceptance tag.
for ref in "$backend" "$frontend" "$project-backend" "$project-frontend"; do
  docker image rm "$ref" >/dev/null 2>&1 || true
done
for ref in "$backend" "$frontend"; do
  if docker image inspect "$ref" >/dev/null 2>&1; then exit 1; fi
done
docker image load < "$directory/images.tmp" >/dev/null
for service in backend frontend; do
  target="api-platform/$service:$version"
  case "$service" in backend) expected_id="$backend_id" ;; frontend) expected_id="$frontend_id" ;; esac
  test "$(docker image inspect --format '{{.Id}}' "$target")" = "$expected_id"
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$target")" = linux/amd64
done
IMAGE_DELIVERY_SHELL_SOURCE=$(cat ci/image-delivery.sh)
IMAGE_DELIVERY_CI_SOURCE=$(cat .gitlab-ci.yml)
export IMAGE_DELIVERY_SHELL_SOURCE IMAGE_DELIVERY_CI_SOURCE
docker run --rm -i --log-driver none --network none --read-only --tmpfs /tmp \
  --memory 512m --cpus 1 -e IMAGE_DELIVERY_SHELL_SOURCE -e IMAGE_DELIVERY_CI_SOURCE \
  --entrypoint python "$backend" - < ci/test_image_delivery.py
unset IMAGE_DELIVERY_SHELL_SOURCE IMAGE_DELIVERY_CI_SOURCE
export IMAGE_DELIVERY_BACKEND_ID="$backend_id" IMAGE_DELIVERY_FRONTEND_ID="$frontend_id"
manifest_program=$(cat ci/test_image_delivery.py)
docker run --rm -i --log-driver none --network none --read-only --tmpfs /tmp \
  --memory 256m --cpus 1 --entrypoint python \
  -e IMAGE_DELIVERY_ACTION=manifest -e CI -e CI_PROJECT_ID -e CI_PROJECT_PATH \
  -e CI_SERVER_HOST -e CI_JOB_NAME -e CI_COMMIT_BRANCH -e CI_COMMIT_REF_PROTECTED \
  -e CI_PIPELINE_SOURCE -e CI_COMMIT_SHA -e CI_PIPELINE_ID -e CI_JOB_ID \
  -e IMAGE_DELIVERY_BACKEND_ID -e IMAGE_DELIVERY_FRONTEND_ID \
  "$backend" -c "$manifest_program" < "$directory/images.tmp" > "$directory/manifest.tmp"
unset manifest_program
test -s "$directory/manifest.tmp"
mv "$directory/images.tmp" "$directory/output/$filename"
mv "$directory/manifest.tmp" "$directory/output/manifest.json"
cp docs/image-delivery-usage.md "$directory/output/README.md"
(cd "$directory/output" && sha256sum "$filename" > SHA256SUMS && sha256sum -c SHA256SUMS)
complete=1
echo 'Both application images exported, reloaded and Image IDs matched; offline archive ready for GitLab artifact upload.'
