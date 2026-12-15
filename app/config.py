from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # --- Branding (the only place the product name lives) ---
    APP_NAME: str = "Bowen AI"
    ORG_NAME: str = ""  # the organisation the assistant speaks for, e.g. a university name
    DISCLAIMER: str = "Independent student project. Not affiliated with or endorsed by Bowen University."
    EXAMPLE_QUESTIONS: str = "How do I register late for a course?|What happens if I miss an exam?|Where do I pay a fee and get a receipt?"  # separated by |
    # How students see sources: hidden | collapsed (a "Show sources" link under each answer) | visible. Administrators always see them.
    CITATIONS: Literal["hidden", "collapsed", "visible"] = "collapsed"
    HANDOVER_TEXT: str = "Please contact the Registry or the relevant office directly."

    # --- Environment ---
    APP_ENV: Literal["development", "production"] = "development"
    SECRET_KEY: str = ""  # required in production; signs one-time codes
    COOKIE_SECURE: bool | None = None  # default: true in production, false in development
    ALLOWED_ORIGINS: str = ""  # comma separated; empty = same origin only

    # --- Infrastructure ---
    DATABASE_URL: str = ""
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    GROQ_FALLBACK_MODEL: str = "llama-3.1-8b-instant"

    EMBEDDING_PROVIDER: Literal["gemini", "fake"] = "gemini"
    GEMINI_API_KEY: str = ""
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIM: int = 768  # pgvector HNSW supports at most 2000 dimensions

    # --- Email (one-time codes) ---
    MAIL_PROVIDER: Literal["console", "resend", "smtp"] = "console"  # console only logs; development use
    MAIL_FROM: str = "Bowen AI <no-reply@example.com>"
    RESEND_API_KEY: str = ""
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""

    # --- Accounts ---
    ADMIN_EMAILS: str = ""  # comma separated; these addresses become admins once their email is verified
    SESSION_DAYS: int = 7
    OTP_MINUTES: int = 10
    OTP_MAX_ATTEMPTS: int = 5
    OTP_RESEND_SECONDS: int = 60
    MAX_FAILED_LOGINS: int = 8
    LOCKOUT_MINUTES: int = 15
    MIN_PASSWORD_LENGTH: int = 10

    # --- Retrieval ---
    CHUNK_SIZE: int = 900
    CHUNK_OVERLAP: int = 150
    TOP_K: int = 6
    MIN_DENSE_SIMILARITY: float = 0.0  # 0 disables the floor; tune against the eval set first

    # --- Documents (uploaded by administrators) ---
    MAX_UPLOAD_BYTES: int = 15_000_000
    MAX_CHUNKS_PER_DOC: int = 2000
    MAX_PDF_PAGES: int = 400

    # --- Chat limits ---
    MAX_QUESTION_CHARS: int = 1000
    GUEST_ASK_RATE_LIMIT: str = "6/minute"
    ASK_RATE_LIMIT: str = "20/minute"

    # --- Announcements ---
    POST_RATE_LIMIT: str = "10/hour"  # per sender
    URGENT_RATE_LIMIT: str = "3/hour"  # urgent posts per sender
    CONFIRM_REACH_OVER: int = 50  # a post reaching more people than this must be confirmed with the exact number
    RESULTS_PORTAL_HOSTS: str = ""  # comma separated hosts a "results" notice may link to; empty = any https address
    AUTH_RATE_LIMIT: str = "10/minute"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)

    @field_validator("EMBEDDING_DIM")
    @classmethod
    def _dim(cls, v: int) -> int:
        if not 8 <= v <= 2000:
            raise ValueError("EMBEDDING_DIM must be between 8 and 2000")
        return v

    @property
    def cookie_secure(self) -> bool:
        return self.COOKIE_SECURE if self.COOKIE_SECURE is not None else self.APP_ENV == "production"

    @property
    def example_questions(self) -> list[str]:
        return [q.strip() for q in self.EXAMPLE_QUESTIONS.split("|") if q.strip()][:4]

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]

    @property
    def admin_emails(self) -> set[str]:
        return {e.strip().lower() for e in self.ADMIN_EMAILS.split(",") if e.strip()}

    def check_production(self) -> None:
        if self.APP_ENV != "production":
            return
        problems = []
        if len(self.SECRET_KEY) < 32:
            problems.append("SECRET_KEY must be at least 32 characters")
        if self.MAIL_PROVIDER == "console":
            problems.append("MAIL_PROVIDER=console only logs codes; use resend or smtp")
        if problems:
            raise RuntimeError("Unsafe production configuration: " + "; ".join(problems))


settings = Settings()
