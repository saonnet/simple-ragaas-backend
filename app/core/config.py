"""Application settings, loaded from environment variables and ``.env``."""

from urllib.parse import quote

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Valid embedding models and the dimensions each model supports.
# Example: {"model-v1": [256, 512, 1024], "model-v2": [512, 2048]}
VALID_EMBEDDING_MODELS: dict[str, list[int]] = {
    "text-embedding-3-small": [256, 512, 1024, 1536],
}

# Valid document chunking strategies.
VALID_CHUNKING_STRATEGIES: set[str] = {"semantic", "recursive", "fixed"}


class Settings(BaseSettings):
    """Application and PostgreSQL connection settings.

    Values can be provided via environment variables (or a local ``.env``
    file). ``DATABASE_URL`` takes precedence over the individual ``DB_*``
    connection settings when set.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "simple-ragaas"
    version: str = "0.1.0"
    debug: bool = False
    api_prefix: str = "/api/v1"

    # Authentication settings (JWT).
    secret_key: SecretStr
    encoding_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=60, gt=0)

    # AWS S3 settings.
    aws_s3_bucket_name: str = ""
    aws_region: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: SecretStr | None = None
    aws_session_token: SecretStr | None = None
    aws_endpoint_url: str | None = None
    s3_multipart_threshold: int = Field(default=8 * 1024 * 1024, gt=0)
    s3_multipart_chunksize: int = Field(default=8 * 1024 * 1024, gt=0)
    s3_max_concurrency: int = Field(default=4, gt=0)

    # AWS SQS settings (ingestion job queue).
    aws_sqs_queue_url: str = ""
    aws_sqs_endpoint_url: str | None = None
    aws_sqs_visibility_timeout_seconds: int = Field(default=300, gt=0)
    aws_sqs_wait_time_seconds: int = Field(default=20, ge=0, le=20)
    aws_sqs_max_messages: int = Field(default=1, ge=1, le=10)

    # OpenAI embedding settings.
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    openai_timeout_seconds: float = Field(default=30.0, gt=0)
    openai_max_batch_size: int = Field(default=128, gt=0, le=2048)

    # Default embedding configuration used when /index omits values.
    default_embedding_model: str = "text-embedding-3-small"
    default_embedding_dimensions: int = 1536

    # Chunking defaults used when /ingest omits values.
    default_chunking_strategy: str = "fixed"
    default_chunk_overlap: int = Field(default=128, ge=0, le=256)
    default_chunk_size: int = Field(default=512, ge=0, le=4096)

    # Maximum number of documents an index can hold.
    max_documents_per_index: int = Field(default=20, gt=0)

    # Maximum number of processing attempts for a single document.
    max_ingest_attempts: int = Field(default=3, gt=0)

    # Full SQLAlchemy async URL, e.g.
    # postgresql+asyncpg://user:password@host:5432/dbname?ssl=require
    database_url: str | None = None

    # Individual PostgreSQL connection settings used when DATABASE_URL is unset.
    db_host: str = "localhost"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "simple_ragaas"
    db_user: str = "postgres"
    db_password: str = ""
    db_ssl_mode: str | None = None

    # SQLAlchemy engine/pool settings.
    db_echo: bool = False
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout: float = Field(default=30.0, gt=0)
    db_pool_recycle: int = Field(default=1800, ge=0)

    @field_validator("default_chunking_strategy")
    @classmethod
    def _validate_default_chunking_strategy(cls, value: str) -> str:
        """Ensure the configured default strategy is one of the valid names."""
        if value not in VALID_CHUNKING_STRATEGIES:
            valid = ", ".join(sorted(VALID_CHUNKING_STRATEGIES))
            raise ValueError(
                f"default_chunking_strategy must be one of: {valid}."
            )
        return value

    @property
    def sqlalchemy_database_url(self) -> str:
        """Return the async PostgreSQL URL used by SQLAlchemy."""
        if self.database_url:
            return self.database_url

        user = quote(self.db_user, safe="")
        credentials = (
            f"{user}:{quote(self.db_password, safe='')}"
            if self.db_password
            else user
        )
        url = (
            f"postgresql+asyncpg://{credentials}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )
        if self.db_ssl_mode:
            url = f"{url}?ssl={quote(self.db_ssl_mode, safe='')}"
        return url


settings = Settings()
