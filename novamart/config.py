"""Settings for the agent, read once from the environment (and a local .env file).

Only names and endpoints live here. Authentication comes from `az login` through
DefaultAzureCredential, so there is no key or secret to configure.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Repo root: novamart/config.py -> novamart/ -> repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_AGENT_NAME = "novamart-support-agent"

# Guardrail defaults (story 4). Change them in .env without touching code.
# 2,000 characters fits a pasted email with room to spare (injection_test.txt is 537 characters).
DEFAULT_MAX_MESSAGE_CHARS = 2000
# 6 messages a minute with a burst of 3: normal typing plus the model's 5-10 s reply
# time never hits it; a burst of quick pasted lines does.
DEFAULT_RATE_LIMIT_PER_MINUTE = 6
DEFAULT_RATE_LIMIT_BURST = 3


class ConfigError(Exception):
    """A required setting is missing or invalid. The message names the variable."""


@dataclass(frozen=True)
class Settings:
    project_endpoint: str
    model_deployment: str
    agent_name: str
    max_message_chars: int = DEFAULT_MAX_MESSAGE_CHARS
    rate_limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE
    rate_limit_burst: int = DEFAULT_RATE_LIMIT_BURST


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Missing setting {name}. Copy .env.example to .env and fill it in."
        )
    if "<" in value and ">" in value:
        raise ConfigError(f"Setting {name} still holds the .env.example placeholder. Fill in your own value.")
    return value


def _positive_int(name: str, default: int) -> int:
    """An optional whole-number setting above zero. A bad value fails at start-up, not mid-chat."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"Setting {name} must be a whole number, got {raw!r}.") from None
    if value < 1:
        raise ConfigError(f"Setting {name} must be 1 or more, got {value}.")
    return value


def load_settings(env_file: Path = REPO_ROOT / ".env") -> Settings:
    """Load settings from the environment; env_file fills in anything not already set."""
    load_dotenv(env_file)
    return Settings(
        project_endpoint=_required("FOUNDRY_PROJECT_ENDPOINT"),
        model_deployment=_required("FOUNDRY_MODEL_DEPLOYMENT_NAME"),
        agent_name=os.environ.get("AGENT_NAME", "").strip() or DEFAULT_AGENT_NAME,
        max_message_chars=_positive_int("MAX_MESSAGE_CHARS", DEFAULT_MAX_MESSAGE_CHARS),
        rate_limit_per_minute=_positive_int("RATE_LIMIT_PER_MINUTE", DEFAULT_RATE_LIMIT_PER_MINUTE),
        rate_limit_burst=_positive_int("RATE_LIMIT_BURST", DEFAULT_RATE_LIMIT_BURST),
    )
