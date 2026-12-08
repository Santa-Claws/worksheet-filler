"""Operator-only recovery of an unchanged legacy preflight-rejected Google Doc.

Never writes to Google Docs or reapplies answers. Restore approval only after a
paired export proves the original imported text, slots, and media are unchanged.
Run on the deployment host with PYTHONPATH=shared/python .venv/bin/python scripts/... JOB_ID.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
from pathlib import Path
import sqlite3
import tempfile
import time
import urllib.request
import zipfile
from xml.etree import ElementTree

from worksheet_core.parser import analyze_docx


def media_hashes(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        return {name: hashlib.sha256(archive.read(name)).hexdigest()
                for name in archive.namelist() if name.startswith('word/media/')}


def image_placements(path: Path) -> list:
    """Compare actual image bytes at their text positions, not exporter filenames."""
    word = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    drawing = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
    rel = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
    with zipfile.ZipFile(path) as archive:
        relationships = ElementTree.fromstring(archive.read('word/_rels/document.xml.rels'))
        targets = {r.attrib['Id']: r.attrib['Target'] for r in relationships}
        document = ElementTree.fromstring(archive.read('word/document.xml'))
        placements = []
        for index, paragraph in enumerate(document.iter(word + 'p')):
            signature = []
            text = ''
            has_image = False
            for element in paragraph.iter():
                if element.tag == word + 't':
                    text += element.text or ''
                elif element.tag == drawing + 'blip' and rel + 'embed' in element.attrib:
                    has_image = True
                    signature.append(('text', text))
                    text = ''
                    target = targets[element.attrib[rel + 'embed']]
                    member = target.lstrip('/') if target.startswith('/') else posixpath.normpath('word/' + target)
                    signature.append(('image', hashlib.sha256(archive.read(member)).hexdigest()))
            if has_image:
                signature.append(('text', text))
                placements.append((index, signature))
        return placements


def assert_unchanged_source(original: Path, imported_analysis: dict, current: Path) -> None:
    if analyze_docx(original).as_dict() != imported_analysis or analyze_docx(current).as_dict() != imported_analysis:
        raise ValueError('source text, answer locations, or analysis changed; recovery refused')
    if sorted(media_hashes(original).values()) != sorted(media_hashes(current).values()):
        raise ValueError('source media changed; recovery refused')
    if image_placements(original) != image_placements(current):
        raise ValueError('source media placement changed; recovery refused')


def run(job_id: str) -> None:
    db_path = Path(os.getenv('APP_DATA_DIR', '/var/lib/worksheet-automation')) / 'worksheet.db'
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job or job['status'] != 'NEEDS_TARGET_REVIEW':
        raise ValueError('only a stopped writing job can be recovered')
    if not job['auto_apply_started'] or not job['answers_json'] or not job['target_document_id']:
        raise ValueError('approved legacy writing state is missing')
    if db.execute('SELECT 1 FROM automatic_write_claims WHERE document_id=?', (job['target_document_id'],)).fetchone():
        raise ValueError('document has an active writing operation')
    with urllib.request.urlopen('http://127.0.0.1:3100/browser/current-document.docx', timeout=180) as response:
        payload = response.read()
        document_id = response.headers.get('x-google-doc-document-id')
        digest = response.headers.get('x-google-doc-source-sha256', '')
    if document_id != job['target_document_id']:
        raise ValueError('current document does not match the approved target')
    if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('paired export did not provide a valid exact-text baseline')
    if job['source_text_sha256'] and job['source_text_sha256'] != digest:
        raise ValueError('current text differs from the recorded Google baseline; recovery refused')
    scratch = Path(os.getenv('TMPDIR', str(Path.home() / '.cache' / 'worksheet-automation' / 'scratch')))
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='baseline-recovery-', dir=scratch) as directory:
        current = Path(directory) / 'snapshot.docx'
        current.write_bytes(payload)
        assert_unchanged_source(Path(job['source_path']), json.loads(job['analysis_json'])['analysis'], current)
    try:
        db.execute('BEGIN IMMEDIATE')
        live = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if any(live[key] != job[key] for key in ('status','analysis_json','answers_json','target_document_id','auto_apply_started','source_text_sha256')):
            raise ValueError('job changed during verification; recovery refused')
        if db.execute('SELECT 1 FROM automatic_write_claims WHERE document_id=?', (job['target_document_id'],)).fetchone():
            raise ValueError('document became busy; recovery refused')
        db.execute("UPDATE jobs SET source_text_sha256=?,auto_apply_started=0,status='APPROVED' WHERE id=?", (digest, job_id))
        db.execute('INSERT INTO job_events (job_id,old_status,new_status,detail,created_at) VALUES (?,?,?,?,?)',
                   (job_id, 'NEEDS_TARGET_REVIEW', 'APPROVED',
                    'source baseline refreshed after unchanged text, answer locations and embedded media verification; approved drafts preserved; no cloud edits made', int(time.time())))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    print(json.dumps({'job_id': job_id, 'status': 'APPROVED', 'baseline_refreshed': True, 'cloud_document_modified': False}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job_id')
    run(parser.parse_args().job_id)
