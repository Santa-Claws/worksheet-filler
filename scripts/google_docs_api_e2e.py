"""Opt-in deployment-host test: fresh Google Doc -> real worker -> approved apply.

Uses a short-lived local dashboard session and deletes it in finally. Never reads
Google cookies, passwords, or existing document content. Run from repository root.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request


def contextual_drafts_match(answers: list[str]) -> bool:
    """Check explicit facts for this fixed fixture, not arbitrary model prose."""
    return bool(len(answers) == 3
                and re.search(r'\b(?:trial\s+)?A\b', answers[0], re.I)
                and re.search(r'\b4\s*cm\b', answers[0], re.I)
                and answers[1].strip() == 'Café ✓\n水'
                and re.search(r'\b3\s*cm\b', answers[2], re.I))


def reviewed_fixture_answers(job: dict, manifest: dict) -> dict[str, str]:
    if not manifest.get('created_by_suite') or manifest.get('status') != 'prepared':
        raise ValueError('only prepared suite-owned documents are eligible')
    if job.get('target_document_id') != manifest.get('documentId'):
        raise ValueError('import target does not match suite document')
    slots = job['analysis']['analysis']['answer_slots']
    entries = manifest['entries']
    if len(slots) != len(entries) or any(slot['placeholder'] != '[Answer Here]' for slot in slots):
        raise ValueError('fixture slot mapping differs from approved test case')
    return {slot['slot_id']: entry['answer'] for slot, entry in zip(slots, entries)}


def run() -> None:
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'E2E_PREPARE_ONLY': '1'}
    preparation = subprocess.run(['node', 'scripts/google_docs_e2e.mjs'], cwd=root,
                                 env=env, capture_output=True, text=True, timeout=180)
    if preparation.returncode:
        raise RuntimeError('fresh fixture preparation failed: ' + preparation.stdout[-1000:])
    info = json.loads(preparation.stdout.strip().splitlines()[-1])
    manifest_path = Path(info['reportPath'])
    manifest = json.loads(manifest_path.read_text())
    if not manifest.get('created_by_suite') or manifest.get('status') != 'prepared':
        raise RuntimeError('fresh fixture did not produce an owned prepared manifest')
    report_path = manifest_path.with_name(manifest_path.stem + '-api.json')
    report = {'documentId': manifest['documentId'], 'fixtureReport': str(manifest_path), 'status': 'running'}
    db_path = Path(os.getenv('APP_DATA_DIR', '/var/lib/worksheet-automation')) / 'worksheet.db'
    token = secrets.token_urlsafe(32)
    with sqlite3.connect(db_path) as db:
        db.execute('INSERT INTO sessions VALUES (?, ?)', (token, int(time.time()) + 1200))

    def request(path: str, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request('http://127.0.0.1' + path, data=data,
                                     headers={'Cookie': 'worksheet_session=' + token,
                                              'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=650) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f'API {path}: HTTP {exc.code}') from exc

    def wait_job(job_id: str, expected: str, timeout=240):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = request('/api/jobs/' + job_id)
            if job['status'] == expected:
                return job
            if job['status'] in ('FAILED', 'CANCELLED', 'NEEDS_TARGET_REVIEW'):
                raise RuntimeError('test job reached ' + job['status'])
            time.sleep(1)
        raise RuntimeError('timed out waiting for ' + expected)

    try:
        imported = request('/api/jobs/import-current-google-doc', {})
        if imported['target_url'] != manifest['targetUrl']:
            raise RuntimeError('import selected a different document; refusing to approve or write')
        job_id = imported['id']
        report['jobId'] = job_id
        parsed = wait_job(job_id, 'PARSED')
        report['analysisPassed'] = True
        parsed['target_document_id'] = manifest['documentId']
        answers = reviewed_fixture_answers(parsed, manifest)
        request(f'/api/jobs/{job_id}/generate', {'preset': 'direct', 'additional_instruction': 'Use the supplied document context. Answer briefly.'})
        generated = wait_job(job_id, 'NEEDS_ANSWER_REVIEW')
        if len(generated['answers']) != len(answers) or not all(a.get('answer') for a in generated['answers']):
            raise RuntimeError('real provider did not produce all fixture drafts')
        report['generationPassed'] = True
        report['generatedAnswers'] = generated['answers']
        if not contextual_drafts_match([entry['answer'] for entry in generated['answers']]):
            raise RuntimeError('generated drafts did not match the contextual fixture facts')
        report['contextualFactsVerified'] = True
        # Deliberately review to deterministic known answers before mutation.
        request(f'/api/jobs/{job_id}/approve', {'answers': answers})
        report['approvalPassed'] = True
        result = request(f'/api/jobs/{job_id}/server-browser/apply', {'settings': {
            'mode': 'character_by_character', 'minDelayMs': 1, 'maxDelayMs': 3,
            'pauseIntensity': 0, 'interAnswerDelayMs': 0, 'typoRate': 0,
        }})
        if result != {'status': 'COMPLETED', 'verified': True, 'completed_sequences': list(range(1, len(answers) + 1))}:
            raise RuntimeError('API did not confirm complete verified replacement')
        report['applyResult'] = result
        if request('/api/jobs/' + job_id)['status'] != 'COMPLETED':
            raise RuntimeError('completion not persisted')
        verification = subprocess.run(['node', 'scripts/google_docs_verify.mjs', str(manifest_path)],
                                      cwd=root, capture_output=True, text=True, timeout=150)
        if verification.returncode:
            raise RuntimeError('independent final export verification failed: ' + verification.stdout[-500:])
        report['finalExportVerified'] = True
        report['status'] = 'passed'
    except Exception as exc:
        report['status'] = 'failed'
        report['error'] = str(exc)
        raise
    finally:
        with sqlite3.connect(db_path) as db:
            db.execute('DELETE FROM sessions WHERE token=?', (token,))
        report_path.write_text(json.dumps(report, indent=2))
        report_path.chmod(0o600)
        print(json.dumps({'status': report['status'], 'documentId': manifest['documentId'], 'reportPath': str(report_path), 'error': report.get('error')}))


if __name__ == '__main__':
    run()
