import hashlib
import io
from pathlib import Path

import pytest
from docx import Document


def docx_bytes(text='Question: What is compression? [Answer Here]'):
    document = Document()
    document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_originals_roles_and_safe_paths_survive_restart(tmp_path):
    from worksheet_core.file_jobs import FileJobStore
    store = FileJobStore(tmp_path)
    job = store.create('Use the supplied reference.')
    payload = docx_bytes()
    target = store.add_file(job['id'], '../../worksheet.docx', payload, 'target')
    reference = store.add_file(job['id'], 'reference.txt', b'Compression is squeezing.', 'reference')
    restarted = FileJobStore(tmp_path)
    result = restarted.get(job['id'])
    assert len(result['files']) == 2
    assert {f['role'] for f in result['files']} == {'target', 'reference'}
    assert target['sha256'] == hashlib.sha256(payload).hexdigest()
    assert restarted.source(job['id'], target['id']).read_bytes() == payload
    assert restarted.source(job['id'], reference['id']).read_bytes() == b'Compression is squeezing.'
    assert restarted.source(job['id'], target['id']).is_relative_to(tmp_path / 'jobs' / job['id'])
    with pytest.raises(ValueError):
        restarted.add_file(job['id'], 'evil.docm', payload, 'target')
    with pytest.raises(ValueError):
        restarted.add_file(job['id'], 'fake.docx', b'not a zip', 'target')
    with pytest.raises(ValueError):
        restarted.get('../escape')
