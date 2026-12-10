"""Conservative native PDF text forms; static/scanned pages stay manual."""
from __future__ import annotations

from collections import Counter
import hashlib
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from .file_docx import _classify
from .file_jobs import digest


def _widgets(reader):
    for page_index, page in enumerate(reader.pages):
        for ref in page.get('/Annots', []):
            widget = ref.get_object()
            if widget.get('/Subtype') != '/Widget':
                continue
            field = widget
            names = []
            while field is not None:
                if field.get('/T'):
                    names.insert(0, str(field['/T']))
                parent = field.get('/Parent')
                field = parent.get_object() if parent is not None else None
            yield page_index, '.'.join(names), widget


def map_pdf(path: Path, file_id: str) -> dict:
    path = Path(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise ValueError('ENCRYPTED_PDF_UNSUPPORTED')
    fields = reader.get_fields() or {}
    widgets = list(_widgets(reader))
    counts = Counter(name for _, name, _ in widgets)
    targets, blocks, warnings = [], [], []
    for index, page in enumerate(reader.pages):
        blocks.append({'text': page.extract_text() or '', 'locator': {'page': index + 1},
                       'size': [float(page.mediabox.width), float(page.mediabox.height)], 'rotation': page.rotation})
    for page, name, widget in widgets:
        field = fields.get(name) or widget
        value = str(field.get('/V', ''))
        locator = {'page': page, 'field_name': name, 'rectangle': [float(n) for n in widget.get('/Rect', [])]}
        target = {'target_id': 't_' + digest([file_id, sha, locator])[:28], 'file_id': file_id, 'source_sha256': sha,
                  'kind': 'pdf_field', 'locator': locator, 'expected_before': value,
                  'precondition_digest': digest([locator, value]),
                  'instruction': str(field.get('/TU', name)) + '\n' + blocks[page]['text'][:3000],
                  'classification': 'fillable', 'confidence': 'high', 'allowed_operations': ['fill_form_field']}
        if field.get('/FT') != '/Tx' or counts[name] != 1 or not name or int(field.get('/Ff', 0)) & 1:
            target.update(classification='unsupported', allowed_operations=[], reason='Only unique writable native text fields are supported.')
        elif value:
            target.update(classification='already_filled', allowed_operations=[])
        else:
            _classify(target, target['instruction'])
        targets.append(target)
    form_pages = {page for page, _, _ in widgets}
    for page in range(len(reader.pages)):
        if page not in form_pages:
            locator = {'page': page, 'manual_region_required': True}
            target = {'target_id': 't_' + digest([file_id, sha, locator])[:28], 'file_id': file_id,
                      'source_sha256': sha, 'kind': 'pdf_page', 'locator': locator, 'expected_before': '',
                      'precondition_digest': digest(locator), 'instruction': blocks[page]['text'][:3000],
                      'classification': 'requires_user_input', 'confidence': 'low', 'allowed_operations': [],
                      'reason': 'Static/scanned PDF regions are read-only in this release; supply a DOCX or fill manually.'}
            targets.append(target)
            warnings.append('Static/scanned PDF region editing, rotation transforms, OCR and chart interpretation are not implemented.')
    return {'schema_version': 1, 'file_id': file_id, 'source_sha256': sha, 'blocks': blocks,
            'targets': targets, 'warnings': sorted(set(warnings))}


def apply_pdf(source: Path, destination: Path, targets: list[dict], answers: dict[str, str]) -> dict:
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError('SOURCE_IMMUTABLE')
    fresh = map_pdf(source, targets[0]['file_id'] if targets else 'empty')
    known = {t['target_id']: t for t in targets}
    actual = {t['target_id']: t for t in fresh['targets']}
    if len(known) != len(targets) or not set(answers) <= set(known):
        raise ValueError('UNKNOWN_OR_DUPLICATE_TARGET')
    reader = PdfReader(source)
    writer = PdfWriter(clone_from=reader)
    for target_id, text in answers.items():
        t = known[target_id]
        if t != actual.get(target_id) or t['classification'] != 'fillable' or t['kind'] != 'pdf_field':
            raise ValueError('UNSUPPORTED_OR_CHANGED_TARGET')
        # Native field appearance/geometry is fixed. Reject likely overflow and
        # glyphs outside the field's simple Latin font, never clip silently.
        rectangle = t['locator']['rectangle']
        width, height = rectangle[2] - rectangle[0], rectangle[3] - rectangle[1]
        if not isinstance(text, str) or not text or any(ord(c) > 255 for c in text) or '\n' in text or len(text) * 6 > width - 8 or height < 14:
            raise ValueError('PDF_FIELD_OVERFLOW_OR_UNSUPPORTED_GLYPH')
        writer.update_page_form_field_values(writer.pages[t['locator']['page']], {t['locator']['field_name']: text}, auto_regenerate=False)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open('wb') as stream:
            writer.write(stream)
        checked = PdfReader(destination)
        if len(checked.pages) != len(reader.pages):
            raise ValueError('OUTPUT_VERIFICATION_FAILED')
        for before, after in zip(reader.pages, checked.pages):
            if before.mediabox != after.mediabox or before.cropbox != after.cropbox or before.rotation != after.rotation or before.extract_text() != after.extract_text():
                raise ValueError('PDF_PRESERVATION_FAILED')
        fields = checked.get_fields() or {}
        for target_id, text in answers.items():
            if fields[known[target_id]['locator']['field_name']].get('/V') != text:
                raise ValueError('OUTPUT_VERIFICATION_FAILED')
        return {'verification_level': 'structurally_verified', 'applied': len(answers), 'verified': len(answers),
                'warnings': ['Native text-field values checked; appearance and clipping still require user preview review.']}
    except Exception:
        destination.unlink(missing_ok=True)
        raise
