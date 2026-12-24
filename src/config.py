"""BotPilot settings, loaded explicitly at startup."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


@dataclass(frozen=True)
class Config:
    gemini_api_key: str = field(repr=False)
    gemini_model: str
    file_search_store_name: str
    zendesk_base_url: str
    zendesk_locale: str
    request_timeout: int
    max_retries: int
    max_uploads_per_run: int = 30
    chatbot_timeout: int = 45
    gemini_thinking_level: str = "low"


def load_config(env_file: Path = ENV_FILE, *, setup: bool = False) -> Config:
    """Read settings without modifying the process environment."""
    local = dotenv_values(env_file)
    values = {**local, **os.environ}

    def setting(name: str, default: str = "") -> str:
        value = (values.get(name, default) or "").strip()
        if not value:
            raise ValueError(f"{name} is required")
        return value

    def integer(name: str, default: str, minimum: int) -> int:
        value = setting(name, default)
        try:
            number = int(value)
        except ValueError:
            raise ValueError(f"{name} must be an integer") from None
        if number < minimum:
            raise ValueError(f"{name} must be at least {minimum}")
        return number

    for source in (os.environ, local):
        api_key = (source.get("GEMINI_API_KEY") or "").strip()
        if not api_key:
            api_key = (source.get("API_KEY") or "").strip()
        if api_key:
            break
    else:
        raise ValueError("GEMINI_API_KEY or API_KEY is required")

    base_url = setting("ZENDESK_BASE_URL", "https://support.optisigns.com")
    try:
        url = urlsplit(base_url)
        if url.scheme not in ("http", "https") or not url.hostname or " " in base_url:
            raise ValueError
    except ValueError:
        raise ValueError("ZENDESK_BASE_URL must be an HTTP or HTTPS URL") from None

    thinking = setting("GEMINI_THINKING_LEVEL", "low")
    if thinking not in {"minimal", "low", "medium", "high"}:
        raise ValueError("Invalid GEMINI_THINKING_LEVEL")

    return Config(
        chatbot_timeout=integer("CHATBOT_TIMEOUT", "45", 1),
        gemini_thinking_level=thinking,
        gemini_api_key=api_key,
        gemini_model=setting("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        file_search_store_name=(
            (values.get("FILE_SEARCH_STORE_NAME") or "").strip()
            if setup else setting("FILE_SEARCH_STORE_NAME")
        ),
        zendesk_base_url=base_url.rstrip("/"),
        zendesk_locale=setting("ZENDESK_LOCALE", "en-us"),
        request_timeout=integer("REQUEST_TIMEOUT", "30", 1),
        max_uploads_per_run=integer("MAX_UPLOADS_PER_RUN", "30", 0),
        max_retries=integer("MAX_RETRIES", "3", 0),
    )
