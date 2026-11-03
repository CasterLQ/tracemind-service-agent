"""Bind exact knowledge applicability to a request, independently of model output."""

from contextvars import ContextVar
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.sql.elements import ColumnElement

from retrieval_graph.errors import AppError


class KnowledgeScope(BaseModel):
    """Require a complete exact model/version pair; never interpret latest."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    knowledge_model: str = Field(
        min_length=1, max_length=128, pattern=r"^[\w][\w .:/+\-]*$"
    )
    knowledge_version: str = Field(
        min_length=1, max_length=64, pattern=r"^[\w][\w .:/+\-]*$"
    )


current_scope: ContextVar[KnowledgeScope | None] = ContextVar(
    "tracemind_knowledge_scope", default=None
)


def parse_scope(model: str | None, version: str | None) -> KnowledgeScope | None:
    """Reject partial applicability instead of silently widening the search."""
    if model is None and version is None:
        return None
    try:
        return KnowledgeScope(knowledge_model=model, knowledge_version=version)  # type: ignore[arg-type]
    except ValidationError:
        raise AppError(
            "KNOWLEDGE_SCOPE_INVALID", "资料型号和版本必须成对填写且格式有效。", 422
        ) from None


def scope_conditions(model: Any, *, include_scoped_when_unbound: bool = False) -> list[ColumnElement[bool]]:
    """Filter SQL before candidate limits and again at evidence reads."""
    scope = current_scope.get()
    return (
        [
            model.knowledge_model == scope.knowledge_model,
            model.knowledge_version == scope.knowledge_version,
        ]
        if scope
        else [] if include_scoped_when_unbound else [model.knowledge_model.is_(None), model.knowledge_version.is_(None)]
    )
