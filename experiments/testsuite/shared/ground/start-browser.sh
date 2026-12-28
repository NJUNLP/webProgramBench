#!/bin/sh
set -eu
TMPDIR=/tmp google-chrome \
  --no-sandbox --disable-dev-shm-usage --ozone-platform=x11 \
  --no-first-run --no-default-browser-check --disable-background-networking \
  --use-gl=angle --use-angle=swiftshader --disable-extensions --disable-quic --disable-sync \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 \
  --user-data-dir=/tmp/chrome --window-size=1920,1080 \
  http://website.test \
  >/workspace/chrome.log 2>&1 </dev/null &
printf 'Chrome launched with PID %s on DISPLAY=%s\n' "$!" "$DISPLAY"
