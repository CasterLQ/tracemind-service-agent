"""Validate source-anchored questions and human review metadata."""

import hashlib
import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal["single_hop", "multi_hop", "ambiguous", "no_answer"]
HASH = r"^[a-f0-9]{64}$"


class SourceRef(BaseModel):
    """Identify an exact immutable local chunk without reusing a runtime chunk ID."""

    model_config = ConfigDict(extra="forbid")
    path: str = Field(pattern=r"^corpus/[a-z0-9_-]+\.(?:md|txt|pdf)$")
    file_sha256: str = Field(pattern=HASH)
    page_number: int | None = Field(default=None, ge=1)
    chunk_index: int = Field(ge=0)
    text_sha256: str = Field(pattern=HASH)

    def identity(self) -> str:
        """Return the full source identity used in runtime import mappings."""
        return json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))


class HistoryMessage(BaseModel):
    """Forbid caller-supplied system rules in evaluation history."""

    model_config = ConfigDict(extra="forbid")
    role: Literal["human", "ai"]
    content: str = Field(min_length=1, max_length=8000)


class Case(BaseModel):
    """Keep candidate annotations separate from declared human approval."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[SMAN]\d{2}$")
    category: Category
    question: str = Field(min_length=1, max_length=2000)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=20)
    expected_answer: str = Field(min_length=1, max_length=4000)
    expected_behavior: Literal["answer", "clarify", "refuse"]
    relevant_sources: list[SourceRef] = Field(max_length=10)
    review_status: Literal["draft", "human_approved"] = "draft"
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    reviewed_content_sha256: str | None = Field(default=None, pattern=HASH)

    def content_hash(self) -> str:
        """Bind approval to the exact question, expectations, history and source labels."""
        value = self.model_dump(
            mode="json",
            exclude={
                "review_status",
                "reviewed_by",
                "reviewed_at",
                "reviewed_content_sha256",
            },
        )
        return digest_json(value)


def digest_json(value: Any) -> str:
    """Hash a deterministic UTF-8 representation, including actual newlines."""
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
