"""Opt-in HTTP acceptance against a real, disposable test deployment.

DOCUMENT_TEST_URL and DOCUMENT_TEST_PASSWORD_FILE must both be supplied.
The suite creates synthetic jobs and never calls a model or online editor.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest
from docx import Document

URL = os.getenv('DOCUMENT_TEST_URL', '')
PASSWORD_FILE = os.getenv('DOCUMENT_TEST_PASSWORD_FILE', '')
pytestmark = pytest.mark.skipif(not URL or not PASSWORD_FILE, reason='Opt-in deployed acceptance requires URL and password file')
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def client():
    with httpx.Client(base_url=URL, timeout=15, headers={'X-Document-Request': '1'}) as client:
        response = client.post('/login', data={'password': Path(PASSWORD_FILE).read_text().strip()})
        assert response.status_code == 303
        yield client


def test_health_is_browser_independent_and_content_requires_auth():
    with httpx.Client(base_url=URL, timeout=10) as anonymous:
        assert anonymous.get('/healthz').json() == {'status': 'ok'}
        assert anonymous.get('/readyz').json()['browser_required'] is False
        assert anonymous.get('/api/document-jobs').status_code == 401
        assert anonymous.get('/api/document-settings').status_code == 401
        assert anonymous.get('/').status_code == 303


def test_frontend_and_private_settings(client):
    html = client.get('/').text
    assert 'Document Completion' in html and '/api/document-jobs' in html
    settings = client.get('/api/document-settings').json()
    assert settings['capabilities']['browser_required'] is False
    assert settings['capabilities']['scan_understanding'] is False
    assert 'api_key' not in settings['reasoning']
    assert client.get('/api/document-jobs/not-an-id').status_code == 404


def test_cross_origin_and_missing_csrf_header_are_rejected(client):
    assert client.post('/api/document-jobs', json={}, headers={'X-Document-Request': ''}).status_code == 403
    assert client.post('/api/document-jobs', json={}, headers={'Origin': 'https://foreign.invalid'}).status_code == 403
    assert client.get('/api/document-jobs').is_success


def test_real_upload_through_verified_download_and_persistent_artifacts(tmp_path):
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/document_smoke.py'), '--url', URL,
                             '--password-file', PASSWORD_FILE, '--outdir', str(tmp_path)],
                            text=True, capture_output=True, timeout=180)
    assert result.returncode == 0, result.stderr
    summary = json.loads((tmp_path / 'smoke-result.json').read_text())
    assert summary['status'] == 'COMPLETED'
    assert summary['mode'] == 'explicit-reviewed-answers'
    assert summary['generation'] is None
    assert summary['verified_docx'] == 2 and summary['preview_pages'] >= 2
    for artifact in summary['artifacts']:
        assert hashlib.sha256(Path(artifact['path']).read_bytes()).hexdigest() == artifact['sha256']
    # A new client/process must be able to retrieve the same immutable result.
    resumed = subprocess.run([sys.executable, str(ROOT / 'scripts/document_smoke.py'), '--url', URL,
                              '--password-file', PASSWORD_FILE, '--outdir', str(tmp_path / 'resumed'),
                              '--resume-job', summary['job_id']], text=True, capture_output=True, timeout=30)
    assert resumed.returncode == 0, resumed.stderr
    manifest = os.getenv('DOCUMENT_TEST_MANIFEST')
    if manifest:
        Path(manifest).write_text(json.dumps(summary, indent=2))


def test_upload_validation_and_cancel_delete_cleanup(client):
    job = client.post('/api/document-jobs', json={'instructions': 'Disposable validation test'}).json()
    base = '/api/document-jobs/' + job['id']
    try:
        invalid = client.post(base + '/files', files={'file': ('bad.docx', b'not a document')}, data={'role': 'target'})
        assert invalid.status_code == 409
        assert client.get(base).json()['files'] == []
        document = Document()
        document.add_paragraph('Synthetic question: [Answer Here]')
        content = io.BytesIO()
        document.save(content)
        assert client.post(base + '/files', files={'file': ('synthetic.docx', content.getvalue())}, data={'role': 'target'}).status_code == 201
        assert client.post(base + '/cancel').status_code == 200
        assert client.post(base + '/analyze').status_code == 409
    finally:
        assert client.delete(base).status_code == 200
        assert client.get(base).status_code == 404
