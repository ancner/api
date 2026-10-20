#!/bin/sh
# Join two process groups before allowing fixtures or services to start.
set -eu
set +x
case "${BROWSER_SUITE:-}" in identity|data) ;; *) exit 2 ;; esac
timing() {
  printf 'build_timing suite=%s phase=%s result=%s elapsed_seconds=%s\n' \
    "$BROWSER_SUITE" "$1" "$2" "$(($(date +%s) - $3))"
}
if [ "${1:-}" = worker ]; then
  script=${2:?}
  phase=${3:?}
  state=${4:?}
  case "$phase" in frontend_proxy|resource_browser) ;; *) exit 2 ;; esac
  started=$(date +%s)
  finish_worker() {
    rc=$?
    trap - EXIT
    result=failure
    if [ "$rc" -eq 0 ]; then result=success; fi
    timing "$phase" "$result" "$started"
    printf '%s\n' "$rc" > "$state/$phase.tmp"
    mv "$state/$phase.tmp" "$state/$phase"
    exit "$rc"
  }
  trap finish_worker EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  sh "$script" "$phase"
  exit 0
fi
test "$#" -eq 1
command -v setsid >/dev/null
script=$1
started=$(date +%s)
umask 077
state=$(mktemp -d)
a=''
b=''
cancelled=0
cleanup() {
  stopping=false
  for pid in "$a" "$b"; do
    if [ -n "$pid" ] && kill -TERM -- "-$pid" 2>/dev/null; then stopping=true; fi
  done
  if [ "$stopping" = true ]; then sleep 1; fi
  for pid in "$a" "$b"; do
    if [ -n "$pid" ]; then
      kill -KILL -- "-$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
  rm -f "$state/frontend_proxy" "$state/resource_browser" \
    "$state/frontend_proxy.tmp" "$state/resource_browser.tmp"
  rmdir "$state"
}
finish() {
  rc=$?
  trap - EXIT
  trap '' INT TERM
  cleanup
  result=failure
  if [ "$rc" -eq 0 ]; then result=success; fi
  timing join "$result" "$started"
  exit "$rc"
}
trap finish EXIT
trap 'cancelled=130' INT
trap 'cancelled=143' TERM
setsid sh "$0" worker "$script" frontend_proxy "$state" &
a=$!
setsid sh "$0" worker "$script" resource_browser "$state" &
b=$!
while :; do
  test "$cancelled" -eq 0 || exit "$cancelled"
  complete=0
  for phase in frontend_proxy resource_browser; do
    if [ -f "$state/$phase" ]; then
      read -r rc < "$state/$phase"
      test "$rc" = 0 || exit 1
      complete=$((complete + 1))
    fi
  done
  if [ "$complete" -eq 2 ]; then break; fi
  kill -0 "$a" 2>/dev/null || test -f "$state/frontend_proxy" || exit 1
  kill -0 "$b" 2>/dev/null || test -f "$state/resource_browser" || exit 1
  sleep 1
done
wait "$a"
a=''
wait "$b"
b=''
