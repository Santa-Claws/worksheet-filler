#!/bin/sh
set -eu
mkdir -p "${BROWSER_PROFILE_DIR:-/browser-profile}"
Xvfb "${DISPLAY:-:99}" -screen 0 1440x900x24 &
fluxbox >/tmp/fluxbox.log 2>&1 &
x11vnc -localhost -display "${DISPLAY:-:99}" -forever -shared -rfbport 5900 >/tmp/x11vnc.log 2>&1 &
websockify --web=/usr/share/novnc 127.0.0.1:6080 localhost:5900 >/tmp/novnc.log 2>&1 &
chromium --no-first-run --disable-dev-shm-usage --no-sandbox --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir="${BROWSER_PROFILE_DIR:-/browser-profile}" about:blank >/tmp/chromium.log 2>&1 &
# Reload the HTTP worker after code updates without killing Chromium or its login.
# Deploy only when no typing operation is active.
exec node --watch src/server.js
