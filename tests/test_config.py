import os
from unittest.mock import patch

import pytest

from src.config import load_config


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("FILE_SEARCH_STORE_NAME=example\n")
    with patch.dict(os.environ, {}, clear=True):
        yield path


def test_docker_key_and_defaults(env_file, monkeypatch):
    monkeypatch.setenv("API_KEY", "test-value")
    config = load_config(env_file)
    assert config.gemini_api_key == "test-value"
    assert "test-value" not in repr(config)
    assert config.file_search_store_name == "example"
    assert config.request_timeout == 30
    assert config.max_retries == 3
    assert config.zendesk_locale == "en-us"
    assert "FILE_SEARCH_STORE_NAME" not in os.environ


def test_environment_overrides_file(env_file, monkeypatch):
    env_file.write_text(
        "GEMINI_API_KEY=local\nFILE_SEARCH_STORE_NAME=example\n"
        "GEMINI_MODEL=custom\nREQUEST_TIMEOUT=12\nMAX_RETRIES=0\n"
    )
    assert load_config(env_file).gemini_api_key == "local"
    monkeypatch.setenv("API_KEY", "docker")
    assert load_config(env_file).gemini_api_key == "docker"
    monkeypatch.setenv("GEMINI_API_KEY", "primary")
    monkeypatch.setenv("REQUEST_TIMEOUT", "15")
    config = load_config(env_file)
    assert config.gemini_api_key == "primary"
    assert config.gemini_model == "custom"
    assert config.request_timeout == 15
    assert config.max_retries == 0


def test_missing_key(env_file):
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        load_config(env_file)


@pytest.mark.parametrize("name,value", [
    ("FILE_SEARCH_STORE_NAME", " "),
    ("GEMINI_MODEL", ""),
    ("ZENDESK_LOCALE", ""),
    ("ZENDESK_BASE_URL", "https://"),
    ("REQUEST_TIMEOUT", "0"),
    ("REQUEST_TIMEOUT", "abc"),
    ("MAX_RETRIES", "-1"),
    ("MAX_RETRIES", "1.5"),
])
def test_invalid_setting(env_file, monkeypatch, name, value):
    monkeypatch.setenv("API_KEY", "test-value")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        load_config(env_file)


@pytest.mark.parametrize("value,expected", [(None, 30), ("0", 0), ("7", 7)])
def test_upload_limit(env_file, monkeypatch, value, expected):
    monkeypatch.setenv("API_KEY", "test-value")
    if value is not None:
        monkeypatch.setenv("MAX_UPLOADS_PER_RUN", value)
    assert load_config(env_file).max_uploads_per_run == expected


@pytest.mark.parametrize("value", ["-1", "abc", "1.5"])
def test_invalid_upload_limit(env_file, monkeypatch, value):
    monkeypatch.setenv("API_KEY", "test-value")
    monkeypatch.setenv("MAX_UPLOADS_PER_RUN", value)
    with pytest.raises(ValueError, match="MAX_UPLOADS_PER_RUN"):
        load_config(env_file)
