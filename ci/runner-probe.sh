#!/bin/sh
# Read-only inventory. Never dump environment variables, credentials, or Docker info.
set -eu

printf '%s\n' 'Runner inventory only; this is not a quality or container acceptance result.'
if command -v uname >/dev/null 2>&1; then
  printf 'Kernel: '
  uname -s
else
  printf '%s\n' 'Kernel query unavailable.'
fi

for tool in git python3 uv node npm docker; do
  if command -v "$tool" >/dev/null 2>&1; then
    printf '%s: ' "$tool"
    if ! "$tool" --version; then
      printf '%s\n' 'Version query failed.'
    fi
  else
    printf '%s: unavailable in job environment\n' "$tool"
  fi
done

if command -v docker >/dev/null 2>&1; then
  if docker compose version; then
    printf '%s\n' 'Compose command is available.'
  else
    printf '%s\n' 'Compose command is unavailable.'
  fi
  # Suppress daemon diagnostics, which can contain connection details.
  if docker version --format '{{.Server.Version}}' >/dev/null 2>&1; then
    printf '%s\n' 'Docker daemon is reachable from this job.'
  else
    printf '%s\n' 'Docker daemon is not reachable from this job.'
  fi
fi

printf '%s\n' 'For the executor type, inspect the Preparing the ... executor job-log line.'
