from __future__ import annotations

import asyncio
import grp
import hashlib
import json
import math
import os
import secrets
import sqlite3
import time
import uuid
import zipfile
from pathlib import Path
from typing import Annotated, Any, Callable, Literal

import bcrypt
import httpx
import websockets
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict

from app.dashboard import DASHBOARD_HTML
from worksheet_core.browser_write import GoogleDocsTarget, WriteSessionCredentials, matches_write_session_secret, new_write_session_credentials, parse_google_docs_target
from worksheet_core.generation import GenerationError, JsonCompletionProvider, generate_drafts
from worksheet_core.llm import ChatProvider, ProviderConfig, ProviderError
from worksheet_core.models import Analysis, AnswerSlot, Location, MarkedLocation
from worksheet_core.operations import OperationQueue
from worksheet_core.states import JobState, transition
from worksheet_core.writing import WritingStore

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_UPLOAD_BYTES = int(os.getenv("APP_MAX_UPLOAD_MB", "25")) * 1024 * 1024
BROWSER_WRITE_TTL_SECONDS = int(os.getenv("APP_BROWSER_WRITE_TTL_SECONDS", "900"))


class ExportRequest(BaseModel):
    answers: dict[str, str]


class GenerateRequest(BaseModel):
    preset: str = "direct"
    additional_instruction: str = ""


class ApprovalRequest(BaseModel):
    answers: dict[str, str] = {}


class BrowserWritePrepareRequest(BaseModel):
    target_url: str


class BrowserWriteCheckpointRequest(BaseModel):
    session_id: str
    session_secret: str
    sequence: int
    outcome: Literal["written", "paused", "cancelled", "target_mismatch"]


class ServerBrowserApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    settings: dict[str, Any] = {}


class ServerBrowserTypeRequest(BaseModel):
    sequence: int
    settings: dict[str, Any] = {}


class WriterRequestError(HTTPException):
    def __init__(self, status_code: int, detail: Any, writer_code: str | None, mutation_started: bool | None):
        super().__init__(status_code, detail)
        self.writer_code = writer_code
        self.writer_mutation_started = mutation_started


class JobStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = data_dir / "worksheet.db"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                  id TEXT PRIMARY KEY, source_path TEXT NOT NULL, status TEXT NOT NULL,
                  analysis_json TEXT, answers_json TEXT, artifact_path TEXT, created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                  token TEXT PRIMARY KEY, expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS job_events (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
                  old_status TEXT, new_status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL,
                  FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS browser_write_sessions (
                  session_id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE,
                  secret_digest TEXT NOT NULL, target_document_id TEXT NOT NULL,
                  expires_at INTEGER NOT NULL, next_sequence INTEGER NOT NULL DEFAULT 1,
                  entry_count INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'ready',
                  FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS remote_browser_sessions (
                  token TEXT PRIMARY KEY, owner_digest TEXT NOT NULL, expires_at INTEGER NOT NULL
                );
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            if "answers_json" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN answers_json TEXT")
            if "target_document_id" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN target_document_id TEXT")
            if "source_text_sha256" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN source_text_sha256 TEXT")
            if "auto_apply_started" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN auto_apply_started INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS automatic_write_claims (document_id TEXT PRIMARY KEY, job_id TEXT NOT NULL)")
        self.operations = OperationQueue(self.db_path)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def new_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("INSERT INTO sessions VALUES (?, ?)", (token, int(time.time()) + 8 * 3600))
        return token

    def session_valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self.connect() as db:
            row = db.execute("SELECT 1 FROM sessions WHERE token=? AND expires_at>?", (token, int(time.time()))).fetchone()
        return row is not None

    def create_remote_browser_session(self, owner_token: str, *, lifetime_seconds: int = 600) -> str:
        token = secrets.token_urlsafe(32)
        owner_digest = hashlib.sha256(owner_token.encode("utf-8")).hexdigest()
        with self.connect() as db:
            db.execute("DELETE FROM remote_browser_sessions WHERE expires_at<=?", (int(time.time()),))
            db.execute(
                "INSERT INTO remote_browser_sessions (token, owner_digest, expires_at) VALUES (?, ?, ?)",
                (token, owner_digest, int(time.time()) + lifetime_seconds),
            )
        return token

    def remote_browser_session_valid(self, token: str, owner_token: str) -> bool:
        owner_digest = hashlib.sha256(owner_token.encode("utf-8")).hexdigest()
        with self.connect() as db:
            row = db.execute(
                "SELECT 1 FROM remote_browser_sessions WHERE token=? AND owner_digest=? AND expires_at>?",
                (token, owner_digest, int(time.time())),
            ).fetchone()
        return row is not None

    def create_job(self, source_path: Path) -> str:
        job_id = str(uuid.uuid4())
        now = int(time.time())
        with self.connect() as db:
            db.execute("INSERT INTO jobs (id, source_path, status, created_at) VALUES (?, ?, ?, ?)", (job_id, str(source_path), JobState.UPLOADED.value, now))
            db.execute("INSERT INTO job_events (job_id, old_status, new_status, created_at) VALUES (?, ?, ?, ?)", (job_id, None, JobState.UPLOADED.value, now))
        return job_id

    def get(self, job_id: str) -> sqlite3.Row:
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "job not found")
        return row

    def events(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT old_status, new_status, detail, created_at FROM job_events WHERE job_id=? ORDER BY id",
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def update(self, job_id: str, **fields: str) -> None:
        allowed = {"analysis_json", "answers_json", "artifact_path"}
        if not fields or not set(fields).issubset(allowed):
            raise ValueError("invalid job update")
        assignment = ", ".join(f"{key}=?" for key in fields)
        with self.connect() as db:
            db.execute(f"UPDATE jobs SET {assignment} WHERE id=?", (*fields.values(), job_id))

    def transition(self, job_id: str, target: JobState, *, detail: str = "", **fields: str) -> None:
        allowed = {"analysis_json", "answers_json", "artifact_path"}
        if not set(fields).issubset(allowed):
            raise ValueError("invalid transition update")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "job not found")
            try:
                current = JobState(row["status"])
                transition(current, target)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            values = [target.value, *fields.values(), job_id]
            assignments = ["status=?", *(f"{key}=?" for key in fields)]
            db.execute(f"UPDATE jobs SET {', '.join(assignments)} WHERE id=?", values)
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, current.value, target.value, detail[:500], int(time.time())),
            )

    def note(self, job_id: str, detail: str) -> None:
        with self.connect() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "job not found")
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, row["status"], row["status"], detail[:500], int(time.time())),
            )

    def claim_automatic_write(self, job_id: str) -> None:
        """Durably claim before contacting the writer, including across API workers."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None or job["status"] not in {"APPROVED", "DOCX_READY"} or job["auto_apply_started"]:
                raise HTTPException(409, "automatic writing is unavailable; reimport required")
            if db.execute("SELECT job_id FROM browser_writing_claim LIMIT 1").fetchone():
                raise HTTPException(409, "browser is reserved by a durable writing operation")
            try:
                db.execute("INSERT INTO automatic_write_claims VALUES (?, ?)", (job["target_document_id"], job_id))
            except sqlite3.IntegrityError as exc:
                raise HTTPException(409, "automatic writing is already active for this Google Doc") from exc
            db.execute("UPDATE jobs SET status='BROWSER_WRITING', auto_apply_started=1 WHERE id=?", (job_id,))
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, job["status"], "BROWSER_WRITING", "automatic anchor replacement started", int(time.time())),
            )

    def create_browser_write_session(
        self,
        job_id: str,
        target: GoogleDocsTarget,
        *,
        credentials: WriteSessionCredentials,
        expires_at: int,
        entry_count: int,
        next_sequence: int = 1,
    ) -> str:
        with self.connect() as db:
            db.execute("DELETE FROM browser_write_sessions WHERE job_id=?", (job_id,))
            db.execute(
                """INSERT INTO browser_write_sessions
                   (session_id, job_id, secret_digest, target_document_id, expires_at, next_sequence, entry_count)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (credentials.session_id, job_id, credentials.secret_digest, target.document_id, expires_at, next_sequence, entry_count),
            )
        return credentials.session_id

    def browser_write_next_sequence(self, job_id: str) -> int:
        with self.connect() as db:
            session = db.execute("SELECT next_sequence FROM browser_write_sessions WHERE job_id=?", (job_id,)).fetchone()
        return session["next_sequence"] if session else 1

    def checkpoint_browser_write_session(
        self,
        job_id: str,
        *,
        session_id: str,
        session_secret: str,
        sequence: int,
        outcome: str,
    ) -> bool:
        with self.connect() as db:
            session = db.execute(
                "SELECT secret_digest, expires_at, next_sequence, entry_count FROM browser_write_sessions WHERE session_id=? AND job_id=?",
                (session_id, job_id),
            ).fetchone()
            if session is None or not matches_write_session_secret(session_secret, session["secret_digest"]):
                raise HTTPException(403, "invalid browser write session")
            if session["expires_at"] <= int(time.time()):
                raise HTTPException(409, "browser write session expired")
            if sequence != session["next_sequence"]:
                raise HTTPException(409, "browser write entries must be confirmed in order")
            if outcome == "written":
                next_sequence = sequence + 1
                db.execute("UPDATE browser_write_sessions SET next_sequence=? WHERE session_id=?", (next_sequence, session_id))
                return next_sequence > session["entry_count"]
        return False

    def server_browser_write_target(self, job_id: str, sequence: int) -> GoogleDocsTarget:
        with self.connect() as db:
            session = db.execute(
                "SELECT target_document_id, expires_at, next_sequence FROM browser_write_sessions WHERE job_id=?",
                (job_id,),
            ).fetchone()
        if session is None:
            raise HTTPException(409, "server browser writing has not been prepared")
        if session["expires_at"] <= int(time.time()):
            raise HTTPException(409, "server browser write session expired")
        if sequence != session["next_sequence"]:
            raise HTTPException(409, "server browser write entries must be confirmed in order")
        return GoogleDocsTarget(origin="https://docs.google.com", document_id=session["target_document_id"])

    def confirm_server_browser_write(self, job_id: str, sequence: int) -> bool:
        with self.connect() as db:
            session = db.execute(
                "SELECT session_id, expires_at, next_sequence, entry_count FROM browser_write_sessions WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if session is None:
                raise HTTPException(409, "server browser writing has not been prepared")
            if session["expires_at"] <= int(time.time()):
                raise HTTPException(409, "server browser write session expired")
            if sequence != session["next_sequence"]:
                raise HTTPException(409, "server browser write entries must be confirmed in order")
            next_sequence = sequence + 1
            db.execute("UPDATE browser_write_sessions SET next_sequence=? WHERE session_id=?", (next_sequence, session["session_id"]))
            return next_sequence > session["entry_count"]


def _analysis_from_dict(value: dict) -> Analysis:
    def location(data: dict) -> Location:
        return Location(**data)
    return Analysis(
        document_context=value.get("document_context", ""),
        answer_slots=[AnswerSlot(location=location(slot.pop("location")), **slot) for slot in value.get("answer_slots", [])],
        ignored_image_requests=[MarkedLocation(location=location(item.pop("location")), **item) for item in value.get("ignored_image_requests", [])],
        requires_user_input=[MarkedLocation(location=location(item.pop("location")), **item) for item in value.get("requires_user_input", [])],
    )


def _browser_write_entries(job: sqlite3.Row) -> list[dict[str, Any]]:
    if not job["analysis_json"] or not job["answers_json"]:
        raise HTTPException(409, "approved answers are required before browser writing")
    analysis = _analysis_from_dict(json.loads(job["analysis_json"])["analysis"])
    answers = {
        item["slot_id"]: item["answer"]
        for item in json.loads(job["answers_json"])
        if isinstance(item, dict) and isinstance(item.get("slot_id"), str) and isinstance(item.get("answer"), str)
    }
    entries = [
        {"sequence": index, "slot_id": slot.slot_id, "prompt": slot.prompt, "answer": answers.get(slot.slot_id, ""),
         "anchor": slot.placeholder, "auto_replace": slot.placeholder == "[Answer Here]", "location": slot.location.descriptor()}
        for index, slot in enumerate(analysis.answer_slots, start=1)
    ]
    if not entries or any(not entry["answer"] for entry in entries):
        raise HTTPException(409, "every answer slot needs reviewed text before browser writing")
    return entries


def _validate_docx(payload: bytes, filename: str) -> None:
    if not filename.lower().endswith(".docx") or len(payload) > MAX_UPLOAD_BYTES or payload[:2] != b"PK":
        raise HTTPException(400, "only DOCX uploads under 25 MiB are accepted")
    try:
        with zipfile.ZipFile(__import__("io").BytesIO(payload)) as archive:
            infos = archive.infolist()
            if len(infos) > 10_000 or sum(item.file_size for item in infos) > 200 * 1024 * 1024:
                raise HTTPException(400, "DOCX archive is too large to inspect safely")
            if "word/document.xml" not in archive.namelist():
                raise HTTPException(400, "not a Word DOCX file")
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, "invalid DOCX archive") from exc


def _configured_password(explicit: str | None) -> str:
    if explicit is not None:
        return explicit
    password_file = os.getenv("ADMIN_PASSWORD_FILE")
    if password_file:
        try:
            value = Path(password_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError("ADMIN_PASSWORD_FILE cannot be read") from exc
        if not value:
            raise RuntimeError("ADMIN_PASSWORD_FILE is empty")
        return value
    raise RuntimeError("ADMIN_PASSWORD_FILE is required when no explicit test password is supplied")


def _configured_llm_provider() -> JsonCompletionProvider | None:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not base_url or not model or model == "replace-me":
        return None
    key = os.getenv("LLM_API_KEY", "")
    key_file = os.getenv("LLM_API_KEY_FILE")
    if key_file:
        try:
            key = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return None
    try:
        return ChatProvider(ProviderConfig(
            provider=os.getenv("LLM_PROVIDER", "openai-compatible"),
            base_url=base_url,
            model=model,
            api_key=key,
            temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
            timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "120")),
        ))
    except (ProviderError, ValueError):
        return None


def _safe_writer_code(value: Any) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 64 and all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in value) else None


def _safe_typing_settings(settings: dict) -> dict:
    result = {}
    for key in ("mode", "humanLike", "minDelayMs", "maxDelayMs", "pauseIntensity", "interAnswerDelayMs", "typoRate"):
        if key not in settings:
            continue
        value = settings[key]
        if key == "mode":
            result[key] = value if value in ("normal", "character_by_character") else "<invalid>"
        elif type(value) is bool or (type(value) in (int, float) and abs(value) <= 1_000_000 and math.isfinite(value)):
            result[key] = value
        else:
            result[key] = "<invalid>"
    return result


def create_app(
    data_dir: str | Path | None = None,
    admin_password: str | None = None,
    llm_provider: JsonCompletionProvider | None = None,
    writer_request: Callable[[str, dict], dict] | None = None,
    writer_document_export: Callable[[], tuple[bytes, str] | tuple[bytes, str, str]] | None = None,
) -> FastAPI:
    root = Path(data_dir or os.getenv("APP_DATA_DIR", "/data"))
    password = _configured_password(admin_password)
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt())
    store = JobStore(root)
    writing = WritingStore(store.db_path)
    provider = llm_provider or _configured_llm_provider()
    app = FastAPI(title="Worksheet Automation", docs_url=None, redoc_url=None)
    app.state.store = store
    app.state.writing = writing

    def authenticated_session(request: Request) -> str:
        token = request.cookies.get("worksheet_session")
        if not store.session_valid(token):
            raise HTTPException(401, "login required")
        assert token is not None
        return token

    def authenticated(request: Request) -> None:
        authenticated_session(request)

    from app.file_routes import install_file_routes
    install_file_routes(app, root, authenticated)

    def call_writer(path: str, payload: dict) -> dict:
        if path in {"/browser/navigate", "/browser/type", "/browser/replace-anchors"}:
            ensure_browser_unclaimed()
        if writer_request is not None:
            return writer_request(path, payload)
        base_url = os.getenv("BROWSER_WRITER_BASE_URL", "http://127.0.0.1:3100").rstrip("/")
        try:
            response = httpx.post(f"{base_url}{path}", json=payload,
                                  timeout=600 if path == "/browser/replace-anchors" else 180 if path == "/browser/preflight" else 30)
        except httpx.HTTPError as exc:
            raise HTTPException(503, "persistent server browser is unavailable") from exc
        if response.status_code >= 400:
            try:
                body = response.json()
                detail = body.get("error", "server browser request failed")
            except (ValueError, AttributeError):
                body = {}
                detail = "server browser request failed"
            raise WriterRequestError(response.status_code, detail, _safe_writer_code(body.get("error_code")),
                                     body.get("mutation_started") if type(body.get("mutation_started")) is bool else None)
        try:
            return response.json()
        except ValueError as exc:
            raise HTTPException(503, "persistent server browser returned an invalid response") from exc

    def ensure_browser_unclaimed() -> None:
        with store.connect() as db:
            if db.execute("SELECT job_id FROM browser_writing_claim LIMIT 1").fetchone():
                raise HTTPException(409, "browser is reserved by a durable writing operation; cancel or reconcile it first")

    def export_current_server_document() -> tuple[bytes, str, str | None]:
        if writer_document_export is not None:
            exported = writer_document_export()
            if len(exported) == 2:
                return exported[0], exported[1], None  # Legacy injected exporters only.
            digest = exported[2]
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise HTTPException(503, "persistent server browser returned an invalid source baseline")
            return exported
        base_url = os.getenv("BROWSER_WRITER_BASE_URL", "http://127.0.0.1:3100").rstrip("/")
        try:
            response = httpx.get(f"{base_url}/browser/current-document.docx", timeout=180)
        except httpx.HTTPError as exc:
            raise HTTPException(503, "persistent server browser is unavailable") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("error", "could not read the current Google Doc")
            except (ValueError, AttributeError):
                detail = "could not read the current Google Doc"
            raise HTTPException(response.status_code, detail)
        document_id = response.headers.get("x-google-doc-document-id", "")
        if not document_id or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for character in document_id):
            raise HTTPException(503, "persistent server browser returned an invalid Google Doc identity")
        digest = response.headers.get("x-google-doc-source-sha256", "")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise HTTPException(503, "persistent server browser returned an invalid source baseline")
        return response.content, document_id, digest

    def create_source_job(payload: bytes) -> str:
        _validate_docx(payload, "source.docx")
        job_dir = root / "jobs" / str(uuid.uuid4())
        job_dir.mkdir(parents=True, exist_ok=False)
        worker_group = os.getenv("APP_WORKER_GROUP", "").strip()
        if worker_group:
            os.chown(job_dir, -1, grp.getgrnam(worker_group).gr_gid)
            job_dir.chmod(0o2775)
        source = job_dir / "original.docx"
        source.write_bytes(payload)
        return store.create_job(source)

    async def fetch_browser_asset(asset: str, query: str) -> Response:
        if not asset or any(part in {"", ".", ".."} for part in asset.split("/")):
            raise HTTPException(404, "browser asset not found")
        base_url = os.getenv("BROWSER_REMOTE_BASE_URL", "http://127.0.0.1:6080").rstrip("/")
        url = f"{base_url}/{asset}"
        if query:
            url = f"{url}?{query}"
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                remote = await client.get(url)
        except httpx.HTTPError as exc:
            raise HTTPException(503, "server browser is unavailable") from exc
        headers = {name: value for name, value in remote.headers.items() if name.lower() in {"content-type", "cache-control"}}
        return Response(content=remote.content, status_code=remote.status_code, headers=headers)

    async def bridge_browser_websocket(websocket: WebSocket) -> None:
        base_url = os.getenv("BROWSER_REMOTE_BASE_URL", "http://127.0.0.1:6080").rstrip("/")
        remote_url = f"{base_url.replace('http://', 'ws://', 1).replace('https://', 'wss://', 1)}/websockify"
        async with websockets.connect(remote_url) as remote:
            async def browser_to_remote() -> None:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        await remote.send(message["bytes"])
                    elif message.get("text") is not None:
                        await remote.send(message["text"])

            async def remote_to_browser() -> None:
                async for message in remote:
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)

            tasks = [asyncio.create_task(browser_to_remote()), asyncio.create_task(remote_to_browser())]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    app.state.browser_asset_proxy = fetch_browser_asset

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/browser/connect", status_code=201)
    def connect_remote_browser(request: Request) -> dict[str, str]:
        owner_token = authenticated_session(request)
        token = store.create_remote_browser_session(owner_token)
        return {"url": f"/remote-browser/{token}/vnc.html?autoconnect=true&resize=scale&path=remote-browser/{token}/websockify"}

    @app.get("/remote-browser/{token}/{asset:path}")
    async def remote_browser_asset(token: str, asset: str, request: Request) -> Response:
        owner_token = authenticated_session(request)
        if not store.remote_browser_session_valid(token, owner_token):
            raise HTTPException(403, "remote browser session is unavailable")
        return await app.state.browser_asset_proxy(asset, request.url.query)

    @app.websocket("/remote-browser/{token}/websockify")
    async def remote_browser_websocket(websocket: WebSocket, token: str) -> None:
        owner_token = websocket.cookies.get("worksheet_session")
        if not owner_token or not store.session_valid(owner_token) or not store.remote_browser_session_valid(token, owner_token):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            await bridge_browser_websocket(websocket)
        except (OSError, websockets.WebSocketException):
            await websocket.close(code=1011)

    @app.get("/login", response_class=HTMLResponse)
    def login_page() -> str:
        return '<form method="post"><label>Password <input name="password" type="password"></label><button>Sign in</button></form>'

    login_failures: dict[str, list[float]] = {}

    @app.post("/login")
    def login(request: Request, password: Annotated[str, Form()]) -> RedirectResponse:
        address = request.client.host if request.client else 'local'
        now = time.monotonic()
        recent = [stamp for stamp in login_failures.get(address, []) if now - stamp < 60]
        if len(recent) >= 10:
            raise HTTPException(429, 'Too many login attempts; retry in one minute.')
        encoded = password.encode()
        if len(encoded) > 72 or not bcrypt.checkpw(encoded, password_hash):
            login_failures[address] = [*recent, now]
            raise HTTPException(401, "invalid credentials")
        login_failures.pop(address, None)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("worksheet_session", store.new_session(), httponly=True, samesite="lax",
                            secure=os.getenv('APP_SECURE_COOKIES', 'false').lower() == 'true')
        return response

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        if not store.session_valid(request.cookies.get("worksheet_session")):
            return RedirectResponse("/login", status_code=303)
        from app.file_dashboard import FILE_DASHBOARD_HTML
        return HTMLResponse(FILE_DASHBOARD_HTML, headers={"Cache-Control": "no-store"})

    @app.get('/browser', response_class=HTMLResponse, dependencies=[Depends(authenticated)])
    def browser_dashboard():
        return HTMLResponse(DASHBOARD_HTML, headers={'Cache-Control': 'no-store'})

    @app.post("/api/jobs/upload", status_code=201)
    async def upload(file: UploadFile = File(...), _: None = Depends(authenticated)) -> dict[str, str]:
        payload = await file.read()
        _validate_docx(payload, file.filename or "")
        job_id = create_source_job(payload)
        return {"id": job_id, "status": "UPLOADED"}

    @app.post("/api/jobs/import-current-google-doc", status_code=201)
    def import_current_google_doc(_: None = Depends(authenticated)) -> dict[str, str]:
        payload, document_id, source_digest = export_current_server_document()
        job_id = create_source_job(payload)
        with store.connect() as db:
            db.execute("UPDATE jobs SET target_document_id=?,source_text_sha256=? WHERE id=?", (document_id, source_digest, job_id))
        operation_id = store.operations.enqueue(
            job_id,
            "analyze",
            {"ocr_enabled": os.getenv("OCR_ENABLED", "false").lower() == "true"},
        )
        return {
            "id": job_id,
            "status": JobState.UPLOADED.value,
            "operation_id": str(operation_id),
            "target_url": f"https://docs.google.com/document/d/{document_id}/edit",
        }

    @app.post("/api/jobs/{job_id}/analyze", status_code=202)
    def analyze(job_id: str, _: None = Depends(authenticated)) -> dict[str, str]:
        job = store.get(job_id)
        if JobState(job["status"]) is not JobState.UPLOADED:
            raise HTTPException(409, "only uploaded jobs can be queued for analysis")
        operation_id = store.operations.enqueue(
            job_id,
            "analyze",
            {"ocr_enabled": os.getenv("OCR_ENABLED", "false").lower() == "true"},
        )
        return {"status": job["status"], "operation_id": str(operation_id)}

    @app.post("/api/jobs/{job_id}/generate", status_code=202)
    def generate(job_id: str, request: GenerateRequest, _: None = Depends(authenticated)) -> dict[str, str]:
        job = store.get(job_id)
        if not job["analysis_json"] or JobState(job["status"]) not in {JobState.PARSED, JobState.FAILED}:
            raise HTTPException(409, "analyze the document before generating drafts")
        operation_id = store.operations.enqueue(
            job_id,
            "generate",
            {"preset": request.preset[:80], "additional_instruction": request.additional_instruction[:2000]},
        )
        return {"status": job["status"], "operation_id": str(operation_id)}

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str, _: None = Depends(authenticated)) -> dict:
        job = store.get(job_id)
        return {
            "id": job["id"],
            "status": job["status"],
            "analysis": json.loads(job["analysis_json"]) if job["analysis_json"] else None,
            "answers": json.loads(job["answers_json"]) if job["answers_json"] else [],
            "target_url": f"https://docs.google.com/document/d/{job['target_document_id']}/edit" if job["target_document_id"] else None,
            "events": store.events(job_id),
        }

    @app.post("/api/jobs/{job_id}/approve")
    def approve(job_id: str, request: ApprovalRequest, _: None = Depends(authenticated)) -> dict[str, str]:
        job = store.get(job_id)
        if not job["analysis_json"]:
            raise HTTPException(409, "analyze the document before approving answers")
        analysis = _analysis_from_dict(json.loads(job["analysis_json"])["analysis"])
        known_ids = {slot.slot_id for slot in analysis.answer_slots}
        saved = {item["slot_id"]: item for item in json.loads(job["answers_json"] or "[]") if isinstance(item, dict) and item.get("slot_id") in known_ids}
        for slot_id, answer in request.answers.items():
            if slot_id not in known_ids or not isinstance(answer, str) or len(answer) > 10_000:
                raise HTTPException(400, "invalid reviewed answer")
            saved[slot_id] = {**saved.get(slot_id, {"slot_id": slot_id, "confidence": "low", "source_links": []}), "answer": answer.strip()}
        missing = known_ids - set(saved)
        if missing or any(not item.get("answer") for item in saved.values()):
            raise HTTPException(409, "every answer slot needs reviewed text before approval")
        store.transition(job_id, JobState.APPROVED, answers_json=json.dumps(list(saved.values())), detail="answers approved")
        return {"status": JobState.APPROVED.value}

    @app.post("/api/jobs/{job_id}/browser-write/prepare", status_code=201)
    def prepare_browser_write(job_id: str, request: BrowserWritePrepareRequest, _: None = Depends(authenticated)) -> dict:
        job = store.get(job_id)
        if JobState(job["status"]) not in {JobState.APPROVED, JobState.DOCX_READY, JobState.PAUSED, JobState.NEEDS_TARGET_REVIEW}:
            raise HTTPException(409, "approve reviewed answers before browser writing")
        try:
            target = parse_google_docs_target(request.target_url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if job["auto_apply_started"]:
            raise HTTPException(409, "automatic writing was attempted; reimport required")
        if job["target_document_id"] and target.document_id != job["target_document_id"]:
            raise HTTPException(409, "confirmed Google Doc cannot be retargeted")
        next_sequence = store.browser_write_next_sequence(job_id)
        entries = [entry for entry in _browser_write_entries(job) if int(entry["sequence"]) >= next_sequence]
        if not entries:
            raise HTTPException(409, "all browser write entries are already confirmed")
        credentials = new_write_session_credentials()
        expires_at = int(time.time()) + BROWSER_WRITE_TTL_SECONDS
        store.create_browser_write_session(
            job_id,
            target,
            credentials=credentials,
            expires_at=expires_at,
            entry_count=next_sequence + len(entries) - 1,
            next_sequence=next_sequence,
        )
        store.transition(job_id, JobState.BROWSER_WRITING, detail="browser write package prepared")
        return {
            "version": 1,
            "session_id": credentials.session_id,
            "session_secret": credentials.session_secret,
            "expires_at": expires_at,
            "target": {"origin": target.origin, "document_id": target.document_id},
            "entry_count": next_sequence + len(entries) - 1,
            "entries": entries,
        }

    @app.post("/api/jobs/{job_id}/browser-write/checkpoint")
    def checkpoint_browser_write(job_id: str, request: BrowserWriteCheckpointRequest, _: None = Depends(authenticated)) -> dict[str, str | bool]:
        job = store.get(job_id)
        if JobState(job["status"]) is not JobState.BROWSER_WRITING:
            raise HTTPException(409, "browser writing is not active for this job")
        completed = store.checkpoint_browser_write_session(
            job_id,
            session_id=request.session_id,
            session_secret=request.session_secret,
            sequence=request.sequence,
            outcome=request.outcome,
        )
        if request.outcome == "written":
            if completed:
                store.transition(job_id, JobState.COMPLETED, detail=f"browser write entry {request.sequence} confirmed; all entries complete")
                return {"status": JobState.COMPLETED.value, "completed": True}
            store.note(job_id, f"browser write entry {request.sequence} confirmed")
            return {"status": JobState.BROWSER_WRITING.value, "completed": False}
        if request.outcome == "paused":
            store.transition(job_id, JobState.PAUSED, detail=f"browser write paused at entry {request.sequence}")
            return {"status": JobState.PAUSED.value, "completed": False}
        if request.outcome == "cancelled":
            store.transition(job_id, JobState.CANCELLED, detail=f"browser write cancelled at entry {request.sequence}")
            return {"status": JobState.CANCELLED.value, "completed": False}
        if request.outcome == "target_mismatch":
            store.transition(job_id, JobState.NEEDS_TARGET_REVIEW, detail="browser write target did not match the prepared Google Doc")
            return {"status": JobState.NEEDS_TARGET_REVIEW.value, "completed": False}
        return {"status": JobState.BROWSER_WRITING.value, "completed": False}

    def automatic_write_payload(job: sqlite3.Row, settings: dict) -> dict:
        if not job["target_document_id"]:
            raise HTTPException(409, "confirm and import the current Google Doc before automatic writing")
        entries = _browser_write_entries(job)
        analysis = _analysis_from_dict(json.loads(job["analysis_json"])["analysis"])
        manual = [slot.slot_id for slot in analysis.answer_slots if slot.placeholder != "[Answer Here]"]
        if manual:
            raise HTTPException(409, {"code": "manual_mapping_required", "slot_ids": manual})
        target_url = f'https://docs.google.com/document/d/{job["target_document_id"]}/edit'
        return {
            "targetUrl": target_url,
            "sourceContext": analysis.document_context,
            **({"sourceTextSha256": job["source_text_sha256"]} if job["source_text_sha256"] else {}),
            "entries": [{"sequence": entry["sequence"], "slot_id": entry["slot_id"], "anchor": "[Answer Here]", "answer": entry["answer"]} for entry in entries],
            "settings": settings,
        }

    @app.get("/api/browser/status")
    def browser_status(_: None = Depends(authenticated)) -> dict:
        try:
            return call_writer("/browser/status", {})
        except Exception:
            return {"connected": False, "authentication": "unknown", "editor_ready": False,
                    "document_open": False, "busy": False, "error_code": "BROWSER_UNAVAILABLE"}

    def effective_typing_settings(settings: dict) -> dict:
        normalized = call_writer("/typing-settings", {"settings": settings})
        effective = normalized.get("settings") if isinstance(normalized, dict) else None
        if not isinstance(effective, dict) or effective.get("mode") not in {"normal", "character_by_character"} or effective.get("typoRate") != 0:
            raise HTTPException(503, "writer returned invalid effective typing settings")
        return effective

    @app.post("/api/typing-settings")
    def typing_settings(request: ServerBrowserApplyRequest, _: None = Depends(authenticated)) -> dict:
        return {"settings": effective_typing_settings(request.settings)}

    @app.get("/api/jobs/{job_id}/writing")
    def writing_status(job_id: str, _: None = Depends(authenticated)) -> dict:
        store.get(job_id)
        return writing.status(job_id) or {"status": "idle"}

    @app.post("/api/jobs/{job_id}/writing", status_code=202)
    def enqueue_writing(job_id: str, request: ServerBrowserApplyRequest, _: None = Depends(authenticated)) -> dict:
        job = store.get(job_id)
        if job["status"] not in {"APPROVED", "DOCX_READY"}:
            raise HTTPException(409, "approve answers before queuing writing; use safe resume for interrupted operations")
        payload = automatic_write_payload(job, request.settings)
        if not job["source_text_sha256"]:
            raise HTTPException(409, "reimport this legacy job to capture an exact source baseline before durable writing")
        payload["settings"] = effective_typing_settings(request.settings)
        try:
            return writing.enqueue(job_id, payload)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/jobs/{job_id}/writing/cancel", status_code=202)
    def cancel_writing(job_id: str, _: None = Depends(authenticated)) -> dict:
        store.get(job_id)
        try:
            return writing.cancel(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/jobs/{job_id}/writing/resume", status_code=202)
    def resume_writing(job_id: str, _: None = Depends(authenticated)) -> dict:
        store.get(job_id)
        try:
            return writing.resume(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/jobs/{job_id}/server-browser/preflight")
    def preflight_server_browser_answers(job_id: str, request: ServerBrowserApplyRequest, _: None = Depends(authenticated)) -> dict:
        job = store.get(job_id)
        if JobState(job["status"]) not in {JobState.APPROVED, JobState.DOCX_READY, JobState.NEEDS_TARGET_REVIEW}:
            raise HTTPException(409, "approve answers before checking the target")
        payload = automatic_write_payload(job, request.settings)
        store.note(job_id, "read-only preflight settings " + json.dumps(_safe_typing_settings(request.settings), sort_keys=True))
        try:
            result = call_writer("/browser/preflight", payload)
            if (not isinstance(result, dict) or result.get("status") != "ready" or result.get("source_verified") is not True
                    or result.get("documentId") != job["target_document_id"] or type(result.get("entry_count")) is not int
                    or result["entry_count"] != len(payload["entries"])):
                raise ValueError("invalid preflight response")
        except Exception as exc:
            code = _safe_writer_code(getattr(exc, "writer_code", None)) or "PREFLIGHT_FAILED"
            store.note(job_id, f"read-only preflight failed [{code}]; no document edits started")
            raise HTTPException(409, {"message": f"Preflight failed ({code}). No document edits were started; approved answers are saved. Check Advanced diagnostics.", "code": code, "mutation_started": False}) from exc
        store.note(job_id, "read-only preflight ready; no document edits made")
        return result

    @app.post("/api/jobs/{job_id}/server-browser/apply")
    def apply_server_browser_answers(job_id: str, request: ServerBrowserApplyRequest, _: None = Depends(authenticated)) -> dict:
        job = store.get(job_id)
        if JobState(job["status"]) not in {JobState.APPROVED, JobState.DOCX_READY}:
            raise HTTPException(409, "approve answers before applying; interrupted writes require reimport")
        payload = automatic_write_payload(job, request.settings)
        store.note(job_id, "automatic write settings " + json.dumps(_safe_typing_settings(request.settings), sort_keys=True))
        store.claim_automatic_write(job_id)
        expected = [entry["sequence"] for entry in payload["entries"]]
        try:
            result = call_writer("/browser/replace-anchors", payload)
            sequences = result.get("completed_sequences") if isinstance(result, dict) else None
            if (not isinstance(result, dict) or result.get("status") != "completed"
                    or result.get("verified") is not True or sequences != expected
                    or not isinstance(sequences, list) or any(type(sequence) is not int for sequence in sequences)):
                raise ValueError("writer verification failed")
        except Exception as exc:
            reason = "automatic replacement not fully verified"
            # Persist fixed diagnostics only, never arbitrary browser/document content.
            safe_reasons = {
                "document changed since import": "document source check failed",
                "request body too large": "writer request exceeded size limit",
                "could not export Google Doc text": "document export unavailable",
                "persistent browser does not match": "prepared document is not open in the server browser",
                "anchor mapping is missing or ambiguous": "answer-marker mapping is missing or ambiguous",
                "full document": "document text verification failed",
            }
            if isinstance(exc, HTTPException) and isinstance(exc.detail, str):
                reason = next((safe for prefix, safe in safe_reasons.items() if exc.detail.startswith(prefix)), reason)
            code = _safe_writer_code(getattr(exc, "writer_code", None))
            if code:
                reason += f" [{code}]"
                stage = getattr(exc, "writer_mutation_started", None)
                store.note(job_id, f"writer failure [{code}]; mutation_started={stage}")
            detail = f"{reason}; reimport required"
            store.transition(job_id, JobState.NEEDS_TARGET_REVIEW, detail=detail)
            raise HTTPException(409, detail) from exc
        finally:
            with store.connect() as db:
                db.execute("DELETE FROM automatic_write_claims WHERE job_id=?", (job_id,))
        for sequence in expected:
            store.note(job_id, f"automatic replacement entry {sequence} verified")
        store.transition(job_id, JobState.COMPLETED, detail=f"automatic replacement verified all {len(expected)} entries")
        return {"status": JobState.COMPLETED.value, "verified": True, "completed_sequences": expected}

    @app.post("/api/jobs/{job_id}/server-browser/prepare", status_code=201)
    def prepare_server_browser_write(job_id: str, request: BrowserWritePrepareRequest, _: None = Depends(authenticated)) -> dict:
        ensure_browser_unclaimed()
        job = store.get(job_id)
        if JobState(job["status"]) not in {JobState.APPROVED, JobState.DOCX_READY, JobState.PAUSED, JobState.NEEDS_TARGET_REVIEW}:
            raise HTTPException(409, "approve reviewed answers before browser writing")
        try:
            target = parse_google_docs_target(request.target_url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if job["auto_apply_started"]:
            raise HTTPException(409, "automatic writing was attempted; reimport required")
        if job["target_document_id"] and target.document_id != job["target_document_id"]:
            raise HTTPException(409, "confirmed Google Doc cannot be retargeted")
        next_sequence = store.browser_write_next_sequence(job_id)
        entries = [entry for entry in _browser_write_entries(job) if int(entry["sequence"]) >= next_sequence]
        if not entries:
            raise HTTPException(409, "all browser write entries are already confirmed")
        call_writer("/browser/navigate", {"targetUrl": request.target_url})
        credentials = new_write_session_credentials()
        expires_at = int(time.time()) + BROWSER_WRITE_TTL_SECONDS
        store.create_browser_write_session(
            job_id,
            target,
            credentials=credentials,
            expires_at=expires_at,
            entry_count=next_sequence + len(entries) - 1,
            next_sequence=next_sequence,
        )
        store.transition(job_id, JobState.BROWSER_WRITING, detail="server browser prepared the Google Doc")
        return {
            "target": {"origin": target.origin, "document_id": target.document_id},
            "entry_count": next_sequence + len(entries) - 1,
            "next_entry": entries[0],
            "entries": entries,
        }

    @app.post("/api/jobs/{job_id}/server-browser/type")
    def type_server_browser_entry(job_id: str, request: ServerBrowserTypeRequest, _: None = Depends(authenticated)) -> dict[str, str | bool | int]:
        job = store.get(job_id)
        if JobState(job["status"]) is not JobState.BROWSER_WRITING:
            raise HTTPException(409, "server browser writing is not active for this job")
        target = store.server_browser_write_target(job_id, request.sequence)
        entry = next((entry for entry in _browser_write_entries(job) if int(entry["sequence"]) == request.sequence), None)
        if entry is None:
            raise HTTPException(409, "browser write entry is unavailable")
        target_url = f"{target.origin}/document/d/{target.document_id}/edit"
        call_writer("/browser/type", {"targetUrl": target_url, "text": entry["answer"], "settings": request.settings})
        completed = store.confirm_server_browser_write(job_id, request.sequence)
        if completed:
            store.transition(job_id, JobState.COMPLETED, detail=f"server browser wrote entry {request.sequence}; all entries complete")
            return {"status": JobState.COMPLETED.value, "completed": True, "next_sequence": request.sequence + 1}
        store.note(job_id, f"server browser wrote entry {request.sequence}")
        return {"status": JobState.BROWSER_WRITING.value, "completed": False, "next_sequence": request.sequence + 1}

    @app.post("/api/jobs/{job_id}/export-docx", status_code=202)
    def export(job_id: str, request: ExportRequest, _: None = Depends(authenticated)) -> dict[str, str]:
        job = store.get(job_id)
        if JobState(job["status"]) is JobState.DOCX_READY and job["artifact_path"]:
            return {"artifact_url": f"/api/jobs/{job_id}/artifact"}
        if JobState(job["status"]) is not JobState.APPROVED:
            raise HTTPException(409, "approve reviewed answers before exporting")
        if request.answers:
            raise HTTPException(409, "save reviewed edits with the approval endpoint before exporting")
        operation_id = store.operations.enqueue(job_id, "export_docx", {})
        return {"status": job["status"], "operation_id": str(operation_id)}

    @app.get("/api/jobs/{job_id}/artifact")
    def artifact(job_id: str, _: None = Depends(authenticated)) -> FileResponse:
        job = store.get(job_id)
        if not job["artifact_path"] or not Path(job["artifact_path"]).is_file():
            raise HTTPException(404, "artifact not available")
        return FileResponse(job["artifact_path"], filename="Completed.docx", media_type=DOCX_MIME)

    return app
