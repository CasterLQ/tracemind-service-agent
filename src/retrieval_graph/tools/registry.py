"""Validate an allowlist; never accept caller-specified identity or commands."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langchain_core.documents import Document
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import knowledge_owner
from retrieval_graph.observability import annotate, traced
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.search.models import SearchMode, SearchResult

if TYPE_CHECKING:
    from retrieval_graph.online.query import QueryService


class SearchArguments(BaseModel):
    """Accept a query, never an identity or search expression."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=8000)


class ReadArguments(BaseModel):
    """Accept only one stable chunk identifier."""

    model_config = ConfigDict(extra="forbid")
    chunk_id: str = Field(pattern=r"^[a-f0-9]{32}$")


@dataclass
class ToolResult:
    """Retain authoritative documents separately from public execution metadata."""

    documents: list[Document]
    search: SearchResult | None = None


class ToolRegistry:
    """Expose exactly two read-only operations."""

    def __init__(self, runtime: "QueryService", mode: SearchMode) -> None:
        """Bind identity-independent dependencies and server-selected mode."""
        self.runtime, self.mode = runtime, mode

    @staticmethod
    def normalize(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Validate and canonicalize before computing repetition keys."""
        try:
            if name == "search_knowledge":
                return SearchArguments.model_validate(arguments).model_dump()
            if name == "read_chunk":
                return ReadArguments.model_validate(arguments).model_dump()
            raise AppError("TOOL_NOT_ALLOWED", "工具不在允许列表中。", 422)
        except ValidationError:
            raise AppError("TOOL_ARGUMENTS", "工具参数无效。", 422) from None

    @traced("tool.execute")
    async def execute(
        self, name: str, arguments: dict[str, Any], *, user: str
    ) -> ToolResult:
        """Inject trusted identity after validating the tool's parameter schema."""
        annotate(tool=name if name in {"search_knowledge", "read_chunk"} else "rejected")
        try:
            if name == "search_knowledge":
                query = SearchArguments.model_validate(arguments).query
                result = await SearchService(self.runtime).search(
                    user, query, self.mode
                )
                return ToolResult(result.documents, result)
            if name == "read_chunk":
                cid = ReadArguments.model_validate(arguments).chunk_id
                if self.runtime.settings.mcp_read_enabled and knowledge_owner(user) == user:
                    return ToolResult(
                        [await self.runtime.mcp_reader.read_chunk(user, cid)]
                    )
                docs = await self.runtime.metadata.evidence(user, [cid])
                if not docs:
                    raise AppError("TOOL_NOT_FOUND", "来源不存在或不可访问。", 404)
                return ToolResult(docs)
            raise AppError("TOOL_NOT_ALLOWED", "工具不在允许列表中。", 422)
        except ValidationError:
            raise AppError("TOOL_ARGUMENTS", "工具参数无效。", 422) from None
