#!/bin/sh
# ADR-036/B: preserve original bundle checks, publish only the new accepted three-image delivery.
set -eu
set +x
umask 077
test "${CI_DEBUG_TRACE:-false}" != true
test "${CI:-}" = true && test "${CI_PROJECT_ID:-}" = 4
test "${CI_PROJECT_PATH:-}" = ancner/api && test "${CI_SERVER_HOST:-}" = git.anid.cn
test "${CI_JOB_NAME:-}" = image_build && test "${CI_COMMIT_BRANCH:-}" = main
test "${CI_COMMIT_REF_PROTECTED:-}" = true
case "${CI_PIPELINE_SOURCE:-}" in push|web) ;; *) exit 1 ;; esac
printf '%s\n' "${CI_COMMIT_SHA:-}" | grep -Eq '^[0-9a-f]{40}$'
for number in "${CI_PIPELINE_ID:-}" "${CI_JOB_ID:-}"; do
  case "$number" in ''|0*|*[!0-9]*) exit 1 ;; esac
done
test "${DOCKER_HOST:-}" = tcp://docker:2376 && test "${DOCKER_TLS_VERIFY:-}" = 1
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
case "$(docker info --format '{{.OSType}}/{{.Architecture}}')" in linux/amd64|linux/x86_64) ;; *) exit 1 ;; esac
version="sha-$CI_COMMIT_SHA-p$CI_PIPELINE_ID-j$CI_JOB_ID"
project="api-auto-delivery-$CI_PIPELINE_ID-$CI_JOB_ID"
directory="${CI_PROJECT_DIR:?}/.cache/image-delivery-$CI_JOB_ID"
work="$CI_PROJECT_DIR/.cache/appliance-delivery-$CI_JOB_ID"
test -d "$directory/output" && test ! -e "$work"
mkdir "$work"
app="api-platform/app:$version"
pg="api-platform/postgres:$version"
redis="api-platform/redis:$version"
APPLIANCE_FIXTURE_IMAGE="$project-fixture:$CI_COMMIT_SHORT_SHA"
APPLIANCE_PROXY_IMAGE="$project-proxy:$CI_COMMIT_SHORT_SHA"
export APPLIANCE_FIXTURE_IMAGE APPLIANCE_PROXY_IMAGE
filename="api-images-$version-linux-amd64.tar.gz"
complete=0
cleanup() {
  result=$?
  trap - EXIT
  docker rm -f "$project-entry" >/dev/null 2>&1 || true
  containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
  if test -n "$containers"; then docker rm -f $containers >/dev/null 2>&1 || result=1; fi
  docker network rm "${project}_edge" "${project}_data" >/dev/null 2>&1 || true
  for suffix in data credentials tls ca; do docker volume rm "$project-$suffix" >/dev/null 2>&1 || true; done
  for ref in "$APPLIANCE_FIXTURE_IMAGE" "$APPLIANCE_PROXY_IMAGE" "$app" "$pg" "$redis" postgres:17.11-bookworm redis:7.4.7-alpine; do
    docker image rm "$ref" >/dev/null 2>&1 || true
    if docker image inspect "$ref" >/dev/null 2>&1; then result=1; fi
  done
  test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" || result=1
  test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")" || result=1
  test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")" || result=1
  for file in "$filename" compose.yaml manifest.json SHA256SUMS README.md handoff.tsv ci.yaml; do rm -f "$work/$file"; done
  rmdir "$work" 2>/dev/null || result=1
  if test "$result" != 0 || test "$complete" != 1; then
    for file in "$filename" "api-bundle-$version-linux-amd64.tar.gz" compose.yaml manifest.json SHA256SUMS README.md; do rm -f "$directory/output/$file"; done
    echo 'Appliance delivery failed; no completed release artifact.' >&2
    test "$result" != 0 || result=1
  else
    echo 'Appliance three-image direct archive and own resource cleanup passed.'
  fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker build --pull -f deploy/appliance.Dockerfile -t "$app" .
docker pull postgres:17.11-bookworm >/dev/null
docker pull redis:7.4.7-alpine >/dev/null
docker tag postgres:17.11-bookworm "$pg"
docker tag redis:7.4.7-alpine "$redis"
docker build --build-arg "APP_IMAGE=$app" -f deploy/test-appliance.Dockerfile -t "$APPLIANCE_FIXTURE_IMAGE" .
docker build --build-arg PROXY_IMAGE=nginx:1.28.3-alpine -f deploy/test-appliance-proxy.Dockerfile -t "$APPLIANCE_PROXY_IMAGE" .
docker run --rm --pull never --network none --read-only --tmpfs /tmp --memory 512m --cpus 1 \
  --entrypoint python "$APPLIANCE_FIXTURE_IMAGE" -m unittest discover -s /checks -p test_appliance_package.py
docker volume create --label "com.docker.compose.project=$project" "$project-credentials" >/dev/null
docker run --rm --pull never --network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --user 0:0 --memory 256m --cpus 1 -v "$project-credentials:/credentials" "$APPLIANCE_FIXTURE_IMAGE" seed
credential() {
  docker run --rm --pull never --network none --read-only --cap-drop ALL --user 1000:1000 \
    -v "$project-credentials:/credentials:ro" --entrypoint python "$APPLIANCE_FIXTURE_IMAGE" -c \
    'import json,sys; key=sys.argv[1]; print(json.load(open("/credentials/generated-codes.json"))[int(key[5:])] if key.startswith("code:") else json.load(open("/credentials/appliance.json"))[key])' "$1"
}
APPLIANCE_SETUP_CODE=$(credential setup_code)
APPLIANCE_ADMIN_PASSWORD=$(credential password)
export APPLIANCE_SETUP_CODE APPLIANCE_ADMIN_PASSWORD
package() {
  docker run --rm --interactive --pull never --log-driver none --network none --read-only --tmpfs /tmp \
    --memory 512m --cpus 1 --entrypoint python -e APPLIANCE_PACKAGE_ACTION -e APPLIANCE_RELEASE -e APPLIANCE_COMPOSE_BASE64 \
    -e APPLIANCE_SETUP_CODE -e APPLIANCE_ADMIN_PASSWORD -e CI_JOB_TOKEN -e CI_REGISTRY_PASSWORD -e CI_REGISTRY_USER \
    -e CI -e CI_PROJECT_ID -e CI_PROJECT_PATH -e CI_SERVER_HOST -e CI_JOB_NAME -e CI_COMMIT_BRANCH \
    -e CI_COMMIT_REF_PROTECTED -e CI_PIPELINE_SOURCE -e CI_COMMIT_SHA -e CI_PIPELINE_ID -e CI_JOB_ID \
    "$APPLIANCE_FIXTURE_IMAGE" /checks/appliance-package.py
}
for service in app postgres redis; do
  ref="api-platform/$service:$version"
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")" = linux/amd64
  printf '%s\t%s\n' "$service" "$(docker image inspect --format '{{.Id}}' "$ref")" >> "$work/handoff.tsv"
done
APPLIANCE_RELEASE=$(APPLIANCE_PACKAGE_ACTION=release package < "$work/handoff.tsv")
export APPLIANCE_RELEASE
APPLIANCE_PACKAGE_ACTION=compose package < deploy/dockge/compose.yaml > "$work/compose.yaml"
(
  set -o pipefail
  docker compose -p "$project" --project-directory "$work" -f "$work/compose.yaml" config --format json |
    docker run --rm --interactive --pull never --network none --read-only --cap-drop ALL \
      --user 1000:1000 "$APPLIANCE_FIXTURE_IMAGE" config-production
)
APPLIANCE_COMPOSE_BASE64=$(base64 < "$work/compose.yaml" | tr -d '\n')
export APPLIANCE_COMPOSE_BASE64
(
  set -o pipefail
  docker image save "$app" "$pg" "$redis" | APPLIANCE_PACKAGE_ACTION=pack package
) > "$work/$filename"
gzip -t "$work/$filename"
APPLIANCE_PACKAGE_ACTION=manifest package < "$work/$filename" > "$work/manifest.json"
APPLIANCE_PACKAGE_ACTION=readme package < "$work/manifest.json" > "$work/README.md"
(cd "$work" && sha256sum "$filename" compose.yaml manifest.json README.md > SHA256SUMS && sha256sum -c SHA256SUMS >/dev/null)
docker image rm "$app" "$pg" "$redis" >/dev/null
for ref in "$app" "$pg" "$redis"; do if docker image inspect "$ref" >/dev/null 2>&1; then exit 1; fi; done
docker image load < "$work/$filename" >/dev/null
for service in app postgres redis; do
  ref="api-platform/$service:$version"
  expected=$(awk -F '\t' -v service="$service" '$1 == service {print $2}' "$work/handoff.tsv")
  test "$(docker image inspect --format '{{.Id}}' "$ref")" = "$expected"
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")" = linux/amd64
done
echo 'Appliance original direct archive reloaded; three exact image IDs and platforms match.'
sh ci/appliance-probe.sh
# Codes were generated only at runtime, after the archive existed. Verify every
# captured real code against unchanged archive bytes and every small artifact.
for index in 0 1 2 3 4; do
  APPLIANCE_SETUP_CODE=$(credential "code:$index")
  export APPLIANCE_SETUP_CODE
  APPLIANCE_PACKAGE_ACTION=verify package < "$work/$filename"
  for file in compose.yaml manifest.json SHA256SUMS README.md; do
    APPLIANCE_PACKAGE_ACTION=verify-text package < "$work/$file"
  done
done
echo 'All five runtime-generated setup credentials excluded from original archive and small artifacts.'
(cd "$work" && sha256sum -c SHA256SUMS >/dev/null)
rm -f "$directory/output/api-bundle-$version-linux-amd64.tar.gz"
for file in "$filename" compose.yaml manifest.json SHA256SUMS README.md; do mv "$work/$file" "$directory/output/$file"; done
complete=1
echo 'Appliance accepted five-file release ready for artifact upload.'
