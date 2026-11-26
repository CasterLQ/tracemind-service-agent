"""Validate model decisions independently of trusted identity and permissions."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    """Reject caller-supplied extra fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RunRequest(StrictModel):
    """Accept a bounded user request."""

    knowledge_base_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    message: str = Field(min_length=1, max_length=2000)
    asset_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ReplyRequest(StrictModel):
    """Supply the missing equipment identifier without changing the request."""

    asset_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    message: str = Field(default="", max_length=1000)


class Decision(StrictModel):
    """Allow one read operation, a draft proposal or a grounded final response."""

    tool: Literal[
        "get_device",
        "get_device_history",
        "get_ticket_status",
        "search_knowledge",
        "read_chunk",
        "prepare_service_ticket",
        "finish",
        "clarify",
    ]
    arguments: dict[str, Any] = Field(default_factory=dict)
    answer: str = Field(default="", max_length=4000)


class DeviceArguments(StrictModel):
    """Identify equipment without accepting an owner."""

    asset_code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class TicketArguments(StrictModel):
    """Identify an opaque ticket."""

    ticket_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class DraftArguments(StrictModel):
    """Describe a proposal without accepting execute or approved flags."""

    summary: str = Field(min_length=1, max_length=1000)
