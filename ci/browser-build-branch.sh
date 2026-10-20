#!/bin/sh
set -eu
set +x
case "${1:-}" in
  frontend_proxy)
    docker build --pull -t "$BROWSER_FRONTEND_IMAGE" -f deploy/frontend.Dockerfile .
    docker build --pull -t "$BROWSER_PROXY_IMAGE" -f deploy/test-browser-proxy.Dockerfile .
    ;;
  resource_browser)
    mkdir -p "$resource_directory"
    echo 'Downloading pinned private browser resource; authentication is not printed.'
    docker run --rm -i --log-driver none --read-only --tmpfs /tmp:size=192m \
      --memory 512m --cpus 1 --cap-drop ALL --security-opt no-new-privileges \
      -e CI_API_V4_URL -e CI_PROJECT_ID -e CI_JOB_TOKEN --entrypoint python \
      "$BROWSER_BACKEND_IMAGE" /browser-resource-download.py < ci/browser-resources.json \
      > "$resource_directory/chrome-headless-shell-linux64.zip"
    docker build --pull --build-context "browser-assets=$resource_directory" \
      -t "$BROWSER_TEST_IMAGE" -f deploy/test-browser.Dockerfile .
    ;;
  *) exit 2 ;;
esac
