"""File-first routes kept separate from the backward-compatible browser API."""
from __future__ import annotations

import os
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from worksheet_core.file_jobs import FileJobStore
from worksheet_core.file_settings import Settings, public_settings, save_settings


class CreateDocumentJob(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instructions: str = Field(default='', max_length=16000)


class Approval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    digest: str = Field(min_length=1, max_length=64)


class Revision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    answers: dict[str, str] = Field(default_factory=dict, max_length=2000)


class FileRole(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: str = Field(max_length=30)


class Classification(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    classification: str = Field(max_length=30)


class Generate(BaseModel):
    model_config = ConfigDict(extra='forbid')


def install_file_routes(app, root, authenticated):
    store = FileJobStore(root)
    app.state.file_store = store

    @app.middleware('http')
    async def document_csrf(request: Request, call_next):
        if request.url.path.startswith('/api/document-') and request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            # Non-simple same-origin header cannot be sent by a cross-site form;
            # no CORS permission is granted to foreign origins.
            if request.cookies.get('worksheet_session'):
                origin = request.headers.get('origin')
                expected = urlsplit(str(request.url))
                if request.headers.get('X-Document-Request') != '1' or (origin and origin != f'{expected.scheme}://{expected.netloc}'):
                    return JSONResponse({'detail': 'CSRF_REJECTED'}, status_code=403)
        return await call_next(request)

    def guarded(action):
        try:
            return action()
        except ValueError as exc:
            code = str(exc)
            # Only internal all-caps error codes; never echo parser/document text.
            safe = code if len(code) < 100 and code.replace('_', '').isalnum() and code.upper() == code else 'INVALID_DOCUMENT_REQUEST'
            raise HTTPException(404 if safe.endswith('NOT_FOUND') or safe == 'INVALID_ID' else 409, safe) from None

    @app.get('/healthz')
    def health():
        return {'status': 'ok'}

    @app.get('/readyz')
    def ready():
        with store.connect() as db:
            db.execute('SELECT 1').fetchone()
        return {'status': 'ready', 'browser_required': False}

    @app.get('/api/document-settings', dependencies=[Depends(authenticated)])
    def settings_get():
        return guarded(lambda: public_settings(root))

    @app.put('/api/document-settings', dependencies=[Depends(authenticated)])
    def settings_put(body: Settings):
        guarded(lambda: save_settings(root, body))
        return public_settings(root)

    router = APIRouter(prefix='/api/document-jobs', dependencies=[Depends(authenticated)])

    @router.post('', status_code=201)
    def create(body: CreateDocumentJob):
        return guarded(lambda: store.create(body.instructions))

    @router.get('')
    def history():
        return store.list()

    @router.get('/{job_id}')
    def get(job_id: str):
        return guarded(lambda: store.get(job_id))

    @router.delete('/{job_id}')
    def delete(job_id: str):
        return guarded(lambda: store.delete(job_id))

    @router.post('/{job_id}/files', status_code=201)
    async def upload(job_id: str, file: UploadFile = File(...), role: str = Form('unknown')):
        limit = int(os.getenv('MAX_UPLOAD_BYTES', '52428800'))
        payload = await file.read(limit + 1)
        if len(payload) > limit:
            raise HTTPException(413, 'UPLOAD_LIMIT')
        return guarded(lambda: store.add_file(job_id, file.filename or '', payload, role))

    @router.post('/{job_id}/analyze', status_code=202)
    def analyze(job_id: str):
        return {'operation_id': guarded(lambda: store.schedule(job_id, 'analyze'))}

    @router.get('/{job_id}/targets')
    def targets(job_id: str):
        return guarded(lambda: store.registry(job_id))

    @router.patch('/{job_id}/files/{file_id}')
    def role(job_id: str, file_id: str, body: FileRole):
        return guarded(lambda: store.set_role(job_id, file_id, body.role))

    @router.patch('/{job_id}/targets/{target_id}')
    def classify(job_id: str, target_id: str, body: Classification):
        return guarded(lambda: store.classify(job_id, target_id, body.revision, body.classification))

    @router.post('/{job_id}/generate', status_code=202)
    def generate(job_id: str, body: Generate):
        return {'operation_id': guarded(lambda: store.schedule(job_id, 'generate'))}

    @router.get('/{job_id}/plans/{revision}')
    def plan(job_id: str, revision: int):
        return guarded(lambda: store.plan(job_id, revision))

    @router.patch('/{job_id}/plans/{revision}')
    def revise(job_id: str, revision: int, body: Revision):
        return guarded(lambda: store.revise(job_id, revision, body.answers))

    @router.post('/{job_id}/approve')
    def approve(job_id: str, body: Approval):
        return guarded(lambda: store.approve(job_id, body.revision, body.digest))

    @router.post('/{job_id}/preview', status_code=202)
    def preview(job_id: str):
        return {'operation_id': guarded(lambda: store.schedule(job_id, 'preview'))}

    @router.post('/{job_id}/apply', status_code=202)
    def apply(job_id: str, body: Approval):
        def queue():
            job = store.get(job_id)
            if job['plan_revision'] != body.revision or store.plan(job_id, body.revision)['digest'] != body.digest:
                raise ValueError('STALE_APPROVAL')
            return store.schedule(job_id, 'apply')
        return {'operation_id': guarded(queue)}

    @router.get('/{job_id}/artifacts/{artifact_id}')
    def artifact(job_id: str, artifact_id: str):
        entry, path = guarded(lambda: store.artifact(job_id, artifact_id))
        return FileResponse(path, filename=entry['name'], headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    @router.post('/{job_id}/cancel')
    def cancel(job_id: str):
        return guarded(lambda: store.cancel(job_id))

    app.include_router(router)
    return store
