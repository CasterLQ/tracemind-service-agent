"""Validated application settings, independent of legacy graph configuration."""

import re
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

from retrieval_graph.errors import AppError


class Settings(BaseSettings):
    """Read only this project's environment; never print credentials."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    mysql_dsn: SecretStr = SecretStr("")
    db_host: str = "192.168.88.128"
    db_port: int = Field(default=3306, ge=1, le=65535)
    db_name: str = "tracemind_rag"
    db_user: SecretStr = SecretStr("")
    db_password: SecretStr = SecretStr("")
    milvus_uri: str = "http://192.168.88.128:19530"
    milvus_token: SecretStr = SecretStr("")
    milvus_collection: str = "tracemind_chunks_v1"
    chat_base_url: str = ""
    chat_model: str = ""
    chat_api_key: SecretStr = SecretStr("")
    chat_thinking: Literal["disabled", "enabled"] | None = None
    chat_json_mode: bool = False
    embedding_base_url: str = ""
    embedding_model: str = ""
    embedding_api_key: SecretStr = SecretStr("")
    embedding_dimension: int = Field(default=0, ge=0, le=32768)
    embedding_send_dimensions: bool = False
    embedding_max_input_bytes: int = Field(default=0, ge=0)
    app_environment: Literal["development","production"] = "development"
    auth_mode: Literal["dev","session"] = "dev"
    legacy_web_enabled: bool = False
    legacy_sync_enabled: bool = False
    auth_session_hours: int = Field(default=12,ge=1,le=24)
    dev_auth_tokens: dict[str, str] = Field(default_factory=dict, repr=False)
    call_timeout_seconds: float = Field(default=30, gt=0, le=120)
    request_timeout_seconds: float = Field(default=180, gt=0, le=3600)
    max_retries: int = Field(default=1, ge=0, le=3)
    max_file_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    max_document_chars: int = Field(default=500_000, gt=0)
    max_pdf_pages: int = Field(default=200, gt=0)
    chunk_size: int = Field(default=1000, ge=100, le=8000)
    chunk_overlap: int = Field(default=150, ge=0)
    chunk_strategy: Literal["chars", "structure"] = "chars"
    embedding_batch_size: int = Field(default=32, ge=1, le=128)
    retrieval_top_k: int = Field(default=5, ge=1, le=50)
    min_similarity: float = Field(default=0.0, ge=-1, le=1)
    max_message_chars: int = Field(default=8000, gt=0)
    max_history_chars: int = Field(default=24000, gt=0)
    max_threads_per_process: int = Field(default=200, ge=1)
    max_context_tokens: int = Field(default=8192, ge=512, le=131072)
    context_output_tokens: int = Field(default=1536, ge=128, le=8192)
    search_candidate_k: int = Field(default=20, ge=5, le=100)
    bm25_max_chunks: int = Field(default=5000, ge=1, le=50000)
    bm25_max_bytes: int = Field(default=8 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024)
    rerank_enabled: bool = True
    rerank_provider: Literal["chat", "cross_encoder", "none"] = "chat"
    rerank_api_format: Literal["auto", "dashscope", "standard"] = "auto"
    rerank_base_url: str = ""
    rerank_model: str = ""
    rerank_api_key: SecretStr = SecretStr("")
    rerank_instruct: str = ""
    rerank_timeout_seconds: float = Field(default=10, gt=0, le=60)
    rerank_min_score: float | None = Field(default=None, ge=-100.0, le=100.0)
    rerank_max_doc_chars: int = Field(default=2000, ge=100, le=16000)
    graph_max_fanout_per_node: int = Field(default=8, ge=1, le=64)
    graph_topology_cache_enabled: bool = True
    graph_rerank_enabled: bool = True
    agent_max_steps: int = Field(default=6, ge=1, le=12)
    agent_policy: Literal["legacy", "adaptive"] = "legacy"
    support_agent_enabled: bool = False
    observability_enabled: bool = False
    observability_endpoint: str = "http://127.0.0.1:4318/v1/traces"
    observability_sample_ratio: float = Field(default=1.0, ge=0, le=1)
    agent_max_repeated_calls: int = Field(default=2, ge=1, le=2)
    agent_max_chat_calls: int = Field(default=12, ge=3, le=24)
    tool_timeout_seconds: float = Field(default=10, gt=0, le=60)
    memory_enabled: bool = False
    rate_limit_enabled: bool = False
    redis_url: SecretStr = SecretStr("")
    redis_host: str = Field(default="192.168.88.128", pattern=r"^[a-zA-Z0-9_.:-]+$")
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0, le=15)
    redis_username: SecretStr = SecretStr("")
    redis_password: SecretStr = SecretStr("")
    redis_namespace: str = Field(
        default="tracemind:rate:v1", pattern=r"^tracemind:[a-zA-Z0-9:_-]{1,80}$"
    )
    redis_timeout_seconds: float = Field(default=1, gt=0, le=5)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_chat: int = Field(default=20, ge=1, le=10000)
    rate_limit_upload: int = Field(default=5, ge=1, le=1000)
    mcp_read_enabled: bool = False
    mcp_server_url: str = "http://127.0.0.1:8010/mcp"
    mcp_auth_tokens: dict[str, str] = Field(default_factory=dict, repr=False)
    mcp_timeout_seconds: float = Field(default=3, gt=0, le=30)
    mcp_max_response_bytes: int = Field(default=131072, ge=16384, le=1048576)
    turn_lease_seconds: float = Field(default=15, ge=0.1, le=120)
    async_ingest_enabled: bool = False
    processing_submissions_enabled: bool = True
    processing_lease_seconds: int = Field(default=900, ge=60, le=7200)
    processing_artifact_max_bytes: int = Field(default=64 * 1024 * 1024, ge=1024)
    processing_queue: str = Field(default="tracemind_processing_v2", pattern=r"^tracemind_[a-zA-Z0-9_]{1,70}$")
    metrics_enabled: bool = False
    metrics_redis_prefix: str = Field(default="tracemind:metrics:v1:", pattern=r"^tracemind:[a-zA-Z0-9:_-]{1,80}:$")
    ingest_queue: str = Field(default="tracemind_ingest_v1", pattern=r"^tracemind_[a-zA-Z0-9_]{1,70}$")
    ingest_redis_prefix: str = Field(default="tracemind:ingest:v1:", pattern=r"^tracemind:[a-zA-Z0-9:_-]{1,80}:$")

    @field_validator("milvus_collection")
    @classmethod
    def collection_name(cls, value: str) -> str:
        """Restrict operations to this project's resource namespace."""
        if not re.fullmatch(r"tracemind_[a-zA-Z0-9_]{1,100}", value):
            raise ValueError(
                "Collection must start with tracemind_ and use safe characters"
            )
        return value

    @field_validator("dev_auth_tokens", "mcp_auth_tokens")
    @classmethod
    def token_map(cls, values: dict[str, str]) -> dict[str, str]:
        """Validate server-owned user identifiers and nontrivial dev tokens."""
        for token, user in values.items():
            if len(token) < 24 or not re.fullmatch(r"[a-z0-9_-]{1,128}", user):
                raise ValueError("Use random tokens >=24 characters and safe user IDs")
        return values

    @field_validator("mcp_server_url")
    @classmethod
    def mcp_url(cls, value: str) -> str:
        """Allow only configured TLS endpoints or loopback HTTP, without credentials."""
        parsed = urlsplit(value)
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("Use a valid MCP endpoint port")
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or (
                parsed.scheme == "http"
                and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            )
        ):
            raise ValueError("Use HTTPS or loopback HTTP without credentials or query")
        return value

    @field_validator("observability_endpoint")
    @classmethod
    def observability_url(cls, value: str) -> str:
        """Reject credentials, query strings and non-HTTP exporter endpoints."""
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Use an HTTP OTLP endpoint without credentials or query")
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("Use a valid OTLP port")
        return value

    @model_validator(mode="after")
    def limits(self) -> "Settings":
        """Reject inconsistent chunking settings and unsupported features."""
        if (
            self.redis_url.get_secret_value()
            and not self.redis_url.get_secret_value().startswith(
                ("redis://", "rediss://")
            )
        ):
            raise ValueError("REDIS_URL must use redis:// or rediss://")
        if self.app_environment == "production" and (self.auth_mode != "session" or self.dev_auth_tokens or not self.rate_limit_enabled):
            raise ValueError("Production requires session auth, empty DEV_AUTH_TOKENS and Redis rate limiting")
        if self.app_environment == "production" and self.legacy_sync_enabled:
            raise ValueError("Production requires v2 asynchronous processing interfaces")
        if set(self.dev_auth_tokens).intersection(self.mcp_auth_tokens):
            raise ValueError("MCP and API tokens must be provisioned separately")
        if self.mcp_read_enabled and not self.mcp_auth_tokens:
            raise ValueError("MCP_AUTH_TOKENS is required when MCP reads are enabled")
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        if self.max_history_chars < self.max_message_chars:
            raise ValueError(
                "max_history_chars must retain at least the current request"
            )
        if (
            self.embedding_max_input_bytes
            and self.embedding_max_input_bytes <= self.chunk_overlap * 4
        ):
            raise ValueError(
                "embedding_max_input_bytes must exceed the worst-case UTF-8 overlap size"
            )
        if self.embedding_model == "embedding-3":
            if self.embedding_dimension not in {0, 256, 512, 1024, 2048}:
                raise ValueError("embedding-3 supports 256/512/1024/2048 dimensions")
            if self.embedding_batch_size > 64:
                raise ValueError("embedding-3 batch size must not exceed 64")
        return self

    def require_redis(self) -> str:
        """Compose credentials safely while giving an explicit URL priority."""
        if self.redis_url.get_secret_value():
            return self.redis_url.get_secret_value()
        return URL.create(
            "redis",
            username=self.redis_username.get_secret_value()
            or ("" if self.redis_password.get_secret_value() else None),
            password=self.redis_password.get_secret_value() or None,
            host=self.redis_host,
            port=self.redis_port,
            database=str(self.redis_db),
        ).render_as_string(hide_password=False)

    def require_storage(self) -> str:
        """Validate the database connection before constructing an engine."""
        dsn = self.mysql_dsn.get_secret_value()
        if not dsn and self.db_user.get_secret_value():
            dsn = URL.create(
                "mysql+asyncmy",
                username=self.db_user.get_secret_value(),
                password=self.db_password.get_secret_value(),
                host=self.db_host,
                port=self.db_port,
                database=self.db_name,
                query={"charset": "utf8mb4"},
            ).render_as_string(hide_password=False)
        if not dsn or "replace-me" in dsn:
            raise AppError(
                "CONFIG_REQUIRED",
                "请在本地 .env 配置 MYSQL_DSN 或 DB_USER/DB_PASSWORD。",
            )
        if not dsn.startswith(("mysql+asyncmy://", "sqlite+aiosqlite://")):
            raise AppError("CONFIG_INVALID", "MYSQL_DSN 驱动必须为 mysql+asyncmy。")
        try:
            url = make_url(dsn)
        except Exception:
            raise AppError("CONFIG_INVALID", "数据库连接格式无效。") from None
        if url.drivername == "mysql+asyncmy" and not re.fullmatch(
            r"tracemind_[a-z0-9_]+", url.database or ""
        ):
            raise AppError(
                "CONFIG_INVALID", "请使用以 tracemind_ 开头的项目专属数据库。"
            )
        return dsn

    def require_provider(self, kind: str) -> tuple[str, str, str]:
        """Return explicitly configured provider values; no fallback endpoints."""
        base = getattr(self, f"{kind}_base_url")
        model = getattr(self, f"{kind}_model")
        key = getattr(self, f"{kind}_api_key").get_secret_value()
        if (
            not base.startswith(("https://", "http://"))
            or not model
            or not key
            or key == "replace-me"
        ):
            raise AppError(
                "CONFIG_REQUIRED", f"请在本地 .env 完整配置 {kind.upper()} 服务。"
            )
        if kind == "embedding" and not self.embedding_dimension:
            raise AppError("CONFIG_REQUIRED", "请配置实际 EMBEDDING_DIMENSION。")
        return base.rstrip("/"), model, key

    @property
    def ingest_delivery_queue(self) -> str:
        """Keep profile-aware tasks away from legacy workers on the old queue."""
        return self.ingest_queue + "_profile_v1"

    @property
    def chunking_version(self) -> str:
        """Bind the splitter algorithm, character limits and embedding byte cap."""
        identity = f"{self.chunk_strategy}-v1|{self.chunk_size}|{self.chunk_overlap}|{self.embedding_max_input_bytes}"
        return sha256(identity.encode()).hexdigest()[:24]

    def chunking_version_for(self, kind: str) -> str:
        """Include format because Markdown structure differs from identical TXT bytes."""
        return sha256(f"{self.chunking_version}:{kind}".encode()).hexdigest()[:24] if self.chunk_strategy == "structure" else self.chunking_version

    @property
    def embedding_version(self) -> str:
        """Identify the endpoint/model/dimension without incorporating secrets."""
        identity = f"{self.embedding_base_url}|{self.embedding_model}|{self.embedding_dimension}"
        return sha256(identity.encode()).hexdigest()[:24]
