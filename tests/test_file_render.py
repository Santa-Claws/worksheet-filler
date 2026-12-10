from pathlib import Path

import pytest
from docx import Document


def test_local_preview_opens_has_answer_and_unique_profiles(tmp_path):
    from worksheet_core.file_render import render_docx
    from pypdf import PdfReader
    source = tmp_path / 'completed.docx'
    doc = Document()
    doc.add_paragraph('Synthetic rendered answer: Compression means squeezing.')
    doc.save(source)
    result = render_docx(source, tmp_path / 'preview.pdf', checkpoint=lambda: None, timeout=30)
    assert result['renderer'] == 'LibreOffice'
    assert result['verification_level'] == 'rendered_text_checked'
    assert 'Compression means squeezing.' in ''.join(p.extract_text() for p in PdfReader(tmp_path / 'preview.pdf').pages)
    assert not list(tmp_path.glob('.render-*'))


def test_preview_cancellation_does_not_publish(tmp_path):
    from worksheet_core.file_render import render_docx
    source = tmp_path / 'source.docx'
    Document().save(source)
    def cancelled():
        raise ValueError('CANCELLED_OR_LEASE_LOST')
    with pytest.raises(ValueError, match='CANCELLED'):
        render_docx(source, tmp_path / 'preview.pdf', checkpoint=cancelled, timeout=30)
    assert not (tmp_path / 'preview.pdf').exists()
