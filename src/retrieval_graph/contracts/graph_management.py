"""Bound operator-selected graph construction without client-owned provider authority."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GraphBuildInput(BaseModel):
    """Choose an accepted extraction profile and confirm the uploaded scope."""

    model_config = ConfigDict(extra="forbid", strict=True)
    scope_confirmed: Literal[True]
    profile: Literal["generic-v14", "mmu-v12"] = "generic-v14"
    maximum_units: int = Field(default=128, ge=1, le=256)
    maximum_http: int = Field(default=384, ge=1, le=768)
