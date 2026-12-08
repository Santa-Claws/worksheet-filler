from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .models import MediaEvidence

MAX_MEDIA_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000


def inspect_docx_media(path: str | Path, *, ocr_enabled: bool = False) -> list[MediaEvidence]:
    """Read embedded media without writing the source archive or emitting its content."""
    evidence: list[MediaEvidence] = []
    with zipfile.ZipFile(path) as archive:
        names = sorted(name for name in archive.namelist() if name.startswith("word/media/") and not name.endswith("/"))
        for name in names:
            payload = archive.read(name)
            digest = hashlib.sha256(payload).hexdigest()
            if len(payload) > MAX_MEDIA_BYTES:
                evidence.append(MediaEvidence(name, digest, len(payload), "", "rejected"))
                continue
            width = height = None
            try:
                with Image.open(io.BytesIO(payload)) as image:
                    width, height = image.size
                    if width * height > MAX_PIXELS:
                        evidence.append(MediaEvidence(name, digest, len(payload), "", "rejected", width, height))
                        continue
                    image.load()
                    ocr_text, status = _ocr(image, ocr_enabled)
            except UnidentifiedImageError:
                ocr_text, status = "", "unavailable"
            evidence.append(MediaEvidence(name, digest, len(payload), ocr_text, status, width, height))
    return evidence


def _ocr(image: Image.Image, enabled: bool) -> tuple[str, str]:
    if not enabled:
        return "", "unavailable"
    try:
        import pytesseract
        text = pytesseract.image_to_string(image).strip()
    except Exception:
        return "", "unavailable"
    if not text:
        return "", "empty"
    return text, "ok"
