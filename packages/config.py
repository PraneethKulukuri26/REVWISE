"""Settings read from the environment. The defaults suit local development."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).parents[1]
load_dotenv(ROOT / ".env", override=False)  # real environment variables win


def database_url() -> str:
    # The default matches infra/docker-compose.yml.
    return os.environ.get("DATABASE_URL", "postgresql+psycopg://revwise:revwise@127.0.0.1:5434/revwise")


def storage_dir() -> Path:
    return Path(os.environ.get("STORAGE_DIR", ROOT / "var" / "storage"))


def model_dir() -> Path:
    return Path(os.environ.get("MODEL_DIR", ROOT / "var" / "models"))


def max_upload_bytes() -> int:
    return int(os.environ.get("MAX_UPLOAD_MB", "25")) * 1024 * 1024


def model_provider() -> str:
    """One of anthropic, gemini, ollama, claude-code, or rules, which uses no language model."""
    if chosen := os.environ.get("MODEL_PROVIDER"):
        return chosen
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return "gemini" if gemini_key() else "rules"


def anthropic_model() -> str:
    return os.environ.get("ANTHROPIC_MODEL_ID") or "claude-opus-5-6"


def gemini_key() -> str | None:
    return (os.environ.get("GEMINI_API_KEY") or "").strip() or None


def gemini_model() -> str:
    return os.environ.get("GEMINI_MODEL_ID") or "gemini-3.8-flash"


def ollama_url() -> str:
    return os.environ.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434"


def ollama_gpu_layers() -> int | None:
    """How much of a local model to put on the graphics card. None leaves it to Ollama, which is cautious."""
    value = os.environ.get("OLLAMA_GPU_LAYERS")
    return int(value) if value else None


def ollama_model() -> str:
    return os.environ.get("OLLAMA_MODEL") or "qwen3:4b-instruct"
