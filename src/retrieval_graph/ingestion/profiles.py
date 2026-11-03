"""Version the immutable, non-secret processing contract carried by each job."""

from hashlib import sha256
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_scope import parse_scope
from retrieval_graph.settings import Settings


class IngestProfile(BaseModel):
    """Preserve producer splitter settings without embedding credentials or URLs."""

    model_config = ConfigDict(extra="forbid", strict=True)
    protocol: Literal[1] = 1
    algorithm: Literal["splitters-v1"] = "splitters-v1"
    chunk_strategy: Literal["chars", "structure"]
    chunk_size: int = Field(ge=100, le=8000)
    chunk_overlap: int = Field(ge=0)
    embedding_max_input_bytes: int = Field(ge=0)
    embedding_version: str = Field(pattern=r"^[a-f0-9]{24}$")
    vector_target: str = Field(pattern=r"^[a-f0-9]{24}$")
    source_type: str = Field(default="txt", pattern=r"^(pdf|md|txt)$")
    knowledge_model: str | None = None
    knowledge_version: str | None = None

    @model_validator(mode="after")
    def valid(self) -> "IngestProfile":
        """Validate the whole snapshot before any provider call."""
        parse_scope(self.knowledge_model, self.knowledge_version)
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("Invalid overlap")
        return self

    @classmethod
    def capture(
        cls,
        settings: Settings,
        model: str | None = None,
        version: str | None = None,
        source_type: str = "txt",
    ) -> "IngestProfile":
        """Capture only processing parameters and validated scope."""
        scope = parse_scope(model, version)
        return cls(
            chunk_strategy=settings.chunk_strategy,
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
            embedding_max_input_bytes=settings.embedding_max_input_bytes,
            embedding_version=settings.embedding_version,
            vector_target=sha256(
                f"{settings.milvus_uri}|{settings.milvus_collection}".encode()
            ).hexdigest()[:24],
            source_type=source_type,
            **(scope.model_dump() if scope else {}),
        )

    def settings_for(self, worker: Settings) -> Settings:
        """Use worker credentials but require the exact same embedding identity."""
        if (
            sha256(
                f"{worker.milvus_uri}|{worker.milvus_collection}".encode()
            ).hexdigest()[:24]
            != self.vector_target
        ):
            raise AppError(
                "INGEST_PROFILE_MISMATCH", "Worker的向量目标与任务快照不同。", 409
            )
        if worker.embedding_version != self.embedding_version:
            raise AppError(
                "INGEST_PROFILE_MISMATCH", "Worker的Embedding配置与任务快照不同。", 409
            )
        values: dict[str, Any] = worker.model_dump()
        values.update(
            {
                key: getattr(self, key)
                for key in (
                    "chunk_strategy",
                    "chunk_size",
                    "chunk_overlap",
                    "embedding_max_input_bytes",
                )
            }
        )
        return Settings.model_validate(values)
