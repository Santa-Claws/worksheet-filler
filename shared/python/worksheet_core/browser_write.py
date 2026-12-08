from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class GoogleDocsTarget:
    origin: str
    document_id: str


@dataclass(frozen=True)
class WriteSessionCredentials:
    session_id: str
    session_secret: str
    secret_digest: str


def parse_google_docs_target(target_url: str) -> GoogleDocsTarget:
    try:
        parsed = urlsplit(target_url)
    except ValueError as exc:
        raise ValueError("target URL must be a canonical Google Docs edit URL") from exc
    parts = parsed.path.split("/")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "docs.google.com"
        or len(parts) != 5
        or parts[:3] != ["", "document", "d"]
        or not parts[3]
        or parts[4] != "edit"
    ):
        raise ValueError("target URL must be a canonical Google Docs edit URL")
    return GoogleDocsTarget(origin="https://docs.google.com", document_id=parts[3])


def new_write_session_credentials() -> WriteSessionCredentials:
    session_id = secrets.token_urlsafe(18)
    session_secret = secrets.token_urlsafe(32)
    return WriteSessionCredentials(
        session_id=session_id,
        session_secret=session_secret,
        secret_digest=hashlib.sha256(session_secret.encode("utf-8")).hexdigest(),
    )


def matches_write_session_secret(secret: str, expected_digest: str) -> bool:
    actual_digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    return hmac.compare_digest(actual_digest, expected_digest)
