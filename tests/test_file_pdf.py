from pathlib import Path

import pytest
from pypdf import PdfReader
from reportlab.pdfgen import canvas


def test_native_text_form_preserves_page_and_registered_value(tmp_path):
    from worksheet_core.file_pdf import map_pdf, apply_pdf
    source, output = tmp_path / 'form.pdf', tmp_path / 'completed.pdf'
    c = canvas.Canvas(str(source), pagesize=(400, 300))
    c.drawString(40, 250, 'Complete the definition of compression:')
    c.acroForm.textfield(name='definition', tooltip='Definition of compression', x=40, y=180, width=280, height=40)
    c.showPage()
    c.save()
    mapped = map_pdf(source, 'f_pdf')
    assert mapped['targets'][0]['classification'] == 'fillable'
    target = mapped['targets'][0]
    result = apply_pdf(source, output, mapped['targets'], {target['target_id']: 'Squeezing'})
    assert result['verified'] == 1
    reader = PdfReader(output)
    assert reader.get_fields()['definition']['/V'] == 'Squeezing'
    assert reader.pages[0].mediabox == PdfReader(source).pages[0].mediabox
    assert reader.pages[0].extract_text() == PdfReader(source).pages[0].extract_text()


def test_static_pdf_is_not_falsely_declared_editable(tmp_path):
    from worksheet_core.file_pdf import map_pdf, apply_pdf
    source = tmp_path / 'static.pdf'
    c = canvas.Canvas(str(source), pagesize=(400, 300))
    c.drawString(20, 250, 'Explain the chart in this static document.')
    c.rect(20, 150, 300, 70)
    c.showPage()
    c.save()
    mapped = map_pdf(source, 'f_pdf')
    assert mapped['targets'][0]['classification'] == 'requires_user_input'
    assert mapped['warnings']
    with pytest.raises(ValueError):
        apply_pdf(source, tmp_path / 'bad.pdf', mapped['targets'], {mapped['targets'][0]['target_id']: 'Invented chart interpretation'})
