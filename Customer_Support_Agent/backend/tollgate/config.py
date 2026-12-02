"""Settings from the repo-root `.env` (git-ignored). Every variable is documented in `.env.example`.

Settings are split by concern so a script only requires the variables it actually uses.
"""

import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from tollgate.clock import Clock, FixedClock, SystemClock

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"

_COMMON = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")


def _default_budget_ledger() -> Path:
    if os.getenv("VERCEL"):
        return Path(tempfile.gettempdir()) / ".tollgate" / "token_spend.jsonl"
    return REPO_ROOT / ".tollgate" / "token_spend.jsonl"


class LLMSettings(BaseSettings):
    """Provider and model slots. Model IDs come from the provider's /models endpoint (Rule 0.1.1)."""

    model_config = _COMMON

    llm_provider: Literal["groq", "gemini"] = "groq"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_api_key: SecretStr | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_api_key: SecretStr | None = None
    model_fast: str | None = None
    model_strong: str | None = None
    # 90% of Groq's published 200K tokens/day per model (rate-limits page, verified 2026-11-07).
    llm_daily_token_budget: int = 180_000
    # Pre-flight reserve for one chat turn (Section 2.3: 2-6 calls x 2-4k tokens).
    llm_turn_token_estimate: int = 8_000
    # Append-only spend ledger outside the DB (survives `supabase db reset`); git-ignored.
    llm_budget_ledger: Path = Field(default_factory=_default_budget_ledger)
    # Groq's docs (rate-limits page, checked 2026-11-07) do not say whether a 429-rejected request
    # consumes tokens. Unknown -> over-count: the ledger charges each rejected request this much
    # (largest observed call: 2,062 tokens). run_log keeps only what the provider reported.
    llm_rejected_request_tokens: int = 2_500
    # Provider limits used by the throttle, chat and eval (Groq rate-limits page, verified 2026-11-07).
    llm_tokens_per_minute: int = 8_000
    llm_requests_per_minute: int = 30

    @field_validator("groq_api_key", "gemini_api_key", "model_fast", "model_strong", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        # `.env.example` ships `KEY=` lines; an empty value means "unset", not a model named "".
        return None if isinstance(value, str) and not value.strip() else value

    def base_url(self) -> str:
        return self.groq_base_url if self.llm_provider == "groq" else self.gemini_base_url

    def api_key(self) -> SecretStr | None:
        return self.groq_api_key if self.llm_provider == "groq" else self.gemini_api_key


class SupabaseSettings(BaseSettings):
    """Database and Supabase API access. Tests require a localhost DATABASE_URL (invariant 20)."""

    model_config = _COMMON

    database_url: SecretStr
    supabase_url: str
    supabase_anon_key: SecretStr
    supabase_service_role_key: SecretStr | None = None
    db_pool_min_size: int = Field(default_factory=lambda: 0 if os.getenv("VERCEL") else 1)
    db_pool_max_size: int = Field(default_factory=lambda: 2 if os.getenv("VERCEL") else 10)


ASYMMETRIC_ALGS = frozenset({"ES256", "RS256"})
SYMMETRIC_ALGS = frozenset({"HS256"})


class AuthSettings(BaseSettings):
    """How Supabase access tokens are verified (spec Section 2.4; DECISIONS C4).

    jwks mode (local stack, observed 2026-11-07: ES256): keys from
    <SUPABASE_URL>/auth/v1/.well-known/jwks.json.
    secret mode (legacy projects): HS256 with AUTH_JWT_SECRET. The two modes never share algorithms,
    which rules out algorithm-confusion forgeries.
    """

    model_config = _COMMON

    supabase_url: str
    # Where the API itself reaches Supabase, when that differs from the public address the browser and the
    # token issuer use: inside a Docker container 127.0.0.1 is the container, not the host. It changes only
    # where the signing keys are FETCHED; a token must still carry the public issuer (Phase 7, 2026-11-14).
    supabase_internal_url: str | None = None
    auth_jwt_mode: Literal["jwks", "secret"] = "jwks"
    auth_jwt_algorithms: list[str] = ["ES256"]
    auth_jwt_secret: SecretStr | None = None
    auth_audience: str = "authenticated"

    @model_validator(mode="after")
    def _check_mode(self) -> "AuthSettings":
        algs = set(self.auth_jwt_algorithms)
        if not algs:
            raise ValueError("AUTH_JWT_ALGORITHMS must not be empty")
        if self.auth_jwt_mode == "jwks" and not algs <= ASYMMETRIC_ALGS:
            raise ValueError(f"jwks mode allows only {sorted(ASYMMETRIC_ALGS)}")
        if self.auth_jwt_mode == "secret":
            if not algs <= SYMMETRIC_ALGS:
                raise ValueError(f"secret mode allows only {sorted(SYMMETRIC_ALGS)}")
            if self.auth_jwt_secret is None or len(self.auth_jwt_secret.get_secret_value()) < 32:
                raise ValueError("secret mode needs AUTH_JWT_SECRET (>= 32 chars)")
        return self

    @property
    def issuer(self) -> str:
        return f"{self.supabase_url.rstrip('/')}/auth/v1"

    @property
    def jwks_url(self) -> str:
        base = self.supabase_internal_url or self.supabase_url
        return f"{base.rstrip('/')}/auth/v1/.well-known/jwks.json"


class AppSettings(BaseSettings):
    """API process settings."""

    model_config = _COMMON

    frontend_origin: str = "http://localhost:3000"
    # Pin the decision clock (tests, eval runs, a reproducible local demo). Unset = real clock.
    clock_fixed_at: datetime | None = None

    def clock(self) -> "Clock":
        return FixedClock(self.clock_fixed_at) if self.clock_fixed_at else SystemClock()
