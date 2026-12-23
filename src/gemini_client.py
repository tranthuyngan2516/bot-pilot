"""Gemini Developer API client and sanitized SDK errors."""

from contextlib import contextmanager

from google import genai
from google.genai import types

from src.config import Config


class GeminiError(RuntimeError):
    pass


@contextmanager
def sdk_call(action: str):
    try:
        yield
    except GeminiError:
        raise
    except Exception:
        # SDK/transport errors may contain request headers or query strings.
        raise GeminiError(f"Gemini {action} failed") from None


def create_client(config: Config) -> genai.Client:
    with sdk_call("initialization"):
        return genai.Client(
            vertexai=False,
            api_key=config.gemini_api_key,
            http_options=types.HttpOptions(
                timeout=config.request_timeout * 1000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
