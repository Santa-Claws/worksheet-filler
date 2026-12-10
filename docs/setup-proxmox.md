# Private VM/container deployment notes

> **File-first default:** use [file-first operations](file-first-operations.md) and the `hermit-documents-*` units. The notes below describe the preserved optional browser subsystem. The base API/worker no longer require its namespace or lifecycle.

## Ownership and lifecycle

Prefer a dedicated Linux VM where Chromium's normal sandbox can be enabled. Restricted containers can deny its required namespaces; the supplied browser entrypoint uses `--no-sandbox`. Isolate it with a non-login service account, narrow filesystem access, and private control ports. It is not safe to treat the browser or CDP as an untrusted multi-user service.

There are two independent services:

- **browser** owns Xvfb, fluxbox, Chromium, VNC/noVNC, and the persistent profile. It holds an exclusive profile lock and restores the previous session. On termination its supervisor verifies the CDP browser PID matches its own child, requests `Browser.close`, waits for its exit with X still running, then terminates and reaps the display/remote-access children. If clean CDP closure is unavailable it signals only its own Chromium process. Allow 120 seconds before forced cleanup.
- **writer** runs only Node and attaches to CDP on `127.0.0.1:9222`. It neither launches nor closes the browser. Code updates require an explicit, idle-only writer restart, not Node watch mode. Restarting writer must leave the browser PID unchanged.

API and worker code updates do not require restarting either service. Browser updates, host shutdowns, and profile migration are separate maintenance operations. Restoring browser state does **not** guarantee Google authentication survives: Google can expire or revoke sessions, require reauthentication, or enforce organizational policy independently.

The profile is credential-bearing data. Keep it out of repositories, logs, support bundles, and test artifacts. The browser uses `umask 077`, requires profile ownership by its own account, and sets its directory to `0700`. Preserve the browser account's HOME and any OS keyring configuration as well as the profile path; do not change encryption/keyring settings casually. Do not run two browsers against one profile or place it on a shared network filesystem.

The supervisor uses `flock` plus Chromium's singleton protocol. It **fails closed** when `SingletonLock` exists, including a dangling symlink. It never deletes `Singleton*`. After a crash, inspect the lock's hostname/PID and verify no browser on any relevant host/PID namespace owns that profile. Only after that verification and an offline private backup should an operator remove confirmed-stale singleton artifacts. Never automate `rm -f Singleton*` or repeatedly launch competing instances.

## systemd examples

### Capacity checks

Measure the guest's effective cgroup memory limit, swap usage and memory/I/O pressure before blaming browser selectors or increasing timeouts. Host free RAM does not give a memory-limited guest automatic headroom; inspect ancestor limits when a payload cgroup reports `memory.max=max`. Several Google Docs tabs plus the provider CLI can exceed a small guest budget. In the measured deployment, raising only the application guest from 2 GiB to 4 GiB online relieved a constrained working-set budget without restarting Chromium or changing swap capacity. Treat 4 GiB as a practical starting point for a few active documents, not a guarantee for arbitrary tab/OCR workloads. Preserve verification and manage only application-owned test tabs; do not close user documents to hide capacity problems.

`deploy/worksheet-browser.service` and `deploy/worksheet-writer.service` assume code under `/opt/worksheet-automation`, a `worksheet-browser` account, and HOME `/var/lib/worksheet-browser` with profile `/var/lib/worksheet-browser/profile`. These are illustrative application paths, not a complete installer. Provision Node 22 (including its built-in fetch/WebSocket APIs), Node dependencies, and OS packages explicitly: Chromium, Bash, util-linux (`flock`), Xvfb, x11-utils (`xdpyinfo`), fluxbox, x11vnc, noVNC, and websockify. Make both entrypoints executable. An isolated Node runtime can be selected through a service-local PATH drop-in without replacing the global Node/provider environment.

When deploying a curated public source manifest directly rather than cloning Git, explicitly validate service-account read/traverse permissions. Editing tools can leave ordinary source files mode `0600`; normalize only the intended public source to `0644` (entrypoints/executables `0755`) and test imports as the actual writer/worker users. Never recursively relax permissions on profiles, secret directories or private app data.

For a **new** deployment, provision the state directories owned by the service account with mode `0700`, install both units, then:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now worksheet-browser.service
curl --fail http://127.0.0.1:9222/json/version
sudo systemctl enable --now worksheet-writer.service
```

The writer has `Requires`/`After` on browser, with no reverse dependency or `PartOf`. Stopping/restarting writer does not propagate to browser. An explicit browser stop can stop writer; after browser maintenance start writer again explicitly. Startup ordering is not CDP readiness: wait for the version endpoint before accepting work. Browser `KillMode=mixed` lets the supervisor flush Chromium before systemd's final control-group kill. API/worker units are not dependencies and need no changes.

Run all services on the same host to use default loopback URLs. Keep writer bound to `127.0.0.1:3100`, CDP to `127.0.0.1:9222`, VNC to loopback port 5900, and noVNC to `127.0.0.1:6080`. Reach the authenticated dashboard via an SSH tunnel or an authenticated HTTPS reverse proxy; never publish raw browser/control ports.

### Migration from the legacy combined writer (maintenance only)

Do not apply these steps during a write, and do not test a service restart against a signed-in browser without explicit operator approval.

1. Drain/disable new browser jobs and verify no typing is active. Record the current browser PID, service account, HOME, profile path, and permissions without reading cookies, credentials, or environment secrets. Confirm the live Chromium `--user-data-dir` matches `BROWSER_PROFILE_DIR`; do not assume the default path.
2. Stage the new entrypoints and unit files without starting a second browser. Review any local unit overrides. Preserve the existing account, HOME, profile path and permissions. Installing files or running `daemon-reload` is not a browser migration.
3. Arrange a controlled exit of the **existing** Chromium while its display is still running: use Chromium's Exit action through authenticated remote access, or a PID-verified CDP `Browser.close`. If neither is available, SIGTERM only the verified main browser PID; this fallback may leave singleton artifacts and require the manual recovery checks above. Wait for exit and confirm all browser processes using that profile are gone. Do not use broad `pkill` commands. Only then stop the old combined writer unit. Its old control-group shutdown would otherwise signal Chromium and the display simultaneously.
4. Take an **offline**, access-restricted backup of the profile and required account/keyring state outside the repository. Do not copy active databases, delete the original profile, change ownership to a new account, or remove singleton locks without the owner checks above.
5. Install/reload the split units if not already staged. Start browser with the **same** existing profile, wait for CDP readiness, then start writer. Confirm the profile argument and directory ownership again. Inspect login state manually through the authenticated dashboard; do not write into an existing real document to test the migration.
6. When idle, record the new browser PID, restart **only writer**, and verify that PID and the signed-in session remain unchanged. Validate typing only in an explicitly disposable test document. Leave API/worker running; no host reboot is required.

Rollback also requires an orderly browser exit: stop split writer, stop split browser, verify processes are gone, then restore the legacy entrypoint/unit against the preserved profile. Never run both arrangements at once. Keep the offline backup until manual verification is complete.

## Compose networking and updates

Compose runs browser as the network-namespace owner; API, worker, and writer use `network_mode: service:browser`. This deliberately shares **networking only**, not process namespaces or the browser-profile volume. Only browser mounts that volume. All internal control endpoints stay loopback-only; they are not made reachable over the Docker bridge. Only dashboard port 8080 is published by browser, bound to host loopback by default. API still serves that port inside the shared namespace. Startup depends on a CDP healthcheck.

This is a trust-domain tradeoff: all four application containers can reach the privileged loopback controls. A compromised backend is not isolated from CDP by this design; authenticated controls would be required before separating namespaces over a bridge. Do not attach untrusted containers to this namespace or publish 3100/5900/6080/9222. Host port mapping for the dashboard lives on browser because Docker cannot publish ports from namespace-sharing containers.

For an idle-only writer update, build and replace **only writer**:

```sh
docker compose build writer
docker compose up -d --no-deps writer
```

Do not use a blanket `docker compose down`, `restart`, `up --force-recreate`, or `down -v` for a code-only update. Recreating browser changes the shared namespace and is planned maintenance: drain work, stop dependent containers, allow browser its full graceful-stop interval, recreate browser, then recreate API/worker/writer so all attach to its new namespace. Do not rely on dependency startup ordering to repair existing namespace attachments automatically. Normal API/worker/writer restarts leave browser alive; replacing the namespace owner necessarily couples network maintenance to the backend.

Use the named persistent profile volume; never share it between Compose projects. Migrating an existing profile into Docker requires an offline backup/import and matching numeric ownership for the image's service account, preserving HOME/keyring compatibility. A newly created empty volume is not a migration and will require login. The Compose definition has configuration/probe tests, not a verified production container migration.

## Diagnosing apparent lost login safely

First compare the configured profile path, actual Chromium argument, filesystem persistence, account ownership, and singleton owner. Review service-manager start/stop history separately from credential databases. A combined Node/browser control group explains why a writer service restart also terminates the browser; it is a lifecycle risk, not proof that profile data was lost. A `profile.exit_type` value of `Crashed` while Chromium is running is not by itself evidence of a previous crash. If the same persistent profile is in use, distinguish Google session expiry/revocation from a changed path or unclean shutdown; neither cause can be established merely by a login prompt. Never read/export Cookies or Login Data to diagnose this.
