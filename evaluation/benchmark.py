"""One live trial per invocation. Review for early stopping before another trial."""

import csv
import hashlib
import json
import os
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from src.chatbot import Chatbot
from src.config import load_config
from src.gemini_client import GeminiError, create_client

MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
HERE = Path(__file__).resolve().parent


def _error_type(error):
    cause = error.__context__
    code = getattr(cause, "status_code", None) or getattr(cause, "code", None)
    if code == 429:
        return "rate_limit"
    if isinstance(code, int) and 400 <= code <= 599:
        return f"http_{code}"
    if isinstance(cause, TimeoutError) or "timeout" in type(cause).__name__.lower():
        return "timeout"
    return "interaction_or_response_error"


def benchmark():
    config = load_config()
    if (os.getenv("GEMINI_MODEL") not in MODELS or config.request_timeout != 45
            or config.max_retries != 0):
        raise ValueError("Set a benchmark model, REQUEST_TIMEOUT=45 and MAX_RETRIES=0")
    case = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))[0]
    if case["question"] != "How do I add a YouTube video?":
        raise ValueError("Unexpected benchmark question")
    with (HERE.parent / "docs/2026-12-23/indexed-articles.csv").open() as inventory:
        expected = {(r["article_id"], r["locale"]) for r in csv.DictReader(inventory)}

    start = time.monotonic()
    with create_client(config) as client:
        bot = Chatbot(config, client, thinking_level="low")
        active = {(d.article_id, d.locale): d.content_hash for d in bot.documents
                  if d.is_managed and d.state == "STATE_ACTIVE"}
        if (set(active) != expected or len(active) != len(bot.documents)
                or active.get((case["reference_id"], "en-us")) != case["reference_hash"]):
            raise GeminiError("Inventory or reference mismatch")

        now = datetime.now(UTC)
        path = HERE.parent / "reports" / f"benchmark-{now:%Y%m%dT%H%M%SZ}.json"
        path.parent.mkdir(exist_ok=True)
        result = dict(
            model=config.gemini_model, question=case["question"], started_at=now.isoformat(),
            prompt_sha256=hashlib.sha256(bot.instruction.encode()).hexdigest(),
            inventory_size=len(active), inventory_seconds=bot.inventory_seconds,
            store_lookup_seconds=bot.store_lookup_seconds, thinking_level=bot.thinking_level,
            timeout_seconds=config.request_timeout, max_retries=config.max_retries,
        )
        request_start = time.monotonic()
        try:
            response = bot.ask(case["question"])
        except GeminiError as error:
            result["duration_seconds"] = time.monotonic() - request_start
            result["error"] = _error_type(error)
            if result["error"] != "interaction_or_response_error":
                result["generation_seconds"] = result["duration_seconds"]
        else:
            result.update(asdict(response))
            for reference in result["file_references"]:
                reference.pop("document_uri", None)
        result["completed_at"] = datetime.now(UTC).isoformat()
        result["cold_seconds"] = time.monotonic() - start
        payload = json.dumps(result, ensure_ascii=False, indent=2)
        if config.gemini_api_key in payload or config.file_search_store_name in payload:
            raise GeminiError("Sensitive output suppressed")
        with path.open("x", encoding="utf-8") as report:
            report.write(payload + "\n")
        print(path, result.get("error", "recorded"))
        return int("error" in result)


if __name__ == "__main__":
    try:
        raise SystemExit(benchmark())
    except Exception:
        raise SystemExit("Benchmark stopped. Check configuration and inventory.") from None
