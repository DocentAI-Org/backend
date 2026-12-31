from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple, get_args

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

if TYPE_CHECKING:
    from app.llm.credentials import CredentialAccess

Provider = Literal["ollama", "openai", "anthropic", "openrouter"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
# What the model is asked to do (specs/014); each can have its own provider and model.
Task = Literal["tutor", "feedback", "review", "questions"]


class Route(NamedTuple):
    provider: Provider
    model: str
    effort: Effort | None
    # A course's own (specs/019); None keeps the call's temperature and the server's
    # max tokens.
    temperature: float | None = None
    max_tokens: int | None = None
    # A study's or teacher's key; None is the server's key for the provider.
    credential: "CredentialAccess | None" = None


# Local defaults that a deployed environment must replace.
_DEFAULT_SECRETS = {
    "log_pseudonym_secret": "change-me",
    "study_export_secret": "change-me-too",
}


# Written by the deployment with the commit it uploads (spec 027, research R5).
BUILD_COMMIT_FILE = Path(__file__).resolve().parents[2] / "BUILD_COMMIT"


class Settings(BaseSettings):
    # Anything but "development" refuses to start with the local default secrets.
    environment: Literal["development", "staging", "production"] = "development"
    # The commit of the running code; BUILD_COMMIT_FILE when unset (spec 027).
    git_commit: str | None = None
    app_name: str = "DocentAI API"
    app_version: str = "0.1.0"
    allowed_origins: str = "http://localhost:3000"

    # Database and Supabase (research R7, R8, R9)
    database_url: str = (
        "postgresql+psycopg://postgres:postgres@127.0.0.1:54322/postgres"
    )
    # Supabase's session pooler lends 15 connections on its smallest plans: two
    # deployments that overlap use 14 and leave one for a migration.
    db_pool_size: int = Field(5, ge=1)
    db_max_overflow: int = Field(2, ge=0)
    db_pool_timeout_seconds: float = 10.0
    supabase_url: str = "http://127.0.0.1:54321"
    supabase_service_role_key: str | None = None
    supabase_jwt_secret: str | None = None
    jwt_audience: str = "authenticated"
    storage_bucket: str = "course-material"
    signed_url_ttl_seconds: int = 300
    pseudonym_email_domain: str = "students.docentai.invalid"

    # LLM layer (research R1-R3, R12; providers per task, specs/014). A task's own
    # provider, model and effort override the defaults.
    llm_provider: Provider = "ollama"
    llm_chat_model: str = Field(
        "qwen2.5:7b", validation_alias=AliasChoices("LLM_MODEL", "LLM_CHAT_MODEL")
    )
    llm_effort: Effort | None = None
    llm_tutor_provider: Provider | None = None
    llm_tutor_model: str | None = None
    llm_tutor_effort: Effort | None = None
    llm_feedback_provider: Provider | None = None
    llm_feedback_model: str | None = None
    llm_feedback_effort: Effort | None = None
    llm_review_provider: Provider | None = None
    llm_review_model: str | None = None
    llm_review_effort: Effort | None = None
    llm_questions_provider: Provider | None = None
    llm_questions_model: str | None = None
    llm_questions_effort: Effort | None = None
    ollama_base_url: str = Field(
        "http://localhost:11434/v1",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "LLM_BASE_URL"),
    )
    ollama_api_key: str = Field(
        "ollama", validation_alias=AliasChoices("OLLAMA_API_KEY", "LLM_API_KEY")
    )
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    # Required when any task or the embeddings use OpenRouter (specs/026).
    openrouter_api_key: str | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # Fernet key that encrypts the keys admins and teachers add in the app (specs/019);
    # without it, no key can be stored.
    llm_credentials_key: str | None = None
    # Server-side fallback when a Claude model declines; "" turns it off.
    llm_anthropic_fallbacks: str = "default"
    llm_max_tokens: int = 16000
    # Anthropic has no embeddings API (specs/014).
    llm_embedding_provider: Literal["ollama", "openai", "openrouter"] = "ollama"
    llm_embedding_model: str = "bge-m3"
    embedding_dimensions: int = 1024
    llm_timeout_seconds: float = 60.0
    # USD per million tokens, input and output, by model; others use the fallback.
    llm_prices: dict[str, tuple[float, float]] = {}
    llm_price_input_per_mtok: float = 0.0
    llm_price_output_per_mtok: float = 0.0
    # Exercise feedback must classify the same mistake the same way (spec 009).
    llm_feedback_temperature: float = 0.0

    # Retrieval and context (research R5)
    retrieval_top_k: int = 4
    retrieval_min_similarity: float = 0.55
    # Exercise statements are short and symbolic: lower similarity (spec 009 US3).
    retrieval_min_similarity_exercises: float = 0.40
    history_max_messages: int = 6
    # Each AI quiz draft is solved again without its key to flag wrong keys (025).
    quiz_key_check: bool = True
    # A section's closest topic is suggested from this similarity on (specs/024).
    topic_suggestion_min_similarity: float = 0.55

    # Limits (research R10, R11)
    daily_message_limit: int = 30
    daily_reset_timezone: str = "Europe/Madrid"
    max_upload_mb: int = 20
    tutor_language: str = "es"
    # Repeated mistakes, adaptation, mastery (specs/015) and quizzes (specs/021) are
    # pedagogical criteria in the database, set by the admin and per course by the
    # teacher.
    recover_interrupted_on_startup: bool = True

    # Study consent (specs/002): bump when the approved consent text changes.
    consent_version: str = "2026-10"

    # Privacy (research R12)
    # Local defaults only; every deployed environment sets its own.
    log_pseudonym_secret: str = _DEFAULT_SECRETS["log_pseudonym_secret"]
    # Study export ids (specs/011): a different key, so the export cannot be joined
    # with the interaction logs without it.
    study_export_secret: str = _DEFAULT_SECRETS["study_export_secret"]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        # A refusal reaches the deployment's logs: never print the values (spec 027).
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def _secrets_set_outside_development(self) -> "Settings":
        if self.environment == "development":
            return self
        unset = [
            name.upper()
            for name, default in _DEFAULT_SECRETS.items()
            if getattr(self, name) in ("", default)
        ]
        if unset:
            raise ValueError(
                f"{', '.join(unset)} must be set in the {self.environment} environment"
            )
        return self

    @model_validator(mode="after")
    def _openrouter_has_its_key(self) -> "Settings":
        providers = {
            self.llm_provider,
            self.llm_embedding_provider,
            *(getattr(self, f"llm_{task}_provider") for task in get_args(Task)),
        }
        if "openrouter" in providers and not self.openrouter_api_key:
            raise ValueError("OPENROUTER_API_KEY must be set to use OpenRouter")
        return self

    def route(self, task: Task) -> Route:
        """The provider, model and effort for a task: its own, or the defaults."""
        return Route(
            getattr(self, f"llm_{task}_provider") or self.llm_provider,
            getattr(self, f"llm_{task}_model") or self.llm_chat_model,
            getattr(self, f"llm_{task}_effort") or self.llm_effort,
        )

    @property
    def allowed_origin_list(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def running_commit(self) -> str | None:
        if self.git_commit:
            return self.git_commit
        if not BUILD_COMMIT_FILE.is_file():
            return None
        lines = BUILD_COMMIT_FILE.read_text().splitlines()
        return (lines[0].strip() if lines else "") or None

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  (values come from the env)
