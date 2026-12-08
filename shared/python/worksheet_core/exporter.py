from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Mapping, Sequence

from docx import Document

from .models import AnswerSlot


def export_completed_docx(
    source: str | Path,
    destination: str | Path,
    slots: Sequence[AnswerSlot],
    answers: Mapping[str, str],
) -> Path:
    """Fill approved textual slots only; all media and non-slot locations remain intact."""
    source_path, destination_path = Path(source), Path(destination)
    document = Document(str(source_path))
    for slot in slots:
        answer = answers.get(slot.slot_id)
        if answer is None:
            continue
        location = slot.location
        if location.kind == "paragraph":
            paragraph = document.paragraphs[location.paragraph_index or 0]
            if not _replace_marker_runs(paragraph, slot.placeholder or "[Answer Here]", answer):
                raise ValueError(f"could not verify replacement for slot {slot.slot_id}")
        else:
            table = document.tables[location.table_index or 0]
            cell = table.cell(location.row_index or 0, location.column_index or 0)
            if slot.placeholder:
                if not _replace_marker_runs(cell.paragraphs[0], slot.placeholder, answer):
                    raise ValueError(f"could not verify replacement for slot {slot.slot_id}")
            else:
                cell.paragraphs[0].text = answer
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(destination_path))
    return destination_path


def _replace_marker_runs(paragraph, marker: str, replacement: str) -> bool:
    combined = "".join(run.text for run in paragraph.runs)
    normalized_marker = re.sub(r"\s+", " ", marker).strip().lower()
    pattern = re.compile(r"\[\s*answer\s+here\s*\]", re.IGNORECASE) if normalized_marker == "[answer here]" else re.compile(re.escape(marker), re.IGNORECASE)
    match = pattern.search(combined)
    if match is None:
        return False
    start, end = match.span()
    offset = 0
    first_overlap = True
    for run in paragraph.runs:
        run_start, run_end = offset, offset + len(run.text)
        offset = run_end
        if run_end <= start or run_start >= end:
            continue
        before = run.text[: max(0, start - run_start)]
        after = run.text[max(0, end - run_start) :] if run_end >= end else ""
        run.text = before + (replacement if first_overlap else "") + after
        first_overlap = False
    return not first_overlap
