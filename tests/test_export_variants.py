from __future__ import annotations

from pathlib import Path

from docx import Document

from worksheet_core.exporter import export_completed_docx
from worksheet_core.parser import analyze_docx


def test_export_replaces_whitespace_variant_placeholder(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    document.add_paragraph("Prompt: [ Answer   Here ]")
    document.save(source)

    analysis = analyze_docx(source)
    assert len(analysis.answer_slots) == 1
    output = tmp_path / "completed.docx"
    export_completed_docx(source, output, analysis.answer_slots, {analysis.answer_slots[0].slot_id: "Reviewed answer"})

    completed_text = "\n".join(paragraph.text for paragraph in Document(output).paragraphs)
    assert "[ Answer   Here ]" not in completed_text
    assert "Reviewed answer" in completed_text
