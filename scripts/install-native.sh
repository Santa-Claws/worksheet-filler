#!/bin/bash
# Install only on a dedicated Debian/Ubuntu VM/LXC. Never touches browser units.
set -euo pipefail
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bind=127.0.0.1
port=8080
with_nginx=false
install_packages=false
start=true
usage() {
    printf '%s\n' 'Usage: bash scripts/install-native.sh [options]' \
      '  --source DIR          Source checkout/extracted source (default: script parent)' \
      '  --bind ADDRESS        API bind address (default: 127.0.0.1)' \
      '  --port PORT           API port (default: 8080)' \
      '  --nginx               Configure this dedicated machine to serve port 80' \
      '  --install-packages    Install Debian runtime packages using apt-get' \
      '  --no-start            Install only; restore data before starting services' \
      '  --help                Print this help without changing anything'
}
while (($#)); do
    case "$1" in
      --help|-h) usage; exit 0 ;;
      --source|--bind|--port)
        if (($# < 2)); then printf 'Missing argument: %s\n' "$1" >&2; exit 2; fi
        case "$1" in --source) source_dir=$2;; --bind) bind=$2;; --port) port=$2;; esac
        shift 2 ;;
      --nginx) with_nginx=true; shift ;;
      --install-packages) install_packages=true; shift ;;
      --no-start) start=false; shift ;;
      *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
    esac
done
if [[ ! "$port" =~ ^[0-9]{1,5}$ ]] || ((10#$port < 1024 || 10#$port > 65535)); then
    printf 'Invalid port: use an unprivileged port from 1024 to 65535\n' >&2; exit 2
fi
if [[ ! "$bind" =~ ^[a-zA-Z0-9:._-]+$ ]]; then printf 'Invalid bind address\n' >&2; exit 2; fi
if $with_nginx && [[ "$port" != 8080 || "$bind" != 127.0.0.1 ]]; then
    printf 'The supplied nginx configuration requires --bind 127.0.0.1 --port 8080\n' >&2; exit 2
fi
if [[ $EUID != 0 ]]; then printf 'Run this dedicated-host installer as root.\n' >&2; exit 1; fi
source_dir=$(realpath "$source_dir")
[[ -f "$source_dir/requirements.lock" ]] || { printf 'Missing requirements.lock\n' >&2; exit 2; }
if $install_packages; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y --no-install-recommends python3 python3-venv ca-certificates curl \
      libreoffice-writer bubblewrap util-linux fonts-liberation fonts-dejavu-core
    if $with_nginx; then apt-get install -y --no-install-recommends nginx; fi
fi
if ! id hermit-documents >/dev/null 2>&1; then
    useradd --system --home-dir /var/lib/hermit-document-agent --create-home --shell /usr/sbin/nologin hermit-documents
fi
install -d -m 0755 /opt/hermit-document-agent
install -d -m 0700 -o hermit-documents -g hermit-documents \
  /var/lib/hermit-document-agent /var/lib/hermit-document-agent/tmp /etc/hermit-document-agent
export TMPDIR=/var/lib/hermit-document-agent/tmp
if [[ "$source_dir" != /opt/hermit-document-agent ]]; then
    tar -C "$source_dir" -cf - shared services/api services/worker deploy scripts docs \
      requirements.txt requirements.lock README.md TECHNICAL.md | tar -C /opt/hermit-document-agent -xf -
fi
if [[ ! -x /opt/hermit-document-agent/.venv/bin/python ]]; then
    python3 -m venv /opt/hermit-document-agent/.venv
fi
/opt/hermit-document-agent/.venv/bin/python -m pip install --disable-pip-version-check -r /opt/hermit-document-agent/requirements.lock
# Never regenerate credentials/settings on an update. This password is printed
# nowhere; an operator can retrieve the private file over their admin channel.
python3 -c 'from pathlib import Path; import secrets; p=Path("/etc/hermit-document-agent/admin_password"); p.exists() or p.write_text(secrets.token_urlsafe(24)+"\n")'
if [[ ! -f /etc/hermit-document-agent/service.env ]]; then
    printf '%s\n' \
      'APP_DATA_DIR=/var/lib/hermit-document-agent/data' \
      'TMPDIR=/var/lib/hermit-document-agent/tmp' \
      'APP_SECRET_DIR=/etc/hermit-document-agent' \
      'ADMIN_PASSWORD_FILE=/etc/hermit-document-agent/admin_password' \
      "APP_BIND_HOST=$bind" "APP_PORT=$port" \
      'APP_SECURE_COOKIES=false' 'LLM_PROVIDER=openai-compatible' 'LLM_BASE_URL=' 'LLM_MODEL=' \
      'VISION_MODE=off' 'WORKER_POLL_SECONDS=0.5' 'RENDER_TIMEOUT_SECONDS=120' \
      > /etc/hermit-document-agent/service.env
fi
chown hermit-documents:hermit-documents /etc/hermit-document-agent/admin_password /etc/hermit-document-agent/service.env
chmod 0400 /etc/hermit-document-agent/admin_password
chmod 0600 /etc/hermit-document-agent/service.env
install -m 0644 /opt/hermit-document-agent/deploy/hermit-documents-api.service /etc/systemd/system/
install -m 0644 /opt/hermit-document-agent/deploy/hermit-documents-worker.service /etc/systemd/system/
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/hermit-documents-api.service /etc/systemd/system/hermit-documents-worker.service
if $with_nginx; then
    install -m 0644 /opt/hermit-document-agent/deploy/hermit-documents.nginx.conf /etc/nginx/sites-available/hermit-documents
    ln -sfn /etc/nginx/sites-available/hermit-documents /etc/nginx/sites-enabled/hermit-documents
    if [[ -L /etc/nginx/sites-enabled/default ]]; then unlink /etc/nginx/sites-enabled/default; fi
    nginx -t
fi
if $start; then
    systemctl enable hermit-documents-api hermit-documents-worker
    systemctl restart hermit-documents-api hermit-documents-worker
    if $with_nginx; then systemctl enable nginx; systemctl restart nginx; fi
    printf 'Installed. Verify /readyz and an authenticated upload/download before retiring a source.\n'
else
    printf 'Installed without starting application services. Restore data and credentials, set ownership, then enable/start both units.\n'
fi
