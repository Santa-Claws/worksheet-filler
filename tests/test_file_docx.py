import hashlib
import io

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image


def test_split_repeated_markers_preserve_runs_and_original(tmp_path):
    from worksheet_core.file_docx import map_docx, apply_docx
    source, output = tmp_path / 'source.docx', tmp_path / 'completed.docx'
    doc = Document()
    p = doc.add_paragraph()
    p.add_run('What is compression? ').bold = True
    p.add_run('[Answer').italic = True
    p.add_run(' Here] and [Answer Here] tail').underline = True
    doc.save(source)
    before = source.read_bytes()
    mapped = map_docx(source, 'f_test')
    assert len(mapped['targets']) == 2
    targets = mapped['targets']
    answers = {targets[0]['target_id']: 'Squeezing', targets[1]['target_id']: 'Pressure'}
    result = apply_docx(source, output, targets, answers)
    assert result['verified'] == 2
    written = Document(output)
    assert written.paragraphs[0].text == 'What is compression? Squeezing and Pressure tail'
    assert written.paragraphs[0].runs[0].bold is True
    assert source.read_bytes() == before
    assert hashlib.sha256(before).hexdigest() == mapped['source_sha256']


def test_physical_cells_nested_merges_images_manual_and_blanks(tmp_path):
    from worksheet_core.file_docx import map_docx, apply_docx
    source, output = tmp_path / 'source.docx', tmp_path / 'out.docx'
    doc = Document()
    doc.add_paragraph('Complete the following table of forces.')
    t = doc.add_table(rows=3, cols=3)
    for i, text in enumerate(['Force', 'Term', 'Definition']):
        t.cell(0, i).text = text
    t.cell(1, 0).text = 'Squeezing'
    t.cell(2, 0).text = 'Stretching'
    t.cell(2, 1).merge(t.cell(2, 2))
    nested = t.cell(1, 1).add_table(rows=1, cols=1)
    nested.cell(0, 0).text = 'Already completed nested content'
    picture = io.BytesIO()
    Image.new('RGB', (8, 8), 'red').save(picture, format='PNG')
    t.cell(1, 2).paragraphs[0].add_run().add_picture(io.BytesIO(picture.getvalue()), width=Inches(.1))
    doc.add_paragraph('Explain the relationship?')
    doc.add_paragraph('')
    doc.add_paragraph('')  # decorative whitespace excluded
    doc.add_paragraph('Name: [Answer Here]')
    doc.add_paragraph('Record measured simulation tension: [Answer Here]')
    doc.add_paragraph('Add a screenshot: [Answer Here]')
    doc.add_paragraph('Definition: ______')
    ref = doc.add_table(rows=1, cols=2)
    ref.cell(0, 0).text = 'Reference'
    ref.cell(0, 1).text = 'Unchanged value'
    doc.save(source)
    mapped = map_docx(source, 'f_test')
    cells = [x for x in mapped['targets'] if x['kind'] == 'table_cell']
    assert len(cells) == 1  # physical merged empty cell only; no image/nested-parent blank
    assert cells[0]['classification'] == 'fillable'
    assert len([x for x in mapped['targets'] if x['kind'] == 'empty_paragraph']) == 1
    assert len([x for x in mapped['targets'] if x['kind'] == 'inline_blank']) == 1
    manual = [x for x in mapped['targets'] if x['classification'] == 'requires_user_input']
    assert len(manual) == 3
    answers = {x['target_id']: 'Synthetic answer' for x in mapped['targets'] if x['classification'] == 'fillable'}
    result = apply_docx(source, output, mapped['targets'], answers)
    assert result['verified'] == len(answers)
    written = Document(output)
    assert written.tables[0].cell(2, 1).text == 'Synthetic answer'
    assert written.tables[1].cell(0, 1).text == 'Unchanged value'
    assert 'Add a screenshot: [Answer Here]' in [p.text for p in written.paragraphs]
    with pytest.raises(ValueError):
        apply_docx(source, tmp_path / 'bad.docx', mapped['targets'], {manual[0]['target_id']: 'Invented'})


def test_geometry_corruption_fails_verification_and_removes_output(tmp_path, monkeypatch):
    from docx.document import Document as DocumentClass
    from docx.oxml.ns import qn
    from worksheet_core.file_docx import map_docx, apply_docx
    source, output = tmp_path / 'source.docx', tmp_path / 'out.docx'
    doc = Document()
    doc.add_paragraph('Question: [Answer Here]')
    doc.add_table(rows=1, cols=2)
    doc.save(source)
    mapped = map_docx(source, 'f_test')
    save = DocumentClass.save
    def corrupt(self, path):
        self.tables[0]._tbl.tblGrid.gridCol_lst[0].set(qn('w:w'), '1')
        save(self, path)
    monkeypatch.setattr(DocumentClass, 'save', corrupt)
    with pytest.raises(ValueError, match='GEOMETRY'):
        apply_docx(source, output, mapped['targets'], {mapped['targets'][0]['target_id']: 'Safe answer'})
    assert not output.exists()
