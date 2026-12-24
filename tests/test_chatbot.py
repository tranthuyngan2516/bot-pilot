from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from src.chatbot import Chatbot, main
from src.config import Config
from src.gemini_client import GeminiError
from src.models import RemoteDocument

STORE = "fileSearchStores/botpilot-demo"
BASE = "https://support.optisigns.com"
CONFIG = Config("test-credential", "model", STORE, BASE, "en-us", 15, 3)
QUESTION = "How do I add a YouTube video?"
INSTRUCTION = """You are OptiBot, the customer-support bot for OptiSigns.com.

• Tone: helpful, factual, concise.

• Only answer using the uploaded docs.

• Max 5 bullet points; else link to the doc.

• Cite up to 3 "Article URL:" lines per reply."""


def document(n):
    return RemoteDocument(f"{STORE}/documents/doc-{n}", f"{n}-guide.md", str(n),
                          "en-us", "b"*64, f"{BASE}/hc/en-us/articles/{n}-Guide",
                          "2026-12-01T00:00:00Z", "STATE_ACTIVE", None, 15, "bot-pilot")


DOC = document(1)
CITE = {"type": "file_citation", "file_name": DOC.display_name}


def response(*annotations, text="Open Apps."):
    return {"status": "completed", "steps": [
        {"type": "file_search_result"},
        {"type": "model_output", "content": [
            {"text": text, "annotations": list(annotations), "type": "text"}]},
    ], "usage": {"total_input_tokens": 9, "total_output_tokens": 2, "total_tokens": 11}}


@pytest.fixture
def sdk():
    with patch("src.chatbot.FileStore") as store:
        store.return_value.inventory.return_value = [document(i) for i in range(1, 5)]
        client = MagicMock()
        client.__enter__.return_value = client
        yield client


def ask(sdk, result):
    sdk.interactions.create.return_value = result
    return Chatbot(CONFIG, sdk).ask(QUESTION)


def test_request_and_response(sdk):
    result = ask(sdk, response(CITE))
    sdk.interactions.create.assert_called_once_with(
        model=CONFIG.gemini_model, input=QUESTION, system_instruction=INSTRUCTION,
        tools=[{"type": "file_search", "file_search_store_names": [STORE]}],
        timeout=45, automatic_continuation=False, generation_config={"thinking_level": "low"},
    )
    assert result.question == QUESTION and result.answer == "Open Apps."
    assert result.grounded and result.citations == (DOC.source_url,)
    assert result.token_usage["total_tokens"] == 11 and result.duration_seconds >= 0


def test_sdk_object_and_metadata(sdk):
    from types import SimpleNamespace as Obj

    annotation = Obj(type="file_citation", custom_metadata={"article_id": "1", "locale": "en-us"})
    part = Obj(type="text", text="Answer", annotations=[annotation])
    result = ask(sdk, Obj(status="completed", steps=[Obj(type="model_output", content=[part])]))
    assert result.citations == (DOC.source_url,) and result.token_usage is None


def test_duplicate_and_limit(sdk):
    refs = [dict(type="file_citation", document_uri=document(i).name) for i in (1, 1, 2, 3, 4)]
    assert ask(sdk, response(*refs)).citations == tuple(document(i).source_url for i in range(1, 4))


@pytest.mark.parametrize("annotation", [
    {"type": "url_citation", "url": DOC.source_url},
    {"type": "file_citation", "document_uri": STORE},
    {"type": "file_citation", "file_name": "1-guessed.md"},
    dict(CITE, document_uri="fileSearchStores/unrelated/documents/doc-1"),
    dict(CITE, custom_metadata={"source_url": "https://example.org/fake"}),
    dict(CITE, custom_metadata={"article_id": "2"}),
])
def test_unsupported_evidence(sdk, annotation):
    result = ask(sdk, response(annotation))
    assert not result.grounded and not result.citations


@pytest.mark.parametrize("changes", [
    {"state": "STATE_PENDING"}, {"managed_by": "other"},
    {"source_url": BASE + "/hc/en-us/articles/123-Guide"},
    {"source_url": "https://example.org/hc/en-us/articles/1-Guide"},
])
def test_invalid_metadata(sdk, changes):
    bot = Chatbot(CONFIG, sdk)
    bot.documents[0] = replace(DOC, **changes)
    sdk.interactions.create.return_value = response(CITE)
    assert not bot.ask(QUESTION).citations


def test_ambiguous_name(sdk):
    bot = Chatbot(CONFIG, sdk)
    bot.documents.append(replace(DOC, name=DOC.name+"-copy"))
    sdk.interactions.create.return_value = response(CITE)
    assert not bot.ask(QUESTION).grounded


def test_no_citation_or_previous_turn(sdk):
    result = response(text="No documentation found.")
    result["steps"] = response(CITE)["steps"] + result["steps"]
    assert not ask(sdk, result).grounded
    assert not ask(sdk, {"output_text": f"Answer\nArticle URL: {DOC.source_url}"}).citations


def test_cli_does_not_trust_generated_urls(sdk, capsys):
    sdk.interactions.create.return_value = response(
        CITE, text="Answer\nArticle URL: https://example.org/forged")
    with patch("src.chatbot.load_config", return_value=CONFIG), patch(
            "src.chatbot.create_client", return_value=sdk):
        assert main([QUESTION]) == 0
    output = capsys.readouterr().out
    assert "unverified" in output and "forged" not in output
    assert output.count("Article URL:") == 1 and DOC.source_url in output


@pytest.mark.parametrize("result", [
    None, {}, {"steps": []}, response(text=None), response(text=" "),
    response(text="Article URL: https://example.org"), dict(response(), status="failed"),
    {"steps": [{"type": "file_search_result"}]}, {"outputs": "not valid"},
])
def test_malformed_result(sdk, result):
    with pytest.raises(GeminiError):
        ask(sdk, result)


def test_empty_question(sdk):
    with pytest.raises(ValueError):
        Chatbot(CONFIG, sdk).ask(" ")
    sdk.interactions.create.assert_not_called()


def test_unavailable_store(sdk):
    with patch("src.chatbot.FileStore", side_effect=GeminiError("Unavailable")):
        with pytest.raises(GeminiError):
            Chatbot(CONFIG, sdk)
    sdk.interactions.create.assert_not_called()


@pytest.mark.parametrize("status", [429, 403, None])
def test_no_blind_retry(sdk, status):
    error = TimeoutError(CONFIG.gemini_api_key)
    error.status_code = status
    sdk.interactions.create.side_effect = error
    with pytest.raises(GeminiError) as exc:
        Chatbot(CONFIG, sdk).ask(QUESTION)
    assert CONFIG.gemini_api_key not in str(exc.value)
    sdk.interactions.create.assert_called_once()


def test_transient_failure_bounded(sdk):
    error = RuntimeError()
    error.status_code = 503
    sdk.interactions.create.side_effect = error
    with patch("src.chatbot.time.sleep") as sleep, pytest.raises(GeminiError):
        Chatbot(CONFIG, sdk).ask(QUESTION)
    sleep.assert_called_once()
    assert sdk.interactions.create.call_count == 2


def test_sdk_response_model(sdk):
    from google.genai._gaos.types.interactions.interaction import Interaction

    data = response(dict(CITE, document_uri=STORE))
    data["steps"] = data["steps"][1:]
    result = ask(sdk, Interaction(**data))
    assert result.grounded
    assert result.file_references[0]["verified_url"] == DOC.source_url


def test_evaluation_stops_on_rate_limit(sdk, tmp_path, monkeypatch):
    import csv
    import json
    from evaluation import run

    cases = json.loads((run.HERE / "cases.json").read_text())
    docs = [replace(DOC, article_id=row["article_id"])
            for row in csv.DictReader(run.IDENTITIES.read_text().splitlines())]
    hashes = {c["reference_id"]: c["reference_hash"] for c in cases if "reference_id" in c}
    docs = [replace(d, content_hash=hashes.get(d.article_id, d.content_hash)) for d in docs]
    folder = tmp_path / "evaluation"
    folder.mkdir()
    (folder / "cases.json").write_text(json.dumps(cases))
    monkeypatch.setattr(run, "HERE", folder)
    monkeypatch.setattr(run, "load_config", lambda: CONFIG)
    monkeypatch.setattr(run, "create_client", lambda config: sdk)
    error = RuntimeError(CONFIG.gemini_api_key)
    error.status_code = 429
    sdk.interactions.create.side_effect = error
    with patch("src.chatbot.FileStore") as store:
        store.return_value.inventory.return_value = docs
        assert run.evaluate() == 1
    sdk.interactions.create.assert_called_once()
    assert sdk.interactions.create.call_args.kwargs["input"] == QUESTION
    saved = next((tmp_path / "reports").glob("*.json")).read_text()
    assert "rate limit" in saved and CONFIG.gemini_api_key not in saved


def test_pairing_portal_is_functional_not_an_article(sdk, capsys):
    text = ("Sign in at [app.optisigns.com](https://app.optisigns.com/) and choose Screens."
            f"\n\nArticle URL: {DOC.source_url}")
    result = ask(sdk, response(CITE, text=text))
    assert result.grounded and result.citations == (DOC.source_url,)
    assert result.answer == text
    with patch("src.chatbot.load_config", return_value=CONFIG), patch(
            "src.chatbot.create_client", return_value=sdk):
        assert main([QUESTION]) == 0
    output = capsys.readouterr().out
    assert "https://app.optisigns.com/" in output and output.count("Article URL:") == 1


@pytest.mark.parametrize("link", [
    "https://app.optisigns.com.evil.example/", "https://app.optisigns.com@evil.example",
    "https://app.optisigns.com/?next=https://example.org", "http://app.optisigns.com/",
    "https://app.optisigns.com:8080/", "https://app.optisigns.com/unknown",
    "https://example.org/unknown", "javascript:alert(1)", "//external.example",
    f"{BASE}/hc/en-us/articles/999-Fake", f"{BASE}/hc/en-us/articles/1-Invented",
])
def test_reject_untrusted_destination_with_valid_annotation(sdk, link):
    result = ask(sdk, response(CITE, text=f"See [link]({link})\nArticle URL: {DOC.source_url}"))
    assert result.citations == (DOC.source_url,)
    assert not result.grounded


def test_only_verified_article_urls_can_be_citations(sdk):
    for url in ("https://app.optisigns.com/", BASE + "/hc/en-us/articles/321-Fake"):
        assert not ask(sdk, response(CITE, text=f"Pair your screen.\nArticle URL: {url}")).grounded
    result = ask(sdk, response(text="Open https://app.optisigns.com/"))
    assert not result.grounded and not result.citations


def test_duplicate_references_are_not_extra_articles(sdk):
    result = ask(sdk, response(CITE, CITE, CITE))
    assert result.grounded and result.citations == (DOC.source_url,)
    assert len(result.file_references) == 1


def test_inventory_once_and_timing_breakdown(sdk):
    with patch("src.chatbot.FileStore") as store, patch(
        "src.chatbot.time.monotonic", side_effect=[0, 1, 3, 4, 10, 11, 12, 16, 17]
    ):
        store.return_value.inventory.return_value = [DOC]
        sdk.interactions.create.return_value = response(CITE)
        bot = Chatbot(CONFIG, sdk)
        first = bot.ask(QUESTION)
        second = bot.ask(QUESTION)
        store.return_value.inventory.assert_called_once()
    assert first.inventory_seconds == second.inventory_seconds == 3
    assert bot.store_lookup_seconds == 1
    assert first.generation_seconds == 6 and first.validation_seconds == 1
    assert first.duration_seconds == 7 and second.duration_seconds == 5


def test_benchmark_does_not_retry_transient_errors(sdk):
    from evaluation.benchmark import _error_type

    config = replace(CONFIG, max_retries=0, request_timeout=45)
    error = RuntimeError("sensitive")
    error.status_code = 503
    sdk.interactions.create.side_effect = error
    with pytest.raises(GeminiError) as exc:
        Chatbot(config, sdk, thinking_level="low").ask(QUESTION)
    assert _error_type(exc.value) == "http_503"
    sdk.interactions.create.assert_called_once()
    args = sdk.interactions.create.call_args.kwargs
    assert args["timeout"] == 45 and args["automatic_continuation"] is False
    assert args["generation_config"] == {"thinking_level": "low"}


def test_chat_settings_independent_of_sync(sdk):
    bot = Chatbot(replace(CONFIG, chatbot_timeout=42, gemini_thinking_level="medium"), sdk)
    sdk.interactions.create.return_value = response(CITE)
    bot.ask(QUESTION)
    params = sdk.interactions.create.call_args.kwargs
    assert params["timeout"] == 42 and CONFIG.request_timeout == 15
    assert params["generation_config"] == {"thinking_level": "medium"}
