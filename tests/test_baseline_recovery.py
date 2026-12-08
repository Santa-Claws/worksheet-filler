from docx import Document
import pytest

from scripts.refresh_google_doc_baseline import assert_unchanged_source, run
from worksheet_core.parser import analyze_docx


def test_recovery_of_recorded_baseline_requires_exact_hash_and_original_document(tmp_path, monkeypatch):
    import hashlib
    import io
    import json
    from app.main import create_app
    path = tmp_path / 'original.docx'
    doc = Document()
    doc.add_paragraph('Question')
    doc.add_paragraph('[Answer Here]')
    doc.save(path)
    store = create_app(tmp_path, admin_password='test').state.store
    job_id = store.create_job(path)
    digest = hashlib.sha256(b'Question\n[Answer Here]').hexdigest()
    with store.connect() as db:
        db.execute("UPDATE jobs SET status='NEEDS_TARGET_REVIEW',auto_apply_started=1,source_text_sha256=?,target_document_id='target',analysis_json=?,answers_json='[]' WHERE id=?", (digest,json.dumps({'analysis':analyze_docx(path).as_dict()}),job_id))
    class Snapshot(io.BytesIO):
        headers = {'x-google-doc-document-id':'target','x-google-doc-source-sha256':digest}
    calls = []
    def get(url, timeout):
        calls.append(url)
        return Snapshot(path.read_bytes())
    monkeypatch.setenv('APP_DATA_DIR', str(tmp_path))
    monkeypatch.setattr('scripts.refresh_google_doc_baseline.urllib.request.urlopen', get)
    run(job_id)
    assert store.get(job_id)['status'] == 'APPROVED'
    assert calls == ['http://127.0.0.1:3100/browser/current-document.docx']
    with store.connect() as db:
        db.execute("UPDATE jobs SET status='NEEDS_TARGET_REVIEW',auto_apply_started=1 WHERE id=?", (job_id,))
    Snapshot.headers['x-google-doc-source-sha256'] = hashlib.sha256(b'changed text').hexdigest()
    with pytest.raises(ValueError, match='recorded Google baseline'):
        run(job_id)
    assert store.get(job_id)['status'] == 'NEEDS_TARGET_REVIEW'


def test_recovery_accepts_only_unchanged_text_slots_and_embedded_media(tmp_path):
    original = tmp_path / 'original.docx'
    current = tmp_path / 'current.docx'
    doc = Document()
    doc.add_paragraph('Question in a list', style='List Bullet')
    doc.add_paragraph('[Answer Here]')
    doc.save(original)
    doc.save(current)
    analysis = analyze_docx(original).as_dict()
    assert_unchanged_source(original, analysis, current)
    doc.paragraphs[0].text = 'Changed question'
    doc.save(current)
    with pytest.raises(ValueError, match='changed'):
        assert_unchanged_source(original, analysis, current)


def test_recovery_accepts_exporter_image_renumbering_with_identical_bytes_and_placement(tmp_path):
    from test_core import _make_worksheet
    import zipfile
    original = _make_worksheet(tmp_path / 'original.docx')
    current = tmp_path / 'current.docx'
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(current, 'w') as output:
        for info in source.infolist():
            name = info.filename
            content = source.read(name)
            if name == 'word/_rels/document.xml.rels':
                content = content.replace(b'media/image1.png', b'media/image42.png')
            if name == 'word/media/image1.png':
                name = 'word/media/image42.png'
            output.writestr(name, content)
    assert_unchanged_source(original, analyze_docx(original).as_dict(), current)


def test_recovery_rejects_changed_media_even_if_text_stays_identical(tmp_path):
    from test_core import _make_worksheet
    import zipfile
    original = _make_worksheet(tmp_path / 'original.docx')
    current = tmp_path / 'current.docx'
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(current, 'w') as output:
        for info in source.infolist():
            content = source.read(info.filename)
            if info.filename.startswith('word/media/'):
                content += b'changed-media'
            output.writestr(info, content)
    with pytest.raises(ValueError, match='media'):
        assert_unchanged_source(original, analyze_docx(original).as_dict(), current)
