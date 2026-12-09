#!/bin/bash
# This service alone owns the profile and display. Never run it in the writer unit.
set -euo pipefail
umask 077
export DISPLAY="${DISPLAY:-:99}"
profile="${BROWSER_PROFILE_DIR:-/browser-profile}"
if [[ -L "$profile" ]]; then
    echo 'Browser profile must not be a symlink' >&2
    exit 1
fi
mkdir -p "$profile"
if [[ "$(stat -c %u "$profile")" != "$(id -u)" ]]; then
    echo 'Browser profile must belong to the browser service account' >&2
    exit 1
fi
chmod 700 "$profile"
# Advisory lock is in addition to Chromium's own singleton protocol. Never remove
# Singleton* automatically: even an apparently stale lock may belong to a live
# browser in another PID namespace or on another host.
exec 9>"$profile/.worksheet-browser.lock"
if ! flock -n 9; then
    echo 'Browser profile is already managed by another browser service' >&2
    exit 1
fi
if [[ -e "$profile/SingletonLock" || -L "$profile/SingletonLock" ]]; then
    echo 'Browser profile has a SingletonLock; confirm its owner is stopped before manual recovery' >&2
    exit 1
fi

children=()
chrome=''
shutdown() {
    trap '' TERM INT
    # Browser.close is a clean session shutdown; SIGTERM alone can leave a
    # SingletonLock even after Chromium exits. Verify the CDP browser PID first
    # so a conflicting listener can never cause us to close another browser.
    # X remains available until Chrome exits. The manager sets the outer deadline.
    if [[ -n "$chrome" ]]; then
        if ! node - "$chrome" <<'JS'
const expectedPid = Number(process.argv[2]);
setTimeout(() => process.exit(1), 5000);
(async () => {
    const response = await fetch('http://127.0.0.1:9222/json/version', { signal: AbortSignal.timeout(3000) });
    if (!response.ok) throw new Error('CDP unavailable');
    const { webSocketDebuggerUrl } = await response.json();
    const endpoint = new URL(webSocketDebuggerUrl);
    if (endpoint.protocol !== 'ws:' || endpoint.hostname !== '127.0.0.1' || endpoint.port !== '9222') {
        throw new Error('Unexpected CDP endpoint');
    }
    const socket = new WebSocket(endpoint);
    let closing = false;
    socket.addEventListener('open', () => socket.send(JSON.stringify({ id: 1, method: 'SystemInfo.getProcessInfo' })));
    socket.addEventListener('message', ({ data }) => {
        const message = JSON.parse(data);
        if (message.id === 1) {
            if (!message.result?.processInfo?.some(p => p.type === 'browser' && Number(p.id) === expectedPid)) {
                process.exit(1);
            }
            closing = true;
            socket.send(JSON.stringify({ id: 2, method: 'Browser.close' }));
        } else if (message.id === 2) {
            process.exit(message.error ? 1 : 0);
        }
    });
    socket.addEventListener('close', () => process.exit(closing ? 0 : 1));
    socket.addEventListener('error', () => process.exit(1));
})().catch(() => process.exit(1));
JS
        then
            echo 'Clean browser close unavailable; signaling only the owned Chromium process' >&2
            kill -TERM "$chrome" 2>/dev/null || true
        fi
        wait "$chrome" 2>/dev/null || true
    fi
    for pid in "${children[@]}"; do kill -TERM "$pid" 2>/dev/null || true; done
    for pid in "${children[@]}"; do wait "$pid" 2>/dev/null || true; done
}
trap 'exit 0' TERM INT
trap shutdown EXIT

Xvfb "$DISPLAY" -screen 0 1440x900x24 -nolisten tcp &
children+=("$!")
ready=false
for ((attempt=0; attempt<100; attempt++)); do
    if xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then ready=true; break; fi
    kill -0 "${children[0]}" 2>/dev/null || exit 1
    sleep 0.1
done
if [[ "$ready" != true ]]; then echo 'Browser display did not become ready' >&2; exit 1; fi
fluxbox &
children+=("$!")
x11vnc -localhost -display "$DISPLAY" -forever -shared -rfbport 5900 &
children+=("$!")
websockify --web=/usr/share/novnc 127.0.0.1:6080 localhost:5900 &
children+=("$!")
chromium --no-first-run --disable-dev-shm-usage --no-sandbox \
    --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 \
    --user-data-dir="$profile" --restore-last-session &
chrome=$!
# Any failed component tears down the stack cleanly; init/systemd reaps orphans.
wait -n "$chrome" "${children[@]}" || true
exit 1