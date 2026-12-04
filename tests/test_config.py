import pytest

from novamart.config import (
    DEFAULT_AGENT_NAME,
    DEFAULT_MAX_MESSAGE_CHARS,
    DEFAULT_RATE_LIMIT_BURST,
    DEFAULT_RATE_LIMIT_PER_MINUTE,
    ConfigError,
    load_settings,
)

VARS = [
    "FOUNDRY_PROJECT_ENDPOINT", "FOUNDRY_MODEL_DEPLOYMENT_NAME", "AGENT_NAME",
    "MAX_MESSAGE_CHARS", "RATE_LIMIT_PER_MINUTE", "RATE_LIMIT_BURST",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Each test starts with none of our variables set, and none leak out of it.

    load_dotenv writes straight into os.environ. Setting each variable first makes
    monkeypatch record its value from before the test, so teardown restores that
    value (or removes the variable) even after load_dotenv changed it.
    """
    for name in VARS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def write_env(tmp_path, text):
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")
    return env_file


def test_loads_values_from_env_file(tmp_path):
    env_file = write_env(
        tmp_path,
        "FOUNDRY_PROJECT_ENDPOINT=https://example.test/api/projects/p\nFOUNDRY_MODEL_DEPLOYMENT_NAME=model-x\n",
    )
    settings = load_settings(env_file)
    assert settings.project_endpoint == "https://example.test/api/projects/p"
    assert settings.model_deployment == "model-x"
    assert settings.agent_name == DEFAULT_AGENT_NAME


def test_missing_setting_names_the_variable(tmp_path):
    env_file = write_env(tmp_path, "FOUNDRY_PROJECT_ENDPOINT=https://example.test\n")
    with pytest.raises(ConfigError, match="FOUNDRY_MODEL_DEPLOYMENT_NAME"):
        load_settings(env_file)


def test_blank_setting_counts_as_missing(tmp_path):
    env_file = write_env(tmp_path, "FOUNDRY_PROJECT_ENDPOINT=   \nFOUNDRY_MODEL_DEPLOYMENT_NAME=m\n")
    with pytest.raises(ConfigError, match="FOUNDRY_PROJECT_ENDPOINT"):
        load_settings(env_file)


def test_unedited_placeholder_counts_as_missing(tmp_path):
    env_file = write_env(
        tmp_path,
        "FOUNDRY_PROJECT_ENDPOINT=https://<your-resource>.services.ai.azure.com/api/projects/<your-project>\n"
        "FOUNDRY_MODEL_DEPLOYMENT_NAME=m\n",
    )
    with pytest.raises(ConfigError, match="FOUNDRY_PROJECT_ENDPOINT.*placeholder"):
        load_settings(env_file)


def test_entry_point_exits_1_with_a_clear_message_when_config_is_missing(monkeypatch, tmp_path, capsys):
    from novamart import setup_agent

    def missing(*_args, **_kwargs):
        raise ConfigError("Missing setting FOUNDRY_PROJECT_ENDPOINT. Copy .env.example to .env and fill it in.")

    monkeypatch.setattr(setup_agent, "load_settings", missing)
    monkeypatch.setattr(setup_agent, "setup_logging", lambda: None)
    assert setup_agent.main() == 1
    err = capsys.readouterr().err
    assert "FOUNDRY_PROJECT_ENDPOINT" in err
    assert "Traceback" not in err


def test_agent_name_can_be_overridden(tmp_path):
    env_file = write_env(
        tmp_path, "FOUNDRY_PROJECT_ENDPOINT=e\nFOUNDRY_MODEL_DEPLOYMENT_NAME=m\nAGENT_NAME=novamart-test\n"
    )
    assert load_settings(env_file).agent_name == "novamart-test"


REQUIRED = "FOUNDRY_PROJECT_ENDPOINT=e\nFOUNDRY_MODEL_DEPLOYMENT_NAME=m\n"


def test_guardrail_limits_have_defaults(tmp_path):
    settings = load_settings(write_env(tmp_path, REQUIRED))
    assert settings.max_message_chars == DEFAULT_MAX_MESSAGE_CHARS
    assert settings.rate_limit_per_minute == DEFAULT_RATE_LIMIT_PER_MINUTE
    assert settings.rate_limit_burst == DEFAULT_RATE_LIMIT_BURST


def test_guardrail_limits_can_be_changed(tmp_path):
    env_file = write_env(tmp_path, REQUIRED + "MAX_MESSAGE_CHARS=500\nRATE_LIMIT_PER_MINUTE=2\nRATE_LIMIT_BURST=1\n")
    settings = load_settings(env_file)
    assert (settings.max_message_chars, settings.rate_limit_per_minute, settings.rate_limit_burst) == (500, 2, 1)


@pytest.mark.parametrize("value", ["0", "-3", "abc", "2.5"])
def test_bad_guardrail_limit_names_the_variable(tmp_path, value):
    env_file = write_env(tmp_path, REQUIRED + f"RATE_LIMIT_BURST={value}\n")
    with pytest.raises(ConfigError, match="RATE_LIMIT_BURST"):
        load_settings(env_file)
