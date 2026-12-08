from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image

from worksheet_core import media
from worksheet_core.exporter import export_completed_docx
from worksheet_core.media import inspect_docx_media
from worksheet_core.parser import analyze_docx
from worksheet_core.states import JobState, transition


def _make_worksheet(path: Path) -> Path:
    document = Document()
    document.add_heading("GPS worksheet", level=1)
    document.add_paragraph("Why does GPS need more than one satellite?")
    split = document.add_paragraph()
    split.add_run("[Answer ")
    split.add_run("Here]")
    document.add_paragraph("[Paste Image Here: draw your route]")
    response_table = document.add_table(rows=2, cols=2)
    response_table.cell(0, 0).text = "Question"
    response_table.cell(0, 1).text = "Your response"
    response_table.cell(1, 0).text = "What did you learn?"
    response_table.cell(1, 1).text = ""
    evidence_table = document.add_table(rows=2, cols=3)
    evidence_table.cell(0, 0).text = "Waypoint"
    evidence_table.cell(0, 1).text = "Latitude"
    evidence_table.cell(0, 2).text = "Photo"
    evidence_table.cell(1, 0).text = "1"
    evidence_table.cell(1, 1).text = ""
    evidence_table.cell(1, 2).text = ""
    image_path = path.with_suffix(".png")
    Image.new("RGB", (32, 32), color="white").save(image_path)
    document.add_picture(str(image_path), width=Inches(0.25))
    document.save(path)
    return path


def _media_hashes(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        return sorted(
            hashlib.sha256(archive.read(name)).hexdigest()
            for name in archive.namelist()
            if name.startswith("word/media/")
        )


def test_parser_finds_split_placeholder_and_classifies_non_answer_locations(tmp_path: Path) -> None:
    source = _make_worksheet(tmp_path / "source.docx")

    analysis = analyze_docx(source)

    assert len(analysis.answer_slots) == 2
    assert analysis.answer_slots[0].placeholder == "[Answer Here]"
    assert analysis.ignored_image_requests[0].text.startswith("[Paste Image Here")
    user_cells = {(item.location.table_index, item.location.row_index, item.location.column_index) for item in analysis.requires_user_input}
    assert (1, 1, 1) in user_cells
    assert (1, 1, 2) in user_cells
    assert (0, 1, 1) not in user_cells


def test_media_inspection_hashes_existing_media_without_mutating_docx(tmp_path: Path) -> None:
    source = _make_worksheet(tmp_path / "source.docx")
    before = _media_hashes(source)

    evidence = inspect_docx_media(source)

    assert len(evidence) == 1
    assert evidence[0].sha256 == before[0]
    assert evidence[0].ocr_status in {"unavailable", "empty", "ok", "low_confidence"}
    assert _media_hashes(source) == before


def test_media_ocr_is_disabled_by_default(tmp_path: Path, monkeypatch) -> None:
    source = _make_worksheet(tmp_path / "source.docx")
    enabled_values: list[bool] = []

    def fake_ocr(_, enabled: bool) -> tuple[str, str]:
        enabled_values.append(enabled)
        return "", "unavailable"

    monkeypatch.setattr(media, "_ocr", fake_ocr)
    media.inspect_docx_media(source)
    assert enabled_values == [False]


def test_export_replaces_only_approved_text_slots_and_preserves_media(tmp_path: Path) -> None:
    source = _make_worksheet(tmp_path / "source.docx")
    analysis = analyze_docx(source)
    answers = {slot.slot_id: f"answer {index}" for index, slot in enumerate(analysis.answer_slots, start=1)}
    output = tmp_path / "completed.docx"

    export_completed_docx(source, output, analysis.answer_slots, answers)

    result = Document(output)
    text = "\n".join(paragraph.text for paragraph in result.paragraphs)
    assert "[Answer Here]" not in text
    assert "[Paste Image Here: draw your route]" in text
    assert _media_hashes(output) == _media_hashes(source)


def test_state_machine_rejects_illegal_transition() -> None:
    assert transition(JobState.UPLOADED, JobState.PARSED) == JobState.PARSED
    with pytest.raises(ValueError):
        transition(JobState.UPLOADED, JobState.COMPLETED)
