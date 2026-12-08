from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal


@dataclass(frozen=True)
class Location:
    kind: Literal["paragraph", "table_cell"]
    paragraph_index: int | None = None
    table_index: int | None = None
    row_index: int | None = None
    column_index: int | None = None

    def descriptor(self) -> str:
        if self.kind == "paragraph":
            return f"paragraph:{self.paragraph_index}"
        return f"table:{self.table_index}:row:{self.row_index}:column:{self.column_index}"


@dataclass(frozen=True)
class AnswerSlot:
    slot_id: str
    location: Location
    prompt: str
    placeholder: str | None
    confidence: Literal["high", "medium", "low"] = "high"


@dataclass(frozen=True)
class MarkedLocation:
    location: Location
    text: str
    reason: str


@dataclass(frozen=True)
class MediaEvidence:
    archive_path: str
    sha256: str
    byte_count: int
    ocr_text: str
    ocr_status: Literal["ok", "empty", "low_confidence", "unavailable", "rejected"]
    width: int | None = None
    height: int | None = None


@dataclass
class Analysis:
    document_context: str = ""
    answer_slots: list[AnswerSlot] = field(default_factory=list)
    ignored_image_requests: list[MarkedLocation] = field(default_factory=list)
    requires_user_input: list[MarkedLocation] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)
