import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

import main
from src.config import Config
from src.file_store import FileStore, UploadError
from src.models import RawArticle, RemoteDocument, ScrapeResult
from src.processor import process_article
from src.sync_service import sync, write_report

CONFIG = Config("test-secret", "model", "store", "https://example.org", "en-us", 5, 0)
RAW = RawArticle("1", "Guide", "Hello", "https://example.org/1", 1, "en-us",
                 "2024-01-01T00:00:00Z", "2026-01-01T00:00:00Z", [])
ARTICLE = process_article(RAW)


def remote(name="current", article=ARTICLE, **changes):
    doc = RemoteDocument(name, article.filename, article.article_id, article.locale,
                         article.content_hash, article.source_url, article.updated_at,
                         "STATE_ACTIVE", None, 10, "bot-pilot")
    return replace(doc, **changes)


OLD = remote("old", content_hash="a"*64, updated_at="2025-01-01T00:00:00Z")


@pytest.fixture
def source(monkeypatch):
    scraper = Mock(return_value=ScrapeResult([RAW], 1, 1, True))
    monkeypatch.setattr("src.sync_service.scrape_articles", scraper)
    return scraper


@pytest.fixture
def store(source):
    result = Mock(spec=FileStore)
    result.docs = {}
    result.inventory.side_effect = lambda: list(result.docs.values())
    result.get_document.side_effect = result.docs.__getitem__

    def upload(article, path):
        assert path.read_bytes() == article.markdown_content.encode()
        doc = remote("new-" + article.article_id, article)
        result.docs[doc.name] = doc
        return doc

    result.upload_document.side_effect = upload
    result.delete_document.side_effect = lambda name, confirm: result.docs.pop(name)
    return result


def test_new_and_repeat(store):
    first = sync(CONFIG, store=store)
    assert first["success"] and first["counts"]["added"] == 1
    assert (first["remote_before"], first["remote_after"]) == (0, 1)
    assert first["active_remote_after"] == 1
    second = sync(CONFIG, store=store)
    assert second["counts"]["unchanged"] == 1
    store.upload_document.assert_called_once()


def test_timestamp_only(store):
    store.docs["same"] = remote("same", updated_at=OLD.updated_at)
    assert sync(CONFIG, store=store)["counts"]["unchanged"] == 1
    store.upload_document.assert_not_called()


def test_replace(store):
    store.docs["old"] = OLD
    report = sync(CONFIG, store=store)
    assert report["counts"]["updated"] == report["cleaned_count"] == 1
    assert report["success"] and list(store.docs) == ["new-1"]
    store.delete_document.assert_called_once_with("old", confirm=True)


@pytest.mark.parametrize("reason,status", [
    ("Operation failed", "failed"), ("STATE_FAILED", "failed"),
    ("Timeout during upload", "uncertain"), ("STATE_UNSPECIFIED", "uncertain"),
])
def test_unsuccessful_upload(store, reason, status):
    store.docs["old"] = OLD
    store.upload_document.side_effect = UploadError(reason, "operations/123", "documents/456")
    report = sync(CONFIG, store=store)
    assert report["counts"][status] == 1 and not report["success"]
    assert report["outcomes"][0]["operation_name"] == "operations/123"
    assert report["outcomes"][0]["document_name"] == "documents/456"
    assert store.docs == {"old": OLD}
    store.delete_document.assert_not_called()


def test_timeout_recovered_from_inventory(store):
    store.docs["old"] = OLD
    store.upload_document.side_effect = TimeoutError("test-secret")
    report = sync(CONFIG, store=store)
    assert "test-secret" not in json.dumps(report)
    assert report["counts"]["uncertain"] == 1
    store.docs["current"] = remote()
    assert sync(CONFIG, store=store)["cleaned_count"] == 1
    store.upload_document.assert_called_once()


def test_cleanup_recovery(store):
    store.docs["old"] = OLD
    delete = store.delete_document.side_effect
    store.delete_document.side_effect = RuntimeError("test-secret")
    first = sync(CONFIG, store=store)
    assert not first["success"] and first["cleanup_failure_count"] == 1
    assert first["counts"]["updated"] == 1 and first["counts"]["failed"] == 0
    assert len(store.docs) == 2 and "test-secret" not in json.dumps(first)
    store.delete_document.side_effect = delete
    second = sync(CONFIG, store=store)
    assert second["counts"]["unchanged"] == second["cleaned_count"] == 1
    assert second["success"] and list(store.docs) == ["new-1"]
    store.upload_document.assert_called_once()


def test_duplicate_and_interrupted_cleanup(store):
    store.docs.update(old=OLD, b=remote("b"), a=remote("a"))
    report = sync(CONFIG, store=store)
    assert report["cleaned_count"] == 2 and list(store.docs) == ["a"]
    assert sum(report["counts"].values()) == 1
    store.upload_document.assert_not_called()


def test_retained_no_longer_active(store):
    store.docs.update(old=OLD, current=remote())
    store.get_document.side_effect = [remote(state="STATE_FAILED"), OLD]
    assert sync(CONFIG, store=store)["cleanup_failure_count"] == 1
    store.delete_document.assert_not_called()


@pytest.mark.parametrize("state,status", [("STATE_PENDING", "pending"),
                                          ("STATE_UNSPECIFIED", "uncertain")])
def test_pending(store, state, status):
    store.docs["current"] = remote(state=state)
    report = sync(CONFIG, store=store)
    assert report["counts"][status] == 1 and not report["success"]
    assert report["remote_after"] == 1 and report["active_remote_after"] == 0
    store.get_document.assert_called_once_with("current")
    store.upload_document.assert_not_called()


def test_pending_now_active(store):
    store.docs["current"] = remote(state="STATE_PENDING")
    store.get_document.side_effect = [remote()]
    assert sync(CONFIG, store=store)["counts"]["unchanged"] == 1
    store.upload_document.assert_not_called()


def test_recover_failed_document(store):
    store.docs["current"] = remote(state="STATE_FAILED")
    report = sync(CONFIG, store=store)
    assert report["success"] and report["cleaned_count"] == 1
    assert list(store.docs) == ["new-1"]


def test_conflict(store):
    store.docs["old"] = replace(OLD, updated_at="2027-01-01T00:00:00Z")
    report = sync(CONFIG, store=store)
    assert report["counts"]["version_conflict"] == 1 and not report["success"]
    store.upload_document.assert_not_called()
    store.delete_document.assert_not_called()


def test_unmanaged_and_other_locale(store):
    store.docs.update(other=remote("other", managed_by=None), fr=remote("fr", locale="fr"))
    report = sync(CONFIG, store=store)
    assert report["counts"]["source_missing"] == report["counts"]["added"] == 1
    assert len(store.docs) == 3
    store.delete_document.assert_not_called()


@pytest.mark.parametrize("failure", ["source", "count", "inventory"])
def test_abort(source, store, failure):
    if failure == "source":
        source.side_effect = RuntimeError("test-secret")
    elif failure == "count":
        source.return_value = ScrapeResult([RAW], 2, 1, False)
    else:
        store.inventory.side_effect = RuntimeError("test-secret")
    report = sync(CONFIG, store=store)
    assert not report["success"] and report["error"] and "test-secret" not in json.dumps(report)
    store.upload_document.assert_not_called()
    store.delete_document.assert_not_called()


@pytest.mark.parametrize("limit,attempts", [(0, 3), (1, 1), (2, 2)])
def test_budget(store, source, limit, attempts):
    source.return_value = ScrapeResult([replace(RAW, article_id=str(i)) for i in range(3)], 3, 1, True)
    config = replace(CONFIG, max_uploads_per_run=limit)
    report = sync(config, store=store)
    assert report["upload_attempts"] == report["counts"]["added"] == attempts
    assert report["counts"]["deferred"] == 3-attempts and report["success"]


@pytest.mark.parametrize("error", [UploadError("Operation failed"), TimeoutError()])
def test_unsuccessful_budget(store, source, error):
    source.return_value = ScrapeResult([RAW, replace(RAW, article_id="2")], 2, 1, True)
    store.upload_document.side_effect = error
    report = sync(replace(CONFIG, max_uploads_per_run=1), store=store)
    assert report["upload_attempts"] == report["counts"]["deferred"] == 1
    assert not report["success"]


def test_preview_and_report(store, tmp_path):
    store.docs["old"] = OLD
    report = sync(CONFIG, store=store, dry_run=True)
    assert report["counts"]["planned"] == 1 and report["upload_attempts"] == 0
    store.upload_document.assert_not_called()
    store.delete_document.assert_not_called()
    assert json.loads(write_report(report, tmp_path).read_text()) == report


@pytest.mark.parametrize("failure", [True, False])
def test_exit_code(monkeypatch, tmp_path, store, failure):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "load_config", lambda **kwargs: CONFIG)
    monkeypatch.setattr(main, "sync", lambda config, **kw: sync(config, store=store, **kw))
    if failure:
        store.inventory.side_effect = RuntimeError()
    assert main.main([]) == int(failure)
    assert len(list(tmp_path.glob("reports/sync-*.json"))) == 1


def test_newer_duplicate_conflict(store):
    store.docs.update(a=remote("a", updated_at="2027-01-01T00:00:00Z"),
                      b=remote("b", updated_at="2028-01-01T00:00:00Z"))
    assert sync(CONFIG, store=store)["counts"]["version_conflict"] == 1
    store.delete_document.assert_not_called()


def test_inconsistent_citation(store):
    store.docs["current"] = remote(source_url="https://example.org/wrong")
    assert sync(CONFIG, store=store)["counts"]["version_conflict"] == 1
    store.upload_document.assert_not_called()
    store.delete_document.assert_not_called()


def test_processing_failure_is_not_absence(store, source):
    store.docs["old"] = OLD
    source.return_value = ScrapeResult([replace(RAW, body="")], 1, 1, True)
    report = sync(CONFIG, store=store)
    assert report["counts"]["failed"] == 1 and report["counts"]["source_missing"] == 0
    store.delete_document.assert_not_called()


def test_after_inventory_failure(store):
    store.inventory.side_effect = [[], RuntimeError("test-secret")]
    report = sync(CONFIG, store=store)
    assert not report["success"] and report["remote_after"] is None
    assert report["active_remote_after"] is None
    assert report["counts"]["added"] == 1 and "test-secret" not in json.dumps(report)


def test_incorrect_uploaded_hash_preserves_old(store):
    store.docs["old"] = OLD
    store.upload_document.side_effect = lambda *args: remote(content_hash="b"*64)
    assert sync(CONFIG, store=store)["counts"]["uncertain"] == 1
    store.delete_document.assert_not_called()


@pytest.mark.parametrize("key, args, name, expected", [
    ("API_KEY", [], "", 0),
    ("API_KEY", [], "fileSearchStores/configured", 0),
    ("API_KEY", ["--dry-run"], "", 1),
    ("GEMINI_API_KEY", [], "", 1),
])
def test_store_bootstrap(monkeypatch, tmp_path, store, key, args, name, expected):
    from contextlib import nullcontext
    from src.config import load_config

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.setenv(key, "dummy")
    monkeypatch.setenv("FILE_SEARCH_STORE_NAME", name)
    monkeypatch.setattr(main, "load_config", lambda **kw: load_config(tmp_path / ".env", **kw))
    monkeypatch.setattr(main, "write_report", Mock())
    client = Mock()
    setup = Mock(return_value="fileSearchStores/discovered")
    opened = Mock(return_value=store)
    monkeypatch.setattr("src.sync_service.create_client", lambda config: nullcontext(client))
    monkeypatch.setattr("src.sync_service.setup_store", setup)
    monkeypatch.setattr("src.sync_service.FileStore", opened)
    assert main.main(args) == expected
    if expected or name:
        setup.assert_not_called()
    else:
        setup.assert_called_once_with(client)
    if expected:
        opened.assert_not_called()
    else:
        opened.assert_called_once_with(client, name or setup.return_value)
