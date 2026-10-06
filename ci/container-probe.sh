#!/bin/sh
set -eu

docker --version
docker compose version
case "${DOCKER_HOST:-}" in
  '') echo 'Docker endpoint: client default (no DOCKER_HOST configured).' ;;
  unix://*) echo 'Docker endpoint: configured Unix socket.' ;;
  tcp://*) echo 'Docker endpoint: configured TCP endpoint.' ;;
  ssh://*) echo 'Docker endpoint: configured SSH endpoint.' ;;
  *) echo 'Docker endpoint: other configured endpoint type.' ;;
esac
if [ -n "${DOCKER_TLS_VERIFY:-}" ]; then
  echo 'DOCKER_TLS_VERIFY is set.'
else
  echo 'DOCKER_TLS_VERIFY is not set.'
fi
if [ -n "${DOCKER_CERT_PATH:-}" ]; then
  echo 'DOCKER_CERT_PATH is set; certificate content and paths are not printed.'
fi
if [ -S /var/run/docker.sock ]; then
  echo 'Default Docker socket exists.'
  if [ -r /var/run/docker.sock ] && [ -w /var/run/docker.sock ]; then
    echo 'Default Docker socket has read/write access for this task user.'
  else
    echo 'Default Docker socket lacks read/write access for this task user.'
  fi
else
  echo 'Default Docker socket is absent.'
fi
if getent hosts docker >/dev/null 2>&1; then
  echo 'Job service alias docker resolves; this alone does not prove a running daemon.'
else
  echo 'Job service alias docker does not resolve.'
fi

probe_dir=$(mktemp -d)
probe_tag="api-ci-probe:${CI_PROJECT_ID:?}-${CI_PIPELINE_ID:?}-${CI_JOB_ID:?}"
image_created=false
cleanup() {
  if [ "$image_created" = true ]; then
    docker image rm "$probe_tag" >/dev/null 2>&1 || true
  fi
  rm -rf "$probe_dir"
}
trap cleanup EXIT

# Do not print connection error text: configured endpoints may contain secrets.
if ! timeout 15 docker version --format '{{.Server.Version}}' >"$probe_dir/engine.log" 2>&1; then
  if grep -qi 'permission denied' "$probe_dir/engine.log"; then
    echo 'ENGINE_ACCESS=blocked: permission denied.'
  elif grep -qi 'certificate\|tls' "$probe_dir/engine.log"; then
    echo 'ENGINE_ACCESS=blocked: TLS/certificate configuration needs review.'
  else
    echo 'ENGINE_ACCESS=blocked: endpoint unreachable or not configured.'
  fi
  echo 'BUILD_CAPABILITY=unknown; administrator configuration is needed to select the supported build method.'
  if [ "${CI_REQUIRE_DOCKER:-0}" = 1 ]; then
    exit 1
  fi
  exit 0
fi
echo 'ENGINE_ACCESS=available.'
printf 'FROM scratch\nLABEL api.ci.probe=true\n' >"$probe_dir/Dockerfile"
image_created=true
if ! timeout 90 docker build --network none --no-cache -t "$probe_tag" "$probe_dir" >"$probe_dir/build.log" 2>&1; then
  echo 'BUILD_CAPABILITY=failed: minimal build did not complete; no application image was built.' >&2
  exit 1
fi
test "$(docker image inspect --format '{{index .Config.Labels "api.ci.probe"}}' "$probe_tag")" = true
echo 'BUILD_CAPABILITY=verified: minimal scratch image built and inspected.'
echo 'Application Dockerfile build and Compose runtime acceptance still require separate tests.'
