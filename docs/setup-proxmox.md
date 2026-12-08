# Private VM/container deployment notes

Prefer a small dedicated Linux VM when Chromium's normal sandbox can be enabled. Restricted containers can deny the namespaces Chromium expects; the supplied writer entrypoint uses `--no-sandbox`, so isolate the deployment with a dedicated non-login service account, a private browser-profile directory, a narrow filesystem policy, and private control ports.

The example systemd writer unit assumes application code under `/opt/worksheet-automation` and a dedicated `worksheet-browser` account with state under `/var/lib/worksheet-browser`. These are illustrative application paths, not a complete installer. Provision the account, OS packages, writable directories, API/worker services, and provider credentials explicitly.

Run API, worker, and writer on the same host for the default loopback control URLs, or explicitly configure `BROWSER_WRITER_BASE_URL` and `BROWSER_REMOTE_BASE_URL` with authenticated/private inter-service access. `compose.yaml` alone has not been verified as a complete browser-writing deployment: separate container loopbacks are not shared.

Keep the dashboard bound to loopback or an explicitly trusted interface and reach it through an SSH tunnel or an authenticated HTTPS reverse proxy. Do not publish raw noVNC, VNC, CDP, or writer-control ports.

The browser profile contains the signed-in Google session and must be treated as credential-bearing data. Do not copy it into the repository or into review artifacts. Code-only writer updates can use the existing Node watch process **only while idle**; restarting the full writer service also restarts Chromium and can lose the login. Never deploy while a write operation is active.
