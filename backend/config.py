"""
config.py — Centralized environment configuration for CRC-PathAssist backend.

Loads variables from backend/.env (or repository root .env) via python-dotenv.
All inference runs locally via Ollama — no cloud API keys are required.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent

# Load backend/.env first, then fall back to repo-root .env without overriding OS env vars
load_dotenv(BACKEND_DIR / ".env", override=False)
load_dotenv(REPO_ROOT / ".env", override=False)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Runtime settings for Ollama inference, image sizing, and API limits."""

    ollama_base_url: str
    ollama_model: str
    ollama_timeout_seconds: int
    ollama_temperature: float
    ollama_seed: int
    n_patches: int
    patch_size: int
    survival_threshold: float
    max_upload_mb: int
    cors_origins: tuple[str, ...]

    @property
    def ollama_generate_url(self) -> str:
        return f"{self.ollama_base_url.rstrip('/')}/api/generate"


def get_settings() -> Settings:
    """Build Settings from current environment variables."""
    raw_origins = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173",
    )
    origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

    return Settings(
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip(),
        ollama_model=os.getenv("OLLAMA_MODEL", "gemma4:e4b").strip(),
        ollama_timeout_seconds=_env_int("OLLAMA_TIMEOUT_SECONDS", 120, minimum=5),
        ollama_temperature=_env_float("OLLAMA_TEMPERATURE", 0.0),
        ollama_seed=_env_int("OLLAMA_SEED", 42, minimum=0),
        # Defaults match the documented 6 GB VRAM profile (RTX 3060 / 4050)
        n_patches=_env_int("N_PATCHES", 2, minimum=1),
        patch_size=_env_int("PATCH_SIZE", 256, minimum=64),
        # Youden's J threshold from survival_morphology.ipynb (5-fold OOF on SR386)
        survival_threshold=_env_float("SURVIVAL_THRESHOLD", 0.496),
        max_upload_mb=_env_int("MAX_UPLOAD_MB", 25, minimum=1),
        cors_origins=origins,
    )
