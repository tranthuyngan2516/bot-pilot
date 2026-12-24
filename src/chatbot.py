"""One-shot OptiBot CLI. Only File Search annotations can establish citations."""

import argparse
import re
import sys
import time
from pathlib import Path

from google import genai

from src.config import Config, load_config
from src.file_store import FileStore
from src.gemini_client import GeminiError, create_client
from src.models import ChatResponse, RemoteDocument

PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "system_prompt.txt"
TOKEN_FIELDS = ("total_input_tokens", "total_output_tokens", "total_tokens",
                "total_thought_tokens", "total_tool_use_tokens", "total_cached_tokens")


def _field(obj, name, default=None):
    """Read SDK model fields and their serialized equivalents."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _answer_parts(result):
    if _field(result, "status", "completed") != "completed" or _field(result, "errors"):
        raise GeminiError("Gemini did not complete the interaction")
    steps = _field(result, "steps")
    parts = _field(result, "outputs")
    if steps:
        # Ignore earlier turns, tool results, thoughts and pre-search text.
        last = next((s for s in reversed(steps) if _field(s, "type") != "thought"), None)
        if _field(last, "type") != "model_output" or _field(last, "error"):
            raise GeminiError("Missing final model output")
        parts = _field(last, "content")
    if not parts and not steps and _field(result, "output_text"):
        parts = [{"type": "text", "text": _field(result, "output_text")}]
    if not isinstance(parts, (list, tuple)):
        raise GeminiError("Missing Gemini response")
    texts, annotations = [], []
    for part in parts:
        if _field(part, "type") != "text":
            continue
        text = _field(part, "text")
        if not isinstance(text, str):
            raise GeminiError("Malformed Gemini text")
        if text.strip():
            annotations.extend(_field(part, "annotations") or [])
        texts.append(text)
    return "".join(texts), annotations


def _resolve(annotation, documents: list[RemoteDocument], config: Config) -> str | None:
    """Require one exact, consistent match. Never parse IDs from filenames."""
    uri = _field(annotation, "document_uri")
    filename = _field(annotation, "file_name")
    metadata = _field(annotation, "custom_metadata") or {}
    if not isinstance(metadata, dict):
        return None
    if isinstance(uri, str):
        uri = uri.removeprefix("https://generativelanguage.googleapis.com/v1beta/")
    if uri == config.file_search_store_name:
        uri = None  # A store alone gives no document identity.
    if not (uri or filename or (metadata.get("article_id") and metadata.get("locale"))):
        return None
    candidates = documents
    if uri:
        candidates = [d for d in candidates if uri == d.name]
    if filename:
        candidates = [d for d in candidates if filename in (d.display_name, d.name)]
    for key in ("article_id", "locale", "content_hash", "source_url", "managed_by", "updated_at"):
        if key in metadata:
            candidates = [d for d in candidates if metadata[key] == getattr(d, key)]
    if len(candidates) != 1:
        return None
    doc = candidates[0]
    if not doc.is_managed or doc.state != "STATE_ACTIVE":
        return None
    prefix = f"{config.zendesk_base_url}/hc/{doc.locale}/articles/{doc.article_id}"
    url = doc.source_url
    if prefix.startswith("https://") and re.fullmatch(re.escape(prefix) + r"(?:-[^/?#\s]+)?", url):
        return url
    return None


def _parse(result, documents, config):
    text, annotations = _answer_parts(result)
    urls, references = [], []
    unresolved = False
    for annotation in annotations:
        if _field(annotation, "type") != "file_citation":
            continue
        url = _resolve(annotation, documents, config)
        reference = {key: value for key in ("file_name", "document_uri")
                     if isinstance(value := _field(annotation, key), str)}
        if url:
            reference["verified_url"] = url
        if reference not in references:
            references.append(reference)
        if not url:
            unresolved = True
        elif url not in urls:
            urls.append(url)

    # The model's URL lines are untrusted. The CLI prints verified metadata only.
    for link in re.findall(r"https?://[^\s<>\])]+", text, flags=re.I):
        if link.rstrip(".,;") not in urls:
            unresolved = True
    if not _display_text(text) or (config.gemini_api_key and config.gemini_api_key in text):
        raise GeminiError("Empty or invalid Gemini answer")
    usage = _field(result, "usage")
    tokens = {k: value for k in TOKEN_FIELDS
              if type(value := _field(usage, k)) is int and value >= 0}
    return text, tuple(urls[:3]), bool(urls) and not unresolved, tokens or None, tuple(references)


def _display_text(text: str) -> str:
    """Preserve the original response for evaluation but display only verified links."""
    text = re.sub(r"(?im)^\s*(?:[-*•]\s*)?\**article\s+url\s*:.*$", "", text)
    text = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"(?i)<?(?:https?://|fileSearchStores/)[^\s>]+>?", "", text).strip()
    return text


class Chatbot:
    """Reuse one verified inventory snapshot for a short question session."""

    def __init__(self, config: Config, client: genai.Client):
        self.config = config
        self.client = client
        self.instruction = PROMPT.read_text(encoding="utf-8")
        self.documents = FileStore(client, config.file_search_store_name).inventory()
        if not any(d.is_managed and d.state == "STATE_ACTIVE" for d in self.documents):
            raise GeminiError("No active BotPilot documents available")

    def _generate(self, question: str):
        config = self.config
        for attempt in range(1 + min(config.max_retries, 1)):
            try:
                return self.client.interactions.create(
                    model=config.gemini_model,
                    system_instruction=self.instruction,
                    input=question,
                    tools=[{"type": "file_search",
                            "file_search_store_names": [config.file_search_store_name]}],
                    timeout=config.request_timeout,
                    automatic_continuation=False,
                )
            except Exception as exc:
                status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
                if status == 429:
                    raise GeminiError("Gemini rate limit reached. Try again later.") from None
                headers = getattr(getattr(exc, "response", None), "headers", {})
                if (status in (500, 502, 503, 504) and not attempt
                        and config.max_retries and not headers.get("retry-after")):
                    time.sleep(2)
                    continue
                raise GeminiError("Gemini request failed or timed out") from None

    def ask(self, question: str) -> ChatResponse:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("A nonempty question is required")
        started = time.monotonic()
        result = self._generate(question)
        try:
            answer, urls, grounded, tokens, refs = _parse(result, self.documents, self.config)
        except (ValueError, TypeError, AttributeError):
            raise GeminiError("Malformed Gemini response") from None
        return ChatResponse(question, answer, urls, grounded, time.monotonic() - started, tokens, refs)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    args = parser.parse_args(argv)
    if not args.question.strip():
        parser.error("A nonempty question is required")
    try:
        config = load_config()
        with create_client(config) as client:
            response = Chatbot(config, client).ask(args.question)
    except GeminiError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("Could not initialize or run OptiBot", file=sys.stderr)
        return 1
    print(_display_text(response.answer))
    for url in response.citations:
        print("Article URL:", url)
    status = "grounded" if response.grounded else "unverified"
    tokens = (response.token_usage or {}).get("total_tokens", "unavailable")
    print(f"[{status} | {response.duration_seconds:.2f}s | tokens {tokens}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
