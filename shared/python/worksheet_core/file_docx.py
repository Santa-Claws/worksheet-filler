"""Source-bound DOCX discovery and narrow, run-preserving edits."""
from __future__ import annotations

from collections import defaultdict
import hashlib
from pathlib import Path
import re
import zipfile

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from lxml import etree

from .file_jobs import digest

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
MARKER = '[Answer Here]'


def _path(node):
    result = []
    while node.getparent() is not None:
        result.append(node.getparent().index(node))
        node = node.getparent()
    return list(reversed(result))


def _resolve(doc, path):
    node = doc.element
    for index in path:
        if type(index) is not int or index < 0 or index >= len(node):
            raise ValueError('TARGET_CONFLICT')
        node = node[index]
    return node


def _paragraph_text(node):
    return Paragraph(node, None).text


def _fingerprint(node):
    return hashlib.sha256(etree.tostring(node, method='c14n')).hexdigest()


def _target(file_id, sha, paragraph, start, end, context):
    locator = {'path': _path(paragraph), 'start': start, 'end': end}
    return {'target_id': 't_' + digest([file_id, sha, locator])[:28], 'file_id': file_id,
            'source_sha256': sha, 'kind': 'marker', 'locator': locator,
            'expected_before': _paragraph_text(paragraph)[start:end], 'precondition_digest': _fingerprint(paragraph),
            'instruction': context[-3000:], 'classification': 'fillable', 'confidence': 'high',
            'allowed_operations': ['replace_marker']}


def _has_objects(node):
    prohibited = {'drawing', 'pict', 'object', 'fldChar', 'instrText', 'sdt', 'txbxContent', 'vanish', 'del', 'ins', 'hyperlink'}
    return any(etree.QName(n).localname in prohibited for n in node.iter())


def _classify(target, context, *, table=False):
    manual = re.search(r'\b(screenshot|photograph|photo|draw|drawing|sketch|signature|your name|measured|measurement|simulation|observed|observation)\b|\bname\s*:', context, re.I)
    if manual:
        target.update(classification='requires_user_input', manual_required=True, reason='Actual user data or supplied artifact required.')
    elif table and not re.search(r'complete|fill|answer|definition|term|calculate', context, re.I):
        target.update(classification='ambiguous', confidence='low', reason='Blank cell needs target review.')
    return target


def _cell_context(cell):
    row, table = cell.getparent(), cell.getparent().getparent()
    row_cells = row.findall(qn('w:tc'))
    column = sum(int(c.find(qn('w:tcPr')).find(qn('w:gridSpan')).get(qn('w:val'))) if c.find(qn('w:tcPr')) is not None and c.find(qn('w:tcPr')).find(qn('w:gridSpan')) is not None else 1 for c in row_cells[:row_cells.index(cell)])
    header_row = table.find(qn('w:tr'))
    headers = [' '.join(_paragraph_text(p) for p in c.iter(qn('w:p'))) for c in header_row.findall(qn('w:tc'))] if header_row is not None else []
    previous = table.getprevious()
    instructions = _paragraph_text(previous) if previous is not None and previous.tag == qn('w:p') else ''
    row_label = ' '.join(_paragraph_text(p) for p in row_cells[0].iter(qn('w:p'))) if row_cells else ''
    column_label = headers[column] if column < len(headers) else ''
    return '\n'.join([instructions, 'Column: ' + column_label, 'Row: ' + row_label]), row_label, column_label


def map_docx(path: Path, file_id: str) -> dict:
    path = Path(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = Document(path)
    targets, blocks, warnings = [], [], []
    previous = ''
    for paragraph in doc.element.body.iter(qn('w:p')):
        text = _paragraph_text(paragraph)
        blocks.append({'text': text, 'locator': {'path': _path(paragraph)}})
        ancestors = list(paragraph.iterancestors())
        unsafe = _has_objects(paragraph) or any(etree.QName(n).localname in {'sdt', 'txbxContent', 'del', 'ins'} for n in ancestors)
        parent = paragraph.getparent()
        cell = parent if parent.tag == qn('w:tc') else None
        context = text if text.replace(MARKER, '').strip() else previous + '\n' + text
        if cell is not None:
            context = _cell_context(cell)[0] + '\n' + context
        if unsafe:
            if MARKER in text:
                t = _target(file_id, sha, paragraph, 0, len(text), context)
                t.update(classification='unsupported', allowed_operations=[], reason='Complex OOXML content is read-only.')
                targets.append(t)
            warnings.append('Complex drawings/fields/content controls are preserved, not editable.')
            previous = text
            continue
        markers = list(re.finditer(re.escape(MARKER), text))
        for match in markers:
            targets.append(_classify(_target(file_id, sha, paragraph, match.start(), match.end(), context), context))
        if not markers:
            for match in re.finditer(r'_{3,}', text):
                t = _target(file_id, sha, paragraph, match.start(), match.end(), context)
                t.update(kind='inline_blank', allowed_operations=['replace_blank'])
                targets.append(_classify(t, context))
        if not text.strip() and not markers:
            if cell is not None:
                direct_paragraphs = cell.findall(qn('w:p'))
                merge = cell.find('./' + qn('w:tcPr') + '/' + qn('w:vMerge'))
                continuation = merge is not None and merge.get(qn('w:val')) != 'restart'
                empty = not _has_objects(cell) and not cell.findall(qn('w:tbl')) and not any(_paragraph_text(p).strip() for p in cell.iter(qn('w:p')))
                if direct_paragraphs and paragraph is direct_paragraphs[0] and empty and not continuation:
                    cell_context, row_label, column_label = _cell_context(cell)
                    t = _target(file_id, sha, paragraph, 0, 0, cell_context)
                    t.update(kind='table_cell', allowed_operations=['fill_empty_cell'], row_label=row_label, column_label=column_label,
                             group_id='table_' + digest(_path(cell.getparent().getparent()))[:16])
                    targets.append(_classify(t, cell_context, table=True))
            elif parent is doc.element.body and re.search(r'\?|:\s*$|explain|describe|justify', previous, re.I):
                t = _target(file_id, sha, paragraph, 0, 0, previous)
                t.update(kind='empty_paragraph', allowed_operations=['fill_empty_paragraph'])
                targets.append(_classify(t, previous))
        previous = text
    return {'schema_version': 1, 'file_id': file_id, 'source_sha256': sha,
            'blocks': blocks, 'targets': targets, 'warnings': sorted(set(warnings))}


def _replace(paragraph, start, end, text):
    if start == end == 0 and not _paragraph_text(paragraph):
        Paragraph(paragraph, None).add_run(text)
        return
    runs = list(Paragraph(paragraph, None).runs)
    offset = 0
    inserted = False
    for run in runs:
        original = run.text
        finish = offset + len(original)
        if finish > start and offset < end:
            left, right = max(0, start - offset), min(len(original), end - offset)
            run.text = original[:left] + (text if not inserted else '') + original[right:]
            inserted = True
        offset = finish
    if not inserted:
        raise ValueError('TARGET_CONFLICT')


def _geometry(doc):
    kinds = {'tblPr', 'tblGrid', 'trPr', 'tcPr', 'sectPr'}
    return [(node.tag, etree.tostring(node, method='c14n')) for node in doc.element.iter()
            if etree.QName(node).localname in kinds]


def apply_docx(source: Path, destination: Path, targets: list[dict], answers: dict[str, str]) -> dict:
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError('SOURCE_IMMUTABLE')
    doc = Document(source)
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    known = {t['target_id']: t for t in targets}
    if len(known) != len(targets) or not set(answers) <= set(known):
        raise ValueError('UNKNOWN_OR_DUPLICATE_TARGET')
    edits = defaultdict(list)
    original_geometry = _geometry(doc)
    original_texts = [_paragraph_text(p) for p in doc.element.body.iter(qn('w:p'))]
    by_path = {_path_key(p): i for i, p in enumerate(doc.element.body.iter(qn('w:p')))}
    for target_id, text in answers.items():
        t = known[target_id]
        if not isinstance(text, str) or not text or len(text) > 12000 or t['classification'] != 'fillable':
            raise ValueError('UNSUPPORTED_TARGET')
        if t['source_sha256'] != sha:
            raise ValueError('SOURCE_CONFLICT')
        node = _resolve(doc, t['locator']['path'])
        start, end = t['locator']['start'], t['locator']['end']
        if node.tag != qn('w:p') or _fingerprint(node) != t['precondition_digest'] or _paragraph_text(node)[start:end] != t['expected_before']:
            raise ValueError('TARGET_CONFLICT')
        edits[tuple(t['locator']['path'])].append((start, end, text, node))
    for path, group in edits.items():
        previous = None
        paragraph_expected = original_texts[by_path[path]]
        for start, end, text, node in sorted(group, key=lambda item: item[0], reverse=True):
            if previous is not None and end > previous:
                raise ValueError('OVERLAPPING_TARGET')
            _replace(node, start, end, text)
            paragraph_expected = paragraph_expected[:start] + text + paragraph_expected[end:]
            previous = start
        original_texts[by_path[path]] = paragraph_expected
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        doc.save(destination)
        reopened = Document(destination)
        if [_paragraph_text(p) for p in reopened.element.body.iter(qn('w:p'))] != original_texts:
            raise ValueError('OUTPUT_TEXT_VERIFICATION_FAILED')
        if _geometry(reopened) != original_geometry:
            raise ValueError('TABLE_GEOMETRY_PRESERVATION_FAILED')
        with zipfile.ZipFile(source) as before, zipfile.ZipFile(destination) as after:
            if set(before.namelist()) != set(after.namelist()):
                raise ValueError('PACKAGE_PART_PRESERVATION_FAILED')
            for name in before.namelist():
                if name == 'word/document.xml':
                    continue
                left, right = before.read(name), after.read(name)
                if name.endswith(('.xml', '.rels')):
                    parser = etree.XMLParser(resolve_entities=False, no_network=True)
                    left = etree.tostring(etree.fromstring(left, parser), method='c14n')
                    right = etree.tostring(etree.fromstring(right, parser), method='c14n')
                if left != right:
                    raise ValueError('PACKAGE_PART_PRESERVATION_FAILED')
            media_before = {n: hashlib.sha256(before.read(n)).hexdigest() for n in before.namelist() if n.startswith('word/media/')}
            media_after = {n: hashlib.sha256(after.read(n)).hexdigest() for n in after.namelist() if n.startswith('word/media/')}
            if media_before != media_after:
                raise ValueError('MEDIA_PRESERVATION_FAILED')
        return {'verification_level': 'structurally_verified', 'applied': len(answers), 'verified': len(answers), 'warnings': []}
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def _path_key(node):
    return tuple(_path(node))
