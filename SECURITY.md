# Security and private-data policy

This is a single-user self-hosted prototype, not a service hardened for public-Internet access. Making this source repository public does not make a deployment safe to expose publicly.

## Never commit

- Passwords, API keys, tokens, provider authentication files, or `.env` files containing values.
- Google browser profiles, cookies, storage-state files, or Codex account state.
- Real worksheets, DOCX/PDF uploads, embedded images, screenshots, generated answers, or exported artifacts.
- Runtime SQLite databases, operation logs, E2E reports, live document IDs, or private deployment notes.

Tests should generate synthetic documents under temporary directories. Do not add real, redacted, or fixture DOCX binaries to Git. `.gitignore` is a convenience, not a security boundary: inspect staged files and scan proposed commits before publishing.

## Deployment boundaries

- Keep dashboard access behind trusted private access, an SSH tunnel, or a properly authenticated HTTPS reverse proxy.
- Never publicly expose the raw writer, CDP, VNC, or noVNC endpoints. They can control a logged-in browser.
- Treat the persistent Google browser profile and model-provider configuration as credentials.
- The example entrypoint uses Chromium `--no-sandbox`; isolate it accordingly. Do not treat service-account isolation as equivalent to Chromium's sandbox.
- Read the technical guide's limitations before relying on authentication, session expiry, CSRF handling, target selection, or operation recovery.
- Do not update/reload the writer during an active write. Partial writes are not transactional and must be reconciled rather than blindly replayed.

## Review and disclosure

Do not put credentials, real worksheet content, private addresses, or live browser screenshots in public issues. Report a security concern privately to the repository owner through a trusted channel available to you. Include a minimal synthetic reproduction instead of private source documents.

Release preparation scans are a point-in-time check, not a guarantee that no sensitive data or vulnerability can ever be present. Dependency advisories, Google UI changes, and external verification-export failures require continued review.
