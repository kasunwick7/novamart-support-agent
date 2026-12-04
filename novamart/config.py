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


class ConfigError(Exception):
    """A required setting is missing. The message names the variable."""


@dataclass(frozen=True)
class Settings:
    project_endpoint: str
    model_deployment: str
    agent_name: str


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Missing setting {name}. Copy .env.example to .env and fill it in."
        )
    if "<" in value and ">" in value:
        raise ConfigError(f"Setting {name} still holds the .env.example placeholder. Fill in your own value.")
    return value


def load_settings(env_file: Path = REPO_ROOT / ".env") -> Settings:
    """Load settings from the environment; env_file fills in anything not already set."""
    load_dotenv(env_file)
    return Settings(
        project_endpoint=_required("FOUNDRY_PROJECT_ENDPOINT"),
        model_deployment=_required("FOUNDRY_MODEL_DEPLOYMENT_NAME"),
        agent_name=os.environ.get("AGENT_NAME", "").strip() or DEFAULT_AGENT_NAME,
    )
