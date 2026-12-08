from __future__ import annotations

import re
import uuid
from pathlib import Path

from docx import Document
from docx.table import Table

from .models import Analysis, AnswerSlot, Location, MarkedLocation

ANSWER_PATTERN = re.compile(r"\[\s*answer\s+here\s*\]", re.IGNORECASE)
IMAGE_REQUEST_PATTERN = re.compile(r"\[\s*(?:paste\s+)?image\s+here[^\]]*\]|\b(?:draw|take|paste|upload)\b[^.]{0,80}\b(?:image|photo|picture|screenshot|sketch)\b", re.IGNORECASE)
ANSWER_HEADERS = ("your response", "answer", "explanation", "written response")
USER_EVIDENCE_WORDS = ("waypoint", "latitude", "longitude", "coordinate", "photo", "image", "route", "log", "time", "date", "elevation", "altitude", "navigator", "observer", "measurement", "estimate")


def analyze_docx(path: str | Path) -> Analysis:
    document = Document(str(path))
    analysis = Analysis()
    previous_text = ""
    context = []
    paragraph_index = table_index = 0
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            context.extend(cell.text.strip() for row in block.rows for cell in row.cells if cell.text.strip())
            _analyze_table(block, table_index, analysis)
            table_index += 1
            continue
        text = block.text.strip()
        context.append(text)
        location = Location("paragraph", paragraph_index=paragraph_index)
        paragraph_index += 1
        if IMAGE_REQUEST_PATTERN.search(text):
            analysis.ignored_image_requests.append(MarkedLocation(location, text, "image task placeholder"))
        elif match := ANSWER_PATTERN.search(text):
            analysis.answer_slots.append(_slot(location, previous_text, match.group(0)))
        elif text:
            previous_text = text
    analysis.document_context = "\n".join(context)
    return analysis


def _analyze_table(table: Table, table_index: int, analysis: Analysis) -> None:
    headers = [cell.text.strip().lower() for cell in table.rows[0].cells] if table.rows else []
    for row_index, row in enumerate(table.rows):
        if row_index == 0:
            continue
        row_context = " ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
        for column_index, cell in enumerate(row.cells):
            text = cell.text.strip()
            location = Location("table_cell", table_index=table_index, row_index=row_index, column_index=column_index)
            if IMAGE_REQUEST_PATTERN.search(text):
                analysis.ignored_image_requests.append(MarkedLocation(location, text, "image task placeholder"))
                continue
            if match := ANSWER_PATTERN.search(text):
                analysis.answer_slots.append(_slot(location, row_context, match.group(0)))
                continue
            if text:
                continue
            header = headers[column_index] if column_index < len(headers) else ""
            context = f"{header} {row_context}".lower()
            if any(word in context for word in USER_EVIDENCE_WORDS):
                analysis.requires_user_input.append(MarkedLocation(location, "", "field/observation data"))
            elif any(header == candidate or candidate in header for candidate in ANSWER_HEADERS):
                analysis.answer_slots.append(_slot(location, row_context, None))
            else:
                analysis.requires_user_input.append(MarkedLocation(location, "", "ambiguous empty table cell"))


def _slot(location: Location, prompt: str, placeholder: str | None) -> AnswerSlot:
    stable = f"{location.descriptor()}|{prompt}|{placeholder or ''}"
    return AnswerSlot(str(uuid.uuid5(uuid.NAMESPACE_URL, stable)), location, prompt, placeholder)
