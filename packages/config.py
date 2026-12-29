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


def clamav_address() -> tuple[str, int] | None:
    """Host and port of a ClamAV scanner, such as clamav:3310."""
    host, _, port = (os.environ.get("CLAMAV_ADDRESS") or "").strip().partition(":")
    return (host, int(port or 3310)) if host else None


def questions_per_day() -> int | None:
    """How many questions one workspace may ask in 24 hours. Limits the cost of a public demo."""
    value = (os.environ.get("MAX_QUESTIONS_PER_DAY") or "").strip()
    return int(value) if value else None


def model_provider() -> str:
    """anthropic, gemini, ollama, claude-agent-sdk, claude-code, or rules, which uses no language model."""
    if chosen := os.environ.get("MODEL_PROVIDER"):
        return chosen
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return "gemini" if gemini_key() else "rules"


def anthropic_model() -> str:
    return os.environ.get("ANTHROPIC_MODEL_ID") or "claude-opus-5-6"


def anthropic_key() -> str | None:
    return (os.environ.get("ANTHROPIC_API_KEY") or "").strip() or None


def agent_sdk_own_sign_in() -> bool:
    """Let the Agent SDK use the Claude sign-in of the person at this computer. Only for their own testing."""
    return os.environ.get("CLAUDE_AGENT_OWN_SIGN_IN") == "1"


def gemini_key() -> str | None:
    return (os.environ.get("GEMINI_API_KEY") or "").strip() or None


def gemini_model() -> str:
    return os.environ.get("GEMINI_MODEL_ID") or "gemini-3.8-flash"


def slack_webhook() -> str | None:
    """The one Slack channel approved messages may go to. Whoever knows this address can post there."""
    return (os.environ.get("SLACK_WEBHOOK_URL") or "").strip() or None


def app_url() -> str | None:
    """Where people open REVWISE, for links in messages."""
    return (os.environ.get("APP_URL") or "").strip().rstrip("/") or None


def ollama_url() -> str:
    return os.environ.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434"


def ollama_gpu_layers() -> int | None:
    """How much of a local model to put on the graphics card. None leaves it to Ollama, which is cautious."""
    value = os.environ.get("OLLAMA_GPU_LAYERS")
    return int(value) if value else None


def ollama_model() -> str:
    return os.environ.get("OLLAMA_MODEL") or "qwen3:4b-instruct"
