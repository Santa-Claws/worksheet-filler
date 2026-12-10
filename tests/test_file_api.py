import io

from docx import Document
from fastapi.testclient import TestClient

from app.main import create_app


def payload():
    doc = Document()
    doc.add_paragraph('What is compression? [Answer Here]')
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = 'Complete the table: force'
    table.cell(0, 1).text = 'Definition'
    table.cell(1, 0).text = 'Compression'
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def test_document_upload_queue_auth_and_csrf(tmp_path):
    app = create_app(data_dir=tmp_path, admin_password='testing-password')
    with TestClient(app) as client:
        assert client.post('/api/document-jobs', json={}).status_code == 401
        assert client.post('/login', data={'password': 'testing-password'}).status_code == 200
        assert client.post('/api/document-jobs', json={}).status_code == 403
        headers = {'X-Document-Request': '1'}
        created = client.post('/api/document-jobs', json={'instructions': 'Use references.'}, headers=headers)
        assert created.status_code == 201, created.text
        job_id = created.json()['id']
        upload = client.post(f'/api/document-jobs/{job_id}/files', files={'file': ('worksheet.docx', payload())},
                             data={'role': 'target'}, headers=headers)
        assert upload.status_code == 201, upload.text
        reference = client.post(f'/api/document-jobs/{job_id}/files', files={'file': ('reference.txt', b'Compression means squeezing.')},
                                data={'role': 'reference'}, headers=headers)
        assert reference.status_code == 201
        response = client.post(f'/api/document-jobs/{job_id}/analyze', headers=headers)
        assert response.status_code == 202, response.text
        operation_id = response.json()['operation_id']
        duplicate = client.post(f'/api/document-jobs/{job_id}/analyze', headers=headers)
        assert duplicate.json()['operation_id'] == operation_id
        assert client.get('/healthz').status_code == 200
        assert client.get('/readyz').status_code == 200
        job = client.get(f'/api/document-jobs/{job_id}').json()
        assert len(job['files']) == 2
        assert job['status'] == 'ANALYZING'
        assert client.get('/api/document-jobs').json()[0]['id'] == job_id
        assert client.post(f'/api/document-jobs/{job_id}/cancel', headers=headers).status_code == 200
        assert client.get(f'/api/document-jobs/{job_id}').json()['status'] == 'CANCELLED'
        assert client.delete(f'/api/document-jobs/{job_id}', headers=headers).status_code == 200
        assert client.get(f'/api/document-jobs/{job_id}').status_code == 404
        assert not app.state.file_store.folder(job_id).exists()


def test_http_full_multifile_flow_download_and_restart(tmp_path):
    import hashlib
    import json
    from worksheet_core.file_operations import FileOperationHandler
    from worksheet_core.worker import OperationRunner

    class FixtureProvider:
        def complete_json(self, messages):
            context = json.loads(messages[-1]['content'])
            return {'answers': [{'target_id': t['target_id'], 'text': 'Squeezing',
                                 'evidence_refs': [context['evidence'][0]['evidence_id']]} for t in context['targets']]}

    app = create_app(data_dir=tmp_path, admin_password='testing-password')
    store = app.state.file_store
    handler = FileOperationHandler(store, provider=FixtureProvider())
    runner = OperationRunner(store.queue, worker_id='integration-worker', lease_seconds=30, handler=handler)
    headers = {'X-Document-Request': '1'}
    with TestClient(app) as client:
        client.post('/login', data={'password': 'testing-password'})
        job_id = client.post('/api/document-jobs', json={'instructions': 'Use supplied text.'}, headers=headers).json()['id']
        for name, role, content in [('one.docx', 'target', payload()), ('two.docx', 'target', payload()),
                                    ('reference.txt', 'reference', b'Compression is squeezing.')]:
            assert client.post(f'/api/document-jobs/{job_id}/files', files={'file': (name, content)},
                               data={'role': role}, headers=headers).status_code == 201
        originals = {f['id']: store.source(job_id, f['id']).read_bytes() for f in store.get(job_id)['files']}
        assert client.post(f'/api/document-jobs/{job_id}/analyze', headers=headers).status_code == 202
        assert runner.run_once()
        registry = client.get(f'/api/document-jobs/{job_id}/targets').json()
        assert registry['counts']['candidate'] == 4
        assert registry['counts']['fillable'] == 4
        assert client.post(f'/api/document-jobs/{job_id}/generate', json={}, headers=headers).status_code == 202
        assert runner.run_once()
        plan = client.get(f'/api/document-jobs/{job_id}/plans/1').json()
        assert len(plan['operations']) == 4
        assert client.post(f'/api/document-jobs/{job_id}/preview', headers=headers).status_code == 202
        assert runner.run_once()
        drafts = client.get(f'/api/document-jobs/{job_id}').json()['artifacts']
        assert len([a for a in drafts if a['kind'] == 'preview_pdf' and a['draft']]) == 2
        approval = {'revision': 1, 'digest': plan['digest']}
        assert client.post(f'/api/document-jobs/{job_id}/approve', json={**approval, 'digest': 'bad'}, headers=headers).status_code == 409
        assert client.post(f'/api/document-jobs/{job_id}/approve', json=approval, headers=headers).status_code == 200
        assert client.post(f'/api/document-jobs/{job_id}/apply', json=approval, headers=headers).status_code == 202
        assert runner.run_once()
        result = client.get(f'/api/document-jobs/{job_id}').json()
        assert result['status'] == 'COMPLETED', result
        outputs = [a for a in result['artifacts'] if a['kind'] == 'completed_docx']
        assert len(outputs) == 2
        for artifact in outputs:
            response = client.get(f"/api/document-jobs/{job_id}/artifacts/{artifact['id']}")
            assert response.status_code == 200
            assert hashlib.sha256(response.content).hexdigest() == artifact['sha256']
            doc = Document(io.BytesIO(response.content))
            assert doc.paragraphs[0].text == 'What is compression? Squeezing'
            assert doc.tables[0].cell(1, 1).text == 'Squeezing'
        for file_id, original in originals.items():
            assert store.source(job_id, file_id).read_bytes() == original
        repeated = client.post(f'/api/document-jobs/{job_id}/apply', json=approval, headers=headers)
        assert repeated.status_code == 202
        assert not runner.run_once()  # immutable-plan idempotency
        patched = client.patch(f'/api/document-jobs/{job_id}/plans/1', json={'answers': {plan['operations'][0]['target_id']: 'Changed'}}, headers=headers)
        assert patched.status_code == 200, patched.text
        assert patched.json()['revision'] == 2
        assert client.post(f'/api/document-jobs/{job_id}/apply', json=approval, headers=headers).status_code == 409
    restarted = create_app(data_dir=tmp_path, admin_password='testing-password')
    with TestClient(restarted) as client:
        assert client.get(f'/api/document-jobs/{job_id}/artifacts/{outputs[0]["id"]}').status_code == 401
        client.post('/login', data={'password': 'testing-password'})
        assert client.get(f'/api/document-jobs/{job_id}').json()['plan_revision'] == 2
