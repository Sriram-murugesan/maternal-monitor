"""Runtime configuration, read from environment variables (and an optional .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
except Exception:  # pragma: no cover
    pass

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


@dataclass
class Settings:
    # Gemini
    gemini_api_key: str | None = field(default_factory=lambda: _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL", "gemini-2.5-flash"))
    gemini_embed_model: str = field(default_factory=lambda: _env("GEMINI_EMBED_MODEL", "gemini-embedding-001"))
    # Retrieval embeddings: "local" (free, offline bge-small via fastembed), "gemini", or "hash" (lexical only)
    embed_backend: str = field(default_factory=lambda: _env("EMBED_BACKEND", "local"))
    local_embed_model: str = field(default_factory=lambda: _env("LOCAL_EMBED_MODEL", "BAAI/bge-small-en-v1.5"))
    embed_dim: int = field(default_factory=lambda: int(_env("EMBED_DIM", "768")))

    # Vector DB (Qdrant). QDRANT_URL -> server mode, else embedded/local path, ":memory:" for tests.
    qdrant_url: str | None = field(default_factory=lambda: _env("QDRANT_URL"))
    qdrant_path: str = field(default_factory=lambda: _env("QDRANT_PATH", str(BACKEND_DIR / "var" / "qdrant")))

    # Relational store
    db_path: str = field(default_factory=lambda: _env("DB_PATH", str(BACKEND_DIR / "var" / "maternal.db")))
    guidelines_dir: str = field(default_factory=lambda: _env("GUIDELINES_DIR", str(BACKEND_DIR / "data" / "guidelines")))
    corpus_dir: str = field(default_factory=lambda: _env("CORPUS_DIR", str(BACKEND_DIR / "data" / "corpus")))

    # n8n orchestration. When N8N_INTAKE_WEBHOOK is unset, the API runs the same pipeline locally.
    n8n_intake_webhook: str | None = field(default_factory=lambda: _env("N8N_INTAKE_WEBHOOK"))
    internal_token: str = field(default_factory=lambda: _env("INTERNAL_TOKEN", "dev-internal-token"))

    # Set COOKIE_SECURE=true when serving over HTTPS so session cookies are never sent in clear text
    cookie_secure: bool = field(default_factory=lambda: (_env("COOKIE_SECURE", "false") or "").lower() in ("1", "true", "yes", "on"))

    # Monitoring thresholds
    missed_checkin_days: int = field(default_factory=lambda: int(_env("MISSED_CHECKIN_DAYS", "3")))
    urgent_review_sla_minutes: int = field(default_factory=lambda: int(_env("URGENT_REVIEW_SLA_MINUTES", "30")))

    @property
    def llm_enabled(self) -> bool:
        return bool(self.gemini_api_key)
