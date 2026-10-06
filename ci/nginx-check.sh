#!/bin/sh
set -eu

# Exercise the repository configuration, not a built application image.
test "$(id -u)" = '101'
nginx -e /dev/null -t -c "$CI_PROJECT_DIR/deploy/nginx.conf"
nginx -e /dev/null -c "$CI_PROJECT_DIR/deploy/nginx.conf" -g 'daemon off;' &
nginx_pid=$!
trap 'kill -TERM "$nginx_pid" 2>/dev/null || true; wait "$nginx_pid" 2>/dev/null || true' EXIT

ready=false
for attempt in 1 2 3 4 5 6 7 8 9 10; do
  if wget -q -O /dev/null http://127.0.0.1:8080/ 2>/dev/null; then
    ready=true
    break
  fi
  sleep 1
done
test "$ready" = true

# The isolated Python HTTP service has no API routes. A proxied 404 must
# remain a 404, rather than falling back to a successful static response.
response=$(wget -S -O /dev/null http://127.0.0.1:8080/api/ci-missing 2>&1) && {
  echo 'Unexpected successful response for the missing upstream resource.' >&2
  exit 1
}
printf '%s\n' "$response" | grep -q 'HTTP/1.1 404\|HTTP/1.0 404'

kill -QUIT "$nginx_pid"
wait "$nginx_pid"
trap - EXIT
echo 'Nginx configuration, UID 101, static serving, upstream 404 and graceful quit validated.'
