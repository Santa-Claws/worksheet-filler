from pathlib import Path
import subprocess

ROOT = Path(__file__).parents[1]


def test_native_installer_help_does_not_change_system():
    result = subprocess.run(['bash', str(ROOT / 'scripts/install-native.sh'), '--help'], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    for flag in ('--source', '--nginx', '--no-start', '--install-packages'):
        assert flag in result.stdout


def test_native_installer_rejects_bad_arguments_before_installation():
    result = subprocess.run(['bash', str(ROOT / 'scripts/install-native.sh'), '--port', 'not-a-port'], text=True, capture_output=True)
    assert result.returncode == 2
    assert 'Invalid port' in result.stderr


def test_ui_smoke_cli_can_show_help_without_browser_or_credentials():
    result = subprocess.run(['node', str(ROOT / 'scripts/document_ui_smoke.mjs'), '--help'], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    for flag in ('--url', '--password-file', '--job-id', '--outdir'):
        assert flag in result.stdout


def test_proxy_preserves_origin_and_bounds_uploads():
    config = (ROOT / 'deploy/hermit-documents.nginx.conf').read_text()
    assert 'listen 80 default_server;' in config
    assert 'proxy_pass http://127.0.0.1:8080;' in config
    assert 'proxy_set_header Host $host;' in config
    assert 'client_max_body_size 51m;' in config
    assert '9222' not in config and '6080' not in config
    assert 'proxy_read_timeout 60s;' in config
