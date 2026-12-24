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
PORTAL_LINKS = {"https://app.optisigns.com", "https://app.optisigns.com/"}
ARTICLE_LINE = re.compile(r"(?im)^[ \t]*(?:[-*•]\s*)?\**article\s+url\s*:(.*)$")
LINK = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|//|www\.|javascript:|data:|fileSearchStores/)[^\s<>\])]+")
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


def _links_verified(text: str, articles: list[str]) -> bool:
    # A functional link is allowed in prose, never as evidence on an Article URL line.
    for line in text.splitlines():
        citation = ARTICLE_LINE.match(line)
        links = [url.rstrip(".,;") for url in LINK.findall(line)]
        if citation and not links:
            return False
        for url in links:
            if url not in articles and (citation or url not in PORTAL_LINKS):
                return False
    return True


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

    grounded = bool(urls) and not unresolved and _links_verified(text, urls)
    if not _display_text(text) or (config.gemini_api_key and config.gemini_api_key in text):
        raise GeminiError("Empty or invalid Gemini answer")
    usage = _field(result, "usage")
    tokens = {k: value for k in TOKEN_FIELDS
              if type(value := _field(usage, k)) is int and value >= 0}
    return text, tuple(urls[:3]), grounded, tokens or None, tuple(references)


def _display_text(text: str) -> str:
    """Preserve the original response for evaluation but display only verified links."""
    text = ARTICLE_LINE.sub("", text)
    text = re.sub(r"\[([^]]+)\]\(([^)]+)\)",
                  lambda m: m[2] if m[2] in PORTAL_LINKS else m[1], text)
    return LINK.sub(lambda m: m[0] if m[0].rstrip(".,;") in PORTAL_LINKS else "", text).strip()


class Chatbot:
    """Reuse one verified inventory snapshot for a short question session."""

    def __init__(self, config: Config, client: genai.Client, *, thinking_level: str | None = None):
        self.config = config
        self.client = client
        self.thinking_level = thinking_level or config.gemini_thinking_level
        self.instruction = PROMPT.read_text(encoding="utf-8")
        started = time.monotonic()
        store = FileStore(client, config.file_search_store_name)
        self.store_lookup_seconds = time.monotonic() - started
        self.documents = store.inventory()
        self.inventory_seconds = time.monotonic() - started
        if not any(d.is_managed and d.state == "STATE_ACTIVE" for d in self.documents):
            raise GeminiError("No active BotPilot documents available")

    def _generate(self, question: str):
        config = self.config
        options = {}
        if self.thinking_level is not None:
            options["generation_config"] = {"thinking_level": self.thinking_level}
        for attempt in range(1 + min(config.max_retries, 1)):
            try:
                return self.client.interactions.create(
                    model=config.gemini_model,
                    system_instruction=self.instruction,
                    input=question,
                    tools=[{"type": "file_search",
                            "file_search_store_names": [config.file_search_store_name]}],
                    timeout=config.chatbot_timeout,
                    automatic_continuation=False,
                    **options,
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
        generated = time.monotonic()
        try:
            answer, urls, grounded, tokens, refs = _parse(result, self.documents, self.config)
        except (ValueError, TypeError, AttributeError):
            raise GeminiError("Malformed Gemini response") from None
        finished = time.monotonic()
        return ChatResponse(
            question, answer, urls, grounded, finished - started, tokens, refs,
            inventory_seconds=self.inventory_seconds,
            generation_seconds=generated - started,
            validation_seconds=finished - generated,
        )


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
    print(render_response(response))
    return 0


def render_response(response: ChatResponse) -> str:
    lines = [_display_text(response.answer)]
    lines.extend(f"Article URL: {url}" for url in response.citations)
    status = "grounded" if response.grounded else "unverified"
    tokens = (response.token_usage or {}).get("total_tokens", "unavailable")
    lines.append(f"[{status} | inventory {response.inventory_seconds:.2f}s | "
                 f"interaction {response.generation_seconds:.2f}s | "
                 f"validation {response.validation_seconds:.3f}s | tokens {tokens}]")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
