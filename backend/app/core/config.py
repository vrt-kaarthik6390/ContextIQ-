"""Application configuration loaded from environment variables via pydantic-settings."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the ContextIQ backend."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    APP_NAME: str = "ContextIQ"
    APP_VERSION: str = "0.0.1"
    APP_ENV: Literal["development", "staging", "production", "test"] = "development"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    DATABASE_URL: str = "postgresql+asyncpg://contextiq:contextiq@localhost:5433/contextiq"
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    DB_HEALTH_TIMEOUT_SECONDS: float = 2.0

    SECRETS_ENCRYPTION_KEY: str = ""
    DEFAULT_QUERY_MAX_ROWS: int = 1000
    DEFAULT_QUERY_TIMEOUT_SECONDS: float = 15.0

    # Phase 8 Intelligent SQL Engine
    SQL_MAX_ROWS: int = 1000
    SQL_QUERY_TIMEOUT_SECONDS: float = 15.0
    SQL_MAX_REPAIR_ATTEMPTS: int = 2
    SQL_ALLOW_LOW_CARDINALITY_VALUES: bool = False
    SQL_LOW_CARDINALITY_MAX_VALUES: int = 15
    SQL_EXPLAIN_PREFLIGHT: bool = True

    # Phase 9 Explainability & Confidence Weights
    CONFIDENCE_WEIGHT_AUTHORITY: float = 0.30
    CONFIDENCE_WEIGHT_FRESHNESS: float = 0.20
    CONFIDENCE_WEIGHT_AGREEMENT: float = 0.20
    CONFIDENCE_WEIGHT_COVERAGE: float = 0.15
    CONFIDENCE_WEIGHT_VALIDATION: float = 0.15
    CONFIDENCE_VERIFIED_THRESHOLD: float = 0.75
    CONFIDENCE_PARTIAL_THRESHOLD: float = 0.40

    # Phase 9 Authentication, Authorization, PII & Hardening
    AUTH_JWT_SECRET: str = ""
    AUTH_JWT_ALGORITHM: str = "HS256"
    AUTH_JWT_ACCESS_EXPIRE_MINUTES: int = 30
    AUTH_OIDC_ENABLED: bool = False
    AUTH_OIDC_ISSUER: str = ""
    AUTH_OIDC_AUDIENCE: str = "contextiq-api"
    AUTH_OIDC_JWKS_URL: str = ""
    AUTH_OIDC_ROLE_CLAIM: str = "realm_access.roles"
    DEV_ADMIN_PASSWORD: str = ""
    DEV_ANALYST_PASSWORD: str = ""
    DEV_VIEWER_PASSWORD: str = ""
    PII_ALLOW_ADMIN_UNMASKED: bool = False
    RATE_LIMIT_CHAT_RPM: int = 30
    RATE_LIMIT_SQL_RPM: int = 20
    MAX_REQUEST_BODY_BYTES: int = 2097152

    # LLM & Embeddings (Phase 6)
    LLM_PROVIDER: Literal["gemini", "openai_compatible", "fake"] = "gemini"
    E2E_FAKE_LLM: bool = False
    LLM_MODEL: str = "gemini-3.8-flash"
    LLM_BASE_URL: str = ""
    GEMINI_API_KEY: str = ""
    LLM_API_KEY: str = ""
    EMBEDDING_PROVIDER: Literal["local", "gemini", "fake"] = "local"
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    EMBEDDING_BATCH_SIZE: int = 32
    LLM_MAX_CALLS_PER_QUESTION: int = 4
    LLM_REQUESTS_PER_MINUTE: int = 10
    LLM_CACHE_ENABLED: bool = True
    LLM_CACHE_DIR: str = "/tmp/contextiq_llm_cache"

    # ChromaDB & Hybrid RAG (Phase 6)
    CHROMA_HOST: str = "chromadb"
    CHROMA_PORT: int = 8000
    CHROMA_COLLECTION: str = "contextiq_documents"
    RAG_GRAPH_WEIGHT: float = 0.55
    RAG_VECTOR_WEIGHT: float = 0.45
    RAG_RRF_K: int = 60

    CORS_ORIGINS: Annotated[list[str], NoDecode] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    API_V1_PREFIX: str = "/api/v1"

    @field_validator("LLM_MODEL", mode="before")
    @classmethod
    def default_llm_model_if_blank(cls, value: str | None) -> str:
        """Fall back to recommended Gemini free-tier model when .env leaves LLM_MODEL blank."""
        if value is None or not str(value).strip():
            return "gemini-3.8-flash"
        return str(value).strip()

    @field_validator("LLM_REQUESTS_PER_MINUTE", mode="before")
    @classmethod
    def default_rpm_if_blank(cls, value: str | int | None) -> int:
        """Accept blank env values gracefully as 10 RPM."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return 10
        return int(value)

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        """Parse CORS origins from either a JSON array or comma-separated string."""
        if isinstance(value, list):
            return [origin.strip() for origin in value if origin.strip()]
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            import json

            parsed = json.loads(stripped)
            if not isinstance(parsed, list):
                raise ValueError("CORS_ORIGINS JSON value must be a list")
            return [str(origin).strip() for origin in parsed if str(origin).strip()]
        return [origin.strip() for origin in stripped.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        """Return True when running in production mode."""
        return self.APP_ENV == "production"


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
