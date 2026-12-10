"""Private artifacts and additive job metadata for the file-first workflow."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import time
import uuid
import zipfile

from .operations import OperationQueue


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def identifier(value: str) -> str:
    if not re.fullmatch(r'[a-f0-9]{32}', value):
        raise ValueError('INVALID_ID')
    return value


def atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staging = path.with_name('.' + uuid.uuid4().hex)
    try:
        with staging.open('xb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        staging.chmod(0o600)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def validate_upload(name: str, payload: bytes, role: str) -> str:
    limit = int(os.getenv('MAX_UPLOAD_BYTES', '52428800'))
    if not payload or len(payload) > limit:
        raise ValueError('UPLOAD_LIMIT')
    extension = Path(name).suffix.lower()
    if extension not in {'.docx', '.pdf', '.txt', '.png', '.jpg', '.jpeg'}:
        raise ValueError('UNSUPPORTED_FORMAT')
    if role not in {'target', 'reference', 'data', 'unknown'}:
        raise ValueError('INVALID_ROLE')
    if role == 'target' and extension not in {'.docx', '.pdf'}:
        raise ValueError('UNSUPPORTED_EDIT_FORMAT')
    if extension == '.docx':
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                entries = archive.infolist()
                if len(entries) > 4000 or sum(e.file_size for e in entries) > 200 * 1024 * 1024:
                    raise ValueError('ARCHIVE_LIMIT')
                names = {e.filename for e in entries}
                if len(names) != len(entries) or not {'word/document.xml', '[Content_Types].xml'} <= names:
                    raise ValueError('INVALID_DOCX')
                for entry in entries:
                    p = PurePosixPath(entry.filename)
                    if p.is_absolute() or '..' in p.parts or '\\' in entry.filename or entry.flag_bits & 1:
                        raise ValueError('UNSAFE_ARCHIVE')
                    if 'vbaproject' in entry.filename.lower() or 'embeddings/' in entry.filename:
                        raise ValueError('UNSUPPORTED_EMBEDDED_OBJECT')
                    if entry.filename.endswith(('.xml', '.rels')):
                        xml = archive.read(entry)
                        if b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
                            raise ValueError('UNSAFE_XML')
                        if entry.filename.endswith('.rels'):
                            from lxml import etree
                            root = etree.fromstring(xml, parser=etree.XMLParser(resolve_entities=False, no_network=True))
                            for relationship in root:
                                if relationship.get('TargetMode') == 'External' and not relationship.get('Type', '').endswith('/hyperlink'):
                                    raise ValueError('EXTERNAL_MEDIA_UNSUPPORTED')
                from docx import Document
                Document(io.BytesIO(payload))
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            raise ValueError('INVALID_DOCX') from exc
    elif extension == '.pdf':
        if not payload.startswith(b'%PDF-'):
            raise ValueError('INVALID_PDF')
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise ValueError('PDF_CAPABILITY_UNAVAILABLE') from exc
        try:
            reader = PdfReader(io.BytesIO(payload))
            if reader.is_encrypted or len(reader.pages) > int(os.getenv('MAX_PDF_PAGES', '500')):
                raise ValueError('ENCRYPTED_OR_OVERSIZE_PDF')
            if '/XFA' in (reader.trailer['/Root'].get('/AcroForm') or {}):
                raise ValueError('XFA_UNSUPPORTED')
            if any(field.get('/FT') == '/Sig' for field in (reader.get_fields() or {}).values()):
                raise ValueError('SIGNED_PDF_UNSUPPORTED')
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError('INVALID_PDF') from exc
    elif extension == '.txt':
        try:
            payload.decode('utf-8')
        except UnicodeError as exc:
            raise ValueError('TEXT_MUST_BE_UTF8') from exc
    else:
        from PIL import Image
        try:
            with Image.open(io.BytesIO(payload)) as image:
                if image.width * image.height > 40_000_000 or image.format not in {'PNG', 'JPEG'}:
                    raise ValueError('IMAGE_LIMIT')
                image.verify()
        except Exception as exc:
            raise ValueError('INVALID_IMAGE') from exc
    return extension


class FileJobStore:
    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database_path = self.root / 'worksheet.db'
        self.queue = OperationQueue(self.database_path)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS file_jobs (id TEXT PRIMARY KEY, metadata_json TEXT NOT NULL)')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database_path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA busy_timeout=10000')
            with db:
                yield db
        finally:
            db.close()

    def folder(self, job_id: str) -> Path:
        return self.root / 'jobs' / identifier(job_id)

    def create(self, instructions: str = '') -> dict:
        if len(instructions) > 16000:
            raise ValueError('INSTRUCTIONS_LIMIT')
        job = {'id': uuid.uuid4().hex, 'instructions': instructions, 'status': 'CREATED',
               'created_at': time.time(), 'files': [], 'registry_revision': 0, 'plan_revision': 0,
               'artifacts': [], 'warnings': [], 'error': None}
        self.folder(job['id']).mkdir(parents=True, mode=0o700)
        with self.connect() as db:
            db.execute('INSERT INTO file_jobs VALUES (?,?)', (job['id'], canonical(job).decode()))
        return job

    def read(self, db, job_id: str) -> dict:
        identifier(job_id)
        row = db.execute('SELECT metadata_json FROM file_jobs WHERE id=?', (job_id,)).fetchone()
        if row is None:
            raise ValueError('JOB_NOT_FOUND')
        return json.loads(row['metadata_json'])

    def get(self, job_id: str) -> dict:
        with self.connect() as db:
            return self.read(db, job_id)

    def save(self, db, job: dict):
        job['updated_at'] = time.time()
        db.execute('UPDATE file_jobs SET metadata_json=? WHERE id=?', (canonical(job).decode(), job['id']))

    def list(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute('SELECT metadata_json FROM file_jobs ORDER BY rowid DESC LIMIT 100').fetchall()
        return [{k: j.get(k) for k in ('id', 'status', 'created_at', 'updated_at', 'plan_revision')}
                for j in (json.loads(r[0]) for r in rows)]

    def source(self, job_id: str, file_id: str) -> Path:
        job = self.get(job_id)
        entry = next((f for f in job['files'] if f['id'] == identifier(file_id)), None)
        if entry is None:
            raise ValueError('FILE_NOT_FOUND')
        return self.folder(job_id) / 'originals' / entry['id'] / ('source' + entry['extension'])

    def schedule(self, job_id: str, stage: str, payload: dict | None = None) -> int:
        states = {'analyze': ('CREATED', 'ANALYZING'), 'generate': ('NEEDS_TARGET_REVIEW', 'GENERATING'),
                  'apply': ('APPROVED', 'APPLYING'), 'preview': ('NEEDS_ANSWER_REVIEW', 'RENDERING_DRAFT')}
        if stage not in states:
            raise ValueError('UNSUPPORTED_STAGE')
        kind = 'file_' + stage
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            active = db.execute("SELECT id,kind FROM operations WHERE job_id=? AND status IN ('queued','running')", (job_id,)).fetchone()
            if active is not None:
                if active['kind'] == kind:
                    return active['id']
                raise ValueError('JOB_BUSY')
            expected, running = states[stage]
            allowed = {expected}
            if stage == 'generate':
                allowed |= {'NEEDS_ANSWER_REVIEW', 'NEEDS_INPUT', 'COMPLETED', 'PARTIAL'}
            if stage == 'apply':
                allowed |= {'COMPLETED', 'PARTIAL'}
            if job['status'] not in allowed:
                raise ValueError('INVALID_JOB_STATE')
            if stage == 'analyze' and not any(f['role'] == 'target' for f in job['files']):
                raise ValueError('NO_TARGET_FILES')
            revision = job['plan_revision']
            if stage == 'apply':
                if not job.get('approved_digest') or job.get('approved_revision') != revision:
                    raise ValueError('STALE_APPROVAL')
                if job.get('applied_digest') == job['approved_digest']:
                    return job['last_apply_operation']
            cursor = db.execute('INSERT INTO operations (job_id,kind,payload_json,created_at) VALUES (?,?,?,?)',
                                (job_id, kind, canonical({'revision': revision, **(payload or {})}).decode(), int(time.time())))
            job['status'], job['error'] = running, None
            job['operation_id'] = cursor.lastrowid
            self.save(db, job)
            return int(cursor.lastrowid)

    def cancel(self, job_id: str) -> dict:
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            db.execute("UPDATE operations SET status='cancelled' WHERE job_id=? AND status IN ('queued','running')", (job_id,))
            job['status'] = 'CANCELLED'
            self.save(db, job)
        return job

    def set_role(self, job_id: str, file_id: str, role: str):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            if job['status'] != 'CREATED':
                raise ValueError('SOURCE_LOCKED_CREATE_NEW_JOB')
            entry = next((f for f in job['files'] if f['id'] == identifier(file_id)), None)
            if entry is None:
                raise ValueError('FILE_NOT_FOUND')
            if role not in {'target', 'reference', 'data', 'unknown'} or (role == 'target' and entry['extension'] not in {'.docx', '.pdf'}):
                raise ValueError('INVALID_ROLE')
            entry['role'] = role
            self.save(db, job)
        return entry

    def classify(self, job_id: str, target_id: str, revision: int, classification: str):
        from collections import Counter
        if classification not in {'fillable', 'requires_user_input', 'reference_only', 'already_filled', 'ambiguous', 'unsupported'}:
            raise ValueError('INVALID_CLASSIFICATION')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            if revision != job['registry_revision']:
                raise ValueError('REVISION_CONFLICT')
            if job['status'] in {'ANALYZING', 'GENERATING', 'APPLYING', 'RENDERING_DRAFT', 'CANCELLED'}:
                raise ValueError('JOB_BUSY')
            registry = self.registry(job_id)
            target = next((t for t in registry['targets'] if t['target_id'] == target_id), None)
            if target is None:
                raise ValueError('TARGET_NOT_FOUND')
            if classification == 'fillable' and (target.get('manual_required') or not target['allowed_operations']):
                raise ValueError('MANUAL_OR_UNSUPPORTED_TARGET')
            target['classification'] = classification
            registry['revision'] += 1
            registry['counts'] = {'candidate': len(registry['targets']), **dict(Counter(t['classification'] for t in registry['targets']))}
            atomic_write(self.folder(job_id) / 'maps' / f"registry-{registry['revision']}.json", canonical(registry))
            job.update(registry_revision=registry['revision'], counts=registry['counts'], status='NEEDS_TARGET_REVIEW',
                       approved_digest=None, approved_revision=None)
            self.save(db, job)
        return registry

    def delete(self, job_id: str):
        import shutil
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            if job['status'] in {'ANALYZING', 'GENERATING', 'APPLYING', 'RENDERING_DRAFT'}:
                raise ValueError('CANCEL_BEFORE_DELETE')
            db.execute('DELETE FROM file_jobs WHERE id=?', (job_id,))
            db.execute('DELETE FROM operations WHERE job_id=?', (job_id,))
            shutil.rmtree(self.folder(job_id))
        return {'deleted': True}

    def registry(self, job_id: str) -> dict:
        job = self.get(job_id)
        if not job['registry_revision']:
            raise ValueError('ANALYSIS_REQUIRED')
        return json.loads((self.folder(job_id) / 'maps' / f"registry-{job['registry_revision']}.json").read_text())

    def plan(self, job_id: str, revision: int | None = None) -> dict:
        job = self.get(job_id)
        revision = job['plan_revision'] if revision is None else revision
        if type(revision) is not int or revision < 1 or revision > job['plan_revision']:
            raise ValueError('PLAN_NOT_FOUND')
        return json.loads((self.folder(job_id) / 'plans' / f'{revision}.json').read_text())

    def check_sources(self, job: dict):
        for entry in job['files']:
            actual = hashlib.sha256(self.source(job['id'], entry['id']).read_bytes()).hexdigest()
            if actual != entry['sha256']:
                raise ValueError('SOURCE_CONFLICT')

    def approve(self, job_id: str, revision: int, approval: str) -> dict:
        from .file_plans import validate_plan
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            if job['status'] != 'NEEDS_ANSWER_REVIEW' or revision != job['plan_revision']:
                raise ValueError('STALE_APPROVAL')
            plan = self.plan(job_id, revision)
            registry = self.registry(job_id)
            validate_plan(plan, registry['targets'], {e['evidence_id'] for e in registry['evidence']})
            self.check_sources(job)
            if approval != plan['digest'] or plan['registry_revision'] != job['registry_revision']:
                raise ValueError('STALE_APPROVAL')
            job.update(status='APPROVED', approved_revision=revision, approved_digest=approval)
            self.save(db, job)
        return job

    def revise(self, job_id: str, revision: int, answers: dict[str, str]) -> dict:
        from .file_plans import build_plan
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            if revision != job['plan_revision'] or job['status'] in {'ANALYZING', 'GENERATING', 'APPLYING', 'RENDERING_DRAFT', 'CANCELLED'}:
                raise ValueError('REVISION_CONFLICT')
            registry = self.registry(job_id)
            prior = self.plan(job_id, revision) if revision else {'operations': []}
            merged = {o['target_id']: {'target_id': o['target_id'], 'text': o['text'], 'evidence_refs': o['evidence_refs']} for o in prior['operations']}
            for target_id, text in answers.items():
                if not isinstance(text, str):
                    raise ValueError('INVALID_ANSWER')
                if text.strip():
                    merged[target_id] = {'target_id': target_id, 'text': text, 'evidence_refs': []}
                else:
                    merged.pop(target_id, None)
            plan = build_plan({'answers': list(merged.values())}, registry['targets'], revision=revision + 1,
                              registry_revision=job['registry_revision'], instructions=job['instructions'], provider_id='user-reviewed',
                              evidence_ids={e['evidence_id'] for e in registry['evidence']})
            atomic_write(self.folder(job_id) / 'plans' / f'{revision + 1}.json', canonical(plan))
            job.update(plan_revision=revision + 1, approved_digest=None, approved_revision=None, status='NEEDS_ANSWER_REVIEW')
            self.save(db, job)
        return plan

    def artifact(self, job_id: str, artifact_id: str) -> tuple[dict, Path]:
        job = self.get(job_id)
        entry = next((a for a in job['artifacts'] if a['id'] == identifier(artifact_id)), None)
        if entry is None:
            raise ValueError('ARTIFACT_NOT_FOUND')
        path = (self.folder(job_id) / entry['relative_path']).resolve()
        if not path.is_relative_to(self.folder(job_id)) or not path.is_file():
            raise ValueError('ARTIFACT_NOT_FOUND')
        return entry, path

    def add_file(self, job_id: str, name: str, payload: bytes, role: str) -> dict:
        extension = validate_upload(name, payload, role)
        entry = {'id': uuid.uuid4().hex, 'name': Path(name).name[:200], 'extension': extension,
                 'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(), 'role': role}
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self.read(db, job_id)
            if job['status'] != 'CREATED':
                raise ValueError('SOURCE_LOCKED_CREATE_NEW_JOB')
            if len(job['files']) >= int(os.getenv('MAX_JOB_FILES', '20')):
                raise ValueError('FILE_COUNT_LIMIT')
            path = self.folder(job_id) / 'originals' / entry['id'] / ('source' + extension)
            atomic_write(path, payload)
            job['files'].append(entry)
            self.save(db, job)
        return entry
