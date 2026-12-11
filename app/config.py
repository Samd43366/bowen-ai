from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # --- Branding (the only place the product name lives) ---
    APP_NAME: str = "Bowen AI"
    ORG_NAME: str = ""  # optional: the organisation the assistant speaks for
    DISCLAIMER: str = "Independent project. Not affiliated with or endorsed by Bowen University."
    DEMO_NOTE: str = ""  # shown in the UI, e.g. "Sample documents are from a fictional company."
    EXAMPLE_QUESTIONS: str = ""  # separated by |
    HANDOVER_TEXT: str = "Please contact the organisation's support team."

    # --- Infrastructure ---
    DATABASE_URL: str = ""
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    GROQ_FALLBACK_MODEL: str = "llama-3.1-8b-instant"

    EMBEDDING_PROVIDER: Literal["gemini", "fake"] = "gemini"
    GEMINI_API_KEY: str = ""
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIM: int = 768  # pgvector HNSW supports at most 2000 dimensions

    # --- Retrieval ---
    CHUNK_SIZE: int = 900
    CHUNK_OVERLAP: int = 150
    TOP_K: int = 6
    # Dense cosine floor. 0 disables it. Tune against the eval set before turning it on.
    MIN_DENSE_SIMILARITY: float = 0.0

    # --- Abuse controls for visitor uploads ---
    MAX_UPLOAD_BYTES: int = 5_000_000
    MAX_DOCS_PER_SESSION: int = 5
    MAX_CHUNKS_PER_DOC: int = 300
    MAX_CHUNKS_PER_SESSION: int = 800
    MAX_TOTAL_UPLOAD_CHUNKS: int = 20_000  # all visitors combined
    MAX_PDF_PAGES: int = 80
    SESSION_TTL_HOURS: int = 24
    MAX_QUESTION_CHARS: int = 1000
    ASK_RATE_LIMIT: str = "12/minute"
    UPLOAD_RATE_LIMIT: str = "6/hour"
    SESSION_RATE_LIMIT: str = "20/hour"

    ALLOWED_ORIGINS: str = ""  # comma separated; empty = same origin only

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)

    @field_validator("EMBEDDING_DIM")
    @classmethod
    def _dim(cls, v: int) -> int:
        if not 8 <= v <= 2000:
            raise ValueError("EMBEDDING_DIM must be between 8 and 2000")
        return v

    @property
    def example_questions(self) -> list[str]:
        return [q.strip() for q in self.EXAMPLE_QUESTIONS.split("|") if q.strip()][:4]

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]


settings = Settings()
