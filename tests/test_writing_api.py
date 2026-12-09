import json

from test_auto_apply import imported_job


def test_durable_apply_enqueues_without_waiting_for_browser_input_and_exposes_safe_progress(tmp_path):
    calls = []
    defaults = {'mode': 'character_by_character', 'minDelayMs': 20, 'maxDelayMs': 65, 'typoRate': 0, 'interAnswerDelayMs': 0}
    def writer(path, payload):
        calls.append((path, payload))
        assert path == '/typing-settings', 'HTTP start must not execute document writes'
        return {'settings': defaults}
    client, app, job = imported_job(tmp_path, writer, source_digest='a' * 64)
    assert client.get(f'/api/jobs/{job}/writing').json() == {'status': 'idle'}
    response = client.post(f'/api/jobs/{job}/writing', json={'settings': {}})
    assert response.status_code == 202
    status = response.json()
    assert status['status'] == 'queued'
    assert status['completed'] == 0 and status['total'] == 2
    assert status['settings'] == defaults
    assert app.state.store.get(job)['status'] == 'BROWSER_WRITING'
    assert len(calls) == 1
    with app.state.store.connect() as db:
        assert db.execute("SELECT kind FROM operations WHERE id=?", (status['operation_id'],)).fetchone()[0] == 'browser_write'
    assert 'Reviewed answer' not in json.dumps(status)
    assert client.post(f'/api/jobs/{job}/writing', json={}).status_code == 409
    assert client.post(f'/api/jobs/{job}/writing/cancel').json()['cancel_requested'] is True
    client.cookies.clear()
    assert client.get(f'/api/jobs/{job}/writing').status_code == 401
    assert client.get('/api/browser/status').status_code == 401


def test_global_durable_claim_blocks_legacy_write_to_another_document(tmp_path):
    calls = []
    def writer(path, payload):
        calls.append(path)
        if path == '/typing-settings':
            return {'settings': {'mode': 'character_by_character', 'typoRate': 0}}
        return {'status': 'completed', 'verified': True, 'completed_sequences': [1, 2]}
    first, app, one = imported_job(tmp_path, writer, source_digest='a' * 64)
    second, _, two = imported_job(tmp_path, writer, source_digest='a' * 64)
    with app.state.store.connect() as db:
        db.execute('UPDATE jobs SET target_document_id=? WHERE id=?', ('test-other-document', two))
    assert first.post(f'/api/jobs/{one}/writing', json={}).status_code == 202
    response = second.post(f'/api/jobs/{two}/server-browser/apply', json={})
    assert response.status_code == 409
    assert '/browser/replace-anchors' not in calls
    assert app.state.store.get(two)['status'] == 'APPROVED'
