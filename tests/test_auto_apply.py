import json
import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from docx import Document
from fastapi.testclient import TestClient
from fastapi import HTTPException

from app.main import create_app
from test_browser_write_api import FakeProvider
from worksheet_core.document_operations import DocumentOperationHandler


def imported_job(tmp_path, writer, *, blank=False, source_digest=None):
    document = Document()
    for question in ('What happened?', 'Why did it happen?'):
        document.add_paragraph(question)
        document.add_paragraph('[Answer Here]')
    if blank:
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = 'Question'
        table.cell(0, 1).text = 'Answer'
        table.cell(1, 0).text = 'Explain the result'
    source = tmp_path / 'source.docx'
    document.save(source)
    root = tmp_path / 'data'
    app = create_app(root, admin_password='test', writer_request=writer,
                     writer_document_export=lambda: (source.read_bytes(), 'confirmed-doc', source_digest) if source_digest else (source.read_bytes(), 'confirmed-doc'))
    client = TestClient(app)
    client.post('/login', data={'password': 'test'})
    job_id = client.post('/api/jobs/import-current-google-doc').json()['id']
    handler = DocumentOperationHandler(root, provider=FakeProvider())
    def work():
        operation = app.state.store.operations.claim_next('test-worker', lease_seconds=30)
        handler(operation)
        app.state.store.operations.complete(operation.id, 'test-worker')
    work()
    client.post(f'/api/jobs/{job_id}/generate', json={})
    work()
    client.post(f'/api/jobs/{job_id}/approve', json={'answers': {}})
    return client, app, job_id


def success(path, payload):
    return {'status': 'completed', 'verified': True,
            'completed_sequences': [entry['sequence'] for entry in payload['entries']]}


def test_import_persists_google_text_baseline_for_automatic_preflight(tmp_path):
    digest = hashlib.sha256(b'* What happened?\n[Answer Here]').hexdigest()
    calls = []
    def writer(path, payload):
        calls.append(payload)
        return success(path, payload)
    client, app, job_id = imported_job(tmp_path, writer, source_digest=digest)
    assert app.state.store.get(job_id)['source_text_sha256'] == digest
    assert client.post(f'/api/jobs/{job_id}/server-browser/apply', json={}).status_code == 200
    assert calls[0]['sourceTextSha256'] == digest


@pytest.mark.parametrize('digest', ['', 'not-a-hash', 'F' * 64])
def test_real_writer_import_refuses_missing_or_malformed_text_baseline(tmp_path, monkeypatch, digest):
    import httpx
    app = create_app(tmp_path, admin_password='test')
    client = TestClient(app)
    client.post('/login', data={'password': 'test'})
    monkeypatch.setattr('app.main.httpx.get', lambda *args, **kwargs: httpx.Response(200, content=b'unused', headers={
        'x-google-doc-document-id': 'confirmed-doc', 'x-google-doc-source-sha256': digest,
    }))
    result = client.post('/api/jobs/import-current-google-doc')
    assert result.status_code == 503
    assert 'baseline' in result.json()['detail']
    with app.state.store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0


def test_automatic_apply_allows_long_character_typing_batches(tmp_path, monkeypatch):
    client, app, job_id = imported_job(tmp_path, None)
    timeouts = []
    class Reply:
        status_code = 200
        def json(self):
            return {'status': 'completed', 'verified': True, 'completed_sequences': [1, 2]}
    def post(url, *, json, timeout):
        timeouts.append(timeout)
        return Reply()
    monkeypatch.setattr('app.main.httpx.post', post)
    assert client.post(f'/api/jobs/{job_id}/server-browser/apply', json={}).status_code == 200
    assert timeouts == [600]


def test_apply_uses_persisted_target_and_verified_ordered_contract(tmp_path):
    calls = []
    def writer(path, payload):
        calls.append((path, payload))
        return success(path, payload)
    client, app, job_id = imported_job(tmp_path, writer)
    assert app.state.store.get(job_id)['target_document_id'] == 'confirmed-doc'
    assert client.get(f'/api/jobs/{job_id}').json()['target_url'] == 'https://docs.google.com/document/d/confirmed-doc/edit'
    result = client.post(f'/api/jobs/{job_id}/server-browser/apply', json={'settings': {'mode': 'normal'}})
    assert result.status_code == 200
    assert result.json() == {'status': 'COMPLETED', 'verified': True, 'completed_sequences': [1, 2]}
    path, payload = calls[0]
    assert path == '/browser/replace-anchors'
    assert payload['targetUrl'] == 'https://docs.google.com/document/d/confirmed-doc/edit'
    assert payload['settings'] == {'mode': 'normal'}
    assert 'What happened?' in payload['sourceContext']
    assert [e['sequence'] for e in payload['entries']] == [1, 2]
    assert all(set(e) == {'sequence', 'slot_id', 'anchor', 'answer'} and e['anchor'] == '[Answer Here]' for e in payload['entries'])
    status = client.get(f'/api/jobs/{job_id}').json()
    assert status['status'] == 'COMPLETED'
    assert 'Reviewed answer' not in json.dumps(status['events'])
    assert all(any(event['detail'] == f'automatic replacement entry {sequence} verified' for event in status['events']) for sequence in (1, 2))


@pytest.mark.parametrize('reply', [
    {'status': 'completed', 'verified': False, 'completed_sequences': [1, 2]},
    {'status': 'partial', 'verified': True, 'completed_sequences': [1, 2]},
    {'status': 'completed', 'verified': True, 'completed_sequences': [1]},
    {'status': 'completed', 'verified': True, 'completed_sequences': [1, 1, 2]},
    {'status': 'completed', 'verified': True, 'completed_sequences': [True, 2]},
    None,
    RuntimeError('browser disconnected'),
])
def test_uncertain_apply_requires_reimport_and_cannot_be_retried(tmp_path, reply):
    calls = []
    def writer(path, payload):
        calls.append(path)
        if isinstance(reply, Exception):
            raise reply
        return reply
    client, app, job_id = imported_job(tmp_path, writer)
    result = client.post(f'/api/jobs/{job_id}/server-browser/apply', json={})
    assert result.status_code == 409
    assert 'reimport' in result.json()['detail']
    assert client.get(f'/api/jobs/{job_id}').json()['status'] == 'NEEDS_TARGET_REVIEW'
    assert client.post(f'/api/jobs/{job_id}/server-browser/apply', json={}).status_code == 409
    for route in ('server-browser/prepare', 'browser-write/prepare'):
        assert client.post(f'/api/jobs/{job_id}/{route}', json={'target_url': 'https://docs.google.com/document/d/confirmed-doc/edit'}).status_code == 409
    assert calls == ['/browser/replace-anchors']


@pytest.mark.parametrize('writer_error,visible_reason', [
    ('document changed since import; reimport before applying answers', 'document source check failed'),
    ('request body too large', 'writer request exceeded size limit'),
    ('could not export Google Doc text (HTTP 429)', 'document export unavailable'),
])
def test_apply_retains_safe_actionable_failure_reason(tmp_path, writer_error, visible_reason):
    def writer(path, payload):
        raise HTTPException(400, writer_error)
    client, app, job_id = imported_job(tmp_path, writer)
    result = client.post(f'/api/jobs/{job_id}/server-browser/apply', json={})
    assert result.status_code == 409
    assert visible_reason in result.json()['detail']
    job = client.get(f'/api/jobs/{job_id}').json()
    assert job['status'] == 'NEEDS_TARGET_REVIEW'
    assert visible_reason in job['events'][-1]['detail']


def test_readonly_preflight_uses_persisted_target_without_starting_a_write(tmp_path):
    calls = []
    def writer(path, payload):
        calls.append((path, payload))
        return {'status':'ready','documentId':'confirmed-doc','entry_count':2,'source_verified':True}
    client, app, job_id = imported_job(tmp_path, writer)
    result = client.post(f'/api/jobs/{job_id}/server-browser/preflight', json={'settings':{'mode':'normal'}})
    assert result.status_code == 200
    assert result.json()['status'] == 'ready'
    assert calls[0][0] == '/browser/preflight'
    assert calls[0][1]['targetUrl'].endswith('/confirmed-doc/edit')
    assert app.state.store.get(job_id)['status'] == 'APPROVED'
    assert app.state.store.get(job_id)['auto_apply_started'] == 0
    with app.state.store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM automatic_write_claims').fetchone()[0] == 0


def test_readonly_preflight_failure_keeps_approval_and_records_safe_code(tmp_path):
    def writer(path, payload):
        error = HTTPException(400, 'SENSITIVE arbitrary diagnostic')
        error.writer_code = 'INVALID_SETTINGS'
        raise error
    client, app, job_id = imported_job(tmp_path, writer)
    result = client.post(f'/api/jobs/{job_id}/server-browser/preflight', json={})
    assert result.status_code == 409
    assert result.json()['detail']['code'] == 'INVALID_SETTINGS'
    assert result.json()['detail']['mutation_started'] is False
    assert app.state.store.get(job_id)['status'] == 'APPROVED'
    assert 'SENSITIVE' not in json.dumps(app.state.store.events(job_id))


def test_writer_error_code_and_safe_settings_survive_without_document_content(tmp_path, monkeypatch):
    import httpx
    client, app, job_id = imported_job(tmp_path, None)
    monkeypatch.setattr('app.main.httpx.post', lambda *args, **kwargs: httpx.Response(400, json={
        'error':'SENSITIVE document answer','error_code':'SELECTION_FAILED','mutation_started':False,'completed_sequences':[],
    }))
    result = client.post(f'/api/jobs/{job_id}/server-browser/apply', json={'settings':{'mode':'normal','interAnswerDelayMs':1250,'private':'SENSITIVE'}})
    assert result.status_code == 409
    events = json.dumps(app.state.store.events(job_id))
    assert 'SELECTION_FAILED' in events and '1250' in events
    assert 'SENSITIVE' not in events


def test_auto_apply_rejects_unsafe_cells_and_unapproved_jobs(tmp_path):
    client, app, job_id = imported_job(tmp_path, success, blank=True)
    result = client.post(f'/api/jobs/{job_id}/server-browser/apply', json={})
    assert result.status_code == 409
    assert result.json()['detail']['code'] == 'manual_mapping_required'
    assert len(result.json()['detail']['slot_ids']) == 1
    with app.state.store.connect() as db:
        db.execute("UPDATE jobs SET status='NEEDS_ANSWER_REVIEW' WHERE id=?", (job_id,))
    assert client.post(f'/api/jobs/{job_id}/server-browser/apply', json={}).status_code == 409
    client.cookies.clear()
    assert client.post(f'/api/jobs/{job_id}/server-browser/apply', json={}).status_code == 401


@pytest.mark.parametrize('route', ['server-browser/prepare', 'browser-write/prepare', 'server-browser/apply'])
def test_confirmed_document_cannot_be_retargeted(tmp_path, route):
    client, app, job_id = imported_job(tmp_path, success)
    result = client.post(f'/api/jobs/{job_id}/{route}', json={'target_url': 'https://docs.google.com/document/d/other-doc/edit'})
    assert result.status_code in (409, 422)
    assert client.get(f'/api/jobs/{job_id}').json()['status'] == 'APPROVED'


def test_auto_apply_excludes_overlapping_and_manual_writes(tmp_path):
    started, release = Event(), Event()
    calls = []
    def writer(path, payload):
        calls.append(path)
        started.set()
        assert release.wait(10)
        return success(path, payload)
    client, app, job_id = imported_job(tmp_path, writer)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(client.post, f'/api/jobs/{job_id}/server-browser/apply', json={})
        assert started.wait(10)
        try:
            assert client.post(f'/api/jobs/{job_id}/server-browser/apply', json={}).status_code == 409
            assert client.post(f'/api/jobs/{job_id}/server-browser/type', json={'sequence': 1}).status_code == 409
        finally:
            release.set()
        assert first.result().status_code == 200
    assert calls == ['/browser/replace-anchors']
