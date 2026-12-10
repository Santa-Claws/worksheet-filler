"""Actual HTTP smoke with generated private fixtures, never a fake model deployment."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import time

from docx import Document
import httpx
from pypdf import PdfReader


def fixture() -> bytes:
    document = Document()
    p = document.add_paragraph()
    p.add_run('Define compression: ').bold = True
    p.add_run('[Answer')
    p.add_run(' Here]')
    document.add_paragraph('Complete the following table of forces.')
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = 'Force'
    table.cell(0, 1).text = 'Definition'
    table.cell(1, 0).text = 'Compression'
    reference = document.add_table(rows=1, cols=2)
    reference.cell(0, 0).text = 'Reference value'
    reference.cell(0, 1).text = 'Keep this unchanged'
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8080')
    parser.add_argument('--password-file', required=True, type=Path)
    parser.add_argument('--outdir', required=True, type=Path)
    parser.add_argument('--generate', action='store_true', help='Use the real configured provider instead of explicit reviewed synthetic answers.')
    parser.add_argument('--resume-job', help='Verify an existing smoke job after service restart.')
    args = parser.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with httpx.Client(base_url=args.url, timeout=15, headers={'X-Document-Request': '1'}) as client:
        response = client.post('/login', data={'password': args.password_file.read_text().strip()})
        if response.status_code != 303:
            raise RuntimeError('LOGIN_FAILED')
        def request(path, method='GET', **kwargs):
            response = client.request(method, path, **kwargs)
            if not response.is_success:
                raise RuntimeError(f'HTTP {response.status_code}: {response.text[:200]}')
            return response.json()
        def wait(job_id, expected):
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                job = request('/api/document-jobs/' + job_id)
                if job['status'] in expected:
                    return job
                if job['status'] in {'FAILED', 'CANCELLED', 'NEEDS_INPUT'}:
                    raise RuntimeError('JOB_' + job['status'] + ': ' + str(job.get('error')))
                time.sleep(.25)
            raise RuntimeError('SMOKE_TIMEOUT')
        if args.resume_job:
            job_id = args.resume_job
            job = request('/api/document-jobs/' + job_id)
        else:
            job = request('/api/document-jobs', 'POST', json={'instructions': 'Synthetic disposable smoke test. Use the supplied reference only; do not invent measurements.'})
            job_id = job['id']
            content = fixture()
            for name in ('synthetic-one.docx', 'synthetic-two.docx'):
                request(f'/api/document-jobs/{job_id}/files', 'POST', files={'file': (name, content)}, data={'role': 'target'})
            request(f'/api/document-jobs/{job_id}/files', 'POST', files={'file': ('reference.txt', b'Compression means squeezing.')}, data={'role': 'reference'})
            request(f'/api/document-jobs/{job_id}/analyze', 'POST')
            wait(job_id, {'NEEDS_TARGET_REVIEW'})
            registry = request(f'/api/document-jobs/{job_id}/targets')
            assert registry['counts']['candidate'] == 4
            if args.generate:
                request(f'/api/document-jobs/{job_id}/generate', 'POST', json={})
                job = wait(job_id, {'NEEDS_ANSWER_REVIEW'})
                plan = request(f'/api/document-jobs/{job_id}/plans/{job["plan_revision"]}')
            else:
                plan = request(f'/api/document-jobs/{job_id}/plans/0', 'PATCH', json={
                    'answers': {t['target_id']: 'Compression means squeezing.' for t in registry['targets']}})
            request(f'/api/document-jobs/{job_id}/preview', 'POST')
            job = wait(job_id, {'NEEDS_ANSWER_REVIEW'})
            if not any(a['kind'] == 'preview_pdf' for a in job['artifacts']):
                raise RuntimeError('PREVIEW_NOT_PUBLISHED')
            approval = {'revision': plan['revision'], 'digest': plan['digest']}
            request(f'/api/document-jobs/{job_id}/approve', 'POST', json=approval)
            request(f'/api/document-jobs/{job_id}/apply', 'POST', json=approval)
            job = wait(job_id, {'COMPLETED', 'PARTIAL'})
        plan = request(f'/api/document-jobs/{job_id}/plans/{job["plan_revision"]}')
        registry = request(f'/api/document-jobs/{job_id}/targets')
        artifacts, outputs, preview_pages = [], 0, 0
        for entry in job['artifacts']:
            if entry.get('draft') or entry['revision'] != job['plan_revision']:
                continue
            response = client.get(f'/api/document-jobs/{job_id}/artifacts/{entry["id"]}')
            response.raise_for_status()
            assert hashlib.sha256(response.content).hexdigest() == entry['sha256']
            path = args.outdir / f'{entry["id"]}-{Path(entry["name"]).name}'
            path.write_bytes(response.content)
            if entry['kind'] == 'completed_docx':
                doc = Document(io.BytesIO(response.content))
                operations = [o for o in plan['operations'] if o['file_id'] == entry['file_id']]
                assert len(operations) == 2
                paragraph_answer = next(o['text'] for o in operations if next(t for t in registry['targets'] if t['target_id'] == o['target_id'])['kind'] == 'marker')
                cell_answer = next(o['text'] for o in operations if next(t for t in registry['targets'] if t['target_id'] == o['target_id'])['kind'] == 'table_cell')
                assert doc.paragraphs[0].text == 'Define compression: ' + paragraph_answer
                assert doc.paragraphs[0].runs[0].bold
                assert doc.tables[0].cell(1, 1).text == cell_answer
                assert doc.tables[1].cell(0, 1).text == 'Keep this unchanged'
                outputs += 1
            if entry['kind'] == 'preview_pdf':
                reader = PdfReader(io.BytesIO(response.content))
                preview_pages += len(reader.pages)
                text = ''.join((p.extract_text() or '') for p in reader.pages)
                assert 'compression' in text.lower()
            if entry['kind'] == 'report_json':
                report = response.json()
                assert report['verified'] == 4 and report['failed'] == 0
                assert report['source_hashes'] == {f['id']: f['sha256'] for f in job['files']}
            artifacts.append({'id': entry['id'], 'kind': entry['kind'], 'path': str(path), 'sha256': entry['sha256']})
        assert outputs == 2 and preview_pages >= 2
        summary = {'job_id': job_id, 'status': job['status'], 'mode': 'configured-provider' if args.generate else 'explicit-reviewed-answers',
                   'resume_only': bool(args.resume_job), 'verified_docx': outputs, 'preview_pages': preview_pages,
                   'analyze_seconds': job.get('analyze_seconds'), 'apply_seconds': job.get('apply_seconds'),
                   'generation': job.get('generation'), 'total_seconds': round(time.monotonic() - started, 3), 'artifacts': artifacts}
        (args.outdir / 'smoke-result.json').write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
