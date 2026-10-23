#!/bin/sh
# ADR-033/B: exact four-image offline archive plus an actual terminal-driven installer check.
set -eu
set +x
umask 077
test "${CI_DEBUG_TRACE:-false}" != true
test "${CI:-}" = true && test "${CI_PROJECT_ID:-}" = 4
test "${CI_PROJECT_PATH:-}" = ancner/api && test "${CI_SERVER_HOST:-}" = git.anid.cn
test "${CI_JOB_NAME:-}" = image_build && test "${CI_COMMIT_BRANCH:-}" = main
test "${CI_COMMIT_REF_PROTECTED:-}" = true
case "${CI_PIPELINE_SOURCE:-}" in push|web) ;; *) exit 1 ;; esac
test "${#CI_COMMIT_SHA}" = 40
case "$CI_COMMIT_SHA" in *[!0-9a-f]*) exit 1 ;; esac
for number in "${CI_PIPELINE_ID:-}" "${CI_JOB_ID:-}"; do
  case "$number" in ''|0*|*[!0-9]*) exit 1 ;; esac
done
test "${DOCKER_HOST:-}" = tcp://docker:2376 && test "${DOCKER_TLS_VERIFY:-}" = 1
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
case "$(docker info --format '{{.OSType}}/{{.Architecture}}')" in linux/amd64|linux/x86_64) ;; *) exit 1 ;; esac
directory="${CI_PROJECT_DIR:?}/.cache/image-delivery-$CI_JOB_ID"
test ! -e "$directory"
mkdir -p "$directory/output" "$directory/staging"
version="sha-$CI_COMMIT_SHA-p$CI_PIPELINE_ID-j$CI_JOB_ID"
acceptance_project="api-ci-$CI_PROJECT_ID-$CI_PIPELINE_ID-$CI_JOB_ID"
project="api-bundle-install-ci-$CI_PIPELINE_ID-$CI_JOB_ID"
backend="api-platform/backend:$version"
frontend="api-platform/frontend:$version"
fixture="$project-controller:$CI_COMMIT_SHORT_SHA"
filename="api-bundle-$version-linux-amd64.tar.gz"
complete=0
cleanup() {
  result=$?
  trap - EXIT
  for name in "$project-controller" "$project-copy" "$project-init-guard" "$project-restore-init-guard"; do docker rm -f "$name" >/dev/null 2>&1 || true; done
  for owner in "$project" "$project-restore" "$project-unexpected" "$acceptance_project"; do
    containers=$(docker ps -aq --filter "label=com.docker.compose.project=$owner")
    if test -n "$containers"; then docker rm -f $containers >/dev/null 2>&1 || result=1; fi
  done
  for name in edge data control restore-edge restore-data; do docker network rm "$project-$name" >/dev/null 2>&1 || true; done
  for name in database cache package parent cli certs materials; do docker volume rm "$project-$name" >/dev/null 2>&1 || true; done
  for name in database cache; do docker volume rm "$project-restore-$name" >/dev/null 2>&1 || true; done
  for ref in "$fixture" "$backend" "$frontend" "api-platform/postgres:$version" "api-platform/redis:$version" "$acceptance_project-backend" "$acceptance_project-frontend" postgres:17.11-bookworm redis:7.4.7-alpine; do
    docker image rm "$ref" >/dev/null 2>&1 || true
    if docker image inspect "$ref" >/dev/null 2>&1; then result=1; fi
  done
  for owner in "$project" "$project-restore" "$project-unexpected" "$acceptance_project"; do
    test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$owner")" || result=1
    test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$owner")" || result=1
    test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$owner")" || result=1
  done
  # Only exact job-owned staging files; no global prune, source state or user volumes.
  for file in apictl control.py runtime.py compose.json nginx.conf mime.types README.md THIRD_PARTY.md REDIS-LICENSE.txt POSTGRES-LICENSE.txt release.json release.env images.tar SHA256SUMS; do rm -f "$directory/staging/$file"; done
  rmdir "$directory/staging" 2>/dev/null || true
  rm -f "$directory/handoff.tsv" "$directory/images.tmp" "$directory/archive.tmp"
  if test "$result" != 0 || test "$complete" != 1; then
    rm -f "$directory/output/$filename" "$directory/output/manifest.json" "$directory/output/SHA256SUMS" "$directory/output/README.md"
    echo 'Bundle delivery failed; no completed deployment archive.' >&2
    test "$result" != 0 || result=1
  else
    echo 'Bundle delivery own containers, volumes, networks, images and temporary files cleanup passed.'
  fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
API_CI_IMAGE_DELIVERY=1 API_CI_BUNDLE_EXPORT=1 sh ci/container-acceptance.sh
test "$(wc -l < "$directory/handoff.tsv" | tr -d ' ')" = 4
gzip -t "$directory/images.tmp"
for ref in "$backend" "$frontend" "api-platform/postgres:$version" "api-platform/redis:$version" "$acceptance_project-backend" "$acceptance_project-frontend" postgres:17.11-bookworm redis:7.4.7-alpine; do docker image rm "$ref" >/dev/null 2>&1 || true; done
docker image load < "$directory/images.tmp" >/dev/null
for service in backend frontend postgres redis; do
  expected=$(awk -F '\t' -v service="$service" '$1 == service {print $2}' "$directory/handoff.tsv")
  printf '%s\n' "$expected" | grep -Eq '^sha256:[0-9a-f]{64}$'
  ref="api-platform/$service:$version"
  test "$(docker image inspect --format '{{.Id}}' "$ref")" = "$expected"
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")" = linux/amd64
done
gzip -dc "$directory/images.tmp" > "$directory/staging/images.tar"
package_program=$(cat ci/bundle-package.py)
package() {
  docker run --rm -i --pull never --log-driver none --network none --read-only --tmpfs /tmp \
    --memory 512m --cpus 1 --entrypoint python -e BUNDLE_PACKAGE_ACTION \
    -e CI -e CI_PROJECT_ID -e CI_PROJECT_PATH -e CI_SERVER_HOST -e CI_JOB_NAME \
    -e CI_COMMIT_BRANCH -e CI_COMMIT_REF_PROTECTED -e CI_PIPELINE_SOURCE -e CI_COMMIT_SHA \
    -e CI_PIPELINE_ID -e CI_JOB_ID -e BUNDLE_RELEASE -e BUNDLE_README_BASE "$backend" -c "$package_program"
}
BUNDLE_PACKAGE_ACTION=release package < "$directory/handoff.tsv" > "$directory/staging/release.json"
BUNDLE_RELEASE=$(cat "$directory/staging/release.json")
export BUNDLE_RELEASE
BUNDLE_PACKAGE_ACTION=env package < "$directory/staging/release.json" > "$directory/staging/release.env"
for file in apictl control.py runtime.py compose.json nginx.conf THIRD_PARTY.md REDIS-LICENSE.txt POSTGRES-LICENSE.txt; do cp "deploy/bundle/$file" "$directory/staging/$file"; done
BUNDLE_PACKAGE_ACTION=readme BUNDLE_README_BASE=bundle package < deploy/bundle/README.md > "$directory/staging/README.md"
docker run --rm --pull never --log-driver none --network none --read-only --entrypoint cat "$frontend" /etc/nginx/mime.types > "$directory/staging/mime.types"
chmod 755 "$directory/staging/apictl"
set -- apictl control.py runtime.py compose.json nginx.conf mime.types README.md THIRD_PARTY.md REDIS-LICENSE.txt POSTGRES-LICENSE.txt release.json release.env images.tar
(cd "$directory/staging" && sha256sum "$@" > SHA256SUMS && sha256sum -c SHA256SUMS >/dev/null)
(
  set -o pipefail
  tar -C "$directory/staging" -cf - "$@" SHA256SUMS | BUNDLE_PACKAGE_ACTION=pack package
) > "$directory/archive.tmp"
gzip -t "$directory/archive.tmp"
BUNDLE_ARCHIVE_SHA256=$(sha256sum "$directory/archive.tmp" | awk '{print $1}')
export BUNDLE_ARCHIVE_SHA256
echo "Bundle candidate archive bytes=$(wc -c < "$directory/archive.tmp" | tr -d ' ')"
# Fixture includes only source/tools; actual test materials are generated later in private volumes.
docker build --build-arg "BASE=$backend" -t "$fixture" -f - . <<'DOCKERFILE'
ARG BASE
FROM ${BASE}
COPY deploy/bundle /bundle
COPY ci/bundle-install-probe.py /bundle-install-probe.py
COPY ci/bundle-recovery-probe.py /bundle-recovery-probe.py
COPY ci/bundle-package.py /bundle-package.py
COPY ci/trial-fixture.py /trial-fixture.py
COPY ci/test_bundle_config.py ci/test_bundle_cli.py ci/test_bundle_package.py ci/test_image_delivery.py ci/bundle-package.py /ci/
COPY ci/bundle-recovery-probe.py /ci/bundle-recovery-probe.py
DOCKERFILE
IMAGE_DELIVERY_SHELL_SOURCE=$(cat ci/image-delivery.sh)
IMAGE_DELIVERY_CI_SOURCE=$(cat .gitlab-ci.yml)
export IMAGE_DELIVERY_SHELL_SOURCE IMAGE_DELIVERY_CI_SOURCE
docker run --rm --pull never --network none --log-driver none --read-only --tmpfs /tmp \
  --user 0:0 --memory 512m --cpus 1 -e IMAGE_DELIVERY_CI_SOURCE -e IMAGE_DELIVERY_SHELL_SOURCE \
  --entrypoint python "$fixture" -m unittest discover -s /ci -p 'test_bundle*.py'
for name in package parent cli certs materials; do
  docker volume create --label "com.docker.compose.project=$project" "$project-$name" >/dev/null
done
docker network create --label "com.docker.compose.project=$project" "$project-control" >/dev/null
export BUNDLE_PROJECT="$project"
docker run --rm --pull never --network none --log-driver none --read-only --user 0:0 \
  -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST -e DOCKER_HOST -e DOCKER_TLS_VERIFY -e BUNDLE_PROJECT \
  -v "$project-materials:/materials" --entrypoint python "$fixture" /bundle-install-probe.py prepare
docker run --rm --pull never --network none --log-driver none --read-only --user 0:0 \
  -v "$project-cli:/cli" --entrypoint python "$fixture" -c \
  'import os,json; os.mkdir("/cli/plugins"); os.mkdir("/cli/config"); open("/cli/config/config.json","w").write(json.dumps({"cliPluginsExtraDirs":["/cli/plugins"]}))'
docker create --name "$project-copy" --pull never --network none --read-only --user 0:0 \
  -v "$project-package:/package" -v "$project-cli:/cli" -v "$project-certs:/certs/client" \
  --entrypoint python "$fixture" -c 'raise SystemExit(0)' >/dev/null
docker cp "$directory/archive.tmp" "$project-copy:/package/archive.tar.gz"
docker cp "$(command -v docker)" "$project-copy:/cli/docker"
docker cp /usr/local/libexec/docker/cli-plugins/docker-compose "$project-copy:/cli/plugins/docker-compose"
docker cp "$DOCKER_CERT_PATH/." "$project-copy:/certs/client/"
docker rm "$project-copy" >/dev/null
docker run --rm --pull never --network none --log-driver none --read-only --user 0:0 \
  -e CI -e CI_PROJECT_ID -e BUNDLE_ARCHIVE_SHA256 -e BUNDLE_PACKAGE_ACTION=extract \
  -v "$project-package:/package" --entrypoint python "$fixture" /bundle-package.py
package_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$project-package")
parent_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$project-parent")
materials_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$project-materials")
# Remove every delivered tag once more: the actual apictl must import all images from its own bytes.
docker image rm "$backend" "$frontend" "api-platform/postgres:$version" "api-platform/redis:$version" >/dev/null
for ref in "$backend" "$frontend" "api-platform/postgres:$version" "api-platform/redis:$version"; do
  if docker image inspect "$ref" >/dev/null 2>&1; then exit 1; fi
done
docker run --name "$project-controller" --pull never --log-driver none --read-only --tmpfs /tmp \
  --init --user 0:0 --cap-drop ALL --cap-add DAC_OVERRIDE --cap-add CHOWN --security-opt no-new-privileges \
  --network "$project-control" --add-host docker:host-gateway --memory 768m --cpus 1 \
  --label "api.bundle.owner=$project" --label com.docker.compose.project= \
  --label com.docker.compose.service=__bundle_controller --label com.docker.compose.oneoff=True \
  -e CI -e CI_PROJECT_ID -e CI_SERVER_HOST -e BUNDLE_PROJECT -e DOCKER_HOST -e DOCKER_TLS_VERIFY \
  -e DOCKER_CERT_PATH=/certs/client -e DOCKER_CONFIG=/cli/config -e XDG_CACHE_HOME=/tmp/cache \
  -e PATH=/cli:/app/.venv/bin:/usr/local/bin:/usr/bin:/bin \
  -e "BUNDLE_PACKAGE_ROOT=$package_mount/release" -e "BUNDLE_STATE_PARENT=$parent_mount" \
  -e "BUNDLE_MATERIALS_ROOT=$materials_mount" -e "BUNDLE_CONTROLLER_NAME=$project-controller" \
  -e "COMPOSE_PROJECT_NAME=$project-unexpected" \
  --mount "type=volume,source=$project-package,target=$package_mount,readonly" \
  --mount "type=volume,source=$project-parent,target=$parent_mount" \
  --mount "type=volume,source=$project-materials,target=$materials_mount" \
  --mount "type=volume,source=$project-materials,target=/ci/tls,volume-subpath=tls,readonly" \
  --mount "type=volume,source=$project-materials,target=/ci/credentials,volume-subpath=credentials" \
  -v "$project-cli:/cli:ro" -v "$project-certs:/certs/client:ro" \
  --entrypoint python "$fixture" /bundle-install-probe.py run
docker rm "$project-controller" >/dev/null
# Tooling validation is against source already included in this exact archive.
export BACKEND_IMAGE="$backend" FRONTEND_IMAGE="$frontend"
export POSTGRES_IMAGE="api-platform/postgres:$version" REDIS_IMAGE="api-platform/redis:$version"
export API_HOSTNAME=compose-validation.invalid API_DATA_DIR=/A/stack/api/data COMPOSE_PROJECT_NAME=api
(
  set -o pipefail
  docker compose --profile ops -f deploy/dockge/manual-compose.yaml config --format json |
    docker run --rm -i --pull never --network none --log-driver none --read-only \
      --memory 256m --cpus 1 --entrypoint python "$backend" -c "$(cat ci/check_dockge_compose.py)"
)
docker run --rm -i --pull never --network none --log-driver none --read-only --tmpfs /tmp \
  --memory 512m --cpus 1 -e IMAGE_DELIVERY_SHELL_SOURCE -e IMAGE_DELIVERY_CI_SOURCE \
  --entrypoint python "$backend" - < ci/test_image_delivery.py
mv "$directory/archive.tmp" "$directory/output/$filename"
BUNDLE_PACKAGE_ACTION=manifest package < "$directory/output/$filename" > "$directory/output/manifest.json"
BUNDLE_PACKAGE_ACTION=readme BUNDLE_README_BASE=usage package < docs/image-delivery-usage.md > "$directory/output/README.md"
(cd "$directory/output" && sha256sum "$filename" > SHA256SUMS && sha256sum -c SHA256SUMS)
complete=1
echo 'Bundle four-image archive, actual offline installer and original receipt ready for artifact upload.'
